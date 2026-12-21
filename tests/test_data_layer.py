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
