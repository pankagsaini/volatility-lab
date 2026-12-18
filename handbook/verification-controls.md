# Research and recovery verification

These controls leave raw broker observations unchanged. A blank model output can coexist with a valid broker IV.

## Financial inputs

For a listed future the desk requires a matching expiry, at least one verified lot on both sides, an uncrossed spread strictly below 0.10% of midpoint and an event no more than five seconds old. The spot, future and available ATM option books must fall within five seconds of each other. These are conservative research thresholds. There is no claim that one lot would fill at the midpoint. A failed matched future withholds the model. Weekly contracts continue to use same-expiry ATM parity.

GARCH and EGARCH receive up to 750 completed returns and the preceding close. The receipt covers the ordered dates and exact close values. For comparisons check the digest, observation count, training cutoff, expiry, calendar and horizon. The one-year EWMA remains a separate estimate. A missing completed session invalidates the training window. A candle-only review cannot promote a candidate to executable status.

## Workflow dependencies

The GitHub Ubuntu x86_64 runners verify the uv wheel against `.github/tools/bootstrap.txt`. For an update, check the new wheel digest against its PyPI publication and test on the three supported Python versions. Keep the separate `.github/tools/uv.lock` for the Drive client and broker fixtures. Regenerate it with `uv lock --project .github/tools` using Python 3.12. Keep the broker fixture inputs consistent with `scripts/broker_history/requirements.txt`.

Recovery installs the research lock last to preserve the existing numerical environment. CI checks that combined installation without credentials. CI also audits the locked Python environments and the browser package lock. Review high and critical findings before releasing. The Vite server is for local preview only. Keep it on loopback.

## Offline restore

Run `python -m scripts.verify_d1_archive MANIFEST --expected-sha256 DIGEST` in a private recovery directory with the exported members. Obtain the digest from a separately trusted export receipt. Omitting the digest only checks internal consistency. Verify the dated exchange schedule and expiry inventory independently before treating a restore as complete.

The verifier recomputes the historical group counters and lists option quote depth separately. A full group can have zero usable quotes. Check expected, received, fresh and two-sided counts plus any unlinked book groups. A preserved missing IV remains a gap. No recovery command in this check writes source records.

## Archive permission migration

Current access remains in legacy mode until the owner supplies separate grants. Test against a private staging folder first. The reader must be limited to the archive and the writer must be able to see the existing authorized checkpoint files. Google drive.file grants may not see pre-existing files. Verify a complete read, a checkpoint write and read-back, and a denied out-of-scope request before switching.

The isolated mode uses separate GitHub secrets `VL_ARCHIVE_READER` and `VL_ARCHIVE_WRITER`. Each contains an OAuth client_id, client_secret, refresh_token and a role of reader or writer. Readers require drive.readonly and writers require drive.file. Use distinct grants with restricted file access. Never put secret values in logs or the repository. Set the repository variable `VL_DRIVE_MODE` to `isolated` only after staged checks pass. Missing or incorrect credentials in isolated mode fail closed. To roll back the routing before retiring old access, restore the prior mode and verify a read-only replay. The historical routines remain disabled unless deliberately enabled and unfrozen.

## Verification after release

Check the merged tree, required jobs, website digest and the separately deployed continuity Worker version. Verify the homepage bytes and every JSON file in the release manifest. The monitor compares call and put IV separately, checks closing chain structure and reports minutes with no usable book coverage. Verify a real post-release session independently. These checks do not demonstrate a future scheduled start, account renewal, data retention or execution quality.
