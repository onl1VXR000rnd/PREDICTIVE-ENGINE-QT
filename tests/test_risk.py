"""Phase 5 (L4 Decision + L5 Risk): Monte Carlo, sizing, risk gate, EV cost, outcome."""

from __future__ import annotations

import copy
import math
from datetime import timedelta

import pytest

from conftest import ANCHOR_UTC, connect_ea, make_snapshot
from core.backtest import baseline_directions
from core.data_feed import Bar
from core.labeling import resolve_signal_outcome
from core.risk import (
    _barrier_pnl,
    estimate_cost_pips,
    evaluate_risk,
    monte_carlo_paths,
    pip_value_per_lot,
)


def _bars(n: int = 80, start: float = 2650.0, step: float = 0.4, tf_minutes: int = 15) -> list[Bar]:
    out: list[Bar] = []
    t0 = ANCHOR_UTC - timedelta(minutes=tf_minutes * (n + 1))
    for i in range(n):
        base = start + i * step + math.sin(i / 3.0) * 0.8
        out.append(
            Bar(
                open_time_utc=t0 + timedelta(minutes=tf_minutes * i),
                open=base,
                high=base + 1.0,
                low=base - 1.0,
                close=base + 0.2,
                tick_volume=100,
                spread_points=24,
            )
        )
    return out


def test_monte_carlo_is_deterministic_and_matches_sigma():
    a = monte_carlo_paths(sigma_per_bar_pips=2.0, horizon_bars=4, paths=5000, seed=7, df=5.0)
    b = monte_carlo_paths(sigma_per_bar_pips=2.0, horizon_bars=4, paths=5000, seed=7, df=5.0)
    c = monte_carlo_paths(sigma_per_bar_pips=2.0, horizon_bars=4, paths=5000, seed=8, df=5.0)
    assert a.shape == (5000, 4)
    assert (a == b).all()
    assert not (a == c).all()
    per_bar = a - __import__("numpy").concatenate([__import__("numpy").zeros((5000, 1)), a[:, :-1]], axis=1)
    assert abs(float(per_bar[:, 0].std()) - 2.0) < 0.12
    zero = monte_carlo_paths(sigma_per_bar_pips=0.0, horizon_bars=4, paths=100, seed=1, df=5.0)
    assert (zero == 0).all()


def test_barrier_pnl_tp_and_sl_order():
    import numpy as np

    cum = np.array([[6.0, -8.0], [-6.0, 8.0]], dtype=float)
    pnl = _barrier_pnl(cum, direction="UP", tp_pips=5.0, sl_pips=5.0)
    assert pnl[0] == pytest.approx(5.0)
    assert pnl[1] == pytest.approx(-5.0)
    short = _barrier_pnl(np.array([[-6.0, 9.0]]), direction="DOWN", tp_pips=5.0, sl_pips=5.0)
    assert short[0] == pytest.approx(5.0)


def test_ev_cost_includes_spread_commission_and_swap(store):
    settings = store.settings.model_copy(deep=True)
    settings.risk.commission_per_lot_override = 7.0
    snap = make_snapshot()
    pv = pip_value_per_lot(snap, 0.1)
    assert pv == pytest.approx(10.0)
    cost = estimate_cost_pips(
        spread_pips=1.2,
        snapshot=snap,
        profile_doc=None,
        settings=settings,
        direction="UP",
        horizon_bars=4,
        tf_minutes=15.0,
        pip_size=0.1,
    )
    swap_expected = (50.0 * 0.01 / 0.1) * (4 * 15.0 / 1440.0)
    assert cost == pytest.approx(1.2 + 0.7 + swap_expected, abs=1e-6)


def _risk_args(store, **overrides):
    settings = overrides.pop("settings", None) or store.settings.model_copy(deep=True)
    template = overrides.pop("template", None) or store.registry.get("trend_follow")
    if "snapshot" in overrides:
        snap = overrides.pop("snapshot")
    else:
        snap = make_snapshot()
    args = dict(
        direction="UP",
        template=template,
        settings=settings,
        snapshot=snap,
        profile_doc=None,
        bars=_bars(),
        symbol="XAUUSD",
        broker_symbol="XAUUSD",
        pip_size=0.1,
        spread_pips=1.2,
        sigma_horizon_pips=4.0,
        horizon_bars=4,
        tf_minutes=15.0,
    )
    args.update(overrides)
    return args


