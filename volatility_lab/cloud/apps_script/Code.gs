/** Record and serve one-minute Upstox market snapshots. */
// A zero value means raw minute archives are retained indefinitely.  Do not
// convert this to a truthy fallback: historical snapshots are research evidence.
const SNAPSHOT_RETENTION_DAYS = 0;
const RUNTIME_BUDGET_WINDOW_MS = 24 * 60 * 60 * 1000;
const CAPTURE_SAFE_DEADLINE_MS = 45000;
const COMPLETE_ARCHIVE_NAME = /^(\d{4}-\d{2}-\d{2})_(snapshot|eod)_(.+)_complete\.json\.gz$/;

const CONFIG = {
  timeZone: 'Asia/Kolkata',
  regularStartMins: 555, // 09:15 IST (9 * 60 + 15)
  eodEndMins: 22 * 60,           // 22:00 IST (1320)
  snapshotRetentionDays: SNAPSHOT_RETENTION_DAYS,
  doGetCacheSeconds: 55,
  indices: {
    NIFTY: 'NSE_INDEX|Nifty 50',
    BANKNIFTY: 'NSE_INDEX|Nifty Bank'
  }
};

const VL = {
  zone: CONFIG.timeZone,
  indices: CONFIG.indices
};

// NSE/FAOP/71777 and the additional closure in NSE/FAOP/72262.
const NSE_FO_HOLIDAYS = {
  '2026': [
    '2026-01-15', '2026-01-26', '2026-03-03', '2026-03-26', '2026-03-31', '2026-04-03',
    '2026-04-14', '2026-05-01', '2026-05-28', '2026-06-26', '2026-09-14', '2026-10-02',
    '2026-10-20', '2026-11-10', '2026-11-24', '2026-12-25'
  ]
};

// Exact normal-market hours from the separate NSE special-session circulars.
const SPECIAL_SESSIONS = {
  '2026-02-01': { // NSE/FAOP/72352
    label: 'Union Budget live session',
    startMins: 555, endMins: 930, eodStartMins: 935, eodEndMins: 1320
  },
  '2026-11-08': { // NSE/FAOP/76940
    label: 'Diwali Muhurat Trading (Samvat 2083 - Sunday)',
    startMins: 14 * 60 + 20,
    endMins: 15 * 60 + 40,
    eodStartMins: 15 * 60 + 50,
    eodEndMins: 22 * 60
  }
};

function props_() {
  return PropertiesService.getScriptProperties();
}

function readJsonProperty_(properties, key, fallback) {
  const raw = properties.getProperty(key);
  if (!raw) return fallback;
  try {
    return JSON.parse(raw);
  } catch (err) {
    properties.setProperty('COLLECTOR_STATUS', 'Invalid saved state for ' + key + '; safe defaults applied');
    return fallback;
  }
}

function runtimePolicy_(properties) {
  const workspace = properties.getProperty('COLLECTOR_QUOTA_TIER') === 'verified_workspace';
  const maximum = workspace ? 355 : 85;
  const requested = Number(properties.getProperty('COLLECTOR_RUNTIME_MINUTES'));
  const total = Number.isInteger(requested) && requested > 0 ? Math.min(requested, maximum) : maximum;

  // Allow for the last admitted capture as well as the protected attempt.
  // Keep at least half of even a small operator-set budget for ordinary minutes.
  const reserveMs = Math.min(2 * CAPTURE_SAFE_DEADLINE_MS, total * 60000 / 4);
  return {
    tier: workspace ? 'operator_verified_workspace' : 'consumer_default',
    total_minutes: total, snapshot_minutes: total, eod_reserve_minutes: 0,
    reserve_per_protected_snapshot_seconds: reserveMs / 1000
  };
}

function snapshotAdmissionLimit_(policy, minute, open, close) {
  // Match scheduled_exit_at in backtest/forward_test.py for special sessions too.
  const exitMinute = Math.max(open, Math.min(15 * 60 + 15, close - 15));
  const pending = Number(minute < exitMinute) + Number(minute < close);
  return policy.snapshot_minutes * 60000 - pending * policy.reserve_per_protected_snapshot_seconds * 1000;
}

function readRuntimeBudget_(properties, key, nowMs) {
  const stored = readJsonProperty_(properties, key, {});
  // Include the entire oldest five-minute bucket. At most 289 entries fit
  // comfortably within a single script property even for a 24-hour schedule.
  const bucket = runtimeBucket_(nowMs);
  const oldest = bucket - RUNTIME_BUDGET_WINDOW_MS;
  const buckets = (Array.isArray(stored.buckets) ? stored.buckets : [])
    .filter(([at]) => at >= oldest && at <= bucket);
  if (!Array.isArray(stored.buckets) && stored.ms > 0) {
    // Preserve the prior calendar-day counter during migration. Without per-run
    // times, charge the old fixed window at the latest possible execution.
    const last = Math.min(nowMs, Number(stored.windowEndMs) || nowMs);
    if (last >= oldest) buckets.push([runtimeBucket_(last), Number(stored.ms)]);
  }
  return {buckets, ms:buckets.reduce((sum, entry) => sum + entry[1], 0)};
}

function runtimeBucket_(ms) {
  return Math.floor(ms / 300000) * 300000;
}

function addRuntimeBudget_(properties, key, started) {
  // Both triggers can finish together. Serialize only the counter update,
  // never a network request or the minute worker's full critical section.
  const lock = LockService.getUserLock();
  lock.waitLock(20000);
  try {
    const budget = readRuntimeBudget_(properties, key, Date.now());
    const ended = Date.now(), bucket = runtimeBucket_(ended);
    const elapsed = Math.max(0, ended - started);
    const last = budget.buckets[budget.buckets.length - 1];
    if (last && last[0] === bucket) last[1] += elapsed;
    else if (elapsed) budget.buckets.push([bucket, elapsed]);
    budget.ms += elapsed;
    properties.setProperty(key, JSON.stringify(budget));
  } finally { lock.releaseLock(); }
}

function runScheduled_(worker) {
  const started = Date.now();
  const properties = props_();
  if (properties.getProperty('SCHEDULE_MODE') !== 'intraday') return;
  try {
    return worker(properties, started);
  } finally {
    addRuntimeBudget_(properties, 'RUNTIME_BUDGET', started);
  }
}

function scriptCache_() {
  try {
    if (typeof CacheService !== 'undefined' && CacheService && typeof CacheService.getScriptCache === 'function') {
      return CacheService.getScriptCache();
    }
  } catch (e) { }
  return null;
}

function day_(date) {
  return Utilities.formatDate(date, CONFIG.timeZone, 'yyyy-MM-dd');
}

function minute_(date) {
  const hours = Number(Utilities.formatDate(date, CONFIG.timeZone, 'H'));
  const minutes = Number(Utilities.formatDate(date, CONFIG.timeZone, 'm'));
  return hours * 60 + minutes;
}

function folder_() {
  const properties = props_();
  const folderId = properties.getProperty('ARCHIVE_FOLDER_ID');
  if (!folderId) throw new Error('Set ARCHIVE_FOLDER_ID to the configured private archive folder.');
  const folder = DriveApp.getFolderById(folderId);
  const cache = scriptCache_(), key = 'owner_verified_' + folderId;
  if (cache?.get(key) !== 'yes') {
    const owner = folder.getOwner()?.getEmail();
    if (folder.isTrashed() || folder.getSharingAccess() !== DriveApp.Access.PRIVATE ||
        !owner || owner !== DriveApp.getRootFolder().getOwner()?.getEmail())
      throw new Error('Archive destination owner or sharing mismatch');
    cache?.put(key, 'yes', 300);
  }
  return folder;
}

function archiveStorage_() {
  try {
    const limit = DriveApp.getStorageLimit(), used = DriveApp.getStorageUsed();
    // Both archives normally land here. Allow a year of snapshots plus checkpoints.
    if (limit > 0 && used >= 0) return limit-used < 40e9 ? 'low' : 'ok';
  } catch (_) {}
  return 'unknown';
}

function listDriveFilesPage_(folderId, pageToken, orderBy, day) {
  let query = "'" + folderId + "' in parents and trashed = false";
  if (day) {
    query += " and name contains '" + day + "_'";
  }
  const params = {
    q: query,
    orderBy: orderBy || 'name',
    pageSize: '1000',
    fields: 'nextPageToken,files(id,name,size)'
  };
  if (pageToken) params.pageToken = pageToken;
  const queryString = Object.keys(params)
    .map(key => encodeURIComponent(key) + '=' + encodeURIComponent(params[key]))
    .join('&');
  const response = UrlFetchApp.fetch('https://www.googleapis.com/drive/v3/files?' + queryString, {
    headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() },
    muteHttpExceptions: true,
    timeoutSeconds: 30
  });
  if (response.getResponseCode() !== 200) {
    throw new Error('Drive file listing failed with HTTP ' + response.getResponseCode());
  }
  return JSON.parse(response.getContentText());
}

function readCompleteArchive_(file, requireSnapshot) {
  const blob = file.getBlob();
  let payload;
  try {
    payload = JSON.parse(Utilities.ungzip(blob).getDataAsString());
  } catch (err) {
    return null;
  }
  if (!payload || payload.status !== 'complete') return null;
  // Historical EOD captures predate the live snapshot schema.
  if (requireSnapshot && (payload.schema !== 1 || payload.provider !== 'Upstox' || payload.mode !== 'snapshot'
    || payload.nfo_session_validated !== true || !Array.isArray(payload.records) || !payload.records.length)) return null;
  return payload;
}

