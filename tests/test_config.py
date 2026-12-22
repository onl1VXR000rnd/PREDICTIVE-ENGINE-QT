"""Validasi settings, template registry, dan update atomik."""

from __future__ import annotations

import copy
import json

import pytest
import yaml

from core.config import ConfigError, ConfigStore, REPO_ROOT, SettingsValidationError, flatten_diff


def _raw(store: ConfigStore) -> dict:
    return store.raw_settings()


def test_default_config_loads_with_valid_template(store):
    settings = store.settings
    assert settings.schema_version == "1.0.0"
    assert settings.symbol.symbol == "XAUUSD"
    assert settings.symbol.timeframe == "M15"
    assert settings.strategy.template == "vol_regime_only"
    summary, active = store.templates_summary()
    assert active == "vol_regime_only"
    entry = next(e for e in summary if e["id"] == "vol_regime_only")
    assert entry["valid"] is True
    assert entry["baseline_type"] == "vol_regime_only"


def test_update_valid_settings_returns_diff_and_writes_atomically(store, config_dir):
    payload = _raw(store)
    payload["risk"]["risk_pct"] = 0.75
    settings, diff = store.update_settings(payload)
    assert settings.risk.risk_pct == 0.75
    assert {"path": "risk.risk_pct", "old": 0.5, "new": 0.75} in diff

    on_disk = yaml.safe_load((config_dir / "settings.yaml").read_text(encoding="utf-8"))
    assert on_disk["risk"]["risk_pct"] == 0.75
    leftovers = [p.name for p in config_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []

    reloaded = ConfigStore(config_dir)
    assert reloaded.settings.risk.risk_pct == 0.75


@pytest.mark.parametrize(
    "mutate,expected_field",
    [
        (lambda p: p["risk"].__setitem__("risk_pct", 999), "risk.risk_pct"),
        (lambda p: p["decision"].update(theta_dir=0.7, theta_margin=0.5), "decision.theta_margin"),
        (lambda p: p["symbol"].update(bars_required=60000, backfill_bars=1000), "symbol.bars_required"),
        (lambda p: p["ea"].update(heartbeat_seconds=10, timeout_seconds=15), "ea.timeout_seconds"),
        (lambda p: p["risk"].update(vol_min_ratio=2.0, vol_max_ratio=1.0), "risk.vol_max_ratio"),
        (lambda p: p.update(strategy={"template": "does_not_exist"}), "strategy.template"),
    ],
)
def test_invalid_updates_are_rejected_with_field_names(store, mutate, expected_field):
    before = (store.config_dir / "settings.yaml").read_text(encoding="utf-8")
    payload = _raw(store)
    mutate(payload)
    with pytest.raises(SettingsValidationError) as exc:
        store.update_settings(payload)
    assert expected_field in exc.value.fields, exc.value.fields
    after = (store.config_dir / "settings.yaml").read_text(encoding="utf-8")
    assert before == after


def test_host_and_port_are_read_only(store):
    payload = _raw(store)
    payload["general"]["port"] = 8123
    with pytest.raises(SettingsValidationError) as exc:
        store.update_settings(payload)
    assert "general.port" in exc.value.fields

    payload = _raw(store)
    payload["general"]["host"] = "0.0.0.0"
    with pytest.raises(SettingsValidationError) as exc:
        store.update_settings(payload)
    assert "general.host" in exc.value.fields


def test_non_dict_payload_is_rejected(store):
    with pytest.raises(SettingsValidationError):
        store.update_settings(["not", "a", "dict"])


def test_template_registry_rejects_id_filename_mismatch(tmp_path):
    templates = tmp_path / "templates"
    templates.mkdir()
    src = (REPO_ROOT / "config" / "templates" / "vol_regime_only.json").read_text(encoding="utf-8")
    (templates / "vol_regime_only.json").write_text(src, encoding="utf-8")
    bad = json.loads(src)
    bad["id"] = "other_id"
    (templates / "mismatch.json").write_text(json.dumps(bad), encoding="utf-8")
    (tmp_path / "settings.yaml").write_text((REPO_ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"),
                                            encoding="utf-8")
    store = ConfigStore(tmp_path)
    summary, _ = store.templates_summary()
    by_file = {e["file"]: e for e in summary}
    assert by_file["vol_regime_only.json"]["valid"] is True
    assert by_file["mismatch.json"]["valid"] is False
    assert "mismatch" in (by_file["mismatch.json"]["error"] or "")


def test_missing_config_dir_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        ConfigStore(tmp_path / "nothing_here")


def test_catalog_files_are_valid(config_dir):
    store = ConfigStore(config_dir)
    sessions = store.sessions_default()
    assert sessions.timezone == "UTC"
    days = {w.day for w in sessions.sessions}
    assert days == {0, 1, 2, 3, 4, 5}  # Minggu 21:00 UTC s.d. Jumat 21:00 UTC, Sabtu tutup
    assert 6 not in days
    assert sessions.source == "fallback_default"
    indicators = store.ea_indicators()
    assert indicators.schema_version == "1.0.0"


def test_flatten_diff_nested():
    old = {"a": {"b": 1, "c": 2}, "list": [1, 2]}
    new = {"a": {"b": 1, "c": 3}, "list": [1, 2]}
    assert flatten_diff(old, new) == [{"path": "a.c", "old": 2, "new": 3}]
    new2 = copy.deepcopy(old)
    new2["list"] = [1, 3]
    assert flatten_diff(old, new2) == [{"path": "list", "old": [1, 2], "new": [1, 3]}]


def test_phase3_backtest_settings_and_trend_follow_template(store):
    bt = store.settings.backtest
    assert bt.dev_fraction == pytest.approx(0.8)
    assert bt.folds == 3
    assert bt.min_train_bars == 200
    assert bt.embargo_bars == 96
    assert bt.min_trades_dev == 30
    assert bt.min_test_samples == 50
    assert bt.pf_min_dev == pytest.approx(1.15)
    assert bt.sharpe_min_dev == pytest.approx(0.5)
    assert bt.max_dd_max_dev_pct == pytest.approx(10.0)
    assert bt.win_rate_min == pytest.approx(0.45)
    assert bt.holdout_pf_min == pytest.approx(1.10)
    assert bt.holdout_sharpe_min == pytest.approx(0.0)

    assert (store.templates_dir / "trend_follow.json").is_file()
    store.registry.load()
    tpl = store.registry.templates["trend_follow"]
    assert tpl.baseline.type == "trend_follow"
    assert tpl.baseline.params["ema_fast"] == 20
    assert tpl.baseline.params["ema_slow"] == 50
    assert tpl.baseline.params["ema_trend"] == 200
    assert tpl.horizon_bars == 4
    assert tpl.labeling.k_tp == pytest.approx(1.5)
    assert tpl.labeling.k_sl == pytest.approx(1.0)
    assert tpl.labeling.cost_model == "spread_plus_commission"
    assert tpl.ml.enabled is True
    assert tpl.ml.model == "lightgbm"
    assert tpl.ml.calibration == "isotonic"
    assert tpl.status == "candidate"


def test_phase3_settings_flexible_defaults_and_legacy_mapping():
    from pydantic import ValidationError as PydanticValidationError

    from core.config import Settings

    s = Settings()
    assert s.control.command_ttl_seconds == 15
    assert s.ea.use_socket is True
    assert s.market_data.auto_reconnect_mt5 is True
    assert s.market_data.mt5_reconnect_interval_seconds == 30

    legacy = Settings.model_validate(
        {"ea": {"socket_enabled": False, "command_ttl_seconds": 25}}
    )
    assert legacy.ea.use_socket is False
    assert legacy.control.command_ttl_seconds == 25
    assert "socket_enabled" not in legacy.ea.model_dump()
    assert "command_ttl_seconds" not in legacy.ea.model_dump()

    explicit = Settings.model_validate(
        {"ea": {"socket_enabled": True, "use_socket": False}, "control": {"command_ttl_seconds": 40}}
    )
    assert explicit.ea.use_socket is False
    assert explicit.control.command_ttl_seconds == 40

    with pytest.raises(PydanticValidationError):
        Settings.model_validate({"control": {"command_ttl_seconds": 1}})


def test_socket_port_default_18089_and_rejects_engine_port_collision(store):
    from pydantic import ValidationError as PydanticValidationError

    from core.config import Settings

    assert Settings().ea.socket_port == 18089
    assert store.settings.ea.socket_port == 18089
    assert store.settings.general.port == 8089

    with pytest.raises(PydanticValidationError) as exc:
        Settings.model_validate({"ea": {"socket_port": 8089}})
    assert any(err["loc"] == ("ea", "socket_port") for err in exc.value.errors())

    payload = _raw(store)
    payload["ea"]["socket_port"] = 8089
    with pytest.raises(SettingsValidationError) as err:
        store.update_settings(payload)
    assert "ea.socket_port" in err.value.fields

    payload["ea"]["socket_port"] = 18090
    updated, _ = store.update_settings(payload)
    assert updated.ea.socket_port == 18090

    for rel in (
        "config/settings.yaml",
        "core/config.py",
        "core/ea_socket.py",
        "PES_EA_Connector/Predictive_Engine_Connector.mq5",
        "PES_EA_Connector/MQL5_resources/PES_Socket.mqh",
    ):
        assert "8090" not in (REPO_ROOT / rel).read_text(encoding="utf-8"), rel


def test_signal_policy_defaults_validated_only_and_accepts_directional_provisional(store):
    assert store.settings.strategy.signal_policy == "validated_only"

    payload = json.loads(json.dumps(store.settings.model_dump(mode="json")))
    payload["strategy"]["signal_policy"] = "directional_provisional"
    updated, diff = store.update_settings(payload)
    assert updated.strategy.signal_policy == "directional_provisional"
    assert {"path": "strategy.signal_policy", "old": "validated_only", "new": "directional_provisional"} in diff

    payload["strategy"]["signal_policy"] = "always_buy"
    with pytest.raises(SettingsValidationError):
        store.update_settings(payload)
