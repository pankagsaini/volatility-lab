// Only the two capture accounts participate. The original secondary folder and file IDs
// serve both Apps Script readers and the hosted archive import.
const SECONDARY_CAPTURE_NAME = /^\d{4}-\d{2}-\d{2}_snapshot_([01]\d|2[0-3])[0-5]\d[0-5]\d_(complete|partial)\.json\.gz$/;

function secondaryChecksum_(bytes) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, bytes)
    .map(n => ('0' + (n & 255).toString(16)).slice(-2)).join('');
}

function secondaryWriterFolder_(id, secondaryOwner) {
  const folder = DriveApp.getFolderById(id);
  const email = user => String(user?.getEmail() || '').toLowerCase();
  const primaryOwner = email(DriveApp.getRootFolder().getOwner());
  const editors = folder.getEditors();
  if (!primaryOwner || !secondaryOwner || primaryOwner === secondaryOwner || folder.isTrashed() ||
      email(folder.getOwner()) !== secondaryOwner || folder.getSharingAccess() !== DriveApp.Access.PRIVATE ||
      !editors.some(user => email(user) === primaryOwner) ||
      editors.concat(folder.getViewers()).some(user => ![primaryOwner, secondaryOwner].includes(email(user)))) {
    throw Error('Archive configuration unavailable');
  }
  return {folder, primaryOwner};
}

function acceptSecondaryArchive_(request) {
  const p = PropertiesService.getScriptProperties();
  const secret = p.getProperty('SECONDARY_ARCHIVE_SECRET'), folderId = p.getProperty('SECONDARY_CAPTURE_FOLDER_ID');
  if (!secret || secret.length < 32 || !folderId || !request || !['store','probe'].includes(request.op) ||
      !Number.isSafeInteger(request.at) || Math.abs(Date.now() - request.at) > 120000) throw Error('Invalid request');
  const probe = request.op === 'probe';
  if (probe) {
    if (request.name !== '' || request.size !== 0 || request.sha256 !== '' || request.body) throw Error('Invalid probe');
  } else if (!SECONDARY_CAPTURE_NAME.test(request.name) || request.folder_id !== folderId ||
             !Number.isSafeInteger(request.size) || request.size < 1 || request.size > 20000000 ||
             !/^[0-9a-f]{64}$/.test(request.sha256) || typeof request.body !== 'string' ||
             request.body.length !== 4 * Math.ceil(request.size / 3)) throw Error('Invalid capture');
  const fields = ['secondary-archive-v1', request.op, String(request.at), request.name, String(request.size), request.sha256];
  if (!probe) fields.push(folderId);
  const expected = Utilities.base64EncodeWebSafe(Utilities.computeHmacSha256Signature(fields.join('\n'), secret)).replace(/=+$/, '');
  if (typeof request.mac !== 'string' || request.mac.length !== expected.length) throw Error('Invalid request');
  let diff = 0;
  for (let i=0; i<expected.length; i++) diff |= request.mac.charCodeAt(i) ^ expected.charCodeAt(i);
  if (diff) throw Error('Invalid request');
  const secondaryOwner = (p.getProperty('SECONDARY_ARCHIVE_OWNER') || '').trim().toLowerCase();
  const {folder, primaryOwner} = secondaryWriterFolder_(folderId, secondaryOwner);
  if (probe) return {ok:true, op:'probe', writer:'primary', storage:archiveStorage_(), folder_id:folderId};
  const bytes = Utilities.base64Decode(request.body);
  if (bytes.length !== request.size || (bytes[0]&255)!==31 || (bytes[1]&255)!==139 ||
      bytes[2]!==8 || secondaryChecksum_(bytes)!==request.sha256) throw Error('Capture checksum mismatch');
  // The primary collector uses the script lock. This independent lock serializes
  // authenticated writes without holding up a NIFTY/BANKNIFTY capture.
  const lock = LockService.getUserLock();
  if (!lock.tryLock(3000)) throw Error('Writer busy');
  try {
    let chosen;
    const sameName = folder.getFilesByName(request.name);
    while (sameName.hasNext()) {
      const file = sameName.next();
      if (file.getSize() !== bytes.length || secondaryChecksum_(file.getBlob().getBytes()) !== request.sha256) throw Error('Conflicting capture');
      const owner = file.getOwner()?.getEmail()?.toLowerCase();
      if (![primaryOwner, secondaryOwner].includes(owner)) throw Error('Unexpected capture owner');
      if (!chosen || owner === primaryOwner) chosen = {file, owner};
    }
    if (!chosen) {
      const file = folder.createFile(Utilities.newBlob(bytes, 'application/gzip', request.name));
      if (file.getOwner()?.getEmail()?.toLowerCase() !== primaryOwner || file.getSize() !== bytes.length ||
          secondaryChecksum_(file.getBlob().getBytes()) !== request.sha256) throw Error('Incomplete primary archive');
      chosen = {file, owner:primaryOwner};
    }
    const primary = chosen.owner === primaryOwner;
    return {ok:true, op:'store', writer:primary ? 'primary' : 'secondary_fallback', id:chosen.file.getId(),
      folder_id:folderId, name:request.name, size:bytes.length, sha256:request.sha256,
      storage:primary ? archiveStorage_() : 'unknown'};
  } finally { lock.releaseLock(); }
}

function doPost(e) {
  let result = {ok:false};
  try {
    // Reject oversized requests before allocating decoded bytes.
    if (e?.postData?.length <= 27000000 && typeof e.postData.contents === 'string') {
      result = acceptSecondaryArchive_(JSON.parse(e.postData.contents));
    }
  } catch (_) { /* All rejected requests return the same public response. */ }
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
