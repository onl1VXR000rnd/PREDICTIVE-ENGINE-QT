"""Phase 6 tests: forward demo test - scoreboard, calibration drift vs OOS, under_review."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from conftest import connect_ea
from core.config import ForwardSettings
from core.forward import (
    apply_drift_status,
    build_forward_report,
    build_scoreboard,
    calibration_rows,
    calibration_stats,
    directional_probability,
    extract_oos_reference,
    rolling_brier,
    summarize_acks,
)
from core.models import ModelRegistry
from core.signal_engine import SignalEngine

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)


def _signal(sid, *, direction="UP", p_up=0.75, p_down=0.25, ts="2026-12-16T14:00:00Z", template_id="trend_follow"):
    return {
        "id": sid,
        "idempotency_key": sid,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "direction": direction,
        "probability": {"up": p_up, "down": p_down, "neutral": 0.0},
        "preset": {"template_id": template_id, "template_version": "1.0.0"},
        "as_of_bar_close_utc": ts,
    }


def _row(sid, outcome, *, p=0.75, direction="UP", pips=None, ts="2026-12-16T14:00:00Z", template_id="trend_follow"):
    return {
        "signal": _signal(sid, direction=direction, p_up=p, p_down=1 - p, ts=ts, template_id=template_id),
        "outcome": outcome,
        "outcome_detail": None if pips is None else {"pips": pips},
    }


def test_directional_probability_follows_signal_direction():
    assert directional_probability(_signal("a", direction="UP", p_up=0.8, p_down=0.2)) == pytest.approx(0.8)
    assert directional_probability(_signal("b", direction="DOWN", p_up=0.8, p_down=0.2)) == pytest.approx(0.2)
    assert directional_probability(_signal("c", direction="UNCERTAIN")) is None


def test_calibration_stats_brier_logloss_ece_and_reliability():
    pairs = [(0.8, 1), (0.8, 1), (0.2, 0), (0.5, 0)]
    stats = calibration_stats(pairs, bins=10)
    assert stats["n"] == 4
    assert stats["brier"] == pytest.approx(0.0925, abs=1e-6)
    assert stats["ece"] == pytest.approx(0.275, abs=1e-6)
    assert stats["base_rate"] == pytest.approx(0.5)
    assert stats["log_loss"] is not None and stats["log_loss"] > 0
    assert len(stats["reliability"]) == 10
    assert sum(b["count"] for b in stats["reliability"]) == 4
    populated = [b for b in stats["reliability"] if b["count"] > 0]
    assert len(populated) == 3

    empty = calibration_stats([], bins=10)
    assert empty["n"] == 0
    assert empty["brier"] is None
    assert empty["reliability"] == []


def test_build_scoreboard_counts_wins_pips_and_groups():
    rows = [
        _row("s1", "hit", pips=4.0, ts="2026-12-16T10:00:00Z"),
        _row("s2", "miss", pips=-2.0, ts="2026-12-16T10:15:00Z"),
        _row("s3", "timeout", pips=0.5, ts="2026-12-16T10:30:00Z"),
        _row("s4", "pending", ts="2026-12-16T10:45:00Z"),
        _row("s5", "none", direction="UNCERTAIN", ts="2026-12-16T11:00:00Z", template_id="vol_regime_only"),
    ]
    board = build_scoreboard(rows)
    assert board["signals"] == 5
    assert board["directional"] == 4
    assert board["resolved"] == 3
    assert board["barrier"] == 2
    assert board["hit"] == 1 and board["miss"] == 1
    assert board["timeout"] == 1 and board["pending"] == 1 and board["none"] == 1
    assert board["win_rate"] == pytest.approx(0.5)
    assert board["sum_pips"] == pytest.approx(2.5)
    assert board["avg_pips"] == pytest.approx(0.83)
    assert board["gross_profit_pips"] == pytest.approx(4.5)
    assert board["gross_loss_pips"] == pytest.approx(2.0)
    assert board["profit_factor"] == pytest.approx(2.25)
    assert board["last_signal_utc"] == "2026-12-16T11:00:00Z"
    assert board["last_resolved_utc"] == "2026-12-16T10:30:00Z"
    assert set(board["by_template"]) == {"trend_follow", "vol_regime_only"}
    assert board["by_template"]["trend_follow"]["signals"] == 4
    assert len(board["weekly"]) == 1
    assert board["weekly"][0]["week_start_utc"] == "2026-12-14"
    assert board["weekly"][0]["signals"] == 5


def test_calibration_rows_only_uses_barrier_resolved_directional():
    rows = [
        _row("b", "miss", p=0.8, direction="DOWN", ts="2026-12-16T11:00:00Z"),
        _row("a", "hit", p=0.8, ts="2026-12-16T10:00:00Z"),
        _row("c", "timeout", p=0.7, ts="2026-12-16T12:00:00Z"),
        _row("d", "pending", p=0.7, ts="2026-12-16T13:00:00Z"),
        _row("e", "hit", direction="UNCERTAIN", ts="2026-12-16T14:00:00Z"),
    ]
    pairs = calibration_rows(rows)
    assert pairs == [(0.8, 1), (pytest.approx(0.2), 0)]


def test_rolling_brier_is_causal_with_window_and_min_samples():
    pairs = [(0.9, 1), (0.1, 0), (0.8, 0)]
    out = rolling_brier(pairs, window=3, min_samples=2)
    assert out == [
        {"i": 0, "n": 2, "brier": pytest.approx(0.01)},
        {"i": 1, "n": 3, "brier": pytest.approx(0.22)},
    ]
    win2 = rolling_brier(pairs, window=2, min_samples=2)
    assert [entry["n"] for entry in win2] == [2, 2]
    assert win2[1]["brier"] == pytest.approx((0.01 + 0.64) / 2)
    assert rolling_brier(pairs, window=3, min_samples=3) == [
        {"i": 0, "n": 3, "brier": pytest.approx(0.22)}
    ]


def test_summarize_acks_and_extract_oos_reference():
    acks = [
        {"status": "received", "received_utc": "2026-12-16T10:00:00Z"},
        {"status": "expired", "received_utc": "2026-12-16T11:00:00Z"},
        {"status": "weird", "received_utc": "2026-12-16T09:00:00Z"},
    ]
    summary = summarize_acks(acks)
    assert summary["total"] == 3
    assert summary["received"] == 1
    assert summary["displayed"] == 0
    assert summary["ignored"] == 0
    assert summary["expired"] == 1
    assert summary["other"] == 1
    assert summary["last_ack_utc"] == "2026-12-16T11:00:00Z"

    wf = {
        "verdict": "VALIDATED",
        "generated_utc": "2026-12-16T09:00:00Z",
        "overall": {
            "brier": 0.2,
            "ece": 0.03,
            "win_rate": 0.55,
            "profit_factor": 1.4,
            "avg_trade_pips": 1.2,
            "n_trades": 40,
        },
    }
    ref = extract_oos_reference(wf)
    assert ref["brier"] == pytest.approx(0.2)
    assert ref["verdict"] == "VALIDATED"
    assert ref["n_trades"] == 40
    assert extract_oos_reference(None) is None
    assert extract_oos_reference({"verdict": "VALIDATED"}) is None


def _cfg(**kwargs):
    base = {
        "min_resolved": 5,
        "drift_min_samples": 5,
        "rolling_window": 5,
        "drift_margin": 0.08,
        "ece_bins": 10,
        "bar_limit": 6000,
    }
    base.update(kwargs)
    return ForwardSettings(**base)


def test_forward_report_insufficient_data_before_min_resolved():
    rows = [_row(f"s{i}", "hit", p=0.75) for i in range(4)]
    report = build_forward_report(
        rows,
        forward_cfg=_cfg(),
        oos={"brier": 0.20, "verdict": "VALIDATED"},
        template_id="trend_follow",
        template_version="1.0.0",
        registry_entry={"verdict": "VALIDATED", "status": "validated", "promoted": True},
        acks=[],
        now=NOW,
    )
    assert report["available"] is False
    assert report["status"] == "INSUFFICIENT_DATA"
    assert report["drift"]["status"] == "INSUFFICIENT_DATA"
    assert report["drift"]["drifted"] is False
    assert report["model"]["status"] == "validated"
    assert report["model"]["under_review"] is False
    assert report["model"]["promoted"] is True
    assert report["vs_backtest"]["delta_brier"] is None


def test_forward_report_ok_when_forward_matches_oos():
    rows = [_row(f"s{i}", "hit", p=0.75, pips=2.0) for i in range(5)]
    report = build_forward_report(
        rows,
        forward_cfg=_cfg(),
        oos={"brier": 0.20, "verdict": "VALIDATED", "n_trades": 40},
        template_id="trend_follow",
        template_version="1.0.0",
        registry_entry={"verdict": "VALIDATED", "status": "validated", "promoted": True},
        acks=[{"status": "received"}],
        now=NOW,
    )
    assert report["available"] is True
    assert report["status"] == "OK"
    assert report["drift"]["drifted"] is False
    assert report["calibration"]["brier"] == pytest.approx(0.0625)
    assert report["drift"]["forward_rolling_brier"] == pytest.approx(0.0625)
    assert report["drift"]["delta_brier"] == pytest.approx(0.0625 - 0.20, abs=1e-6)
    assert report["model"]["status"] == "validated"
    assert report["model"]["promoted"] is True
    assert report["vs_backtest"]["backtest"]["brier"] == pytest.approx(0.20)
    assert report["acks"]["total"] == 1
    assert report["scoreboard"]["win_rate"] == pytest.approx(1.0)


def test_forward_report_drift_flags_under_review_and_not_promoted():
    rows = [
        _row("s0", "hit", p=0.9),
        _row("s1", "miss", p=0.9),
        _row("s2", "miss", p=0.9),
        _row("s3", "hit", p=0.9),
        _row("s4", "miss", p=0.9),
    ]
    report = build_forward_report(
        rows,
        forward_cfg=_cfg(),
        oos={"brier": 0.20, "verdict": "VALIDATED"},
        template_id="trend_follow",
        template_version="1.0.0",
        registry_entry={"verdict": "VALIDATED", "status": "validated", "promoted": True},
        acks=[],
        now=NOW,
    )
    assert report["status"] == "DRIFT"
    assert report["drift"]["drifted"] is True
    assert report["drift"]["forward_rolling_brier"] == pytest.approx(0.49)
    assert report["drift"]["delta_brier"] == pytest.approx(0.29)
    assert report["model"]["status"] == "under_review"
    assert report["model"]["under_review"] is True
    assert report["model"]["promoted"] is False
    assert "under_review" in report["drift"]["reason"]


def test_forward_report_without_oos_reference_does_not_change_model():
    rows = [_row(f"s{i}", "hit", p=0.75) for i in range(5)]
    report = build_forward_report(
        rows,
        forward_cfg=_cfg(),
        oos=None,
        template_id="trend_follow",
        template_version=None,
        registry_entry=None,
        now=NOW,
    )
    assert report["status"] == "NO_OOS_REFERENCE"
    assert report["vs_backtest"]["backtest"] is None
    assert report["model"]["under_review"] is False
    assert report["model"]["promoted"] is False


def test_apply_drift_status_marks_and_clears_under_review(tmp_path):
    registry = ModelRegistry(tmp_path)
    registry.upsert(
        "trend_follow",
        {"verdict": "VALIDATED", "status": "validated", "promoted": True, "status_reason": "ok"},
    )

    drift = apply_drift_status(registry, "trend_follow", drift_status="DRIFT", reason="brier above margin", now=NOW)
    assert drift == {
        "changed": True,
        "status": "under_review",
        "promoted": False,
        "under_review": True,
    }
    entry = registry.load()["models"]["trend_follow"]
    assert entry["status"] == "under_review"
    assert entry["promoted"] is False
    assert entry["status_reason"] == "brier above margin"
    assert entry["status_updated_utc"] == "2026-12-16T15:00:00Z"

    unchanged = apply_drift_status(registry, "trend_follow", drift_status="INSUFFICIENT_DATA", reason="few", now=NOW)
    assert unchanged["changed"] is False
    assert unchanged["status"] == "under_review"
    assert registry.load()["models"]["trend_follow"]["status"] == "under_review"

    recovered = apply_drift_status(registry, "trend_follow", drift_status="OK", reason="ok", now=NOW)
    assert recovered == {
        "changed": True,
        "status": "validated",
        "promoted": True,
        "under_review": False,
    }
    entry = registry.load()["models"]["trend_follow"]
    assert entry["status"] == "validated"
    assert entry["promoted"] is True

    missing = apply_drift_status(registry, "unknown", drift_status="DRIFT", reason="x", now=NOW)
    assert missing == {"changed": False, "status": None, "promoted": False, "under_review": False}


def test_forward_settings_validation(store):
    assert store.settings.forward.rolling_window >= store.settings.forward.drift_min_samples
    assert store.settings.forward.min_resolved == 20
    with pytest.raises(ValidationError):
        ForwardSettings(drift_min_samples=10, rolling_window=5)
    with pytest.raises(ValidationError):
        ForwardSettings(min_resolved=0)


def test_under_review_template_blocks_live_overlay(store):
    store.registry.load()
    template = store.registry.templates["trend_follow"]
    report = {
        "verdict": "VALIDATED",
        "template_version": template.version,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "probabilities_for_live": {"UP": {"up": 0.7, "down": 0.2, "neutral": 0.1}},
    }
    fake = SimpleNamespace(
        evaluation=SimpleNamespace(latest=lambda: {"templates": {"trend_follow": report}}),
        bar_store=SimpleNamespace(get_bars=lambda *args, **kwargs: []),
        model_under_review=lambda template_id: True,
    )
    overlay = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=datetime(2026, 12, 16, 14, 30, tzinfo=UTC),
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert overlay["validated"] is False
    assert overlay["verdict"] == "UNDER_REVIEW"
    assert overlay["direction"] == "UNCERTAIN"


def test_forward_summary_endpoint_empty(client):
    r = client.get("/api/v1/forward/summary")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "INSUFFICIENT_DATA"
    assert body["scoreboard"]["signals"] == 0
    assert body["drift"]["status"] == "INSUFFICIENT_DATA"
    assert body["model"]["under_review"] is False
    assert body["model"]["promoted"] is False
    assert "model" in body and "acks" in body

    summary = client.get("/api/v1/evaluation/summary")
    assert summary.status_code == 200, summary.text
    assert summary.json()["forward"]["status"] == "INSUFFICIENT_DATA"


def test_signal_ack_publishes_event(client):
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    r = client.post(
        "/api/v1/ea/signal-ack",
        json={
            "idempotency_key": doc["idempotency_key"],
            "signal_id": doc["id"],
            "status": "expired",
            "sent_utc": "2026-12-16T14:15:04Z",
        },
    )
    assert r.status_code == 200, r.text
    logs = client.get("/api/v1/logs?type=signal.ack").json()
    assert logs["count"] >= 1
    assert any(event["level"] == "WARN" for event in logs["events"])


def test_engine_forward_report_detects_drift_and_updates_registry(client, store, monkeypatch):
    engine = client.app.state.engine
    storage = client.app.state.storage
    template_id = store.settings.strategy.template
    registry = ModelRegistry(storage.root)
    registry.upsert(
        template_id,
        {"verdict": "VALIDATED", "status": "validated", "promoted": True, "template_version": "1.0.0"},
    )
    patched_settings = store.settings.model_copy(
        update={"forward": _cfg()}
    )
    monkeypatch.setattr(store, "_settings", patched_settings)
    monkeypatch.setattr(
        engine.evaluation,
        "latest",
        lambda: {
            "templates": {
                template_id: {
                    "verdict": "VALIDATED",
                    "template_version": "1.0.0",
                    "overall": {"brier": 0.20, "n_trades": 50},
                }
            }
        },
    )

    outcomes = ["hit", "miss", "miss", "hit", "miss"]
    docs = []
    for i, outcome in enumerate(outcomes):
        ts = (datetime(2026, 12, 16, 10, 0, tzinfo=UTC) + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        doc = _signal(f"fwd-{i}", p_up=0.9, p_down=0.1, ts=ts, template_id=template_id)
        docs.append(doc)
        storage.write_signal(doc)

    by_id = {doc["id"]: outcome for doc, outcome in zip(docs, outcomes)}
    monkeypatch.setattr(
        engine,
        "signal_outcome",
        lambda doc, **kwargs: {
            "outcome": by_id[doc["id"]],
            "outcome_detail": {"pips": 1.0 if by_id[doc["id"]] == "hit" else -1.0},
        },
    )

    report = engine.forward_report(ttl_seconds=0.0)
    assert report["template_id"] == template_id
    assert report["status"] == "DRIFT"
    assert report["scoreboard"]["signals"] == 5
    assert report["model"]["status"] == "under_review"
    assert report["model"]["promoted"] is False
    assert engine.model_under_review(template_id) is True
    assert registry.load()["models"][template_id]["status"] == "under_review"

    logs = client.get("/api/v1/logs?type=drift.warning").json()
    assert logs["count"] >= 1
    assert logs["events"][-1]["data"]["template_id"] == template_id
    assert logs["events"][-1]["data"]["model_status"] == "under_review"

    template = store.registry.templates[template_id]
    overlay = engine._template_overlay(
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=datetime(2026, 12, 16, 12, 0, tzinfo=UTC),
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert overlay["verdict"] == "UNDER_REVIEW"
    assert overlay["validated"] is False
