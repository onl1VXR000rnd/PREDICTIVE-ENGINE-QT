# Manual test on Windows (Phase 0)

Purpose: verify the Phase 0 exit criteria on a real Windows PC with MetaTrader 5:
one command starts the server, the WebUI renders at 2560x1440, the EA Connector
comes online, snapshots are stored, and the signal JSON is produced.

## 1. Prepare Python 3.13.3

```powershell
cd PREDICTIVE-ENGINE-QT
py -3.13 --version          # must print Python 3.13.3
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## 2. Start the engine

```powershell
.\.venv\Scripts\python StartPredictiveEngine.py
```

Check:

- Console banner shows the WebUI URL (default `http://127.0.0.1:8000/`).
- Browser opens the WebUI full-window on a 2560x1440 display (the layout is fixed,
  minimum width 2400 px; smaller screens scroll horizontally by design).
- Title bar selects (symbol, timeframe, template) are enabled.
- Toolbar chips show `ENGINE RUNNING`, `EA OFFLINE`, `FIXTURE`.

Health check in another PowerShell window:

```powershell
curl.exe http://127.0.0.1:8000/api/v1/health
```

## 3. WebUI checks

1. Overview renders without console errors (F12 > Console). Decision panel shows
   `HOLD` after a recompute; chart and market panels show the "arrives in Phase 1/2"
   notes.
2. Press **Recompute** in the toolbar. A toast reports `Signal computed: HOLD (INSUFFICIENT_DATA)`
   while the EA is offline, and `HOLD (OK)` after step 4.
3. Tabs: F1 Overview, F2 Signals, F3 Settings, F4 Broker & Data, F5 Evaluation,
   F6 Logs. Every tab shows its loading/empty/error states on first open.
4. Logs tab: chip `SSE LIVE`; new events appear without refresh.
5. Title bar: change timeframe to M30 and back to M15; the status bar context
   updates and the change is persisted in `config/settings.yaml`.

## 4. Allow WebRequest and attach the EA

1. In MT5: **Tools > Options > Expert Advisors > Allow WebRequest for listed URL**
   and add exactly `http://127.0.0.1:8000` (if the launcher shifted the port, add
   the printed URL instead).
2. Copy the whole `PES_EA_Connector` folder (including `MQL5_resources/`) to
   `<MT5 data folder>/MQL5/Experts/PES_EA_Connector/`. Open
   `Predictive_Engine_Connector.mq5` in MetaEditor (F4) and compile (F7).
   Expected: 0 errors. The relative `#include "MQL5_resources/..."` requires the
   `MQL5_resources` folder to sit next to the `.mq5` file.
3. Attach `Predictive_Engine_Connector` to an **XAUUSD M15** chart. If the broker
   suffix differs, set the symbol and `broker_suffix` in `config/settings.yaml`
   (or set `symbol.broker_suffix` via the API) and restart.
4. Chart HUD should show `ENGINE : ONLINE`. In the WebUI, the `EA` chip turns
   green and status bar shows `EA ONLINE`.
5. If the HUD shows error 4014: the URL is not whitelisted (step 1). Error 4060:
   the engine is not running.

## 5. Verify data flow

Run in PowerShell (or use the WebUI):

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/engine/recompute
curl.exe http://127.0.0.1:8000/api/v1/status
dir data\snapshots\ea\latest.json
dir data\signals\latest\XAUUSD_M15.json
```

Expected:

- `data\snapshots\ea\latest.json` exists and has `account.login_hash` starting with
  `sha256:` and `terminal.gmt_offset_minutes` matching the broker.
- Status shows `ea.online: true`, `status: "OK"` (market open) or
  `"MARKET_CLOSED"` (weekend), and a signal summary.
- `data\signals\latest\XAUUSD_M15.json` matches the signal JSON contract v1.0.0
  (status `OK` or a gating status; `action_label` is `HOLD` in Phase 0).
- Pressing Recompute twice within the same bar does not add a second row to
  `data\signals\signals.jsonl` (idempotency by `idempotency_key`).
- HUD shows the signal state, probability and expiry countdown.
- Broker & Data tab shows handshake/heartbeat/snapshot counters and the session
  schedule from the EA snapshot.

## 6. Mismatch checks

- Attach the EA to an EURUSD M15 chart while the engine is active on XAUUSD: the
  HUD shows `ENGINE : MISMATCH` and the log records 409.
- Requesting a wrong symbol returns HTTP 409 `SYMBOL_MISMATCH`:

```powershell
curl.exe "http://127.0.0.1:8000/api/v1/signal?symbol=EURUSD&timeframe=M15"
```

## 7. Settings and safety

- `PUT /api/v1/settings` with `risk.risk_pct = 999` returns 422 with
  `fields: {"risk.risk_pct": ...}`.
- Changing `general.port` via the API returns 422 (read-only; edit
  `config/settings.yaml` or pass `--port`).
- Removing the EA or stopping it: after the heartbeat timeout (15 s) the WebUI
  switches to `EA OFFLINE` and the next signal reports `INSUFFICIENT_DATA`
  (`ea_offline`).
- The EA never opens orders: check the MT5 Journal/Trade tab - no trades appear.

## 8. Shutdown

File > Exit in the WebUI, or Ctrl+C in the launcher console. The engine stops
cleanly, writes an `engine.stopped` event, and the server closes.
