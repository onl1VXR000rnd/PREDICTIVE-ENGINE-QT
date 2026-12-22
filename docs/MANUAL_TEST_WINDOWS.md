# Manual test on Windows (Phase 0)

Purpose: verify the Phase 0 exit criteria on a real Windows PC with MetaTrader 5:
one command starts the server, the WebUI renders at 2560x1440, the EA Connector
comes online, snapshots are stored, and the signal JSON is produced.

## 1. Prepare Python 3.13.3

```powershell
cd PREDICTIVE-ENGINE-QT
py -3.13 --version          # must print Python 3.13.3
py -3.13 SetupPredictiveEngine.py
```

`SetupPredictiveEngine.py` creates `.venv`, installs `requirements.txt` (and tries
the optional `MetaTrader5` package on Windows), checks the bundled WebUI assets
(Tailwind is local at `webui/vendor/tailwind-browser.js`; no npm or CDN), then
launches `StartPredictiveEngine.py` with `.venv` Python. Useful flags:
`--skip-install` (launch only), `--no-mt5`, `--no-browser`,
`--feed auto|fixture|mt5`, `--data-dir`, `--config-dir`.

Manual alternative:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## 2. Start the engine

```powershell
.\.venv\Scripts\python StartPredictiveEngine.py
```

(or rerun `py -3.13 SetupPredictiveEngine.py --skip-install`).

Check:

- The console prints a dependency preflight table (`[OK]`, `[DIFF]`,
  `[OPTIONAL]`, `[MISSING]`) for every package in `requirements.txt`; a missing
  required package stops the start with exit code 2 and the install hint.
- Console banner shows the WebUI URL `http://127.0.0.1:8089/` (fixed port; if
  the port is busy the launcher stops with a clear error instead of shifting).
- Browser opens the WebUI in the default browser.
- Title bar selects (symbol, timeframe, template) are enabled.
- Toolbar chips show `ENGINE RUNNING`, `EA OFFLINE`, `FIXTURE` or `MT5`.

Health check in another PowerShell window:

```powershell
curl.exe http://127.0.0.1:8089/api/v1/health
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
6. Settings tab (editable): change a field such as `risk.risk_pct`; the row is
   marked `modified` and the counter shows unsaved changes. Press **Apply
   changes**; a toast confirms and `config/settings.yaml` is updated. Enter an
   invalid number (or a server-rejected value such as `risk.risk_pct = 999`) and
   check the inline/banner error; **Discard** restores the saved values. Locked
   fields (`general.host`, `general.port`) and hidden secrets are disabled.
7. Settings > General > **Feed & engine restart**: current feed and engine state
   are shown. Choose `fixture` (or `mt5`) and press **Restart engine**; confirm
   the dialog and wait for the toast "Engine restarted". The feed chip and panel
   update. API equivalent:
   `curl.exe -X POST http://127.0.0.1:8089/api/v1/engine/restart -H "Content-Type: application/json" -d "{\"feed\":\"fixture\"}"`.

## 4. Allow WebRequest and attach the EA

1. In MT5: **Tools > Options > Expert Advisors > Allow WebRequest for listed URL**
   and add exactly `http://127.0.0.1:8089` **and** `http://127.0.0.1:18089`
   (18089 is the optional control socket port; without it the EA still works via
   HTTP polling and the HUD shows `CONTROL : http polling`).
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
curl.exe -X POST http://127.0.0.1:8089/api/v1/engine/recompute
curl.exe http://127.0.0.1:8089/api/v1/status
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
curl.exe "http://127.0.0.1:8089/api/v1/signal?symbol=EURUSD&timeframe=M15"
```

## 6b. Context sync checks (Phase 2)

- Change timeframe in the WebUI title bar (for example M15 to H1) while the EA
  is attached: the chart switches to H1, the HUD shows `SYNCING` briefly then
  `ONLINE`, and `GET /api/v1/status` shows `context.context_rev` increased with
  `updated_by: "webui"` and `syncing: false`.
- Change the chart timeframe in MT5 (for example H1 to M30) while the engine
  runs: the WebUI status bar updates to M30 and `config/settings.yaml` is
  updated; `GET /api/v1/status` shows `updated_by: "ea"`.
- Within 2 s after a WebUI change, the old chart reporting its old context is
  ignored (`reason: "debounce_echo"`) instead of pulling the context back
  (no ping-pong).
- During a chart switch a transient 409 shows `SYNCING` in the HUD, not
  `MISMATCH`.
- `curl.exe http://127.0.0.1:8089/api/v1/status` includes `context` with
  `symbol`, `broker_symbol`, `timeframe`, `context_rev`, `updated_by`,
  `updated_utc`, `syncing`.

## 6c. Walk-forward evaluation checks (Phase 2 fix)

Run this on the Windows PC with MT5 real data (XAUUSD plus the active
timeframe/template); fixture data only exercises the mechanics.

1. Set the active symbol/timeframe/template in Settings, connect the EA, and
   open the WebUI **Evaluation** tab.
2. Click **Run evaluation**. The report is generated for the current active
   setting and saved under `data/evaluation/`.
