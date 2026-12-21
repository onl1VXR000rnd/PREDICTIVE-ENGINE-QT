"""Fase 6 (Uji Maju Demo): scoreboard sinyal vs hasil, kalibrasi forward,
deteksi drift rolling Brier terhadap OOS, dan penandaan model ``under_review``.

Modul ini murni dan deterministik: tidak menyentuh jaringan atau MT5.
Resolusi outcome tiap sinyal memakai core.labeling.resolve_signal_outcome
(lewat SignalEngine.signal_outcome); modul ini mengagregasi baris-baris
``{"signal", "outcome", "outcome_detail"}`` menjadi laporan uji maju.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from core.contracts import format_utc

_OUTCOMES = ("hit", "miss", "timeout", "pending", "none")
_BARRIER = ("hit", "miss")
_ACK_STATUSES = ("received", "displayed", "ignored", "expired")


def _r(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, digits)


def directional_probability(signal: Mapping[str, Any]) -> float | None:
    """Probabilitas model untuk arah yang diambil sinyal (prob UP atau DOWN)."""

    direction = str(signal.get("direction") or "").upper()
    prob = signal.get("probability")
    if direction not in ("UP", "DOWN") or not isinstance(prob, Mapping):
        return None
    key = "up" if direction == "UP" else "down"
    try:
        p = float(prob.get(key))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(p):
        return None
    return min(max(p, 0.0), 1.0)


def calibration_stats(pairs: Sequence[tuple[float, int]], *, bins: int = 10) -> dict[str, Any]:
    """Brier, log-loss, ECE dan reliability curve untuk pasangan (p, y)."""

    n = len(pairs)
    if n == 0:
        return {
            "n": 0,
            "brier": None,
            "log_loss": None,
            "ece": None,
            "base_rate": None,
            "reliability": [],
        }
    brier = 0.0
    log_loss = 0.0
    hits = 0
    for p, y in pairs:
        pp = min(max(float(p), 1e-6), 1.0 - 1e-6)
        yy = 1 if int(y) else 0
        hits += yy
        brier += (pp - yy) ** 2
        log_loss -= yy * math.log(pp) + (1 - yy) * math.log(1.0 - pp)
    brier /= n
    log_loss /= n
    bins_n = max(2, int(bins))
    counts = [0] * bins_n
    sum_p = [0.0] * bins_n
    sum_y = [0] * bins_n
    for p, y in pairs:
        idx = min(bins_n - 1, max(0, int(float(p) * bins_n)))
        counts[idx] += 1
        sum_p[idx] += float(p)
        sum_y[idx] += 1 if int(y) else 0
    reliability: list[dict[str, Any]] = []
    ece = 0.0
    for i in range(bins_n):
        c = counts[i]
        entry: dict[str, Any] = {
            "bin_low": round(i / bins_n, 4),
            "bin_high": round((i + 1) / bins_n, 4),
            "count": c,
            "mean_pred": None,
            "hit_rate": None,
        }
        if c > 0:
            mean_p = sum_p[i] / c
            rate = sum_y[i] / c
            ece += (c / n) * abs(mean_p - rate)
            entry["mean_pred"] = _r(mean_p, 4)
            entry["hit_rate"] = _r(rate, 4)
        reliability.append(entry)
    return {
        "n": n,
        "brier": _r(brier, 6),
        "log_loss": _r(log_loss, 6),
        "ece": _r(ece, 6),
        "base_rate": _r(hits / n, 4),
        "reliability": reliability,
    }


def _aggregate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = {key: 0 for key in _OUTCOMES}
    pips_values: list[float] = []
    gross_profit = 0.0
    gross_loss = 0.0
    for row in rows:
        outcome = str(row.get("outcome") or "none")
        if outcome not in counts:
            outcome = "none"
        counts[outcome] += 1
        detail = row.get("outcome_detail")
        if outcome in ("hit", "miss", "timeout") and isinstance(detail, Mapping):
            pips = detail.get("pips")
            if isinstance(pips, (int, float)) and not isinstance(pips, bool) and math.isfinite(float(pips)):
                value = float(pips)
                pips_values.append(value)
                if value >= 0:
                    gross_profit += value
                else:
                    gross_loss += -value
    barrier = counts["hit"] + counts["miss"]
    resolved = barrier + counts["timeout"]
    has_pips = bool(pips_values)
    return {
        "signals": len(rows),
        "resolved": resolved,
        "barrier": barrier,
        "hit": counts["hit"],
        "miss": counts["miss"],
        "timeout": counts["timeout"],
        "pending": counts["pending"],
        "none": counts["none"],
        "win_rate": _r(counts["hit"] / barrier, 4) if barrier else None,
        "sum_pips": _r(sum(pips_values), 2) if has_pips else None,
        "avg_pips": _r(sum(pips_values) / len(pips_values), 2) if has_pips else None,
        "profit_factor": _r(gross_profit / gross_loss, 4) if gross_loss > 0 else None,
        "gross_profit_pips": _r(gross_profit, 2) if has_pips else None,
        "gross_loss_pips": _r(gross_loss, 2) if has_pips else None,
    }


def _week_start(value: str) -> str | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return (dt - timedelta(days=dt.weekday())).date().isoformat()


def _template_of(signal: Mapping[str, Any]) -> str:
    preset = signal.get("preset")
    if isinstance(preset, Mapping):
        tid = preset.get("template_id")
        if tid:
            return str(tid)
    return "unknown"


def build_scoreboard(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Ringkasan forward: hit/miss/timeout, win rate, pips, PF, per template & mingguan.

    Setiap row berbentuk ``{"signal": doc, "outcome": str, "outcome_detail": dict|None}``.
    """

    ordered = sorted(
        (row for row in rows if isinstance(row, Mapping)),
        key=lambda r: str((r.get("signal") or {}).get("as_of_bar_close_utc") or ""),
    )
    scoreboard = _aggregate(ordered)
    directional = sum(
        1
        for row in ordered
        if str(((row.get("signal") or {}).get("direction") or "")).upper() in ("UP", "DOWN")
    )
    scoreboard["directional"] = directional

    by_template_rows: dict[str, list[Mapping[str, Any]]] = {}
    weekly_rows: dict[str, list[Mapping[str, Any]]] = {}
    last_signal: str | None = None
    last_resolved: str | None = None
    for row in ordered:
        signal = row.get("signal") if isinstance(row.get("signal"), Mapping) else {}
        by_template_rows.setdefault(_template_of(signal), []).append(row)
        bar_close = str(signal.get("as_of_bar_close_utc") or "")
        if bar_close:
            last_signal = bar_close if last_signal is None or bar_close > last_signal else last_signal
            week = _week_start(bar_close)
            if week is not None:
                weekly_rows.setdefault(week, []).append(row)
            if row.get("outcome") in ("hit", "miss", "timeout"):
                last_resolved = bar_close if last_resolved is None or bar_close > last_resolved else last_resolved
    scoreboard["by_template"] = {
        tid: _aggregate(group) for tid, group in sorted(by_template_rows.items())
    }
    scoreboard["weekly"] = [
        {"week_start_utc": week, **_aggregate(group)} for week, group in sorted(weekly_rows.items())
    ]
    scoreboard["last_signal_utc"] = last_signal
    scoreboard["last_resolved_utc"] = last_resolved
    return scoreboard


