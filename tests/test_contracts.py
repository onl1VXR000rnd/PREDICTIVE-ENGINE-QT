"""Kontrak JSON Schema v1.0: validasi positif dan negatif."""

from __future__ import annotations

import copy

import pytest

from conftest import connect_ea, make_snapshot
from core.contracts import ContractError, validate_document


def _example_broker_profile() -> dict:
    return {
        "schema_version": "1.0.0",
        "updated_utc": "2026-12-16T14:15:03Z",
        "broker_company": "Test Broker Ltd",
        "terminal_build": 5000,
        "account": {"currency": "USD", "leverage": 100, "trade_mode": "demo"},
        "gmt_offset_minutes": 120,
        "dst_active": False,
        "symbol": {
            "active_symbol": "XAUUSD",
            "broker_name": "XAUUSD.pro",
            "digits": 2,
            "point": 0.01,
            "contract_size": 100.0,
            "tick_size": 0.01,
            "tick_value": 1.0,
            "swap_long": -50.0,
            "swap_short": -20.0,
            "stops_level_points": 0,
            "freeze_level_points": 0,
            "sessions_source": "ea",
            "sessions_trade": [{"day": 1, "from_min": 0, "to_min": 1439}],
        },
        "spread": {"median_pips": 2.4, "p95_pips": 4.1, "window_days": 30, "samples": 1200},
        "commission": {"per_lot_round_turn": 7.0, "status": "estimated", "source": "deal_history"},
        "history_quality": {
            "bars": 30000,
            "gaps": 0,
            "duplicates": 0,
            "first_bar_utc": "2024-01-02T00:00:00Z",
            "last_bar_utc": "2026-12-16T14:00:00Z",
            "coverage_pct": 99.8,
        },
        "overrides": {"commission_per_lot_round_turn": None},
    }


@pytest.fixture
def ok_signal(client):
    connect_ea(client)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    return r.json()


def test_generated_signal_passes_schema(ok_signal):
    validate_document("signal", ok_signal)
    assert ok_signal["status"] == "OK"
    assert ok_signal["action_label"] == "HOLD"
    assert ok_signal["gate"] == "WAIT"


def test_signal_probability_must_sum_to_one(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["probability"] = {"up": 0.6, "down": 0.6, "neutral": 0.0}
    with pytest.raises(ContractError) as exc:
        validate_document("signal", doc)
    assert any("probability" in e for e in exc.value.errors)


def test_signal_non_ok_status_cannot_be_buy(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["status"] = "WAIT_THROTTLE"
    doc["action"] = "BUY"
    doc["action_label"] = "BUY"
    doc["gate"] = "WAIT"
    with pytest.raises(ContractError):
        validate_document("signal", doc)


def test_signal_sell_cannot_have_long_gate(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["direction"] = "DOWN"
    doc["action"] = "SELL"
    doc["action_label"] = "SELL"
    doc["gate"] = "LONG"
    doc["ev_net"] = {"pips": 2.0, "cost_pips": 1.0, "gross_pips": 3.0}
    with pytest.raises(ContractError):
        validate_document("signal", doc)


def test_signal_id_prefix_and_horizon_minutes_are_checked(ok_signal):
    bad_prefix = copy.deepcopy(ok_signal)
    bad_prefix["id"] = "EURUSD-M15-" + ok_signal["id"].split("-", 2)[2]
    with pytest.raises(ContractError):
        validate_document("signal", bad_prefix)

    bad_horizon = copy.deepcopy(ok_signal)
    bad_horizon["horizon_minutes"] = bad_horizon["horizon_minutes"] + 15
    with pytest.raises(ContractError):
        validate_document("signal", bad_horizon)


def test_signal_additional_property_is_rejected(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["unexpected"] = 1
    with pytest.raises(ContractError):
        validate_document("signal", doc)


def test_ea_snapshot_fixture_valid_and_invalid_login_hash():
    snap = make_snapshot()
    validate_document("ea_snapshot", snap)
    bad = copy.deepcopy(snap)
    bad["account"]["login_hash"] = "12345678"
    with pytest.raises(ContractError) as exc:
        validate_document("ea_snapshot", bad)
    assert any("login_hash" in e for e in exc.value.errors)


def test_event_contract_valid_and_rejects_unknown_type():
    event = {
        "ts": "2026-12-16T14:15:03Z",
        "level": "INFO",
        "type": "engine.started",
        "message": "Engine started.",
    }
    validate_document("event", event)
    bad = dict(event, type="something.else")
    with pytest.raises(ContractError):
        validate_document("event", bad)
    bad_level = dict(event, level="TRACE")
    with pytest.raises(ContractError):
        validate_document("event", bad_level)


def test_broker_profile_contract():
    validate_document("broker_profile", _example_broker_profile())
    bad = _example_broker_profile()
    bad["symbol"]["sessions_source"] = "manual"
    with pytest.raises(ContractError):
        validate_document("broker_profile", bad)


def test_signal_exposes_blockers_and_probability_diagnostics(ok_signal):
    assert ok_signal["blockers"]
    assert all(set(b.keys()) == {"code", "message"} for b in ok_signal["blockers"])
    prob_diag = ok_signal["diagnostics"]["probability"]
    assert prob_diag["source"] in (
        "meta_model_per_bar",
        "oos_conditional_frequency",
        "base_rate",
        "fallback_base_rate",
    )
    assert "theta_dir" in prob_diag
    assert isinstance(prob_diag["passes_theta_dir"], bool)
    validate_document("signal", ok_signal)


def test_signal_contract_requires_blockers_for_hold(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["blockers"] = []
    with pytest.raises(ContractError) as exc:
        validate_document("signal", doc)
    assert any("blockers" in error for error in exc.value.errors)


def test_provisional_signal_requires_policy_and_label(ok_signal):
    doc = copy.deepcopy(ok_signal)
    doc["verdict"] = "REJECTED"
    doc["signal_policy"] = "directional_provisional"
    doc["provisional"] = True
    doc["provisional_label"] = "PROVISIONAL — belum tervalidasi"
    doc["action"] = "BUY"
    doc["action_label"] = "BUY"
    doc["gate"] = "LONG"
    doc["direction"] = "UP"
    doc["blockers"] = []
    validate_document("signal", doc)

    bad_policy = copy.deepcopy(doc)
    bad_policy["signal_policy"] = "validated_only"
    with pytest.raises(ContractError) as exc:
        validate_document("signal", bad_policy)
    assert any("provisional" in error for error in exc.value.errors)

    bad_label = copy.deepcopy(doc)
    bad_label["provisional_label"] = "BUY"
    with pytest.raises(ContractError) as exc:
        validate_document("signal", bad_label)
    assert any("provisional_label" in error for error in exc.value.errors)

    stale_label = copy.deepcopy(ok_signal)
    stale_label["provisional"] = False
    stale_label["provisional_label"] = "PROVISIONAL — belum tervalidasi"
    with pytest.raises(ContractError) as exc:
        validate_document("signal", stale_label)
    assert any("provisional_label" in error for error in exc.value.errors)
