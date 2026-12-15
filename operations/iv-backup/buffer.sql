-- Independent short-lived cache. It can fill or fail without touching the IV archive.
CREATE TABLE IF NOT EXISTS chains (
  minute INTEGER NOT NULL, expiry TEXT NOT NULL, symbol TEXT NOT NULL,
  requested_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL, payload BLOB NOT NULL,
  PRIMARY KEY(minute,expiry), CHECK(length(payload)>0),
  CHECK(requested_ms>=minute AND received_ms>=requested_ms AND received_ms<minute+60000)
) WITHOUT ROWID;

-- One timestamped response per expiry, plus a separate index/futures group.
-- Keep historical chain-only rows intact when adding this table.
CREATE TABLE IF NOT EXISTS books (
  minute INTEGER NOT NULL, label TEXT NOT NULL, symbol TEXT NOT NULL,
  requested_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL,
  expected INTEGER NOT NULL, received INTEGER NOT NULL, fresh INTEGER NOT NULL,
  usable INTEGER NOT NULL, payload BLOB NOT NULL,
  PRIMARY KEY(minute,label), CHECK(length(payload)>0),
  CHECK(expected>0 AND received<=expected AND fresh<=received AND usable<=fresh),
  CHECK(requested_ms>=minute AND received_ms>=requested_ms AND received_ms<minute+60000)
) WITHOUT ROWID;