def test_risk_sizing_matches_risk_pct_formula_and_passes_gate(store):
    assessment = evaluate_risk(**_risk_args(store))
    assert assessment.allowed is True
    assert assessment.gate_reasons == []
    risk = assessment.risk
    assert risk is not None
    assert set(risk.keys()) == {
        "suggested_lot",
        "risk_pct",
        "stop_distance_pips",
        "take_profit_pips",
        "p_drawdown_breach",
        "expected_shortfall_pips",
    }
    pv = 10.0
    equity = 10000.0
    expected = math.floor((risk["risk_pct"] / 100.0 * equity) / (risk["stop_distance_pips"] * pv) / 0.01 + 1e-9) * 0.01
    assert risk["suggested_lot"] == pytest.approx(round(expected, 2))
    assert risk["suggested_lot"] >= 0.01
    assert risk["take_profit_pips"] > risk["stop_distance_pips"]
    assert 0.0 <= risk["p_drawdown_breach"] <= 1.0
    assert risk["expected_shortfall_pips"] >= 0.0
    again = evaluate_risk(**_risk_args(store))
    assert again.risk == risk


def test_risk_gate_blocks_on_positions_margin_drawdown_and_lot(store):
    snap = make_snapshot()
    snap_flat = copy.deepcopy(snap)
    snap_flat["account"]["positions_count"] = 1
    blocked = evaluate_risk(**_risk_args(store, snapshot=snap_flat))
    assert blocked.allowed is False
    assert any("max_positions" in reason for reason in blocked.gate_reasons)

    snap_margin = copy.deepcopy(snap)
    snap_margin["account"]["free_margin"] = 0.01
    blocked = evaluate_risk(**_risk_args(store, snapshot=snap_margin))
    assert blocked.allowed is False
    assert any("margin" in reason.lower() for reason in blocked.gate_reasons)

    settings = store.settings.model_copy(deep=True)
    settings.risk.max_daily_dd_pct = 0.0001
    blocked = evaluate_risk(**_risk_args(store, settings=settings))
    assert blocked.allowed is False
    assert any("P(drawdown breach)" in reason for reason in blocked.gate_reasons)

    tiny = store.registry.get("conservative").model_copy(deep=True)
    tiny.risk.risk_pct = 0.000001
    blocked = evaluate_risk(**_risk_args(store, template=tiny))
    assert blocked.allowed is False
    assert any("lot_min" in reason for reason in blocked.gate_reasons)


def test_risk_unavailable_without_account(store):
    assessment = evaluate_risk(**_risk_args(store, snapshot=None))
    assert assessment.risk is None
    assert assessment.allowed is False
    assert assessment.gate_reasons


def _signal_for_outcome(direction: str, entry_close: float, tp_pips: float = 5.0, sl_pips: float = 5.0):
    as_of = ANCHOR_UTC
    return {
        "direction": direction,
        "as_of_bar_close_utc": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at_utc": (as_of + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "risk": {
            "suggested_lot": 0.05,
            "risk_pct": 0.5,
            "stop_distance_pips": sl_pips,
            "take_profit_pips": tp_pips,
            "p_drawdown_breach": 0.05,
            "expected_shortfall_pips": 4.0,
        },
    }


def _outcome_bars(entry_close: float, moves: list[tuple[float, float]]):
    t_entry_open = ANCHOR_UTC - timedelta(minutes=15)
    bars = [
        Bar(
            open_time_utc=t_entry_open,
            open=entry_close,
            high=entry_close + 0.1,
            low=entry_close - 0.1,
            close=entry_close,
            tick_volume=100,
            spread_points=1,
        )
    ]
    for idx, (hi_off, lo_off) in enumerate(moves, start=1):
        open_t = ANCHOR_UTC + timedelta(minutes=15 * (idx - 1))
        bars.append(
            Bar(
                open_time_utc=open_t,
                open=entry_close,
                high=entry_close + hi_off,
                low=entry_close + lo_off,
                close=entry_close + (hi_off + lo_off) / 2.0,
                tick_volume=100,
                spread_points=1,
            )
        )
    return bars