def calibration_rows(rows: Sequence[Mapping[str, Any]]) -> list[tuple[float, int]]:
    """Pasangan (p_arah, y) dari sinyal barrier-resolved yang punya probabilitas arah."""

    pairs: list[tuple[float, int]] = []
    for row in sorted(
        (r for r in rows if isinstance(r, Mapping)),
        key=lambda r: str((r.get("signal") or {}).get("as_of_bar_close_utc") or ""),
    ):
        outcome = str(row.get("outcome") or "none")
        if outcome not in _BARRIER:
            continue
        signal = row.get("signal") if isinstance(row.get("signal"), Mapping) else {}
        p = directional_probability(signal)
        if p is None:
            continue
        pairs.append((p, 1 if outcome == "hit" else 0))
    return pairs


def rolling_brier(
    pairs: Sequence[tuple[float, int]],
    *,
    window: int,
    min_samples: int,
) -> list[dict[str, Any]]:
    """Rolling Brier score: mean bersyarat kausal per sampel dengan jendela `window`."""

    out: list[dict[str, Any]] = []
    window = max(1, int(window))
    min_samples = max(1, int(min_samples))
    errors: list[float] = []
    for p, y in pairs:
        errors.append((float(p) - (1 if int(y) else 0)) ** 2)
        if len(errors) > window:
            errors.pop(0)
        if len(errors) >= min_samples:
            out.append({"i": len(out), "n": len(errors), "brier": round(sum(errors) / len(errors), 6)})
    return out


