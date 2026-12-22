"""Decision Object: satu-satunya tempat label keputusan diturunkan.

Semua label tampilan (action_label, gate) dihitung lewat fungsi murni ini,
sesuai tabel derivasi blueprint bagian 7.2. Tidak ada cabang keputusan lain
di UI maupun EA.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class Decision:
    status: str
    trend_regime: str
    direction: str
    probability: dict[str, float]
    confidence: float
    action: str
    action_label: str
    gate: str
    blockers: list[dict[str, str]]


def derive_decision(
    *,
    status: str,
    trend_regime: str,
    direction: str,
    probability: Mapping[str, float],
    confidence: float,
    ev_net_pips: float | None,
    risk_layer_allow: bool,
    theta_dir: float,
    theta_ev_pips: float = 0.0,
    candidate: str | None = None,
    stale_bar: bool = False,
    verdict_blocked: bool = False,
    verdict_message: str | None = None,
) -> Decision:
    """Terapkan aturan derivasi 7.2 secara deterministik.

    Urutan aturan:
    1) status != OK             -> HOLD / WAIT / action_label = status
    2) direction == UNCERTAIN   -> HOLD
    3) UP   & p_up >= theta_dir & ev_net > max(0, theta_ev_pips) -> BUY
    4) DOWN & p_dn >= theta_dir & ev_net > max(0, theta_ev_pips) -> SELL
    5) selain itu               -> HOLD
    gate: LONG/SHORT hanya bila action searah dan risk_layer_allow True.

    Setiap HOLD (dan gate WAIT karena risk) membawa daftar blockers eksplisit
    (code + message) sehingga alasannya bisa dibedakan mesin maupun manusia.
    """

    prob = {
        "up": float(probability["up"]),
        "down": float(probability["down"]),
        "neutral": float(probability["neutral"]),
    }

    theta_dir = float(theta_dir)
    ev_threshold = max(0.0, float(theta_ev_pips))
    ev_ok = ev_net_pips is not None and float(ev_net_pips) > ev_threshold

    if status != "OK":
        action = "HOLD"
        gate = "WAIT"
        action_label = status
    else:
        if not verdict_blocked and direction == "UP" and prob["up"] >= theta_dir and ev_ok:
            action = "BUY"
        elif not verdict_blocked and direction == "DOWN" and prob["down"] >= theta_dir and ev_ok:
            action = "SELL"
        else:
            action = "HOLD"
        action_label = action
        if action == "BUY" and risk_layer_allow:
            gate = "LONG"
        elif action == "SELL" and risk_layer_allow:
            gate = "SHORT"
        else:
            gate = "WAIT"

    blockers: list[dict[str, str]] = []

    def _add(code: str, message: str) -> None:
        if not any(b["code"] == code for b in blockers):
            blockers.append({"code": code, "message": message})

    if status != "OK":
        _add(f"status_{status.lower()}", f"Signal status is {status}.")
        if stale_bar:
            _add("stale_bar", "Latest closed bar is stale for the expected bar close.")
    if verdict_blocked:
        _add("verdict", verdict_message or "Template is not validated by the walk-forward release gate.")

    if status == "OK":
        active_dir = candidate if candidate in ("UP", "DOWN") else None
        if active_dir is None and direction in ("UP", "DOWN"):
            active_dir = direction
        if active_dir is not None:
            key = "up" if active_dir == "UP" else "down"
            p_used = prob[key]
            if p_used < theta_dir:
                _add(
                    "prob_below_theta",
                    f"p_{key}={p_used:.4f} is below theta_dir={theta_dir:.4f}.",
                )
            if ev_net_pips is None:
                _add("ev_net_missing", "EV_net is not available for this bar.")
            else:
                ev_value = float(ev_net_pips)
                if ev_value <= 0.0:
                    _add("ev_net_not_positive", f"EV_net={ev_value:.4f} pips is not positive.")
                elif ev_value <= ev_threshold:
                    _add(
                        "ev_below_theta",
                        f"EV_net={ev_value:.4f} pips is not above theta_ev_pips={ev_threshold:.4f}.",
                    )
            if not risk_layer_allow:
                _add("risk_denied", "Risk layer denied the trade for this bar.")
        elif direction == "UNCERTAIN" and not verdict_blocked:
            _add("direction_uncertain", "Direction is UNCERTAIN with no baseline candidate for this bar.")

    if action == "HOLD" and not blockers:
        if direction == "UNCERTAIN":
            _add("direction_uncertain", "Direction is UNCERTAIN.")
        else:
            _add("direction_not_allowed", "Decision rules did not allow a trade for this bar.")

    return Decision(
        status=status,
        trend_regime=trend_regime,
        direction=direction,
        probability=prob,
        confidence=float(confidence),
        action=action,
        action_label=action_label,
        gate=gate,
        blockers=blockers,
    )