function findCompleteArchive_(folderId, day, skipId) {
  let pageToken = '';
  do {
    const page = listDriveFilesPage_(folderId, pageToken, day ? 'modifiedTime desc' : 'name desc', day);
    for (const file of page.files || []) {
      if (file.id === skipId || (file.size != null && Number(file.size) === 0)) continue;
      const match = COMPLETE_ARCHIVE_NAME.exec(file.name);
      if (!match) continue;
      if (day && match[1] !== day) continue;
      if (!day && (match[2] !== 'snapshot' || !/^\d{6}$/.test(match[3]))) continue;
      const payload = readCompleteArchive_(DriveApp.getFileById(file.id), !day);
      if (payload) return payload;
    }
    pageToken = page.nextPageToken;
  } while (pageToken);
  return null;
}

function api_(path, params, retryServerError = true) {
  const allowedEndpoint = (
    /^\/v2\/(option\/(chain|contract)|market-quote\/quotes|market\/holidays|historical-candle)/.test(path) ||
    path.startsWith('/v3/historical-candle/') ||
    path === '/v2/expired-instruments/future/contract' ||
    path.startsWith('/v2/expired-instruments/historical-candle/')
  );
  if (!allowedEndpoint) {
    throw new Error('Endpoint not allowed');
  }
  const token = props_().getProperty('UPSTOX_TOKEN');
  if (!token) {
    throw new Error('Set UPSTOX_TOKEN in Script Properties');
  }
  const queryString = Object.keys(params || {})
    .map(key => encodeURIComponent(key) + '=' + encodeURIComponent(params[key]))
    .join('&');
  const url = 'https://api.upstox.com' + path + (queryString ? '?' + queryString : '');

  for (let attempt = 0; attempt < 2; attempt++) {
    const response = UrlFetchApp.fetch(url, {
      headers: {
        Authorization: 'Bearer ' + token,
        Accept: 'application/json',
        'User-Agent': 'VolatilityLab/20.0 (read-only market-data client)'
      },
      muteHttpExceptions: true,
      followRedirects: false,
      timeoutSeconds: 15
    });
    const statusCode = response.getResponseCode();
    if (statusCode === 200) {
      let body;
      try {
        body = JSON.parse(response.getContentText());
      } catch (err) {
        throw new Error('Invalid broker JSON');
      }
      const hasData = (
        body.status === 'success' &&
        body.data &&
        (!Array.isArray(body.data) || body.data.length > 0) &&
        (Array.isArray(body.data) || Object.keys(body.data).length > 0)
      );
      if (!hasData) {
        throw new Error('Empty broker data');
      }
      return body.data;
    }
    if (retryServerError && attempt === 0 && statusCode >= 500) {
      Utilities.sleep(1000);
      continue;
    }
    throw new Error('Broker HTTP ' + statusCode);
  }
}

function apiAll_(requests) {
  if (!requests || !requests.length) return [];
  if (typeof UrlFetchApp !== 'undefined' && typeof UrlFetchApp.fetchAll === 'function') {
    const token = props_().getProperty('UPSTOX_TOKEN');
    if (!token) {
      throw new Error('Set UPSTOX_TOKEN in Script Properties');
    }
    const payloads = requests.map(req => {
      const queryString = Object.keys(req.params || {})
        .map(key => encodeURIComponent(key) + '=' + encodeURIComponent(req.params[key]))
        .join('&');
      const url = 'https://api.upstox.com' + req.path + (queryString ? '?' + queryString : '');
      return {
        url: url,
        headers: {
          Authorization: 'Bearer ' + token,
          Accept: 'application/json',
          'User-Agent': 'VolatilityLab/20.0 (read-only market-data client)'
        },
        muteHttpExceptions: true,
        followRedirects: false,
        timeoutSeconds: 12
      };
    });
    const responses = UrlFetchApp.fetchAll(payloads);
    // One receipt for the whole batch, before JSON parsing or any individual retry.
    const receivedAt = new Date().toISOString();
    return responses.map((response, i) => {
      const req = requests[i];
      const statusCode = response.getResponseCode();
      if (statusCode === 200) {
        try {
          const body = JSON.parse(response.getContentText());
          if (body.status === 'success' && body.data) {
            return { label: req.label, path: req.path, params: req.params, data: body.data, receivedAt };
          }
        } catch (err) {
          return { label: req.label, path: req.path, params: req.params, error: 'Invalid broker JSON' };
        }
      }
      return { label: req.label, path: req.path, params: req.params, error: 'Broker HTTP ' + statusCode };
    });
  }
  const fallbackStarted = Date.now();
  let throttled = false;
  return requests.map(req => {
    if (throttled) return {label:req.label, error:'Broker HTTP 429'};
    if (Date.now() - fallbackStarted >= 60000) {
      return { label: req.label, path: req.path, params: req.params, error: 'API fallback time budget exhausted' };
    }
    try {
      const data = api_(req.path, req.params);
      return { label: req.label, path: req.path, params: req.params, data: data, receivedAt:new Date().toISOString() };
    } catch (err) {
      if (err.message === 'Broker HTTP 429') throttled = true;
      return { label: req.label, path: req.path, params: req.params, error: safeError_(err) };
    }
  });
}

function save_(name, value) {
  const jsonContent = JSON.stringify(value);
  const jsonBlob = Utilities.newBlob(jsonContent, 'application/json', name + '.json');
  const gzipBlob = Utilities.gzip(jsonBlob);
  gzipBlob.setName(name + '.json.gz');
  const expectedBytes = gzipBlob.getBytes().length;
  const file = folder_().createFile(gzipBlob);
  if (!expectedBytes || file.getSize() !== expectedBytes) {
    throw new Error('Snapshot archive write incomplete');
  }
  return file.getId();
}

function catalogue_(now) {
  const properties = props_();
  const today = day_(now);
  const cached = readJsonProperty_(properties, 'CATALOGUE', null);
  if (cached) {
    const parsed = cached;
    if (parsed.day === today) {
      return parsed;
    }
  }
  const response = UrlFetchApp.fetch(
    'https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz',
    { muteHttpExceptions: true, followRedirects: false, timeoutSeconds: 30 }
  );
  if (response.getResponseCode() !== 200) {
    if (!cached?.indices || !cached.day || cached.day >= today) throw new Error('Instrument master unavailable');
    // Preserve obtainable raw observations during an outage; never submit expired contracts.
    for (const symbol of Object.keys(CONFIG.indices)) {
      const scope = cached.indices[symbol];
      if (!Array.isArray(scope?.futures) || !Array.isArray(scope.option_expiries)) throw new Error('Instrument master unavailable');
      scope.futures = scope.futures.filter(contract => contract.expiry >= today);
      scope.option_expiries = scope.option_expiries.filter(expiry => expiry >= today);
    }
    return cached;
  }
  const master = JSON.parse(Utilities.ungzip(response.getBlob()).getDataAsString());
  const catalogue = { day: today, indices: {} };

  for (const symbol of Object.keys(CONFIG.indices)) {
    const underlyingKey = CONFIG.indices[symbol];
    const futures = master
      .filter(x => x.underlying_key === underlyingKey && x.instrument_type === 'FUT')
      .map(x => ({
        instrument_key: x.instrument_key,
        expiry: typeof x.expiry === 'number' ? day_(new Date(x.expiry)) : String(x.expiry).slice(0, 10),
        trading_symbol: x.trading_symbol
      }))
      .filter(x => x.expiry >= today)
      .sort((a, b) => a.expiry.localeCompare(b.expiry))
      .slice(0, 3);

    if (futures.length < 2) {
      throw new Error('Futures contracts unavailable for ' + symbol);
    }
    const contracts = api_('/v2/option/contract', { instrument_key: underlyingKey });
    const maxExpiry = futures[futures.length - 1].expiry;
    let dates = [...new Set(contracts.map(x => String(x.expiry).slice(0, 10)))]
      .filter(x => x >= today && x <= maxExpiry)
      .sort();
    if (symbol === 'BANKNIFTY') {
      dates = dates.filter(x => futures.some(f => f.expiry === x));
    }
    if (!dates.length) {
      throw new Error('No option expiries for ' + symbol);
    }
    const lotSizes = {};
    for (const contract of contracts) {
      const expiry = String(contract.expiry).slice(0, 10);
      if (!dates.includes(expiry)) continue;
      const size = contract.lot_size;
      if (!Number.isInteger(size) || size <= 0 || (expiry in lotSizes && lotSizes[expiry] !== size)) {
        lotSizes[expiry] = null;
      } else {
        lotSizes[expiry] = size;
      }
    }
    catalogue.indices[symbol] = {
      option_lot_sizes: lotSizes,
      futures: futures,
      option_expiries: dates
    };
  }
  properties.setProperty('CATALOGUE', JSON.stringify(catalogue));
  return catalogue;
}

/**
 * Determines whether a given date is open, closed, or a special session.
  * NSE/FAOP/74467 and the December 2026 CAS rules define regular F&O hours.
   */
function regularCloseMinutes_(day) {
  return day < '2026-08-03' ? 930 : day < '2026-12-07' ? 940 : 945;
}

function indexExpiryMillis_(day) {
  // From Dec 7 expiring index contracts cease at 15:30 while the segment stays open.
  const mins = day >= '2026-12-07' ? 930 : regularCloseMinutes_(day);
  return Date.parse(day + 'T00:00:00+05:30') + mins * 60000;
}

function regularWindowLabel_(day) {
  const end = regularCloseMinutes_(day);
  return '09:15-' + Math.floor(end / 60) + ':' + String(end % 60).padStart(2, '0');
}

