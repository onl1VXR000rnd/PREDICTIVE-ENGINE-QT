"""Walk-forward backtest, release gate and evaluation reports (Phase 3, L2).

Protocol (blueprint section 9):
- development segment = first `dev_fraction` of bars, frozen holdout = the rest
- expanding walk-forward folds inside the development segment; between a train
  block and the following test block there are `purge_bars` (= label horizon)
  plus `embargo_bars` bars without labels, so no training label can overlap a
  test bar and no test bar touches the next training window
- baseline probabilities come from historical frequencies of the training fold;
  when the template enables ML (Phase 4), a meta-label pipeline is trained per
  fold on purged training rows, calibrated on a tail of the training rows, and
  mapped back to the three-class distribution; feature groups are ablated
  out-of-sample and the ML variant is compared fairly against the baseline
- release gate criteria: >= 30 OOS trades, PF >= 1.15, daily Sharpe >= 0.5,
  max DD <= 10% at 0.5% risk/trade, win rate >= base rate, positive average
  trade after costs, holdout PF >= 1.10 and Sharpe > 0
- the holdout is evaluated once and cached by template + protocol key
"""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from core.bar_store import BarStore
from core.broker_profile import BrokerProfileStore
from core.config import (
    BacktestSettings,
    ConfigStore,
    StrategyTemplate,
    atomic_write_text,
)
from core.contracts import format_utc, tf_minutes
from core.features import FEATURES_VERSION, FEATURE_NAMES, build_price_features, ema_values, _rsi_series
from core.labeling import (
    CostModel,
    LabelConfig,
    LabelResult,
    atr_series,
    label_series,
    resolve_trade,
)
from core.market_state import KalmanTrend
from core.ml_eval import (
    ablation_groups,
    base_feature_names,
    evaluate_ml_folds,
    final_pipeline,
    predict_segment_probs,
    probability_summary,
)
from core.features import feature_group_of
from core.models import (
    MODEL_VERSION,
    MetaPipeline,
    ModelRegistry,
    artifact_path,
    save_artifact,
    top_feature_reasons,
)

EVALUATION_SCHEMA_VERSION = "1.1.0"
SUPPORTED_BASELINES = ("trend_follow", "vol_regime_only", "mean_reversion", "breakout")
_CLASS_OF_LABEL = {1: 0, -1: 1, 0: 2}
_EPS = 1e-12


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _r(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, digits)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _std(values: Sequence[float], sample: bool = True) -> float:
    n = len(values)
    if n < (2 if sample else 1):
        return 0.0
    mu = _mean(values)
    denom = (n - 1) if sample else n
    return math.sqrt(max(sum((v - mu) ** 2 for v in values) / denom, 0.0))


