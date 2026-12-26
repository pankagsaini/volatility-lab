# Volatility Lab

**[Open Volatility Lab](https://volatilitylab.in/)** · [Use the free GitHub Pages site](https://pankagsaini.github.io/lab/)

Volatility Lab helps you compare what Indian index options imply about future volatility with how much the underlying index has actually moved. It covers **NIFTY, BANKNIFTY, SENSEX, FINNIFTY and MIDCPNIFTY**.

## Read the dashboard

Choose an index and an expiry. Check the capture time in IST before interpreting the numbers.

| Tab | Question it answers |
| --- | --- |
| **Volatility** | How does at-the-money implied volatility (IV) compare with historical volatility and its own recent range? |
| **Term structure** | How does IV compare with forecast volatility at each expiry? |
| **Smile** | How does IV differ between comparable puts and calls? How unusual is the current skew? |
| **Expiry day (0DTE)** | How has IV moved on the day the contract expires? What do nearby strikes show? |

## Where the numbers come from

Cloudflare collects Upstox quotes every minute during market hours. Two Google Apps Script collectors provide independent backup captures from the same broker. Both websites use the same feed.

The timestamp shows when the data was captured. After hours, the dashboard can show the last verified close. Gaps remain visible when a quote cannot be verified. Model forecasts and historical observations are labelled separately.

[Data sources and calculation rules](handbook/data-and-trust.md) · [Recorded sessions](archive/sessions.md) · [Data catalog](archive/README.md)

## Explore the code

| Area | Start here |
| --- | --- |
| Dashboard and charts | [Website source](docs/) · [GitHub Pages mirror](https://github.com/pankagsaini/lab) |
| Models and data processing | [Python package](volatility_lab/) · [Architecture](handbook/architecture.md) |
| Capture and publication | [Collectors and hosting](operations/README.md) · [Workflows](.github/workflows/) · [Runbook](handbook/operations.md) |
| Verification | [Test suites](tests/README.md) · [Continuous integration](https://github.com/pankagsaini/volatility-lab/actions/workflows/ci.yml) |

### Run locally

From the repository root, use Node.js and npm to preview the dashboard.

```sh
npm ci --ignore-scripts
npm run dev
```

For Python setup, data preparation and checks, see the [developer guides](handbook/README.md).