function calendarSpecial_(calendar, day) {
  const entry = calendar && calendar.special && calendar.special[day];
  if (!entry) return null;
  return {
    startMins: minute_(new Date(entry.start_time)), endMins: minute_(new Date(entry.end_time)),
    eodStartMins: minute_(new Date(entry.end_time)) + 5, eodEndMins: CONFIG.eodEndMins, label: 'Broker NFO special session'
  };
}

// Retain the last annual release verified against both official exchange lists.
function publishedNfoYear_(properties, year) {
  const cached = readJsonProperty_(properties, 'PUBLISHED_NFO_YEAR', {});
  if (cached.year === year && cached.retryAt > Date.now()) return cached.record;
  let record = cached.year === year ? cached.record : null;
  try {
    const response = UrlFetchApp.fetch('https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/exchange-calendar.json', {
      muteHttpExceptions:true, followRedirects:false, timeoutSeconds:8
    });
    const body = response.getResponseCode() === 200 && JSON.parse(response.getContentText());
    const candidate = body?.schema === 1 && body.verified_through >= Number(year) && body.years?.[year];
    const inYear = day => typeof day === 'string' && day.length === 10 && day.startsWith(year+'-') && /^\d{4}-\d{2}-\d{2}$/.test(day);
    if (candidate && Array.isArray(candidate.closed) && candidate.closed.length >= 10 && candidate.closed.length <= 30 &&
        candidate.closed.every(inYear) && inYear(candidate.muhurat)) record = candidate;
  } catch (_) { /* Keep the last verified release during a publishing outage. */ }
  properties.setProperty('PUBLISHED_NFO_YEAR', JSON.stringify({year, record, retryAt:Date.now()+6*3600000}));
  return record;
}

// Future broker timetable rows can still be provisional. Verify today's NFO only.
function datedNfoWindow_(properties, targetDay) {
  if (targetDay !== day_(new Date())) return null;
  const cached = readJsonProperty_(properties, 'DATED_NFO_TIMING', null);
  if (cached?.day === targetDay && (cached.window || cached.retryAt > Date.now())) return cached.window;
  const key = 'DATED_NFO_TIMING';
  properties.setProperty(key, JSON.stringify({day:targetDay, retryAt:Date.now()+300000, window:null}));
  try {
    const response = UrlFetchApp.fetch('https://api.upstox.com/v2/market/timings/' + targetDay, {
      headers:{Accept:'application/json'}, muteHttpExceptions:true, followRedirects:false, timeoutSeconds:8
    });
    if (response.getResponseCode() !== 200) return null;
    const body = JSON.parse(response.getContentText());
    if (body.status !== 'success' || !Array.isArray(body.data)) return null;
    const rows = body.data.filter(row => row.exchange === 'NFO').sort((a,b)=>a.start_time-b.start_time);
    if (!rows.length) return null;
    const windows = [];
    for (const {start_time:from, end_time:to} of rows) {
      if (!Number.isSafeInteger(from) || !Number.isSafeInteger(to) || to <= from ||
          day_(new Date(from)) !== targetDay || day_(new Date(to)) !== targetDay) return null;
      const startMins = minute_(new Date(from)), endMins = minute_(new Date(to));
      if (endMins <= startMins || (windows.length && startMins <= windows[windows.length-1].endMins)) return null;
      windows.push({startMins, endMins});
    }
    const start = rows[0].start_time, startMins = windows[0].startMins, endMins = windows[windows.length-1].endMins;
    const weekday = Number(Utilities.formatDate(new Date(start), CONFIG.timeZone, 'u'));
    const special = weekday > 5 || startMins !== CONFIG.regularStartMins || endMins !== regularCloseMinutes_(targetDay);
    const window = {closed:false, special, startMins, endMins, eodStartMins:endMins+5,
      eodEndMins:CONFIG.eodEndMins, label:'Dated broker NFO session', dated:true};
    if (windows.length > 1) window.windows = windows;
    properties.setProperty(key, JSON.stringify({day:targetDay, window}));
    return window;
  } catch (_) { return null; }
}

// Keep one daily expiry clock while skipping intervals without trading.
function nfoSlot_(window, minute) {
  let offset = 0;
  for (const span of window.windows || [window]) {
    if (minute >= span.startMins && minute <= span.endMins) return offset + minute - span.startMins;
    offset += span.endMins - span.startMins + 1;
  }
  return -1;
}

function marketWindow_(dateObj) {
  const properties = props_();
  const targetDay = day_(dateObj);
  const year = targetDay.slice(0, 4);
  const weekday = Number(Utilities.formatDate(dateObj, CONFIG.timeZone, 'u')); // 1=Mon..7=Sun

  let customSpecial = {};
  try {
    customSpecial = JSON.parse(properties.getProperty('SPECIAL_SESSIONS_JSON') || '{}');
  } catch (e) { }
  const configuredSpecial = customSpecial[targetDay] || SPECIAL_SESSIONS[targetDay];
  if (configuredSpecial) {
    return {
      closed: false,
      special: true,
      label: configuredSpecial.label || 'Special Session',
      startMins: Number(configuredSpecial.startMins || 555),
      endMins: Number(configuredSpecial.endMins || regularCloseMinutes_(targetDay)),
      eodStartMins: Number(configuredSpecial.eodStartMins || 975),
      eodEndMins: Number(configuredSpecial.eodEndMins || 1320)
    };
  }

  const todayStr = targetDay;
  let calendar = readJsonProperty_(properties, 'MARKET_CALENDAR', null);
  const healthy = calendar?.year === year && calendar.checked === todayStr && Array.isArray(calendar.closed) && calendar.special;
  const lastFailure = Number(properties.getProperty('MARKET_CALENDAR_RETRY_AT') || 0);
  if (!healthy && (!lastFailure || Date.now() >= lastFailure)) {
    let refreshed = false;
    try {
      const response = UrlFetchApp.fetch('https://api.upstox.com/v2/market/holidays', {
        headers: {
          Accept: 'application/json',
          Authorization: 'Bearer ' + properties.getProperty('UPSTOX_TOKEN')
        },
        muteHttpExceptions: true,
        followRedirects: false,
        timeoutSeconds: 8
      });
      if (response.getResponseCode() === 200) {
        const body = JSON.parse(response.getContentText());
        if (body.status === 'success' && Array.isArray(body.data) && body.data.some(r =>
          String(r.date).startsWith(year + '-') && ((r.closed_exchanges || []).includes('NFO') ||
            (r.open_exchanges || []).some(e => e.exchange === 'NFO')))) {
          calendar = {
            year: year,
            checked: todayStr,
            special: Object.fromEntries(body.data.flatMap(r => {
              const nfo = (r.open_exchanges || []).find(e => e.exchange === 'NFO');
              if (!nfo || !/^\d{4}-\d{2}-\d{2}$/.test(r.date) || !r.date.startsWith(year)) return [];
              const start = timestampMillis_(nfo.start_time), end = timestampMillis_(nfo.end_time);
              if (!(end > start) || day_(new Date(start)) !== r.date || day_(new Date(end)) !== r.date) return [];
              return [[r.date, { start_time: start, end_time: end }]];
            })),
            closed: body.data
              .filter(r => (
                r.date && r.date.startsWith(year) &&
                r.holiday_type === 'TRADING_HOLIDAY' &&
                (r.closed_exchanges || []).includes('NFO') &&
                !(r.open_exchanges || []).some(e => e.exchange === 'NFO')
              ))
              .map(r => r.date)
          };
          properties.setProperty('MARKET_CALENDAR', JSON.stringify(calendar));
          refreshed = true;
        }
      }
    } catch (err) { }
    if (refreshed && lastFailure) properties.deleteProperty('MARKET_CALENDAR_RETRY_AT');
    if (!refreshed) properties.setProperty('MARKET_CALENDAR_RETRY_AT', String(Date.now() + 5 * 60000));
  }

  const saved = calendar?.year === year && Array.isArray(calendar.closed) &&
    Number.isFinite(Date.parse(calendar.checked)) && calendar.checked <= targetDay ? calendar : null;
  const annual = NSE_FO_HOLIDAYS[year] ? null : publishedNfoYear_(properties, year);
  const exchangeHolidays = NSE_FO_HOLIDAYS[year] || annual?.closed || [];
  // A saved full-year calendar keeps announced dates through a failed refresh.
  // Fresh broker dates can include additional closures issued after the annual circular.
  const special = calendarSpecial_(saved, targetDay);
  if (special) return Object.assign({ closed: false, special: true }, special);
  if (annual?.muhurat === targetDay) {
    return datedNfoWindow_(properties, targetDay) || {closed:true, special:false, label:'Market calendar unavailable'};
  }
  if (saved?.closed.includes(targetDay) || exchangeHolidays.includes(targetDay)) {
    return { closed: true, special: false, label: 'Trading Holiday' };
  }

  const dated = datedNfoWindow_(properties, targetDay);
  if (dated?.windows || dated?.special) return dated;
  if (!NSE_FO_HOLIDAYS[year]) {
    if (dated) return dated;
    if (!annual) return { closed: true, special: false, label: 'Market calendar unavailable' };
  }
  if (weekday > 5) return { closed: true, special: false, label: saved?.checked === targetDay ? 'Weekend' : 'Market calendar unavailable' };
  return {
    closed: false,
    special: false,
    label: 'Regular session ' + regularWindowLabel_(targetDay) + ' IST',
    startMins: CONFIG.regularStartMins, // 555 (09:15 IST)
    endMins: regularCloseMinutes_(targetDay),
    eodStartMins: regularCloseMinutes_(targetDay) + 5,
    eodEndMins: CONFIG.eodEndMins       // 1320 (22:00 IST)
  };
}

