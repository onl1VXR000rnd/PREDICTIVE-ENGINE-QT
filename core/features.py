"""Causal feature builder v1 (Phase 3 L2, price-derived core).

Every feature at index t is computed from bars with index <= t only; nothing
reads future bars. L1 snapshot features (GARCH sigma, HMM probabilities) are
attached for the latest bar when a market-state document is supplied.
EA-reported indicators and account data are deliberately excluded (blueprint 8.3).
"""

from __future__ import annotations

import math
from datetime import timedelta, timezone
from typing import Any, Sequence

FEATURES_VERSION = "1.0.0"

FEATURE_NAMES: tuple[str, ...] = (
    "log_return_1",
    "log_return_2",
    "log_return_4",
    "log_return_8",
    "log_return_16",
    "log_return_96",
    "realized_vol_20",
    "realized_vol_50",
    "realized_vol_200",
    "ema_fast_dist_atr",
    "ema_slow_dist_atr",
    "ema_trend_dist_atr",
    "rsi_14",
    "macd_hist",
    "bb_percent_b",
    "bb_bandwidth",
    "adx_14",
    "atr_ratio",
    "session_sin",
    "session_cos",
    "minutes_to_london_open",
    "minutes_to_london_close",
    "minutes_to_ny_open",
    "minutes_to_ny_close",
    "relative_spread",
    "kalman_slope_pips_per_bar",
    "kalman_z_score",
    "ewma_sigma_pips",
    "garch_sigma_pips",
    "hmm_prob_calm",
    "hmm_prob_active",
    "hmm_prob_stress",
)

_EPS = 1e-12

# Session anchors in UTC minutes of day: London 08:00-16:30, New York 13:30-21:00.
_LONDON_OPEN = 8 * 60
_LONDON_CLOSE = 16 * 60 + 30
_NY_OPEN = 13 * 60 + 30
_NY_CLOSE = 21 * 60


def ema_values(values: Sequence[float], period: int) -> list[float | None]:
    """Causal EMA seeded with the first value; None before `period - 1` samples."""

    n = len(values)
    out: list[float | None] = [None] * n
    period = int(period)
    if period < 1 or n == 0:
        return out
    alpha = 2.0 / (period + 1.0)
    ema = float(values[0])
    for i, raw in enumerate(values):
        value = float(raw)
        if i > 0:
            ema = alpha * value + (1.0 - alpha) * ema
        if i >= period - 1:
            out[i] = ema
    return out


