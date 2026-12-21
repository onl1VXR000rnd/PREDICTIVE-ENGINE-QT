"""Phase 2 (L1): Market State models - EWMA, GJR-GARCH, HMM 3-state, Kalman trend.

Components:
- EwmaVol          : baseline conditional variance (lambda EWMA)
- GjrGarch         : GJR-GARCH(1,1) via `arch`, 1-step and h-step variance forecast
- RegimeHmm        : 3-state Gaussian HMM (calm < active < stress ordered by |return|)
- KalmanTrend      : local linear trend on log price (level, slope, slope z-score)
- MarketStateAnalyzer : fits the models on closed bars (no lookahead) and evaluates
                         GJR-GARCH vs EWMA OOS (QLIKE, MSE) plus HMM OOS likelihood.
- MarketStateStore : persists per-bar state + evaluation to DuckDB and JSON.

All fits use only bars whose close time is <= the target bar close. The analyzer
accepts bars already filtered by the caller.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import duckdb
import numpy as np

from core.config import MarketStateSettings, atomic_write_text
from core.contracts import format_utc, tf_minutes
from core.data_feed import Bar

_EPS = 1e-12
_HMM_SEEDS = (13, 29, 47)


def _round(value: float, digits: int = 6) -> float:
    if value is None or not math.isfinite(float(value)):
        return 0.0
    return round(float(value), digits)


def _finite(value: float) -> bool:
    return value is not None and math.isfinite(float(value))


def _settings_fingerprint(settings: MarketStateSettings) -> str:
    return hashlib.sha256(settings.model_dump_json().encode("utf-8")).hexdigest()[:16]


def _tf_delta(timeframe: str) -> timedelta:
    return timedelta(minutes=tf_minutes(timeframe))


# ------------------------------------------------------------------- EWMA
class EwmaVol:
    """Exponentially weighted moving average variance baseline."""

    def __init__(self, lam: float = 0.94) -> None:
        self.lam = float(lam)

    def forecasts(self, returns: np.ndarray) -> np.ndarray:
        """Variance forecast for returns[t] using returns[0..t-1] (no lookahead)."""

        n = len(returns)
        if n == 0:
            return np.zeros(0, dtype=float)
        # Causal seed: only the first return is used to initialize the recursion.
        prev = max(float(returns[0]) ** 2, _EPS)
        out = np.empty(n, dtype=float)
        lam = self.lam
        for index in range(n):
            out[index] = prev
            prev = lam * prev + (1.0 - lam) * float(returns[index]) ** 2
        return out

    def next_variance(self, returns: np.ndarray) -> float:
        forecasts = self.forecasts(returns)
        if len(forecasts) == 0:
            return 0.0
        return float(self.lam * forecasts[-1] + (1.0 - self.lam) * float(returns[-1]) ** 2)


# --------------------------------------------------------------- GJR-GARCH
@dataclass
class GjrFit:
    mu: float
    omega: float
    alpha: float
    gamma: float
    beta: float
    sigma2_last: float
    residual_last: float
    conditional_variance: np.ndarray

    def next_variance(self) -> float:
        return _gjr_step(self, self.sigma2_last, self.residual_last)

    def horizon_variance(self, horizon: int) -> float:
        """Cumulative variance over `horizon` future bars (symmetric expected shock)."""

        horizon = max(1, int(horizon))
        persistence = self.alpha + 0.5 * self.gamma + self.beta
        variance = self.next_variance()
        total = 0.0
        for _ in range(horizon):
            total += max(variance, _EPS)
            expected = self.omega + persistence * variance
            variance = max(expected, _EPS)
        return max(total, _EPS)


def _gjr_step(params: GjrFit, sigma2_prev: float, residual_prev: float) -> float:
    shock = residual_prev * residual_prev
    asymmetry = params.gamma if residual_prev < 0 else 0.0
    value = params.omega + (params.alpha + asymmetry) * shock + params.beta * sigma2_prev
    return max(float(value), _EPS)


class GjrGarch:
    """GJR-GARCH(1,1) fit wrapper around the `arch` package (percent-scaled returns)."""

    def fit(self, returns: np.ndarray, *, show_warning: bool = False) -> GjrFit:
        from arch import arch_model

        series = np.asarray(returns, dtype=float)
        model = arch_model(series, mean="Constant", vol="GARCH", p=1, o=1, q=1, dist="normal")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = model.fit(disp="off", show_warning=show_warning)
        params = result.params
        mu = float(params.get("mu", 0.0))
        omega = float(params.get("omega", 0.0))
        alpha = float(params.get("alpha[1]", 0.0))
        gamma = float(params.get("gamma[1]", 0.0))
        beta = float(params.get("beta[1]", 0.0))
        if not all(_finite(v) for v in (mu, omega, alpha, gamma, beta)) or omega <= 0 or beta < 0:
            raise ValueError("invalid GJR-GARCH parameter estimates")
        cond_vol = np.asarray(result.conditional_volatility, dtype=float)
        if len(cond_vol) == 0 or not np.all(np.isfinite(cond_vol)):
            raise ValueError("invalid GJR-GARCH conditional volatility")
        cond_var = cond_vol * cond_vol
        return GjrFit(
            mu=mu,
            omega=omega,
            alpha=max(alpha, 0.0),
            gamma=float(gamma),
            beta=beta,
            sigma2_last=float(cond_var[-1]),
            residual_last=float(series[-1] - mu),
            conditional_variance=cond_var,
        )


# ------------------------------------------------------------------- HMM
class RegimeHmm:
    """Three-state Gaussian HMM ordered by state volatility: calm < active < stress."""

    def fit(self, returns: np.ndarray, *, n_iter: int = 60, seeds: Sequence[int] = _HMM_SEEDS) -> dict[str, Any]:
        from hmmlearn.hmm import GaussianHMM

        series = np.asarray(returns, dtype=float)
        scale = float(np.std(series)) or 1.0
        # Rolling 5-bar realized volatility gives the HMM a smoother regime signal
        # than single-bar |return| while keeping the latest point causal.
        vol_window = min(5, len(series))
        squares = series * series
        csum = np.cumsum(np.insert(squares, 0, 0.0))
        ends = np.arange(1, len(series) + 1)
        starts = np.maximum(0, ends - vol_window)
        rolling_vol = np.sqrt((csum[ends] - csum[starts]) / (ends - starts))
        log_vol = np.log(rolling_vol + 1e-12)
        vol_scale = float(np.std(log_vol)) or 1.0
        vol_mean = float(np.mean(log_vol))
        features = np.column_stack([series / scale, (log_vol - vol_mean) / vol_scale])

        best_model = None
        best_score = -math.inf
        hmm_logger = logging.getLogger("hmmlearn")
        previous_level = hmm_logger.level
        hmm_logger.setLevel(logging.ERROR)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                for seed in seeds:
                    model = GaussianHMM(
                        n_components=3,
                        covariance_type="full",
                        n_iter=int(n_iter),
                        tol=1e-3,
                        random_state=int(seed),
                        min_covar=1e-3,
                    )
                    try:
                        model.fit(features)
                        score = float(model.score(features))
                    except Exception:
                        continue
                    if math.isfinite(score) and score > best_score:
                        best_score = score
                        best_model = model
        finally:
            hmm_logger.setLevel(previous_level)
        if best_model is None:
            raise ValueError("HMM fit failed for all seeds")

        means = best_model.means_[:, 1]
        order = list(np.argsort(means))
        proba = best_model.predict_proba(features)
        states = best_model.predict(features)
        remap = {old: new for new, old in enumerate(order)}
        mapped_states = np.array([remap[int(s)] for s in states], dtype=int)
        reordered_proba = proba[:, order]
        occupancy = np.bincount(mapped_states, minlength=3) / max(1, len(mapped_states))
        abs_returns = np.abs(series)
        state_means = []
        for state in range(3):
            mask = mapped_states == state
            state_means.append(float(np.mean(abs_returns[mask])) if np.any(mask) else 0.0)
        return {
            "latest_probabilities": reordered_proba[-1],
            "mapped_states": mapped_states,
            "occupancy": occupancy,
            "state_means_abs_return": state_means,
            "loglik": best_score,
            "scale": scale,
            "model": best_model,
            "order": order,
            "log_vol_mean": vol_mean,
            "log_vol_scale": vol_scale,
            "n_observations": len(series),
        }


# ---------------------------------------------------------------- Kalman
class KalmanTrend:
    """Local linear trend model on log price: state = [level, slope]."""

    def __init__(self, q_level: float, q_slope: float, r_obs: float, z_threshold: float = 1.5) -> None:
        self.q_level = float(q_level)
        self.q_slope = float(q_slope)
        self.r_obs = float(r_obs)
        self.z_threshold = float(z_threshold)

    def run(self, closes: np.ndarray, pip_size: float) -> dict[str, Any]:
        prices = np.asarray(closes, dtype=float)
        if len(prices) < 2 or np.any(prices <= 0):
            raise ValueError("Kalman trend requires at least 2 positive prices")
        y = np.log(prices)
        F = np.array([[1.0, 1.0], [0.0, 1.0]])
        Q = np.array([[self.q_level, 0.0], [0.0, self.q_slope]])
        x = np.array([float(y[0]), 0.0])
        P = np.array([[1.0, 0.0], [0.0, 1e-4]])
        zs = np.empty(len(y), dtype=float)
        slopes = np.empty(len(y), dtype=float)
        for index in range(len(y)):
            if index > 0:
                x = F @ x
                P = F @ P @ F.T + Q
            innovation = float(y[index]) - float(x[0])
            S = float(P[0, 0]) + self.r_obs
            gain = P[:, 0] / S
            x = x + gain * innovation
            P = P - np.outer(gain, P[0, :])
            P = 0.5 * (P + P.T)
            slope_var = float(P[1, 1])
            zs[index] = float(x[1]) / math.sqrt(slope_var) if slope_var > _EPS else 0.0
            slopes[index] = float(x[1]) * float(prices[index]) / pip_size if pip_size > 0 else 0.0

        level_price = float(math.exp(float(x[0])))
        last_price = float(prices[-1])
        slope_log = float(x[1])
        slope_pips = slope_log * last_price / pip_size if pip_size > 0 else 0.0
        z_score = float(zs[-1])
        if z_score >= self.z_threshold:
            regime = "BULLISH"
        elif z_score <= -self.z_threshold:
            regime = "BEARISH"
        else:
            regime = "NEUTRAL"
        return {
            "level": level_price,
            "slope_pips_per_bar": slope_pips,
            "z_score": z_score,
            "regime": regime,
            "z_series": zs,
            "slope_series": slopes,
        }


# ----------------------------------------------------------- evaluation L1
def evaluate_l1(
    returns_pct: np.ndarray,
    settings: MarketStateSettings,
    *,
    timeframe: str,
) -> dict[str, Any]:
    """Walk-forward OOS evaluation of GJR-GARCH vs EWMA and HMM log-likelihood.

    returns_pct: bar log-returns in percent (100 * log(close_t / close_{t-1})).
    Every forecast for index t uses only information available at t-1.
    """

    r = np.asarray(returns_pct, dtype=float)
    n = len(r)
    ewma = EwmaVol(settings.ewma_lambda).forecasts(r)
    start = max(settings.garch_min_observations, n - settings.eval_window_bars)
    result: dict[str, Any] = {
        "available": False,
        "window": {
            "returns_total": int(n),
            "eval_start_index": int(start),
            "eval_window_bars": int(settings.eval_window_bars),
            "refit_interval_bars": int(settings.eval_refit_interval_bars),
        },
        "garch": {"qlike": None, "mse": None},
        "ewma": {"qlike": None, "mse": None},
        "garch_beats_ewma_qlike": None,
        "garch_beats_ewma_mse": None,
        "delta_qlike_ewma_minus_garch": None,
        "n_eval": 0,
        "n_refits": 0,
        "hmm": {
            "available": False,
            "oos_loglik_per_bar": None,
            "n_eval": 0,
            "stable": False,
            "state_occupancy": None,
        },
    }
    if start >= n - 1 or start < 60:
        result["note"] = "insufficient history for out-of-sample evaluation"
        return result

    gjr_model = GjrGarch()
    garch_forecasts: dict[int, float] = {}
    fit: GjrFit | None = None
    refits = 0
    for t in range(start, n):
        need_refit = fit is None or (t - start) % max(1, settings.eval_refit_interval_bars) == 0
        if need_refit:
            try:
                fit = gjr_model.fit(r[:t])
                refits += 1
                forecast = fit.next_variance()
            except Exception:
                fit = None
                forecast = None
        else:
            assert fit is not None
            residual = float(r[t - 1] - fit.mu)
            forecast = _gjr_step(fit, garch_forecasts[t - 1], residual)
        if forecast is not None and math.isfinite(forecast):
            garch_forecasts[t] = max(float(forecast), _EPS)

    common = [t for t in range(start, n) if t in garch_forecasts]
    if len(common) >= 10:
        rv = r[common] ** 2
        f_g = np.array([garch_forecasts[t] for t in common], dtype=float)
        f_e = np.array([max(float(ewma[t]), _EPS) for t in common], dtype=float)
        q_g = float(np.mean(np.log(f_g) + rv / f_g))
        q_e = float(np.mean(np.log(f_e) + rv / f_e))
        m_g = float(np.mean((rv - f_g) ** 2))
        m_e = float(np.mean((rv - f_e) ** 2))
        result.update(
            {
                "available": True,
                "garch": {"qlike": _round(q_g, 10), "mse": _round(m_g, 10)},
                "ewma": {"qlike": _round(q_e, 10), "mse": _round(m_e, 10)},
                "garch_beats_ewma_qlike": bool(q_g <= q_e),
                "garch_beats_ewma_mse": bool(m_g <= m_e),
                "delta_qlike_ewma_minus_garch": _round(q_e - q_g, 10),
                "n_eval": len(common),
                "n_refits": refits,
            }
        )

    # HMM out-of-sample log-likelihood on walk-forward chunks.
    hmm_start = max(settings.hmm_min_observations, n - settings.eval_window_bars)
    chunks = settings.eval_refit_interval_bars
    if n - hmm_start >= 10 and hmm_start >= settings.hmm_min_observations:
        total_ll = 0.0
        total_points = 0
        regime_hmm = RegimeHmm()
        last_fit: dict[str, Any] | None = None
        for chunk_start in range(hmm_start, n, chunks):
            train = r[max(0, chunk_start - settings.hmm_window_bars) : chunk_start]
            test = r[chunk_start : min(n, chunk_start + chunks)]
            if len(train) < settings.hmm_min_observations or len(test) == 0:
                continue
            try:
                fit_info = regime_hmm.fit(train, n_iter=min(settings.hmm_n_iter, 40), seeds=(_HMM_SEEDS[0],))
            except Exception:
                continue
            last_fit = fit_info
            scale = fit_info["scale"]
            hist_tail = r[max(0, chunk_start - 4) : chunk_start]
            combined = np.concatenate([hist_tail, test])
            vol_window = min(5, len(combined))
            squares = combined * combined
            csum = np.cumsum(np.insert(squares, 0, 0.0))
            ends = np.arange(1, len(combined) + 1)
            starts = np.maximum(0, ends - vol_window)
            rolling_vol = np.sqrt((csum[ends] - csum[starts]) / (ends - starts))
            log_vol = np.log(rolling_vol + 1e-12)[-len(test) :]
            vol_col = (log_vol - fit_info["log_vol_mean"]) / fit_info["log_vol_scale"]
            features = np.column_stack([test / scale, vol_col])
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    ll = float(fit_info["model"].score(features))
            except Exception:
                continue
            if math.isfinite(ll):
                total_ll += ll
                total_points += len(test)
        if total_points >= 10 and last_fit is not None:
            occupancy = last_fit["occupancy"]
            means = last_fit["state_means_abs_return"]
            stable = bool(
                len(means) == 3
                and means[0] < means[1] < means[2]
                and float(np.max(occupancy)) < 0.99
                and float(np.min(occupancy)) > 0.0
            )
            result["hmm"] = {
                "available": True,
                "oos_loglik_per_bar": _round(total_ll / total_points, 6),
                "n_eval": int(total_points),
                "stable": stable,
                "state_occupancy": [round(float(v), 4) for v in occupancy],
                "state_means_abs_return": [round(float(v), 6) for v in means],
            }
    return result


# --------------------------------------------------------------- Analyzer
class MarketStateAnalyzer:
    """Computes L1 market state for one symbol/timeframe on closed bars."""

    def __init__(self, settings: MarketStateSettings | None = None) -> None:
        self.settings = settings or MarketStateSettings()

    def analyze(
        self,
        bars: Sequence[Bar],
        *,
        symbol: str,
        timeframe: str,
        pip_size: float,
        horizon_bars: int,
        generated_utc: datetime | None = None,
    ) -> dict[str, Any]:
        cfg = self.settings
        now = generated_utc or datetime.now(timezone.utc)
        ordered = sorted(bars, key=lambda b: b.open_time_utc)
        closes = np.array([float(b.close) for b in ordered], dtype=float)
        n_bars = len(ordered)
        as_of = format_utc(ordered[-1].open_time_utc + _tf_delta(timeframe)) if n_bars else None
        doc: dict[str, Any] = {
            "schema_version": "1.0.0",
            "kind": "market_state",
            "symbol": symbol,
            "timeframe": timeframe,
            "as_of_bar_close_utc": as_of,
            "generated_utc": format_utc(now),
            "bars_used": n_bars,
            "horizon_bars": int(horizon_bars),
            "pip_size": float(pip_size),
            "volatility": None,
            "regime": None,
            "trend": None,
            "trend_regime": "NEUTRAL",
            "diagnostics": {"notes": []},
            "series": [],
        }
        notes: list[str] = []
        if n_bars < cfg.garch_min_observations:
            notes.append("insufficient_bars")
            doc["diagnostics"] = {
                "notes": notes,
                "settings_fingerprint": _settings_fingerprint(self.settings),
            }
            return doc

        log_returns = np.diff(np.log(closes))
        r_pct = log_returns * 100.0
        last_price = float(closes[-1])
        tf_min = tf_minutes(timeframe)
        bars_per_year = 252.0 * 1440.0 / max(1, tf_min)
        diagnostics: dict[str, Any] = {
            "notes": notes,
            "settings_fingerprint": _settings_fingerprint(self.settings),
        }

        # ---- volatility (GJR-GARCH with EWMA fallback)
        garch_fit: GjrFit | None = None
        garch_window = r_pct[-cfg.garch_window_bars :]
        try:
            garch_fit = GjrGarch().fit(garch_window) if len(garch_window) >= 60 else None
        except Exception:
            garch_fit = None
        ewma = EwmaVol(cfg.ewma_lambda)
        ewma_var = ewma.next_variance(r_pct)
        if garch_fit is not None:
            variance_h = garch_fit.horizon_variance(horizon_bars)
            sigma_bar_pct = math.sqrt(max(garch_fit.next_variance(), _EPS))
            method = "gjr_garch"
            diagnostics["garch_params"] = {
                "mu": _round(garch_fit.mu, 8),
                "omega": _round(garch_fit.omega, 8),
                "alpha": _round(garch_fit.alpha, 6),
                "gamma": _round(garch_fit.gamma, 6),
                "beta": _round(garch_fit.beta, 6),
            }
        else:
            variance_h = 0.0
            var = max(ewma_var, _EPS)
            for _ in range(max(1, int(horizon_bars))):
                variance_h += var
                var = cfg.ewma_lambda * var
            sigma_bar_pct = math.sqrt(max(ewma_var, _EPS))
            method = "ewma"
            notes.append("garch_fallback_ewma")
        sigma_bar_pips = last_price * (sigma_bar_pct / 100.0) / pip_size
        sigma_h_pips = last_price * (math.sqrt(variance_h) / 100.0) / pip_size
        annualized_pct = sigma_bar_pct * math.sqrt(bars_per_year)
        doc["volatility"] = {
            "forecast_sigma_pips": _round(max(0.0, sigma_h_pips), 4),
            "method": method,
            "annualized_pct": _round(max(0.0, annualized_pct), 4),
            "horizon_bars": int(horizon_bars),
        }
        diagnostics["sigma_per_bar_pips"] = _round(max(0.0, sigma_bar_pips), 4)
        diagnostics["garch_fit_ok"] = garch_fit is not None

        # ---- regime (HMM 3-state with deterministic volatility fallback)
        hmm_window = log_returns[-cfg.hmm_window_bars :]
        hmm_fit: dict[str, Any] | None = None
        if len(hmm_window) >= cfg.hmm_min_observations:
            try:
                hmm_fit = RegimeHmm().fit(hmm_window, n_iter=cfg.hmm_n_iter)
            except Exception:
                hmm_fit = None
        if hmm_fit is not None:
            probs = np.asarray(hmm_fit["latest_probabilities"], dtype=float)
            probs = np.clip(probs, 0.0, 1.0)
            total = float(np.sum(probs))
            probs = probs / total if total > _EPS else np.array([1.0 / 3.0] * 3)
            rounded = [round(float(v), 6) for v in probs]
            residual = round(1.0 - sum(rounded), 6)
            top = int(np.argmax(probs))
            rounded[top] = round(max(0.0, min(1.0, rounded[top] + residual)), 6)
            labels = ("calm", "active", "stress")
            doc["regime"] = {
                "calm": rounded[0],
                "active": rounded[1],
                "stress": rounded[2],
                "label": labels[top],
            }
            diagnostics["hmm_fit_ok"] = True
            diagnostics["hmm_occupancy"] = {
                labels[i]: round(float(v), 4) for i, v in enumerate(hmm_fit["occupancy"])
            }
            diagnostics["hmm_state_means_abs_return"] = [
                round(float(v), 6) for v in hmm_fit["state_means_abs_return"]
            ]
            hmm_states = hmm_fit["mapped_states"]
            hmm_offset = len(log_returns) - len(hmm_window)
        else:
            ewma_hist = ewma.forecasts(r_pct[-cfg.hmm_window_bars :])
            q30, q70 = np.quantile(ewma_hist, [0.30, 0.70]) if len(ewma_hist) >= 3 else (0.0, 0.0)
            current = ewma.next_variance(r_pct)
            if current >= q70 and q70 > q30:
                doc["regime"] = {"calm": 0.1, "active": 0.25, "stress": 0.65, "label": "stress"}
            elif current <= q30 and q70 > q30:
                doc["regime"] = {"calm": 0.65, "active": 0.25, "stress": 0.1, "label": "calm"}
            else:
                doc["regime"] = {"calm": 0.2, "active": 0.6, "stress": 0.2, "label": "active"}
            diagnostics["hmm_fit_ok"] = False
            notes.append("hmm_fallback_vol_quantile")
            hmm_states = None
            hmm_offset = 0

        # ---- trend (Kalman local linear trend)
        kalman = KalmanTrend(
            q_level=cfg.kalman_q_level,
            q_slope=cfg.kalman_q_slope,
            r_obs=cfg.kalman_r_obs,
            z_threshold=cfg.kalman_z_threshold,
        )
        kalman_window_bars = min(n_bars, max(cfg.garch_window_bars, cfg.kalman_window_bars))
        kalman_result = kalman.run(closes[-kalman_window_bars:], pip_size)
        doc["trend"] = {
            "kalman_level": _round(kalman_result["level"], 6),
            "kalman_slope_pips_per_bar": _round(kalman_result["slope_pips_per_bar"], 6),
            "z_score": _round(kalman_result["z_score"], 6),
        }
        doc["trend_regime"] = kalman_result["regime"]
        diagnostics["kalman_z_threshold"] = cfg.kalman_z_threshold

        # ---- sparkline series (last 60 bars, no lookahead per point)
        series_len = min(60, n_bars)
        ewma_all = ewma.forecasts(r_pct)
        ewma_for_bars = np.concatenate([[ewma_all[0]], ewma_all])
        garch_cond = garch_fit.conditional_variance if garch_fit is not None else None
        garch_offset = len(r_pct) - len(garch_cond) if garch_cond is not None else 0
        z_series = kalman_result["z_series"]
        z_offset = n_bars - len(z_series)
        series: list[dict[str, Any]] = []
        for bar_index in range(n_bars - series_len, n_bars):
            bar = ordered[bar_index]
            ewma_var_bar = float(ewma_for_bars[bar_index])
            ewma_sigma_pips = last_price * (math.sqrt(max(ewma_var_bar, _EPS)) / 100.0) / pip_size
            garch_sigma_pips = None
            if garch_cond is not None:
                g_index = bar_index - 1 - garch_offset
                if 0 <= g_index < len(garch_cond):
                    garch_sigma_pips = _round(
                        last_price * (math.sqrt(max(float(garch_cond[g_index]), _EPS)) / 100.0) / pip_size,
                        4,
                    )
            regime_label = None
            if hmm_states is not None:
                s_index = bar_index - 1 - hmm_offset
                if 0 <= s_index < len(hmm_states):
                    regime_label = ("calm", "active", "stress")[int(hmm_states[s_index])]
            z_value = None
            z_index = bar_index - z_offset
            if 0 <= z_index < len(z_series):
                z_value = _round(float(z_series[z_index]), 4)
            series.append(
                {
                    "bar_close_utc": format_utc(bar.open_time_utc + _tf_delta(timeframe)),
                    "close": _round(float(bar.close), 6),
                    "ewma_sigma_pips": _round(max(0.0, ewma_sigma_pips), 4),
                    "garch_sigma_pips": garch_sigma_pips,
                    "regime": regime_label,
                    "trend_z": z_value,
                }
            )
        doc["series"] = series
        doc["diagnostics"] = diagnostics
        return doc

    def evaluate(
        self,
        bars: Sequence[Bar],
        *,
        symbol: str,
        timeframe: str,
        generated_utc: datetime | None = None,
    ) -> dict[str, Any]:
        now = generated_utc or datetime.now(timezone.utc)
        ordered = sorted(bars, key=lambda b: b.open_time_utc)
        closes = np.array([float(b.close) for b in ordered], dtype=float)
        as_of = format_utc(ordered[-1].open_time_utc + _tf_delta(timeframe)) if len(ordered) else None
        if len(closes) < 3:
            eval_doc = evaluate_l1(np.zeros(0), self.settings, timeframe=timeframe)
        else:
            returns_pct = np.diff(np.log(closes)) * 100.0
            eval_doc = evaluate_l1(returns_pct, self.settings, timeframe=timeframe)
        eval_doc.update(
            {
                "schema_version": "1.0.0",
                "kind": "evaluation_l1",
                "symbol": symbol,
                "timeframe": timeframe,
                "as_of_bar_close_utc": as_of,
                "generated_utc": format_utc(now),
                "settings_fingerprint": _settings_fingerprint(self.settings),
            }
        )
        return eval_doc


# --------------------------------------------------------------- storage
class MarketStateStore:
    """Persist market state and L1 evaluation to DuckDB + JSON files."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / "db" / "predictive_engine.duckdb"
        self.state_root = self.data_dir / "market_state"
        self.latest_path = self.state_root / "latest.json"
        self.archive_root = self.state_root / "archive"
        self._lock = threading.RLock()
        self._ensure_tables()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return duckdb.connect(str(self.db_path))

    def _ensure_tables(self) -> None:
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS market_state (
                        symbol VARCHAR,
                        timeframe VARCHAR,
                        bar_close_utc VARCHAR,
                        generated_utc VARCHAR,
                        payload_json VARCHAR,
                        PRIMARY KEY (symbol, timeframe, bar_close_utc)
                    )
                    """
                )
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS model_evaluations (
                        symbol VARCHAR,
                        timeframe VARCHAR,
                        bar_close_utc VARCHAR,
                        generated_utc VARCHAR,
                        payload_json VARCHAR,
                        PRIMARY KEY (symbol, timeframe, bar_close_utc)
                    )
                    """
                )
            finally:
                con.close()

    def write_state(self, doc: dict[str, Any]) -> None:
        payload = json.dumps(doc, ensure_ascii=False, allow_nan=False)
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    "INSERT OR REPLACE INTO market_state VALUES (?, ?, ?, ?, ?)",
                    [
                        doc["symbol"],
                        doc["timeframe"],
                        doc["as_of_bar_close_utc"],
                        doc["generated_utc"],
                        payload,
                    ],
                )
            finally:
                con.close()
            archive_name = str(doc["as_of_bar_close_utc"]).replace(":", "").replace("-", "")
            archive_path = self.archive_root / doc["symbol"] / doc["timeframe"] / f"{archive_name}.json"
            atomic_write_text(archive_path, payload + "\n")
            atomic_write_text(self.latest_path, payload + "\n")

    def write_evaluation(self, doc: dict[str, Any]) -> None:
        payload = json.dumps(doc, ensure_ascii=False, allow_nan=False)
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    "INSERT OR REPLACE INTO model_evaluations VALUES (?, ?, ?, ?, ?)",
                    [
                        doc["symbol"],
                        doc["timeframe"],
                        doc["as_of_bar_close_utc"],
                        doc["generated_utc"],
                        payload,
                    ],
                )
            finally:
                con.close()
            atomic_write_text(self.state_root / "evaluation_latest.json", payload + "\n")

    def get_state(self, symbol: str, timeframe: str, bar_close_utc: str) -> dict[str, Any] | None:
        with self._lock:
            con = self._connect()
            try:
                row = con.execute(
                    "SELECT payload_json FROM market_state WHERE symbol = ? AND timeframe = ? AND bar_close_utc = ?",
                    [symbol, timeframe, bar_close_utc],
                ).fetchone()
            finally:
                con.close()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return None

    def get_evaluation(self, symbol: str, timeframe: str, bar_close_utc: str) -> dict[str, Any] | None:
        with self._lock:
            con = self._connect()
            try:
                row = con.execute(
                    "SELECT payload_json FROM model_evaluations WHERE symbol = ? AND timeframe = ? AND bar_close_utc = ?",
                    [symbol, timeframe, bar_close_utc],
                ).fetchone()
            finally:
                con.close()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return None

    def latest_state(self) -> dict[str, Any] | None:
        if not self.latest_path.is_file():
            return None
        try:
            return json.loads(self.latest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def latest_evaluation(self) -> dict[str, Any] | None:
        path = self.state_root / "evaluation_latest.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def state_history(self, symbol: str, timeframe: str, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    """
                    SELECT payload_json FROM market_state
                    WHERE symbol = ? AND timeframe = ?
                    ORDER BY bar_close_utc DESC LIMIT ?
                    """,
                    [symbol, timeframe, int(limit)],
                ).fetchall()
            finally:
                con.close()
        docs: list[dict[str, Any]] = []
        for (payload,) in reversed(rows):
            try:
                docs.append(json.loads(payload))
            except (TypeError, ValueError):
                continue
        return docs