function marketClosed_(now) {
  const session = marketWindow_(now);
  if (session.label === 'Market calendar unavailable') {
    props_().setProperty('COLLECTOR_STATUS', 'Calendar unavailable; capture paused');
    throw new Error('Market calendar unavailable; retry next trigger');
  }
  return session.closed;
}

function publishedClosingRisk_(values) {
  const days = {};
  for (const [key, value] of Object.entries(values)) {
    if (!key.startsWith('CLOSING_HV_')) continue;
    try { Object.assign(days, JSON.parse(value)); } catch (err) { }
  }
  return days;
}

function dailyIndexCutoff_(day) {
  return new Date(Date.parse(day + 'T00:00:00Z') - 365 * 86400000).toISOString().slice(0, 10);
}

function publishedDailyHistory_(properties, day, values) {
  values = values || properties.getProperties();
  const latest = JSON.parse(values.LAST_SNAPSHOT || '{}').daily_rows || {};
  const cutoff = dailyIndexCutoff_(day);
  const result = {};
  for (const symbol of Object.keys(CONFIG.indices)) {
    const days = {};
    for (const key of Object.keys(values)) {
      if (!key.startsWith('DAILY_IV_' + symbol + '_')) continue;
      try { Object.assign(days, JSON.parse(values[key])); } catch (err) { }
    }
    if (latest[symbol]) days[latest[symbol].d] = latest[symbol];
    result[symbol] = Object.keys(days).filter(d => d >= cutoff && d <= day).sort().map(d => days[d]);
  }
  return result;
}

function attachStraddleAnchors_(report, properties) {
  const stored = readJsonProperty_(properties, 'SESSION_STRADDLE_ANCHORS', null);
  const prior = stored && stored.day === report.day ? stored.strikes : {};
  const strikes = Object.assign({}, prior);
  let changed = false;
  for (const rec of report.records) {
    if (!/^(NIFTY|BANKNIFTY)\|\d{4}-\d{2}-\d{2}$/.test(rec.label) || !Array.isArray(rec.data)) continue;
    if (!(strikes[rec.label] > 0)) {
      // A partial market capture cannot establish a new anchor.
      if (report.errors.length || report.pending.length) continue;
      const spot = Number(rec.data[0]?.underlying_spot_price);
      const listed = rec.data.map(row => Number(row.strike_price)).filter(k => Number.isFinite(k) && k > 0);
      if (!(spot > 0) || !listed.length) continue;
      strikes[rec.label] = listed.reduce((a, b) => Math.abs(a - spot) === Math.abs(b - spot) ? Math.min(a, b)
        : Math.abs(a - spot) < Math.abs(b - spot) ? a : b);
      changed = true;
    }
    rec.straddle_anchor_strike = strikes[rec.label];
  }
  if (changed) properties.setProperty('SESSION_STRADDLE_ANCHORS', JSON.stringify({ day: report.day, strikes }));
}

function quoteStrikes_(rec) {
  const [sym] = rec.label.split('|');
  const rows = rec.data, step = sym === 'NIFTY' ? 50 : 100;
  const spot = Number(rows[0] && rows[0].underlying_spot_price);
  const atm = Math.round(spot / step) * step;
  const strikes = new Set();
  if (rec.straddle_anchor_strike > 0) strikes.add(rec.straddle_anchor_strike);
  // Dense near ATM, then sparse wings. Delta brackets below use observed broker data.
  for (const distance of [0, 1, 2, 3, 4, 5, 7, 10]) {
    strikes.add(atm - distance * step);
    strikes.add(atm + distance * step);
  }
  for (const side of ['call_options', 'put_options']) {
    const sign = side === 'call_options' ? 1 : -1;
    const candidates = rows.map(r => ({
      k: Number(r.strike_price), d: sign * Number(r[side]?.option_greeks?.delta),
      iv: Number(r[side]?.option_greeks?.iv)
    })).filter(r => r.d > 0 && r.d < 1 && r.iv > 0);
    for (const target of [.10, .25]) {
      for (const pool of [candidates, candidates.filter(r => (r.k - spot) * sign > 0)]) {
        let lower = -Infinity, upper = Infinity;
        for (const r of pool) {
          if (r.d <= target) lower = Math.max(lower, r.d);
          if (r.d >= target) upper = Math.min(upper, r.d);
        }
        for (const r of pool) if (r.d === lower || r.d === upper) strikes.add(r.k);
      }
    }
  }
  return strikes;
}

function enrichSnapshotInputs_(report, started, fullDepth) {
  report.input_diagnostics = [];
  const requests = [];
  const chains = report.records.filter(r => /^(NIFTY|BANKNIFTY)\|\d{4}-\d{2}-\d{2}$/.test(r.label) && Array.isArray(r.data));
  const options = [];
  const keys = new Set();
  // Widen the front option chain at the frozen entry and scheduled intraday exit clocks.
  const decisionMinute = !fullDepth && [560, 565, 915].includes(minute_(new Date(started)));
  for (const rec of chains) {
    const [symbol, expiry] = rec.label.split('|');
    const front = report.catalogue?.indices?.[symbol]?.option_expiries?.[0];
    const selected = fullDepth || (decisionMinute && expiry === front) ? null : quoteStrikes_(rec);
    for (const row of rec.data) {
      if (selected && !selected.has(Number(row.strike_price))) continue;
      for (const side of ['call_options', 'put_options']) {
        const option = row[side];
        if (option && option.instrument_key) {
          options.push(option);
          keys.add(option.instrument_key);
        } else report.input_diagnostics.push({ item: rec.label, reason: 'Missing option instrument key' });
      }
    }
  }
  // Apps Script URLs have a 2 KB limit, tighter than Upstox's 500-key limit.
  let batch = [];
  let encodedLength = 0;
  keys.forEach(key => {
    const keyLength = encodeURIComponent(key).length;
    // Each comma contributes three URL characters (%2C).
    if (batch.length && (batch.length >= 500 || encodedLength + 3 + keyLength > 1700)) {
      requests.push({ label: 'option_quotes:' + requests.length, path: '/v2/market-quote/quotes', params: { instrument_key: batch.join(',') } });
      batch = [];
      encodedLength = 0;
    }
    encodedLength += (batch.length ? 3 : 0) + keyLength;
    batch.push(key);
  });
  if (batch.length) requests.push({ label: 'option_quotes:' + requests.length, path: '/v2/market-quote/quotes', params: { instrument_key: batch.join(',') } });
  const quotes = new Map();
  // Standard market-data APIs permit 50 requests/second. Keep headroom and
  // space group starts even when the preceding fetch completes in under a second.
  let previousGroupStarted = null;
  for (let offset = 0; offset < requests.length; offset += 40) {
    if (previousGroupStarted !== null) {
      const remaining = 1000 - (Date.now() - previousGroupStarted);
      if (remaining > 0) Utilities.sleep(remaining);
    }
    if (Date.now() - started > CAPTURE_SAFE_DEADLINE_MS - 15000) throw new Error('Snapshot enrichment time budget exhausted');
    previousGroupStarted = Date.now();
    const results = apiAll_(requests.slice(offset, offset + 40));
    results.forEach(res => {
      try {
        if (res.error) throw new Error(res.error);
        Object.values(res.data || {}).forEach(q => { if (q && q.instrument_token) quotes.set(q.instrument_token, q); });
      } catch (err) {
        report.input_diagnostics.push({ item: res.label, reason: safeError_(err) });
      }
    });
    if (results.some(r => r.error === 'Broker HTTP 429')) break;
  }
  options.forEach(option => {
    // Keep the original response for archive consumers, including prev_oi and close_price.
    option.chain_market_data = option.market_data;
    const q = quotes.get(option.instrument_key);
    if (!q || !Number.isFinite(timestampMillis_(q.timestamp))) {
      option.market_data = {}; // Withhold a book whose source time is unknown.
      report.input_diagnostics.push({ item: option.instrument_key, reason: 'Missing full quote or feed timestamp' });
      return;
    }
    const buy = q.depth && q.depth.buy && q.depth.buy[0] || {};
    const sell = q.depth && q.depth.sell && q.depth.sell[0] || {};
    option.market_data = Object.assign({}, option.chain_market_data, {
      ltp: q.last_price, bid_price: buy.price, ask_price: sell.price, bid_qty: buy.quantity, ask_qty: sell.quantity,
      volume: q.volume, oi: q.oi, quote_timestamp: q.timestamp, last_trade_time: q.last_trade_time,
      quote_source: 'Upstox /v2/market-quote/quotes'
    });
  });
  chains.forEach(rec => {
    rec.chain_retrieved_at = rec.retrieved_at;
    rec.retrieved_at = new Date().toISOString();
    if (!captureQuoteFresh_(rec.chain_retrieved_at, rec.retrieved_at)) {
      report.input_diagnostics.push({ item: rec.label, reason: 'Option-chain Greeks became stale during quote enrichment' });
    }
  });
}

// A failed fetchAll can throw before producing any per-request results.
// Retry only a transient transport failure with room left in the original minute.
function snapshotBatch_(requests, started) {
  try {
    return apiAll_(requests);
  } catch (error) {
    const message = String(error?.message || '');
    const transient = /timeout|timed out|connection (?:reset|closed)|network error|address unavailable|service unavailable|temporarily unavailable/i.test(message);
    const denied = /quota|limit exceeded|too many|authorization|permission|401|403|429|token/i.test(message);
    const remaining = Math.min(started + CAPTURE_SAFE_DEADLINE_MS,
      started - started % 60000 + 60000) - Date.now();
    if (!transient || denied || remaining < 15000) throw error;
    Utilities.sleep(250);
    return apiAll_(requests);
  }
}

