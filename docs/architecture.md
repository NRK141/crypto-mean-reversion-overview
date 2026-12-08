# Technical architecture and research methodology

## 1. Economic hypothesis

A short-lived asset-specific price dislocation may partly reverse after transient selling pressure subsides. Market-wide price moves should not automatically be interpreted as idiosyncratic dislocations. BTC and ETH are liquid market proxies, not a complete factor model. The strategy is long-only spot; it does not trade the factor hedge. Residual recovery therefore does not necessarily imply positive absolute asset returns.

The design tests the hypothesis using closed candles, a cost hurdle and execution observations, while preserving rejected signals for research. There is no claim of market inefficiency, causal price impact, or guaranteed recovery.

## 2. Signal construction

For aligned five-minute close prices, compute log returns `r[i,t] = log(P[i,t]/P[i,t-1])`. Fit ordinary least squares over the historical portion of the window preceding the shock:

`r[i,t] = alpha + beta_BTC*r[BTC,t] + beta_ETH*r[ETH,t] + epsilon[i,t]`.

The default window is 288 closed candles, with the last six returns held out of the coefficient fit. Sum the six shock residuals and standardize against overlapping six-return residual sums in the fit window. This is a descriptive Z-score, not a calibrated Gaussian tail probability; overlap and factor collinearity matter. Missing, invalid or misaligned candles are rejected.

Default preliminary gates: Z <= -2; shock residual log return <= -2.5%; current 30-minute approximate dollar volume >= 1.5 times its historical median; trailing 24-hour approximate dollar turnover >= $500,000; BTC 30-minute loss no worse than 2.5%. Dollar volume is close times base volume, not signed order flow. The recovery target is the signal close multiplied by `exp(-0.75*shock_residual)`, a scenario rather than a forecast. Target economics must clear a modeled net-return hurdle of 0.5% after costs.

## 3. Dynamic universe and freshness

Live mode retrieves the Advanced Trade spot catalog with explicit listing-time ordering, validates the complete pagination attempt and ranks locally by approximate quote volume. Default cap 60; refresh 30 minutes; exclude factors, selected stable/pegged/wrapped assets and restricted or unknown products; require USD spot and minimum sizes compatible with budget. Exclusions are not exhaustive classifications. Actual configuration can differ from shipped defaults.

The catalog rejects duplicates rather than silently dropping them. A duplicate triggers one complete retry. Qualifying transient failures may use an in-memory last-validated universe with matching configuration and budget for at most 60 minutes by default. Expiry, first-boot failure, authentication or malformed metadata fail closed. Cached candidates need fresh product checks before entry. Completed scan coverage must reach 80% by default; freshness limit 120 seconds from candle close; no missing-data price substitution. At most three shortlisted candidates advance.

## 4. Microstructure

The spread in bps is `10000*(ask-bid)/mid`, with `mid=(ask+bid)/2`. Band depth is summed displayed price times size. Imbalance is `(bid_depth-ask_depth)/(bid_depth+ask_depth)` when the denominator is positive; the microprice weights best ask by best bid size and best bid by best ask size. REST snapshots cannot establish order-event OFI, aggressive trade direction or queue dynamics.

The strict live/control book uses three fresh snapshots separated by five seconds, near band +/-15 bps from mid and outer band +/-30 bps. Max spread 20 bps; both near sides >= max($1,000, 5x budget); near imbalance >=0.15; outer >=0; microprice >=mid; final bid depth >=80% of initial; nondeclining endpoint midpoint; entry drift <=35 bps. Book timestamp, receipt duration and advancing sequence are checked. Wide spreads can exclude both touches from the near band; depth and spread criteria are related.

## 5. Live execution and protection

Spot USD only; a dedicated portfolio with view and trade permissions but no transfer. Before entry, reconcile balances, held funds, active exchange orders and the single local slot. Unexpected holdings or orders block entry. The intended maximum debit is the smaller of $25 and available USD, including fee reserve; quantity rounded down, entry price rounded up to valid increments, order minimums and preview checked. Actual exchange commissions may differ from estimates.

The entry order is a fill-or-kill limit bounded at approximately best ask +10 bps. A persistent client ID and local intent precede submission. An ambiguous POST is not blindly retried. Orders are reconciled by their recorded identity; uncertain state blocks new entries. The state machine uses persistent phases for buy, stop protection, cancel, sell and settlement. The 3.5% protective stop is a stop-limit with a limit buffer: it is not an atomic bracket and can fail to execute during a gap. Discretionary exits cancel and reconcile protection before selling; partial and delayed fills are managed. A four-hour intended holding limit is not guaranteed under connectivity or liquidity failure.

Authenticated GETs have bounded retry on selected transient errors; no generic POST retry. Exchange fees are obtained from the authenticated account. Local halt blocks new entries; graceful stop disables new entries and drains to verified flat. Separate local SQLite binding and operating-system locks prevent unintended portfolio reuse and duplicate engine instances. These mechanisms are not a formal proof of live safety.

## 6. Shadow experimental design

Each variant starts with $25 virtual cash, at most one position, and a budget no greater than $25, available virtual cash or the current live scan budget. The three variants share preliminary signals and the same candidate shortlist.

| Gate | Strict control | Relaxed book | Executable only |
|---|---|---|---|
| Spread | 20 bps | 40 bps | 60 bps |
| Depth | Original mid-relative threshold | 2x budget per side within 30 bps of each touch | Common executable-quantity checks |
| Imbalance | Original strict | >= -0.25 touch-relative | None |
| Microprice | >= mid | >= -10 bps | None |
| Bid retention / rising mid | Required | Not required | Not required |
| Drift | 35 bps | 75 bps | 100 bps |

All require valid fresh books, nondecreasing sequence, entry depth within ask+10 bps, exit feasibility within bid-30 bps, and net recovery cost hurdle. Relaxed variants can use unchanged valid sequences without inferring fresh order flow. Simulated buy and sell prices walk displayed depth and include additional adverse slippage (default 10 bps per side); charge observed fee rate on both sides. Stop/target/time exit requests latch until full displayed depth is available. Paper exit behavior is market-style, not actual stop-limit execution. No lot rounding or queue-priority simulation. Paper positions persist across restart; monitoring uses sampled prices rather than the full intratrade path.

The worker has a bounded nonblocking queue, independent public API session and separate SQLite ledger. New shadow opportunities are not independently discovered while live scanning is inactive (for example when live has a position or new entries are halted). Therefore compare only observations available under the shared discovery process. Historical signals are not turned into fictitious retroactive fills.

## 7. Measurement and future validation

Live exports separate signal, book, order and trade records. Order-level aggregate actual fills and fees are distinguished from reference quotes. Buy slippage is `10000*(fill-reference)/reference`, sell slippage `10000*(reference-fill)/reference`; positive is adverse. Stop shortfall uses the trigger, not the original entry quote. Protection-confirmation timing is observed, not precise exchange latency. MFE/MAE are sampled. Closed P&L drawdown is in dollars, not account-equity drawdown.

Forward analysis joins exact subsequent signal closes at 5, 15, 30, 60, 120 and 240 minutes; missing observations remain missing. These are not executable net returns. Group repeated signals into dislocation episodes before statistical inference, use chronologically separated train/validation/test intervals and purge overlapping labels. Compare reversal-only, volume and microstructure variants; test factor regularization, spread/depth sensitivity, transaction-cost stresses and different holding horizons. Control for selection and multiple comparisons. Historical point-in-time listings, delistings and archived event-level books are needed for credible replay. Live edge and order lifecycle reliability remain unproven.
