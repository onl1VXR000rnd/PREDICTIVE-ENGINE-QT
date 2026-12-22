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
