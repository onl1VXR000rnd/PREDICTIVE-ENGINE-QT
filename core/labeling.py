"""Triple-barrier labeling, cost model, and trade outcome resolution (Phase 3, L2).

A label is attached to the close of bar i and only looks at bars j > i:
- upper barrier = close[i] + k_tp * ATR[i]
- lower barrier = close[i] - k_sl * ATR[i]
- ATR[i] is known at the close of bar i (causal).
If both barriers are touched inside the same bar, the stop-loss is assumed to hit
first (conservative). Labels: +1 upper barrier, -1 lower barrier, 0 timeout.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

_EPS = 1e-12


@dataclass(frozen=True)
class CostModel:
    spread_pips: float = 0.0
    commission_pips: float = 0.0
    swap_pips_per_bar: float = 0.0
    commission_known: bool = True

    def total_pips(self, holding_bars: int = 0) -> float:
        return max(
            0.0,
            float(self.spread_pips)
            + float(self.commission_pips)
            + max(0, int(holding_bars)) * float(self.swap_pips_per_bar),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "spread_pips": round(float(self.spread_pips), 4),
            "commission_pips": round(float(self.commission_pips), 4),
            "swap_pips_per_bar": round(float(self.swap_pips_per_bar), 4),
            "commission_known": bool(self.commission_known),
        }


@dataclass(frozen=True)
class LabelConfig:
    k_tp: float = 1.5
    k_sl: float = 1.0
    barrier_atr: int = 14
    max_horizon_bars: int = 4


@dataclass(frozen=True)
class LabelResult:
    label: int  # +1 upper barrier, -1 lower barrier, 0 vertical (timeout)
    exit_index: int
    exit_reason: str  # "tp" | "sl" | "timeout"
    holding_bars: int
    exit_price: float
    tp_distance: float
    sl_distance: float


@dataclass(frozen=True)
class TradeOutcome:
    result: str  # "tp" | "sl" | "timeout"
    label: int  # +1 upper barrier touched, -1 lower barrier touched, 0 timeout
    exit_index: int
    exit_price: float
    holding_bars: int
    tp_pips: float
    sl_pips: float
    trade_pips: float
    r_multiple: float


def atr_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int,
) -> list[float | None]:
    """Wilder ATR; value at index i uses bars 0..i only (causal)."""

    n = len(closes)
    out: list[float | None] = [None] * n
    period = int(period)
    if period < 1 or n < period + 1:
        return out
    tr = [0.0] * n
    tr[0] = max(float(highs[0]) - float(lows[0]), 0.0)
    for i in range(1, n):
        high = float(highs[i])
        low = float(lows[i])
        prev_close = float(closes[i - 1])
        tr[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
    atr = sum(tr[1 : period + 1]) / period
    out[period] = max(atr, _EPS)
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = max(atr, _EPS)
    return out


def _barrier_scan(
    entry_price: float,
    upper: float,
    lower: float,
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    start_index: int,
    max_horizon_bars: int,
) -> tuple[int, int, str, float, int] | None:
    n = len(closes)
    if start_index < 0 or start_index >= n - 1 or max_horizon_bars < 1:
        return None
    last = min(start_index + int(max_horizon_bars), n - 1)
    for j in range(start_index + 1, last + 1):
        hit_upper = float(highs[j]) >= upper
        hit_lower = float(lows[j]) <= lower
        if hit_upper and hit_lower:
            return (-1, j, "sl", lower, j - start_index)
        if hit_lower:
            return (-1, j, "sl", lower, j - start_index)
        if hit_upper:
            return (1, j, "tp", upper, j - start_index)
    return (0, last, "timeout", float(closes[last]), last - start_index)


def label_at(
    index: int,
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    pip_size: float,
    *,
    atr: float | None,
    config: LabelConfig,
) -> LabelResult | None:
    if atr is None or atr <= 0 or pip_size <= 0:
        return None
    entry = float(closes[index])
    tp_distance = float(config.k_tp) * float(atr)
    sl_distance = float(config.k_sl) * float(atr)
    scan = _barrier_scan(
        entry,
        entry + tp_distance,
        entry - sl_distance,
        highs,
        lows,
        closes,
        index,
        int(config.max_horizon_bars),
    )
    if scan is None:
        return None
    label, exit_index, reason, exit_price, holding = scan
    return LabelResult(
        label=label,
        exit_index=exit_index,
        exit_reason=reason,
        holding_bars=holding,
        exit_price=float(exit_price),
        tp_distance=tp_distance,
        sl_distance=sl_distance,
    )


def label_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    pip_size: float,
    config: LabelConfig,
    *,
    atrs: Sequence[float | None] | None = None,
) -> list[LabelResult | None]:
    """Triple-barrier labels for every bar; None when ATR or future bars are missing."""

    atr_values = list(atrs) if atrs is not None else atr_series(highs, lows, closes, config.barrier_atr)
    return [
        label_at(i, highs, lows, closes, pip_size, atr=atr_values[i], config=config)
        for i in range(len(closes))
    ]


def resolve_trade(
    *,
    entry_price: float,
    direction: int,
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    start_index: int,
    tp_distance: float,
    sl_distance: float,
    max_horizon_bars: int,
    pip_size: float,
) -> TradeOutcome | None:
    """Resolve a directional trade (direction +1 long, -1 short) with TP/SL barriers."""

    if direction not in (1, -1) or pip_size <= 0:
        return None
    entry = float(entry_price)
    if direction > 0:
        upper = entry + float(tp_distance)
        lower = entry - float(sl_distance)
    else:
        upper = entry + float(sl_distance)
        lower = entry - float(tp_distance)
    scan = _barrier_scan(entry, upper, lower, highs, lows, closes, start_index, max_horizon_bars)
    if scan is None:
        return None
    label, exit_index, _reason, exit_price, holding = scan
    tp_pips = float(tp_distance) / pip_size
    sl_pips = float(sl_distance) / pip_size
    if label > 0:
        exit_price = upper
    elif label < 0:
        exit_price = lower
    else:
        exit_price = float(closes[exit_index])
    hit_tp = (direction > 0 and label > 0) or (direction < 0 and label < 0)
    hit_sl = (direction > 0 and label < 0) or (direction < 0 and label > 0)
    result = "tp" if hit_tp else "sl" if hit_sl else "timeout"
    trade_pips = (exit_price - entry) * direction / pip_size
    r_multiple = trade_pips / sl_pips if sl_pips > _EPS else 0.0
    return TradeOutcome(
        result=result,
        label=label,
        exit_index=exit_index,
        exit_price=float(exit_price),
        holding_bars=holding,
        tp_pips=tp_pips,
        sl_pips=sl_pips,
        trade_pips=trade_pips,
        r_multiple=r_multiple,
    )
