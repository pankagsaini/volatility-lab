# Upstox minute Smile publication

Both Smile views use this read-only reference for the opening minute and the exact 15, 30 and 60 minute offsets from the displayed capture. The reference uses spot ATM from the archived chain. Its IV levels are shifted to the displayed ATM for the chart. The table uses the original levels. Put minus call is the sign convention for risk reversals. A cross-broker difference includes broker basis. It is excluded from recorded IV and the distribution statistics.

## Operation

The public workflow runs at six-minute intervals on weekdays during Indian market hours, with a short close catch-up window. It can also be dispatched on master. A verified session clock is required. The reader only requests archive metadata and media from Drive after authorization. It verifies the SHA-256, owner, private visibility, exchange time, contract identity and chain structure of immutable two-minute exports. It computes the five points with the same quote-only delta rules as Smile. No request reaches a broker, D1 or the collector web apps.

Only the day, broker, index, block minute, expiry, capture time, spot ATM strike, interpolation flag and five IV values cross into the public file. Missing legs stay null. Duplicate blocks and invalid captures fail validation. The writer receives a compressed handoff, verifies its hash and schema, checks the current branch head and publishes a fast-forward commit to the isolated skew-minute-data branch. Neither job has both Drive and repository write access.

One session file contains the opening block plus the last 90 minutes, allowing for delayed publication. One run permits at most five list pages, 240 media reads and three concurrent reads. A normal six-minute update needs about 15 new blocks for five indices. No cache or uploaded artifacts are required. GitHub scheduling, archive export and public file caching can delay availability. A missing target never uses the nearest minute or a different broker. The front end retries on subsequent timed Smile renders at most once per minute.

## Verification and rollback

Run `node tests/operations/skew-minute.cjs` and `node tests/browser/test_desk_surface.cjs`. Verify a dated file at the data branch head, including all index timestamps and one fresh browser with no local samples. Compare actual quotes before and after changing the reference. If publication is unhealthy, disable only the minute Smile workflow. Revert the website change through a reviewed commit. Preserve the existing archive, data branch, broker access and all capture schedules.
