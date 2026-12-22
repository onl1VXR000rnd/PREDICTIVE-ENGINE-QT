"""Fase 1: kanal kontrol non-trading — CommandStore SQLite, endpoint HTTP, socket TCP.

Kanal kontrol hanya mengizinkan `sync_context`, `recompute`, `ping`.
Tidak ada tipe order trading (side/volume/sl/tp/ticket) di kontrak ini.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import ANCHOR_UTC, connect_ea, make_handshake, make_heartbeat
from core.commands import CommandStore
from core.ea_socket import EaSocketServer, new_session_token
from core.signal_engine import EventBus


@pytest.fixture
def no_socket_config(config_dir):
    """Config test dengan kanal kontrol TCP dimatikan (fokus HTTP polling)."""

    settings_path = Path(config_dir) / "settings.yaml"
    text = settings_path.read_text(encoding="utf-8")
    settings_path.write_text(text.replace("socket_enabled: false", "socket_enabled: false"), encoding="utf-8")
    return config_dir


# ------------------------------------------------------------------ allowlist
def test_command_allowlist_rejects_trading_types(client):
    for bad_type in ("buy", "sell", "open_market", "close_all", "modify_order"):
        r = client.post(
            "/api/v1/ea/commands",
            json={"type": bad_type, "params": {"volume": 0.1}},
            headers={"Idempotency-Key": f"bad-{bad_type}"},
        )
        assert r.status_code == 422, (bad_type, r.text)
        assert r.json()["error"]["code"] == "COMMAND_TYPE_NOT_ALLOWED"
        assert "sync_context" in r.json()["error"]["message"]
    assert client.get("/api/v1/ea/commands").json()["total"]["pending"] == 0
    assert client.post("/api/v1/ea/commands/next", json={}).status_code == 204


def test_command_create_replay_and_conflict(client):
    body = {"type": "recompute", "params": {}}
    first = client.post("/api/v1/ea/commands", json=body, headers={"Idempotency-Key": "key-1"})
    assert first.status_code == 202, first.text
    doc = first.json()
    assert doc["status"] == "pending"
    assert doc["expires_utc"] >= doc["created_utc"]

    replay = client.post("/api/v1/ea/commands", json=body, headers={"Idempotency-Key": "key-1"})
    assert replay.status_code == 200, replay.text
    assert replay.json()["command_id"] == doc["command_id"]

    conflict = client.post(
        "/api/v1/ea/commands", json={"type": "recompute", "params": {"force": True}}, headers={"Idempotency-Key": "key-1"}
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    missing = client.post("/api/v1/ea/commands", json=body)
    assert missing.status_code == 422

    listed = client.get("/api/v1/ea/commands")
    assert listed.json()["count"] == 1
    detail = client.get(f"/api/v1/ea/commands/{doc['command_id']}")
    assert detail.json()["type"] == "recompute"
    unknown = client.get("/api/v1/ea/commands/does-not-exist")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "COMMAND_NOT_FOUND"


def test_command_next_delivers_once_then_result_completes(client):
    created = client.post(
        "/api/v1/ea/commands", json={"type": "sync_context", "params": {"symbol": "XAUUSD", "timeframe": "H1"}},
        headers={"Idempotency-Key": "sync-1"},
    )
    assert created.status_code == 202
    command_id = created.json()["command_id"]

    first = client.post("/api/v1/ea/commands/next", json={"ea_id": "ea-test"})
    assert first.status_code == 200, first.text
    delivered = first.json()["command"]
    assert delivered["command_id"] == command_id
    assert delivered["status"] == "delivered"
    assert delivered["ea_id"] == "ea-test"

    assert client.post("/api/v1/ea/commands/next", json={}).status_code == 204

    done = client.post(
        f"/api/v1/ea/commands/{command_id}/result",
        json={"status": "done", "completed_utc": "2026-12-16T14:15:10Z"},
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "done"

    again = client.post(f"/api/v1/ea/commands/{command_id}/result", json={"status": "failed", "error": "late"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "COMMAND_ALREADY_FINISHED"

    bad_status = client.post(f"/api/v1/ea/commands/{command_id}/result", json={"status": "maybe"})
    assert bad_status.status_code == 422
    assert bad_status.json()["error"]["code"] == "VALIDATION_ERROR"

    failed_path = client.post(
        "/api/v1/ea/commands",
        json={"type": "ping", "params": {}},
        headers={"Idempotency-Key": "ping-1"},
    )
    failed_id = failed_path.json()["command_id"]
    client.post("/api/v1/ea/commands/next", json={})
    failed = client.post(
        f"/api/v1/ea/commands/{failed_id}/result",
        json={"status": "failed", "error": "context mismatch"},
    )
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"
    assert failed.json()["error"] == "context mismatch"

    logs = client.get("/api/v1/logs?limit=100").json()
    types = {e["type"] for e in logs["events"]}
    assert {"command.created", "command.delivered", "command.result"} <= types


def test_command_store_expires_stale_pending(tmp_path):
    store = CommandStore(tmp_path / "db" / "commands.sqlite")
    now = ANCHOR_UTC
    doc, created = store.create(
        command_type="ping",
        params={},
        idempotency_key="ttl-1",
        now=now,
        ttl_seconds=5,
    )
    assert created is True
    assert doc["status"] == "pending"
    assert store.next_pending(now=now + timedelta(seconds=4)) is not None

    doc2, _ = store.create(command_type="ping", params={}, idempotency_key="ttl-2", now=now, ttl_seconds=5)
    assert store.next_pending(now=now + timedelta(seconds=11)) is None
    assert store.get(doc2["command_id"])["status"] == "expired"
    assert store.get(doc2["command_id"])["error"] == "expired before delivery"
    assert store.list(status="expired", now=now + timedelta(seconds=12))[0]["command_id"] == doc2["command_id"]
    store.close()


# ------------------------------------------------------------- engine status
def test_handshake_and_heartbeat_carry_engine_status(client):
    handshake = client.post("/api/v1/ea/handshake", json=make_handshake("XAUUSD", "M15"))
    assert handshake.status_code == 200, handshake.text
    body = handshake.json()
    assert body["socket"]["enabled"] is False
    assert body["socket"]["session_token"] is None
    assert body["engine"]["status"] in ("OK", "DEGRADED", "ERROR")
    assert body["engine"]["feed"] == "fixture"
    assert body["context"]["requested_timeframe"] == "M15"
    assert isinstance(body["engine"]["status_reasons"], list)

    heartbeat = client.post("/api/v1/ea/heartbeat", json=make_heartbeat(ANCHOR_UTC))
    assert heartbeat.status_code == 200, heartbeat.text
    engine_block = heartbeat.json()["engine"]
    assert engine_block["status"] in ("OK", "DEGRADED", "ERROR")
    assert set(engine_block) >= {"status", "status_reasons", "feed", "last_cycle_utc", "last_error", "commands"}


def test_signal_response_carries_engine_status(client):
    connect_ea(client)
    client.post("/api/v1/engine/recompute")
    body = client.get("/api/v1/signal").json()
    assert "engine" in body
    assert body["engine"]["status"] in ("OK", "DEGRADED", "ERROR")
    assert body["engine"]["feed"] == "fixture"


def test_control_status_endpoint(client):
    body = client.get("/api/v1/control/status").json()
    assert body["allowed_types"] == ["sync_context", "recompute", "ping"]
    assert body["socket"]["running"] is False
    assert body["engine"]["status"] in ("OK", "DEGRADED", "ERROR")


# --------------------------------------------------------------------- socket
def test_socket_server_auth_command_result_roundtrip(tmp_path):
    async def scenario() -> None:
        commands = CommandStore(tmp_path / "db" / "commands.sqlite")
        bus = EventBus(clock=lambda: ANCHOR_UTC)
        token = new_session_token()
        server = EaSocketServer(
            host="127.0.0.1",
            port=0,
            session_token=token,
            commands=commands,
            bus=bus,
            clock=lambda: ANCHOR_UTC,
        )
        assert await server.start() is True
        assert server.status()["running"] is True
        assert server.status()["port"] > 0

        reader, writer = await asyncio.open_connection("127.0.0.1", server.status()["port"])
        writer.write((json.dumps({"type": "auth", "session_token": "wrong"}) + "\n").encode())
        await writer.drain()
        reply = json.loads((await asyncio.wait_for(reader.readline(), timeout=5)).decode())
        assert reply["type"] == "auth_failed"

        reader2, writer2 = await asyncio.open_connection("127.0.0.1", server.status()["port"])
        writer2.write(
            (json.dumps({"type": "auth", "session_token": token, "ea_id": "ea-1", "symbol": "XAUUSD", "timeframe": "H1"}) + "\n").encode()
        )
        await writer2.drain()
        welcome = json.loads((await asyncio.wait_for(reader2.readline(), timeout=5)).decode())
        assert welcome["type"] == "welcome"
        assert server.status()["client_count"] == 1

        doc, created = commands.create(
            command_type="recompute",
            params={},
            idempotency_key="sock-1",
            now=ANCHOR_UTC,
        )
        assert created is True
        server.push_command(doc)
        frame = json.loads((await asyncio.wait_for(reader2.readline(), timeout=5)).decode())
        assert frame["type"] == "command"
        assert frame["command"]["command_id"] == doc["command_id"]

        writer2.write(
            (json.dumps({"type": "result", "id": doc["command_id"], "status": "done", "completed_utc": "2026-12-16T14:15:30Z"}) + "\n").encode()
        )
        await writer2.drain()
        for _ in range(50):
            if commands.get(doc["command_id"])["status"] == "done":
                break
            await asyncio.sleep(0.05)
        assert commands.get(doc["command_id"])["status"] == "done"
        event_types = [e["type"] for e in bus.history(limit=50)]
        assert "command.result" in event_types

        writer2.write((json.dumps({"type": "context", "symbol": "XAUUSD", "timeframe": "H1", "context_rev": 3}) + "\n").encode())
        await writer2.drain()
        for _ in range(50):
            if "ea.context" in [e["type"] for e in bus.history(limit=50)]:
                break
            await asyncio.sleep(0.05)
        assert "ea.context" in [e["type"] for e in bus.history(limit=50)]

        writer2.close()
        writer.close()
        await server.stop()
        assert server.status()["running"] is False
        commands.close()

    asyncio.run(asyncio.wait_for(scenario(), timeout=15))


def test_socket_server_reports_bind_failure(tmp_path, monkeypatch):
    import core.ea_socket as ea_socket_module

    async def scenario() -> None:
        commands = CommandStore(tmp_path / "db" / "c.sqlite")
        bus = EventBus(clock=lambda: ANCHOR_UTC)
        server = EaSocketServer(
            host="127.0.0.1",
            port=0,
            session_token="t",
            commands=commands,
            bus=bus,
            clock=lambda: ANCHOR_UTC,
        )
        original = ea_socket_module.asyncio.start_server

        async def failing_start_server(*args, **kwargs):
            raise OSError("address in use")

        monkeypatch.setattr(ea_socket_module.asyncio, "start_server", failing_start_server)
        assert await server.start() is False
        assert server.status()["running"] is False
        assert server.status()["recent_errors"], "bind failure harus tercatat"
        monkeypatch.setattr(ea_socket_module.asyncio, "start_server", original)
        assert await server.start() is True
        await server.stop()
        commands.close()

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))


# --------------------------------------------------- context sync (Fase 2)
def _settings_payload(client, **overrides):
    payload = json.loads(json.dumps(client.get("/api/v1/settings").json()["settings"]))
    for path, value in overrides.items():
        section, field = path.split(".", 1)
        payload[section][field] = value
    return payload


def test_webui_context_change_pushes_sync_command(client):
    r = client.put(
        "/api/v1/settings",
        json=_settings_payload(client, **{"symbol.symbol": "EURUSD", "symbol.timeframe": "H1"}),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    ctx = body["context"]
    assert ctx["symbol"] == "EURUSD"
    assert ctx["timeframe"] == "H1"
    assert ctx["context_rev"] == 2
    assert ctx["updated_by"] == "webui"
    assert ctx["syncing"] is False
    sync_id = body["sync_command_id"]

    command = client.get(f"/api/v1/ea/commands/{sync_id}").json()
    assert command["type"] == "sync_context"
    assert command["params"]["symbol"] == "EURUSD"
    assert command["params"]["timeframe"] == "H1"
    assert command["params"]["context_rev"] == 2
    assert command["status"] == "pending"

    types = {e["type"] for e in client.get("/api/v1/logs?limit=100").json()["events"]}
    assert {"context.changed", "command.created"} <= types

    status = client.get("/api/v1/status").json()
    assert status["context"]["symbol"] == "EURUSD"
    assert status["context"]["timeframe"] == "H1"
    assert status["context"]["context_rev"] == 2

    unchanged = client.put("/api/v1/settings", json=_settings_payload(client))
    assert unchanged.status_code == 200
    assert unchanged.json()["context"]["context_rev"] == 2
    assert "sync_command_id" not in unchanged.json()


def test_ea_context_report_updates_settings_and_context(client):
    r = client.post("/api/v1/ea/context", json={"symbol": "XAUUSD", "timeframe": "H1", "context_rev": 0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] is True
    assert body["reason"] == "applied"
    assert body["context"]["symbol"] == "XAUUSD"
    assert body["context"]["timeframe"] == "H1"
    assert body["context"]["context_rev"] == 2
    assert body["context"]["updated_by"] == "ea"

    settings = client.get("/api/v1/settings").json()["settings"]
    assert settings["symbol"]["timeframe"] == "H1"

    again = client.post("/api/v1/ea/context", json={"symbol": "XAUUSD", "timeframe": "H1", "context_rev": 2})
    assert again.status_code == 200
    assert again.json()["accepted"] is False
    assert again.json()["reason"] == "unchanged"

    types = {e["type"] for e in client.get("/api/v1/logs?limit=100").json()["events"]}
    assert "context.changed" in types

    bad = client.post("/api/v1/ea/context", json={"symbol": "XAUUSD", "timeframe": "W1"})
    assert bad.status_code == 422


def test_ea_context_echo_debounced_after_webui_push(client):
    r = client.put(
        "/api/v1/settings",
        json=_settings_payload(client, **{"symbol.timeframe": "H4"}),
    )
    assert r.status_code == 200, r.text
    rev = r.json()["context"]["context_rev"]
    assert rev == 2

    echo = client.post("/api/v1/ea/context", json={"symbol": "XAUUSD", "timeframe": "M15", "context_rev": rev})
    assert echo.status_code == 200, echo.text
    assert echo.json()["accepted"] is False
    assert echo.json()["reason"] == "debounce_echo"
    assert echo.json()["context"]["timeframe"] == "H4"
    assert echo.json()["context"]["context_rev"] == rev
    assert client.get("/api/v1/settings").json()["settings"]["symbol"]["timeframe"] == "H4"

    newer = client.post("/api/v1/ea/context", json={"symbol": "XAUUSD", "timeframe": "M15", "context_rev": rev + 3})
    assert newer.status_code == 200, newer.text
    assert newer.json()["accepted"] is True
    assert newer.json()["reason"] == "applied"
    assert newer.json()["context"]["timeframe"] == "M15"
    assert newer.json()["context"]["context_rev"] == rev + 4
    assert newer.json()["context"]["updated_by"] == "ea"


def test_context_store_debounce_persistence_and_rev(tmp_path):
    from core.context import DEBOUNCE_SECONDS, ContextStore

    t0 = ANCHOR_UTC
    path = tmp_path / "context.json"
    store = ContextStore(
        path,
        initial_symbol="XAUUSD",
        initial_timeframe="M15",
        initial_broker_symbol="XAUUSD",
        clock=lambda: t0,
    )
    assert store.snapshot()["context_rev"] == 1
    assert store.snapshot()["updated_by"] == "init"
    assert json.loads(path.read_text(encoding="utf-8"))["symbol"] == "XAUUSD"

    snap, changed = store.apply_webui(symbol="EURUSD", timeframe="H1", broker_symbol="EURUSD", now=t0)
    assert changed is True
    assert snap["context_rev"] == 2
    assert snap["updated_by"] == "webui"

    snap, changed = store.apply_webui(symbol="EURUSD", timeframe="H1", broker_symbol="EURUSD", now=t0)
    assert changed is False
    assert snap["context_rev"] == 2

    snap, accepted, reason = store.apply_ea(
        symbol="XAUUSD", timeframe="M15", incoming_rev=1, now=t0 + timedelta(seconds=DEBOUNCE_SECONDS - 0.5)
    )
    assert (accepted, reason) == (False, "debounce_echo")
    assert snap["symbol"] == "EURUSD"

    snap, accepted, reason = store.apply_ea(
        symbol="XAUUSD", timeframe="M15", incoming_rev=1, now=t0 + timedelta(seconds=DEBOUNCE_SECONDS + 1)
    )
    assert (accepted, reason) == (True, "applied")
    assert snap["symbol"] == "XAUUSD"
    assert snap["context_rev"] == 3
    assert snap["updated_by"] == "ea"

    snap, accepted, reason = store.apply_ea(symbol="XAUUSD", timeframe="M15", incoming_rev=3, now=t0)
    assert (accepted, reason) == (False, "unchanged")

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == store.snapshot()

    reloaded = ContextStore(
        path,
        initial_symbol="XAUUSD",
        initial_timeframe="M15",
        initial_broker_symbol="XAUUSD",
        clock=lambda: t0,
    )
    assert reloaded.snapshot()["context_rev"] == 3


def test_status_and_handshake_expose_context_and_syncing(client):
    connect_ea(client, symbol="XAUUSD", timeframe="M15")
    status = client.get("/api/v1/status").json()["context"]
    assert status["symbol"] == "XAUUSD"
    assert status["timeframe"] == "M15"
    assert status["context_rev"] == 1
    assert status["updated_by"] == "init"
    assert status["syncing"] is False
    assert status["ea_chart_symbol"] == "XAUUSD"
    assert status["ea_chart_timeframe"] == "M15"

    handshake = client.post("/api/v1/ea/handshake", json=make_handshake("XAUUSD", "M15")).json()
    assert handshake["context"]["context_rev"] == 1
    assert handshake["context"]["updated_by"] == "init"
    assert handshake["context"]["syncing"] is False
    assert handshake["context"]["sync_required"] is False

    r = client.put("/api/v1/settings", json=_settings_payload(client, **{"symbol.timeframe": "H1"}))
    assert r.status_code == 200, r.text
    assert r.json()["context"]["syncing"] is True
    handshake2 = client.post("/api/v1/ea/handshake", json=make_handshake("XAUUSD", "M15")).json()
    assert handshake2["context"]["timeframe"] == "H1"
    assert handshake2["context"]["context_rev"] == 2
    assert handshake2["context"]["syncing"] is True
    assert handshake2["context"]["sync_required"] is True


def test_socket_server_context_push_and_report(tmp_path):
    async def scenario() -> None:
        received: list[dict] = []
        commands = CommandStore(tmp_path / "db" / "c.sqlite")
        bus = EventBus(clock=lambda: ANCHOR_UTC)
        token = new_session_token()
        server = EaSocketServer(
            host="127.0.0.1",
            port=0,
            session_token=token,
            commands=commands,
            bus=bus,
            clock=lambda: ANCHOR_UTC,
            on_context=received.append,
        )
        assert await server.start() is True
        reader, writer = await asyncio.open_connection("127.0.0.1", server.status()["port"])
        writer.write(
            (json.dumps({"type": "auth", "session_token": token, "ea_id": "ea-1", "symbol": "XAUUSD", "timeframe": "M15"}) + "\n").encode()
        )
        await writer.drain()
        welcome = json.loads((await asyncio.wait_for(reader.readline(), timeout=5)).decode())
        assert welcome["type"] == "welcome"

        server.push_context(
            {"symbol": "EURUSD", "broker_symbol": "EURUSD", "timeframe": "H1", "context_rev": 4}
        )
        frame = json.loads((await asyncio.wait_for(reader.readline(), timeout=5)).decode())
        assert frame == {
            "type": "context",
            "symbol": "EURUSD",
            "broker_symbol": "EURUSD",
            "timeframe": "H1",
            "context_rev": 4,
        }

        writer.write(
            (json.dumps({"type": "context", "symbol": "XAUUSD", "timeframe": "H1", "context_rev": 5}) + "\n").encode()
        )
        await writer.drain()
        for _ in range(50):
            if received:
                break
            await asyncio.sleep(0.05)
        assert received and received[0]["symbol"] == "XAUUSD"
        assert received[0]["context_rev"] == 5
        assert not server.status()["recent_errors"]

        writer.close()
        await server.stop()
        commands.close()

    asyncio.run(asyncio.wait_for(scenario(), timeout=15))
