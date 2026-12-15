-- Independent short-lived cache. It can fill or fail without touching the IV archive.
CREATE TABLE IF NOT EXISTS chains (
  minute INTEGER NOT NULL, expiry TEXT NOT NULL, symbol TEXT NOT NULL,
  requested_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL, payload BLOB NOT NULL,
  PRIMARY KEY(minute,expiry), CHECK(length(payload)>0),
  CHECK(requested_ms>=minute AND received_ms>=requested_ms AND received_ms<minute+60000)
) WITHOUT ROWID;
