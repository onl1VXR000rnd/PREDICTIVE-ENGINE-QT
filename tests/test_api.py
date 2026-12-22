"""API smoke tests: health, status, signal, EA flow, settings, logs, SSE."""

from __future__ import annotations

import json

import pytest

from conftest import connect_ea, make_handshake, make_heartbeat, make_snapshot
from core.contracts import validate_document


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["phase"] == 6
    assert body["schema_version"] == "1.0.0"
    assert body["service"] == "PREDICTIVE ENGINE"


def test_initial_status_has_ea_offline_and_no_signal(client):
    r = client.get("/api/v1/status")
    assert r.status_code == 200
    body = r.json()
    assert body["engine"]["running"] is False
    assert body["ea"]["online"] is False
    assert body["signal"] is None
    assert body["data_quality"] is None
    assert body["active"]["symbol"] == "XAUUSD"
    assert body["active"]["timeframe"] == "M15"
    assert body["active"]["template_id"] == "vol_regime_only"


def test_signal_is_404_no_signal_before_first_compute(client):
    r = client.get("/api/v1/signal")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NO_SIGNAL"
    r = client.get("/api/v1/signals")
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_recompute_without_ea_gives_insufficient_data(client):
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("signal", doc)
    assert doc["status"] == "INSUFFICIENT_DATA"
    assert doc["action_label"] == "INSUFFICIENT_DATA"
    assert doc["gate"] == "WAIT"
    assert doc["direction"] == "UNCERTAIN"
    assert doc["status_reasons"]
    assert "ea_offline" in doc["data_quality"]["missing"]

    r = client.get("/api/v1/signal?symbol=EURUSD&timeframe=M15")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SYMBOL_MISMATCH"


