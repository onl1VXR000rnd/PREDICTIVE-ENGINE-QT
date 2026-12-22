"""Preflight dependensi, SetupPredictiveEngine.py, dan endpoint restart engine."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import SetupPredictiveEngine as setup
import StartPredictiveEngine as launcher
from core.config import REPO_ROOT, ConfigStore
from core.data_feed import FixtureFeed
from core.server import create_app
from conftest import ANCHOR_UTC


# ------------------------------------------------------------- launcher preflight
def test_launcher_parse_requirements_reads_pins():
    items = dict(launcher.parse_requirements(REPO_ROOT / "requirements.txt"))
    assert "fastapi" in items and items["fastapi"]
    assert "lightgbm" in items and items["lightgbm"].count(".") >= 1
    assert "pytest" in items


def test_launcher_check_dependencies_reports_missing_and_optional(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(
        "# comment\n"
        "pytest>=8.0  # present in test env\n"
        "definitely-missing-pkg-xyz==1.2.3\n",
        encoding="utf-8",
    )
    report = launcher.check_dependencies(req)
    by_name = {str(e["name"]).lower(): e for e in report}
    assert by_name["pytest"]["ok"] is True
    assert by_name["pytest"]["optional"] is True
    missing = by_name["definitely-missing-pkg-xyz"]
    assert missing["ok"] is False
    assert missing["required"] is True
    assert missing["pinned"] == "1.2.3"
    # MetaTrader5 selalu dilaporkan sebagai opsional
    assert by_name["metatrader5"]["optional"] is True


def test_launcher_report_marks_status_tags():
    import io

    report = [
        {"name": "fastapi", "pinned": "0.1", "installed": "0.1", "ok": True, "optional": False, "required": True},
        {"name": "numpy", "pinned": "2.0", "installed": "1.9", "ok": True, "optional": False, "required": True},
        {"name": "duckdb", "pinned": "1.0", "installed": None, "ok": False, "optional": False, "required": True},
        {"name": "MetaTrader5", "pinned": None, "installed": None, "ok": False, "optional": True, "required": False},
    ]
    buf = io.StringIO()
    launcher.print_dependency_report(report, stream=buf)
    text = buf.getvalue()
    assert "Dependency preflight" in text
    assert "[OK]" in text and "fastapi" in text
    assert "[DIFF]" in text and "pinned 2.0" in text
    assert "[MISSING]" in text and "duckdb" in text
    assert "[OPTIONAL]" in text and "MetaTrader5" in text


def test_launcher_main_returns_2_when_required_dependency_missing(monkeypatch, capsys):
    report = [
        {
            "name": "numpy",
            "import": "numpy",
            "pinned": "2.0.0",
            "installed": None,
            "ok": False,
            "optional": False,
            "required": True,
            "error": "ModuleNotFoundError",
        }
    ]
    monkeypatch.setattr(launcher, "check_dependencies", lambda *_a, **_k: report)
    rc = launcher.main(["--no-browser"])
    out = capsys.readouterr()
    assert rc == 2
    assert "Missing required dependencies: numpy" in out.err
    assert "pip install -r requirements.txt" in out.err


# --------------------------------------------------------------- setup script
def test_setup_venv_python_paths(tmp_path):
    assert setup.venv_python(tmp_path, "win32") == tmp_path / "Scripts" / "python.exe"
    assert setup.venv_python(tmp_path, "linux") == tmp_path / "bin" / "python"


def test_setup_webui_assets_present_in_repo():
    assert setup.missing_webui_assets(REPO_ROOT) == []
    assert setup.check_webui_assets(REPO_ROOT) is True


def test_setup_detects_missing_webui_asset(tmp_path):
    (tmp_path / "webui" / "vendor").mkdir(parents=True)
    (tmp_path / "webui" / "index.html").write_text("x", encoding="utf-8")
    missing = setup.missing_webui_assets(tmp_path)
    assert "webui/app.js" in missing
    assert "webui/vendor/tailwind-browser.js" in missing


def test_setup_launch_args_forward_flags(tmp_path):
    args = setup.parse_args(
        ["--no-browser", "--feed", "fixture", "--data-dir", str(tmp_path / "d"), "--config-dir", str(tmp_path / "c")]
    )
    cmd = setup.launch_args(tmp_path / "py", tmp_path, args)
    assert cmd[0] == str(tmp_path / "py")
    assert cmd[1].endswith("StartPredictiveEngine.py")
    assert "--no-browser" in cmd
    assert cmd[cmd.index("--feed") + 1] == "fixture"
    assert cmd[cmd.index("--data-dir") + 1] == str(tmp_path / "d")
    default_cmd = setup.launch_args(tmp_path / "py", tmp_path, setup.parse_args([]))
    assert "--feed" not in default_cmd and "--no-browser" not in default_cmd


def test_setup_main_skip_install_without_venv_fails(tmp_path, capsys):
    assert setup.missing_webui_assets(REPO_ROOT) == []
    (tmp_path / "webui" / "vendor").mkdir(parents=True)
    for rel in setup.WEBUI_REQUIRED_FILES:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    rc = setup.main(["--skip-install"], repo_root=tmp_path)
    assert rc == 1
    assert "not found and --skip-install" in capsys.readouterr().out


def test_setup_main_installs_then_launches(tmp_path, monkeypatch, capsys):
    for rel in setup.WEBUI_REQUIRED_FILES:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("fastapi==0.1\n", encoding="utf-8")
    fake_py = setup.venv_python(tmp_path / ".venv")
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("", encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(setup.subprocess, "run", fake_run)
    monkeypatch.setattr(setup, "install_mt5", lambda *_a, **_k: calls.append(["mt5"]))
    rc = setup.main(["--no-browser", "--feed", "fixture"], repo_root=tmp_path)
    assert rc == 0
    assert any("pip" in c and "install" in c and "requirements.txt" in " ".join(c) for c in calls)
    assert calls[-1][0] == str(fake_py)
    assert calls[-1][1].endswith("StartPredictiveEngine.py")
    assert "--feed" in calls[-1]
    assert "virtual environment" in capsys.readouterr().out.lower()


# --------------------------------------------------------------- restart endpoint
def _make_client(tmp_path, store, feed, **kwargs):
    app = create_app(
        store=store,
        feed=feed,
        data_dir=tmp_path / "data",
        clock=feed.clock,
        **kwargs,
    )
    return TestClient(app, raise_server_exceptions=False)


def test_engine_restart_calls_callback_with_feed(tmp_path, store, feed):
    seen: list[str | None] = []
    client = _make_client(tmp_path, store, feed, restart_callback=seen.append)
    r = client.post("/api/v1/engine/restart", json={"feed": "fixture"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["restarting"] is True
    assert body["feed"] == "fixture"
    assert seen == ["fixture"]

    r = client.post("/api/v1/engine/restart")
    assert r.status_code == 200, r.text
    assert seen[-1] is None
    assert r.json()["feed"] == feed.name
    client.close()


@pytest.mark.parametrize(
    "payload,status",
    [
        ({"feed": "carrier-pigeon"}, 422),
        (["fixture"], 422),
    ],
)
def test_engine_restart_validates_feed_choice(tmp_path, store, feed, payload, status):
    seen: list[str | None] = []
    client = _make_client(tmp_path, store, feed, restart_callback=seen.append)
    r = client.post("/api/v1/engine/restart", json=payload)
    assert r.status_code == status
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert seen == []
    client.close()


def test_engine_restart_invalid_json_returns_400(tmp_path, store, feed):
    client = _make_client(tmp_path, store, feed)
    r = client.post("/api/v1/engine/restart", content=b"{not-json", headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_JSON"
    client.close()


def test_engine_restart_without_callback_restarts_in_process(tmp_path, store, feed):
    client = _make_client(tmp_path, store, feed)
    r = client.post("/api/v1/engine/restart", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["restarting"] is False
    assert body["feed"] == feed.name
    assert isinstance(body["running"], bool)
    client.close()


# ------------------------------------------------------------ webui asset markers
def test_webui_has_editable_settings_and_restart_controls():
    js = (REPO_ROOT / "webui" / "app.js").read_text(encoding="utf-8")
    for marker in (
        "api/v1/engine/restart",
        "btn-settings-apply",
        "btn-settings-discard",
        "data-setting-path",
        "settings-feed-box",
        "confirmRestartEngine",
        "settingsErrorBanner",
    ):
        assert marker in js, f"missing marker in app.js: {marker}"
    css = (REPO_ROOT / "webui" / "styles.css").read_text(encoding="utf-8")
    for marker in (".settings-actions", ".settings-form-grid", ".field-error", ".settings-feed-box"):
        assert marker in css, f"missing marker in styles.css: {marker}"


def test_is_git_checkout_detects_git_marker(tmp_path):
    from StartPredictiveEngine import is_git_checkout

    assert is_git_checkout(tmp_path) is False
    (tmp_path / ".git").mkdir()
    assert is_git_checkout(tmp_path) is True
