# Overnight staging retention

The private `vl-eod-retention` Worker is the only writer that expires staging rows. Capture and export do not dispatch cleanup. Keep the existing 19:00–22:59 UTC trigger (00:30–04:29 IST). No broker, public endpoint, Drive credential or deployment token is needed at runtime.

## Missed starts

Each lane advances one segment per successful visit. Delayed, skipped or duplicate invocations cannot jump over unvisited work. In a 391-minute session the two lanes have 44 and 42 spare starts respectively. Each invocation still spends at most one original visit per lane. The cursor is held in the existing daily record, with one additional confirmation write per visit. The record advances even on an unsealed or unverified segment, which remains protected.

Activate between windows. A pre-upgrade or invalid cursor stops the lane for investigation. A crash before release leaves the lock closed. The worker never crosses into a different target date to retry. An outage beyond the spare capacity requires the independent read-only report and a separately reviewed recovery.

## Safety rules

Each tick serves two independent groups. The first alternates NIFTY and SENSEX, four original minutes per visit. The second rotates BANKNIFTY, FINNIFTY and MIDCPNIFTY, six minutes per visit. Each symbol can cover up to 480 minutes in the same four hours. The target is the date six calendar days before the local run. A second check enforces strict age greater than five days. Dates before 17 December 2026 have no eligible sealed export.

Require the complete receipt, original session clock, listed dates and exact SHA-256 and byte size of the reconstructed Drive manifest. Skip incomplete chain or book groups by block. A missing IV side never authorizes a synthetic price. Exclude same-day contracts from the expiry cutoff. Deletion uses a symbol and both primary-key columns on temporary buffers only. Each minute has at most nine chains and ten book labels. No range deletes, unverified backfill, IV mutation or original file changes are permitted. The seal proves a previous verified upload.

Before the first deletion in each covered visit, the private `ARCHIVE_READBACK` binding asks only `vl-d1-continuity`'s `ArchiveReadback` entrypoint to re-read those Drive files. It checks the existing restricted folder, private ownership, unambiguous names, size and SHA-256. It then reads the entire manifest and every selected part and verifies their bytes. The reply must match the current request nonce, minute, symbol and ordered hashes. The readback deadline is 45 seconds into that minute. The final expiry and local transaction checks still apply. No Drive secret or data crosses into the retention Worker.

A missing, changed, inaccessible, ambiguous or late Drive copy records `archive hold` and preserves every row of that visit. A readback failure makes that scheduled invocation report an error. A confirmed cursor can move to the next visit, preventing an unavailable copy from blocking unrelated symbols. Check the overnight observer and actual remaining staging capacity. Never assume a successful previous tick authorizes a later removal. Drive and D1 cannot commit atomically, so keep independent restore checks for changes after verification.

Before each visit a conditional claim updates one isolated operational record in NIFTY daily under `retention/v2/<target>/<group>`. A repeated tick cannot claim twice. An invalid local D1 proof or excessive cost before release holds that group for the window. A saved result remains pending until the Worker verifies all removal charges. Only a conditional update of that exact result can confirm it. An unavailable acknowledgement leaves the record pending without any compensating request. The confirmation uses a pre-reserved two reads and one write. A lost confirmation reply permits further work only if the confirmed record is actually present. Report the incident and reconcile the committed cursor before any intervention. Never retry deletions blindly or erase a lock. Unsupported legacy rows and skipped minutes remain retained.

## Resource limits and observation

Two internal tasks run per tick. A visit can process two or three sealed parts in separate calls. Allow at most 390 reads and 79 writes per visit, including the claim and release. The first eligible visit for each symbol also requests one separate read-only pass over at most 240 file receipts (up to 245 charged reads). That first tick can therefore exceed the old 400-read visit allowance. Reuse the receipts in the existing daily cursor, verify their entire manifest against the current seal on every visit, re-read each selected part receipt, and discard cached receipts when the symbol finishes. A missing original seal holds that symbol for the window.

Drive verification runs only during an already eligible visit. It adds no D1 statements, cron slots or broker requests. A wide and narrow visit together use at most 13 external calls per minute including two grant renewals, with no retries. Two private readback calls and at most seven internal digest calls add up to 2,160 service calls over 240 starts. The corresponding ceilings are 3,120 external calls including at most 480 grant renewals. Each digest is streamed in its own task and bounded below 4,900,000 bytes per part and 150,000 bytes per manifest. Before activation, account for concurrent exports, Drive allowance, Worker CPU, request budget and staging headroom.

