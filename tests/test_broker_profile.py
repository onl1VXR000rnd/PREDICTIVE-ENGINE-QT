"""Fase 1 (L0): Broker Profile auto+override, data quality API, schema round-trip."""

from __future__ import annotations

import copy
import json

from conftest import ANCHOR_UTC, make_snapshot
from core.broker_profile import BrokerProfileStore
from core.contracts import validate_document
from conftest import connect_ea


def test_broker_profile_defaults_without_ea(client):
    r = client.get("/api/v1/broker/profile")
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("broker_profile", doc)
    assert doc["broker_company"] == ""
    assert doc["terminal_build"] == 0
    assert doc["account"] == {"currency": "USD", "leverage": 1, "trade_mode": "unknown"}
    assert doc["symbol"]["active_symbol"] == "XAUUSD"
    assert doc["symbol"]["broker_name"] == "XAUUSD"
    assert doc["symbol"]["sessions_source"] == "fallback"
    assert len(doc["symbol"]["sessions_trade"]) > 0
    assert doc["commission"]["status"] == "unknown"
    assert doc["commission"]["per_lot_round_turn"] is None
    assert doc["overrides"] == {"commission_per_lot_round_turn": None}
    assert doc["history_quality"]["bars"] == 0
    assert doc["spread"]["samples"] == 0


def test_broker_profile_auto_from_snapshot_and_compute(client, config_dir):
    connect_ea(client, bid=2650.00, ask=2650.24, gmt_offset=120)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text

    doc = client.get("/api/v1/broker/profile").json()
    validate_document("broker_profile", doc)
    assert doc["broker_company"] == "Test Broker Ltd"
    assert doc["terminal_build"] == 5000
    assert doc["account"] == {"currency": "USD", "leverage": 100, "trade_mode": "demo"}
    assert doc["gmt_offset_minutes"] == 120
    assert doc["dst_active"] is False
    assert doc["symbol"]["broker_name"] == "XAUUSD"
    assert doc["symbol"]["digits"] == 2
    assert doc["symbol"]["contract_size"] == 100.0
    assert doc["symbol"]["sessions_source"] == "ea"
    assert len(doc["symbol"]["sessions_trade"]) == 5
    assert doc["spread"]["samples"] == 1
    assert doc["spread"]["median_pips"] == 2.4
    assert doc["history_quality"]["bars"] == 800
    assert doc["history_quality"]["gaps"] == 0
    assert doc["history_quality"]["duplicates"] == 0
    assert doc["history_quality"]["coverage_pct"] == 100.0
    # Profil dipersist di config/broker_profile.json.
    saved = json.loads((config_dir / "broker_profile.json").read_text(encoding="utf-8"))
    assert saved["schema_version"] == "1.0.0"
    validate_document("broker_profile", saved)


def test_broker_profile_commission_from_snapshot_estimate(client):
    snap = make_snapshot(ANCHOR_UTC)
    snap["commission_estimate"] = {
        "known": True,
        "per_lot_round_turn": 6.5,
        "source": "deal_history",
    }
    connect_ea(client, snapshot=snap)
    doc = client.get("/api/v1/broker/profile").json()
    validate_document("broker_profile", doc)
    assert doc["commission"] == {
        "per_lot_round_turn": 6.5,
        "status": "estimated",
        "source": "deal_history",
    }


def test_broker_profile_override_manual_persist_and_reset(client, config_dir, store, app):
    r = client.put("/api/v1/broker/overrides", json={"commission_per_lot_round_turn": 7.5})
    assert r.status_code == 200, r.text
    doc = r.json()
    validate_document("broker_profile", doc)
    assert doc["commission"]["status"] == "manual"
    assert doc["commission"]["per_lot_round_turn"] == 7.5
    assert doc["commission"]["source"] == "manual_override"
    assert doc["overrides"]["commission_per_lot_round_turn"] == 7.5

    saved = json.loads((config_dir / "broker_profile.json").read_text(encoding="utf-8"))
    assert saved["overrides"]["commission_per_lot_round_turn"] == 7.5

    # Override bertahan di instance baru (simulasi restart).
    reloaded = BrokerProfileStore(store=store, bar_store=app.state.bar_store)
    assert reloaded.overrides()["commission_per_lot_round_turn"] == 7.5
    assert reloaded.build()["commission"]["status"] == "manual"

    # Reset ke AUTO (null).
    r2 = client.put("/api/v1/broker/overrides", json={"commission_per_lot_round_turn": None})
    assert r2.status_code == 200, r2.text
    doc2 = r2.json()
    assert doc2["commission"]["status"] == "unknown"
    assert doc2["commission"]["per_lot_round_turn"] is None
    assert doc2["overrides"]["commission_per_lot_round_turn"] is None


def test_broker_override_validation_errors(client):
    cases = [
        ({"commission_per_lot_round_turn": -1}, "commission_per_lot_round_turn"),
        ({"commission_per_lot_round_turn": "cheap"}, "commission_per_lot_round_turn"),
        ({"commission_per_lot_round_turn": True}, "commission_per_lot_round_turn"),
        ({}, "commission_per_lot_round_turn"),
        ({"leverage": 500}, "leverage"),
    ]
    for payload, field in cases:
        r = client.put("/api/v1/broker/overrides", json=payload)
        assert r.status_code == 422, (payload, r.text)
        body = r.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert field in body["error"]["fields"]
    r = client.put("/api/v1/broker/overrides", json=[1, 2])
    assert r.status_code == 422
    assert "<root>" in r.json()["error"]["fields"]


def test_broker_override_invalid_json_is_400(client):
    r = client.put(
        "/api/v1/broker/overrides",
        content="{not json",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_JSON"


def test_data_quality_endpoint_reports_history_and_gates(client, app):
    connect_ea(client)
    assert client.post("/api/v1/engine/recompute").status_code == 200
    q = client.get("/api/v1/data/quality")
    assert q.status_code == 200, q.text
    body = q.json()
    assert body["feed"] == "fixture"
    assert body["connected"] is True
    assert body["active"]["symbol"] == "XAUUSD"
    assert body["active"]["timeframe"] == "M15"
    assert body["active"]["bars_required"] == 500
    assert body["history_quality"]["bars"] == 800
    assert body["last_data_quality"]["bars_available"] == 800
    assert body["last_data_quality"]["fresh"] is True
    assert body["last_sync"]["mode"] == "backfill"
    assert body["last_status"] == "OK"
    assert len(body["series"]) == 1
    assert body["last_cycle_utc"] is not None

    # Status endpoint menyertakan history_quality + sync untuk status bar realtime.
    st = client.get("/api/v1/status").json()
    assert st["history_quality"]["bars"] == 800
    assert st["sync"]["mode"] == "backfill"


def test_broker_profile_schema_round_trip_across_states(client):
    for step in ("default", "ea", "recompute", "override"):
        if step == "ea":
            connect_ea(client)
        elif step == "recompute":
            assert client.post("/api/v1/engine/recompute").status_code == 200
        elif step == "override":
            assert client.put(
                "/api/v1/broker/overrides", json={"commission_per_lot_round_turn": 3.25}
            ).status_code == 200
        doc = copy.deepcopy(client.get("/api/v1/broker/profile").json())
        validate_document("broker_profile", doc)
        json.dumps(doc)
