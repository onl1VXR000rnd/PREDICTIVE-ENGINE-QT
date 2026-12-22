# PREDICTIVE ENGINE

Quant signal machine for forex on MetaTrader 5. The engine computes a calibrated
direction probability and a single decision object per closed bar, exposes it over a
local loopback API, shows it in a desktop-style WebUI, and streams it to one MQL5
EA Connector attached to the chart. **The EA is display-only: it never opens, closes
or modifies orders.**

Full design: `docs/PREDICTIVE-ENGINE_BLUEPRINT.md`.

Deferred ideas and future backlog: `docs/FUTURE_BACKLOG.md`.

## Current status: Phase 6 - Uji Maju Demo (Forward Demo Test)

Phases 0-6 ship the contracts, the engine skeleton, the L0 data layer (Parquet +
DuckDB bar store, FixtureFeed/MT5Feed, session calendar), the L1 market-state
models (EWMA baseline, GJR-GARCH(1,1), 3-state Gaussian HMM, Kalman trend), the
L2 fast-cutter layer (triple-barrier labels, causal feature builder v1.1 with
H1/H4 and EA indicator candidates, `trend_follow` baseline, purge+embargo
walk-forward backtest, release gate, JSON/CSV reports) and the L3 confidence
layer: meta-label ML (LightGBM 4.7.0 with logistic fallback), isotonic/Platt
calibration, bootstrap uncertainty, out-of-sample feature-group ablation,
model registry (`data/models/registry.json`) and automatic reasons. A template
only emits directional signals (`BUY`/`SELL`) when its walk-forward verdict is
`VALIDATED`; when ML is trained it must not lose to the baseline on OOS Brier
and profit factor. Otherwise the engine runs the `vol_regime_only` fallback and
says so in `reasons`. Phase 5 completes L4 and adds L5: `EV_net` now includes
full cost (spread + commission + estimated swap), the throttle gate also checks
the ATR14/ATR50 volatility band, and `core/risk.py` runs a seeded Student-t
Monte Carlo over GARCH forecast sigma to produce `risk` (suggested lot, SL/TP
pips, P(drawdown breach), ES 95%) plus a risk gate (lot_min, margin,
max_positions, P(DD) limit). Templates `mean_reversion`, `breakout` and
`conservative` join the registry; `GET /api/v1/signals` adds an observed
`outcome` (`hit`/`miss`/`timeout`/`pending`/`none`); the WebUI shows a Risk &
Sizing panel and outcome column, and the EA HUD prints the advisory risk line.
Phase 6 adds the forward demo test layer (`core/forward.py`): every published
signal is resolved after `expires_at_utc` into `hit`/`miss`/`timeout`/`pending`
and rolled into a scoreboard (win rate, pips, profit factor, per-template and
weekly breakdown). Forward calibration (Brier, log-loss, ECE, reliability bins)
is compared against the walk-forward OOS reference via a causal rolling Brier;
when the rolling Brier exceeds OOS by the `forward.drift_margin` the engine
emits a `drift.warning` event, marks the model `under_review` in the registry,
and blocks the live overlay (`verdict: UNDER_REVIEW`) until the drift clears.
EA `received` and `expired` acknowledgements are logged as `signal.ack` events.
The WebUI Evaluation tab shows Forward vs Backtest, the scoreboard and the
drift chart; thresholds live under `forward:` in `config/settings.yaml`.

