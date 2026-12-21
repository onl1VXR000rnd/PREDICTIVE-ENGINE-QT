"""Tabel kebenaran derivasi Decision Object (blueprint 7.2)."""

from __future__ import annotations

from core.decision import derive_decision

PROB_UP = {"up": 0.70, "down": 0.20, "neutral": 0.10}
PROB_DOWN = {"up": 0.20, "down": 0.70, "neutral": 0.10}
PROB_FLAT = {"up": 0.50, "down": 0.50, "neutral": 0.0}


def _derive(**overrides):
    base = dict(
        status="OK",
        trend_regime="BULLISH",
        direction="UP",
        probability=PROB_UP,
        confidence=0.4,
        ev_net_pips=3.0,
        risk_layer_allow=True,
        theta_dir=0.55,
        theta_ev_pips=0.0,
    )
    base.update(overrides)
    return derive_decision(**base)


def test_non_ok_status_forces_hold_wait_and_label_equals_status():
    for status in ("WAIT_THROTTLE", "MARKET_CLOSED", "INSUFFICIENT_DATA"):
        d = _derive(status=status)
        assert d.action == "HOLD"
        assert d.gate == "WAIT"
        assert d.action_label == status


def test_uncertain_direction_is_hold():
    d = _derive(direction="UNCERTAIN")
    assert d.action == "HOLD"
    assert d.action_label == "HOLD"
    assert d.gate == "WAIT"


def test_buy_when_up_probability_and_ev_clear_thresholds():
    d = _derive()
    assert d.action == "BUY"
    assert d.action_label == "BUY"
    assert d.gate == "LONG"


def test_buy_without_risk_layer_allow_gives_wait_gate():
    d = _derive(risk_layer_allow=False)
    assert d.action == "BUY"
    assert d.gate == "WAIT"


def test_ev_and_probability_thresholds_exhaustive():
    for direction in ("UP", "DOWN", "UNCERTAIN"):
        for prob_name, prob in (("UP", PROB_UP), ("DOWN", PROB_DOWN), ("FLAT", PROB_FLAT)):
            for ev in (None, -1.0, 0.0, 0.5, 3.0):
                for allow in (True, False):
                    for status in ("OK", "WAIT_THROTTLE", "MARKET_CLOSED", "INSUFFICIENT_DATA"):
                        d = _derive(
                            status=status,
                            direction=direction,
                            probability=prob,
                            ev_net_pips=ev,
                            risk_layer_allow=allow,
                        )
                        if status != "OK":
                            assert d.action == "HOLD" and d.gate == "WAIT" and d.action_label == status
                            continue
                        ev_ok = ev is not None and ev > 0.0
                        up_ok = direction == "UP" and prob["up"] >= 0.55 and ev_ok
                        down_ok = direction == "DOWN" and prob["down"] >= 0.55 and ev_ok
                        if up_ok:
                            assert d.action == "BUY" and d.action_label == "BUY"
                            assert d.gate == ("LONG" if allow else "WAIT")
                        elif down_ok:
                            assert d.action == "SELL" and d.action_label == "SELL"
                            assert d.gate == ("SHORT" if allow else "WAIT")
                        else:
                            assert d.action == "HOLD" and d.action_label == "HOLD" and d.gate == "WAIT"


def test_sell_when_down_probability_and_ev_clear_thresholds():
    d = _derive(direction="DOWN", trend_regime="BEARISH", probability=PROB_DOWN)
    assert d.action == "SELL"
    assert d.action_label == "SELL"
    assert d.gate == "SHORT"


def test_probability_below_theta_is_hold():
    d = _derive(probability={"up": 0.50, "down": 0.40, "neutral": 0.10})
    assert d.action == "HOLD"
    assert d.gate == "WAIT"


def test_ev_not_above_threshold_is_hold():
    assert _derive(ev_net_pips=0.0).action == "HOLD"
    assert _derive(ev_net_pips=-1.0).action == "HOLD"
    assert _derive(ev_net_pips=None).action == "HOLD"
    # theta_ev_pips memperketat batas: EV harus > theta_ev_pips (dan > 0)
    assert _derive(ev_net_pips=2.0, theta_ev_pips=2.5).action == "HOLD"
    assert _derive(ev_net_pips=3.0, theta_ev_pips=2.5).action == "BUY"


def test_direction_must_match_probability_side():
    d = _derive(direction="DOWN", probability=PROB_UP)
    assert d.action == "HOLD"
    assert d.gate == "WAIT"


def test_probability_is_copied_numerically():
    d = _derive(probability={"up": 1, "down": 0, "neutral": 0})
    assert d.probability == {"up": 1.0, "down": 0.0, "neutral": 0.0}