function captureReceipt_(report) {
  return JSON.stringify({
    day: report.day,
    target_day: report.target_day || report.day,
    status: report.status,
    file_id: report.file_id,
    retrieved_at: report.retrieved_at,
    enrichment_status: report.enrichment_status,
    seconds: report.total_seconds,
    fetch_seconds: report.fetch_seconds,
    archive_seconds: report.archive_seconds,
    errors: report.errors,
    pending: report.pending
  });
}

function capture_(mode, deferReceipt = false) {
  if (!['snapshot', 'test'].includes(mode)) throw new Error('Unsupported capture mode');
  const started = Date.now();
  const now = new Date();
  const today = day_(now);
  const properties = props_();

  const report = {
    schema: 1,
    capture_profile: 'minute_snapshots_only',
    provider: 'Upstox',
    day: today,
    mode: mode,
    retrieved_at: now.toISOString(),
    status: 'partial',
    records: [],
    errors: [],
    pending: []
  };

  let stage = 'session';
  try {
    if (mode === 'snapshot') {
      const session = marketWindow_(now);
      if (session.closed) throw new Error('NFO session is closed');
      if (session.windows && nfoSlot_(session,minute_(now)) < 0) throw new Error('NFO session break');
      if (session.dated) report.nfo_window = {day:today, startMins:session.startMins, endMins:session.endMins,
        ...(session.windows ? {windows:session.windows} : {})};
      report.nfo_session_validated = true;
    }
    stage = 'catalogue';
    const catalogue = catalogue_(now);
    const dated = report.nfo_window;
    const cutoff = dated ? Date.parse(today+'T00:00:00+05:30') +
      (dated.startMins === CONFIG.regularStartMins ? Math.min(930,dated.endMins) : dated.endMins) * 60000
      : indexExpiryMillis_(today);
    if (today >= '2026-12-07' && started >= cutoff && (dated || !marketWindow_(now).special)) {
      for (const idx of Object.values(catalogue.indices)) {
        idx.option_expiries = idx.option_expiries.filter(expiry => expiry > today);
        idx.futures = idx.futures.filter(f => f.expiry > today);
        if (idx.option_lot_sizes) delete idx.option_lot_sizes[today];
      }
    }
    report.catalogue = catalogue;
    if (catalogue.day !== today) {
      report.errors.push({item:'catalogue', reason:'Instrument catalogue not verified for this session',
        catalogue_day:catalogue.day || null});
    }
    const keys = Object.values(CONFIG.indices).concat(['NSE_INDEX|India VIX']);
    Object.values(catalogue.indices).forEach(idx => {
      idx.futures.forEach(f => keys.push(f.instrument_key));
    });

    const requests = [{ label: 'quotes', path: '/v2/market-quote/quotes', params: { instrument_key: keys.join(',') } }];
    Object.keys(catalogue.indices).forEach(symbol => {
      catalogue.indices[symbol].option_expiries.forEach(expiry => {
        requests.push({
          label: symbol + '|' + expiry,
          path: '/v2/option/chain',
          params: {
            instrument_key: CONFIG.indices[symbol],
            expiry_date: expiry
          }
        });
      });
    });

    stage = 'quotes and chains';
    const responses = mode === 'snapshot' ? snapshotBatch_(requests, started) : apiAll_(requests);
    const batchReceivedAt = new Date().toISOString();
    // Apply a rate-limit signal to this whole invocation, even if a 5xx was listed first.
    let throttled = responses.some(res => res.error === 'Broker HTTP 429');
    // One probe for a batch-wide outage. Keep the existing recovery of isolated failures.
    let outage = responses.length > 1 && responses.every(res => /^Broker HTTP 5\d\d$/.test(res.error));
    let probeFailed = false;
    for (const res of responses) {
      if (Date.now() - started > CAPTURE_SAFE_DEADLINE_MS) {
        report.errors.push({ item: res.label, reason: 'Runtime budget exhausted' });
        continue;
      }

      let data = res.data;
      let receivedAt = res.receivedAt || batchReceivedAt;
      if (res.error) {
        if (probeFailed || throttled || res.error === 'Broker HTTP 401' || res.error === 'Broker HTTP 403' || res.error === 'API fallback time budget exhausted') {
          report.errors.push({ item: res.label, reason: res.error });
          continue;
        }
        // api_ can spend up to about 31 seconds retrying.  Do not start a
        // fallback retry late in the run and risk Apps Script's 6-minute cap.
        if (Date.now() - started > CAPTURE_SAFE_DEADLINE_MS - 35000) {
          report.errors.push({ item: res.label, reason: 'Retry budget exhausted' });
          continue;
        }
        try {
          data = api_(res.path, res.params, !outage);
          outage = false;
          receivedAt = new Date().toISOString();
        } catch (retryErr) {
          if (outage) probeFailed = true;
          if (retryErr.message === 'Broker HTTP 429') throttled = true;
          report.errors.push({ item: res.label, reason: safeError_(retryErr) });
          continue;
        }
      }

      try {
        if (res.label === 'quotes') {
          if (!data || typeof data !== 'object' || Array.isArray(data)) {
            throw new Error('Invalid quote response');
          }
          const returnedTokens = new Set(Object.values(data).map(q => q.instrument_token));
          if (keys.some(k => !returnedTokens.has(k))) {
            throw new Error('Incomplete quote response');
          }
          if (report.nfo_window && Object.values(CONFIG.indices).some(key => {
            const quote = Object.values(data).find(q => q.instrument_token === key);
            return !captureQuoteFresh_(quote?.timestamp);
          })) throw new Error('No fresh index quotes for dated session');
        } else if (res.path === '/v2/option/chain') {
          if (!Array.isArray(data) || !data.length) {
            throw new Error('Invalid option-chain response');
          }
          if (data.some(r => !r || r.expiry !== res.params.expiry_date || r.underlying_key !== res.params.instrument_key || !Number.isFinite(Number(r.underlying_spot_price)) || Number(r.underlying_spot_price) <= 0)) {
            throw new Error('Wrong option expiry');
          }
        }

        report.records.push({
          label: res.label,
          retrieved_at: receivedAt,
          data: data
        });

      } catch (err) {
        report.errors.push({ item: res.label, reason: safeError_(err) });
      }
    }

    if (mode === 'snapshot') {
      try {
        attachStraddleAnchors_(report, properties);
        if (throttled) report.input_diagnostics = [{item:'enrichment',reason:'Broker HTTP 429'}];
        else enrichSnapshotInputs_(report, started, properties.getProperty('OPTION_QUOTE_DEPTH') === 'full');
        report.enrichment_status = report.input_diagnostics.length ? 'partial' : 'complete';
      } catch (err) {
        report.enrichment_status = 'failed';
        report.input_diagnostics = (report.input_diagnostics || []).concat([{ item: 'enrichment', reason: safeError_(err) }]);
      }
    }
    report.status = (report.errors.length || report.pending.length) ? 'partial' : 'complete';
  } catch (err) {
    report.errors.push({ item: stage, reason: snapshotError_(err) });
  }

  report.started_at = now.toISOString();
  report.fetch_seconds = (Date.now() - started) / 1000;
  // Session gates use the completed capture time; per-instrument event times
  // remain separate and are validated before entry or MTM.
  report.retrieved_at = new Date().toISOString();
  if (mode === 'snapshot') report.option_book_coverage = verifiedBookLegCounts_(report);

  const archiveStarted = Date.now();
  const fileName = (report.target_day || today) + '_' + mode + '_' + Utilities.formatDate(now, CONFIG.timeZone, 'HHmmss') + '_' + report.status;
  const fileId = save_(fileName, report);
  report.archive_seconds = (Date.now() - archiveStarted) / 1000;
  report.file_id = fileId;
  report.total_seconds = (Date.now() - started) / 1000;

  if (!deferReceipt) properties.setProperty('LAST_' + mode.toUpperCase(), captureReceipt_(report));

  if (mode === 'test' && report.status === 'complete') properties.setProperty('SUCCESS_TEST', today);

  console.log(JSON.stringify({
    mode: mode,
    status: report.status,
    seconds: report.total_seconds,
    records: report.records.length,
    errors: report.errors,
    pending: report.pending,
    file_id: fileId
  }));

  return report;
}

// Hour-sized properties keep a full expiry session below the per-value storage limit.
function expiryMinuteUpdates_(properties, report) {
  const updates = {};
  if (report.mode !== 'snapshot' || report.status !== 'complete') return updates;
  const end = Date.parse(report.retrieved_at);
  for (const [symbol,key] of Object.entries(CONFIG.indices)) {
    if (!report.catalogue?.indices?.[symbol]?.option_expiries?.includes(report.day)) continue;
    const records = report.records.filter(r => r.label === symbol+'|'+report.day);
    if (records.length !== 1) continue;
    const rec = records[0], at = Date.parse(rec.chain_retrieved_at || rec.retrieved_at);
    if (!(at <= end && end-at <= 120000) || day_(new Date(at)) !== report.day || !Array.isArray(rec.data)) continue;
    // Match ExpiryChain.atmIndex. Use the actual listing grid for this expiry.
    const spot = rec.data[0]?.underlying_spot_price;
    if (!Number.isFinite(spot) || spot <= 0 || rec.data.some(r => r?.underlying_spot_price !== spot)) continue;
    const chain = rec.data.slice().sort((a,b) => a.strike_price-b.strike_price);
    if (chain.some((r,i) => r.expiry !== report.day || r.underlying_key !== key ||
        !Number.isFinite(r.strike_price) || r.strike_price <= 0 || (i && r.strike_price === chain[i-1].strike_price))) continue;
    const hi = chain.findIndex(r => r.strike_price >= spot);
    if (hi < 0) continue;
    let atm = chain[hi];
    if (atm.strike_price !== spot) {
      if (!hi) continue;
      const lo = chain[hi-1], gap = atm.strike_price-lo.strike_price;
      if (chain.some((r,i) => i && r.strike_price-chain[i-1].strike_price < gap)) continue;
      if (spot-lo.strike_price <= atm.strike_price-spot) atm = lo;
    }
    const ids = [atm.call_options?.instrument_key, atm.put_options?.instrument_key];
    const identified = ids.every(id => typeof id === 'string' && id.trim()) && ids[0].trim() !== ids[1].trim();
    const call = atm.call_options?.option_greeks?.iv, put = atm.put_options?.option_greeks?.iv;
    const iv = identified && Number.isFinite(call) && call > 0 && Number.isFinite(put) && put > 0 ? (call+put)/2 : null;
    const time = new Date(at), name = 'EXPIRY_IV_'+symbol+'_'+time.getUTCHours();
    const hour = readJsonProperty_(properties,name,null);
    const rows = hour?.day === report.day && Array.isArray(hour.rows) ? hour.rows : [];
    const slot = time.getUTCMinutes();
    if (!rows[slot] || at >= rows[slot][0]) rows[slot] = [at,atm.strike_price,iv];
    updates[name] = JSON.stringify({day:report.day,rows});
  }
  return updates;
}

