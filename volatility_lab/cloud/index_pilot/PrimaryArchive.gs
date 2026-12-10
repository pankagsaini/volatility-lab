// Run from the secondary project. The receiver creates the Drive file under
// the primary account, retaining the original secondary folder for all readers.
function writerDigest_(bytes) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)
    .map(n => ('0' + (n & 255).toString(16)).slice(-2)).join('');
}

function requestPrimaryArchive_(props, folder, name, bytes) {
  const secret = props.getProperty('SECONDARY_ARCHIVE_SECRET');
  const url = props.getProperty('PRIMARY_ARCHIVE_URL');
  if (!secret || secret.length < 32 || !/^https:\/\/script\.google\.com\/macros\/s\/[A-Za-z0-9_-]+\/exec$/.test(url || '')) {
    throw Error('Primary archive configuration incomplete');
  }
  const op = bytes ? 'store' : 'probe';
  const payload = {op, at:Date.now(), name, size:bytes ? bytes.length : 0, sha256:bytes ? writerDigest_(bytes) : ''};
  const fields = ['secondary-archive-v1', op, String(payload.at), name, String(payload.size), payload.sha256];
  if (bytes) {
    payload.folder_id = folder.getId();
    fields.push(payload.folder_id);
    payload.body = Utilities.base64Encode(bytes);
  }
  payload.mac = Utilities.base64EncodeWebSafe(Utilities.computeHmacSha256Signature(fields.join('\n'),secret)).replace(/=+$/, '');
  const response = UrlFetchApp.fetch(url, {method:'post',contentType:'application/json',payload:JSON.stringify(payload),
    muteHttpExceptions:true,followRedirects:true,timeoutSeconds:15});
  if (response.getResponseCode()!==200) throw Error('Primary archive unavailable');
  const result = JSON.parse(response.getContentText());
  if (!result?.ok || result.op !== op || result.folder_id !== folder.getId() ||
      !['primary','secondary_fallback'].includes(result.writer) || !['ok','low','unknown'].includes(result.storage) ||
      (bytes && (!/^[\w-]+$/.test(result.id || '') || result.name !== name || result.size !== bytes.length || result.sha256 !== payload.sha256)) ||
      (!bytes && result.writer !== 'primary')) throw Error('Primary receipt unavailable');
  return result;
}

// Owner-only editor invocation. The signed probe checks the primary identity,
// the shared restricted folder, the signing settings and the destination quota.
function verifyPrimaryArchiveConnection() {
  const receipt = requestPrimaryArchive_(PropertiesService.getScriptProperties(), pilotFolder_(), '', null);
  return {writer:receipt.writer, storage:receipt.storage};
}

function writePilotArchive_(props, folder, name, blob) {
  const bytes = blob.getBytes();
  if (!bytes.length) throw Error('Empty capture archive');
  const enabled = !!(props.getProperty('PRIMARY_ARCHIVE_URL') || props.getProperty('SECONDARY_ARCHIVE_SECRET'));
  if (enabled) {
    try { return requestPrimaryArchive_(props, folder, name, bytes); }
    catch (_) {
      // A redirect or response may fail after a successful primary write.
      // Adopt an identical visible file before falling back to a local write.
      const matches = folder.getFilesByName(name), digest = writerDigest_(bytes);
      let found;
      while (matches.hasNext()) {
        const file = matches.next();
        if (file.getSize()!==bytes.length || writerDigest_(file.getBlob().getBytes())!==digest) throw Error('Conflicting capture archive');
        const owner = file.getOwner()?.getEmail()?.toLowerCase();
        const primary = owner && typeof DEPLOYED_ARCHIVE_COLLABORATOR === 'string' &&
          owner === DEPLOYED_ARCHIVE_COLLABORATOR.trim().toLowerCase();
        if (!primary && (!owner || owner !== folder.getOwner()?.getEmail()?.toLowerCase())) throw Error('Unexpected archive owner');
        if (!found || primary) found = {id:file.getId(), writer:primary ? 'primary' : 'secondary_fallback',
          storage:primary ? 'unknown' : archiveStorage_(), recovered:true};
      }
      if (found) return found;
    }
  }
  const file = folder.createFile(blob);
  if (file.getSize()!==bytes.length) throw Error('Incomplete capture archive');
  return {id:file.getId(), writer:enabled ? 'secondary_fallback' : 'secondary', storage:archiveStorage_()};
}