3. Check the active template panel:
   - `VALIDATED`: release gate passes; directional overlay may activate.
   - `REJECTED` / `INSUFFICIENT_DATA`: the gate stays strict (no directional
     signal). The banner lists `Insufficient data:` reasons (if any) and each
     failed criterion (`actual`, `rule`, criterion label), and the criteria
     table marks it `FAIL`.
4. Change a setting that affects evaluation (symbol, timeframe, active
   template, template version/definition, backtest or market-state parameters)
   without re-running: the Evaluation tab shows an `Evaluation stale` warning
   listing the changed setting, and `/api/v1/templates` marks the active row
   `STALE` (`release_status: "stale"`).
5. Re-run evaluation after the change; the stale warning disappears and
   `GET /api/v1/evaluation/summary` shows `walk_forward.stale: false`,
   `evaluated_settings`, and `failed_criteria`.

## 7. Settings and safety

- `PUT /api/v1/settings` with `risk.risk_pct = 999` returns 422 with
  `fields: {"risk.risk_pct": ...}`; the WebUI shows the same error inline and in
  the banner without losing the draft.
- Changing `general.port` or `general.host` via the API returns 422 (locked to
  `127.0.0.1:8089`), and those fields are disabled in the Settings tab.
- Removing the EA or stopping it: after the heartbeat timeout (15 s) the WebUI
  switches to `EA OFFLINE` and the next signal reports `INSUFFICIENT_DATA`
  (`ea_offline`).
- The EA never opens orders: check the MT5 Journal/Trade tab - no trades appear.

## 8. Phase 6 forward demo test (4-8 weeks)

Phase 6 only needs a short smoke check in the sandbox; the real forward test runs
here on the Windows PC with MT5:

1. Compile `PES_EA_Connector/Predictive_Engine_Connector.mq5` in MetaEditor (F7)
   and attach it to the XAUUSD M15 chart on a **demo** account.
2. Keep the engine and the EA running during market hours for 4-8 weeks or until
   at least 200 signals have been published. No extra step is needed: after
   `expires_at_utc` the engine resolves each signal into `hit`/`miss`/`timeout`
   and records the EA `received`/`expired` acknowledgements.
3. Open the WebUI Evaluation tab and check the **Forward vs Backtest** panel:
   Forward vs Backtest table, scoreboard (win rate, pips, profit factor,
   per-template and weekly), calibration (Brier, ECE, reliability bins) and the
   rolling Brier vs OOS drift chart. The same data is available from
   `GET /api/v1/forward/summary` (append `?refresh=1` to bypass the 10 s cache).
4. Expected after enough resolved signals (default `forward.min_resolved = 20`,
   `forward.drift_min_samples = 20`, `forward.rolling_window = 50`):
   - status `OK` when rolling forward Brier stays within `forward.drift_margin`
     (default 0.08) of the OOS Brier; the model keeps its OOS verdict.
   - status `DRIFT` when rolling forward Brier exceeds OOS by the margin: a
     `drift.warning` event appears in `/api/v1/logs?type=drift.warning`,
     `data/models/registry.json` shows `status: "under_review"` and
     `promoted: false`, new signals show `verdict: "UNDER_REVIEW"` and stay
     non-directional. The model is not promoted until a later OK check clears it.
   - status `INSUFFICIENT_DATA` before the minimum sample is reached.
5. Check `data/signals/acks.jsonl`: each signal should have `received` and
   (after expiry) `expired` entries from the EA, and the MT5 Experts log should
   show `signal received` / `signal expired` lines.
6. Record the demo run result (dates, signal count, win rate, forward Brier,
   OOS Brier, drift status) for the Phase 7 review.

## 8b. Phase 3 checks (diagnostics, flexibility, request id)

- `curl.exe http://127.0.0.1:8089/api/v1/health` includes `feed`,
  `mt5_connected`, `ea_online`, `ea_engine_status`, `socket_clients`,
  `last_cycle`, `last_error`, and the response has an `X-Request-ID` header
  (send your own `X-Request-ID: test-1` header and it is echoed back).
- Overview tab shows a **Diagnostics** panel. With MT5 closed and the EA not
  attached it lists `FEED_FIXTURE` (WARN) and `EA_OFFLINE` (WARN), each with a
  concrete fix. Attach the EA and the `EA_OFFLINE` item disappears.
- Open MetaTrader 5 after the engine started on fixture (launcher without
  `--feed fixture`): within `market_data.mt5_reconnect_interval_seconds`
  (default 30 s) the feed switches to MT5 without restarting the engine, the
  log shows `feed.switched`, and `/api/v1/health` shows `feed: "mt5"`.
  Turn `market_data.auto_reconnect_mt5` off in Settings to disable this.
- Settings tab has an **Engine Control** section (`control.command_ttl_seconds`)
  and the EA Connector section uses `ea.use_socket`. Old keys
  `ea.socket_enabled` and `ea.command_ttl_seconds` in an existing
  `settings.yaml` are still accepted and mapped on load.
- The Market Data Sources section hides optional external sources (MT5
  calendar, Alpha Vantage, OSINT) by default; use **Show optional external
  sources** to reveal them.
- Errors keep the shape `{"error": {"code", "message", "fields"}}` and carry
  the same `X-Request-ID` response header as the request.

## 9. Shutdown

File > Exit in the WebUI, or Ctrl+C in the launcher console. The engine stops
cleanly, writes an `engine.stopped` event, and the server closes.
