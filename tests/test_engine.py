"""Engine gating, session helpers, FixtureFeed determinism and storage."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import ANCHOR_UTC, SATURDAY_UTC, connect_ea, make_snapshot
from core.data_feed import FixtureFeed, expected_bar_close, floor_utc
from core.server import create_app
from core.signal_engine import (
    is_market_open,
    latest_trading_bar_close,
    pip_size_from_point,
    resolve_sessions,
)
from core.storage import Storage


def _client(tmp_path, store, feed):
    app = create_app(store=store, feed=feed, data_dir=tmp_path / "data", clock=feed.clock)
    return TestClient(app, raise_server_exceptions=False), app


@pytest.fixture
def feed_store(store):
    return store


def test_fixture_feed_is_deterministic_and_clock_is_frozen():
    a = FixtureFeed(anchor_utc=ANCHOR_UTC)
    b = FixtureFeed(anchor_utc=ANCHOR_UTC)
    assert a.clock() == ANCHOR_UTC
    bars_a = a.get_bars("XAUUSD", "M15", limit=20)
    bars_b = b.get_bars("XAUUSD", "M15", limit=20)
    assert len(bars_a) == 20
    assert [x.close for x in bars_a] == [x.close for x in bars_b]
    assert a.bars_available("XAUUSD", "M15") >= 500
    last_close = bars_a[-1].open_time_utc.timestamp() + 15 * 60
    assert last_close == datetime(2026, 12, 16, 14, 15, tzinfo=timezone.utc).timestamp()
    assert a.spread_pips("XAUUSD") == 2.4


def test_fixture_feed_rolling_mode_uses_now_fn():
    fixed = datetime(2026, 12, 16, 14, 15, 3, tzinfo=timezone.utc)
    feed = FixtureFeed(anchor_utc=None, now_fn=lambda: fixed)
    assert feed.clock() == fixed
    bars = feed.get_bars("XAUUSD", "M15", limit=5)
    assert bars[-1].open_time_utc + timedelta(minutes=15) == floor_utc(fixed, 15 * 60)
    assert all(b.open_time_utc + timedelta(minutes=15) <= floor_utc(fixed, 15 * 60) for b in bars)
    # Rolling: jam maju 15 menit -> seri bar bergeser satu bar.
    fixed2 = fixed + timedelta(minutes=15)
    feed2 = FixtureFeed(anchor_utc=None, now_fn=lambda: fixed2)
    bars2 = feed2.get_bars("XAUUSD", "M15", limit=5)
    assert bars2[-1].open_time_utc == bars[-1].open_time_utc + timedelta(minutes=15)


def test_disconnected_feed_gives_insufficient_data_with_mt5_disconnected(tmp_path, store):
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC, connected=False)
    client, _ = _client(tmp_path, store, feed)
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    assert doc["status"] == "INSUFFICIENT_DATA"
    assert doc["action_label"] == "INSUFFICIENT_DATA"
    assert doc["gate"] == "WAIT"
    assert "mt5_disconnected" in doc["data_quality"]["missing"]
    assert doc["data_quality"]["bars_available"] == 0


def test_bars_below_required_is_insufficient(tmp_path, store):
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC, total_bars=800)
    client, _ = _client(tmp_path, store, feed)
    payload = client.get("/api/v1/settings").json()["settings"]
    payload["symbol"]["bars_required"] = 2000
    payload["symbol"]["backfill_bars"] = 30000
    assert client.put("/api/v1/settings", json=payload).status_code == 200
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    assert doc["status"] == "INSUFFICIENT_DATA"
    assert "bars_below_required" in doc["data_quality"]["missing"]
    assert doc["data_quality"]["bars_required"] == 2000


def test_saturday_anchor_gives_market_closed(tmp_path, store):
    feed = FixtureFeed(anchor_utc=SATURDAY_UTC)
    client, _ = _client(tmp_path, store, feed)
    connect_ea(client, now=SATURDAY_UTC)
    doc = client.post("/api/v1/engine/recompute").json()
    assert doc["status"] == "MARKET_CLOSED"
    assert doc["action_label"] == "MARKET_CLOSED"
    assert doc["action"] == "HOLD"
    assert doc["gate"] == "WAIT"
    assert any("Market closed" in r for r in doc["status_reasons"])
    assert doc["data_quality"]["missing"] == []


def test_high_spread_gives_wait_throttle(tmp_path, store):
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC, spread_pips=9.5)
    client, _ = _client(tmp_path, store, feed)
    snap = make_snapshot(bid=2650.00, ask=2650.95)  # 0.95 / 0.10 pip = 9.5 pips
    connect_ea(client, snapshot=snap)
    doc = client.post("/api/v1/engine/recompute").json()
    assert doc["status"] == "WAIT_THROTTLE"
    assert doc["action_label"] == "WAIT_THROTTLE"
    assert doc["action"] == "HOLD"
    assert doc["gate"] == "WAIT"
    assert doc["data_quality"]["spread_ok"] is False
    assert doc["data_quality"]["spread_pips"] == pytest.approx(9.5)
    assert any("Spread" in r for r in doc["status_reasons"])


def test_id_and_data_hash_are_deterministic_across_computes(client):
    connect_ea(client)
    first = client.post("/api/v1/engine/recompute").json()
    second = client.post("/api/v1/engine/recompute").json()
    assert first["id"] == second["id"]
    assert first["idempotency_key"] == second["idempotency_key"]
    assert first["data_hash"] == second["data_hash"]
    assert first["id"].startswith("XAUUSD-M15-2026-12-16T14:15:00Z-")
    storage = client.app.state.storage
    leftovers = list(storage.root.rglob("*.tmp"))
    assert leftovers == []


def _windows(days=(1, 2, 3, 4, 5), start=0, end=1439):
    return [(d, start, end) for d in days]


def test_is_market_open_respects_weekday_and_offset():
    windows = _windows()
    wed_14 = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    sat_12 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    assert is_market_open(wed_14, windows, 0) is True
    assert is_market_open(sat_12, windows, 0) is False
    # Offset +2 jam: Sabtu 23:30 UTC = Minggu 01:30 waktu broker -> tetap tutup.
    assert is_market_open(datetime(2026, 12, 19, 23, 30, tzinfo=timezone.utc), windows, 120) is False
    # Jumat 23:30 UTC dengan offset -2 jam = Jumat 21:30 waktu broker -> buka.
    assert is_market_open(datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc), windows, -120) is True
    # Senin 00:30 UTC dengan offset +60 = Senin 01:30 -> buka.
    assert is_market_open(datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc), windows, 60) is True
    # Window parsial 08:00-16:59 waktu broker.
    day_windows = _windows(start=480, end=1019)
    assert is_market_open(wed_14, day_windows, 0) is True
    assert is_market_open(datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc), day_windows, 0) is False
    assert is_market_open(datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc), day_windows, 0) is False
    # Batas inklusif.
    assert is_market_open(datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc), day_windows, 0) is True
    assert is_market_open(datetime(2026, 12, 16, 16, 59, tzinfo=timezone.utc), day_windows, 0) is True


def test_expected_bar_close_follows_broker_clock_for_d1_h4_and_intraday():
    now = datetime(2026, 12, 22, 14, 49, 54, tzinfo=timezone.utc)
    # Broker GMT+2 (Selasa 16:49 waktu broker): D1 yang sudah closed = Senin 2026-12-21.
    assert expected_bar_close(now, 86400, 120) == datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)
    # UTC murni (offset 0) tetap seperti floor_utc.
    assert expected_bar_close(now, 86400, 0) == datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
    # Broker GMT+3: batas D1 bergeser ke 21:00 UTC.
    assert expected_bar_close(now, 86400, 180) == datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc)
    # Zona DST (offset berubah +60 -> +120): batas D1 ikut offset aktif.
    assert expected_bar_close(now, 86400, 60) == datetime(2026, 12, 21, 23, 0, tzinfo=timezone.utc)
    # H4 ikut jam broker: 16:49 broker (offset +2) -> bar 12:00-16:00 tutup 16:00 broker = 14:00 UTC.
    assert expected_bar_close(now, 14400, 120) == datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)
    assert expected_bar_close(now, 14400, 0) == datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    # H1/M15 dengan offset jam bulat tidak berubah dibanding floor_utc.
    assert expected_bar_close(now, 3600, 120) == floor_utc(now, 3600) == datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)
    assert expected_bar_close(now, 900, 120) == floor_utc(now, 900) == datetime(2026, 12, 22, 14, 45, tzinfo=timezone.utc)


def test_latest_trading_bar_close_skips_weekend_slots():
    windows = _windows()
    # Senin 12:00 waktu broker (offset +2) -> 10:00 UTC. Slot D1 Minggu dan Sabtu dilewati.
    monday_utc = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    raw = expected_bar_close(monday_utc, 86400, 120)
    assert raw == datetime(2026, 12, 20, 22, 0, tzinfo=timezone.utc)
    assert latest_trading_bar_close(raw, 86400, 120, windows) == datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)
    # H4 Senin 01:00 broker (Sabtu-Minggu lewat) -> bar trading terakhir Jumat 20:00-24:00 broker.
    monday_early = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc) - timedelta(hours=2)
    raw_h4 = expected_bar_close(monday_early, 14400, 120)
    assert latest_trading_bar_close(raw_h4, 14400, 120, windows) == datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)


def test_resolve_sessions_fallback_vs_ea(store):
    windows, source, gmt = resolve_sessions(store, None, "XAUUSD", "XAUUSD")
    assert source == "fallback"
    assert gmt == 0
    assert sorted({w[0] for w in windows}) == [0, 1, 2, 3, 4, 5]

    snap = make_snapshot(gmt_offset=180, sessions=[{"day": 1, "from_min": 60, "to_min": 120}])
    windows2, source2, gmt2 = resolve_sessions(store, snap, "XAUUSD", "XAUUSD")
    assert source2 == "ea"
    assert gmt2 == 180
    assert windows2 == [(1, 60, 120)]

    # Snapshot simbol lain diabaikan -> fallback
    snap_other = make_snapshot(symbol="EURUSD")
    windows3, source3, gmt3 = resolve_sessions(store, snap_other, "XAUUSD", "XAUUSD")
    assert source3 == "fallback"
    assert gmt3 == 0


def test_pip_size_from_point():
    assert pip_size_from_point(0.01, 2) == pytest.approx(0.10)
    assert pip_size_from_point(0.001, 3) == pytest.approx(0.01)
    assert pip_size_from_point(0.00001, 5) == pytest.approx(0.0001)
    assert pip_size_from_point(0.0001, 4) == pytest.approx(0.0001)
    assert pip_size_from_point(0.01, 4) == pytest.approx(0.01)


def test_storage_write_signal_is_idempotent_and_atomic(tmp_path, store):
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC)
    client, app = _client(tmp_path, store, feed)
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    storage = Storage(tmp_path / "data")
    result = storage.write_signal(doc)
    assert result["appended"] is False  # sudah tercatat oleh engine
    assert (storage.root / result["latest_path"]).is_file()
    assert (storage.root / result["archive_path"]).is_file()
    assert list(storage.root.rglob("*.tmp")) == []
    assert storage.find_signal(doc["id"]) is not None
    assert len(storage.read_signal_log()) == 1

    # Penulisan dokumen dengan idempotency_key baru menambah baris log.
    clone = dict(doc, idempotency_key=doc["idempotency_key"] + "-other")
    appended = storage.write_signal(clone)
    assert appended["appended"] is True
    assert len(storage.read_signal_log()) == 2


def test_signal_archive_path_is_sanitized_for_windows(tmp_path, store):
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC)
    client, _app = _client(tmp_path, store, feed)
    connect_ea(client)
    doc = client.post("/api/v1/engine/recompute").json()
    assert ":" in doc["id"]

    storage = Storage(tmp_path / "data")
    result = storage.write_signal(doc)
    archive_path = result["archive_path"]
    assert result["archive_written"] is True
    assert archive_path is not None
    parts = Path(archive_path).parts
    assert all(
        not any(ch in part for ch in '<>:"\\|?*') and not part.endswith((" ", ".")) and part not in (".", "..")
        for part in parts
    )
    assert (storage.root / archive_path).is_file()
    archived = json.loads((storage.root / archive_path).read_text(encoding="utf-8"))
    assert archived["id"] == doc["id"]

    weird = dict(
        doc,
        id='x/y\\z:w*e?f|g<h>i"j.' + "k" * 220,
        idempotency_key=doc["idempotency_key"] + "-weird",
    )
    weird_result = storage.write_signal(weird)
    weird_path = weird_result["archive_path"]
    assert weird_result["archive_written"] is True
    assert weird_path is not None
    weird_parts = Path(weird_path).parts
    assert all(
        not any(ch in part for ch in '<>:"\\|?*') and not part.endswith((" ", ".")) and part not in (".", "..")
        for part in weird_parts
    )
    name = weird_parts[-1]
    assert len(name) <= 255
    assert (storage.root / weird_path).is_file()
    assert json.loads((storage.root / weird_path).read_text(encoding="utf-8"))["id"] == weird["id"]


def test_signal_archive_failure_is_best_effort(tmp_path, store, monkeypatch):
    import core.storage as storage_module

    feed = FixtureFeed(anchor_utc=ANCHOR_UTC)
    client, _app = _client(tmp_path, store, feed)
    connect_ea(client)
    original = storage_module.atomic_write_text

    def fail_archive(path, text):
        if "archive" in Path(path).parts:
            raise OSError("[Errno 22] Invalid argument")
        return original(path, text)

    monkeypatch.setattr(storage_module, "atomic_write_text", fail_archive)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()

    storage = Storage(tmp_path / "data")
    assert storage.find_signal(doc["id"]) is not None
    assert len(storage.read_signal_log()) == 1
    assert client.get("/api/v1/signal").json()["id"] == doc["id"]
    logs = client.get("/api/v1/logs?limit=100").json()["events"]
    archive_events = [e for e in logs if e["type"] == "signal.archive_failed"]
    assert len(archive_events) == 1
    assert archive_events[0]["level"] == "WARN"
    assert archive_events[0]["signal_id"] == doc["id"]
    assert "signal.published" in {e["type"] for e in logs}


def test_phase3_engine_auto_reconnect_switches_fixture_to_mt5(tmp_path, store):
    fixture = FixtureFeed(anchor_utc=ANCHOR_UTC)

    class ReadyMt5Feed(FixtureFeed):
        name = "mt5"

        def is_connected(self) -> bool:
            return True

    ready = ReadyMt5Feed(anchor_utc=ANCHOR_UTC)
    attempts = {"n": 0}

    def provider():
        attempts["n"] += 1
        return ready

    app = create_app(
        store=store,
        feed=fixture,
        data_dir=tmp_path / "data",
        clock=fixture.clock,
        feed_reconnect=provider,
    )
    client = TestClient(app, raise_server_exceptions=False)
    engine = app.state.engine
    assert engine.try_reconnect_feed(force=True) is True
    assert attempts["n"] == 1
    assert engine.feed is ready
    assert app.state.feed is ready
    types = {e["type"] for e in client.get("/api/v1/logs?limit=50").json()["events"]}
    assert "feed.switched" in types

    health = client.get("/api/v1/health").json()
    assert health["feed"] == "mt5"
    assert health["mt5_connected"] is True

    assert engine.try_reconnect_feed(force=True) is False
    assert attempts["n"] == 1


def test_phase3_engine_auto_reconnect_setting_and_failures(tmp_path, store):
    fixture = FixtureFeed(anchor_utc=ANCHOR_UTC)

    class DeadFeed(FixtureFeed):
        name = "mt5"

        def is_connected(self) -> bool:
            return False

    attempts = {"n": 0}

    def failing_provider():
        attempts["n"] += 1
        raise RuntimeError("terminal not ready")

    app = create_app(
        store=store,
        feed=fixture,
        data_dir=tmp_path / "data",
        clock=fixture.clock,
        feed_reconnect=failing_provider,
    )
    engine = app.state.engine
    assert engine.try_reconnect_feed(force=True) is False
    assert engine.feed is fixture
    assert "terminal not ready" in (engine.last_reconnect_error() or "")

    app2 = create_app(
        store=store,
        feed=fixture,
        data_dir=tmp_path / "data2",
        clock=fixture.clock,
        feed_reconnect=lambda: DeadFeed(anchor_utc=ANCHOR_UTC),
    )
    assert app2.state.engine.try_reconnect_feed(force=True) is False
    assert app2.state.engine.feed is fixture

    payload = store.raw_settings()
    payload["market_data"]["auto_reconnect_mt5"] = False
    store.update_settings(payload)
    before = attempts["n"]
    assert engine.try_reconnect_feed(force=True) is False
    assert attempts["n"] == before
