-- Each binding holds just one index. The primary key is the actual receipt
-- minute (Unix milliseconds) and the dated contract, never a scheduled slot.
CREATE TABLE IF NOT EXISTS iv (
  minute INTEGER NOT NULL,
  expiry TEXT NOT NULL,
  symbol TEXT NOT NULL,
  requested_ms INTEGER NOT NULL,
  received_ms INTEGER NOT NULL,
  spot REAL NOT NULL CHECK (spot > 0),
  atm REAL NOT NULL CHECK (atm > 0),
  call_key TEXT NOT NULL,
  put_key TEXT NOT NULL,
  call_iv REAL CHECK (call_iv > 0),
  put_iv REAL CHECK (put_iv > 0),
  strikes TEXT NOT NULL CHECK (json_valid(strikes)),
  PRIMARY KEY (minute, expiry),
  CHECK (requested_ms <= received_ms AND received_ms >= minute AND received_ms < minute + 60000),
  CHECK (length(call_key) > 0 AND length(put_key) > 0 AND call_key <> put_key)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS daily (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL CHECK (json_valid(data))
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS incidents (
  minute INTEGER NOT NULL,
  stage TEXT NOT NULL,
  reason TEXT NOT NULL,
  PRIMARY KEY (minute, stage)
) WITHOUT ROWID;