def _rsi_series(closes: Sequence[float], period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = float(closes[i]) - float(closes[i - 1])
        gains += max(delta, 0.0)
        losses += max(-delta, 0.0)
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss <= _EPS else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        delta = float(closes[i]) - float(closes[i - 1])
        avg_gain = (avg_gain * (period - 1) + max(delta, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-delta, 0.0)) / period
        out[i] = 100.0 if avg_loss <= _EPS else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def _macd_hist_series(closes: Sequence[float]) -> list[float | None]:
    fast = ema_values(closes, 12)
    slow = ema_values(closes, 26)
    macd: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if fast[i] is not None and slow[i] is not None:
            macd[i] = fast[i] - slow[i]
    signal: list[float | None] = [None] * len(closes)
    alpha = 2.0 / (9.0 + 1.0)
    ema_sig: float | None = None
    seen = 0
    for i, value in enumerate(macd):
        if value is None:
            continue
        seen += 1
        ema_sig = value if ema_sig is None else alpha * value + (1.0 - alpha) * ema_sig
        if seen >= 9 and ema_sig is not None:
            signal[i] = ema_sig
    return [
        (macd[i] - signal[i]) if macd[i] is not None and signal[i] is not None else None
        for i in range(len(closes))
    ]


def _bollinger_series(
    closes: Sequence[float], period: int = 20, mult: float = 2.0
) -> tuple[list[float | None], list[float | None]]:
    n = len(closes)
    percent_b: list[float | None] = [None] * n
    bandwidth: list[float | None] = [None] * n
    for i in range(period - 1, n):
        window = [float(v) for v in closes[i - period + 1 : i + 1]]
        mean = sum(window) / period
        variance = sum((v - mean) ** 2 for v in window) / period
        std = math.sqrt(max(variance, 0.0))
        upper = mean + mult * std
        lower = mean - mult * std
        width = upper - lower
        close = float(closes[i])
        percent_b[i] = 0.5 if width <= _EPS else (close - lower) / width
        bandwidth[i] = 0.0 if mean <= _EPS else width / mean
    return percent_b, bandwidth


def _adx_series(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period * 2 + 1:
        return out
    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        high = float(highs[i])
        low = float(lows[i])
        prev_high = float(highs[i - 1])
        prev_low = float(lows[i - 1])
        prev_close = float(closes[i - 1])
        tr[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm[i] = up_move if up_move > down_move and up_move > 0 else 0.0
        minus_dm[i] = down_move if down_move > up_move and down_move > 0 else 0.0

    def wilder(values: Sequence[float]) -> list[float]:
        smooth = [0.0] * n
        total = sum(values[1 : period + 1])
        smooth[period] = total
        for i in range(period + 1, n):
            smooth[i] = smooth[i - 1] - smooth[i - 1] / period + values[i]
        return smooth

    atr_s = wilder(tr)
    plus_s = wilder(plus_dm)
    minus_s = wilder(minus_dm)
    dx: list[float | None] = [None] * n
    for i in range(period, n):
        if atr_s[i] <= _EPS:
            continue
        plus_di = 100.0 * plus_s[i] / atr_s[i]
        minus_di = 100.0 * minus_s[i] / atr_s[i]
        denom = plus_di + minus_di
        dx[i] = 0.0 if denom <= _EPS else 100.0 * abs(plus_di - minus_di) / denom
    first = 2 * period
    valid = [v for v in dx[period : first + 1] if v is not None]
    if len(valid) < period:
        return out
    adx = sum(valid[:period]) / period
    out[first] = adx
    for i in range(first + 1, n):
        if dx[i] is not None:
            adx = (adx * (period - 1) + dx[i]) / period
            out[i] = adx
    return out


def _minutes_to(now_minute: int, target_minute: int) -> int:
    return (target_minute - now_minute) % 1440


def _realized_vol(log_returns: Sequence[float], index: int, window: int) -> float | None:
    if index < window:
        return None
    window_values = log_returns[index - window + 1 : index + 1]
    if len(window_values) != window:
        return None
    mean = sum(window_values) / window
    variance = sum((v - mean) ** 2 for v in window_values) / window
    return math.sqrt(max(variance, 0.0))


def build_price_features(
    bars: Sequence[Any],
    *,
    pip_size: float,
    timeframe_minutes: int = 15,
    atr_14: Sequence[float | None] | None = None,
    atr_50: Sequence[float | None] | None = None,
    kalman_z: Sequence[float] | None = None,
    kalman_slope: Sequence[float] | None = None,
    ewma_sigma_pips: Sequence[float] | None = None,
    params: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build one feature dict per bar (index aligned with `bars`, causal)."""

    from core.labeling import atr_series

    cfg = dict(params or {})
    ema_fast_p = int(cfg.get("ema_fast", 20))
    ema_slow_p = int(cfg.get("ema_slow", 50))
    ema_trend_p = int(cfg.get("ema_trend", 200))

    closes = [float(b.close) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    spreads = [getattr(b, "spread_points", 0) or 0 for b in bars]
    n = len(closes)
    if n == 0:
        return []

    log_returns = [0.0] * n
    for i in range(1, n):
        if closes[i - 1] > 0 and closes[i] > 0:
            log_returns[i] = math.log(closes[i] / closes[i - 1])

    ema_fast = ema_values(closes, ema_fast_p)
    ema_slow = ema_values(closes, ema_slow_p)
    ema_trend = ema_values(closes, ema_trend_p)
    rsi = _rsi_series(closes, 14)
    macd_hist = _macd_hist_series(closes)
    percent_b, bandwidth = _bollinger_series(closes, 20, 2.0)
    adx = _adx_series(highs, lows, closes, 14)
    atr14 = list(atr_14) if atr_14 is not None else atr_series(highs, lows, closes, 14)
    atr50 = list(atr_50) if atr_50 is not None else atr_series(highs, lows, closes, 50)

    features: list[dict[str, Any]] = []
    for i in range(n):
        atr = atr14[i]
        row: dict[str, Any] = {name: None for name in FEATURE_NAMES}
        for horizon in (1, 2, 4, 8, 16, 96):
            if i >= horizon and all(closes[k] > 0 for k in range(i - horizon, i + 1)):
                row[f"log_return_{horizon}"] = math.log(closes[i] / closes[i - horizon])
        for window in (20, 50, 200):
            row[f"realized_vol_{window}"] = _realized_vol(log_returns, i, window)
        if atr is not None and atr > _EPS:
            for label, series in (
                ("ema_fast_dist_atr", ema_fast),
                ("ema_slow_dist_atr", ema_slow),
                ("ema_trend_dist_atr", ema_trend),
            ):
                if series[i] is not None:
                    row[label] = (closes[i] - float(series[i])) / atr
        row["rsi_14"] = rsi[i]
        row["macd_hist"] = macd_hist[i]
        row["bb_percent_b"] = percent_b[i]
        row["bb_bandwidth"] = bandwidth[i]
        row["adx_14"] = adx[i]
        if atr is not None and atr50[i] is not None and float(atr50[i]) > _EPS:
            row["atr_ratio"] = float(atr) / float(atr50[i])
        close_dt = bars[i].open_time_utc + timedelta(minutes=timeframe_minutes)
        close_utc = close_dt.astimezone(timezone.utc)
        minute_of_day = close_utc.hour * 60 + close_utc.minute
        angle = 2.0 * math.pi * (minute_of_day / 1440.0)
        row["session_sin"] = math.sin(angle)
        row["session_cos"] = math.cos(angle)
        row["minutes_to_london_open"] = _minutes_to(minute_of_day, _LONDON_OPEN)
        row["minutes_to_london_close"] = _minutes_to(minute_of_day, _LONDON_CLOSE)
        row["minutes_to_ny_open"] = _minutes_to(minute_of_day, _NY_OPEN)
        row["minutes_to_ny_close"] = _minutes_to(minute_of_day, _NY_CLOSE)
        if pip_size > 0 and closes[i] > 0:
            row["relative_spread"] = float(spreads[i]) * (pip_size / 10.0) / closes[i] if spreads[i] else 0.0
        if kalman_slope is not None and i < len(kalman_slope):
            row["kalman_slope_pips_per_bar"] = float(kalman_slope[i])
        if kalman_z is not None and i < len(kalman_z):
            row["kalman_z_score"] = float(kalman_z[i])
        if ewma_sigma_pips is not None and i < len(ewma_sigma_pips):
            row["ewma_sigma_pips"] = float(ewma_sigma_pips[i])
        features.append(row)
    return features


def attach_l1_snapshot(features: dict[str, Any], market_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Attach latest GARCH/HMM snapshot values to a feature row (in place, returned)."""

    if not market_doc:
        return features
    vol = market_doc.get("volatility") or {}
    sigma = vol.get("forecast_sigma_pips")
    if sigma is not None:
        features["garch_sigma_pips"] = float(sigma)
    regime = market_doc.get("regime") or {}
    for key in ("calm", "active", "stress"):
        value = regime.get(key)
        if value is not None:
            features[f"hmm_prob_{key}"] = float(value)
    return features