def test_ea_handshake_heartbeat_snapshot_recompute_flow(client, feed):
    hs = client.post("/api/v1/ea/handshake", json=make_handshake())
    assert hs.status_code == 200, hs.text
    body = hs.json()
    assert body["accepted"] is True
    assert body["chart_symbol_match"] is True
    assert body["chart_timeframe_match"] is True

    hb = client.post("/api/v1/ea/heartbeat", json=make_heartbeat())
    assert hb.status_code == 200, hb.text
    assert hb.json()["online"] is True
    assert hb.json()["request_snapshot"] is False

    snap = client.post("/api/v1/ea/snapshot", json=make_snapshot())
    assert snap.status_code == 200, snap.text
    sbody = snap.json()
    assert sbody["ok"] is True
    assert sbody["snapshot_id"]
    storage = client.app.state.storage
    assert storage.snapshot_latest_path.is_file()

    st = client.get("/api/v1/status").json()
    assert st["ea"]["online"] is True
    assert st["ea"]["ea_version"] == "1.0.0"

    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("signal", doc)
    assert doc["status"] == "OK"
    assert doc["action_label"] == "HOLD"
    assert doc["action"] == "HOLD"
    assert doc["gate"] == "WAIT"
    assert doc["direction"] == "UNCERTAIN"
    assert doc["trend_regime"] == "NEUTRAL"
    assert doc["probability"] == {"up": 0.5, "down": 0.5, "neutral": 0.0}
    assert doc["confidence"] == 0.0
    assert len(doc["reasons"]) >= 1
    assert doc["preset"]["model_id"] == "stub_rule"
    # Phase 2 (L1): every bar-close signal carries market state fields.
    assert doc["volatility"]["method"] in ("gjr_garch", "ewma")
    assert doc["volatility"]["horizon_bars"] == doc["horizon_bars"]
    assert doc["volatility"]["forecast_sigma_pips"] > 0
    assert doc["volatility"]["annualized_pct"] > 0
    assert doc["regime"]["label"] in ("calm", "active", "stress")
    assert abs(sum(doc["regime"][k] for k in ("calm", "active", "stress")) - 1.0) < 1e-4
    assert doc["trend"]["kalman_level"] > 0
    assert isinstance(doc["trend"]["kalman_slope_pips_per_bar"], float)
    assert isinstance(doc["trend"]["z_score"], float)

    same = client.get("/api/v1/signal?symbol=XAUUSD&timeframe=M15")
    assert same.status_code == 200
    assert same.json()["id"] == doc["id"]
    broker_alias = client.get(f"/api/v1/signal?symbol={doc['broker_symbol']}&timeframe=M15")
    assert broker_alias.status_code == 200

    listed = client.get("/api/v1/signals").json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == doc["id"]
    assert listed["items"][0]["action_label"] == "HOLD"

    by_id = client.get(f"/api/v1/signals/{doc['id']}")
    assert by_id.status_code == 200
    assert by_id.json()["id"] == doc["id"]
    assert client.get("/api/v1/signals/does-not-exist").status_code == 404

    # Recompute pada bar yang sama idempoten: log tetap 1 baris.
    r2 = client.post("/api/v1/engine/recompute")
    assert r2.status_code == 200
    assert r2.json()["id"] == doc["id"]
    assert r2.json()["data_hash"] == doc["data_hash"]
    lines = [ln for ln in storage.signal_log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    latest = storage.signals_latest_dir / "XAUUSD_M15.json"
    assert json.loads(latest.read_text(encoding="utf-8"))["id"] == doc["id"]

    # filter list
    assert client.get("/api/v1/signals?action_label=HOLD").json()["total"] == 1
    assert client.get("/api/v1/signals?action_label=BUY").json()["total"] == 0
    assert client.get("/api/v1/signals?status=OK&symbol=XAUUSD").json()["total"] == 1


def test_ea_signal_ack_is_stored(client):
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    r = client.post(
        "/api/v1/ea/signal-ack",
        json={
            "idempotency_key": doc["idempotency_key"],
            "signal_id": doc["id"],
            "status": "displayed",
            "sent_utc": "2026-12-16T14:15:04Z",
        },
    )
    assert r.status_code == 200, r.text
    assert client.app.state.storage.acks_path.is_file()
    acks = client.app.state.storage.acks_path.read_text(encoding="utf-8").splitlines()
    assert len(acks) == 1


def test_invalid_snapshot_is_422_validation_error(client):
    snap = make_snapshot()
    snap["account"]["login_hash"] = "not-a-hash"
    r = client.post("/api/v1/ea/snapshot", json=snap)
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert any("login_hash" in key for key in (body["error"].get("fields") or {}))


def test_heartbeat_ask_below_bid_is_rejected(client):
    r = client.post("/api/v1/ea/heartbeat", json=make_heartbeat(bid=2650.5, ask=2650.1))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_settings_get_put_and_validation(client):
    r = client.get("/api/v1/settings")
    assert r.status_code == 200
    body = r.json()
    assert "general.port" in body["read_only_fields"]
    settings = body["settings"]

    bad = json.loads(json.dumps(settings))
    bad["risk"]["risk_pct"] = 999
    r = client.put("/api/v1/settings", json=bad)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert "risk.risk_pct" in err["fields"]

    bad_port = json.loads(json.dumps(settings))
    bad_port["general"]["port"] = 9000
    r = client.put("/api/v1/settings", json=bad_port)
    assert r.status_code == 422
    assert "general.port" in r.json()["error"]["fields"]

    good = json.loads(json.dumps(settings))
    good["risk"]["risk_pct"] = 0.75
    r = client.put("/api/v1/settings", json=good)
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["settings"]["risk"]["risk_pct"] == 0.75
    assert {"path": "risk.risk_pct", "old": 0.5, "new": 0.75} in payload["diff"]

    r = client.put("/api/v1/settings", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_JSON"


def test_templates_and_ea_config_endpoints(client):
    r = client.get("/api/v1/templates")
    assert r.status_code == 200
    body = r.json()
    assert body["active"] == "vol_regime_only"
    entry = next(t for t in body["templates"] if t["id"] == "vol_regime_only")
    assert entry["valid"] is True

    r = client.get("/api/v1/ea/config")
    assert r.status_code == 200
    cfg = r.json()
    assert cfg["schema_version"] == "1.0.0"
    assert isinstance(cfg["indicators"], list)
    assert cfg["heartbeat_seconds"] == 5
    assert cfg["snapshot_interval_seconds"] == 60


def test_logs_engine_start_stop_and_events(client):
    r = client.post("/api/v1/engine/start")
    assert r.status_code == 200
    assert r.json()["running"] is True
    r = client.post("/api/v1/engine/start")
    assert r.json()["changed"] is False
    r = client.post("/api/v1/engine/stop")
    assert r.status_code == 200
    assert r.json()["running"] is False
    r = client.post("/api/v1/engine/stop")
    assert r.json()["changed"] is False

    connect_ea(client)
    client.post("/api/v1/engine/recompute")
    logs = client.get("/api/v1/logs?limit=100").json()
    assert logs["count"] >= 1
    types = {e["type"] for e in logs["events"]}
    assert "signal.published" in types
    assert "ea.connected" in types
    only_warn_errors = client.get("/api/v1/logs?level=ERROR").json()
    assert all(e["level"] == "ERROR" for e in only_warn_errors["events"])
    assert client.get("/api/v1/logs?level=NOPE").status_code == 422


def test_shutdown_calls_callback(tmp_path, store, feed):
    from fastapi.testclient import TestClient

    from core.server import create_app

    called = {"n": 0}

    def cb():
        called["n"] += 1

    app = create_app(store=store, feed=feed, data_dir=tmp_path / "data", clock=feed.clock, shutdown_callback=cb)
    with TestClient(app) as c:
        r = c.post("/api/v1/engine/shutdown")
        assert r.status_code == 200
        assert r.json() == {"shutting_down": True}
        assert called["n"] == 1


def test_sse_stream_sends_connected_comment(client):
    with client.stream("GET", "/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        first = next(lines)
        assert first == ": connected"


def test_webui_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "PREDICTIVE ENGINE" in r.text
    assert r.headers.get("cache-control") == "no-cache"
    assert client.get("/app.js").status_code == 200
    assert client.get("/styles.css").status_code == 200


def test_market_state_and_evaluation_endpoints(client):
    r = client.get("/api/v1/market-state/latest")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NO_MARKET_STATE"
    summary = client.get("/api/v1/evaluation/summary")
    assert summary.status_code == 200
    body = summary.json()
    assert body["available"] is False
    assert body["evaluation"] is None
    assert body["walk_forward"]["available"] is False
    assert body["run"]["state"] in ("idle", "done")

    connect_ea(client)
    computed = client.post("/api/v1/engine/recompute")
    assert computed.status_code == 200, computed.text

    state_res = client.get("/api/v1/market-state/latest")
    assert state_res.status_code == 200
    state = state_res.json()
    assert state["kind"] == "market_state"
    assert state["volatility"]["method"] in ("gjr_garch", "ewma")
    assert state["regime"]["label"] in ("calm", "active", "stress")
    assert "z_score" in state["trend"]
    assert len(state["series"]) > 0

    summary_res = client.get("/api/v1/evaluation/summary")
    assert summary_res.status_code == 200
    data = summary_res.json()
    assert data["available"] is True
    evaluation = data["evaluation"]
    assert evaluation["kind"] == "evaluation_l1"
    assert evaluation["available"] is True
    assert evaluation["garch"]["qlike"] is not None
    assert evaluation["ewma"]["qlike"] is not None
    assert evaluation["hmm"]["oos_loglik_per_bar"] is not None


def test_evaluation_run_api_end_to_end(client, app):
    import time

    from core.contracts import validate_document

    connect_ea(client)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    assert r.json()["action_label"] == "HOLD"

    pre = client.get("/api/v1/evaluation/summary")
    assert pre.status_code == 200
    pre_body = pre.json()
    assert pre_body["walk_forward"]["available"] is False
    assert pre_body["run"]["state"] in ("idle", "done")

    started = client.post("/api/v1/evaluation/run")
    assert started.status_code == 202, started.text
    assert started.json()["status"] == "started"

    body = None
    for _ in range(150):
        summary = client.get("/api/v1/evaluation/summary")
        assert summary.status_code == 200
        body = summary.json()
        if body["run"]["state"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert body is not None and body["run"]["state"] == "done", body and body["run"]
    assert body["run"]["error"] is None

    wf = body["walk_forward"]
    assert wf["available"] is True
    assert wf["active_template_id"] == "vol_regime_only"
    assert wf["verdict"] == "INSUFFICIENT_DATA"
    assert set(wf["artifacts"].keys()) == {"trend_follow", "vol_regime_only", "mean_reversion", "breakout", "conservative"}
    assert {row["template_id"] for row in wf["comparison"]} == {"trend_follow", "vol_regime_only", "mean_reversion", "breakout", "conservative"}

    root = app.state.storage.root / "evaluation"
    assert (root / "latest.json").is_file()
    assert (root / "comparison.csv").is_file()
    for name in (
        "trend_follow_latest.json",
        "trend_follow_fold_metrics.csv",
        "trend_follow_trades.csv",
        "trend_follow_release_gate.csv",
    ):
        assert (root / name).is_file(), name

    templates = client.get("/api/v1/templates")
    assert templates.status_code == 200
    entries = {t["id"]: t for t in templates.json()["templates"]}
    assert entries["vol_regime_only"]["release_status"] == "insufficient_data"
    assert entries["trend_follow"]["release_status"] in ("rejected", "insufficient_data")
    assert entries["trend_follow"]["evaluation"]["template_id"] == "trend_follow"

    again = client.post("/api/v1/engine/recompute")
    assert again.status_code == 200, again.text
    doc = again.json()
    validate_document("signal", doc)
    assert doc["preset"]["model_id"] == "stub_rule"


def test_settings_template_switch_updates_active(client):
    settings = client.get("/api/v1/settings").json()["settings"]
    assert settings["strategy"]["template"] == "vol_regime_only"

    payload = json.loads(json.dumps(settings))
    payload["strategy"]["template"] = "trend_follow"
    r = client.put("/api/v1/settings", json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["strategy"]["template"] == "trend_follow"
    assert {"path": "strategy.template", "old": "vol_regime_only", "new": "trend_follow"} in r.json()["diff"]
    assert client.get("/api/v1/templates").json()["active"] == "trend_follow"

    bad = json.loads(json.dumps(payload))
    bad["strategy"]["template"] = "does_not_exist"
    r = client.put("/api/v1/settings", json=bad)
    assert r.status_code == 422
    assert "strategy.template" in r.json()["error"]["fields"]


def test_models_endpoint_lists_registry(client):
    r = client.get("/api/v1/models")
    assert r.status_code == 200
    body = r.json()
    assert body["schema_version"] == "1.0.0"
    assert isinstance(body["models"], list)
    assert body["available"] is bool(body["models"])


def test_events_stream_closes_cleanly_on_shutdown(tmp_path, store, feed):
    from fastapi.testclient import TestClient

    from core.server import create_app

    app = create_app(store=store, feed=feed, data_dir=tmp_path / "data", clock=feed.clock)
    with TestClient(app) as client:
        with client.stream("GET", "/events") as response:
            assert response.status_code == 200
            assert response.headers["connection"] == "close"
            lines = response.iter_lines()
            assert next(lines) == ": connected"
            app.state.sse_stop.set()
            rest = list(lines)
            assert any("shutting_down" in line for line in rest)


def test_phase3_health_fields_diagnostics_and_request_id(client):
    r = client.get("/api/v1/health", headers={"X-Request-ID": "req-test-phase3"})
    assert r.status_code == 200
    assert r.headers["X-Request-ID"] == "req-test-phase3"
    body = r.json()
    for key in (
        "feed",
        "mt5_connected",
        "ea_online",
        "ea_engine_status",
        "socket_clients",
        "last_cycle",
        "last_error",
    ):
        assert key in body, key
    assert body["feed"] == "fixture"
    assert body["mt5_connected"] is False
    assert body["ea_online"] is False
    assert body["ea_engine_status"] == "OFFLINE"
    assert body["socket_clients"] == 0
    assert body["engine_status"] in ("OK", "DEGRADED", "ERROR")

    auto = client.get("/api/v1/health")
    assert auto.headers["X-Request-ID"]
    assert auto.headers["X-Request-ID"] != "req-test-phase3"

    odd = client.get("/api/v1/health", headers={"X-Request-ID": "bad value/<>"})
    assert odd.headers["X-Request-ID"] != "bad value/<>"
    assert len(odd.headers["X-Request-ID"]) == 12

    status = client.get("/api/v1/status").json()
    assert status["health"]["feed"] == "fixture"
    assert status["health"]["ea_engine_status"] == "OFFLINE"
    for key in ("feed", "mt5_connected", "ea_online", "ea_engine_status", "socket_clients", "last_cycle", "last_error"):
        assert key in status["health"], key
    diagnostics = status["diagnostics"]
    codes = {item["code"] for item in diagnostics}
    assert "EA_OFFLINE" in codes
    assert "FEED_FIXTURE" in codes
    for item in diagnostics:
        assert item["severity"] in ("INFO", "WARN", "ERROR")
        assert item["title"] and item["detail"] and item["fix"]

    bad = client.get("/api/v1/signal?symbol=bad%20symbol")
    assert bad.status_code == 409
    assert bad.headers["X-Request-ID"]
    assert set(bad.json()["error"]) == {"code", "message", "fields"}


def test_phase3_settings_control_section_roundtrip(client):
    payload = client.get("/api/v1/settings").json()["settings"]
    payload["control"]["command_ttl_seconds"] = 20
    payload["market_data"]["auto_reconnect_mt5"] = False
    r = client.put("/api/v1/settings", json=payload)
    assert r.status_code == 200, r.text
    updated = r.json()["settings"]
    assert updated["control"]["command_ttl_seconds"] == 20
    assert updated["market_data"]["auto_reconnect_mt5"] is False
    eaconf = client.get("/api/v1/ea/config").json()
    assert "use_socket" in eaconf and "socket_enabled" in eaconf
    assert eaconf["use_socket"] == eaconf["socket_enabled"]


def test_phase3_diagnostics_ea_online_drops_ea_offline(client):
    connect_ea(client, symbol="XAUUSD", timeframe="M15")
    status = client.get("/api/v1/status").json()
    codes = {item["code"] for item in status["diagnostics"]}
    assert "EA_OFFLINE" not in codes
    assert status["health"]["ea_online"] is True


def test_evaluation_summary_exposes_stale_and_failed_criteria(client):
    import time

    started = client.post("/api/v1/evaluation/run")
    assert started.status_code == 202, started.text
    body = None
    for _ in range(150):
        summary = client.get("/api/v1/evaluation/summary")
        assert summary.status_code == 200
        body = summary.json()
        if body["run"]["state"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert body is not None and body["run"]["state"] == "done"
    wf = body["walk_forward"]
    assert wf["stale"] is False
    assert wf["failed_criteria"]
    assert wf["insufficient_reasons"]
    assert wf["current_settings"]["template_id"] == "vol_regime_only"
    assert wf["evaluated_settings"]["symbol"] == "XAUUSD"

    payload = client.get("/api/v1/settings").json()["settings"]
    payload["symbol"]["timeframe"] = "H4"
    assert client.put("/api/v1/settings", json=payload).status_code == 200
    summary = client.get("/api/v1/evaluation/summary").json()
    stale = summary["walk_forward"]
    assert stale["stale"] is True
    assert any("Timeframe" in reason for reason in stale["stale_reasons"])
    templates = client.get("/api/v1/templates").json()
    entries = {t["id"]: t for t in templates["templates"]}
    assert entries["vol_regime_only"]["release_status"] == "stale"
    assert entries["vol_regime_only"]["stale"] is True


def test_signal_exposes_policy_verdict_and_provisional_fields(client):
    connect_ea(client)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("signal", doc)
    assert doc["signal_policy"] == "validated_only"
    assert doc["provisional"] is False
    assert doc["provisional_label"] is None
    assert doc["verdict"] == "NOT_EVALUATED"


def test_directional_provisional_policy_emits_labelled_direction(client):
    connect_ea(client)
    settings = client.get("/api/v1/settings").json()["settings"]
    settings["strategy"]["template"] = "trend_follow"
    settings["strategy"]["signal_policy"] = "directional_provisional"
    settings["decision"]["theta_dir"] = 0.50
    settings["decision"]["theta_margin"] = 0.0
    settings["decision"]["theta_ev_pips"] = -10.0
    r = client.put("/api/v1/settings", json=settings)
    assert r.status_code == 200, r.text
    assert {"path": "strategy.signal_policy", "old": "validated_only", "new": "directional_provisional"} in r.json()["diff"]

    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("signal", doc)
    assert doc["signal_policy"] == "directional_provisional"
    assert doc["verdict"] != "VALIDATED"
    assert doc["provisional"] is True
    assert doc["provisional_label"] == "PROVISIONAL — belum tervalidasi"
    assert doc["blockers"]
    assert "PROVISIONAL — belum tervalidasi" in doc["reasons"][0]


def test_directional_provisional_policy_can_emit_buy_without_validated_verdict(client, app, monkeypatch):
    from core.signal_engine import PROVISIONAL_LABEL

    connect_ea(client)
    settings = client.get("/api/v1/settings").json()["settings"]
    settings["strategy"]["template"] = "trend_follow"
    settings["strategy"]["signal_policy"] = "directional_provisional"
    settings["decision"]["theta_dir"] = 0.50
    settings["decision"]["theta_margin"] = 0.0
    settings["decision"]["theta_ev_pips"] = -10.0
    r = client.put("/api/v1/settings", json=settings)
    assert r.status_code == 200, r.text

    fake_overlay = {
        "validated": False,
        "provisional": True,
        "provisional_label": PROVISIONAL_LABEL,
        "signal_policy": "directional_provisional",
        "verdict": "REJECTED",
        "candidate": "UP",
        "direction": "UP",
        "probability": {"up": 0.62, "down": 0.20, "neutral": 0.18},
        "confidence": 0.62,
        "ev_net": {"pips": 5.0, "cost_pips": 2.0, "gross_pips": 7.0},
        "ev_net_pips": 5.0,
        "p_tp_before_sl": 0.62,
        "expected_move": {"pips": 6.0, "atr_ratio": 0.5},
        "model_id": "baseline_trend_follow",
        "model_version": "1.0.0",
        "probability_source": "oos_conditional_frequency",
        "probability_diagnostics": {
            "source": "oos_conditional_frequency",
            "theta_dir": 0.5,
            "p_meta": None,
            "p_fav": 0.62,
            "passes_theta_dir": True,
            "meta_skipped_reason": None,
        },
        "blockers": ["release-gate verdict is REJECTED"],
        "failed_criteria": [],
        "insufficient_reasons": [],
        "ml": None,
    }
    monkeypatch.setattr(app.state.engine, "_template_overlay", lambda **kwargs: dict(fake_overlay))

    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("signal", doc)
    assert doc["verdict"] == "REJECTED"
    assert doc["provisional"] is True
    assert doc["provisional_label"] == PROVISIONAL_LABEL
    assert doc["action"] == "BUY"
    assert doc["action_label"] == "BUY"
    assert doc["direction"] == "UP"
    assert doc["probability"]["up"] == pytest.approx(0.62)
    assert doc["p_tp_before_sl"] == pytest.approx(0.62)
    assert doc["ev_net"]["pips"] == pytest.approx(5.0)
    assert doc["reasons"][0].startswith(PROVISIONAL_LABEL)