# ------------------------------------------------------------------ baselines
def baseline_directions(
    template: StrategyTemplate,
    bars: Sequence[Any],
    market_cfg: Any,
    *,
    pip_size: float,
) -> list[str]:
    """Deterministic baseline candidate per bar: "UP" | "DOWN" | "NONE" (causal)."""

    n = len(bars)
    if n == 0:
        return []
    if template.baseline.type == "mean_reversion":
        return _mean_reversion_directions(template, bars)
    if template.baseline.type == "breakout":
        return _breakout_directions(template, bars)
    if template.baseline.type != "trend_follow":
        return ["NONE"] * n
    params = dict(template.baseline.params)
    ema_fast_p = int(params.get("ema_fast", 20))
    ema_slow_p = int(params.get("ema_slow", 50))
    ema_trend_p = int(params.get("ema_trend", 200))
    use_kalman = bool(params.get("use_kalman", True))
    atr_min_ratio = float(params.get("atr_min_ratio", 0.6))

    closes = [float(b.close) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    ema_fast = ema_values(closes, ema_fast_p)
    ema_slow = ema_values(closes, ema_slow_p)
    ema_trend = ema_values(closes, ema_trend_p)
    atr14 = atr_series(highs, lows, closes, 14)
    atr50 = atr_series(highs, lows, closes, 50)
    kalman_z: list[float] | None = None
    if use_kalman and pip_size > 0:
        try:
            kalman = KalmanTrend(
                q_level=float(market_cfg.kalman_q_level),
                q_slope=float(market_cfg.kalman_q_slope),
                r_obs=float(market_cfg.kalman_r_obs),
                z_threshold=float(market_cfg.kalman_z_threshold),
            )
            kalman_z = [float(v) for v in kalman.run(np.asarray(closes, dtype=float), pip_size)["z_series"]]
        except Exception:
            kalman_z = None

    out: list[str] = ["NONE"] * n
    for i in range(n):
        if ema_fast[i] is None or ema_slow[i] is None or ema_trend[i] is None:
            continue
        if atr14[i] is None or atr50[i] is None or atr14[i] <= _EPS or atr50[i] <= _EPS:
            continue
        if float(atr14[i]) / float(atr50[i]) < atr_min_ratio:
            continue
        close = closes[i]
        z = kalman_z[i] if kalman_z is not None and i < len(kalman_z) else 0.0
        if ema_fast[i] > ema_slow[i] and close > ema_trend[i] and (not use_kalman or z > 0.0):
            out[i] = "UP"
        elif ema_fast[i] < ema_slow[i] and close < ema_trend[i] and (not use_kalman or z < 0.0):
            out[i] = "DOWN"
    return out


def _mean_reversion_directions(template: StrategyTemplate, bars: Sequence[Any]) -> list[str]:
    """RSI ekstrem + penutupan di luar Bollinger, hanya saat volatilitas tenang (ATR14/ATR50)."""

    params = dict(template.baseline.params)
    rsi_period = int(params.get("rsi_period", 14))
    oversold = float(params.get("rsi_oversold", 30.0))
    overbought = float(params.get("rsi_overbought", 70.0))
    bb_period = int(params.get("bb_period", 20))
    bb_k = float(params.get("bb_k", 2.0))
    calm_max = float(params.get("calm_atr_max_ratio", 1.0))

    n = len(bars)
    closes = [float(b.close) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    rsi = _rsi_series(closes, rsi_period)
    atr14 = atr_series(highs, lows, closes, 14)
    atr50 = atr_series(highs, lows, closes, 50)

    out: list[str] = ["NONE"] * n
    for i in range(bb_period, n):
        if rsi[i] is None or atr14[i] is None or atr50[i] is None:
            continue
        if float(atr14[i]) <= _EPS or float(atr50[i]) <= _EPS:
            continue
        if float(atr14[i]) / float(atr50[i]) > calm_max:
            continue
        window = closes[i - bb_period + 1 : i + 1]
        mean = _mean(window)
        std = _std(window)
        if std <= _EPS:
            continue
        upper = mean + bb_k * std
        lower = mean - bb_k * std
        r = float(rsi[i])
        close = closes[i]
        if r <= oversold and close <= lower:
            out[i] = "UP"
        elif r >= overbought and close >= upper:
            out[i] = "DOWN"
    return out


def _breakout_directions(template: StrategyTemplate, bars: Sequence[Any]) -> list[str]:
    """Tembus channel Donchian periode N dengan ekspansi volatilitas ATR14/ATR50."""

    params = dict(template.baseline.params)
    period = int(params.get("channel_period", 20))
    expansion_min = float(params.get("atr_expansion_min", 1.0))

    n = len(bars)
    closes = [float(b.close) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    atr14 = atr_series(highs, lows, closes, 14)
    atr50 = atr_series(highs, lows, closes, 50)

    out: list[str] = ["NONE"] * n
    for i in range(period, n):
        if atr14[i] is None or atr50[i] is None:
            continue
        if float(atr14[i]) <= _EPS or float(atr50[i]) <= _EPS:
            continue
        if float(atr14[i]) / float(atr50[i]) < expansion_min:
            continue
        prior_high = max(highs[i - period : i])
        prior_low = min(lows[i - period : i])
        close = closes[i]
        if close > prior_high:
            out[i] = "UP"
        elif close < prior_low:
            out[i] = "DOWN"
    return out


# ------------------------------------------------------------- walk-forward
@dataclass(frozen=True)
class Fold:
    index: int
    train_start: int
    train_end: int
    test_start: int
    test_end: int
    purge_bars: int
    embargo_bars: int


def make_walk_forward_folds(
    n_bars: int,
    *,
    dev_fraction: float,
    n_folds: int,
    min_train_bars: int,
    purge_bars: int,
    embargo_bars: int,
    min_test_bars: int = 10,
) -> tuple[list[Fold], int]:
    """Expanding-window folds over the development segment with purge + embargo."""

    dev_end = int(n_bars * float(dev_fraction))
    gap = int(purge_bars) + int(embargo_bars)
    folds: list[Fold] = []
    train_end = int(min_train_bars)
    remaining = dev_end - train_end - int(n_folds) * gap
    if remaining < int(n_folds) * int(min_test_bars):
        return folds, dev_end
    test_len = remaining // int(n_folds)
    for k in range(int(n_folds)):
        test_start = train_end + gap
        test_end = test_start + test_len
        if test_end > dev_end or test_len < min_test_bars:
            break
        folds.append(
            Fold(
                index=k,
                train_start=0,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
                purge_bars=int(purge_bars),
                embargo_bars=int(embargo_bars),
            )
        )
        train_end = test_end
    return folds, dev_end


def _base_rates(
    labels: Sequence[LabelResult | None],
    start: int,
    end: int,
    *,
    exit_before: int | None = None,
) -> list[float]:
    counts = [0, 0, 0]
    for i in range(max(0, start), min(len(labels), end)):
        lab = labels[i]
        if lab is None:
            continue
        if exit_before is not None and lab.exit_index >= exit_before:
            continue
        counts[_CLASS_OF_LABEL[lab.label]] += 1
    total = sum(counts)
    if total == 0:
        return [1.0 / 3.0] * 3
    return [(c + 0.5) / (total + 1.5) for c in counts]


def _conditional_rates(
    labels: Sequence[LabelResult | None],
    candidates: Sequence[str],
    start: int,
    end: int,
    base: Sequence[float],
    *,
    exit_before: int | None = None,
    prior: float = 3.0,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for direction in ("UP", "DOWN"):
        counts = [0, 0, 0]
        n = 0
        for i in range(max(0, start), min(len(labels), end)):
            if candidates[i] != direction:
                continue
            lab = labels[i]
            if lab is None:
                continue
            if exit_before is not None and lab.exit_index >= exit_before:
                continue
            counts[_CLASS_OF_LABEL[lab.label]] += 1
            n += 1
        probs = [(counts[k] + prior * float(base[k])) / (n + prior) for k in range(3)]
        total = sum(probs)
        out[direction] = [p / total for p in probs]
        out[f"{direction}_n"] = n
    return out


def _prob_for(candidate: str, base: Sequence[float], cond: dict[str, Any]) -> list[float]:
    raw = cond.get(candidate) if candidate in ("UP", "DOWN") else None
    probs = list(raw) if raw is not None else list(base)
    total = sum(probs) or 1.0
    return [p / total for p in probs]


def _evaluate_segment(
    *,
    labels: Sequence[LabelResult | None],
    candidates: Sequence[str],
    bars: Sequence[Any],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    pip_size: float,
    start: int,
    end: int,
    base: Sequence[float],
    cond: dict[str, Any],
    cost: CostModel,
    risk_frac: float,
    horizon_bars: int,
    fold_tag: int | str,
    prob_by_index: Mapping[int, list[float]] | None = None,
    min_prob: float = 0.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    samples: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    n_tested = 0
    busy_until = -1
    for i in range(max(0, start), min(end, len(bars))):
        lab = labels[i]
        if lab is None:
            continue
        n_tested += 1
        candidate = candidates[i]
        probs = prob_by_index.get(i) if prob_by_index else None
        if probs is None:
            probs = _prob_for(candidate, base, cond)
        y = _CLASS_OF_LABEL[lab.label]
        samples.append({"p": probs, "base": list(base), "y": y})
        if candidate not in ("UP", "DOWN") or i <= busy_until:
            continue
        if min_prob > 0.0:
            p_fav = float(probs[0]) if candidate == "UP" else float(probs[1])
            if p_fav < min_prob - 1e-12:
                continue
        direction = 1 if candidate == "UP" else -1
        outcome = resolve_trade(
            entry_price=closes[i],
            direction=direction,
            highs=highs,
            lows=lows,
            closes=closes,
            start_index=i,
            tp_distance=lab.tp_distance,
            sl_distance=lab.sl_distance,
            max_horizon_bars=int(horizon_bars),
            pip_size=pip_size,
        )
        if outcome is None:
            continue
        busy_until = outcome.exit_index
        cost_pips = cost.total_pips(outcome.holding_bars)
        net_pips = outcome.trade_pips - cost_pips
        r_multiple = net_pips / outcome.sl_pips if outcome.sl_pips > _EPS else 0.0
        p_fav = probs[0] if direction > 0 else probs[1]
        trades.append(
            {
                "fold": fold_tag,
                "bar_index": i,
                "direction": candidate,
                "entry_utc": format_utc(bars[i].open_time_utc),
                "entry_price": _r(closes[i], 6),
                "exit_utc": format_utc(bars[outcome.exit_index].open_time_utc),
                "exit_price": _r(outcome.exit_price, 6),
                "result": outcome.result,
                "holding_bars": int(outcome.holding_bars),
                "gross_pips": _r(outcome.trade_pips, 4),
                "cost_pips": _r(cost_pips, 4),
                "pips": _r(net_pips, 4),
                "r_multiple": _r(r_multiple, 4),
                "probability": _r(p_fav, 4),
                "risk_frac": float(risk_frac),
            }
        )
    return samples, trades, n_tested


# -------------------------------------------------------------------- metrics
def _prob_metrics(samples: Sequence[dict[str, Any]], n_bins: int) -> dict[str, Any]:
    if not samples:
        return {
            "n_samples": 0,
            "brier": None,
            "log_loss": None,
            "brier_base": None,
            "brier_skill_score": None,
            "ece": None,
            "reliability": [],
        }
    brier = 0.0
    brier_base = 0.0
    logloss = 0.0
    bins = [0] * max(1, int(n_bins))
    bin_conf = [0.0] * len(bins)
    bin_acc = [0.0] * len(bins)
    for s in samples:
        p = s["p"]
        base = s["base"]
        y = int(s["y"])
        onehot = [1.0 if k == y else 0.0 for k in range(3)]
        brier += sum((p[k] - onehot[k]) ** 2 for k in range(3))
        brier_base += sum((base[k] - onehot[k]) ** 2 for k in range(3))
        logloss += -math.log(max(float(p[y]), 1e-12))
        conf = max(p)
        pred = 0 if p[0] >= p[1] and p[0] >= p[2] else (1 if p[1] >= p[2] else 2)
        b = min(len(bins) - 1, max(0, int(conf * len(bins))))
        bins[b] += 1
        bin_conf[b] += conf
        bin_acc[b] += 1.0 if pred == y else 0.0
    n = len(samples)
    brier /= n
    brier_base /= n
    logloss /= n
    ece = 0.0
    reliability: list[dict[str, Any]] = []
    for b, count in enumerate(bins):
        lo = b / len(bins)
        hi = (b + 1) / len(bins)
        if count == 0:
            reliability.append({"lower": round(lo, 3), "upper": round(hi, 3), "count": 0, "mean_confidence": None, "accuracy": None})
            continue
        mean_conf = bin_conf[b] / count
        acc = bin_acc[b] / count
        ece += (count / n) * abs(acc - mean_conf)
        reliability.append(
            {
                "lower": round(lo, 3),
                "upper": round(hi, 3),
                "count": int(count),
                "mean_confidence": _r(mean_conf, 4),
                "accuracy": _r(acc, 4),
            }
        )
    return {
        "n_samples": int(n),
        "brier": _r(brier, 6),
        "log_loss": _r(logloss, 6),
        "brier_base": _r(brier_base, 6),
        "brier_skill_score": _r(1.0 - brier / brier_base, 6) if brier_base > _EPS else None,
        "ece": _r(ece, 6),
        "reliability": reliability,
    }


def _chain_equity(trades: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    equity = 1.0
    points = [{"t": trades[0]["entry_utc"] if trades else None, "equity": 1.0}]
    for trade in trades:
        risk_frac = float(trade.get("risk_frac", 0.0))
        equity *= 1.0 + risk_frac * float(trade.get("r_multiple") or 0.0)
        if equity < 0.01:
            equity = 0.01
        points.append({"t": trade["exit_utc"], "equity": _r(equity, 6)})
    return points


def _trade_metrics(
    trades: Sequence[dict[str, Any]],
    n_tested: int,
    *,
    n_bins: int = 10,
) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "n_trades": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "sharpe": 0.0,
            "sortino": 0.0,
            "max_drawdown_pct": 0.0,
            "avg_trade_pips": 0.0,
            "avg_r": 0.0,
            "exposure": 0.0,
            "gross_profit_pips": 0.0,
            "gross_loss_pips": 0.0,
        }
    pips = [float(t["pips"]) for t in trades]
    wins = [p for p in pips if p > 0]
    losses = [p for p in pips if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > _EPS:
        pf = gross_profit / gross_loss
    else:
        pf = 999.0 if gross_profit > _EPS else 0.0

    daily_factor: dict[str, float] = {}
    for t in trades:
        day = str(t["exit_utc"])[:10]
        factor = 1.0 + float(t.get("risk_frac", 0.0)) * float(t["r_multiple"] or 0.0)
        daily_factor[day] = daily_factor.get(day, 1.0) * max(0.0, factor)
    daily_returns: list[float] = []
    if daily_factor:
        days = sorted(daily_factor)
        start_day = datetime.strptime(days[0], "%Y-%m-%d").date()
        end_day = datetime.strptime(days[-1], "%Y-%m-%d").date()
        cursor = start_day
        guard = 0
        while cursor <= end_day and guard < 3650:
            key = cursor.isoformat()
            daily_returns.append(daily_factor.get(key, 1.0) - 1.0)
            cursor += timedelta(days=1)
            guard += 1
    mu = _mean(daily_returns)
    sd = _std(daily_returns, sample=True)
    sharpe = (mu / sd * math.sqrt(252.0)) if len(daily_returns) >= 2 and sd > _EPS else 0.0
    downside = math.sqrt(_mean([min(r, 0.0) ** 2 for r in daily_returns])) if daily_returns else 0.0
    sortino = (mu / downside * math.sqrt(252.0)) if downside > _EPS else 0.0

    equity = _chain_equity(trades)
    peak = 0.0
    max_dd = 0.0
    for point in equity:
        value = float(point["equity"] or 0.0)
        peak = max(peak, value)
        if peak > _EPS:
            max_dd = max(max_dd, (peak - value) / peak * 100.0)
    return {
        "n_trades": int(n),
        "win_rate": _r(len(wins) / n, 4),
        "profit_factor": _r(pf, 4),
        "sharpe": _r(sharpe, 4),
        "sortino": _r(sortino, 4),
        "max_drawdown_pct": _r(max_dd, 4),
        "avg_trade_pips": _r(_mean(pips), 4),
        "avg_r": _r(_mean([float(t["r_multiple"] or 0.0) for t in trades]), 4),
        "exposure": _r(n / n_tested if n_tested else 0.0, 4),
        "gross_profit_pips": _r(gross_profit, 4),
        "gross_loss_pips": _r(gross_loss, 4),
    }


def _compare(actual: float | None, comparator: str, threshold: float) -> bool:
    if actual is None:
        return False
    actual = float(actual)
    if comparator == ">=":
        return actual >= threshold
    if comparator == "<=":
        return actual <= threshold
    if comparator == ">":
        return actual > threshold
    if comparator == "<":
        return actual < threshold
    return False


def _short_hash(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _market_state_payload(market_cfg: Any) -> dict[str, Any]:
    if hasattr(market_cfg, "model_dump"):
        return dict(market_cfg.model_dump())
    return dict(market_cfg or {})


def evaluation_fingerprint(
    template: StrategyTemplate,
    backtest_cfg: BacktestSettings,
    market_cfg: Any,
    *,
    symbol: str,
    timeframe: str,
) -> str:
    return _short_hash(
        {
            "template": template.model_dump(),
            "backtest": backtest_cfg.model_dump(),
            "market_state": _market_state_payload(market_cfg),
            "symbol": symbol,
            "timeframe": timeframe,
        }
    )


def evaluation_settings_context(
    template: StrategyTemplate,
    backtest_cfg: BacktestSettings,
    market_cfg: Any,
    *,
    symbol: str,
    timeframe: str,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "template_id": template.id,
        "template_version": template.version,
        "template_hash": _short_hash(template.model_dump()),
        "backtest_hash": _short_hash(backtest_cfg.model_dump()),
        "market_state_hash": _short_hash(_market_state_payload(market_cfg)),
        "fingerprint": evaluation_fingerprint(
            template, backtest_cfg, market_cfg, symbol=symbol, timeframe=timeframe
        ),
    }


def evaluation_staleness(
    report: Any,
    template: StrategyTemplate | None,
    backtest_cfg: BacktestSettings,
    market_cfg: Any,
    *,
    symbol: str,
    timeframe: str,
) -> list[str]:
    """Daftar alasan report walk-forward tidak lagi cocok dengan setting aktif."""

    if not isinstance(report, dict):
        return []
    reasons: list[str] = []
    if report.get("symbol") != symbol:
        reasons.append(
            f"Symbol berubah sejak evaluasi: {report.get('symbol')} -> {symbol}. Jalankan ulang walk-forward."
        )
    if report.get("timeframe") != timeframe:
        reasons.append(
            f"Timeframe berubah sejak evaluasi: {report.get('timeframe')} -> {timeframe}. Jalankan ulang walk-forward."
        )
    if template is None:
        reasons.append("Template aktif tidak ditemukan atau tidak valid di config/templates.")
        return reasons
    if report.get("template_version") != template.version:
        reasons.append(
            f"Versi template berubah sejak evaluasi: {report.get('template_version')} -> {template.version}."
        )
    ctx = report.get("evaluation_settings")
    if isinstance(ctx, dict) and ctx.get("fingerprint"):
        current = evaluation_settings_context(
            template, backtest_cfg, market_cfg, symbol=symbol, timeframe=timeframe
        )
        if ctx.get("template_hash") != current["template_hash"]:
            reasons.append(f"Definisi template '{template.id}' berubah sejak evaluasi terakhir.")
        if ctx.get("backtest_hash") != current["backtest_hash"]:
            reasons.append("Parameter backtest berubah sejak evaluasi terakhir.")
        if ctx.get("market_state_hash") != current["market_state_hash"]:
            reasons.append("Parameter market state berubah sejak evaluasi terakhir.")
        if reasons and not any("Jalankan ulang" in reason for reason in reasons):
            reasons.append("Jalankan ulang walk-forward agar verdict berlaku untuk setting aktif.")
    else:
        reasons.append(
            "Report evaluasi belum memuat sidik jari setting; jalankan ulang walk-forward."
        )
    return reasons


def _criterion(
    cid: str,
    label: str,
    actual: float | int | None,
    comparator: str,
    threshold: float | int,
    scope: str,
    note: str | None = None,
) -> dict[str, Any]:
    passed = _compare(None if actual is None else float(actual), comparator, float(threshold))
    row: dict[str, Any] = {
        "id": cid,
        "label": label,
        "scope": scope,
        "actual": _r(None if actual is None else float(actual), 6),
        "comparator": comparator,
        "threshold": _r(float(threshold), 6),
        "passed": bool(passed),
    }
    if note:
        row["note"] = note
    return row


def _cell_metrics(samples: Sequence[dict[str, Any]], trades: Sequence[dict[str, Any]], n_tested: int, n_bins: int) -> dict[str, Any]:
    out = _prob_metrics(samples, n_bins)
    out.update(_trade_metrics(trades, n_tested, n_bins=n_bins))
    return out


def holdout_key(
    template: StrategyTemplate,
    bt_cfg: BacktestSettings,
    *,
    symbol: str,
    timeframe: str,
    pip_size: float,
) -> str:
    payload = {
        "template": template.model_dump(),
        "backtest": bt_cfg.model_dump(),
        "symbol": symbol,
        "timeframe": timeframe,
        "pip_size": round(float(pip_size), 8),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def data_hash(bars: Sequence[Any]) -> str:
    h = hashlib.sha256()
    for b in bars:
        h.update(b.open_time_utc.isoformat().encode("ascii"))
        h.update(f"{b.open:.6f},{b.high:.6f},{b.low:.6f},{b.close:.6f}".encode("ascii"))
    return h.hexdigest()[:16]


def run_walk_forward(
    *,
    bars: Sequence[Any],
    template: StrategyTemplate,
    backtest_cfg: BacktestSettings,
    market_cfg: Any,
    symbol: str,
    timeframe: str,
    pip_size: float,
    cost: CostModel,
    generated_utc: datetime | None = None,
    holdout_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the full walk-forward evaluation for one template and return the report."""

    now = (generated_utc or utc_now()).astimezone(timezone.utc)
    ordered = sorted(bars, key=lambda b: b.open_time_utc)
    n = len(ordered)
    hkey = holdout_key(template, backtest_cfg, symbol=symbol, timeframe=timeframe, pip_size=pip_size)
    label_cfg = LabelConfig(
        k_tp=float(template.labeling.k_tp),
        k_sl=float(template.labeling.k_sl),
        barrier_atr=int(template.labeling.barrier_atr),
        max_horizon_bars=int(template.horizon_bars),
    )
    warnings: list[str] = []
    if not cost.commission_known:
        warnings.append("Commission is unknown; treated as 0.0 pips. Set an override in the broker profile to include it.")
    if cost.swap_pips_per_bar == 0.0:
        warnings.append("Swap/financing cost is not modelled (swap_pips_per_bar = 0).")

    report: dict[str, Any] = {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "kind": "evaluation_walk_forward",
        "generated_utc": format_utc(now),
        "symbol": symbol,
        "timeframe": timeframe,
        "template_id": template.id,
        "template_version": template.version,
        "baseline_type": template.baseline.type,
        "horizon_bars": int(template.horizon_bars),
        "pip_size": _r(pip_size, 8),
        "features": {"version": FEATURES_VERSION, "count": len(FEATURE_NAMES), "names": list(FEATURE_NAMES)},
        "protocol": {
            "dev_fraction": float(backtest_cfg.dev_fraction),
            "folds": int(backtest_cfg.folds),
            "min_train_bars": int(backtest_cfg.min_train_bars),
            "purge_bars": int(template.horizon_bars),
            "embargo_bars": int(backtest_cfg.embargo_bars),
            "risk_per_trade_pct": float(backtest_cfg.risk_per_trade_pct),
            "cost_model": template.labeling.cost_model,
            "cost": cost.as_dict(),
            "holdout_key": hkey,
            "meta_label": (
                {
                    "enabled": True,
                    "model": template.ml.model,
                    "calibration": template.ml.calibration,
                    "min_train_bars": int(template.ml.min_train_bars),
                }
                if getattr(template, "ml", None) is not None and template.ml.enabled
                else None
            ),
        },
        "dataset": {
            "bars": int(n),
            "first_bar_utc": format_utc(ordered[0].open_time_utc) if n else None,
            "last_bar_utc": format_utc(ordered[-1].open_time_utc) if n else None,
            "data_hash": data_hash(ordered) if n else None,
            "dev_end_index": 0,
            "holdout_bars": 0,
        },
        "fold_plan": [],
        "folds": [],
        "overall": {},
        "holdout": {"evaluated": False, "reason": "not enough data", "metrics": None},
        "probabilities_for_live": {},
        "release_gate": {
            "verdict": "INSUFFICIENT_DATA",
            "criteria": [],
            "failed_criteria": [],
            "insufficient_reasons": [],
            "warnings": warnings,
        },
        "verdict": "INSUFFICIENT_DATA",
        "equity_curve": [],
        "evaluation_settings": evaluation_settings_context(
            template, backtest_cfg, market_cfg, symbol=symbol, timeframe=timeframe
        ),
    }
    min_bars_required = max(100, int(backtest_cfg.min_train_bars) + 20)
    if n < min_bars_required:
        report["holdout"]["reason"] = "not enough bars"
        min_bars_criterion = _criterion(
            "min_bars",
            "Minimum bars for walk-forward",
            int(n),
            ">=",
            int(min_bars_required),
            "dataset",
            note=f"not enough bars: {n} < {min_bars_required}",
        )
        report["release_gate"]["criteria"] = [min_bars_criterion]
        report["release_gate"]["failed_criteria"] = [min_bars_criterion]
        report["release_gate"]["insufficient_reasons"] = [
            f"Dataset has {n} bars; walk-forward needs at least {min_bars_required}."
        ]
        return report

    closes = [float(b.close) for b in ordered]
    highs = [float(b.high) for b in ordered]
    lows = [float(b.low) for b in ordered]
    labels = label_series(highs, lows, closes, pip_size, label_cfg)
    candidates = baseline_directions(template, ordered, market_cfg, pip_size=pip_size)
    features: list[dict[str, Any]] | None = None
    try:
        kf = KalmanTrend(
            q_level=float(market_cfg.kalman_q_level),
            q_slope=float(market_cfg.kalman_q_slope),
            r_obs=float(market_cfg.kalman_r_obs),
            z_threshold=float(market_cfg.kalman_z_threshold),
        )
        kalman_run = kf.run(np.asarray(closes, dtype=float), pip_size)
        kz = kalman_run["z_series"]
        slope = kalman_run.get("slope_series")
        features = build_price_features(
            ordered,
            pip_size=pip_size,
            timeframe_minutes=tf_minutes(timeframe),
            kalman_z=[float(v) for v in kz],
            kalman_slope=[float(v) for v in slope] if slope is not None else None,
            params=dict(template.baseline.params),
        )
        report["features"]["latest"] = {k: _r(v, 6) for k, v in features[-1].items()}
    except Exception as exc:
        warnings.append(f"Feature builder failed: {type(exc).__name__}: {exc}")

    folds, dev_end = make_walk_forward_folds(
        n,
        dev_fraction=float(backtest_cfg.dev_fraction),
        n_folds=int(backtest_cfg.folds),
        min_train_bars=int(backtest_cfg.min_train_bars),
        purge_bars=int(template.horizon_bars),
        embargo_bars=int(backtest_cfg.embargo_bars),
    )
    report["dataset"]["dev_end_index"] = int(dev_end)
    report["dataset"]["holdout_bars"] = int(n - dev_end)
    report["fold_plan"] = [
        {
            "fold": f.index,
            "train_start": f.train_start,
            "train_end": f.train_end,
            "test_start": f.test_start,
            "test_end": f.test_end,
            "purge_bars": f.purge_bars,
            "embargo_bars": f.embargo_bars,
        }
        for f in folds
    ]
    risk_frac = float(backtest_cfg.risk_per_trade_pct) / 100.0
    n_bins = int(backtest_cfg.ece_bins)

    all_samples: list[dict[str, Any]] = []
    all_trades: list[dict[str, Any]] = []
    n_tested_total = 0
    last_cond: dict[str, Any] | None = None
    for fold in folds:
        base = _base_rates(labels, fold.train_start, fold.train_end, exit_before=fold.test_start)
        cond = _conditional_rates(
            labels, candidates, fold.train_start, fold.train_end, base, exit_before=fold.test_start
        )
        last_cond = cond
        samples, trades, n_tested = _evaluate_segment(
            labels=labels,
            candidates=candidates,
            bars=ordered,
            highs=highs,
            lows=lows,
            closes=closes,
            pip_size=pip_size,
            start=fold.test_start,
            end=fold.test_end,
            base=base,
            cond=cond,
            cost=cost,
            risk_frac=risk_frac,
            horizon_bars=int(template.horizon_bars),
            fold_tag=fold.index,
        )
        metrics = _cell_metrics(samples, trades, n_tested, n_bins)
        metrics["base_rate"] = _r((base[0] + base[1]) / 2.0, 4)
        report["folds"].append(
            {
                "fold": fold.index,
                "train_start": fold.train_start,
                "train_end": fold.train_end,
                "test_start": fold.test_start,
                "test_end": fold.test_end,
                "test_start_utc": format_utc(ordered[fold.test_start].open_time_utc),
                "test_end_utc": format_utc(ordered[fold.test_end - 1].open_time_utc) if fold.test_end > fold.test_start else None,
                "purge_bars": fold.purge_bars,
                "embargo_bars": fold.embargo_bars,
                "n_tested": int(n_tested),
                "base_rates": {"up": _r(base[0], 4), "down": _r(base[1], 4), "neutral": _r(base[2], 4)},
                "conditional": {
                    "UP": [_r(v, 4) for v in cond["UP"]],
                    "UP_n": int(cond["UP_n"]),
                    "DOWN": [_r(v, 4) for v in cond["DOWN"]],
                    "DOWN_n": int(cond["DOWN_n"]),
                },
                "metrics": metrics,
            }
        )
        all_samples.extend(samples)
        all_trades.extend(trades)
        n_tested_total += n_tested

    overall_base = _base_rates(labels, 0, dev_end)
    overall_cond = _conditional_rates(labels, candidates, 0, dev_end, overall_base)
    baseline_overall = _cell_metrics(all_samples, all_trades, n_tested_total, n_bins)
    baseline_overall["base_rate"] = _r((overall_base[0] + overall_base[1]) / 2.0, 4)
    baseline_overall["folds"] = len(report["folds"])
    report["baseline_overall"] = baseline_overall
    overall = baseline_overall

    # ---------------------------------------------- Phase 4: meta-label ML overlay
    def _delta(a: Any, b: Any) -> float | None:
        if a is None or b is None:
            return None
        return float(a) - float(b)

    ml_cfg = getattr(template, "ml", None)
    ml_enabled = bool(ml_cfg is not None and ml_cfg.enabled)
    ml_doc: dict[str, Any] = {
        "enabled": ml_enabled,
        "configured_model": getattr(ml_cfg, "model", None) if ml_cfg else None,
        "configured_calibration": getattr(ml_cfg, "calibration", None) if ml_cfg else None,
        "model_version": MODEL_VERSION,
        "model_id": None,
        "implementation": None,
        "calibration": None,
        "trained": False,
        "reason": None,
        "folds": [],
        "calibration_summary": {},
        "probability_check": {},
        "feature_importance": {},
        "top_reasons": [],
        "features_used": [],
        "features_dropped": [],
        "ablation": [],
        "vs_baseline": {},
        "q_opposite": {},
        "notes": [],
        "artifact": None,
    }
    report["ml"] = ml_doc
    report["ablation"] = []
    primary_overall = baseline_overall
    primary_trades = all_trades
    primary_samples = all_samples
    n_tested_primary = n_tested_total
    ml_pipeline: MetaPipeline | None = None
    ml_feature_names: list[str] = []
    theta_dir = float(template.decision.theta_dir)
    ml_doc["probability_check"] = probability_summary([], theta_dir)

    if ml_enabled and features:
        feature_names = base_feature_names(template.features.include_ea_indicators)
        segment_args: dict[str, Any] = dict(
            labels=labels,
            candidates=candidates,
            features=features,
            bars=ordered,
            highs=highs,
            lows=lows,
            closes=closes,
            pip_size=pip_size,
            cost=cost,
            risk_frac=risk_frac,
            horizon_bars=int(template.horizon_bars),
            theta_dir=theta_dir,
            template=template,
            backtest_cfg=backtest_cfg,
            base_rates_fn=_base_rates,
            cond_rates_fn=_conditional_rates,
            evaluate_segment=_evaluate_segment,
        )
        full_run = evaluate_ml_folds(folds=folds, feature_names=feature_names, **segment_args)
        if full_run["trained_folds"] == 0:
            ml_doc["reason"] = "not enough labelled rows in any fold (need >= ml_min_rows with both classes)"
            ml_doc["folds"] = full_run["folds"]
        else:
            full_metrics = _cell_metrics(full_run["samples"], full_run["trades"], full_run["n_tested"], n_bins)
            ablation_rows: list[dict[str, Any]] = []
            dropped_groups: set[str] = set()
            groups = ablation_groups(feature_names)
            if bool(backtest_cfg.ml_ablation_enabled):
                for group, names in groups.items():
                    remaining = [name for name in feature_names if name not in names]
                    if not remaining:
                        continue
                    without = evaluate_ml_folds(
                        folds=folds, feature_names=remaining, bootstrap_models=0, **segment_args
                    )
                    if without["trained_folds"] == 0:
                        ablation_rows.append(
                            {
                                "group": group,
                                "n_features": len(names),
                                "features": list(names),
                                "kept": True,
                                "note": "not trainable without group",
                            }
                        )
                        continue
                    wm = _cell_metrics(without["samples"], without["trades"], without["n_tested"], n_bins)
                    delta_bss = _delta(full_metrics.get("brier_skill_score"), wm.get("brier_skill_score"))
                    delta_pf = _delta(full_metrics.get("profit_factor"), wm.get("profit_factor"))
                    delta_brier = _delta(wm.get("brier"), full_metrics.get("brier"))
                    kept = delta_bss is not None and delta_bss > 0.0
                    if not kept:
                        dropped_groups.add(group)
                    ablation_rows.append(
                        {
                            "group": group,
                            "n_features": len(names),
                            "features": list(names),
                            "delta_bss": None if delta_bss is None else _r(delta_bss, 6),
                            "delta_pf": None if delta_pf is None else _r(delta_pf, 6),
                            "delta_brier": None if delta_brier is None else _r(delta_brier, 6),
                            "full_bss": full_metrics.get("brier_skill_score"),
                            "without_bss": wm.get("brier_skill_score"),
                            "kept": bool(kept),
                        }
                    )
            primary_features = (
                [name for name in feature_names if feature_group_of(name) not in dropped_groups]
                if dropped_groups
                else list(feature_names)
            )
            if dropped_groups and primary_features and primary_features != feature_names:
                primary_run = evaluate_ml_folds(folds=folds, feature_names=primary_features, **segment_args)
            else:
                primary_run = full_run
                if dropped_groups:
                    ml_doc["notes"].append("Every group was flagged as non-contributing; full feature set kept.")
            primary_feature_names = primary_features if primary_run is not full_run else list(feature_names)
            ml_metrics = _cell_metrics(primary_run["samples"], primary_run["trades"], primary_run["n_tested"], n_bins)
            ml_metrics["base_rate"] = _r((overall_base[0] + overall_base[1]) / 2.0, 4)
            ml_metrics["folds"] = len(report["folds"])
            base_pf = baseline_overall.get("profit_factor")
            ml_pf = ml_metrics.get("profit_factor")
            if base_pf is not None and ml_pf is not None:
                pf_ok = float(ml_pf) >= float(base_pf)
            else:
                pf_ok = ml_pf is not None or base_pf is None
            brier_ok = (
                ml_metrics.get("brier") is not None
                and baseline_overall.get("brier") is not None
                and float(ml_metrics["brier"]) <= float(baseline_overall["brier"]) + 1e-12
            )
            beats_baseline = bool(brier_ok and pf_ok and len(primary_run["trades"]) > 0)
            vs_baseline = {
                "beats_baseline": beats_baseline,
                "delta_brier": _delta(ml_metrics.get("brier"), baseline_overall.get("brier")),
                "delta_bss": _delta(ml_metrics.get("brier_skill_score"), baseline_overall.get("brier_skill_score")),
                "delta_pf": _delta(ml_metrics.get("profit_factor"), baseline_overall.get("profit_factor")),
                "delta_win_rate": _delta(ml_metrics.get("win_rate"), baseline_overall.get("win_rate")),
                "baseline": {
                    k: baseline_overall.get(k)
                    for k in ("n_trades", "brier", "brier_skill_score", "profit_factor", "win_rate", "sharpe")
                },
                "ml": {
                    k: ml_metrics.get(k)
                    for k in ("n_trades", "brier", "brier_skill_score", "profit_factor", "win_rate", "sharpe")
                },
            }
            for key in ("delta_brier", "delta_bss", "delta_pf", "delta_win_rate"):
                if vs_baseline[key] is not None:
                    vs_baseline[key] = _r(vs_baseline[key], 6)

            def _q_opposite(direction: str) -> float:
                arr = overall_cond.get(direction)
                if not arr or len(arr) < 3:
                    return 0.5
                opp = float(arr[1]) if direction == "UP" else float(arr[0])
                neu = float(arr[2])
                denom = opp + neu
                return opp / denom if denom > _EPS else 0.5

            ml_doc.update(
                {
                    "trained": True,
                    "folds": primary_run["folds"],
                    "calibration_summary": primary_run["calibration_summary"],
                    "probability_check": primary_run.get("probability_summary") or {},
                    "features_used": primary_feature_names,
                    "features_dropped": sorted(dropped_groups),
                    "ablation": ablation_rows,
                    "vs_baseline": vs_baseline,
                    "metrics": ml_metrics,
                    "q_opposite": {"UP": _r(_q_opposite("UP"), 6), "DOWN": _r(_q_opposite("DOWN"), 6)},
                }
            )
            trained_folds = [f for f in primary_run["folds"] if f.get("trained")]
            if trained_folds:
                ml_doc["model_id"] = trained_folds[-1].get("model_id")
                ml_doc["implementation"] = trained_folds[-1].get("implementation")
                ml_doc["calibration"] = trained_folds[-1].get("calibration")
            report["ablation"] = ablation_rows
            primary_overall = ml_metrics
            primary_trades = primary_run["trades"]
            primary_samples = primary_run["samples"]
            n_tested_primary = primary_run["n_tested"]
            final_pipe = final_pipeline(
                labels=labels,
                candidates=candidates,
                features=features,
                dev_end=dev_end,
                feature_names=primary_feature_names,
                template=template,
                backtest_cfg=backtest_cfg,
            )
            if final_pipe is not None:
                ml_pipeline = final_pipe
                ml_feature_names = primary_feature_names
                ml_doc["artifact"] = final_pipe.as_dict()
                ml_doc["model_id"] = final_pipe.model_id
                ml_doc["implementation"] = final_pipe.implementation
                ml_doc["calibration"] = final_pipe.calibration_method
                importance = final_pipe.feature_importance
                ml_doc["feature_importance"] = {k: _r(v, 6) for k, v in importance.items()}
                ml_doc["top_reasons"] = top_feature_reasons(importance, limit=3)
            else:
                ml_doc["notes"].append("Final deployable model could not be fit on development rows; live overlay stays baseline.")
            if not beats_baseline:
                ml_doc["notes"].append("ML variant did not beat the baseline on OOS Brier and profit factor; release gate rejects it.")

    overall = primary_overall
    report["overall"] = overall
    report["equity_curve"] = _chain_equity(primary_trades)
    report["probabilities_for_live"] = {
        "source": "oos_conditional_frequency",
        "UP": {
            "up": _r(overall_cond["UP"][0], 4),
            "down": _r(overall_cond["UP"][1], 4),
            "neutral": _r(overall_cond["UP"][2], 4),
            "n": int(overall_cond["UP_n"]),
        },
        "DOWN": {
            "up": _r(overall_cond["DOWN"][0], 4),
            "down": _r(overall_cond["DOWN"][1], 4),
            "neutral": _r(overall_cond["DOWN"][2], 4),
            "n": int(overall_cond["DOWN_n"]),
        },
        "NONE": {
            "up": _r(overall_base[0], 4),
            "down": _r(overall_base[1], 4),
            "neutral": _r(overall_base[2], 4),
            "n": int(overall["n_samples"]),
        },
        "base": {"up": _r(overall_base[0], 4), "down": _r(overall_base[1], 4), "neutral": _r(overall_base[2], 4)},
    }

    # ------------------------------------------------------------ release gate
    trades_dev = len(primary_trades)
    criteria = [
        _criterion("oos_trades", "OOS trades (development)", trades_dev, ">=", backtest_cfg.min_trades_dev, "development"),
        _criterion("profit_factor", "Profit factor (development)", overall["profit_factor"], ">=", backtest_cfg.pf_min_dev, "development"),
        _criterion("sharpe", "Daily Sharpe, annualised (development)", overall["sharpe"], ">=", backtest_cfg.sharpe_min_dev, "development"),
        _criterion("max_drawdown", "Max drawdown % (development)", overall["max_drawdown_pct"], "<=", backtest_cfg.max_dd_max_dev_pct, "development"),
        _criterion(
            "win_rate",
            "Win rate >= base rate (development)",
            overall["win_rate"],
            ">=",
            max(float(overall["base_rate"]), float(backtest_cfg.win_rate_min)),
            "development",
        ),
        _criterion("avg_trade", "Average net trade pips (development)", overall["avg_trade_pips"], ">", backtest_cfg.avg_trade_min_pips, "development"),
        _criterion("fold_count", "Walk-forward folds available", len(report["folds"]), ">=", 1, "protocol"),
        _criterion("oos_samples", "OOS test samples (development)", int(overall["n_samples"]), ">=", int(backtest_cfg.min_test_samples), "development"),
    ]
    if ml_doc["trained"]:
        beats = bool((ml_doc.get("vs_baseline") or {}).get("beats_baseline"))
        criteria.append(
            _criterion(
                "ml_vs_baseline",
                "ML variant beats baseline (OOS Brier and profit factor)",
                1 if beats else 0,
                ">=",
                1,
                "development",
                note=None if beats else "ML did not beat the baseline fairly; rejected",
            )
        )
    elif ml_enabled:
        criteria.append(
            _criterion(
                "ml_vs_baseline",
                "ML variant beats baseline (OOS Brier and profit factor)",
                1,
                ">=",
                1,
                "development",
                note=f"ML not trained ({ml_doc.get('reason') or 'fallback'}); baseline evaluated as primary",
            )
        )
    dev_all_pass = all(c["passed"] for c in criteria)
    insufficient = (
        len(report["folds"]) == 0
        or int(overall["n_samples"]) < int(backtest_cfg.min_test_samples)
        or trades_dev < int(backtest_cfg.min_trades_dev)
    )

    holdout_doc: dict[str, Any] = {"evaluated": False, "reason": "development gate failed", "metrics": None, "criteria": []}
    if dev_all_pass and not insufficient:
        cached = (holdout_cache or {}).get(hkey)
        if isinstance(cached, dict) and cached.get("metrics"):
            holdout_doc = copy.deepcopy(cached)
            holdout_doc["evaluated"] = True
            holdout_doc["from_cache"] = True
            holdout_doc["reason"] = None
        elif dev_end < n - 10:
            h_base = _base_rates(labels, 0, dev_end, exit_before=dev_end)
            h_cond = _conditional_rates(labels, candidates, 0, dev_end, h_base, exit_before=dev_end)
            h_prob_by_index: dict[int, list[float]] | None = None
            h_min_prob = 0.0
            if ml_pipeline is not None and features:
                h_prob_by_index, _, _, _ = predict_segment_probs(
                    ml_pipeline,
                    ml_feature_names,
                    labels=labels,
                    candidates=candidates,
                    features=features,
                    start=dev_end,
                    end=n,
                    base=h_base,
                    cond=h_cond,
                )
                h_min_prob = theta_dir
            h_samples, h_trades, h_tested = _evaluate_segment(
                labels=labels,
                candidates=candidates,
                bars=ordered,
                highs=highs,
                lows=lows,
                closes=closes,
                pip_size=pip_size,
                start=dev_end,
                end=n,
                base=h_base,
                cond=h_cond,
                cost=cost,
                risk_frac=risk_frac,
                horizon_bars=int(template.horizon_bars),
                fold_tag="holdout",
                prob_by_index=h_prob_by_index,
                min_prob=h_min_prob,
            )
            h_metrics = _cell_metrics(h_samples, h_trades, h_tested, n_bins)
            h_metrics["base_rate"] = _r((h_base[0] + h_base[1]) / 2.0, 4)
            holdout_doc = {
                "evaluated": True,
                "from_cache": False,
                "reason": None,
                "cache_key": hkey,
                "as_of_bar_close_utc": format_utc(ordered[-1].open_time_utc),
                "evaluated_utc": format_utc(now),
                "n_tested": int(h_tested),
                "metrics": h_metrics,
                "equity_curve": _chain_equity(h_trades),
                "trades": h_trades,
                "criteria": [
                    _criterion("holdout_profit_factor", "Profit factor (holdout)", h_metrics["profit_factor"], ">=", backtest_cfg.holdout_pf_min, "holdout"),
                    _criterion("holdout_sharpe", "Daily Sharpe (holdout)", h_metrics["sharpe"], ">", backtest_cfg.holdout_sharpe_min, "holdout"),
                ],
            }
        else:
            holdout_doc = {"evaluated": False, "reason": "holdout segment too short", "metrics": None, "criteria": []}
    report["holdout"] = holdout_doc

    if holdout_doc.get("evaluated"):
        criteria.extend(holdout_doc.get("criteria") or [])
    else:
        reason = holdout_doc.get("reason") or "not evaluated"
        criteria.append(_criterion("holdout_profit_factor", "Profit factor (holdout)", None, ">=", backtest_cfg.holdout_pf_min, "holdout", note=reason))
        criteria.append(_criterion("holdout_sharpe", "Daily Sharpe (holdout)", None, ">", backtest_cfg.holdout_sharpe_min, "holdout", note=reason))

    insufficient_reasons: list[str] = []
    if len(report["folds"]) == 0:
        insufficient_reasons.append("No walk-forward folds could be built from the dataset.")
    if int(overall["n_samples"]) < int(backtest_cfg.min_test_samples):
        insufficient_reasons.append(
            f"OOS test samples {int(overall['n_samples'])} < minimum {int(backtest_cfg.min_test_samples)}."
        )
    if trades_dev < int(backtest_cfg.min_trades_dev):
        insufficient_reasons.append(
            f"Development trades {trades_dev} < minimum {int(backtest_cfg.min_trades_dev)}."
        )
    if insufficient:
        verdict = "INSUFFICIENT_DATA"
    elif dev_all_pass and holdout_doc.get("evaluated") and all(c["passed"] for c in criteria):
        verdict = "VALIDATED"
    else:
        verdict = "REJECTED"
    report["release_gate"] = {
        "verdict": verdict,
        "criteria": criteria,
        "failed_criteria": [c for c in criteria if not c.get("passed")],
        "insufficient_reasons": insufficient_reasons if insufficient else [],
        "warnings": warnings,
        "commission_known": bool(cost.commission_known),
        "evaluated_utc": format_utc(now),
    }
    report["verdict"] = verdict
    return report


# ------------------------------------------------------------------ CSV views
_FOLD_COLUMNS = [
    "scope",
    "fold",
    "train_end",
    "test_start",
    "test_end",
    "n_tested",
    "n_trades",
    "brier",
    "log_loss",
    "brier_skill_score",
    "ece",
    "profit_factor",
    "sharpe",
    "sortino",
    "max_drawdown_pct",
    "win_rate",
    "base_rate",
    "avg_trade_pips",
    "exposure",
]
_TRADE_COLUMNS = [
    "fold",
    "direction",
    "entry_utc",
    "entry_price",
    "exit_utc",
    "exit_price",
    "result",
    "holding_bars",
    "gross_pips",
    "cost_pips",
    "pips",
    "r_multiple",
    "probability",
]


def _to_csv(rows: Sequence[dict[str, Any]], fieldnames: Sequence[str]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(fieldnames), extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames})
    return buffer.getvalue()


def fold_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for fold in report.get("folds", []):
        row = {"scope": "fold", "fold": fold["fold"], "train_end": fold["train_end"], "test_start": fold["test_start"], "test_end": fold["test_end"], "n_tested": fold.get("n_tested")}
        row.update(fold.get("metrics") or {})
        rows.append(row)
    overall = dict(report.get("overall") or {})
    rows.append({"scope": "overall", "fold": "all", **overall})
    holdout = report.get("holdout") or {}
    if holdout.get("evaluated") and holdout.get("metrics"):
        rows.append({"scope": "holdout", "fold": "holdout", "n_tested": holdout.get("n_tested"), **holdout["metrics"]})
    return rows


def trades_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    holdout = report.get("holdout") or {}
    return list(holdout.get("trades") or [])


def gate_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "scope": c.get("scope"),
            "criterion": c.get("id"),
            "label": c.get("label"),
            "actual": c.get("actual"),
            "comparator": c.get("comparator"),
            "threshold": c.get("threshold"),
            "passed": c.get("passed"),
            "note": c.get("note", ""),
        }
        for c in (report.get("release_gate") or {}).get("criteria", [])
    ]


def fold_metrics_csv(report: dict[str, Any]) -> str:
    return _to_csv(fold_rows(report), _FOLD_COLUMNS)


def release_gate_csv(report: dict[str, Any]) -> str:
    return _to_csv(
        gate_rows(report),
        ["scope", "criterion", "label", "actual", "comparator", "threshold", "passed", "note"],
    )


def comparison_csv(latest: dict[str, Any]) -> str:
    columns = [
        "template_id",
        "baseline_type",
        "verdict",
        "n_trades",
        "profit_factor",
        "sharpe",
        "max_drawdown_pct",
        "win_rate",
        "brier",
        "brier_skill_score",
        "ece",
        "ml_model_id",
        "ml_trained",
        "ml_beats_baseline",
    ]
    rows = list(latest.get("comparison") or [])
    return _to_csv(rows, columns)


def ablation_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in report.get("ablation") or []:
        rows.append(
            {
                "group": item.get("group"),
                "n_features": item.get("n_features"),
                "delta_bss": item.get("delta_bss"),
                "delta_pf": item.get("delta_pf"),
                "delta_brier": item.get("delta_brier"),
                "kept": item.get("kept"),
                "note": item.get("note", ""),
            }
        )
    return rows


def ablation_csv(report: dict[str, Any]) -> str:
    return _to_csv(
        ablation_rows(report),
        ["group", "n_features", "delta_bss", "delta_pf", "delta_brier", "kept", "note"],
    )


def comparison_rows(reports: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for tid, report in reports.items():
        overall = report.get("overall") or {}
        ml = report.get("ml") or {}
        vs = ml.get("vs_baseline") or {}
        rows.append(
            {
                "template_id": tid,
                "baseline_type": report.get("baseline_type"),
                "verdict": report.get("verdict"),
                "n_trades": overall.get("n_trades"),
                "profit_factor": overall.get("profit_factor"),
                "sharpe": overall.get("sharpe"),
                "max_drawdown_pct": overall.get("max_drawdown_pct"),
                "win_rate": overall.get("win_rate"),
                "brier": overall.get("brier"),
                "brier_skill_score": overall.get("brier_skill_score"),
                "ece": overall.get("ece"),
                "ml_model_id": ml.get("model_id"),
                "ml_trained": ml.get("trained"),
                "ml_beats_baseline": vs.get("beats_baseline"),
            }
        )
    return rows


# ----------------------------------------------------------- evaluation store
class EvaluationService:
    """Runs walk-forward evaluation for every valid template and stores reports."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        bar_store: BarStore,
        profile: BrokerProfileStore,
        data_dir: Path | str,
        clock: Callable[[], datetime] = utc_now,
        bus: Any = None,
    ) -> None:
        self.store = store
        self.bar_store = bar_store
        self.profile = profile
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "evaluation"
        self.clock = clock
        self.bus = bus
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "state": "idle",
            "progress": 0,
            "stage": "idle",
            "started_utc": None,
            "finished_utc": None,
            "error": None,
            "results": {},
        }
        self._holdout_cache: dict[str, Any] = self._load_holdout_cache()

    # ------------------------------------------------------------- persistence
    def _marker_path(self) -> Path:
        return self.root / "holdout_consumed.json"

    def _load_holdout_cache(self) -> dict[str, Any]:
        path = self._marker_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_holdout_cache(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._marker_path(), json.dumps(self._holdout_cache, indent=2, sort_keys=True) + "\n")

    def latest(self) -> dict[str, Any]:
        path = self.root / "latest.json"
        settings = self.store.settings
        current_active = settings.strategy.template
        base: dict[str, Any] = {
            "schema_version": EVALUATION_SCHEMA_VERSION,
            "available": False,
            "generated_utc": None,
            "active_template_id": current_active,
            "active": None,
            "templates": {},
            "comparison": [],
            "verdict": None,
            "artifacts": {},
            "stale": False,
            "stale_reasons": [],
            "current_settings": {
                "symbol": settings.symbol.symbol,
                "timeframe": settings.symbol.timeframe,
                "template_id": current_active,
            },
            "evaluated_settings": {"symbol": None, "timeframe": None},
        }
        if not path.is_file():
            return base
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return base
        if not isinstance(doc, dict):
            return base
        base.update(doc)
        templates_doc = base.get("templates") if isinstance(base.get("templates"), dict) else {}
        active_report = templates_doc.get(current_active)
        template = self.store.registry.templates.get(current_active)
        if template is None and not self.store.registry.templates:
            self.store.registry.load()
            template = self.store.registry.templates.get(current_active)
        reasons = evaluation_staleness(
            active_report,
            template,
            settings.backtest,
            settings.market_state,
            symbol=settings.symbol.symbol,
            timeframe=settings.symbol.timeframe,
        )
        if active_report is None and templates_doc:
            reasons = [
                f"Belum ada report walk-forward untuk template aktif '{current_active}'. "
                "Jalankan walk-forward pada tab Evaluation."
            ]
        base["active_template_id"] = current_active
        base["active"] = active_report if isinstance(active_report, dict) else None
        base["verdict"] = active_report.get("verdict") if isinstance(active_report, dict) else None
        base["stale"] = bool(reasons)
        base["stale_reasons"] = reasons
        base["current_settings"] = {
            "symbol": settings.symbol.symbol,
            "timeframe": settings.symbol.timeframe,
            "template_id": current_active,
            "template_version": getattr(template, "version", None),
        }
        base["evaluated_settings"] = {
            "symbol": doc.get("symbol"),
            "timeframe": doc.get("timeframe"),
        }
        return base

    def run_status(self) -> dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self._state)
        latest = self.latest()
        state["verdicts"] = {
            tid: (rep.get("verdict") if isinstance(rep, dict) else None)
            for tid, rep in (latest.get("templates") or {}).items()
        }
        state["generated_utc"] = latest.get("generated_utc")
        return state

    # ------------------------------------------------------------------- costs
    def _cost_model(self, symbol: str, timeframe: str, pip_size: float) -> CostModel:
        now = self.clock()
        try:
            doc = self.profile.build(now)
        except Exception:
            return CostModel(spread_pips=0.0, commission_pips=0.0, swap_pips_per_bar=0.0, commission_known=False)
        spread = doc.get("spread") or {}
        median = spread.get("median_pips")
        spread_pips = float(median) if median is not None else 0.0
        commission = doc.get("commission") or {}
        per_lot = commission.get("per_lot_round_turn")
        contract_size = float((doc.get("symbol") or {}).get("contract_size") or 0.0)
        pip_value_per_lot = contract_size * float(pip_size)
        if per_lot is not None and pip_value_per_lot > _EPS:
            commission_pips = float(per_lot) / pip_value_per_lot
            known = True
        else:
            commission_pips = 0.0
            known = per_lot is not None
        return CostModel(
            spread_pips=max(0.0, spread_pips),
            commission_pips=max(0.0, commission_pips),
            swap_pips_per_bar=0.0,
            commission_known=bool(known),
        )

    def _pip_size(self, profile_doc: dict[str, Any] | None) -> float:
        from core.signal_engine import pip_size_from_point

        if profile_doc:
            sym = profile_doc.get("symbol") or {}
            point = float(sym.get("point") or 0.0)
            digits = int(sym.get("digits") or 0)
            if point > 0:
                return pip_size_from_point(point, digits)
        return 0.01

    # ---------------------------------------------------------------- run loop
    def start(self) -> bool:
        with self._lock:
            if self._state["state"] == "running":
                return False
            self._state = {
                "state": "running",
                "progress": 0,
                "stage": "starting",
                "started_utc": format_utc(self.clock()),
                "finished_utc": None,
                "error": None,
                "results": {},
            }
            self._thread = threading.Thread(target=self._run_thread, name="evaluation-run", daemon=True)
            self._thread.start()
            return True

    def _run_thread(self) -> None:
        try:
            latest = self.run_all()
            with self._lock:
                self._state.update(
                    state="done",
                    progress=100,
                    stage="done",
                    finished_utc=format_utc(self.clock()),
                    error=None,
                    results={k: (v or {}).get("verdict") for k, v in (latest.get("templates") or {}).items()},
                )
            if self.bus is not None:
                try:
                    self.bus.publish(
                        "INFO",
                        "evaluation.completed",
                        f"Walk-forward evaluation finished: {self._state['results']}",
                    )
                except Exception:
                    pass
        except Exception as exc:  # pragma: no cover - defensive
            with self._lock:
                self._state.update(state="error", stage="error", error=f"{type(exc).__name__}: {exc}", finished_utc=format_utc(self.clock()))

    def _progress(self, pct: int, stage: str) -> None:
        with self._lock:
            self._state["progress"] = max(0, min(100, int(pct)))
            self._state["stage"] = stage

    def load_meta_artifact(self, template_id: str) -> MetaPipeline | None:
        """Load the deployable meta-label artifact saved for a template, if any."""

        from core.models import load_artifact

        return load_artifact(self.data_dir, template_id)

    def run_all(self) -> dict[str, Any]:
        settings = self.store.settings
        symbol = settings.symbol.symbol
        timeframe = settings.symbol.timeframe
        self.store.registry.load()
        templates = dict(self.store.registry.templates)
        self._progress(5, "loading bars")
        bars = self.bar_store.get_bars(symbol, timeframe, limit=200000)
        profile_doc = self.profile.build(self.clock())
        pip_size = self._pip_size(profile_doc)
        cost = self._cost_model(symbol, timeframe, pip_size)
        now = self.clock()
        reports: dict[str, dict[str, Any]] = {}
        artifacts: dict[str, dict[str, str]] = {}
        self.root.mkdir(parents=True, exist_ok=True)
        names = sorted(templates.keys())
        cache_dirty = False
        for idx, tid in enumerate(names):
            template = templates[tid]
            self._progress(10 + int(80 * idx / max(1, len(names))), f"evaluating {tid}")
            report = run_walk_forward(
                bars=bars,
                template=template,
                backtest_cfg=settings.backtest,
                market_cfg=settings.market_state,
                symbol=symbol,
                timeframe=timeframe,
                pip_size=pip_size,
                cost=cost,
                generated_utc=now,
                holdout_cache=self._holdout_cache,
            )
            report["symbol"] = symbol
            report["timeframe"] = timeframe
            report["artifacts"] = {
                "json": f"data/evaluation/{tid}_latest.json",
                "folds_csv": f"data/evaluation/{tid}_fold_metrics.csv",
                "trades_csv": f"data/evaluation/{tid}_trades.csv",
                "release_gate_csv": f"data/evaluation/{tid}_release_gate.csv",
            }
            ml_section = report.get("ml") if isinstance(report.get("ml"), dict) else None
            artifact_doc = ml_section.pop("artifact", None) if ml_section else None
            if ml_section is not None and artifact_doc is not None:
                try:
                    pipeline = MetaPipeline.from_dict(artifact_doc)
                    save_artifact(self.data_dir, tid, pipeline)
                    rel_artifact = f"data/models/{tid}_meta_model.json"
                    ml_section["artifact_file"] = rel_artifact
                    report["artifacts"]["meta_model"] = rel_artifact
                    registry = ModelRegistry(self.data_dir)
                    previous_raw = (registry.load().get("models") or {}).get(tid)
                    previous_entry = previous_raw if isinstance(previous_raw, dict) else {}
                    verdict_now = report.get("verdict")
                    if previous_entry.get("status") == "under_review":
                        model_status = "under_review"
                        status_reason = previous_entry.get("status_reason") or (
                            "Forward drift flagged under_review."
                        )
                    elif verdict_now == "VALIDATED":
                        model_status = "validated"
                        status_reason = "Follows the OOS release gate verdict; forward drift not detected."
                    elif verdict_now == "REJECTED":
                        model_status = "rejected"
                        status_reason = "OOS release gate rejected the model."
                    else:
                        model_status = "candidate"
                        status_reason = f"OOS verdict {verdict_now or 'NOT_EVALUATED'}; not promoted."
                    entry = {
                        "template_id": tid,
                        "template_version": template.version,
                        "model_id": ml_section.get("model_id"),
                        "model_version": ml_section.get("model_version") or MODEL_VERSION,
                        "implementation": ml_section.get("implementation"),
                        "features_version": report.get("features", {}).get("version"),
                        "calibration": ml_section.get("calibration"),
                        "data_hash": report.get("dataset", {}).get("data_hash"),
                        "trained_utc": format_utc(now),
                        "verdict": verdict_now,
                        "status": model_status,
                        "status_reason": status_reason,
                        "status_updated_utc": format_utc(now),
                        "promoted": bool(model_status == "validated" and verdict_now == "VALIDATED"),
                        "metrics": {
                            "brier": (ml_section.get("metrics") or {}).get("brier"),
                            "brier_skill_score": (ml_section.get("metrics") or {}).get("brier_skill_score"),
                            "ece": (ml_section.get("metrics") or {}).get("ece"),
                        },
                        "vs_baseline": ml_section.get("vs_baseline"),
                        "ablation_kept": [r.get("group") for r in (report.get("ablation") or []) if r.get("kept")],
                        "ablation_dropped": list(ml_section.get("features_dropped") or []),
                    }
                    registry.upsert(tid, entry)
                except Exception as exc:  # pragma: no cover - defensive
                    if ml_section is not None:
                        ml_section["notes"] = list(ml_section.get("notes") or []) + [
                            f"Model artifact could not be saved: {type(exc).__name__}: {exc}"
                        ]
            if report.get("ablation"):
                report["artifacts"]["ablation_csv"] = f"data/evaluation/{tid}_ablation.csv"
            holdout = report.get("holdout") or {}
            if holdout.get("evaluated") and not holdout.get("from_cache") and holdout.get("cache_key"):
                self._holdout_cache[holdout["cache_key"]] = holdout
                cache_dirty = True
            reports[tid] = report
            atomic_write_text(self.root / f"{tid}_latest.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
            atomic_write_text(self.root / f"{tid}_fold_metrics.csv", fold_metrics_csv(report))
            atomic_write_text(self.root / f"{tid}_trades.csv", _to_csv(trades_rows(report), _TRADE_COLUMNS))
            atomic_write_text(self.root / f"{tid}_release_gate.csv", release_gate_csv(report))
            atomic_write_text(self.root / f"{tid}_ablation.csv", ablation_csv(report))
            artifacts[tid] = report["artifacts"]
        if cache_dirty:
            self._save_holdout_cache()
        current_settings = self.store.settings
        active_id = (
            current_settings.strategy.template
            if current_settings.strategy.template in reports
            else None
        )
        latest: dict[str, Any] = {
            "schema_version": EVALUATION_SCHEMA_VERSION,
            "available": True,
            "generated_utc": format_utc(now),
            "symbol": symbol,
            "timeframe": timeframe,
            "bars": len(bars),
            "active_template_id": active_id,
            "active": reports.get(active_id) if active_id else None,
            "templates": reports,
            "comparison": comparison_rows(reports),
            "comparison_csv": "data/evaluation/comparison.csv",
            "verdict": (reports.get(active_id) or {}).get("verdict") if active_id else None,
            "artifacts": artifacts,
            "evaluation_settings": {
                "symbol": symbol,
                "timeframe": timeframe,
                "backtest_hash": _short_hash(settings.backtest.model_dump()),
                "market_state_hash": _short_hash(_market_state_payload(settings.market_state)),
            },
        }
        atomic_write_text(self.root / "latest.json", json.dumps(latest, indent=2, ensure_ascii=False) + "\n")
        atomic_write_text(self.root / "comparison.csv", comparison_csv(latest))
        self._progress(95, "writing report")
        return latest

    def wait(self, timeout: float = 60.0) -> bool:
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()
