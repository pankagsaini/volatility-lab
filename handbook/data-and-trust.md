# Data flow and trust boundaries

Upstox quotes/candles → validated collector responses → dated archives/snapshots → service calculations → local UI or public snapshot JSON → browser.

## Inputs

Broker payloads are untrusted until schema, instrument/expiry, event time and numeric/book validity are checked. Receipt time is not quote event time. Missing/stale books cannot become execution marks. Historical gaps are separate from current snapshot freshness.

Historical IV requires broker provenance or a verified historical source. Current model inversions never fill missing historical observations. RBI/NSE inputs record URLs, retrieval time, publication dates where supplied and hashes. Index dividend yield is a proxy, not an expiry-specific forecast. Archived valuations use only inputs known by capture time.

## Pricing inputs

Weekly options use the same-expiry ATM synthetic forward `K + exp(rT) × (C − P)`. Missing or stale live pairs withhold the weekly model. Exchange closes use the traded closing pair for that session. For monthly expiries Black-76 first uses a fresh future with the exact option expiry. A synthetic forward requires synchronized at-the-money call and put books with each spread strictly below 3% of its midpoint. For non-weekly options when neither is eligible, the Lab derives the forward as `S × exp((r − q) × T)` from verified spot, rate and dividend inputs. All three paths use Black-76 with forward sensitivities. Missing inputs leave model values unavailable. Captured broker IV and Greeks stay separate. The risk-free rate comes from the RBI 91-day Treasury bill auction, and dated NSE factsheets supply index dividend yields.

## Closing volatility

While the current daily file is pending, the desk compares recorded IV with the previous trading session’s verified HV and shows its date. An older session cannot fill a missing day. Once the new close is available the comparison updates. Historical signals retain their original information cutoff.

## ATM on the research desk

The live header and term table select a listed strike for the selected expiry. A monthly mark uses only its matching future. For a weekly mark the desk examines the seven listed strikes nearest cash spot. Each eligible pair supplies a range from `K + exp(rT) × (call bid − put ask)` to `K + exp(rT) × (call ask − put bid)`. The desk requires timestamped two-sided books, at least one lot on each side, spreads below 3%, synchronized capture clocks and the dated rate and expiry clock.

Overlapping ranges give a common interval. The desk uses the median midpoint clipped to that interval. Disjoint ranges leave the mark unavailable. A single usable pair is labelled as a parity estimate. A midpoint tie, an uncertain strike grid or conflicting strikes leave the forward ATM unavailable.

These are marks at capture. The displayed IV comes from the two broker IVs at the selected strike. The recorded spot ATM, historical series, close comparisons and Black-76 model inputs keep their own basis. An estimated strike does not certify a trade or replace missing IV.

## Boundaries

- Browser: public observations only; no broker token or privileged webhook key.
- Broker client: allowlisted GET market-data endpoints; no order entry. Credentials/response bodies stay out of diagnostics.
- Apps Script / Drive: tokens in Script Properties; archive writes and triggers require owner authorization. Public reads cannot trigger collection or ledger mutations. Private webhook credentials never belong in the public site.
- Local app: validate stored observations. Health checks open databases read-only and never hydrate/repair implicitly.
- CI: fixture tests without production secrets; normal CI is read-only, deployment has narrowly scoped permissions.

## Artifacts

Bundled reference observations are dated inputs, not current data. Never fabricate timestamps or IV to improve apparent freshness. Generated caches, local databases and private archives belong outside source control. Raw captures are immutable; derived artifacts should identify captures, input hashes, version and calculation time.

Data relocation/manifest enforcement are tracked in [audit status](reviews/audit-implementation.md). The structural migration does not move or rewrite existing archives.
