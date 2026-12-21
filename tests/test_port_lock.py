"""Lock port statis 127.0.0.1:8089 (permintaan user menggantikan port shifting Fase 0)."""

from __future__ import annotations

import socket

import pytest
import yaml

import StartPredictiveEngine as launcher
from core import HOST, PORT
from core.config import ConfigError, ConfigStore


def test_fixed_port_constants():
    assert HOST == "127.0.0.1"
    assert PORT == 8089
    assert ConfigStore().settings.general.port == 8089
    assert ConfigStore().settings.general.host == "127.0.0.1"


def test_settings_reject_any_other_port_yaml(config_dir):
    path = config_dir / "settings.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["general"]["port"] = 8000
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        ConfigStore(config_dir)
    assert "general.port" in str(exc.value)


def test_api_rejects_port_change_and_locks_general_port(client):
    payload = client.get("/api/v1/settings").json()["settings"]
    assert payload["general"]["port"] == 8089
    payload["general"]["port"] = 8088
    r = client.put("/api/v1/settings", json=payload)
    assert r.status_code == 422
    assert "general.port" in r.json()["error"]["fields"]
    assert client.get("/api/v1/health").json()["phase"] == 4


def test_launcher_has_no_port_flag_and_supports_feed_choices():
    args = launcher.parse_args([])
    assert args.feed == "auto"
    assert args.no_browser is False
    with pytest.raises(SystemExit):
        launcher.parse_args(["--port", "9000"])
    for kind in ("auto", "fixture", "mt5"):
        assert launcher.parse_args(["--feed", kind]).feed == kind
    with pytest.raises(SystemExit):
        launcher.parse_args(["--feed", "yahoo"])


def test_build_feed_fixture_and_auto_fallback(store, monkeypatch):
    feed, note = launcher.build_feed("fixture", store.settings)
    assert feed.name == "fixture" and note is None

    def fail_connect(self):
        raise RuntimeError("MetaTrader5 Python package is not installed")

    from core.mt5_feed import MT5Feed

    monkeypatch.setattr(MT5Feed, "connect", fail_connect)
    feed2, note2 = launcher.build_feed("auto", store.settings)
    assert feed2.name == "fixture"
    assert note2 and "MT5 unavailable" in note2
    with pytest.raises(RuntimeError, match="MT5 feed unavailable"):
        launcher.build_feed("mt5", store.settings)


def test_port_available_detects_busy_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        assert launcher.port_available("127.0.0.1", port) is False


def test_launcher_exits_with_clear_message_when_8089_busy(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(launcher, "port_available", lambda host, port: False)
    code = launcher.main(["--no-browser", "--feed", "fixture", "--data-dir", str(tmp_path / "data")])
    err = capsys.readouterr().err
    assert code == 1
    assert "127.0.0.1:8089 is already in use" in err


def test_ea_and_webui_default_to_8089():
    from core.config import REPO_ROOT

    ea_src = (REPO_ROOT / "PES_EA_Connector" / "Predictive_Engine_Connector.mq5").read_text(encoding="utf-8")
    assert 'InpEngineUrl             = "http://127.0.0.1:8089"' in ea_src
    app_js = (REPO_ROOT / "webui" / "app.js").read_text(encoding="utf-8")
    assert "127.0.0.1:8000" not in app_js
    index_html = (REPO_ROOT / "webui" / "index.html").read_text(encoding="utf-8")
    assert "Phase 4" in index_html
