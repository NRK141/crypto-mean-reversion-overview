# Operations and command reference

Use a dedicated installation folder and portfolio. Do not mix an existing strategy's database, credentials or orders with this project. Windows PowerShell examples assume execution in the repository root. Commands involving real exchange orders are opt-in; use paper mode for public-data research.

## Public paper baseline

| Command | Purpose |
|---|---|
| `setup_windows.cmd` | Create venv, install public dependencies, run tests |
| `check_connection.cmd` | Public data diagnostic |
| `observe_once.cmd` | Run one paper observation (may create a simulated entry) |
| `run_paper.cmd` | Run original fixed-watchlist paper baseline |
| `status.cmd` | Local paper state |
| `export_trades.cmd` | Export paper trade CSV |

## Optional authenticated mode

`setup_live.cmd` installs dependencies and creates a disabled `live_config.json` from the blank example if absent. Create an appropriate dedicated Coinbase Advanced portfolio and separately scoped ECDSA key (view and trade, no transfer). Save the downloaded key JSON locally as `live_key.json`. Never commit it, any real portfolio UUID, or the actual `live_config.json`. Use `identify_live.cmd` for the permission/portfolio diagnostic, populate the UUID locally, then run `check_live_connection.cmd` and `check_live_universe.cmd`. These are read-only exchange diagnostics, although they can write local audit data. Never paste credentials or raw diagnostic identifiers into public issues.

Only an operator who understands actual trading risks should deliberately enable the two flags `enable_live` and `dedicated_portfolio_confirmed`. The live runner may place real orders; the hosted shadow worker does not make it a paper-only runner. `run_live.cmd` is an interactive launch alternative, not something to run alongside the unattended task.

| Command | Purpose |
|---|---|
| `setup_live.cmd` | Install SDK and full regression suite |
| `identify_live.cmd` | Inspect scoped API permissions |
| `check_live_connection.cmd` | Verify auth, orders and flat-state budget |
| `check_live_universe.cmd` | Inspect dynamic universe |
| `run_live.cmd` | Explicit live execution (manual alternative) |
| `halt_live_entries.cmd` | Halt new entries, continue active management |
| `resume_live_entries.cmd` | Resume after verified flat-state checks |
| `status_live.cmd` | Inspect local live state |
| `status_shadow.cmd` | Inspect virtual portfolios |
| `export_live_trades.cmd` | Export live and shadow analytics |

## Unattended Windows task

The task is registered disabled, with S4U, limited privileges and a startup delay. Install/start/stop/uninstall require administrator PowerShell; status does not normally require elevation. Verify actual S4U network access on the deployment machine; Microsoft documents restricted network and encrypted-file access. The task is not a substitute for an always-awake host. Locking the screen is fine; sleeping, hibernating or shutting down suspends local monitoring.

| Command | Purpose |
|---|---|
| `install_unattended_task.cmd` | Register disabled task |
| `start_unattended_task.cmd` | Validate explicit opt-in and diagnostics, then enable/start |
| `status_unattended_task.cmd` | Read task status, local state and recent logs |
| `stop_unattended_task.cmd` | Disable future launches and request graceful drain |
| `uninstall_unattended_task.cmd` | Remove stopped scheduled task without deleting data |

Do not forcibly terminate a runner managing unresolved orders or positions. A stop-limit order can remain unfilled and local management is unavailable during network outages or system suspension. Verify exchange state independently. Watchdog restart counts are bounded; a running task does not prove scans are completing or protection is present.

## Data and maintenance

`data/` is private runtime state: `paper.sqlite`, `live.sqlite`, `shadow.sqlite`, logs, control flags, and CSV/JSON exports. Do not copy a running SQLite database without a proper SQLite backup or a consistent WAL snapshot. Stop safely before upgrades; back up local files and preserve existing configuration. Exports are snapshots, not continuously updated reports. Never publish the runtime directory. No automatic archival or hang detector is provided in this version.
