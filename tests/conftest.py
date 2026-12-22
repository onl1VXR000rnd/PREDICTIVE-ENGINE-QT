"""Shared fixtures for PREDICTIVE ENGINE Phase 0 tests.

Semua test memakai salinan config di tmp_path agar tidak pernah menulis ke
config/ milik repo. Anchor waktu tetap membuat FixtureFeed deterministik.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from typing import Any

import pytest

from core.config import ConfigStore, REPO_ROOT
from core.data_feed import FixtureFeed
from core.server import create_app

ANCHOR_UTC = datetime(2026, 12, 16, 14, 15, 3, tzinfo=timezone.utc)  # Rabu, market open
SATURDAY_UTC = datetime(2026, 12, 19, 12, 0, 3, tzinfo=timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_local(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def make_snapshot(
    now: datetime = ANCHOR_UTC,
    *,
    symbol: str = "XAUUSD",
    bid: float = 2650.00,
    ask: float = 2650.24,
    gmt_offset: int = 0,
    sessions: list[dict[str, int]] | None = None,
    equity: float | None = None,
) -> dict[str, Any]:
    if sessions is None:
        sessions = [{"day": d, "from_min": 0, "to_min": 1439} for d in range(1, 6)]
    balance = 10000.0
    return {
        "schema_version": "1.0.0",
        "ea_version": "1.0.0",
        "sent_utc": iso_z(now),
        "terminal": {
            "company": "Test Broker Ltd",
            "name": "MetaTrader 5",
            "build": 5000,
            "language": "English",
            "connected": True,
            "trade_allowed": True,
            "server_time": iso_local(now),
            "gmt_offset_minutes": gmt_offset,
            "dst_active": False,
        },
        "account": {
            "login_hash": "sha256:" + "a" * 64,
            "trade_mode": "demo",
            "currency": "USD",
            "leverage": 100,
            "balance": balance,
            "equity": balance if equity is None else equity,
            "margin": 0.0,
            "free_margin": balance if equity is None else equity,
            "margin_level": 0.0,
            "profit": 0.0,
            "positions_count": 0,
            "orders_count": 0,
            "drawdown_pct": 0.0,
        },
        "symbol": {
            "name": symbol,
            "path": "Metals\\XAUUSD",
            "digits": 2,
            "point": 0.01,
            "tick_size": 0.01,
            "tick_value": 1.0,
            "contract_size": 100.0,
            "spread_points": 24,
            "spread_float": True,
            "swap_long": -50.0,
            "swap_short": -20.0,
            "swap_mode": "points",
            "stops_level_points": 0,
            "freeze_level_points": 0,
            "trade_mode": "full",
            "sessions_trade": sessions,
        },
        "chart": {
            "timeframe": "M15",
            "bid": bid,
            "ask": ask,
            "bar_open_utc": iso_z(now.replace(second=0, microsecond=0)),
            "current_bar": {
                "o": 2650.0,
                "h": 2651.0,
                "l": 2649.0,
                "c": 2650.1,
                "tick_volume": 120,
                "spread": 24,
            },
        },
        "indicators": [],
        "positions": [],
        "commission_estimate": {
            "known": False,
            "per_lot_round_turn": None,
            "source": "no_deal_history",
        },
    }


def make_handshake(symbol: str = "XAUUSD", timeframe: str = "M15") -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "ea_version": "1.0.0",
        "symbol": symbol,
        "timeframe": timeframe,
        "account_login_hash": "sha256:" + "a" * 64,
        "terminal": {
            "company": "Test Broker Ltd",
            "name": "MetaTrader 5",
            "build": 5000,
            "language": "English",
        },
    }


def make_heartbeat(
    now: datetime = ANCHOR_UTC,
    *,
    symbol: str = "XAUUSD",
    timeframe: str = "M15",
    bid: float = 2650.0,
    ask: float = 2650.24,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "ea_version": "1.0.0",
        "sent_utc": iso_z(now),
        "connected": True,
        "trade_allowed": True,
        "symbol": symbol,
        "timeframe": timeframe,
        "bid": bid,
        "ask": ask,
        "spread_points": 24,
    }


@pytest.fixture
def config_dir(tmp_path):
    dst = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", dst)
    settings_path = dst / "settings.yaml"
    text = settings_path.read_text(encoding="utf-8")
    settings_path.write_text(text.replace("socket_enabled: true", "socket_enabled: false"), encoding="utf-8")
    return dst


@pytest.fixture
def store(config_dir):
    return ConfigStore(config_dir)


@pytest.fixture
def feed():
    return FixtureFeed(anchor_utc=ANCHOR_UTC)


@pytest.fixture
def app(tmp_path, store, feed):
    return create_app(
        store=store,
        feed=feed,
        data_dir=tmp_path / "data",
        clock=feed.clock,
    )


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app, raise_server_exceptions=False)


def connect_ea(client, *, now: datetime = ANCHOR_UTC, snapshot: dict[str, Any] | None = None, **kwargs):
    """Kirim handshake + heartbeat + snapshot valid; kembalikan respons snapshot."""

    r = client.post("/api/v1/ea/handshake", json=make_handshake(kwargs.get("symbol", "XAUUSD"),
                                                              kwargs.get("timeframe", "M15")))
    assert r.status_code == 200, r.text
    r = client.post("/api/v1/ea/heartbeat", json=make_heartbeat(now, symbol=kwargs.get("symbol", "XAUUSD"),
                                                                timeframe=kwargs.get("timeframe", "M15")))
    assert r.status_code == 200, r.text
    snap = snapshot if snapshot is not None else make_snapshot(now, **{k: v for k, v in kwargs.items()
                                                                       if k in ("bid", "ask", "gmt_offset",
                                                                                "sessions", "equity")})
    r = client.post("/api/v1/ea/snapshot", json=snap)
    assert r.status_code == 200, r.text
    return r
