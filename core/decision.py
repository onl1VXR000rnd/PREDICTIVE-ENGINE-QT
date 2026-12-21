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
) -> Decision:
    """Terapkan aturan derivasi 7.2 secara deterministik.

    Urutan aturan:
    1) status != OK             -> HOLD / WAIT / action_label = status
    2) direction == UNCERTAIN   -> HOLD
    3) UP   & p_up >= theta_dir & ev_net > max(0, theta_ev_pips) -> BUY
    4) DOWN & p_dn >= theta_dir & ev_net > max(0, theta_ev_pips) -> SELL
    5) selain itu               -> HOLD
    gate: LONG/SHORT hanya bila action searah dan risk_layer_allow True.
    """

    prob = {
        "up": float(probability["up"]),
        "down": float(probability["down"]),
        "neutral": float(probability["neutral"]),
    }

    ev_threshold = max(0.0, float(theta_ev_pips))
    ev_ok = ev_net_pips is not None and float(ev_net_pips) > ev_threshold

    if status != "OK":
        action = "HOLD"
        gate = "WAIT"
        action_label = status
    else:
        if direction == "UP" and prob["up"] >= theta_dir and ev_ok:
            action = "BUY"
        elif direction == "DOWN" and prob["down"] >= theta_dir and ev_ok:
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

    return Decision(
        status=status,
        trend_regime=trend_regime,
        direction=direction,
        probability=prob,
        confidence=float(confidence),
        action=action,
        action_label=action_label,
        gate=gate,
    )