function expiryMinuteHistory_(values, day, through) {
  const series = {};
  for (const [name,value] of Object.entries(values)) {
    const match = /^EXPIRY_IV_(NIFTY|BANKNIFTY)_([0-9]{1,2})$/.exec(name);
    if (!match) continue;
    let hour;
    try { hour = JSON.parse(value); } catch (_) { continue; }
    if (hour?.day !== day || !Array.isArray(hour.rows) || hour.rows.length > 60) continue;
    for (const point of hour.rows) {
      if (!Array.isArray(point) || point.length !== 3) continue;
      const [at,k,iv] = point;
      if (!(Number.isSafeInteger(at) && at > 0 && at <= through && Number.isFinite(k) && k > 0 &&
          (iv === null || Number.isFinite(iv) && iv > 0))) continue;
      if (!series[match[1]]) series[match[1]] = [];
      series[match[1]].push([at,k,iv]);
    }
  }
  for (const rows of Object.values(series)) rows.sort((a,b) => a[0]-b[0]);
  return {day,series};
}

function verifiedBookLegCounts_(report) {
  const books = {};
  for (const rec of report.records) {
    const symbol = rec.label.split('|')[0];
    if (!Object.hasOwn(CONFIG.indices, symbol) || !Array.isArray(rec.data)) continue;
    if (!books[symbol]) books[symbol] = {usable_legs:0};
    for (const row of rec.data) for (const leg of [row.call_options, row.put_options]) {
      const m = leg?.market_data;
      if (m?.quote_source === 'Upstox /v2/market-quote/quotes' && captureQuoteFresh_(m.quote_timestamp,report.retrieved_at)
          && Number(m.bid_price)>0 && Number(m.ask_price)>Number(m.bid_price) && m.bid_qty>0 && m.ask_qty>0)
        books[symbol].usable_legs++;
    }
  }
  return books;
}

function snapshotError_(err) {
  const message = String(err?.message || '');
  if (/quota|limit exceeded|too many times/i.test(message)) return 'Service quota exceeded';
  if (/timeout|timed out/i.test(message)) return 'Service timeout';
  if (/network error|connection (?:reset|closed)|address unavailable|service unavailable|temporarily unavailable/i.test(message)) return 'Service unavailable';
  return safeError_(err);
}

function safeError_(err) {
  const message = String(err.message || '');
  if (['Timestamped quote enrichment unavailable',
    'Snapshot enrichment time budget exhausted', 'Recovery archive unavailable', 'Recovery archive decode failed', 'Recovery archive unavailable or unreadable', 'Expired contract unavailable'].includes(message)) return message;
  const isWhitelisted = /^(Broker HTTP \d{3}|Empty broker data|Invalid broker JSON|Incomplete quote response|Wrong option expiry|Instrument master unavailable|(Three futures unavailable|Futures contracts unavailable) for (NIFTY|BANKNIFTY)|No option expiries for (NIFTY|BANKNIFTY)|Set UPSTOX_TOKEN in Script Properties|Invalid archive date|Invalid session date|Capture in progress|Invalid reconciliation archive|No pending EOD.*)$/.test(message);
  return isWhitelisted ? message : 'Capture failed; check permissions, network or quota';
}

function testCapture() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) {
    throw new Error('Capture already running');
  }
  try {
    const result = capture_('test');
    if (result.status !== 'complete') {
      throw new Error('Test incomplete; see sanitized execution log');
    }
  } finally {
    lock.releaseLock();
  }
}

function verifyArchive() {
  const last = JSON.parse(props_().getProperty('LAST_TEST') || 'null');
  if (!last) {
    throw new Error('Run testCapture first');
  }
  const file = DriveApp.getFileById(last.file_id);
  const record = JSON.parse(Utilities.ungzip(file.getBlob()).getDataAsString());
  if (record.status !== 'complete' || !record.records.length) {
    throw new Error('Archive verification failed');
  }
  console.log(JSON.stringify({
    verified: true,
    records: record.records.length,
    bytes: file.getSize(),
    folder_url: folder_().getUrl(),
    sharing: String(folder_().getSharingAccess())
  }));
}

function installIntradaySchedule() {
  const properties = props_();
  if (!properties.getProperty('UPSTOX_TOKEN')) {
    throw new Error('Set UPSTOX_TOKEN first');
  }
  if (!properties.getProperty('SUCCESS_TEST')) {
    throw new Error('Run successful testCapture first');
  }

  folder_();

  ensureCaptureTriggers_();

  properties.setProperty('INTERVAL_MINUTES', '1');
  properties.setProperty('SCHEDULE_MODE', 'intraday');

  console.log('Enabled: one-minute snapshots, weekdays exchange session hours; raw snapshots retained indefinitely.');
}

function ensureCaptureTriggers_() {
  const triggers = ScriptApp.getProjectTriggers();
  for (const trigger of triggers.filter(t => t.getHandlerFunction() === 'weeklyCleanup'))
    ScriptApp.deleteTrigger(trigger);
  for (const [handler, minutes] of [['scheduledCapture',1], ['scheduledWatchdog',30]]) {
    const installed = triggers.filter(t => t.getHandlerFunction() === handler);
    if (!installed.length) ScriptApp.newTrigger(handler).timeBased().everyMinutes(minutes).create();
    for (const duplicate of installed.slice(1)) ScriptApp.deleteTrigger(duplicate);
  }
}

function scheduledWatchdog() {
  return runScheduled_(watchdogWorker_);
}

function watchdogWorker_(properties) {
  const handlers = ScriptApp.getProjectTriggers().map(t => t.getHandlerFunction());
  if (!handlers.includes('scheduledCapture')) {
    ScriptApp.newTrigger('scheduledCapture').timeBased().everyMinutes(1).create();
    properties.setProperty('COLLECTOR_STATUS', 'recovered missing scheduledCapture trigger ' + new Date().toISOString());
  }
  const now = new Date();
  try {
    checkHostedMonitor_(properties, now);
  } finally {
    properties.setProperty('WATCHDOG_AT_MS', String(now.getTime()));
  }
  warnBrokerRenewal_(properties, now.getTime());
  const minute = minute_(now);
  if (minute < 420 || minute > CONFIG.eodEndMins) return;
  const session = marketWindow_(now);
  const at = Number(properties.getProperty('LAST_SNAPSHOT_AT_MS') || 0);
  if (!session.closed && (session.windows || [session]).some(w=>minute >= w.startMins + 3 && minute <= w.endMins) && now.getTime()-at > 3*60000) {
    properties.setProperty('COLLECTOR_STATUS', 'stale snapshot health alert ' + new Date().toISOString());
  }
}

// GitHub cannot report an outage of its own scheduler. A failed Google trigger
// also appears in the owner's Apps Script trigger-failure notifications.
function checkHostedMonitor_(properties, now) {
  const key = 'HOSTED_MONITOR_WATCH';
  const current = now.getTime();
  const grace = 3 * 60 * 60000;
  const state = readJsonProperty_(properties, key, {});
  let stamp = 0;
  try {
    const result = UrlFetchApp.fetch(
      'https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/capture-health.yml/runs?branch=master&status=completed&per_page=20',
      {muteHttpExceptions: true, headers: {Accept: 'application/vnd.github+json'}}
    );
    if (result.getResponseCode() === 200) {
      const runs = JSON.parse(result.getContentText()).workflow_runs;
      const automated = Array.isArray(runs) && runs.find(r =>
        r.conclusion === 'success' && (r.event === 'schedule' ||
          (r.event === 'workflow_dispatch' && r.display_title === 'Cloudflare backup' &&
            r.actor?.login === 'volatility-lab-scheduler[bot]' && r.run_attempt === 1)));
      if (automated) stamp = Date.parse(automated.created_at);
    }
  } catch (err) { /* The same grace period covers GitHub API outages. */ }
  if (stamp > 0 && stamp <= current && current - stamp <= grace) {
    if (state.since) properties.deleteProperty(key);
    return;
  }
  const since = state.since || (stamp > 0 && stamp < current ? stamp : current);
  const due = current - since >= grace && (!state.alerted || current - state.alerted >= 24 * 60 * 60000);
  if (!state.since || due) {
    properties.setProperty(key, JSON.stringify({since: since, alerted: due ? current : 0}));
  }
  if (due) throw new Error('Volatility Lab: no recent scheduled collector/dashboard health check could be verified. Check the capture-health workflow in GitHub Actions.');
}

