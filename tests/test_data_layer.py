"""Fase 1 (L0): BarStore Parquet+DuckDB, FixtureFeed multi-TF, MT5Feed injectable, engine sync."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import ANCHOR_UTC, connect_ea
from core.bar_store import BarStore
from core.config import MarketStateSettings
from core.data_feed import Bar, FixtureFeed
from core.market_state import (
    EwmaVol,
    GjrGarch,
    KalmanTrend,
    MarketStateAnalyzer,
    RegimeHmm,
    evaluate_l1,
)
from core.mt5_feed import MAX_BARS_PER_REQUEST, MT5Feed
from core.server import create_app


def _bars(start: datetime, count: int, step_minutes: int = 15) -> list[Bar]:
    out: list[Bar] = []
    for i in range(count):
        t = start + timedelta(minutes=step_minutes * i)
        base = 2650.0 + i
        out.append(
            Bar(
                open_time_utc=t,
                open=base,
                high=base + 1.0,
                low=base - 1.0,
                close=base + 0.5,
                tick_volume=100 + i,
                spread_points=24,
            )
        )
    return out


# ------------------------------------------------------------------ BarStore
def test_bar_store_upsert_is_idempotent_parquet_and_duckdb(tmp_path):
    store = BarStore(tmp_path / "data")
    bars = _bars(datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc), 5)

    first = store.upsert("XAUUSD", "M15", bars)
    assert first == {"inserted": 5, "duplicates": 0, "total": 5, "changed": True}

    second = store.upsert("XAUUSD", "M15", bars)
    assert second == {"inserted": 0, "duplicates": 5, "total": 5, "changed": False}

    # File Parquet + katalog DuckDB benar-benar dibuat.
    parquet = store.parquet_path("XAUUSD", "M15")
    assert parquet.is_file() and parquet.stat().st_size > 0
    assert store.db_path.is_file() and store.db_path.stat().st_size > 0
    files = store.list_files()
    assert len(files) == 1
    assert files[0]["symbol"] == "XAUUSD" and files[0]["timeframe"] == "M15" and files[0]["bars"] == 5

    stats = store.stats("XAUUSD", "M15")
    assert stats["bars"] == 5
    assert stats["gaps"] == 0
    assert stats["duplicates"] == 0
    assert stats["coverage_pct"] == 100.0

    got = store.get_bars("XAUUSD", "M15", limit=10)
    assert [b.open_time_utc for b in got] == [b.open_time_utc for b in bars]
    assert got[-1].close == pytest.approx(2654.5)
    assert store.get_bars("XAUUSD", "M15", limit=2)[0].open_time_utc == bars[3].open_time_utc


def test_bar_store_incremental_upsert_merges_and_sorts(tmp_path):
    store = BarStore(tmp_path / "data")
    start = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    base = _bars(start, 3)
    store.upsert("XAUUSD", "M15", base)
    # Batch incremental berisi 2 bar lama + 2 bar baru.
    tail = base[1:] + _bars(start + timedelta(minutes=45), 2)
    result = store.upsert("XAUUSD", "M15", tail)
    assert result["inserted"] == 2
    assert result["duplicates"] == 2
    assert result["total"] == 5
    got = store.get_bars("XAUUSD", "M15", limit=10)
    times = [b.open_time_utc for b in got]
    assert times == sorted(times)
    assert len(set(times)) == 5


def test_bar_store_detects_gaps_and_coverage(tmp_path):
    store = BarStore(tmp_path / "data")
    start = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    bars = _bars(start, 2) + _bars(start + timedelta(minutes=15 * 4), 2)  # 2 bar hilang di tengah
    store.upsert("XAUUSD", "M15", bars)
    stats = store.stats("XAUUSD", "M15")
    assert stats["bars"] == 4
    assert stats["gaps"] == 2
    assert stats["duplicates"] == 0
    assert stats["coverage_pct"] == pytest.approx(100.0 * 4 / 6, abs=0.01)
    assert stats["first_bar_utc"] == "2026-12-16T10:00:00Z"
    assert stats["last_bar_utc"] == "2026-12-16T11:15:00Z"


def test_bar_store_empty_series(tmp_path):
    store = BarStore(tmp_path / "data")
    assert store.stats("XAUUSD", "M15") == {
        "bars": 0,
        "gaps": 0,
        "duplicates": 0,
        "first_bar_utc": None,
        "last_bar_utc": None,
        "coverage_pct": 0.0,
    }
    assert store.get_bars("XAUUSD", "M15", limit=5) == []
    assert store.upsert("XAUUSD", "M15", [])["total"] == 0


# ---------------------------------------------------------------- FixtureFeed
def test_fixture_feed_multi_timeframe_is_deterministic_and_aligned():
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC, total_bars=120)
    m5_a = feed.get_bars("XAUUSD", "M5", limit=50)
    m5_b = feed.get_bars("XAUUSD", "M5", limit=50)
    m15 = feed.get_bars("XAUUSD", "M15", limit=50)
    assert len(m5_a) == 50 and len(m15) == 50
    assert [(b.open_time_utc, b.close) for b in m5_a] == [(b.open_time_utc, b.close) for b in m5_b]
    assert all((m5_a[i + 1].open_time_utc - m5_a[i].open_time_utc) == timedelta(minutes=5) for i in range(49))
    assert all((m15[i + 1].open_time_utc - m15[i].open_time_utc) == timedelta(minutes=15) for i in range(49))
    # Bar terakhir M5 closed adalah 14:10 (anchor 14:15:03 -> floor 14:15), M15 adalah 14:00.
    assert m5_a[-1].open_time_utc == datetime(2026, 12, 16, 14, 10, tzinfo=timezone.utc)
    assert m15[-1].open_time_utc == datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    assert feed.get_bars("XAUUSD", "M5", limit=200) != m5_a
    assert len(feed.get_bars("XAUUSD", "M5", limit=500)) == 120


# ------------------------------------------------------------------- MT5Feed
class FakeTick(dict):
    pass


class FakeMT5Client:
    """Client duck-typed MetaTrader5 untuk test di Linux (tanpa paket MetaTrader5)."""

    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_M30 = 30
    TIMEFRAME_H1 = 16385
    TIMEFRAME_H4 = 16388
    TIMEFRAME_D1 = 16408

    def __init__(self, *, symbols: list[str], bars: dict[tuple[str, int], list[dict]], tick_time: int,
                 bid: float = 2650.0, ask: float = 2650.25, connected: bool = True):
        self.symbols = symbols
        self.bars = bars
        self.tick_time = tick_time
        self.bid = bid
        self.ask = ask
        self.connected = connected
        self.calls: list[tuple[str, int, int, int]] = []
        self.selected: list[str] = []

    def is_connected(self) -> bool:
        return self.connected

    def symbols_get(self, *_args):
        return [SimpleNamespace(name=n) for n in self.symbols]

    def symbol_info(self, symbol: str):
        return {"name": symbol, "digits": 2, "point": 0.01, "spread": 25, "contract_size": 100.0}

    def symbol_select(self, symbol: str, enable: bool) -> bool:
        self.selected.append(symbol)
        return True

    def symbol_info_tick(self, symbol: str):
        return FakeTick(bid=self.bid, ask=self.ask, time=self.tick_time)

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int):
        self.calls.append((symbol, timeframe, start_pos, count))
        data = self.bars.get((symbol, timeframe), [])
        window = data[start_pos : start_pos + count]
        # MT5 mengembalikan window terurut terlama -> terbaru.
        return list(reversed(window))


def _rate(epoch: int, price: float = 2650.0) -> dict:
    return {
        "time": epoch,
        "open": price,
        "high": price + 1.0,
        "low": price - 1.0,
        "close": price + 0.5,
        "tick_volume": 100,
        "spread": 25,
    }


def _epoch(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def _mt5_client(gmt_offset: int = 0, closed: int = 5) -> FakeMT5Client:
    # Waktu server = wall-clock broker (epoch UTC + offset).
    server_now = datetime(2026, 12, 16, 14, 20, 0, tzinfo=timezone.utc) + timedelta(minutes=gmt_offset)
    forming_open = datetime(2026, 12, 16, 14, 15, 0, tzinfo=timezone.utc) + timedelta(minutes=gmt_offset)
    pos_order = [_rate(_epoch(forming_open), 2655.0)]  # pos 0 = forming
    for i in range(closed):
        open_srv = forming_open - timedelta(minutes=15 * (i + 1))
        pos_order.append(_rate(_epoch(open_srv), 2650.0 - i))
    return FakeMT5Client(
        symbols=["XAUUSD.m", "EURUSD"],
        bars={("XAUUSD.m", 15): pos_order, ("EURUSD", 15): pos_order[:3]},
        tick_time=_epoch(server_now),
    )


def test_mt5_feed_resolves_symbol_suffix_automatically():
    client = _mt5_client(closed=2)
    feed = MT5Feed(client=client)
    feed.connect()
    assert feed.resolve_symbol("XAUUSD") == "XAUUSD.m"
    assert feed.resolve_symbol("EURUSD") == "EURUSD"
    # Nama yang tidak ada: prefix match terpendek; tanpa kandidat -> nama dasar.
    client2 = FakeMT5Client(symbols=["XAUUSD.raw", "GBPUSD"], bars={}, tick_time=0)
    feed2 = MT5Feed(client=client2)
    feed2.connect()
    assert feed2.resolve_symbol("XAUUSD") == "XAUUSD.raw"
    assert feed2.resolve_symbol("USDJPY") == "USDJPY"
    # broker_symbol dari konfigurasi menang tanpa perlu symbols_get.
    feed3 = MT5Feed(client=client2, broker_symbol="XAUUSD.custom")
    assert feed3.resolve_symbol("XAUUSD") == "XAUUSD.custom"


def test_mt5_feed_returns_closed_bars_only_and_converts_gmt_offset():
    client = _mt5_client(gmt_offset=0, closed=5)
    feed = MT5Feed(client=client)
    feed.connect()
    bars = feed.get_bars("XAUUSD", "M15", limit=4)
    assert len(bars) == 4
    # Bar forming (14:15) tidak pernah ikut; bar closed terbaru 14:00.
    assert bars[-1].open_time_utc == datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    assert bars[0].open_time_utc == datetime(2026, 12, 16, 13, 15, tzinfo=timezone.utc)
    assert all(call[2] >= 1 for call in client.calls)  # tidak pernah menarik pos 0 (forming)
    assert "XAUUSD.m" in client.selected

    # Broker GMT+2: timestamp server dikonversi ke UTC dengan menggeser -120 menit.
    client2 = _mt5_client(gmt_offset=120, closed=3)
    feed2 = MT5Feed(client=client2, gmt_offset_minutes=0)
    feed2.connect()
    feed2.set_gmt_offset(120)
    bars2 = feed2.get_bars("XAUUSD", "M15", limit=3)
    assert bars2[-1].open_time_utc == datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    assert bars2[0].open_time_utc == datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)


def test_mt5_feed_backfill_is_chunked_without_duplicates(monkeypatch):
    import core.mt5_feed as mt5_feed

    monkeypatch.setattr(mt5_feed, "MAX_BARS_PER_REQUEST", 2)
    client = _mt5_client(gmt_offset=0, closed=7)
    feed = MT5Feed(client=client)
    feed.connect()
    bars = feed.get_bars("XAUUSD", "M15", limit=5)
    assert len(bars) == 5
    times = [b.open_time_utc for b in bars]
    assert times == sorted(set(times))
    starts = [call[2] for call in client.calls]
    assert starts == [1, 3, 5]
    assert [call[3] for call in client.calls] == [2, 2, 1]
    # Incremental: 2 bar terbaru sama persis.
    again = feed.get_bars("XAUUSD", "M15", limit=2)
    assert [b.open_time_utc for b in again] == times[-2:]


def test_mt5_feed_disconnected_returns_no_bars():
    client = _mt5_client(closed=2)
    client.connected = False
    feed = MT5Feed(client=client)
    assert feed.is_connected() is False
    assert feed.get_bars("XAUUSD", "M15", limit=5) == []
    assert feed.bars_available("XAUUSD", "M15") == 0


def test_mt5_feed_spread_pips():
    client = _mt5_client(closed=1)
    feed = MT5Feed(client=client)
    feed.connect()
    # digits=2, point=0.01 -> pip 0.1; ask-bid 0.25 -> 2.5 pips.
    assert feed.spread_pips("XAUUSD") == pytest.approx(2.5)


def test_mt5_feed_connect_fails_cleanly_without_metatrader5_package(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "MetaTrader5", None)
    feed = MT5Feed()
    with pytest.raises(RuntimeError, match="not installed"):
        feed.connect()


def test_mt5_feed_connect_real_package_without_is_connected(monkeypatch):
    import sys
    import types

    calls = []
    fake_module = types.ModuleType("MetaTrader5")
    fake_module.initialize = lambda *_a, **_k: calls.append("init") or True
    fake_module.shutdown = lambda: calls.append("shutdown") or True
    fake_module.last_error = lambda: (0, "no error")
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_module)

    feed = MT5Feed()
    feed.connect()
    assert calls == ["init"]
    assert feed.is_connected() is True
    feed.shutdown()
    assert feed.is_connected() is False
    assert calls == ["init", "shutdown"]


# ------------------------------------------------------ engine sync / storage
def test_recompute_backfills_once_then_incremental_without_duplicates(client, app):
    connect_ea(client)
    r1 = client.post("/api/v1/engine/recompute")
    assert r1.status_code == 200, r1.text

    q1 = client.get("/api/v1/data/quality").json()
    assert q1["feed"] == "fixture" and q1["connected"] is True
    assert q1["last_sync"]["mode"] == "backfill"
    assert q1["last_sync"]["fetched"] == 800
    assert q1["last_sync"]["inserted"] == 800
    assert q1["history_quality"]["bars"] == 800
    assert q1["history_quality"]["duplicates"] == 0
    assert q1["series"][0]["bars"] == 800

    r2 = client.post("/api/v1/engine/recompute")
    assert r2.status_code == 200, r2.text
    q2 = client.get("/api/v1/data/quality").json()
    assert q2["last_sync"]["mode"] == "incremental"
    assert q2["last_sync"]["inserted"] == 0
    assert q2["last_sync"]["duplicates"] >= 3
    assert q2["history_quality"]["bars"] == 800

    # Satu baris sinyal per id; recompute tidak menggandakan signals.jsonl.
    log_path = Path(app.state.storage.signal_log_path)
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = [line["id"] for line in lines]
    assert len(ids) == len(set(ids)) == 1

    # Parquet tersimpan di data_dir aplikasi.
    parquet = app.state.bar_store.parquet_path("XAUUSD", "M15")
    assert parquet.is_file()


def test_timeframe_switch_backfills_new_series_once(client, app):
    connect_ea(client)
    assert client.post("/api/v1/engine/recompute").status_code == 200
    payload = app.state.store.settings.model_dump()
    payload["symbol"]["timeframe"] = "M5"
    r = client.put("/api/v1/settings", json=payload)
    assert r.status_code == 200, r.text
    assert client.post("/api/v1/engine/recompute").status_code == 200
    q = client.get("/api/v1/data/quality").json()
    assert q["active"]["timeframe"] == "M5"
    assert q["last_sync"]["mode"] == "backfill"
    assert q["last_sync"]["inserted"] == 800
    assert q["history_quality"]["bars"] == 800
    assert {s["timeframe"] for s in q["series"]} == {"M15", "M5"}
    # Recompute kedua pada M5 tetap incremental (tidak backfill dobel).
    assert client.post("/api/v1/engine/recompute").status_code == 200
    q2 = client.get("/api/v1/data/quality").json()
    assert q2["last_sync"]["mode"] == "incremental"
    assert q2["history_quality"]["bars"] == 800


def test_mt5_feed_drives_engine_end_to_end(tmp_path, store):
    client_mt5 = _mt5_client(gmt_offset=0, closed=12)
    feed = MT5Feed(client=client_mt5)
    feed.connect()
    clock = lambda: ANCHOR_UTC  # noqa: E731
    app = create_app(store=store, feed=feed, data_dir=tmp_path / "data", clock=clock)
    from fastapi.testclient import TestClient

    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    q = client.get("/api/v1/data/quality").json()
    assert q["feed"] == "mt5" and q["connected"] is True
    assert q["history_quality"]["bars"] == 12
    assert app.state.bar_store.parquet_path("XAUUSD", "M15").is_file()


# ------------------------------------------------------------------ Phase 2 (L1)
def _small_market_settings(**overrides) -> MarketStateSettings:
    params = {
        "ewma_lambda": 0.94,
        "garch_window_bars": 120,
        "garch_min_observations": 80,
        "garch_refit_interval_bars": 30,
        "hmm_window_bars": 120,
        "hmm_min_observations": 80,
        "hmm_refit_interval_bars": 30,
        "hmm_n_iter": 30,
        "kalman_window_bars": 120,
        "kalman_q_level": 1e-4,
        "kalman_q_slope": 1e-7,
        "kalman_r_obs": 1e-4,
        "kalman_z_threshold": 1.5,
        "eval_window_bars": 60,
        "eval_refit_interval_bars": 30,
    }
    params.update(overrides)
    return MarketStateSettings(**params)


def test_ewma_forecast_is_causal():
    returns = np.array([0.4, -0.3, 0.2, 0.5, -0.6, 0.1, 0.8, -0.2, 0.3, -0.4, 0.2, 0.9])
    baseline = EwmaVol(0.94).forecasts(returns)
    changed = returns.copy()
    changed[6:] *= 10.0
    moved = EwmaVol(0.94).forecasts(changed)
    np.testing.assert_allclose(baseline[:7], moved[:7])
    assert not np.allclose(baseline[7:], moved[7:])


def test_gjr_garch_recovers_sigma_on_synthetic_data():
    rng = np.random.default_rng(42)
    omega, alpha, beta = 0.05, 0.08, 0.89
    n = 1500
    returns = np.zeros(n)
    true_sigma = np.zeros(n)
    sigma2 = omega / (1.0 - alpha - beta)
    for t in range(n):
        true_sigma[t] = math.sqrt(sigma2)
        returns[t] = float(rng.normal(0.0, true_sigma[t]))
        sigma2 = omega + alpha * returns[t] ** 2 + beta * sigma2
    fit = GjrGarch().fit(returns)
    assert len(fit.conditional_variance) == n
    fitted_sigma = np.sqrt(np.maximum(fit.conditional_variance, 1e-12))
    ratio = float(np.mean(fitted_sigma)) / float(np.mean(true_sigma))
    assert 0.8 < ratio < 1.25
    next_sigma = math.sqrt(fit.next_variance())
    assert 0.5 * math.sqrt(sigma2) < next_sigma < 2.0 * math.sqrt(sigma2)
    assert fit.horizon_variance(4) >= fit.horizon_variance(1)
    assert fit.horizon_variance(1) >= fit.next_variance() - 1e-9


def test_kalman_linear_trend_is_deterministic():
    pip_size = 0.1
    prices = 2650.0 + 10.0 * np.arange(300)  # 10 price units/bar = 100 pips/bar
    kalman = KalmanTrend(q_level=1e-5, q_slope=1e-8, r_obs=1e-6, z_threshold=1.5)
    up = kalman.run(prices, pip_size)
    down = kalman.run(prices[::-1], pip_size)
    assert up["regime"] == "BULLISH"
    assert down["regime"] == "BEARISH"
    assert abs(up["slope_pips_per_bar"] - 100.0) < 10.0
    assert up["z_score"] > 1.5
    assert abs(up["level"] - float(prices[-1])) / float(prices[-1]) < 0.01
    # Causal filter: future prices do not change past z-scores.
    mutated = prices.copy()
    mutated[200:] *= 2.0
    moved = kalman.run(mutated, pip_size)
    np.testing.assert_allclose(up["z_series"][:200], moved["z_series"][:200])
    assert not np.allclose(up["z_series"][200:], moved["z_series"][200:])


def test_hmm_recovers_three_regimes_on_synthetic_data():
    rng = np.random.default_rng(7)
    regime_returns = np.concatenate(
        [
            rng.normal(0.0, 0.05, 200),
            rng.normal(0.0, 0.20, 200),
            rng.normal(0.0, 0.80, 200),
        ]
    )
    fit = RegimeHmm().fit(regime_returns, n_iter=80)
    means = fit["state_means_abs_return"]
    assert means[0] < means[1] < means[2]
    assert all(float(v) > 0.05 for v in fit["occupancy"])
    probs = fit["latest_probabilities"]
    assert abs(float(np.sum(probs)) - 1.0) < 1e-6
    states = fit["mapped_states"]
    assert float(np.mean(states[400:] == 2)) > 0.7


def test_market_state_analyzer_outputs_and_evaluation_metrics():
    feed = FixtureFeed(anchor_utc=ANCHOR_UTC)
    bars = feed.get_bars("XAUUSD", "M15", limit=500)
    cfg = _small_market_settings()
    analyzer = MarketStateAnalyzer(cfg)
    doc = analyzer.analyze(
        bars,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.1,
        horizon_bars=4,
        generated_utc=ANCHOR_UTC,
    )
    assert doc["as_of_bar_close_utc"] == "2026-12-16T14:15:00Z"
    assert doc["volatility"]["method"] == "gjr_garch"
    assert doc["volatility"]["horizon_bars"] == 4
    assert doc["volatility"]["forecast_sigma_pips"] > 0
    assert doc["regime"]["label"] in ("calm", "active", "stress")
    assert 0.0 <= doc["regime"][doc["regime"]["label"]] <= 1.0
    assert doc["trend"]["kalman_level"] > 0
    assert len(doc["series"]) == 60
    # No-lookahead: a prefix bar analysis only sees bars up to its own close.
    prefix = analyzer.analyze(
        bars[:300],
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.1,
        horizon_bars=4,
        generated_utc=ANCHOR_UTC,
    )
    assert prefix["as_of_bar_close_utc"] < doc["as_of_bar_close_utc"]
    assert prefix["bars_used"] == 300

    evaluation = analyzer.evaluate(bars, symbol="XAUUSD", timeframe="M15", generated_utc=ANCHOR_UTC)
    assert evaluation["kind"] == "evaluation_l1"
    assert evaluation["available"] is True
    assert evaluation["n_eval"] >= 10
    assert evaluation["garch"]["qlike"] is not None and evaluation["ewma"]["qlike"] is not None
    assert evaluation["garch"]["mse"] is not None and evaluation["ewma"]["mse"] is not None
    expected_delta = evaluation["ewma"]["qlike"] - evaluation["garch"]["qlike"]
    assert abs(evaluation["delta_qlike_ewma_minus_garch"] - expected_delta) < 1e-6
    assert evaluation["garch_beats_ewma_qlike"] == (
        evaluation["garch"]["qlike"] <= evaluation["ewma"]["qlike"]
    )
    assert evaluation["hmm"]["available"] is True
    assert evaluation["hmm"]["oos_loglik_per_bar"] is not None


def test_signal_persists_market_state_to_duckdb_and_json(client, app):
    connect_ea(client)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["volatility"]["method"] == "gjr_garch"
    latest = client.get("/api/v1/market-state/latest")
    assert latest.status_code == 200
    state = latest.json()
    assert state["as_of_bar_close_utc"] == doc["as_of_bar_close_utc"]
    assert state["volatility"] == doc["volatility"]
    assert state["regime"] == doc["regime"]
    assert state["trend"] == doc["trend"]
    store = app.state.engine.market_state_store
    assert store.latest_path.is_file()
    archived = list(store.archive_root.rglob("*.json"))
    assert len(archived) >= 1
    import duckdb

    con = duckdb.connect(str(store.db_path), read_only=True)
    try:
        count = con.execute("SELECT COUNT(*) FROM market_state").fetchone()[0]
        eval_count = con.execute("SELECT COUNT(*) FROM model_evaluations").fetchone()[0]
    finally:
        con.close()
    assert count >= 1
    assert eval_count >= 1


# --------------------------------------------------------------- Fase 3 (L2)


def _trending_bars(count: int = 2200, seed: int = 7) -> list[Bar]:
    import random

    rng = random.Random(seed)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    price = 2500.0
    trend = 0.0
    out: list[Bar] = []
    for i in range(count):
        if i % 250 == 0:
            trend = rng.choice((-1, 1)) * 0.55
        o = price
        c = max(1.0, o + trend + rng.gauss(0, 0.35))
        hi = max(o, c) + abs(rng.gauss(0, 0.25))
        lo = min(o, c) - abs(rng.gauss(0, 0.25))
        out.append(Bar(t0 + timedelta(minutes=15 * i), o, hi, lo, c, 100, 20))
        price = c
    return out


def _uptrend_bars(count: int = 400, seed: int = 3) -> list[Bar]:
    import random

    rng = random.Random(seed)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    price = 2000.0
    out: list[Bar] = []
    for i in range(count):
        o = price
        c = o + 0.9 + rng.gauss(0, 0.3)
        hi = c + abs(rng.gauss(0, 0.15))
        lo = o - abs(rng.gauss(0, 0.15))
        out.append(Bar(t0 + timedelta(minutes=15 * i), o, hi, lo, c, 100, 20))
        price = c
    return out


def test_triple_barrier_labels_and_cost_model():
    from core.labeling import CostModel, LabelConfig, atr_series, label_at, label_series

    cost = CostModel(spread_pips=2.0, commission_pips=1.5, swap_pips_per_bar=0.25)
    assert cost.total_pips(4) == pytest.approx(4.5)
    assert cost.total_pips(-3) == pytest.approx(3.5)

    cfg = LabelConfig(k_tp=1.5, k_sl=1.0, barrier_atr=14, max_horizon_bars=2)
    atrs = [1.0, 1.0, 1.0, 1.0]
    closes = [100.0, 100.1, 100.2, 100.0]

    tp = label_at(0, [100.0, 101.6, 100.2, 100.0], [100.0, 99.8, 99.5, 99.5], closes, 0.01, atr=1.0, config=cfg)
    assert (tp.label, tp.exit_index, tp.exit_reason, tp.holding_bars) == (1, 1, "tp", 1)
    assert tp.exit_price == pytest.approx(101.5)
    assert tp.tp_distance == pytest.approx(1.5)
    assert tp.sl_distance == pytest.approx(1.0)

    sl = label_at(0, [100.0, 100.4, 99.2, 100.0], [100.0, 99.8, 98.8, 99.0], closes, 0.01, atr=1.0, config=cfg)
    assert (sl.label, sl.exit_index, sl.exit_reason, sl.holding_bars) == (-1, 2, "sl", 2)
    assert sl.exit_price == pytest.approx(99.0)

    tie = label_at(0, [100.0, 101.6, 100.2, 100.0], [100.0, 98.9, 99.5, 99.5], closes, 0.01, atr=1.0, config=cfg)
    assert (tie.label, tie.exit_index, tie.exit_reason) == (-1, 1, "sl")

    timeout = label_at(0, [100.0, 100.3, 100.4, 100.0], [100.0, 99.8, 99.7, 99.5], closes, 0.01, atr=1.0, config=cfg)
    assert (timeout.label, timeout.exit_index, timeout.exit_reason, timeout.holding_bars) == (0, 2, "timeout", 2)
    assert timeout.exit_price == pytest.approx(100.2)

    assert label_at(3, [100.0] * 4, [100.0] * 4, closes, 0.01, atr=1.0, config=cfg) is None

    series = label_series([100.0, 101.6, 100.2, 100.0], [100.0, 99.8, 99.5, 99.5], closes, 0.01, cfg, atrs=atrs)
    assert series[0].label == 1
    assert series[2].label == 0
    assert series[3] is None

    bars = _trending_bars(40, seed=11)
    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    full_atr = atr_series(highs, lows, [b.close for b in bars], 14)
    assert full_atr[13] is None and full_atr[14] is not None
    assert atr_series(highs[:25], lows[:25], [b.close for b in bars[:25]], 14) == full_atr[:25]


def test_resolve_trade_long_and_short():
    from core.labeling import resolve_trade

    highs = [100.0, 100.2, 100.1]
    lows = [100.0, 98.4, 99.8]
    closes = [100.0, 98.6, 99.9]
    short = resolve_trade(
        entry_price=100.0,
        direction=-1,
        highs=highs,
        lows=lows,
        closes=closes,
        start_index=0,
        tp_distance=1.5,
        sl_distance=1.0,
        max_horizon_bars=2,
        pip_size=0.01,
    )
    assert (short.result, short.label, short.exit_index) == ("tp", -1, 1)
    assert short.exit_price == pytest.approx(98.5)
    assert short.tp_pips == pytest.approx(150.0)
    assert short.sl_pips == pytest.approx(100.0)
    assert short.trade_pips == pytest.approx(150.0)
    assert short.r_multiple == pytest.approx(1.5)

    long_ = resolve_trade(
        entry_price=100.0,
        direction=1,
        highs=highs,
        lows=lows,
        closes=closes,
        start_index=0,
        tp_distance=1.5,
        sl_distance=1.0,
        max_horizon_bars=2,
        pip_size=0.01,
    )
    assert (long_.result, long_.label, long_.exit_index) == ("sl", -1, 1)
    assert long_.exit_price == pytest.approx(99.0)
    assert long_.trade_pips == pytest.approx(-100.0)
    assert long_.r_multiple == pytest.approx(-1.0)


def test_price_features_are_causal_and_complete(feed):
    import dataclasses

    from core.features import FEATURE_NAMES, FEATURES_VERSION, build_price_features

    bars = feed.get_bars("XAUUSD", "M15", limit=300)
    assert len(bars) == 300
    feats = build_price_features(bars, pip_size=0.01, timeframe_minutes=15)
    assert len(feats) == len(bars)
    assert FEATURES_VERSION == "1.1.0"
    assert set(feats[-1].keys()) == set(FEATURE_NAMES)
    for key in ("log_return_1", "rsi_14", "adx_14", "bb_percent_b", "ema_trend_dist_atr"):
        assert feats[-1][key] is not None

    mutated = list(bars[:120]) + [
        dataclasses.replace(b, open=b.open * 3, high=b.high * 3, low=b.low * 3, close=b.close * 3)
        for b in bars[120:]
    ]
    after = build_price_features(mutated, pip_size=0.01, timeframe_minutes=15)
    assert feats[:120] == after[:120]
    assert feats[120:] != after[120:]


def test_walk_forward_folds_have_purge_and_embargo():
    from core.backtest import make_walk_forward_folds

    folds, dev_end = make_walk_forward_folds(
        1000,
        dev_fraction=0.8,
        n_folds=3,
        min_train_bars=200,
        purge_bars=4,
        embargo_bars=96,
    )
    assert dev_end == 800
    assert [f.index for f in folds] == [0, 1, 2]
    for i, fold in enumerate(folds):
        assert fold.train_start == 0
        assert fold.test_start == fold.train_end + fold.purge_bars + fold.embargo_bars
        assert (fold.train_end - 1) + fold.purge_bars < fold.test_start
        if i:
            assert fold.train_end == folds[i - 1].test_end
    assert folds[-1].test_end == dev_end

    short_folds, short_end = make_walk_forward_folds(
        150,
        dev_fraction=0.8,
        n_folds=3,
        min_train_bars=200,
        purge_bars=4,
        embargo_bars=96,
    )
    assert short_folds == []
    assert short_end == 120


def test_probability_and_trade_metrics():
    from core.backtest import _prob_metrics, _trade_metrics

    pm = _prob_metrics(
        [
            {"p": [0.7, 0.2, 0.1], "base": [0.4, 0.3, 0.3], "y": 0},
            {"p": [0.2, 0.5, 0.3], "base": [0.4, 0.3, 0.3], "y": 2},
        ],
        10,
    )
    brier = (0.14 + 0.78) / 2
    brier_base = (0.54 + 0.74) / 2
    assert pm["n_samples"] == 2
    assert pm["brier"] == pytest.approx(brier)
    assert pm["brier_base"] == pytest.approx(brier_base)
    assert pm["brier_skill_score"] == pytest.approx(1.0 - brier / brier_base, abs=1e-6)
    assert pm["log_loss"] == pytest.approx((-math.log(0.7) - math.log(0.3)) / 2, abs=1e-6)
    assert pm["ece"] == pytest.approx(0.40, abs=1e-6)
    assert len(pm["reliability"]) == 10

    trades = [
        {"pips": 20.0, "r_multiple": 2.0, "entry_utc": "2026-01-01T00:00:00Z", "exit_utc": "2026-01-01T00:15:00Z", "risk_frac": 0.005},
        {"pips": -10.0, "r_multiple": -1.0, "entry_utc": "2026-01-01T00:15:00Z", "exit_utc": "2026-01-01T00:30:00Z", "risk_frac": 0.005},
        {"pips": 5.0, "r_multiple": 0.5, "entry_utc": "2026-01-02T00:00:00Z", "exit_utc": "2026-01-02T00:15:00Z", "risk_frac": 0.005},
    ]
    tm = _trade_metrics(trades, 10, n_bins=10)
    assert tm["n_trades"] == 3
    assert tm["win_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert tm["profit_factor"] == pytest.approx(2.5, abs=1e-4)
    assert tm["avg_trade_pips"] == pytest.approx(5.0)
    assert tm["exposure"] == pytest.approx(0.3)
    assert tm["max_drawdown_pct"] == pytest.approx(0.5, abs=1e-4)


def test_run_walk_forward_rejects_noise_and_validates_trend(store, feed):
    from core.backtest import run_walk_forward
    from core.labeling import CostModel

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    cost = CostModel(spread_pips=2.0, commission_known=False)

    noise_bars = feed.get_bars("XAUUSD", "M15", limit=1000)
    noise = run_walk_forward(
        bars=noise_bars,
        template=template,
        backtest_cfg=store.settings.backtest,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=cost,
        generated_utc=ANCHOR_UTC,
    )
    assert noise["verdict"] in ("REJECTED", "INSUFFICIENT_DATA")
    assert noise["verdict"] != "VALIDATED"
    assert noise["release_gate"]["commission_known"] is False
    assert any("Commission is unknown" in w for w in noise["release_gate"]["warnings"])
    assert noise["protocol"]["meta_label"]["enabled"] is True
    assert noise["protocol"]["meta_label"]["model"] == "lightgbm"
    assert noise["features"]["version"] == "1.1.0"
    assert noise["holdout"]["evaluated"] is False

    trend_bars = _trending_bars()
    report = run_walk_forward(
        bars=trend_bars,
        template=template,
        backtest_cfg=store.settings.backtest,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=CostModel(spread_pips=2.0),
        generated_utc=ANCHOR_UTC,
    )
    assert report["verdict"] == "VALIDATED"
    assert len(report["folds"]) == 3
    assert report["holdout"]["evaluated"] is True
    assert report["holdout"]["from_cache"] is False
    assert all(c["passed"] for c in report["release_gate"]["criteria"])
    live = report["probabilities_for_live"]["UP"]
    assert live["up"] + live["down"] + live["neutral"] == pytest.approx(1.0, abs=1e-3)

    cached = run_walk_forward(
        bars=trend_bars,
        template=template,
        backtest_cfg=store.settings.backtest,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=CostModel(spread_pips=2.0),
        generated_utc=ANCHOR_UTC,
        holdout_cache={report["protocol"]["holdout_key"]: report["holdout"]},
    )
    assert cached["verdict"] == "VALIDATED"
    assert cached["holdout"]["evaluated"] is True
    assert cached["holdout"]["from_cache"] is True


def test_evaluation_service_writes_artifacts(store, feed, tmp_path):
    from core.backtest import EvaluationService
    from core.broker_profile import BrokerProfileStore

    bars = feed.get_bars("XAUUSD", "M15", limit=800)
    bstore = BarStore(tmp_path / "bars")
    bstore.upsert("XAUUSD", "M15", bars, now=ANCHOR_UTC)
    profile = BrokerProfileStore(store=store, bar_store=bstore, clock=lambda: ANCHOR_UTC)
    service = EvaluationService(
        store=store,
        bar_store=bstore,
        profile=profile,
        data_dir=tmp_path,
        clock=lambda: ANCHOR_UTC,
    )
    assert service.start() is True
    assert service.wait(timeout=30) is True

    latest = service.latest()
    assert latest["available"] is True
    assert set(latest["templates"].keys()) == {"trend_follow", "vol_regime_only", "mean_reversion", "breakout", "conservative"}
    assert latest["active_template_id"] == "vol_regime_only"
    assert latest["templates"]["vol_regime_only"]["verdict"] == "INSUFFICIENT_DATA"
    assert latest["templates"]["vol_regime_only"]["overall"]["n_trades"] == 0
    assert len(latest["comparison"]) == 5

    root = tmp_path / "evaluation"
    for tid in ("trend_follow", "vol_regime_only", "mean_reversion", "breakout", "conservative"):
        assert (root / f"{tid}_latest.json").is_file()
        assert (root / f"{tid}_fold_metrics.csv").is_file()
        assert (root / f"{tid}_trades.csv").is_file()
        assert (root / f"{tid}_release_gate.csv").is_file()
    assert (root / "latest.json").is_file()
    assert (root / "comparison.csv").is_file()
    header = (root / "trend_follow_fold_metrics.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("scope,fold,train_end")
    comparison_header = (root / "comparison.csv").read_text(encoding="utf-8").splitlines()[0]
    assert comparison_header.startswith("template_id,baseline_type,verdict")
    status = service.run_status()
    assert status["state"] == "done"
    assert status["verdicts"]["vol_regime_only"] == "INSUFFICIENT_DATA"


def test_signal_overlay_requires_validated_template(store):
    from core.signal_engine import SignalEngine

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    bars = _uptrend_bars()
    bar_close = bars[-1].open_time_utc + timedelta(minutes=15)

    report = {
        "verdict": "VALIDATED",
        "template_version": template.version,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "probabilities_for_live": {
            "UP": {"up": 0.62, "down": 0.20, "neutral": 0.18, "n": 50},
            "DOWN": {"up": 0.25, "down": 0.60, "neutral": 0.15, "n": 40},
            "NONE": {"up": 0.40, "down": 0.40, "neutral": 0.20, "n": 30},
            "base": {"up": 0.40, "down": 0.40, "neutral": 0.20, "n": 120},
        },
    }
    fake = SimpleNamespace(
        evaluation=SimpleNamespace(latest=lambda: {"templates": {"trend_follow": report}}),
        bar_store=SimpleNamespace(get_bars=lambda symbol, timeframe, limit=1200: list(bars)),
        model_under_review=lambda template_id: False,
    )
    overlay = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=bar_close,
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert overlay["validated"] is True
    assert overlay["direction"] == "UP"
    assert overlay["probability"]["up"] == pytest.approx(0.62)
    assert overlay["p_tp_before_sl"] == pytest.approx(0.62)
    assert overlay["ev_net"] is not None
    assert overlay["model_id"] == "baseline_trend_follow"

    report_rejected = dict(report, verdict="REJECTED")
    fake.evaluation = SimpleNamespace(latest=lambda: {"templates": {"trend_follow": report_rejected}})
    fallback = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=bar_close,
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert fallback["validated"] is False
    assert fallback["direction"] == "UNCERTAIN"
    assert fallback["model_id"] == "stub_rule"


def test_mtf_and_ea_features_are_causal_and_grouped():
    import dataclasses

    from core.features import (
        EA_INDICATOR_SLOTS,
        FEATURE_GROUPS,
        FEATURE_NAMES,
        attach_ea_features,
        build_price_features,
        feature_group_of,
    )

    bars = _trending_bars(420)
    feats = build_price_features(bars, pip_size=0.01, timeframe_minutes=15)
    assert set(feats[-1].keys()) == set(FEATURE_NAMES)
    assert feats[-1]["mtf_h1_rsi_14"] is not None
    assert feats[-1]["mtf_h4_rsi_14"] is not None
    cut = 160
    mutated = list(bars[: cut + 1]) + [
        dataclasses.replace(b, open=b.open * 1.4, high=b.high * 1.4, low=b.low * 1.4, close=b.close * 1.4)
        for b in bars[cut + 1 :]
    ]
    feats_mut = build_price_features(mutated, pip_size=0.01, timeframe_minutes=15)
    for i in range(cut + 1):
        assert feats[i] == feats_mut[i]
    for group, names in FEATURE_GROUPS.items():
        assert all(feature_group_of(n) == group for n in names)
    row: dict[str, float] = {}
    attach_ea_features(
        row,
        [{"name": "RSI_14", "v": 51.5}, {"name": "not_a_slot", "v": 3.0}, {"name": "adx_14", "v": None}],
    )
    assert row == {"ea_rsi_14": 51.5}
    assert set(EA_INDICATOR_SLOTS) <= {n[3:] for n in FEATURE_NAMES if n.startswith("ea_")}


def test_meta_pipeline_calibration_roundtrip_and_determinism():
    from core.models import MetaPipeline, fit_meta_pipeline

    rng = np.random.default_rng(3)
    n = 900
    base = rng.normal(size=(n, 3))
    logits = 0.9 * base[:, 0] + 0.5 * base[:, 1] - 0.3
    y = (rng.random(n) < 1.0 / (1.0 + np.exp(-logits))).astype(int)
    names = ["a", "b", "c", "candidate_dir"]
    X = np.column_stack([base, np.ones(n)])
    kwargs = dict(
        configured_model="logistic",
        calibration="isotonic",
        seed=11,
        feature_names=names,
        min_rows=60,
        min_isotonic_samples=50,
        bootstrap_models=0,
        n_bins=10,
    )
    p1 = fit_meta_pipeline(X[:700], y[:700], **kwargs)
    p2 = fit_meta_pipeline(X[:700], y[:700], **kwargs)
    assert p1 is not None
    pred1 = p1.predict_calibrated(X[700:])
    np.testing.assert_allclose(pred1, p2.predict_calibrated(X[700:]))
    clone = MetaPipeline.from_dict(p1.as_dict())
    np.testing.assert_allclose(clone.predict_calibrated(X[700:]), pred1)
    assert p1.model_id == p2.model_id

    from core.models import Calibrator, binary_ece

    rng2 = np.random.default_rng(13)
    p_true = rng2.uniform(0.05, 0.95, size=600)
    y_cal = (rng2.random(600) < p_true).astype(int)
    p_bad = np.clip(p_true ** 2 + 0.05, 0.0, 1.0)
    cal = Calibrator.fit("isotonic", p_bad[:400], y_cal[:400], min_isotonic_samples=50)
    assert cal.method == "isotonic"
    raw_ece = binary_ece(p_bad[400:], y_cal[400:], n_bins=10)["ece"]
    cal_ece = binary_ece(cal.apply(p_bad[400:]), y_cal[400:], n_bins=10)["ece"]
    assert cal_ece < raw_ece


def test_lightgbm_pipeline_is_deterministic():
    from core.models import fit_meta_pipeline

    rng = np.random.default_rng(7)
    n = 700
    base = rng.normal(size=(n, 4))
    cand = rng.integers(0, 2, size=n).astype(float)
    logits = 1.2 * base[:, 0] - 0.8 * base[:, 1] + 0.5 * cand
    y = (rng.random(n) < 1.0 / (1.0 + np.exp(-logits))).astype(int)
    X = np.column_stack([base, cand])
    kwargs = dict(
        configured_model="lightgbm",
        calibration="platt",
        seed=5,
        feature_names=["f0", "f1", "f2", "f3", "candidate_dir"],
        min_rows=60,
        min_rows_for_configured=100,
        bootstrap_models=0,
    )
    p1 = fit_meta_pipeline(X[:600], y[:600], **kwargs)
    p2 = fit_meta_pipeline(X[:600], y[:600], **kwargs)
    assert p1 is not None and p1.implementation == "lightgbm"
    np.testing.assert_allclose(
        p1.predict_with_uncertainty(X[600:])[0], p2.predict_with_uncertainty(X[600:])[0]
    )


def test_model_registry_and_artifact_path(tmp_path):
    from core.models import ModelRegistry, artifact_path

    registry = ModelRegistry(tmp_path)
    registry.upsert(
        "trend_follow",
        {"model_id": "meta_label_logistic_v0.1.0", "verdict": "VALIDATED", "data_hash": "abc"},
    )
    entries = {item["template_id"]: item for item in registry.entries()}
    assert entries["trend_follow"]["model_id"] == "meta_label_logistic_v0.1.0"
    assert (tmp_path / "models" / "registry.json").is_file()
    assert artifact_path(tmp_path, "missing") == tmp_path / "models" / "missing_meta_model.json"


def test_walk_forward_reports_ml_section_and_ablation(store):
    from core.backtest import run_walk_forward
    from core.features import FEATURE_NAMES
    from core.labeling import CostModel

    store.registry.load()
    base_tpl = store.registry.templates["trend_follow"]
    template = base_tpl.model_copy(
        update={"ml": base_tpl.ml.model_copy(update={"min_train_bars": 5000})}
    )
    cfg = store.settings.backtest.model_copy(
        update={"ml_min_rows": 40, "ml_bootstrap_models": 0, "ml_min_isotonic_samples": 50}
    )
    report = run_walk_forward(
        bars=_trending_bars(1000),
        template=template,
        backtest_cfg=cfg,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=CostModel(spread_pips=2.0),
        generated_utc=ANCHOR_UTC,
    )
    ml = report["ml"]
    assert ml["enabled"] is True
    assert ml["configured_model"] == "lightgbm"
    assert isinstance(report["ablation"], list)
    if ml["trained"]:
        assert set(ml["features_used"]) <= set(FEATURE_NAMES)
        assert ml["calibration_summary"]["ece_calibrated"] is not None
        assert report["ablation"]
        assert all("kept" in row and "delta_bss" in row for row in report["ablation"])
    else:
        assert ml["reason"]
    assert report["baseline_overall"]["n_trades"] >= 0


class ArrayLikeRates:
    """Meniru numpy.ndarray: `bool()` melempar ValueError seperti array >1 elemen."""

    def __init__(self, rows):
        self._rows = list(rows)

    def __bool__(self):
        raise ValueError("The truth value of an array with more than one element is ambiguous.")

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


def test_mt5_feed_get_bars_handles_array_like_rates_without_truthiness():
    client = _mt5_client(closed=4)
    original = client.copy_rates_from_pos
    client.copy_rates_from_pos = lambda symbol, timeframe, start_pos, count: ArrayLikeRates(
        original(symbol, timeframe, start_pos, count)
    )
    feed = MT5Feed(client=client)
    feed.connect()
    bars = feed.get_bars("XAUUSD", "M15", limit=3)
    assert len(bars) == 3
    assert bars == sorted(bars, key=lambda bar: bar.open_time_utc)


def test_mt5_feed_get_bars_handles_numpy_ndarray_rates():
    client = _mt5_client(closed=4)
    original = client.copy_rates_from_pos
    client.copy_rates_from_pos = lambda symbol, timeframe, start_pos, count: np.array(
        original(symbol, timeframe, start_pos, count), dtype=object
    )
    feed = MT5Feed(client=client)
    feed.connect()
    bars = feed.get_bars("XAUUSD", "M15", limit=3)
    assert len(bars) == 3

    client.copy_rates_from_pos = lambda *_args: np.array([], dtype=object)
    assert feed.get_bars("XAUUSD", "M15", limit=3) == []


def test_engine_mt5_d1_fresh_with_broker_gmt_offset(tmp_path, store):
    # Regresi: D1 broker GMT+2 (bar buka 00:00 broker = 22:00 UTC hari sebelumnya)
    # dulu selalu stale_bar karena engine membandingkan dengan 00:00 UTC.
    now = datetime(2026, 12, 22, 14, 49, 54, tzinfo=timezone.utc)
    gmt_offset = 120
    server_now = now + timedelta(minutes=gmt_offset)
    server_day = datetime(2026, 12, 21, 0, 0, 0)
    rows = [_rate(_epoch(server_day + timedelta(days=1)), 2660.0)]  # pos 0: bar forming
    rows += [
        _rate(_epoch(server_day - timedelta(days=i)), 2650.0 - i * 0.1)
        for i in range(60)
    ]
    mt5_client = FakeMT5Client(
        symbols=["XAUUSD.m"],
        bars={("XAUUSD.m", FakeMT5Client.TIMEFRAME_D1): rows},
        tick_time=_epoch(server_now),
    )
    mt5_feed = MT5Feed(client=mt5_client)
    mt5_feed.connect()
    app = create_app(store=store, feed=mt5_feed, data_dir=tmp_path / "data", clock=lambda: now)
    from fastapi.testclient import TestClient

    client = TestClient(app, raise_server_exceptions=False)
    payload = client.get("/api/v1/settings").json()["settings"]
    payload["symbol"]["timeframe"] = "D1"
    payload["symbol"]["bars_required"] = 50
    payload["symbol"]["backfill_bars"] = 500
    assert client.put("/api/v1/settings", json=payload).status_code == 200
    connect_ea(client, now=now, gmt_offset=gmt_offset, timeframe="D1")

    doc = client.post("/api/v1/engine/recompute").json()
    assert doc["data_quality"]["fresh"] is True
    assert "stale_bar" not in doc["data_quality"]["missing"]
    assert doc["as_of_bar_close_utc"] == "2026-12-21T22:00:00Z"


def test_walk_forward_insufficient_bars_lists_failed_criterion(store, feed):
    from core.backtest import run_walk_forward
    from core.labeling import CostModel

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    bars = feed.get_bars("XAUUSD", "M15", limit=30)
    report = run_walk_forward(
        bars=bars,
        template=template,
        backtest_cfg=store.settings.backtest,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=CostModel(spread_pips=2.0),
        generated_utc=ANCHOR_UTC,
    )
    assert report["verdict"] == "INSUFFICIENT_DATA"
    criteria = report["release_gate"]["criteria"]
    assert len(criteria) == 1
    assert criteria[0]["id"] == "min_bars"
    assert criteria[0]["passed"] is False
    assert report["release_gate"]["failed_criteria"] == criteria
    assert report["release_gate"]["insufficient_reasons"]
    assert report["evaluation_settings"]["fingerprint"]


def test_evaluation_latest_tracks_active_template_and_stale_settings(tmp_path, store, feed):
    from core.backtest import EvaluationService
    from core.broker_profile import BrokerProfileStore

    bars = feed.get_bars("XAUUSD", "M15", limit=800)
    bstore = BarStore(tmp_path / "bars")
    bstore.upsert("XAUUSD", "M15", bars, now=ANCHOR_UTC)
    profile = BrokerProfileStore(store=store, bar_store=bstore, clock=lambda: ANCHOR_UTC)
    service = EvaluationService(
        store=store,
        bar_store=bstore,
        profile=profile,
        data_dir=tmp_path,
        clock=lambda: ANCHOR_UTC,
    )
    assert service.start() is True
    assert service.wait(timeout=30) is True

    latest = service.latest()
    assert latest["available"] is True
    assert latest["stale"] is False
    assert latest["active_template_id"] == "vol_regime_only"
    gate = latest["active"]["release_gate"]
    assert gate["failed_criteria"]
    assert all(c["passed"] is False for c in gate["failed_criteria"])
    assert gate["insufficient_reasons"]

    payload = store.settings.model_dump()
    payload["strategy"]["template"] = "trend_follow"
    store.update_settings(payload)
    switched = service.latest()
    assert switched["active_template_id"] == "trend_follow"
    assert switched["active"]["template_id"] == "trend_follow"
    assert switched["verdict"] == switched["templates"]["trend_follow"]["verdict"]
    assert switched["stale"] is False

    payload = store.settings.model_dump()
    payload["backtest"]["min_train_bars"] = int(payload["backtest"]["min_train_bars"]) + 10
    store.update_settings(payload)
    stale = service.latest()
    assert stale["stale"] is True
    assert any("backtest" in reason.lower() for reason in stale["stale_reasons"])


def test_signal_overlay_exposes_failed_criteria_for_rejected_report(store):
    from core.signal_engine import SignalEngine

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    bars = _uptrend_bars()
    bar_close = bars[-1].open_time_utc + timedelta(minutes=15)
    failed = [
        {
            "id": "oos_samples",
            "label": "OOS test samples (development)",
            "actual": 12,
            "comparator": ">=",
            "threshold": 30,
            "scope": "development",
            "passed": False,
        }
    ]
    report = {
        "verdict": "REJECTED",
        "template_version": template.version,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "release_gate": {
            "verdict": "REJECTED",
            "criteria": failed,
            "failed_criteria": failed,
            "insufficient_reasons": [],
        },
    }
    fake = SimpleNamespace(
        evaluation=SimpleNamespace(latest=lambda: {"templates": {"trend_follow": report}}),
        bar_store=SimpleNamespace(get_bars=lambda symbol, timeframe, limit=1200: list(bars)),
        model_under_review=lambda template_id: False,
    )
    overlay = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=bar_close,
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert overlay["validated"] is False
    assert overlay["direction"] == "UNCERTAIN"
    assert overlay["failed_criteria"][0]["id"] == "oos_samples"
    assert any("REJECTED" in blocker for blocker in overlay["blockers"])


def test_meta_overlay_uses_per_bar_probability_when_validated(store):
    from core.ml_eval import base_feature_names
    from core.signal_engine import SignalEngine

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    bars = _uptrend_bars()
    bar_close = bars[-1].open_time_utc + timedelta(minutes=15)
    feature_names = list(base_feature_names(template.features.include_ea_indicators)) + ["candidate_dir"]

    class _FakePipeline:
        model_id = "meta_fake"
        implementation = "logistic"
        calibration_method = "isotonic"
        feature_importance = {}

        def __init__(self, p: float) -> None:
            self.p = p
            self.feature_names = feature_names

        def predict_with_uncertainty(self, X):
            return np.full((len(X),), self.p), np.full((len(X),), 0.2)

    report = {
        "verdict": "VALIDATED",
        "template_version": template.version,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "ml": {"trained": True, "q_opposite": {"UP": 0.4, "DOWN": 0.5}},
        "probabilities_for_live": {
            "UP": {"up": 0.52, "down": 0.30, "neutral": 0.18},
            "DOWN": {"up": 0.25, "down": 0.60, "neutral": 0.15},
            "NONE": {"up": 0.40, "down": 0.40, "neutral": 0.20},
            "base": {"up": 0.40, "down": 0.40, "neutral": 0.20},
        },
    }
    state = {"pipeline": _FakePipeline(0.71)}
    fake = SimpleNamespace(
        evaluation=SimpleNamespace(
            latest=lambda: {"templates": {"trend_follow": report}},
            load_meta_artifact=lambda template_id: state["pipeline"],
        ),
        bar_store=SimpleNamespace(get_bars=lambda symbol, timeframe, limit=1200: list(bars)),
        model_under_review=lambda template_id: False,
    )

    def _overlay():
        return SignalEngine._template_overlay(
            fake,
            template=template,
            symbol="XAUUSD",
            timeframe="M15",
            bar_close=bar_close,
            tf_seconds=900,
            pip_size=0.01,
            spread_pips=2.0,
            settings=store.settings,
            market_doc=None,
            theta_dir=0.55,
        )

    overlay = _overlay()
    assert overlay["validated"] is True
    assert overlay["candidate"] == "UP"
    assert overlay["probability_source"] == "meta_model_per_bar"
    assert overlay["direction"] == "UP"
    assert overlay["probability"]["up"] == pytest.approx(0.71)
    assert sum(overlay["probability"].values()) == pytest.approx(1.0, abs=1e-9)
    diag = overlay["probability_diagnostics"]
    assert diag["source"] == "meta_model_per_bar"
    assert diag["p_meta"] == pytest.approx(0.71)
    assert diag["passes_theta_dir"] is True

    state["pipeline"] = _FakePipeline(0.42)
    low = _overlay()
    assert low["probability_source"] == "meta_model_per_bar"
    assert low["direction"] == "UNCERTAIN"
    assert low["probability_diagnostics"]["passes_theta_dir"] is False
    assert sum(low["probability"].values()) == pytest.approx(1.0, abs=1e-9)

    state["pipeline"] = None
    fallback = _overlay()
    assert fallback["probability_source"] == "oos_conditional_frequency"
    assert fallback["probability_diagnostics"]["meta_skipped_reason"] == "meta_artifact_or_features_unavailable"
    assert fallback["probability"]["up"] == pytest.approx(0.52)


def test_walk_forward_measures_meta_probability_against_theta_dir(store):
    from core.backtest import run_walk_forward
    from core.labeling import CostModel

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    report = run_walk_forward(
        bars=_trending_bars(),
        template=template,
        backtest_cfg=store.settings.backtest,
        market_cfg=store.settings.market_state,
        symbol="XAUUSD",
        timeframe="M15",
        pip_size=0.01,
        cost=CostModel(spread_pips=2.0),
        generated_utc=ANCHOR_UTC,
    )
    check = report["ml"]["probability_check"]
    assert check["theta_dir"] == pytest.approx(template.decision.theta_dir, abs=1e-4)
    assert check["n"] >= 0
    assert 0 <= check["count_at_or_above_theta"] <= check["n"]
    assert check["can_clear_theta_dir"] == (check["max"] is not None and check["max"] >= check["theta_dir"])
    if check["n"] > 0:
        assert check["share_at_or_above_theta"] == pytest.approx(
            check["count_at_or_above_theta"] / check["n"], abs=1e-4
        )


def test_probability_summary_measures_theta_breach():
    from core.ml_eval import probability_summary

    hit = probability_summary([0.40, 0.56, 0.61], 0.55)
    assert hit["n"] == 3
    assert hit["max"] == pytest.approx(0.61)
    assert hit["count_at_or_above_theta"] == 2
    assert hit["share_at_or_above_theta"] == pytest.approx(2 / 3, abs=1e-4)
    assert hit["can_clear_theta_dir"] is True

    miss = probability_summary([0.30, 0.40, 0.50], 0.55)
    assert miss["count_at_or_above_theta"] == 0
    assert miss["can_clear_theta_dir"] is False

    empty = probability_summary([], 0.55)
    assert empty["n"] == 0
    assert empty["max"] is None
    assert empty["can_clear_theta_dir"] is False


def test_signal_overlay_directional_provisional_policy(store):
    from core.signal_engine import PROVISIONAL_LABEL, SignalEngine

    store.registry.load()
    template = store.registry.templates["trend_follow"]
    bars = _uptrend_bars()
    bar_close = bars[-1].open_time_utc + timedelta(minutes=15)

    report = {
        "verdict": "REJECTED",
        "template_version": template.version,
        "symbol": "XAUUSD",
        "timeframe": "M15",
        "probabilities_for_live": {
            "UP": {"up": 0.62, "down": 0.20, "neutral": 0.18, "n": 50},
            "DOWN": {"up": 0.25, "down": 0.60, "neutral": 0.15, "n": 40},
            "NONE": {"up": 0.40, "down": 0.40, "neutral": 0.20, "n": 30},
            "base": {"up": 0.40, "down": 0.40, "neutral": 0.20, "n": 120},
        },
    }
    fake = SimpleNamespace(
        evaluation=SimpleNamespace(latest=lambda: {"templates": {"trend_follow": report}}),
        bar_store=SimpleNamespace(get_bars=lambda symbol, timeframe, limit=1200: list(bars)),
        model_under_review=lambda template_id: False,
    )
    provisional_settings = store.settings.model_copy(deep=True)
    provisional_settings.strategy.signal_policy = "directional_provisional"

    overlay = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=bar_close,
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=provisional_settings,
        market_doc=None,
    )
    assert overlay["validated"] is False
    assert overlay["provisional"] is True
    assert overlay["provisional_label"] == PROVISIONAL_LABEL
    assert overlay["signal_policy"] == "directional_provisional"
    assert overlay["verdict"] == "REJECTED"
    assert overlay["direction"] == "UP"
    assert overlay["probability"]["up"] == pytest.approx(0.62)
    assert overlay["p_tp_before_sl"] == pytest.approx(0.62)
    assert overlay["ev_net"] is not None
    assert overlay["probability_source"] == "oos_conditional_frequency"
    assert overlay["model_id"] == "baseline_trend_follow"

    default_overlay = SignalEngine._template_overlay(
        fake,
        template=template,
        symbol="XAUUSD",
        timeframe="M15",
        bar_close=bar_close,
        tf_seconds=900,
        pip_size=0.01,
        spread_pips=2.0,
        settings=store.settings,
        market_doc=None,
    )
    assert default_overlay["validated"] is False
    assert default_overlay["provisional"] is False
    assert default_overlay["provisional_label"] is None
    assert default_overlay["direction"] == "UNCERTAIN"