def summarize_acks(acks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Hitung ACK EA per status (received/displayed/ignored/expired) untuk laporan forward."""

    counts = {key: 0 for key in _ACK_STATUSES}
    other = 0
    last_ack: str | None = None
    for ack in acks:
        if not isinstance(ack, Mapping):
            continue
        status = str(ack.get("status") or "")
        if status in counts:
            counts[status] += 1
        else:
            other += 1
        received = ack.get("received_utc")
        if isinstance(received, str) and (last_ack is None or received > last_ack):
            last_ack = received
    return {"total": len(acks), **counts, "other": other, "last_ack_utc": last_ack}


def extract_oos_reference(wf_report: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Ambil metrik OOS template aktif dari laporan walk-forward terakhir."""

    if not isinstance(wf_report, Mapping):
        return None
    overall = wf_report.get("overall")
    if not isinstance(overall, Mapping):
        return None
    return {
        "brier": overall.get("brier"),
        "ece": overall.get("ece"),
        "win_rate": overall.get("win_rate"),
        "profit_factor": overall.get("profit_factor"),
        "avg_trade_pips": overall.get("avg_trade_pips"),
        "n_trades": overall.get("n_trades"),
        "verdict": wf_report.get("verdict"),
        "generated_utc": wf_report.get("generated_utc"),
    }


def _model_doc(
    *,
    template_id: str,
    template_version: str | None,
    registry_entry: Mapping[str, Any] | None,
    oos: Mapping[str, Any] | None,
) -> dict[str, Any]:
    entry = registry_entry if isinstance(registry_entry, Mapping) else {}
    verdict = entry.get("verdict") or (oos.get("verdict") if oos else None)
    status = entry.get("status")
    if status not in ("validated", "under_review", "rejected", "candidate"):
        if verdict == "VALIDATED":
            status = "validated"
        elif verdict == "REJECTED":
            status = "rejected"
        elif verdict is not None:
            status = "candidate"
        else:
            status = "not_evaluated"
    under_review = status == "under_review"
    promoted = bool(status == "validated" and verdict == "VALIDATED" and not under_review)
    return {
        "template_id": template_id,
        "template_version": template_version,
        "verdict": verdict,
        "status": status,
        "under_review": under_review,
        "promoted": promoted,
    }


def build_forward_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    forward_cfg: Any,
    oos: Mapping[str, Any] | None,
    template_id: str,
    template_version: str | None,
    registry_entry: Mapping[str, Any] | None,
    acks: Sequence[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Bangun laporan uji maju Fase 6 (scoreboard, kalibrasi, drift vs OOS)."""

    min_resolved = int(getattr(forward_cfg, "min_resolved", 20))
    window = int(getattr(forward_cfg, "rolling_window", 50))
    min_samples = int(getattr(forward_cfg, "drift_min_samples", 20))
    margin = float(getattr(forward_cfg, "drift_margin", 0.08))
    bins = int(getattr(forward_cfg, "ece_bins", 10))
    checked_at = format_utc((now or datetime.now(timezone.utc)).astimezone(timezone.utc))

    scoreboard = build_scoreboard(rows)
    pairs = calibration_rows(rows)
    calibration = calibration_stats(pairs, bins=bins)
    rolling = rolling_brier(pairs, window=window, min_samples=min_samples)
    calibration_available = calibration["n"] >= min_resolved

    oos_brier = oos.get("brier") if isinstance(oos, Mapping) else None
    if isinstance(oos_brier, bool) or not isinstance(oos_brier, (int, float)):
        oos_brier = None
    forward_brier = calibration["brier"]
    forward_rolling_brier = rolling[-1]["brier"] if rolling else None

    if not calibration_available:
        drift_status = "INSUFFICIENT_DATA"
        reason = (
            f"Forward calibration needs {min_resolved} barrier-resolved signals with a "
            f"directional probability; have {calibration['n']}."
        )
    elif oos_brier is None:
        drift_status = "NO_OOS_REFERENCE"
        reason = "No OOS Brier score in the latest walk-forward report for this template."
    elif forward_rolling_brier is None:
        drift_status = "INSUFFICIENT_DATA"
        reason = (
            f"Rolling Brier needs at least {min_samples} samples; have {calibration['n']}."
        )
    else:
        delta = float(forward_rolling_brier) - float(oos_brier)
        if delta > margin:
            drift_status = "DRIFT"
            reason = (
                f"Rolling forward Brier {forward_rolling_brier:.4f} exceeds OOS Brier "
                f"{float(oos_brier):.4f} by {delta:.4f} (margin {margin:.4f}); "
                f"model flagged under_review and not promoted."
            )
        else:
            drift_status = "OK"
            reason = (
                f"Rolling forward Brier {forward_rolling_brier:.4f} vs OOS Brier "
                f"{float(oos_brier):.4f} (delta {delta:+.4f}, margin {margin:.4f})."
            )

    delta_brier = None
    if calibration_available and oos_brier is not None and forward_brier is not None:
        delta_brier = _r(float(forward_brier) - float(oos_brier), 6)

    model = _model_doc(
        template_id=template_id,
        template_version=template_version,
        registry_entry=registry_entry,
        oos=oos,
    )
    if drift_status == "DRIFT":
        model["status"] = "under_review"
        model["under_review"] = True
        model["promoted"] = False
    forward_summary = {
        "brier": forward_brier,
        "log_loss": calibration["log_loss"],
        "ece": calibration["ece"],
        "win_rate": scoreboard["win_rate"],
        "avg_pips": scoreboard["avg_pips"],
        "profit_factor": scoreboard["profit_factor"],
        "n": calibration["n"],
    }
    backtest_summary = None
    if isinstance(oos, Mapping):
        backtest_summary = {
            "brier": oos_brier,
            "ece": oos.get("ece"),
            "win_rate": oos.get("win_rate"),
            "avg_trade_pips": oos.get("avg_trade_pips"),
            "profit_factor": oos.get("profit_factor"),
            "n_trades": oos.get("n_trades"),
            "verdict": oos.get("verdict"),
        }
    return {
        "schema_version": "1.0.0",
        "generated_utc": checked_at,
        "template_id": template_id,
        "template_version": template_version,
        "available": calibration_available,
        "status": drift_status,
        "scoreboard": scoreboard,
        "calibration": calibration,
        "drift": {
            "available": calibration_available,
            "status": drift_status,
            "drifted": drift_status == "DRIFT",
            "reason": reason,
            "checked_utc": checked_at,
            "min_resolved": min_resolved,
            "rolling_window": window,
            "drift_min_samples": min_samples,
            "drift_margin": margin,
            "n_samples": calibration["n"],
            "forward_brier": forward_brier,
            "forward_rolling_brier": forward_rolling_brier,
            "oos_brier": _r(oos_brier, 6) if oos_brier is not None else None,
            "delta_brier": delta_brier,
            "rolling": rolling,
        },
        "vs_backtest": {
            "forward": forward_summary,
            "backtest": backtest_summary,
            "delta_brier": delta_brier,
        },
        "model": model,
        "acks": summarize_acks(acks or []),
    }


def apply_drift_status(
    registry: Any,
    template_id: str,
    *,
    drift_status: str,
    reason: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Terapkan aturan drift ke registry model.

    - ``DRIFT`` -> model ditandai ``under_review`` dan ``promoted=false``.
    - ``OK``    -> bila sebelumnya ``under_review``, status kembali mengikuti verdict OOS.
    - ``INSUFFICIENT_DATA`` / ``NO_OOS_REFERENCE`` -> status tidak diubah.

    Mengembalikan ``{"changed", "status", "promoted", "under_review"}``.
    """

    doc = registry.load()
    entry = doc.get("models", {}).get(template_id)
    if not isinstance(entry, dict):
        return {"changed": False, "status": None, "promoted": False, "under_review": False}
    verdict = entry.get("verdict")
    current = entry.get("status")
    if current not in ("validated", "under_review", "rejected", "candidate"):
        if verdict == "VALIDATED":
            current = "validated"
        elif verdict == "REJECTED":
            current = "rejected"
        else:
            current = "candidate"
    target = current
    if drift_status == "DRIFT":
        target = "under_review"
    elif drift_status == "OK" and current == "under_review":
        if verdict == "VALIDATED":
            target = "validated"
        elif verdict == "REJECTED":
            target = "rejected"
        else:
            target = "candidate"
    promoted = bool(target == "validated" and verdict == "VALIDATED")
    stamp = format_utc((now or datetime.now(timezone.utc)).astimezone(timezone.utc))
    if drift_status == "DRIFT":
        status_reason = reason
    elif current == "under_review" and target != "under_review":
        status_reason = "Drift cleared; status follows the OOS verdict."
    else:
        status_reason = entry.get("status_reason") or (
            "Follows the OOS release gate verdict." if target != "under_review" else reason
        )
    needs_write = (
        entry.get("status") != target
        or "promoted" not in entry
        or bool(entry.get("promoted")) != promoted
        or (drift_status == "DRIFT" and entry.get("status_reason") != status_reason)
    )
    if needs_write:
        entry["status"] = target
        entry["promoted"] = promoted
        entry["status_reason"] = status_reason
        entry["status_updated_utc"] = stamp
        registry.upsert(template_id, entry)
    return {
        "changed": bool(needs_write),
        "status": target,
        "promoted": promoted,
        "under_review": target == "under_review",
    }