The full window reserves 480 × 390 + 5 × 245 = 188,425 reads within the prior 192,000 allowance, plus other account activity. Maximum planned writes are 29,760 including control records for a 480-minute session, or 24,509 for 391 minutes. The checks use D1 counters after each response. A failing statement or batch can consume capacity before the hold. Check actual CPU, errors, storage, reads and writes after release.

The hosted health workflow independently monitors current UTC read and write usage through Analytics. It opens one owner issue, reports threshold changes at 50%, 70%, 85% and exhaustion and only closes on confirmed recovery. The safety latch uses actual maintenance costs even if GitHub is late. Recovery and retention audits defer optional SQL at 85% or on missing headroom.

The [observer](../../.github/workflows/d1-retention.yml) checks all five symbols at 22:19 and 06:13 IST. The existing health dispatcher can request one missing run inside the correct window. Each pass is read only and capped at 80 queries and 50,000 rows. Compare the same target date and unique evening artifact. A late run cannot invent a baseline. Permanent IV and all protected keys must retain their fingerprints. Investigate any remaining eligible rows or missed sessions. An empty baseline does not prove deletion.

## Offline archive comparison

The read-only inventory and evening report also check that every key from
each complete exported group is still present. The reports use the existing
indexed reads. They cannot block a scheduled Worker or detect a replacement
that preserves the key. The archive importer separately checks the original
VL1 group counts against the actual entries, including older receipts.

The scheduled Worker uses `guarded.mjs` to rebuild each selected VL1 file from the IV snapshot and temporary rows. Any difference in the SHA-256 digest, size or statistics prevents that batch from running. For complete groups only, the same D1 transaction verifies every selected key, timestamp, quality field and payload again before exact-key deletes. A missing or changed row forces a SQL error and rolls back that batch. Other databases and Drive are outside the transaction. A receipt proves an earlier export, so independent Drive restore checks remain essential.

CI checks rollback, metering, scheduled calls and reuse of file receipts with isolated D1 databases. It never connects to production. For a separate point-in-time restore check follow the procedure below.

Use Node 24 with read-only, consistent SQLite snapshots of one index and the
original Drive files. Supply the NIFTY metadata snapshot for exchange hours.
Keep these sensitive files outside the repository.

```sh
node scripts/verify_staged_archive.mjs YYYY-MM-DD SYMBOL meta.sqlite stage.sqlite archive-dir nifty-meta.sqlite
```

The check rebuilds each VL1 part and its sealed manifest and compares the bytes,
including compressed payloads and broker timestamps. Treat a mismatch or missing
evidence as a hold. A match only describes those snapshots. It cannot certify IV
coverage, rule out later changes, or authorize deletion. This command never
connects to production. CI exercises it against generated fixtures.

## Isolated readback check

Run `node tests/operations/eod-retention.mjs` with Node 24. It uses in-memory fixtures, simulated HTTP responses and no provider credentials. With the pinned local test dependencies installed, run `node tests/operations/d1-local/check.mjs` to verify two Worker services, their named binding, exact request counts and all five indices. Its outbound adapter serves synthetic Drive files. These checks cannot verify a production grant, provider CPU charges or current account quotas. Use the read-only comparison above on independently obtained private snapshots for real archive evidence.

## Release procedure

1. Verify the approved merge, CI and clean build. Run the IV backup, continuity outage and retention tests on Node 24. Check all five sealed receipts against an isolated restore and inspect the query plans.
2. Match the primary account, ten distinct database IDs, triggers, quotas, prior versions and disabled endpoints. Outside the overnight window, release continuity first with the private `ArchiveReadback` entrypoint and its existing credentials. Stage retention disabled with the existing schedule. Verify the named service binding, version-specific database bindings and disabled mode as the rollback target. Never bind to the general Task entrypoint.
3. With explicit approval, activate the identical reviewed bundle in cleanup mode only after the release checks. Keep the exact cron. Record the deployment and rollback version against the GitHub merge. Check the first eligible run and both observation reports.
4. To stop maintenance, restore the verified disabled version at 100% and verify the deployed mode. Disable retention before rolling back continuity. A binding must be removed or reverted to the prior disabled build before removing its target entrypoint. Code rollback cannot undo a deletion. Restore only into isolation from verified Drive originals. Preserve real gaps.
