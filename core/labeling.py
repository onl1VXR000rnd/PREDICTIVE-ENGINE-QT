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
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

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


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_signal_outcome(
    signal: Mapping[str, Any],
    bars: Sequence[Any],
    *,
    pip_size: float,
    tf_seconds: int,
    now: datetime | None = None,
    default_k_tp: float = 1.5,
    default_k_sl: float = 1.0,
) -> dict[str, Any]:
    """Observasi hasil sinyal dari bar closed setelah as_of_bar_close_utc.

    outcome: "hit" (TP lebih dulu), "miss" (SL lebih dulu), "timeout" (habis
    horizon tanpa barrier), "pending" (belum selesai), atau "none" untuk sinyal
    tanpa arah / tanpa data. TP/SL memakai blok `risk` sinyal bila ada; bila
    tidak, diturunkan dari ATR14 bar entry (k_tp/k_sl default).
    """

    direction = str(signal.get("direction") or "UNCERTAIN")
    if direction not in ("UP", "DOWN") or pip_size <= 0 or tf_seconds <= 0 or not bars:
        return {"outcome": "none", "outcome_detail": None}
    bar_close = _parse_iso(signal.get("as_of_bar_close_utc"))
    expires_at = _parse_iso(signal.get("expires_at_utc"))
    if bar_close is None:
        return {"outcome": "none", "outcome_detail": None}

    ordered = sorted(bars, key=lambda b: b.open_time_utc)
    entry_index = -1
    for idx, bar in enumerate(ordered):
        close_time = bar.open_time_utc + _td(tf_seconds)
        if abs((close_time - bar_close).total_seconds()) <= 1.0:
            entry_index = idx
            break
        if close_time < bar_close:
            entry_index = idx
    if entry_index < 0 or entry_index >= len(ordered):
        return {"outcome": "none", "outcome_detail": None}
    if abs(((ordered[entry_index].open_time_utc + _td(tf_seconds)) - bar_close).total_seconds()) > tf_seconds:
        return {"outcome": "none", "outcome_detail": None}
    entry_bar = ordered[entry_index]
    entry = float(entry_bar.close)

    risk = signal.get("risk") if isinstance(signal.get("risk"), Mapping) else {}
    tp_pips = risk.get("take_profit_pips") if risk else None
    sl_pips = risk.get("stop_distance_pips") if risk else None
    if tp_pips is not None and sl_pips is not None and float(tp_pips) > 0 and float(sl_pips) > 0:
        tp_distance = float(tp_pips) * pip_size
        sl_distance = float(sl_pips) * pip_size
    else:
        prefix = ordered[: entry_index + 1]
        atr_values = atr_series(
            [float(b.high) for b in prefix],
            [float(b.low) for b in prefix],
            [float(b.close) for b in prefix],
            14,
        )
        atr = atr_values[-1] if atr_values else None
        if atr is None or float(atr) <= 0:
            return {"outcome": "none", "outcome_detail": None}
        tp_distance = float(default_k_tp) * float(atr)
        sl_distance = float(default_k_sl) * float(atr)

    future = [
        b
        for b in ordered[entry_index + 1 :]
        if now is None or (b.open_time_utc + _td(tf_seconds)) <= now
    ]
    if not future:
        if now is not None and expires_at is not None and now >= expires_at:
            return {"outcome": "timeout", "outcome_detail": {"pips": None, "exit_reason": "timeout"}}
        return {"outcome": "pending", "outcome_detail": None}

    horizon = len(future)
    if expires_at is not None:
        allowed = [
            b
            for b in future
            if (b.open_time_utc + _td(tf_seconds)) <= expires_at + _td(1)
        ]
        horizon = max(1, len(allowed))
    highs = [float(b.high) for b in ordered[: entry_index + 1 + horizon]]
    lows = [float(b.low) for b in ordered[: entry_index + 1 + horizon]]
    closes = [float(b.close) for b in ordered[: entry_index + 1 + horizon]]
    outcome = resolve_trade(
        entry_price=entry,
        direction=1 if direction == "UP" else -1,
        highs=highs,
        lows=lows,
        closes=closes,
        start_index=entry_index,
        tp_distance=tp_distance,
        sl_distance=sl_distance,
        max_horizon_bars=horizon,
        pip_size=pip_size,
    )
    if outcome is None:
        return {"outcome": "pending", "outcome_detail": None}
    last_scanned = ordered[entry_index + horizon]
    reached_expiry = (last_scanned.open_time_utc + _td(tf_seconds)) >= (expires_at or bar_close + _td(tf_seconds * horizon)) - _td(1)
    if outcome.result == "tp":
        status = "hit"
    elif outcome.result == "sl":
        status = "miss"
    else:
        status = "timeout" if reached_expiry else "pending"
    return {
        "outcome": status,
        "outcome_detail": {
            "pips": round(float(outcome.trade_pips), 2),
            "exit_reason": outcome.result,
            "held_bars": int(outcome.holding_bars),
            "entry_price": round(entry, 5),
            "exit_price": round(float(outcome.exit_price), 5),
        },
    }


def _td(seconds: int):
    from datetime import timedelta

    return timedelta(seconds=int(seconds))
