"""Meta-label ML, calibration, Bayesian uncertainty and model registry (Phase 4, L3).

The baseline rule decides the candidate direction; the meta-label model
estimates P(TP before SL | baseline candidate) from causal features:
- LightGBM gradient-boosted trees (bounded size) when enough training rows exist,
  logistic regression as the fallback for small datasets;
- probability calibration on a held-out calibration slice (isotonic regression
  when >= `min_isotonic_samples`, Platt scaling otherwise);
- bootstrap resampling across training rows gives an uncertainty sigma and
  `confidence = clip(1 - 2 * sigma, 0, 1)`.

Every model is trained with fixed seeds and deterministic LightGBM settings so
the same data and configuration give identical predictions.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from core.config import atomic_write_text
from core.contracts import format_utc

MODEL_VERSION = "0.1.0"
MODEL_IDS = {"lightgbm": "lgbm", "logistic": "logreg"}
SUPPORTED_MODELS = ("lightgbm", "logistic")
SUPPORTED_CALIBRATORS = ("isotonic", "platt", "none")
EXTRA_FEATURES = ("candidate_dir",)
REGISTRY_SCHEMA_VERSION = "1.0.0"
_EPS = 1e-9


def _r(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), digits)


def _clip_prob(p: Any) -> np.ndarray:
    return np.clip(np.asarray(p, dtype=float), 1e-6, 1.0 - 1e-6)


def _sigmoid(z: Any) -> np.ndarray:
    arr = np.clip(np.asarray(z, dtype=float), -60.0, 60.0)
    return 1.0 / (1.0 + np.exp(-arr))


def _logit(p: Any) -> np.ndarray:
    arr = _clip_prob(p)
    return np.log(arr / (1.0 - arr))


def confidence_from_sigma(sigma: float) -> float:
    """Bayesian confidence proxy: 1 minus twice the bootstrap standard deviation."""

    return float(min(1.0, max(0.0, 1.0 - 2.0 * float(sigma))))


# --------------------------------------------------------------- calibration
@dataclass
class Calibrator:
    method: str = "identity"
    x: list[float] = field(default_factory=list)
    y: list[float] = field(default_factory=list)
    coef: float = 1.0
    intercept: float = 0.0
    n: int = 0

    @classmethod
    def identity(cls, n: int = 0) -> "Calibrator":
        return cls(method="identity", n=int(n))

    @classmethod
    def fit(
        cls,
        method: str | None,
        p_raw: Sequence[float] | np.ndarray,
        y: Sequence[int] | np.ndarray,
        *,
        min_isotonic_samples: int = 500,
    ) -> "Calibrator":
        p = _clip_prob(p_raw)
        labels = np.asarray(y, dtype=int)
        n = int(len(labels))
        if n == 0 or len(np.unique(labels)) < 2:
            return cls.identity(n)
        wanted = (method or "none").lower()
        if wanted == "none":
            return cls.identity(n)
        if wanted == "isotonic" and n >= int(min_isotonic_samples):
            from sklearn.isotonic import IsotonicRegression

            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
            iso.fit(p, labels)
            return cls(
                method="isotonic",
                x=[float(v) for v in iso.X_thresholds_],
                y=[float(v) for v in iso.y_thresholds_],
                n=n,
            )
        from sklearn.linear_model import LogisticRegression

        z = _logit(p).reshape(-1, 1)
        lr = LogisticRegression(C=1.0, solver="lbfgs", max_iter=500)
        lr.fit(z, labels)
        return cls(
            method="platt",
            coef=float(lr.coef_[0][0]),
            intercept=float(lr.intercept_[0]),
            n=n,
        )

    def apply(self, p_raw: Any) -> Any:
        p = _clip_prob(p_raw)
        scalar = np.ndim(p_raw) == 0
        if self.method == "isotonic" and len(self.x) >= 2:
            out = np.interp(p, np.asarray(self.x, dtype=float), np.asarray(self.y, dtype=float))
        elif self.method == "platt":
            out = _sigmoid(self.coef * _logit(p) + self.intercept)
        else:
            out = p
        out = np.clip(np.asarray(out, dtype=float), 0.0, 1.0)
        return float(out) if scalar else out

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "x": [float(v) for v in self.x],
            "y": [float(v) for v in self.y],
            "coef": float(self.coef),
            "intercept": float(self.intercept),
            "n": int(self.n),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Calibrator":
        return cls(
            method=str(data.get("method") or "identity"),
            x=[float(v) for v in data.get("x") or []],
            y=[float(v) for v in data.get("y") or []],
            coef=float(data.get("coef", 1.0)),
            intercept=float(data.get("intercept", 0.0)),
            n=int(data.get("n", 0)),
        )


def binary_ece(probs: Sequence[float] | np.ndarray, y: Sequence[int] | np.ndarray, n_bins: int = 10) -> dict[str, Any]:
    """Binary calibration metrics: Brier, ECE and a reliability table."""

    p = np.clip(np.asarray(probs, dtype=float), 0.0, 1.0)
    labels = np.asarray(y, dtype=int)
    n = int(len(labels))
    bins = max(1, int(n_bins))
    counts = [0] * bins
    conf_sum = [0.0] * bins
    acc_sum = [0.0] * bins
    brier = 0.0
    for pv, yv in zip(p, labels):
        brier += (float(pv) - float(yv)) ** 2
        b = min(bins - 1, max(0, int(float(pv) * bins)))
        counts[b] += 1
        conf_sum[b] += float(pv)
        acc_sum[b] += 1.0 if (float(pv) >= 0.5) == (int(yv) == 1) else 0.0
    ece = 0.0
    reliability: list[dict[str, Any]] = []
    for b, count in enumerate(counts):
        lo = b / bins
        hi = (b + 1) / bins
        if count == 0:
            reliability.append({"lower": round(lo, 3), "upper": round(hi, 3), "count": 0, "mean_confidence": None, "accuracy": None})
            continue
        mean_conf = conf_sum[b] / count
        acc = acc_sum[b] / count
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
        "n": n,
        "brier": _r(brier / n if n else None, 6),
        "ece": _r(ece, 6),
        "reliability": reliability,
    }


# --------------------------------------------------------------- preprocessing
@dataclass
class Standardizer:
    mean: list[float]
    scale: list[float]

    @classmethod
    def fit(cls, X: np.ndarray) -> "Standardizer":
        arr = np.asarray(X, dtype=float)
        if arr.ndim != 2 or arr.shape[1] == 0:
            return cls([], [])
        with np.errstate(all="ignore"):
            mean = np.nanmean(arr, axis=0)
            std = np.nanstd(arr, axis=0)
        mean = np.where(np.isfinite(mean), mean, 0.0)
        std = np.where(np.isfinite(std) & (std > 1e-12), std, 1.0)
        return cls([float(v) for v in mean], [float(v) for v in std])

    def transform(self, X: np.ndarray) -> np.ndarray:
        arr = np.asarray(X, dtype=float)
        Z = (arr - np.asarray(self.mean, dtype=float)) / np.asarray(self.scale, dtype=float)
        Z = np.where(np.isfinite(Z), Z, 0.0)
        return np.clip(Z, -8.0, 8.0)

    def as_dict(self) -> dict[str, Any]:
        return {"mean": [float(v) for v in self.mean], "scale": [float(v) for v in self.scale]}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Standardizer":
        return cls(
            mean=[float(v) for v in data.get("mean") or []],
            scale=[float(v) for v in data.get("scale") or []],
        )


def build_model_matrix(
    features: Sequence[Mapping[str, Any]],
    candidates: Sequence[str],
    feature_names: Sequence[str],
) -> np.ndarray:
    """Feature rows x names as float matrix (NaN for missing) plus candidate_dir."""

    n = len(features)
    names = list(feature_names)
    X = np.full((n, len(names) + 1), np.nan, dtype=float)
    for i in range(n):
        row = features[i] or {}
        for j, name in enumerate(names):
            value = row.get(name)
            if value is None:
                continue
            try:
                fv = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                X[i, j] = fv
        cand = candidates[i] if i < len(candidates) else "NONE"
        X[i, len(names)] = 1.0 if cand == "UP" else (0.0 if cand == "DOWN" else np.nan)
    return X


# --------------------------------------------------------------------- models
@dataclass
class MetaModel:
    kind: str
    feature_names: list[str]
    seed: int
    standardizer: Standardizer | None = None
    booster_text: str | None = None
    coefficients: list[float] | None = None
    intercept: float = 0.0
    _estimator: Any = field(default=None, repr=False, compare=False)

    @property
    def model_id(self) -> str:
        return MODEL_IDS.get(self.kind, self.kind)

    def _load(self) -> Any:
        if self._estimator is not None:
            return self._estimator
        if self.kind == "lightgbm":
            import lightgbm as lgb

            self._estimator = lgb.Booster(model_str=self.booster_text)
        else:
            self._estimator = (np.asarray(self.coefficients, dtype=float), float(self.intercept))
        return self._estimator

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(X, dtype=float))
        if self.kind == "lightgbm":
            booster = self._load()
            preds = np.asarray(booster.predict(arr), dtype=float).reshape(-1)
            return _clip_prob(preds)
        coef, intercept = self._load()
        Z = self.standardizer.transform(arr) if self.standardizer is not None else arr
        return _clip_prob(_sigmoid(Z @ coef + intercept))

    def feature_importance(self) -> dict[str, float]:
        if self.kind == "lightgbm":
            booster = self._load()
            values = np.asarray(booster.feature_importance(importance_type="gain"), dtype=float)
        else:
            coef, _ = self._load()
            values = np.abs(np.asarray(coef, dtype=float))
        names = list(self.feature_names)
        if len(values) != len(names):
            return {}
        total = float(values.sum())
        if total <= 0.0:
            return {}
        return {name: float(v / total) for name, v in zip(names, values)}

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "feature_names": list(self.feature_names),
            "seed": int(self.seed),
            "standardizer": self.standardizer.as_dict() if self.standardizer is not None else None,
            "booster_text": self.booster_text,
            "coefficients": [float(v) for v in self.coefficients] if self.coefficients is not None else None,
            "intercept": float(self.intercept),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MetaModel":
        std = data.get("standardizer")
        coef = data.get("coefficients")
        return cls(
            kind=str(data.get("kind") or "logistic"),
            feature_names=[str(v) for v in data.get("feature_names") or []],
            seed=int(data.get("seed", 42)),
            standardizer=Standardizer.from_dict(std) if isinstance(std, Mapping) else None,
            booster_text=data.get("booster_text"),
            coefficients=[float(v) for v in coef] if coef is not None else None,
            intercept=float(data.get("intercept", 0.0)),
        )


def _fit_meta_model(
    X: np.ndarray,
    y: np.ndarray,
    *,
    kind: str,
    feature_names: Sequence[str],
    seed: int,
) -> MetaModel | None:
    arr = np.asarray(X, dtype=float)
    labels = np.asarray(y, dtype=int)
    if len(labels) < 20 or len(np.unique(labels)) < 2:
        return None
    if kind == "lightgbm":
        try:
            from lightgbm import LGBMClassifier
        except ImportError:
            return _fit_meta_model(arr, labels, kind="logistic", feature_names=feature_names, seed=seed)
        clf = LGBMClassifier(
            n_estimators=100,
            num_leaves=15,
            max_depth=4,
            learning_rate=0.04,
            min_child_samples=20,
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=0.8,
            reg_alpha=0.5,
            reg_lambda=1.0,
            random_state=int(seed),
            n_jobs=1,
            deterministic=True,
            force_row_wise=True,
            verbose=-1,
        )
        clf.fit(arr, labels)
        return MetaModel(
            kind="lightgbm",
            feature_names=list(feature_names),
            seed=int(seed),
            booster_text=clf.booster_.model_to_string(),
        )
    if kind == "logistic":
        from sklearn.linear_model import LogisticRegression

        std = Standardizer.fit(arr)
        lr = LogisticRegression(C=1.0, solver="lbfgs", max_iter=1000)
        lr.fit(std.transform(arr), labels)
        return MetaModel(
            kind="logistic",
            feature_names=list(feature_names),
            seed=int(seed),
            standardizer=std,
            coefficients=[float(v) for v in lr.coef_[0]],
            intercept=float(lr.intercept_[0]),
        )
    return None


@dataclass
class MetaPipeline:
    model: MetaModel
    calibrator: Calibrator
    bootstrap: list[MetaModel] = field(default_factory=list)
    calibration_metrics: dict[str, Any] = field(default_factory=dict)
    n_fit: int = 0
    n_calibration: int = 0
    feature_names: list[str] = field(default_factory=list)

    @property
    def model_id(self) -> str:
        return self.model.model_id

    @property
    def implementation(self) -> str:
        return self.model.kind

    @property
    def calibration_method(self) -> str:
        return self.calibrator.method

    @property
    def n_features(self) -> int:
        return len(self.feature_names) - len(EXTRA_FEATURES)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        return self.model.predict_raw(X) if np.ndim(X) > 1 else np.atleast_1d(self.model.predict_raw(X))

    def predict_calibrated(self, X: np.ndarray) -> np.ndarray:
        raw = self.predict_raw(X)
        return np.atleast_1d(np.asarray(self.calibrator.apply(raw), dtype=float))

    def predict_with_uncertainty(self, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        raw = self.predict_raw(X)
        p = np.atleast_1d(np.asarray(self.calibrator.apply(raw), dtype=float))
        if self.bootstrap:
            preds = np.vstack(
                [np.atleast_1d(np.asarray(self.calibrator.apply(m.predict_raw(X)), dtype=float)) for m in self.bootstrap]
            )
            sigma = preds.std(axis=0)
        else:
            n = max(1, int(self.n_calibration))
            sigma = np.sqrt(np.clip(p * (1.0 - p), 0.0, 0.25) / (n + 1.0))
        return p, sigma

    def feature_importance(self) -> dict[str, float]:
        return self.model.feature_importance()

    def as_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "implementation": self.implementation,
            "model_version": MODEL_VERSION,
            "feature_names": list(self.feature_names or self.model.feature_names),
            "model": self.model.as_dict(),
            "calibrator": self.calibrator.as_dict(),
            "bootstrap": [m.as_dict() for m in self.bootstrap],
            "calibration_metrics": self.calibration_metrics,
            "n_fit": int(self.n_fit),
            "n_calibration": int(self.n_calibration),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MetaPipeline":
        return cls(
            model=MetaModel.from_dict(data["model"]),
            calibrator=Calibrator.from_dict(data.get("calibrator") or {}),
            bootstrap=[MetaModel.from_dict(m) for m in data.get("bootstrap") or []],
            calibration_metrics=dict(data.get("calibration_metrics") or {}),
            n_fit=int(data.get("n_fit", 0)),
            n_calibration=int(data.get("n_calibration", 0)),
            feature_names=[str(v) for v in data.get("feature_names") or data["model"].get("feature_names") or []],
        )


def fit_meta_pipeline(
    X: np.ndarray,
    y: np.ndarray,
    *,
    configured_model: str,
    calibration: str | None,
    seed: int,
    feature_names: Sequence[str],
    cal_fraction: float = 0.25,
    bootstrap_models: int = 4,
    min_rows: int = 60,
    min_cal_rows: int = 15,
    min_rows_for_configured: int = 500,
    min_isotonic_samples: int = 500,
    n_bins: int = 10,
) -> MetaPipeline | None:
    """Train meta model on the first (1 - cal_fraction) rows, calibrate on the rest."""

    arr = np.asarray(X, dtype=float)
    labels = np.asarray(y, dtype=int)
    n = int(len(labels))
    if n < int(min_rows) or len(np.unique(labels)) < 2:
        return None
    n_fit = int(round(n * (1.0 - float(cal_fraction))))
    if n - n_fit < int(min_cal_rows):
        n_fit = n - int(min_cal_rows)
    if n_fit < 20 or n - n_fit < 5:
        return None
    X_fit, y_fit = arr[:n_fit], labels[:n_fit]
    X_cal, y_cal = arr[n_fit:], labels[n_fit:]
    if len(np.unique(y_fit)) < 2:
        return None
    kind = configured_model if configured_model in SUPPORTED_MODELS else "logistic"
    if kind == "lightgbm" and n_fit < int(min_rows_for_configured):
        kind = "logistic"
    model = _fit_meta_model(X_fit, y_fit, kind=kind, feature_names=feature_names, seed=seed)
    if model is None:
        return None
    raw_cal = model.predict_raw(X_cal)
    calibrator = Calibrator.fit(calibration, raw_cal, y_cal, min_isotonic_samples=min_isotonic_samples)
    cal_probs = np.asarray(calibrator.apply(raw_cal), dtype=float)
    raw_metrics = binary_ece(raw_cal, y_cal, n_bins=n_bins)
    cal_metrics = binary_ece(cal_probs, y_cal, n_bins=n_bins)
    metrics = {
        "n_fit": int(n_fit),
        "n_calibration": int(n - n_fit),
        "brier_raw": raw_metrics["brier"],
        "brier_calibrated": cal_metrics["brier"],
        "ece_raw": raw_metrics["ece"],
        "ece_calibrated": cal_metrics["ece"],
        "reliability_raw": raw_metrics["reliability"],
        "reliability_calibrated": cal_metrics["reliability"],
        "positive_rate": round(float(labels.mean()), 4),
        "calibration_method": calibrator.method,
    }
    bootstrap: list[MetaModel] = []
    if int(bootstrap_models) > 0:
        rng = np.random.default_rng(int(seed) + 1000)
        for b in range(int(bootstrap_models)):
            idx = rng.integers(0, n_fit, size=n_fit)
            yb = y_fit[idx]
            if len(np.unique(yb)) < 2:
                continue
            bm = _fit_meta_model(X_fit[idx], yb, kind=kind, feature_names=feature_names, seed=int(seed) + 1 + b)
            if bm is not None:
                bootstrap.append(bm)
    return MetaPipeline(
        model=model,
        calibrator=calibrator,
        bootstrap=bootstrap,
        calibration_metrics=metrics,
        n_fit=int(n_fit),
        n_calibration=int(n - n_fit),
        feature_names=list(feature_names),
    )


def top_feature_reasons(importance: Mapping[str, float], limit: int = 3) -> list[str]:
    items = [(float(v), k) for k, v in importance.items() if k not in EXTRA_FEATURES and float(v) > 0.0]
    items.sort(key=lambda item: (-item[0], item[1]))
    return [f"Top feature: {name} (importance {value:.0%})" for value, name in items[: int(limit)]]


# ------------------------------------------------------------------- registry
class ModelRegistry:
    """Registry of trained models, OOS metrics, data hash and release status."""

    def __init__(self, data_dir: Path | str) -> None:
        self.root = Path(data_dir) / "models"
        self.path = self.root / "registry.json"

    def load(self) -> dict[str, Any]:
        doc: dict[str, Any] = {"schema_version": REGISTRY_SCHEMA_VERSION, "updated_utc": None, "models": {}}
        if not self.path.is_file():
            return doc
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return doc
        if isinstance(raw, dict) and isinstance(raw.get("models"), dict):
            doc.update(raw)
        return doc

    def save(self, doc: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        doc["updated_utc"] = format_utc(datetime.now(timezone.utc))
        atomic_write_text(self.path, json.dumps(doc, indent=2, sort_keys=True) + "\n")

    def upsert(self, template_id: str, entry: Mapping[str, Any]) -> dict[str, Any]:
        doc = self.load()
        doc["models"][template_id] = dict(entry)
        self.save(doc)
        return doc

    def entries(self) -> list[dict[str, Any]]:
        doc = self.load()
        return [dict(value, template_id=key) for key, value in sorted(doc["models"].items())]


def artifact_path(data_dir: Path | str, template_id: str) -> Path:
    return Path(data_dir) / "models" / f"{template_id}_meta_model.json"


def save_artifact(data_dir: Path | str, template_id: str, pipeline: MetaPipeline) -> Path:
    path = artifact_path(data_dir, template_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(pipeline.as_dict(), indent=2, sort_keys=True) + "\n")
    return path


def load_artifact(data_dir: Path | str, template_id: str) -> MetaPipeline | None:
    path = artifact_path(data_dir, template_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    try:
        return MetaPipeline.from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None
