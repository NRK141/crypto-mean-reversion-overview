# Crypto Mean Reversion

**Factor-adjusted statistical reversal, liquidity-aware execution, and forward paper-trading research.**

A Python research prototype for Coinbase USD spot markets. This public source snapshot consolidates version **0.2.4** into a standalone directory: the original public-data paper baseline, opt-in live execution, a dynamic universe, persistent execution analytics, three experimental shadow portfolios and Windows background supervision.

This is a research and engineering project, not an investment recommendation or a validated profitable strategy. Live exchange execution carries loss and operational risk; the default public configuration does not authorize real orders.

## Research question

Can a large negative asset-specific price shock, after controlling for BTC and ETH returns, predict short-horizon recovery that survives realistic trading costs? Does order-book confirmation improve net expectancy compared with simpler executable-liquidity filters?

## Architecture

```mermaid
flowchart TD
  A[Coinbase public candles and L2 books] --> B[Factor-adjusted residual and volume signal]
  C[Coinbase Advanced product catalog] --> B
  B --> D[Strict live execution gates]
  B --> E[Bounded shadow research queue]
  D --> F[Opt-in single-position execution]
  F --> G[(Local live journal)]
  E --> H[Strict / relaxed / executable-only paper portfolios]
  H --> I[(Local shadow journal)]
  G --> J[Execution and forward-return analytics]
  I --> J
```

| Component | Role |
|---|---|
| `mean_reversion.py` | Public-market data, closed-candle alignment, OLS residual signals, book metrics and standalone paper baseline |
| `live_engine.py` | Authenticated portfolio checks, order intent, reconciliation, risk gates and explicit live opt-in |
| `live_universe.py` | Dynamic USD spot selection, catalog validation, retry and bounded last-good cache |
| `shadow_research.py` | Three prospective simulated portfolios, persistent cash and positions, depth-based fills and forward returns |
| `live_journal.py` | Order-level aggregates, execution-quality diagnostics and performance exports |
| `live_watchdog.py` | Process supervision, duplicate locks and bounded restart attempts |
| `scripts/mean_reversion_task.ps1` | Passwordless Windows S4U task registration and graceful controls |
| `tests/` | Offline regression tests with mocked exchange and isolated temporary databases |

See [technical architecture and methodology](docs/architecture.md) and [operational commands](docs/operations.md).

## Run the research baseline (no API key)

Use Python 3.12 or a compatible supported version. On Windows, open PowerShell in the cloned repository directory:

```powershell
.\setup_windows.cmd
.\check_connection.cmd
.\observe_once.cmd
.\run_paper.cmd
```

The standalone baseline uses a fixed example watchlist. It can only create simulated positions, not exchange orders. Stop it with Ctrl+C; use `status.cmd` and `export_trades.cmd` to inspect the paper ledger. The one-shot observation can also create a simulated entry if its gates pass. The dynamic shadow portfolios belong to the separate live runner, not this baseline.

Cross-platform offline test commands:

```sh
python -m venv .venv
# activate the virtual environment for your operating system
python -m pip install -r requirements_live.txt
python -m unittest discover -s tests -v
```

## Live and shadow mode

`live_config.example.json` intentionally has an empty portfolio UUID and both opt-in flags disabled. The live runner refuses activation without explicit portfolio confirmation and live permission. The three shadow portfolios themselves cannot send orders, but the runner hosting them is capable of actual orders if enabled. Do not use it as a paper-only substitute for `mean_reversion.py`.

See [operational commands](docs/operations.md) for the opt-in workflow and the limitations of unattended operation. No credentials, account-specific configuration, runtime journals, or personal deployment data are included in this repository.

## Validation and limitations

The consolidated source passed 82 offline regression tests in the publication environment. These tests are not a profitability backtest or a certification of actual exchange fills. Spot execution can fail, stop-limit orders can remain unfilled, paper fills may be optimistic, and a stopped or sleeping computer cannot manage positions. Forward observations overlap, the universe is not a historical point-in-time dataset, and the factor model and entry gates are research hypotheses.

## References

- Avellaneda and Lee (2010), *Statistical arbitrage in the US equities market*, [Quantitative Finance](https://doi.org/10.1080/14697680903124632).
- Cont, Kukanov and Stoikov (2014), *The Price Impact of Order Book Events*, [Journal of Financial Econometrics](https://doi.org/10.1093/jjfinec/nbt003).
- Bailey et al., *The Probability of Backtest Overfitting*, [SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253).
- [Coinbase Advanced Trade API documentation](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/overview).
- [Coinbase Exchange API documentation](https://docs.cdp.coinbase.com/exchange/introduction/welcome).

No third-party affiliation or endorsement is implied. No license is specified by this publication; public visibility does not itself grant reuse rights.