def test_outcome_resolver_hit_miss_timeout_pending_none():
    entry = 2650.0
    hit_bars = _outcome_bars(entry, [(0.6, -0.1), (0.1, -0.9)])
    res = resolve_signal_outcome(
        _signal_for_outcome("UP", entry),
        hit_bars,
        pip_size=0.1,
        tf_seconds=900,
        now=ANCHOR_UTC + timedelta(minutes=45),
    )
    assert res["outcome"] == "hit"
    assert res["outcome_detail"]["pips"] == pytest.approx(5.0)

    miss_bars = _outcome_bars(entry, [(0.1, -0.6), (0.9, -0.1)])
    res = resolve_signal_outcome(
        _signal_for_outcome("UP", entry),
        miss_bars,
        pip_size=0.1,
        tf_seconds=900,
        now=ANCHOR_UTC + timedelta(minutes=45),
    )
    assert res["outcome"] == "miss"
    assert res["outcome_detail"]["pips"] == pytest.approx(-5.0)

    flat_bars = _outcome_bars(entry, [(0.2, -0.2), (0.2, -0.2)])
    res = resolve_signal_outcome(
        _signal_for_outcome("UP", entry),
        flat_bars,
        pip_size=0.1,
        tf_seconds=900,
        now=ANCHOR_UTC + timedelta(minutes=45),
    )
    assert res["outcome"] == "timeout"

    res = resolve_signal_outcome(
        _signal_for_outcome("UP", entry),
        _outcome_bars(entry, [(0.2, -0.2)]),
        pip_size=0.1,
        tf_seconds=900,
        now=ANCHOR_UTC + timedelta(minutes=20),
    )
    assert res["outcome"] == "pending"

    res = resolve_signal_outcome(
        _signal_for_outcome("UNCERTAIN", entry),
        hit_bars,
        pip_size=0.1,
        tf_seconds=900,
        now=ANCHOR_UTC + timedelta(minutes=45),
    )
    assert res["outcome"] == "none"


def test_new_templates_are_registered_and_baselines_supported(store):
    templates = store.registry.templates
    for tid in ("mean_reversion", "breakout", "conservative"):
        assert tid in templates
    bars = _bars(120)
    for tid in ("trend_follow", "vol_regime_only", "mean_reversion", "breakout", "conservative"):
        out = baseline_directions(templates[tid], bars, store.settings.market_state, pip_size=0.1)
        assert len(out) == len(bars)
        assert set(out) <= {"UP", "DOWN", "NONE"}


def test_mean_reversion_and_breakout_signal_crafted_extremes(store):
    mr = store.registry.get("mean_reversion").model_copy(deep=True)
    mr.baseline.params["calm_atr_max_ratio"] = 10.0
    t0 = ANCHOR_UTC - timedelta(minutes=15 * 70)
    closes = [100.0 + (0.05 if i % 2 else -0.05) for i in range(60)]
    closes.append(94.0)
    bars = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        bars.append(
            Bar(
                open_time_utc=t0 + timedelta(minutes=15 * i),
                open=prev,
                high=max(prev, c) + 0.05,
                low=min(prev, c) - 0.05,
                close=c,
                tick_volume=100,
                spread_points=1,
            )
        )
    out = baseline_directions(mr, bars, store.settings.market_state, pip_size=0.1)
    assert out[-1] == "UP"

    bo = store.registry.get("breakout").model_copy(deep=True)
    bo.baseline.params["atr_expansion_min"] = 0.5
    bo_closes = [100.0 + (0.2 if i % 2 else -0.2) for i in range(60)] + [103.0]
    bo_bars = []
    for i, c in enumerate(bo_closes):
        prev = bo_closes[i - 1] if i > 0 else c
        bo_bars.append(
            Bar(
                open_time_utc=t0 + timedelta(minutes=15 * i),
                open=prev,
                high=max(prev, c) + 0.1,
                low=min(prev, c) - 0.1,
                close=c,
                tick_volume=100,
                spread_points=1,
            )
        )
    out = baseline_directions(bo, bo_bars, store.settings.market_state, pip_size=0.1)
    assert out[-1] == "UP"


def test_api_signal_includes_risk_and_list_has_outcome(client):
    connect_ea(client)
    r = client.post("/api/v1/engine/recompute")
    assert r.status_code == 200, r.text
    sig = r.json()
    assert sig["risk"] is not None
    assert set(sig["risk"].keys()) == {
        "suggested_lot",
        "risk_pct",
        "stop_distance_pips",
        "take_profit_pips",
        "p_drawdown_breach",
        "expected_shortfall_pips",
    }
    listing = client.get("/api/v1/signals")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert items
    assert "outcome" in items[0]
    assert items[0]["outcome"] in {"hit", "miss", "timeout", "pending", "none"}
    detail = client.get(f"/api/v1/signals/{items[0]['id']}")
    assert detail.status_code == 200
    assert "outcome" in detail.json()
