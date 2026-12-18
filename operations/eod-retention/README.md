# Overnight staging retention

The private Worker `vl-eod-retention` runs only at 19:00–22:59 UTC (00:30–04:29 IST). The existing capture cleanup is unchanged. Its per-minute limit can leave a backlog after closures. This helper handles only the fully expired IST day six calendar dates before the current local date. Days before 17 December 2026 have no eligible manifest.

Each scheduled minute alternates NIFTY and SENSEX. A fixed offset selects up to four original one-minute slots. Only that symbol's temporary chains and books are eligible. The filter excludes a same-day expiry at and after its contract cutoff. It leaves late additions to incomplete block groups alone. If no sealed export exists the helper makes no deletion. It compares the reconstructed manifest with the stored Drive receipt's SHA-256, size, symbol and day. It does not read Drive, broker endpoints or personal credentials. This check proves the earlier upload receipt and metadata. It cannot prove continuing Drive availability. Keep the independent restore and post-close retention checks.

Duplicate delivery targets the same primary keys. A stale tick is ignored. The two table operations share one D1 batch. The permanent IV and calendar bindings are queried only. The SQL uses indexed keys, at most nine expiries, ten book labels and four minutes. At most 76 temporary rows match per invocation. A full 391-minute day across both symbols has at most 14,858 matching rows. A 480-slot special day is capped at 18,240. A wider or longer schedule is refused. The one cron adds 240 invocations daily. Confirm shared D1 and Worker headroom before any release.

## Release procedure

1. Review the exact GitHub commit and successful CI. Run `node tests/operations/eod-retention.mjs` on Node 22.13+ or 24. Verify both export receipts against an isolated restore. Apply no production SQL by hand.
2. Check the account, four database names, free trigger inventory and current daily usage. Only use the reviewed Git tree. Keep credentials outside GitHub. The checked-in Wrangler configuration defaults to disabled with no routes or previews.
3. Stage disabled and verify it as a rollback target. Activate the same bundle with `MODE=cleanup` only with explicit approval. Verify the actual deployment, four bindings, disabled public endpoints and the one exact UTC cron. Record the GitHub deployment against the approved commit with both Cloudflare version IDs, activation state and test results.
4. To stop, restore the verified disabled version and verify the deployment again. Code rollback cannot undo deletes. Restore historical evidence into an isolated store using the retained Drive copies. Never write guessed data into the live databases.
5. Inspect cron outcomes and the next dated post-close retention report after a weekend. A missed overnight batch leaves the existing bounded cleanup in place. Investigate recurring lag, missing seals or changes in compression before altering limits.
