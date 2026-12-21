"""L5 Risk Layer: Monte Carlo, saran lot, P(DD), ES, dan risk gate (Fase 5).

Semua hasil bersifat saran (advisory) dan deterministik untuk seed tertentu:
- return per bar disimulasikan dari distribusi Student-t(df) yang diskalakan ke
  sigma GARCH (forecast sigma horizon / sqrt(horizon_bars));
- barrier TP/SL memakai ATR (k_tp/k_sl dari template), SL menang bila TP dan SL
  tersentuh pada bar yang sama (konservatif);
- posisi terbuka dari snapshot EA ikut dihitung pada lintasan ekuitas untuk
  P(drawdown breach);
- saran lot = risk_pct% x equity / (stop_distance_pips x nilai pip per lot),
  dibulatkan ke bawah ke lot_step;
- risk gate memblokir BUY/SELL bila lot < lot_min, margin tidak cukup,
  P(DD) > max_dd_breach_prob, atau posisi terbuka >= max_positions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from core.labeling import atr_series


@dataclass
class RiskAssessment:
    risk: dict[str, Any] | None
    allowed: bool
    gate_reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def pip_value_per_lot(snapshot: dict[str, Any] | None, pip_size: float) -> float:
    """Nilai uang per 1 lot untuk pergerakan 1 pip (quote currency)."""

    if snapshot is None or pip_size <= 0:
        return 0.0
    symbol = snapshot.get("symbol") or {}
    tick_size = _num(symbol.get("tick_size"))
    tick_value = _num(symbol.get("tick_value"))
    if tick_size > 0 and tick_value > 0:
        return tick_value * (pip_size / tick_size)
    contract_size = _num(symbol.get("contract_size"))
    if contract_size > 0:
        return contract_size * pip_size
    return 0.0


def commission_pips(
    *,
    snapshot: dict[str, Any] | None,
    profile_doc: dict[str, Any] | None,
    settings: Any,
    pip_value: float,
) -> float:
    """Komisi round-turn dalam pips (override setting > estimasi broker)."""

    if pip_value <= 0:
        return 0.0
    per_lot: float | None = None
    override = getattr(settings.risk, "commission_per_lot_override", None)
    if override is not None:
        per_lot = _num(override)
    elif profile_doc is not None:
        commission = profile_doc.get("commission") or {}
        raw = commission.get("per_lot_round_turn")
        if raw is not None:
            per_lot = _num(raw)
    elif snapshot is not None:
        commission = snapshot.get("commission_estimate") or {}
        raw = commission.get("per_lot_round_turn")
        if commission.get("known") and raw is not None:
            per_lot = _num(raw)
    if per_lot is None or per_lot <= 0:
        return 0.0
    return per_lot / pip_value


def swap_pips(
    *,
    snapshot: dict[str, Any] | None,
    direction: str,
    horizon_bars: int,
    tf_minutes: float,
    pip_size: float,
) -> float:
    """Estimasi biaya swap (pips) untuk horizon holding; hanya biaya negatif."""

    if snapshot is None or pip_size <= 0:
        return 0.0
    symbol = snapshot.get("symbol") or {}
    mode = str(symbol.get("swap_mode") or "disabled")
    if mode != "points":
        return 0.0
    point = _num(symbol.get("point"))
    if point <= 0:
        return 0.0
    rate = _num(symbol.get("swap_short") if direction == "DOWN" else symbol.get("swap_long"))
    if rate >= 0:
        return 0.0
    points_per_day = -rate
    pips_per_day = points_per_day * point / pip_size
    days = max(0.0, float(horizon_bars) * float(tf_minutes) / 1440.0)
    return pips_per_day * days


def estimate_cost_pips(
    *,
    spread_pips: float,
    snapshot: dict[str, Any] | None,
    profile_doc: dict[str, Any] | None,
    settings: Any,
    direction: str,
    horizon_bars: int,
    tf_minutes: float,
    pip_size: float,
) -> float:
    """cost_pips = spread + komisi + estimasi swap (blueprint 8.5)."""

    pv = pip_value_per_lot(snapshot, pip_size)
    return max(
        0.0,
        float(spread_pips)
        + commission_pips(snapshot=snapshot, profile_doc=profile_doc, settings=settings, pip_value=pv)
        + swap_pips(
            snapshot=snapshot,
            direction=direction,
            horizon_bars=horizon_bars,
            tf_minutes=tf_minutes,
            pip_size=pip_size,
        ),
    )


def atr_stats_from_bars(
    bars: Sequence[Any],
    *,
    pip_size: float,
    fast_period: int = 14,
    slow_period: int = 50,
) -> tuple[float, float | None]:
    """(ATR_fast dalam pips, rasio ATR_fast/ATR_slow) dari bar yang sudah tutup."""

    if not bars or pip_size <= 0:
        return 0.0, None
    closes = [float(b.close) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    atr_fast = atr_series(highs, lows, closes, fast_period)
    atr_slow = atr_series(highs, lows, closes, slow_period)
    fast = atr_fast[-1]
    if fast is None or float(fast) <= 0:
        return 0.0, None
    ratio: float | None = None
    slow = atr_slow[-1]
    if slow is not None and float(slow) > 0:
        ratio = float(fast) / float(slow)
    return float(fast) / pip_size, ratio


def monte_carlo_paths(
    *,
    sigma_per_bar_pips: float,
    horizon_bars: int,
    paths: int,
    seed: int,
    df: float,
) -> np.ndarray:
    """Lintasan kumulatif harga (pips) shape (paths, horizon_bars), deterministik."""

    h = max(1, int(horizon_bars))
    p = max(1, int(paths))
    sigma = max(0.0, float(sigma_per_bar_pips))
    if sigma <= 0:
        return np.zeros((p, h), dtype=float)
    rng = np.random.default_rng(int(seed))
    t_df = max(2.1, float(df))
    raw = rng.standard_t(t_df, size=(p, h))
    scale = sigma * math.sqrt((t_df - 2.0) / t_df)
    return np.cumsum(raw * scale, axis=1)


def _barrier_pnl(cum: np.ndarray, *, direction: str, tp_pips: float, sl_pips: float) -> np.ndarray:
    paths, h = cum.shape
    signed = cum if direction != "DOWN" else -cum
    alive = np.ones(paths, dtype=bool)
    result = np.zeros(paths, dtype=np.int8)
    for k in range(h):
        c = signed[:, k]
        sl_mask = alive & (c <= -sl_pips)
        result[sl_mask] = -1
        alive[sl_mask] = False
        tp_mask = alive & (c >= tp_pips)
        result[tp_mask] = 1
        alive[tp_mask] = False
        if not alive.any():
            break
    terminal = signed[:, -1]
    pnl = np.where(result == 1, tp_pips, np.where(result == -1, -sl_pips, terminal))
    return pnl.astype(float)


def _expected_shortfall(pnl_net: np.ndarray, alpha: float = 0.05) -> float:
    if pnl_net.size == 0:
        return 0.0
    k = max(1, int(math.ceil(pnl_net.size * alpha)))
    worst = np.sort(pnl_net)[:k]
    return max(0.0, float(-worst.mean()))


def _floor_step(value: float, step: float) -> float:
    if step <= 0:
        return max(0.0, value)
    steps = math.floor(value / step + 1e-9)
    return round(max(0.0, steps * step), 2)


def evaluate_risk(
    *,
    direction: str,
    template: Any,
    settings: Any,
    snapshot: dict[str, Any] | None,
    profile_doc: dict[str, Any] | None,
    bars: Sequence[Any],
    symbol: str,
    broker_symbol: str,
    pip_size: float,
    spread_pips: float,
    sigma_horizon_pips: float,
    horizon_bars: int,
    tf_minutes: float,
) -> RiskAssessment:
    """Hitung blok risk sinyal + keputusan risk gate."""

    risk_cfg = settings.risk
    atr_pips, _ = atr_stats_from_bars(bars, pip_size=pip_size)
    sigma_h = max(0.0, float(sigma_horizon_pips))
    if atr_pips <= 0 and sigma_h > 0:
        atr_pips = sigma_h / max(1.0, float(template.labeling.k_sl))
    if atr_pips <= 0.01:
        return RiskAssessment(
            risk=None,
            allowed=False,
            gate_reasons=["Risk layer unavailable: ATR/volatility estimate is missing."],
        )

    sl_pips = float(template.labeling.k_sl) * atr_pips
    tp_pips = float(template.labeling.k_tp) * atr_pips
    pv = pip_value_per_lot(snapshot, pip_size)
    if snapshot is not None:
        account = snapshot.get("account") or {}
        equity = _num(account.get("equity"), _num(account.get("balance"), 0.0))
        free_margin = _num(account.get("free_margin"), equity)
        leverage = max(1, int(_num(account.get("leverage"), 1)))
        positions_count = int(_num(account.get("positions_count"), len(snapshot.get("positions") or [])))
    else:
        equity = free_margin = 0.0
        leverage = 1
        positions_count = 0
    if equity <= 0:
        return RiskAssessment(
            risk=None,
            allowed=False,
            gate_reasons=["Risk layer unavailable: account equity is unknown (EA snapshot missing)."],
        )

    risk_pct = float(template.risk.risk_pct)
    lot_min = float(getattr(risk_cfg, "lot_min", 0.01))
    lot_step = float(getattr(risk_cfg, "lot_step", 0.01))
    raw_lot = (risk_pct / 100.0) * equity / (sl_pips * pv) if (pv > 0 and sl_pips > 0) else 0.0
    suggested_lot = _floor_step(raw_lot, lot_step)

    paths = int(getattr(risk_cfg, "mc_paths", 5000))
    seed = int(getattr(risk_cfg, "mc_seed", 42))
    df = float(getattr(risk_cfg, "mc_student_t_df", 5.0))
    if sigma_h > 0:
        sigma_total = sigma_h
    else:
        sigma_total = sl_pips
    sigma_bar = sigma_total / math.sqrt(max(1, int(horizon_bars)))
    cum = monte_carlo_paths(
        sigma_per_bar_pips=sigma_bar,
        horizon_bars=int(horizon_bars),
        paths=paths,
        seed=seed,
        df=df,
    )

    sim_direction = direction if direction in ("UP", "DOWN") else "UP"
    cost = estimate_cost_pips(
        spread_pips=spread_pips,
        snapshot=snapshot,
        profile_doc=profile_doc,
        settings=settings,
        direction=sim_direction,
        horizon_bars=horizon_bars,
        tf_minutes=tf_minutes,
        pip_size=pip_size,
    )
    trade_pnl = _barrier_pnl(cum, direction=sim_direction, tp_pips=tp_pips, sl_pips=sl_pips)
    pnl_net = trade_pnl - cost
    es_pips = _expected_shortfall(pnl_net)

    # Lintasan ekuitas: modal awal + posisi terbuka + posisi hipotetis.
    base_equity = equity
    portfolio = np.zeros_like(cum)
    open_positions = snapshot.get("positions") if snapshot is not None else []
    if not isinstance(open_positions, list):
        open_positions = []
    open_volume = 0.0
    for pos in open_positions:
        if not isinstance(pos, dict):
            continue
        pos_symbol = str(pos.get("symbol") or "")
        if pos_symbol and pos_symbol not in (symbol, broker_symbol):
            continue
        sign = 1.0 if str(pos.get("type") or "buy").lower() == "buy" else -1.0
        volume = max(0.0, _num(pos.get("volume")))
        open_volume += volume
        portfolio = portfolio + (sign * volume * pv) * cum
    if direction == "UP":
        portfolio = portfolio + (suggested_lot * pv) * cum
    elif direction == "DOWN":
        portfolio = portfolio - (suggested_lot * pv) * cum
    equity_paths = base_equity + portfolio
    running_peak = np.maximum.accumulate(
        np.concatenate([np.full((cum.shape[0], 1), base_equity), equity_paths], axis=1), axis=1
    )[:, 1:]
    dd_frac = np.where(running_peak > 0, (running_peak - equity_paths) / np.maximum(running_peak, 1e-9), 1.0)
    max_dd = dd_frac.max(axis=1)
    dd_limit = float(risk_cfg.max_daily_dd_pct) / 100.0
    p_dd_breach = float(np.mean(max_dd > dd_limit))

    risk_doc = {
        "suggested_lot": round(suggested_lot, 2),
        "risk_pct": round(risk_pct, 4),
        "stop_distance_pips": round(sl_pips, 4),
        "take_profit_pips": round(tp_pips, 4),
        "p_drawdown_breach": round(p_dd_breach, 4),
        "expected_shortfall_pips": round(es_pips, 4),
    }

    gate_reasons: list[str] = []
    if suggested_lot < lot_min:
        gate_reasons.append(
            f"Risk gate: suggested lot {suggested_lot:.2f} is below lot_min {lot_min:.2f}."
        )
    price = 0.0
    if snapshot is not None:
        chart = snapshot.get("chart") or {}
        price = _num(chart.get("ask") if sim_direction == "UP" else chart.get("bid"), 0.0)
        if price <= 0:
            price = _num(chart.get("bid"), 0.0)
        contract_size = _num((snapshot.get("symbol") or {}).get("contract_size"), 0.0)
    else:
        contract_size = 0.0
    required_margin = (suggested_lot * contract_size * price / leverage) if price > 0 else 0.0
    if required_margin > free_margin:
        gate_reasons.append(
            f"Risk gate: required margin {required_margin:.2f} exceeds free margin {free_margin:.2f}."
        )
    max_breach = float(getattr(risk_cfg, "max_dd_breach_prob", 0.20))
    if p_dd_breach > max_breach:
        gate_reasons.append(
            f"Risk gate: P(drawdown breach) {p_dd_breach:.2%} exceeds limit {max_breach:.2%}."
        )
    if positions_count >= int(risk_cfg.max_positions):
        gate_reasons.append(
            f"Risk gate: open positions {positions_count} reached max_positions {risk_cfg.max_positions}."
        )

    return RiskAssessment(
        risk=risk_doc,
        allowed=not gate_reasons,
        gate_reasons=gate_reasons,
        details={
            "atr_pips": round(atr_pips, 4),
            "cost_pips": round(cost, 4),
            "pip_value_per_lot": round(pv, 4),
            "required_margin": round(required_margin, 4),
            "open_positions": positions_count,
            "open_volume": round(open_volume, 4),
            "paths": paths,
            "seed": seed,
        },
    )
