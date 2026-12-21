# PREDICTIVE ENGINE

Quant signal machine for forex on MetaTrader 5. The engine computes a calibrated
direction probability and a single decision object per closed bar, exposes it over a
local loopback API, shows it in a desktop-style WebUI, and streams it to one MQL5
EA Connector attached to the chart. **The EA is display-only: it never opens, closes
or modifies orders.**

Full design: `docs/PREDICTIVE-ENGINE_BLUEPRINT.md`.

## Current status: Phase 0 - Foundation & Contracts

Phase 0 ships the contracts, the engine skeleton, the WebUI shell and the EA
Connector v0.

| Component | Path | Notes |
|---|---|---|
| Contract schemas (v1.0.0) | `schemas/*.schema.json` | `signal`, `ea_snapshot`, `broker_profile`, `event` |
| Engine | `core/` | `config.py`, `contracts.py`, `decision.py`, `data_feed.py`, `storage.py`, `signal_engine.py`, `server.py` |
| Launcher | `StartPredictiveEngine.py` | Single command starts API + WebUI |
| WebUI | `webui/` | Vanilla HTML/CSS/JS, vendored Tailwind browser build, local SVG icons, fixed 2560x1440 layout |
| EA Connector v0 | `PES_EA_Connector/Predictive_Engine_Connector.mq5` | Handshake, heartbeat, snapshot, signal polling (409/404), HUD, alerts |
| Config | `config/settings.yaml`, `config/templates/vol_regime_only.json`, `config/sessions_default.json`, `config/ea_indicators.json` | Validated on load and on every settings update |
| Tests | `tests/` | `pytest` suite covering schemas, decision derivation, config validation, API flow, gating |

What Phase 0 does **not** do yet:

- No live MT5 data feed. The engine runs on `FixtureFeed`, a deterministic price
  fixture (fixed anchor in tests, rolling clock in the launcher).
- The baseline `vol_regime_only` is a sanity stub: it returns `HOLD` / `WAIT` with
  50/50 probabilities and the reason `phase_0_stub`. It never emits `BUY` or `SELL`.
- No ML model, no volatility/regime/Kalman features (Phase 2), no walk-forward
  evaluation (Phase 3-4).
- The Settings tab is read-only in Phase 0; the active symbol, timeframe and
  template can be changed from the title bar (writes settings via the API).

## Requirements

- Windows PC with MetaTrader 5 (for the EA Connector).
- Python **3.13.3** on Windows 10/11 x64.
- The Linux/macOS path is supported for the engine tests only; `MetaTrader5` is not
  installed or imported in Phase 0.

## Install (Windows PowerShell)

```powershell
git clone https://github.com/onl1VXR000rnd/PREDICTIVE-ENGINE-QT.git
cd PREDICTIVE-ENGINE-QT
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.\.venv\Scripts\python StartPredictiveEngine.py
```

The launcher prints the WebUI URL, opens the browser, starts the engine scheduler,
and listens on `http://127.0.0.1:8000` (if the port is busy it tries 8001..8010 and
prints the one it took). Useful flags:

| Flag | Meaning |
|---|---|
| `--port 8000` | Preferred port (shifts up to +10 if busy) |
| `--config-dir config` | Directory holding `settings.yaml`, `templates/`, `sessions_default.json`, `ea_indicators.json` |
| `--data-dir data` | Runtime data (signals, snapshots, logs) |
| `--feed fixture` | Data feed (only `fixture` exists in Phase 0) |
| `--no-browser` | Do not open the browser automatically |

Quick health check:

```powershell
curl.exe http://127.0.0.1:8000/api/v1/health
```

Expected: `{"status":"ok","service":"PREDICTIVE ENGINE","version":"0.1.0","phase":0,"schema_version":"1.0.0",...}`

## API overview

Swagger UI: `http://127.0.0.1:8000/api/docs` (schema at `/api/openapi.json`).
Errors use one envelope: `{"error": {"code": "...", "message": "...", "fields": {...}}}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Liveness, version, phase |
| GET | `/api/v1/status` | Engine, active context, last signal summary, data quality, market, EA state |
| GET | `/api/v1/signal?symbol=&timeframe=` | Latest signal document (404 `NO_SIGNAL`, 409 `SYMBOL_MISMATCH`) |
| GET | `/api/v1/signals` | Signal log (filters: `symbol`, `timeframe`, `status`, `action_label`, `template_id`; `limit`, `offset`) |
| GET | `/api/v1/signals/{id}` | One archived signal |
| POST | `/api/v1/engine/recompute` | Evaluate the latest closed bar now |
| POST | `/api/v1/engine/start` / `stop` / `shutdown` | Scheduler control |
| GET / PUT | `/api/v1/settings` | Read or update validated settings (host/port/`schema_version` read-only) |
| GET | `/api/v1/templates` | Template registry summary |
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

See `docs/MANUAL_TEST_WINDOWS.md`. In short: allow `http://127.0.0.1:8000` under
Tools > Options > Expert Advisors > Allow WebRequest, compile
`PES_EA_Connector/Predictive_Engine_Connector.mq5` in MetaEditor, and attach it to
an XAUUSD M15 chart. The chart HUD shows `ENGINE : ONLINE` and the latest signal
state; the WebUI "Broker & Data" tab shows `EA ONLINE`.

The MQL5 source is part of Phase 0 but has not been compiled in CI (the build
machine has no MetaEditor); compile and attach it on the Windows PC once.
