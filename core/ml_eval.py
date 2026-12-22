"""Meta-label ML overlay helpers for the walk-forward evaluation (Phase 4, L3).

The baseline rule produces a candidate direction; the meta-label pipeline is
trained only on rows whose labels resolved before the test block (purged), so
no test-period information can leak into training. Out-of-sample test
probabilities are the calibrated P(direction agrees) mapped back to the
three-class distribution using the fold's conditional base rates.

Feature groups are ablated out-of-sample: a group is kept only when removing
it lowers the OOS Brier skill score. EA indicator candidates therefore stay
only when they add value beyond price-derived features.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from core.features import FEATURE_GROUPS, FEATURE_NAMES, feature_group_of
from core.models import (
    EXTRA_FEATURES,
    MetaPipeline,
    binary_ece,
    build_model_matrix,
    fit_meta_pipeline,
)

_EPS = 1e-12


@dataclass
class TrainingRow:
    index: int
    candidate: str
    features: Mapping[str, Any]
    y: int


def collect_training_rows(
    labels: Sequence[Any],
    candidates: Sequence[str],
    features: Sequence[Mapping[str, Any]] | None,
    start: int,
    end: int,
    exit_before: int | None = None,
) -> list[TrainingRow]:
    """Labelled candidate rows in [start, end) whose exit resolved before `exit_before`."""

    if not features:
        return []
    rows: list[TrainingRow] = []
    lo = max(0, int(start))
    hi = min(int(end), len(labels), len(candidates), len(features))
    for i in range(lo, hi):
        cand = candidates[i]
        if cand not in ("UP", "DOWN"):
            continue
        lab = labels[i]
        if lab is None:
            continue
        if exit_before is not None and int(lab.exit_index) >= int(exit_before):
            continue
        row = features[i]
        if not isinstance(row, Mapping):
            continue
        agree = (cand == "UP" and lab.label == "UP") or (cand == "DOWN" and lab.label == "DOWN")
        rows.append(TrainingRow(index=i, candidate=cand, features=row, y=1 if agree else 0))
    return rows


def meta_probs(candidate: str, p_meta: float, base: Sequence[float], cond: Mapping[str, Any]) -> list[float]:
    """Map calibrated P(direction agrees) to a 3-class distribution [UP, DOWN, NEUTRAL]."""

    p = min(max(float(p_meta), 0.0), 1.0)
    if candidate in ("UP", "DOWN"):
        arr = cond.get(candidate)
        if arr is None:
            arr = base
        opp_idx, neu_idx = (1, 2) if candidate == "UP" else (0, 2)
        opp = float(arr[opp_idx]) if len(arr) > 2 else 0.0
        neu = float(arr[neu_idx]) if len(arr) > 2 else 0.0
        denom = opp + neu
        q = opp / denom if denom > _EPS else 0.5
        if candidate == "UP":
            return [p, (1.0 - p) * q, (1.0 - p) * (1.0 - q)]
        return [(1.0 - p) * q, p, (1.0 - p) * (1.0 - q)]
    raw = list(base)
    total = sum(raw) or 1.0
    return [v / total for v in raw]


def base_feature_names(include_ea: Sequence[str] | None = None) -> list[str]:
    """Price-derived features plus only the EA indicator slots enabled in the template."""

    allowed_ea = {f"ea_{str(slot).strip().lower()}" for slot in (include_ea or [])}
    names: list[str] = []
    for name in FEATURE_NAMES:
        if name.startswith("ea_") and name not in allowed_ea:
            continue
        names.append(name)
    return names


def fit_stage_pipeline(
    rows: Sequence[TrainingRow],
    feature_names: Sequence[str],
    *,
    template: Any,
    backtest_cfg: Any,
    bootstrap_models: int | None = None,
) -> MetaPipeline | None:
    if not rows:
        return None
    X = build_model_matrix([r.features for r in rows], [r.candidate for r in rows], feature_names)
    y = np.asarray([r.y for r in rows], dtype=int)
    ml_cfg = getattr(template, "ml", None)
    if ml_cfg is None or not getattr(ml_cfg, "enabled", False):
        return None
    configured = getattr(ml_cfg, "model", None) or "logistic"
    calibration = getattr(ml_cfg, "calibration", None) or "isotonic"
    min_configured = int(getattr(ml_cfg, "min_train_bars", 500) or 500)
    bootstrap = int(backtest_cfg.ml_bootstrap_models) if bootstrap_models is None else int(bootstrap_models)
    try:
        pipeline = fit_meta_pipeline(
            X,
            y,
            configured_model=str(configured),
            calibration=str(calibration),
            seed=int(backtest_cfg.ml_seed),
            feature_names=list(feature_names) + list(EXTRA_FEATURES),
            cal_fraction=float(backtest_cfg.ml_calibration_fraction),
            bootstrap_models=bootstrap,
            min_rows=int(backtest_cfg.ml_min_rows),
            min_cal_rows=15,
            min_rows_for_configured=min_configured,
            min_isotonic_samples=int(backtest_cfg.ml_min_isotonic_samples),
            n_bins=int(backtest_cfg.ece_bins),
        )
    except Exception:
        return None
    if pipeline is None or len(feature_names) != pipeline.n_features:
        return None
    return pipeline


def predict_segment_probs(
    pipeline: MetaPipeline,
    feature_names: Sequence[str],
    *,
    labels: Sequence[Any],
    candidates: Sequence[str],
    features: Sequence[Mapping[str, Any]] | None,
    start: int,
    end: int,
    base: Sequence[float],
    cond: Mapping[str, Any],
) -> tuple[dict[int, list[float]], list[float], list[float], list[int]]:
    """Predict calibrated probabilities for candidate rows in [start, end)."""

    prob_by_index: dict[int, list[float]] = {}
    raws: list[float] = []
    cals: list[float] = []
    ys: list[int] = []
    if not features:
        return prob_by_index, raws, cals, ys
    idxs: list[int] = []
    hi = min(int(end), len(labels), len(candidates), len(features))
    for i in range(max(0, int(start)), hi):
        if candidates[i] in ("UP", "DOWN") and labels[i] is not None:
            idxs.append(i)
    if not idxs:
        return prob_by_index, raws, cals, ys
    X = build_model_matrix([features[i] for i in idxs], [candidates[i] for i in idxs], feature_names)
    raw = np.atleast_1d(np.asarray(pipeline.predict_raw(X), dtype=float))
    cal = np.atleast_1d(np.asarray(pipeline.predict_calibrated(X), dtype=float))
    for k, i in enumerate(idxs):
        cand = candidates[i]
        prob_by_index[i] = meta_probs(cand, float(cal[k]), base, cond)
        lab = labels[i]
        agree = (cand == "UP" and lab.label == "UP") or (cand == "DOWN" and lab.label == "DOWN")
        raws.append(float(raw[k]))
        cals.append(float(cal[k]))
        ys.append(1 if agree else 0)
    return prob_by_index, raws, cals, ys


def probability_summary(cal_probs: Sequence[float], theta_dir: float) -> dict[str, Any]:
    """Measure whether calibrated per-bar probabilities can clear theta_dir."""

    ordered = sorted(float(p) for p in cal_probs)
    if not ordered:
        return {
            "theta_dir": round(float(theta_dir), 4),
            "n": 0,
            "max": None,
            "p90": None,
            "p95": None,
            "count_at_or_above_theta": 0,
            "share_at_or_above_theta": 0.0,
            "can_clear_theta_dir": False,
        }

    def _quantile(q: float) -> float:
        index = int(round(q * (len(ordered) - 1)))
        return ordered[max(0, min(len(ordered) - 1, index))]

    above = sum(1 for p in ordered if p >= theta_dir)
    return {
        "theta_dir": round(float(theta_dir), 4),
        "n": len(ordered),
        "max": round(ordered[-1], 4),
        "p90": round(_quantile(0.90), 4),
        "p95": round(_quantile(0.95), 4),
        "count_at_or_above_theta": above,
        "share_at_or_above_theta": round(above / len(ordered), 4),
        "can_clear_theta_dir": bool(ordered[-1] >= theta_dir),
    }


def evaluate_ml_folds(
    *,
    folds: Sequence[Any],
    labels: Sequence[Any],
    candidates: Sequence[str],
    features: Sequence[Mapping[str, Any]] | None,
    bars: Sequence[Any],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    pip_size: float,
    cost: Any,
    risk_frac: float,
    horizon_bars: int,
    theta_dir: float,
    template: Any,
    backtest_cfg: Any,
    base_rates_fn: Callable[..., list[float]],
    cond_rates_fn: Callable[..., dict[str, Any]],
    evaluate_segment: Callable[..., tuple[list[dict[str, Any]], list[dict[str, Any]], int]],
    feature_names: Sequence[str],
    bootstrap_models: int | None = None,
) -> dict[str, Any]:
    """Train per fold, predict OOS and collect samples/trades for one feature set."""

    samples: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    n_tested_total = 0
    fold_docs: list[dict[str, Any]] = []
    cal_raw: list[float] = []
    cal_cal: list[float] = []
    cal_y: list[int] = []
    trained_folds = 0
    for fold in folds:
        base = base_rates_fn(labels, fold.train_start, fold.train_end, exit_before=fold.test_start)
        cond = cond_rates_fn(labels, candidates, fold.train_start, fold.train_end, base, exit_before=fold.test_start)
        rows = collect_training_rows(
            labels, candidates, features, fold.train_start, fold.train_end, exit_before=fold.test_start
        )
        pipe = fit_stage_pipeline(
            rows, feature_names, template=template, backtest_cfg=backtest_cfg, bootstrap_models=bootstrap_models
        )
        prob_by_index: dict[int, list[float]] = {}
        if pipe is not None:
            trained_folds += 1
            prob_by_index, raws, cals, ys = predict_segment_probs(
                pipe,
                feature_names,
                labels=labels,
                candidates=candidates,
                features=features,
                start=fold.test_start,
                end=fold.test_end,
                base=base,
                cond=cond,
            )
            cal_raw.extend(raws)
            cal_cal.extend(cals)
            cal_y.extend(ys)
            fold_docs.append(
                {
                    "fold": fold.index,
                    "trained": True,
                    "implementation": pipe.implementation,
                    "model_id": pipe.model_id,
                    "calibration": pipe.calibration_method,
                    "n_train": len(rows),
                    "n_fit": pipe.n_fit,
                    "n_calibration": pipe.n_calibration,
                    "calibration_metrics": pipe.calibration_metrics,
                    "feature_count": len(feature_names),
                }
            )
        else:
            fold_docs.append(
                {
                    "fold": fold.index,
                    "trained": False,
                    "reason": "not enough labelled rows or single class",
                    "n_train": len(rows),
                }
            )
        fold_samples, fold_trades, fold_tested = evaluate_segment(
            labels=labels,
            candidates=candidates,
            bars=bars,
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
            horizon_bars=horizon_bars,
            fold_tag=fold.index,
            prob_by_index=prob_by_index,
            min_prob=theta_dir if prob_by_index else 0.0,
        )
        samples.extend(fold_samples)
        trades.extend(fold_trades)
        n_tested_total += fold_tested
    calibration_summary: dict[str, Any] = {}
    if cal_y:
        raw_metrics = binary_ece(cal_raw, cal_y, n_bins=int(backtest_cfg.ece_bins))
        cal_metrics = binary_ece(cal_cal, cal_y, n_bins=int(backtest_cfg.ece_bins))
        calibration_summary = {
            "n": len(cal_y),
            "brier_raw": raw_metrics["brier"],
            "brier_calibrated": cal_metrics["brier"],
            "ece_raw": raw_metrics["ece"],
            "ece_calibrated": cal_metrics["ece"],
            "reliability_raw": raw_metrics["reliability"],
            "reliability_calibrated": cal_metrics["reliability"],
        }
    probability_summary_doc = probability_summary(cal_cal, theta_dir) if cal_cal else {}
    return {
        "samples": samples,
        "trades": trades,
        "n_tested": n_tested_total,
        "folds": fold_docs,
        "trained_folds": trained_folds,
        "calibration_summary": calibration_summary,
        "probability_summary": probability_summary_doc,
        "cal_raw": cal_raw,
        "cal_cal": cal_cal,
        "cal_y": cal_y,
    }


def ablation_groups(feature_names: Sequence[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for name in feature_names:
        groups.setdefault(feature_group_of(name), []).append(name)
    # Only groups declared in FEATURE_GROUPS are testable; "other" stays always.
    return {g: names for g, names in groups.items() if g in FEATURE_GROUPS}


def final_pipeline(
    *,
    labels: Sequence[Any],
    candidates: Sequence[str],
    features: Sequence[Mapping[str, Any]] | None,
    dev_end: int,
    feature_names: Sequence[str],
    template: Any,
    backtest_cfg: Any,
) -> MetaPipeline | None:
    """Fit the deployable pipeline on all development rows (purged before holdout)."""

    rows = collect_training_rows(labels, candidates, features, 0, int(dev_end), exit_before=int(dev_end))
    return fit_stage_pipeline(rows, feature_names, template=template, backtest_cfg=backtest_cfg)