| Component | Path | Notes |
|---|---|---|
| Contract schemas (v1.0.0) | `schemas/*.schema.json` | `signal`, `ea_snapshot`, `broker_profile`, `event` |
| Engine | `core/` | `config.py`, `contracts.py`, `decision.py`, `data_feed.py`, `bar_store.py`, `mt5_feed.py`, `broker_profile.py`, `market_state.py`, `labeling.py`, `features.py`, `models.py`, `ml_eval.py`, `backtest.py`, `risk.py`, `forward.py`, `storage.py`, `signal_engine.py`, `server.py` |
| Launcher | `StartPredictiveEngine.py` | Dependency preflight table, fixed port 8089, browser auto-open, in-process restart endpoint |
| Setup script | `SetupPredictiveEngine.py` | One command: creates `.venv`, installs `requirements.txt` (+ optional `MetaTrader5` on Windows), checks bundled WebUI assets, launches the engine |
| WebUI | `webui/` | Vanilla HTML/CSS/JS, vendored Tailwind browser build, local SVG icons, fixed 2560x1440 layout; Decision Gauge with threshold band; Evaluation tab shows walk-forward folds, release gate, template comparison, ML calibration chart, ablation table, Phase 6 Forward vs Backtest scoreboard and drift chart, and report JSON viewer; editable Settings tab (inline validation, Apply/Discard) and Feed & engine restart panel |
| EA Connector v0 | `PES_EA_Connector/Predictive_Engine_Connector.mq5` | Handshake, heartbeat, snapshot, signal polling (409/404), `received`/`expired` ACKs, HUD, arrows/alerts only for `BUY`/`SELL` |
| Config | `config/settings.yaml`, `config/templates/{trend_follow,mean_reversion,breakout,conservative,vol_regime_only}.json`, `config/sessions_default.json`, `config/ea_indicators.json` | `market_state` (L1), `backtest` (walk-forward + release gate), `risk` (sizing/Monte Carlo/gate) and `forward` (scoreboard/drift/under_review) sections |
| Tests | `tests/` | `pytest` suite covering schemas, decision derivation (exhaustive truth table), config validation, API flow, gating, L0 data layer, L1 models, L2 labeling/features/backtest/gate, Phase 5 risk/Monte Carlo/EV cost/outcome, and Phase 6 forward scoreboard/calibration drift/under_review |

What Phase 6 does **not** do yet:

- The forward demo run itself (4-8 weeks or >= 200 signals on a demo MT5
  account) is a manual Windows task; see `docs/MANUAL_TEST_WINDOWS.md`.
- No live MT5 data feed. The engine runs on `FixtureFeed` in tests; the launcher
  uses MT5 when available.
- The EA never trades; risk suggestions are advisory and the MQL5 changes
  (including Phase 6 ACKs) have not been compiled in CI (no MetaEditor on the
  build machine).
- The holdout segment is frozen by template + protocol key and reused from cache.
- News/OSINT features are not included.

## Requirements

- Windows PC with MetaTrader 5 (for the EA Connector).
- Python **3.13.3** on Windows 10/11 x64.
- The Linux/macOS path is supported for the engine tests only; `MetaTrader5` is not
  installed or imported in Phase 0.

## Install & run (Windows PowerShell, one command)

```powershell
git clone https://github.com/onl1VXR000rnd/PREDICTIVE-ENGINE-QT.git
cd PREDICTIVE-ENGINE-QT
py -3.13 SetupPredictiveEngine.py
```

`SetupPredictiveEngine.py` creates `.venv`, installs `requirements.txt` (and tries
the optional `MetaTrader5` package on Windows), checks the bundled WebUI assets
(Tailwind is local at `webui/vendor/tailwind-browser.js`; no npm or CDN), then
launches `StartPredictiveEngine.py` with the `.venv` Python. Flags:
`--skip-install`, `--no-mt5`, `--no-browser`, `--feed auto|fixture|mt5`,
`--data-dir`, `--config-dir`.

Manual alternative:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.\.venv\Scripts\python StartPredictiveEngine.py
```

The launcher first prints a dependency preflight table for every package in
`requirements.txt` (`[OK]`, `[DIFF]`, `[OPTIONAL]`, `[MISSING]`); a missing
required package stops with exit code 2 and the install hint. It then loads and
validates the config, prints the WebUI URL, opens the default browser, starts the
engine scheduler, and listens on the fixed `http://127.0.0.1:8089` (if the port
is busy it stops with a clear error; no port shifting). Useful flags:

| Flag | Meaning |
|---|---|
| `--config-dir config` | Directory holding `settings.yaml`, `templates/`, `sessions_default.json`, `ea_indicators.json` |
| `--data-dir data` | Runtime data (signals, snapshots, logs) |
| `--feed auto` | `auto` = MT5 if available else fixture; `fixture` = deterministic local data; `mt5` = require MetaTrader 5 |
| `--no-browser` | Do not open the browser automatically |

Quick health check:

```powershell
curl.exe http://127.0.0.1:8089/api/v1/health
```

Expected: `{"status":"ok","service":"PREDICTIVE ENGINE","version":"0.1.0","phase":0,"schema_version":"1.0.0",...}`

## API overview

Swagger UI: `http://127.0.0.1:8089/api/docs` (schema at `/api/openapi.json`).
Errors use one envelope: `{"error": {"code": "...", "message": "...", "fields": {...}}}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Liveness, version, phase |
| GET | `/api/v1/status` | Engine, active context, last signal summary, data quality, market, EA state |
| GET | `/api/v1/signal?symbol=&timeframe=` | Latest signal document (404 `NO_SIGNAL`, 409 `SYMBOL_MISMATCH`) |
| GET | `/api/v1/signals` | Signal log (filters: `symbol`, `timeframe`, `status`, `action_label`, `template_id`; `limit`, `offset`); each item includes observed `outcome`/`outcome_detail` |
| GET | `/api/v1/signals/{id}` | One archived signal with observed `outcome`/`outcome_detail` |
| POST | `/api/v1/engine/recompute` | Evaluate the latest closed bar now |
| POST | `/api/v1/engine/start` / `stop` / `shutdown` | Scheduler control |
| POST | `/api/v1/engine/restart` | Restart engine + API server in-process; optional body `{"feed": "auto" \| "fixture" \| "mt5"}` switches the feed |
| GET / PUT | `/api/v1/settings` | Read or update validated settings (host/port/`schema_version` read-only) |
| GET | `/api/v1/templates` | Template registry summary with release status per template |
| GET | `/api/v1/market-state/latest` | Latest L1 market state document (404 `NO_MARKET_STATE`) |
| GET | `/api/v1/evaluation/summary` | L1 evaluation + walk-forward report, release gate, run status and Phase 6 `forward` report |
| GET | `/api/v1/forward/summary` | Phase 6 forward demo report: scoreboard, calibration, rolling Brier drift vs OOS, `under_review` status, EA ACKs (`refresh=1` bypasses cache) |
| POST | `/api/v1/evaluation/run` | Start the walk-forward evaluation for every template (202, 409 if running) |
| GET | `/api/v1/logs` | Recent events (`limit`, `level`, `type`, `q`) |
| GET | `/events` | Server-Sent Events stream of engine events |
| POST | `/api/v1/ea/handshake` `heartbeat` `snapshot` `signal-ack` | EA Connector ingestion |
| GET | `/api/v1/ea/config` | Indicator list and cadence for the EA |

Runtime files under `data/` (git-ignored):

- `signals/latest/<SYMBOL>_<TF>.json` - latest signal for the active context
- `signals/signals.jsonl` - append-only signal log
- `signals/acks.jsonl` - EA acknowledgements
- `snapshots/ea/YYYY/MM/DD/*.json` and `snapshots/ea/latest.json` - EA snapshots
- `logs/engine.log` - daily rotating text log

## Run the tests

```powershell
.\.venv\Scripts\python -m pytest -q
```

(`pytest` and `httpx` are already pinned in `requirements.txt`.)

## EA Connector (manual, Windows)

See `docs/MANUAL_TEST_WINDOWS.md`. In short: allow `http://127.0.0.1:8089` under
Tools > Options > Expert Advisors > Allow WebRequest, compile
`PES_EA_Connector/Predictive_Engine_Connector.mq5` in MetaEditor, and attach it to
an XAUUSD M15 chart. The chart HUD shows `ENGINE : ONLINE` and the latest signal
state; the WebUI "Broker & Data" tab shows `EA ONLINE`.

The MQL5 source is part of Phase 0 but has not been compiled in CI (the build
machine has no MetaEditor); compile and attach it on the Windows PC once.