// Use the existing minute trigger. Avoid downloading the instrument master and
// discovering both option chains during the opening snapshot.
function prepareCatalogue_(now, today, properties, start, end, started) {
  if (properties.getProperty('CATALOGUE_PREP_DAY') === today) return;
  const limit = snapshotAdmissionLimit_(runtimePolicy_(properties), start, start, end);
  if (readRuntimeBudget_(properties, 'RUNTIME_BUDGET', Date.now()).ms + (Date.now() - started) + 120000 > limit) return;
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(100)) return;
  try {
    if (properties.getProperty('CATALOGUE_PREP_DAY') === today || marketClosed_(now)) return;
    properties.setProperty('CATALOGUE_PREP_DAY', today);
    catalogue_(now);
  } catch (err) {
    // The opening worker still checks the actual catalogue date and retries if needed.
    console.warn('Pre-open catalogue: ' + snapshotError_(err));
  } finally {
    lock.releaseLock();
  }
}

// The minute trigger also covers dated evening and weekend sessions.
function scheduledCapture() {
  return runScheduled_(captureWorker_);
}

function captureWorker_(properties, started) {
  const now = new Date(started);
  const today = day_(now);
  const weekday = Number(Utilities.formatDate(now, CONFIG.timeZone, 'u'));
  const mins = minute_(now);

  // Existing installations acquire their recovery trigger on upgrade.
  if (properties.getProperty('TRIGGER_CHECK_DAY') !== today) {
    try {
      ensureCaptureTriggers_();
      properties.setProperty('TRIGGER_CHECK_DAY',today);
    } catch (err) { console.log('Capture trigger verification unavailable'); }
  }

  let customSpecial = {};
  try {
    customSpecial = JSON.parse(properties.getProperty('SPECIAL_SESSIONS_JSON') || '{}');
  } catch (e) { }
  const calendar = readJsonProperty_(properties, 'MARKET_CALENDAR', null);
  const datedTiming = readJsonProperty_(properties,'DATED_NFO_TIMING',null);
  let sp = customSpecial[today] || SPECIAL_SESSIONS[today] ||
    (calendar?.checked <= today ? calendarSpecial_(calendar, today) : null) ||
    (datedTiming?.day === today && (datedTiming.window?.windows || datedTiming.window?.special) ? datedTiming.window : null);
  const weekend = weekday > 5;
  // Refresh before selecting a window, including after a failed premarket lookup.
  // Unknown weekends can still discover an announced afternoon session.
  if (!sp && mins >= 420 && mins < CONFIG.eodEndMins &&
    (calendar?.checked !== today || !calendar.special || !NSE_FO_HOLIDAYS[today.slice(0,4)] ||
     datedTiming?.day !== today || (!datedTiming.window && Date.now() >= datedTiming.retryAt))) {
    const session = marketWindow_(now);
    if (session.special || session.dated) sp = session;
    else if (weekend && session.label === 'Market calendar unavailable' && mins >= 540) {
      const status = 'Weekend session unverified · NSE F&O calendar unavailable · ' + today;
      if (properties.getProperty('COLLECTOR_STATUS') !== status) properties.setProperty('COLLECTOR_STATUS', status);
    }
  }
  if (weekend && !sp) return;
  const snapStart = sp ? sp.startMins : CONFIG.regularStartMins;
  const snapEnd = sp ? sp.endMins : regularCloseMinutes_(today);
  if (mins >= snapStart - 6 && mins <= snapStart - 4) {
    prepareCatalogue_(now, today, properties, snapStart, snapEnd, started);
    return;
  }
  if (mins < snapStart || mins > snapEnd || (sp?.windows && nfoSlot_(sp,mins)<0)) return;
  const mode = 'snapshot';
  const policy = runtimePolicy_(properties);
  const limit = snapshotAdmissionLimit_(policy, mins, snapStart, snapEnd);
  const pauseMessage = limit < policy.snapshot_minutes * 60000
    ? 'snapshot paused to preserve runtime for later session captures (' + limit / 60000 + ' minutes). ' + today
    : mode + ' runtime admission limit reached (' + limit / 60000 + ' minutes). ' + today;
  let budget = readRuntimeBudget_(properties, 'RUNTIME_BUDGET', Date.now());
  budget.ms += Date.now() - started;
  if (budget.ms >= limit) {
    if (properties.getProperty('COLLECTOR_STATUS') !== pauseMessage) properties.setProperty('COLLECTOR_STATUS', pauseMessage);
    return;

  }

  // Avoid capture work and status writes on known closed holidays.
  if (marketClosed_(now)) return;

  // Reserve one start per real minute. Never hold the project lock during
  // broker requests, enrichment or Drive writes: a failed execution can
  // otherwise block several subsequent triggers even after it has stopped.
  const claim = Math.floor(started / 60000);
  const slotNumber = sp?.windows ? nfoSlot_(sp,mins) : mins - snapStart;
  const slot = today + '|' + slotNumber;
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1500)) {
    properties.setProperty('COLLECTOR_STATUS', 'capture overlap; retrying next minute ' + new Date().toISOString());
    return;
  }
  try {
    if (Number(properties.getProperty('CAPTURE_CLAIM_MINUTE')) >= claim ||
        properties.getProperty('LAST_SNAPSHOT_SLOT') === slot) return;
    budget = readRuntimeBudget_(properties, 'RUNTIME_BUDGET', Date.now());
    budget.ms += Date.now() - started;
    if (budget.ms >= limit) {
      properties.setProperty('COLLECTOR_STATUS', pauseMessage);
      return;
    }
    if (Math.floor(Date.now() / 60000) !== claim) return;
    properties.setProperty('CAPTURE_CLAIM_MINUTE', String(claim));
  } finally {
    lock.releaseLock();
  }

  let result, failure;
  try {
    result = capture_(mode, true);
  } catch (err) {
    failure = err;
  }
  if (!lock.tryLock(3000)) throw new Error('Snapshot publication busy');
  try {
    // A slow worker can finish after a newer worker. Preserve its raw archive,
    // but never move the desk, status or expiry history back in time.
    if (Number(properties.getProperty('CAPTURE_CLAIM_MINUTE')) !== claim) return;
    if (failure || result.status !== 'complete') {
      const details = failure ? safeError_(failure) : (result.errors || []).map(x => x.reason)
        .concat(result.pending || []).filter(Boolean).slice(0, 3).join('; ');
      const failed = {COLLECTOR_STATUS: 'failed ' + mode + ' ' + new Date().toISOString() + ' · ' + details};
      if (result) failed.LAST_SNAPSHOT = captureReceipt_(result);
      properties.setProperties(failed);
      if (failure) throw failure;
      throw new Error('Capture incomplete; sanitized details in execution log and Drive archive');
    }
    const saved = {
      LAST_SNAPSHOT: captureReceipt_(result),
      LAST_SNAPSHOT_SLOT: slot,
      LAST_SNAPSHOT_AT_MS: String(Date.now()),
      COLLECTOR_STATUS: 'snapshot complete ' + new Date().toISOString()
    };
    const previousSlot = properties.getProperty('LAST_SNAPSHOT_SLOT') || '';
    const [previousDay, previousNumber] = previousSlot.split('|');
    if (previousDay !== today) {
      properties.deleteProperty('SNAPSHOT_GAP');
      properties.deleteProperty('SNAPSHOT_GAP_DAY');
    } else if (slotNumber > Number(previousNumber) + 1) {
      saved.SNAPSHOT_GAP = previousSlot + ' to ' + slot + ' detected ' + now.toISOString();
      saved.SNAPSHOT_GAP_DAY = today;
    }
    if (result.file_id) saved.LATEST_SNAPSHOT_FILE_ID = result.file_id;
    try {
      Object.assign(saved,expiryMinuteUpdates_(properties,result));
    } catch (_) {
      console.warn('Expiry IV history unavailable for this capture');
    }
    properties.setProperties(saved);
  } finally {
    lock.releaseLock();
  }
}

function auditStatus() {
  const properties = props_();
  console.log(JSON.stringify({
    closed_today: marketClosed_(new Date()),
    sharing: String(folder_().getSharingAccess()),
    handlers: ScriptApp.getProjectTriggers().map(t => t.getHandlerFunction()),
    interval: properties.getProperty('INTERVAL_MINUTES') || '1',
    regular_window_ist: regularWindowLabel_(day_(new Date())),
    snapshot_retention_days: CONFIG.snapshotRetentionDays,
    status: properties.getProperty('COLLECTOR_STATUS'),
    last_snapshot: marketFieldsOnly_(readJsonProperty_(properties, 'LAST_SNAPSHOT', null)),
    last_eod: readJsonProperty_(properties, 'LAST_EOD', null)
  }));
}

/**
 * Public Web API endpoint for volatilitylab.in.
  * Caches responses in CacheService for 55 seconds to eliminate redundant Drive/Gzip reads.
   */
function captureIntegrity_(properties, stamp, day) {
  const capturedAt = timestampMillis_(stamp);
  return {
    status: /^snapshot complete /.test(properties.getProperty('COLLECTOR_STATUS')) ? 'complete' : 'unconfirmed',
    captured_at: stamp || null,
    age_seconds: Number.isFinite(capturedAt) ? Math.max(0, (Date.now() - capturedAt) / 1000) : null,
    snapshot_gap: properties.getProperty('SNAPSHOT_GAP_DAY') === String(day || '').slice(0, 10)
      ? 'Detected snapshot gap'
      : null,
    raw_snapshot_retention: 'indefinite'
  };
}

