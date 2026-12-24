# Research release checks

The release unit is a dated observation. A successful workflow does not certify that every quote was present.

## Rules tested before merging

1. Verify option identity by exchange ID, underlying, expiry, numeric strike and side. Preserve the raw response even when a mark is withheld. A repeated ID or a unique swap between contracts cannot substantiate a pair.
2. Keep the broker pair separate from calculated IV. Live pricing uses the same checked forward as the desk. A stale book, conflicting parity intervals or missing quote source must produce no model IV.
3. Preserve gaps. Separate same-capture observations, eligible D1 retries and independent Google observations. The compact D1 retry rule lives in scripts/snapshot_books.py. Test the actual writer and all readers at both cutoff boundaries.
4. Never promote a private partial backup to a complete public snapshot. For a missing sibling expiry, verify remaining chains independently against the dated directory. Exclude stale-index records and mixed-minute evidence.
5. A failed release acknowledgement cannot authorize another deletion attempt. Hold the exact control record where possible and flag ambiguous progress. Reject physically impossible usage reports. The read-only observer counts protected keys and verifies permanent IV. It does not attest the content of every held payload.
6. Recovery can finish with unavailable quotes. A new incident or changed evidence still alerts. If exactly two separated non-protected minutes remain absent on one index after identical five-index archive readback, keep the incident open, preserve the gaps and report a completed recheck. Never infer a fill.

## Operating boundaries

The existing website build and same-day end-of-day recovery each read one public instrument file per exchange. No additional market-data requests run in the minute collectors. The website build requires both catalogues. The original deployment remains in place on a failed build. Previous-day historical files cannot be authenticated using today's directory. Between builds, the desk still checks known active IDs and duplicates. New listings without a current directory are an explicit verification limitation. If the independent file is unavailable during reconciliation, retain the original checks, record a warning and exclude private sibling recovery.

The existing release workflow exercises synthetic quote failures, timed retries, interrupted cleanup, file contention and monitoring incidents without provider access. A deployable branch and a live provider version have separate evidence. Keep a freeze on hold if any required runtime, access, restoration or actual overnight usage evidence is missing. Preserve operational incident handling and rollback capability after a freeze.