// Public capture reads can encounter pre-separation archives or status properties.
function marketFieldsOnly_(data) {
  if (data && typeof data === 'object') {
    for (const key of Object.keys(data)) if (key.startsWith('forward_') || ['file_id','file_name','filename','folder_id','errors','error'].includes(key)) delete data[key];
  }
  return data;
}

function doGet(e) {
  const action = e?.parameter?.action || 'latest';
  const callback = e?.parameter?.callback || '';
  const readAction = action === 'latest';
  if (callback && (!readAction || !/^[A-Za-z_$][A-Za-z0-9_$]{0,63}$/.test(callback))) {
    return ContentService.createTextOutput(JSON.stringify({ error: 'Invalid callback' })).setMimeType(ContentService.MimeType.JSON);
  }
  const respond = json => callback
    ? ContentService.createTextOutput(callback + '(' + json + ');').setMimeType(ContentService.MimeType.JAVASCRIPT)
    : ContentService.createTextOutput(json).setMimeType(ContentService.MimeType.JSON);
  try {
    const properties = props_();
    const requiredKey = properties.getProperty('WEBHOOK_KEY');
    if (requiredKey && e?.parameter?.key !== requiredKey) return respond(JSON.stringify({ error: 'Unauthorized' }));
    const cache = scriptCache_();
    if (action === 'list_days') {
      const folderId = folder_().getId();
      const days = new Set();
      let pageToken = '';

      do {
        const page = listDriveFilesPage_(folderId, pageToken, 'name desc');
        for (const f of (page.files || [])) {
          if (f.size != null && Number(f.size) === 0) continue;
          const match = COMPLETE_ARCHIVE_NAME.exec(f.name);
          if (match) days.add(match[1]);
          if (days.size === 60) break;
        }
        pageToken = page.nextPageToken;
      } while (pageToken && days.size < 60);
      return respond(JSON.stringify({
        days: Array.from(days).sort().reverse()
      }));
    }

    const requestedDay = e && e.parameter && e.parameter.day;
    if (requestedDay && action === 'latest') {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(requestedDay)) throw new Error('Invalid archive date');
      const payload = findCompleteArchive_(folder_().getId(), requestedDay);
      if (!payload) return respond(JSON.stringify({ error: 'No complete archive for ' + requestedDay }));
      return respond(JSON.stringify(marketFieldsOnly_(payload)));
    }


    if (action === 'status') {
      if (cache) {
        const cachedStatus = cache.get('DOGET_COLLECTOR_STATUS_V2');
        if (cachedStatus) {
          return ContentService.createTextOutput(cachedStatus).setMimeType(ContentService.MimeType.JSON);
        }
      }
      let triggers = [];
      try {
        triggers = ScriptApp.getProjectTriggers().map(t => t.getHandlerFunction());
      } catch (err) { }

      const ms = key => {
        const v = properties.getProperty(key);
        return /^\d{13}$/.test(v) ? v : null;
      };
      const used = readRuntimeBudget_(properties,'RUNTIME_BUDGET',Date.now()).ms;
      const limit = runtimePolicy_(properties).snapshot_minutes;
      const statusJson = JSON.stringify({
        runtime_used_ms: Number.isSafeInteger(used) && used >= 0 ? used : -1,
        runtime_limit_minutes: Number.isSafeInteger(limit) && limit > 0 ? limit : -1,
        archive_storage: archiveStorage_() === 'ok' ? 'ok' : 'unknown',
        watchdog_at_ms: ms('WATCHDOG_AT_MS'),
        mode: properties.getProperty('SCHEDULE_MODE') === 'intraday' ? 'intraday' : 'unknown',
        interval: (properties.getProperty('INTERVAL_MINUTES') || '1') === '1' ? '1' : null,
        triggers: triggers.filter(t => ['scheduledCapture','scheduledWatchdog'].includes(t)),
        last_snapshot_at_ms: ms('LAST_SNAPSHOT_AT_MS')
      });
      if (cache) {
        try { cache.put('DOGET_COLLECTOR_STATUS_V2', statusJson, CONFIG.doGetCacheSeconds); } catch (e) { }
      }
      return ContentService.createTextOutput(statusJson).setMimeType(ContentService.MimeType.JSON);
    }

    if (action === 'closing_risk') {
      return ContentService.createTextOutput(JSON.stringify(publishedClosingRisk_(properties.getProperties())))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (action !== 'latest') return respond(JSON.stringify({ error: 'Unknown data action' }));
    const fileId = properties.getProperty('LATEST_SNAPSHOT_FILE_ID');
    const last = readJsonProperty_(properties, 'LAST_SNAPSHOT', null);
    const cachedSnap = cache && fileId ? cache.get('DOGET_CAPTURE_DATA_V2_' + fileId) : null;
    const since = e?.parameter?.since;
    const matchesLast = since && fileId && last && last.file_id === fileId && last.status === 'complete'
      && last.retrieved_at === since;
    const unchanged = () => respond(JSON.stringify({
      unchanged: true, retrieved_at: since, capture_integrity: captureIntegrity_(properties, since, last.day)
    }));
    // Large snapshots exceed the response cache limit. Cache their verified timestamp separately.
    const stampKey = 'DOGET_VALIDATED_STAMP_V1_' + fileId;
    if (matchesLast && cache && cache.get(stampKey) === since) return unchanged();
    if (cachedSnap) {
      if (matchesLast && JSON.parse(cachedSnap).retrieved_at === since) return unchanged();
      return respond(cachedSnap);
    }

    let pointedFile = null;
    if (fileId) {
      try {
        pointedFile = DriveApp.getFileById(fileId);
      } catch (err) {
        // A deleted or inaccessible pointer can be recovered from the archive listing.
      }
    }
    let payload = pointedFile && pointedFile.getSize() > 0 ? readCompleteArchive_(pointedFile, true) : null;
    const fromPointer = !!payload;
    if (fromPointer) {
      if (cache && payload.retrieved_at) {
        try { cache.put(stampKey, payload.retrieved_at, CONFIG.doGetCacheSeconds); } catch (err) { }
      }
      if (matchesLast && payload.retrieved_at === since) return unchanged();
    } else {
      payload = findCompleteArchive_(folder_().getId(), null, fileId);
      if (!payload) return respond(JSON.stringify({ error: 'No snapshot files found' }));
    }
    // Older immutable archives can contain unrelated paper data. Publish market data only.
    marketFieldsOnly_(payload);
    payload.capture_integrity = captureIntegrity_(properties, payload.retrieved_at, payload.day);
    const calendar = readJsonProperty_(properties, 'MARKET_CALENDAR', null);
    if (calendar && Array.isArray(calendar.closed)) {
      payload.exchange_calendar = { year: calendar.year, closed: calendar.closed, special: calendar.special || {} };
    }
    const values = properties.getProperties();
    payload.expiry_iv_history = expiryMinuteHistory_(values,payload.day,Date.parse(payload.retrieved_at));
    payload.daily_history = publishedDailyHistory_(properties, day_(new Date()), values);

    payload.closing_risk = publishedClosingRisk_(values);
    const outStr = JSON.stringify(payload);
    if (cache && fromPointer && outStr.length < 95000) {
      try { cache.put('DOGET_CAPTURE_DATA_V2_' + fileId, outStr, CONFIG.doGetCacheSeconds); } catch (e) { }
    }
    return respond(outStr);
  } catch (err) {
    return respond(JSON.stringify({ error: 'Data temporarily unavailable' }));
  }
}

function timestampMillis_(timestamp) {
  if (typeof timestamp === 'number' && Number.isFinite(timestamp)) {

    return timestamp > 1e11 ? timestamp : timestamp * 1000;
  }
  const value = String(timestamp || '').trim();
  if (/^\d{13}$/.test(value)) return Number(value);
  if (/^\d{10}$/.test(value)) return Number(value) * 1000;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : NaN;
}

function captureQuoteFresh_(timestamp, referenceTimestamp) {
  const observed = timestampMillis_(timestamp);
  const reference = referenceTimestamp === undefined ? Date.now() : timestampMillis_(referenceTimestamp);
  if (!Number.isFinite(observed) || !Number.isFinite(reference)) return false;
  const age = reference - observed;
  return age >= 0 && age <= 120000;
}

// Decode only an expiry hint inside the owner's project. Never log tokens or payloads.
function warnBrokerRenewal_(properties, now) {
  const day = 86400000;
  const token = (properties.getProperty('UPSTOX_TOKEN') || '').trim();
  if (!token) return;
  let expires = 0;
  try {
    const payload = token.split('.')[1];
    if (payload) {
      const bytes = Utilities.base64DecodeWebSafe(payload + '='.repeat((4 - payload.length % 4) % 4));
      expires = Number(JSON.parse(Utilities.newBlob(bytes).getDataAsString()).exp) * 1000;
    }
  } catch (_) { /* An opaque token can use its provider-supplied renewal date. */ }
  if (!Number.isFinite(expires) || expires <= 0) {
    const explicit = properties.getProperty('UPSTOX_EXPIRES_ON');
    if (!explicit) return;
    expires = Date.parse(explicit + 'T00:00:00+05:30');
  }
  if (!Number.isFinite(expires) || expires > now + 35 * day) return;
  const key = 'BROKER_RENEWAL_NOTICE';
  const expiryDay = new Date(expires + 330 * 60000).toISOString().slice(0, 10);
  const [notifiedDay, last] = (properties.getProperty(key) || '').split('|');
  if (notifiedDay === expiryDay && now - Number(last) < (expires > now + 7 * day ? 7 : 1) * day) return;
  properties.setProperty(key, expiryDay + '|' + now);
  throw new Error('Volatility Lab: renew Upstox Analytics access by ' +
    expiryDay + ' IST. The minute trigger remains enabled.');
}
