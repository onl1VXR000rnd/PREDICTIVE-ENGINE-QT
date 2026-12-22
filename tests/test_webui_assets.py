"""Aset WebUI dan EA Connector Phase 0 ada dan konsisten dengan blueprint."""

from __future__ import annotations

import re

from core.config import REPO_ROOT

WEBUI = REPO_ROOT / "webui"
EA_DIR = REPO_ROOT / "PES_EA_Connector"


def test_webui_files_exist():
    for rel in (
        "index.html",
        "styles.css",
        "app.js",
        "vendor/tailwind-browser.js",
        "vendor/icons/sprite.svg",
        "vendor/icons/logo.svg",
    ):
        path = WEBUI / rel
        assert path.is_file(), f"missing {rel}"
        assert path.stat().st_size > 0, f"empty {rel}"


def test_design_tokens_and_non_responsive_layout():
    css = (WEBUI / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"--bg:\s*#090a0d", css)
    assert re.search(r"--radius:\s*0px", css)
    assert "border-radius: var(--radius) !important" in css
    assert "2400px" in css  # min-width target 2560x1440, non-responsive
    assert "Segoe UI" in css
    assert "Cascadia Mono" in css
    assert "@media" in css  # reduced-motion handled, not responsive layout breakpoints
    # Tidak ada layout breakpoint responsif (max-width/min-width media queries).
    assert not re.search(r"@media[^{]*(min|max)-width", css)


def test_index_has_six_tabs_and_assets():
    html = (WEBUI / "index.html").read_text(encoding="utf-8")
    tabs = re.findall(r'class="tab[^"]*"[^>]*data-tab="([a-z]+)"', html)
    assert tabs == ["overview", "signals", "settings", "broker", "evaluation", "logs"]
    for panel in ("overview", "signals", "settings", "broker", "evaluation", "logs"):
        assert f'data-panel="{panel}"' in html
    assert 'src="vendor/tailwind-browser.js"' in html
    assert 'src="app.js"' in html
    assert 'href="styles.css"' in html
    # tidak ada teks berbahasa Indonesia yang tampil di UI (semua bahasa Inggris)
    for word in ("Tidak ada", "Pengaturan", "Sinyal", "Ringkasan"):
        assert word not in html


def test_sprite_contains_required_icons():
    sprite = (WEBUI / "vendor" / "icons" / "sprite.svg").read_text(encoding="utf-8")
    for icon in ("i-logo", "i-play", "i-stop", "i-refresh", "i-alert", "i-info", "i-check", "i-search"):
        assert f'id="{icon}"' in sprite


def test_app_js_uses_relative_api_paths_only():
    js = (WEBUI / "app.js").read_text(encoding="utf-8")
    assert "api/v1/status" in js
    assert "api/v1/signals" in js
    assert "api/v1/settings" in js
    assert "api/v1/engine/recompute" in js
    assert "EventSource('events')" in js
    # Tidak ada aset CDN eksternal (WebUI harus jalan offline); hanya loopback yang boleh disebut.
    assert "https://" not in js and "//cdn." not in js
    for url in re.findall(r"https?://[^\s'\"<>]+", js):
        assert url.startswith("http://127.0.0.1"), url
    # Path fetch tidak diawali slash agar aman di bawah reverse proxy.
    assert not re.search(r"['\"]/api/v1/", js)


def test_ea_connector_files_and_contract_strings():
    mq5 = EA_DIR / "Predictive_Engine_Connector.mq5"
    assert mq5.is_file()
    src = mq5.read_text(encoding="utf-8")
    for endpoint in (
        "/api/v1/ea/handshake",
        "/api/v1/ea/heartbeat",
        "/api/v1/ea/snapshot",
        "/api/v1/ea/signal-ack",
        "/api/v1/ea/config",
        "/api/v1/signal?symbol=",
    ):
        assert endpoint in src, endpoint
    for code in ("409", "404", "WebRequest", "OnTimer", "OnDeinit", "OnInit"):
        assert code in src
    # EA tidak mengandung fungsi trading.
    for forbidden in ("OrderSend", "OrderClose", "PositionClose", "CTrade", "trade.Buy", "trade.Sell"):
        assert forbidden not in src, forbidden
    for res in ("PES_Json.mqh", "PES_Http.mqh", "PES_Snapshot.mqh", "PES_Hud.mqh"):
        assert (EA_DIR / "MQL5_resources" / res).is_file()
    # String UI/log/JSON EA berbahasa Inggris: cek komentar header tidak masuk string.
    snapshot_src = (EA_DIR / "MQL5_resources" / "PES_Snapshot.mqh").read_text(encoding="utf-8")
    for schema_key in (
        "schema_version", "ea_version", "sent_utc", "terminal", "account", "login_hash",
        "symbol", "sessions_trade", "chart", "indicators", "positions", "commission_estimate",
    ):
        assert f'\\"{schema_key}\\"' in snapshot_src, schema_key


def test_launcher_exists_and_supports_flags():
    src = (REPO_ROOT / "StartPredictiveEngine.py").read_text(encoding="utf-8")
    for flag in ("--config-dir", "--data-dir", "--feed", "--no-browser"):
        assert flag in src
    # Port statis 8089: tidak ada flag --port dan tidak ada port shifting.
    assert '"--port"' not in src
    assert "MAX_PORT_ATTEMPTS" not in src
    assert "uvicorn" in src
    config_src = (REPO_ROOT / "core" / "config.py").read_text(encoding="utf-8")
    assert "port is locked to" in config_src


def test_phase3_webui_walk_forward_assets():
    index_html = (WEBUI / "index.html").read_text(encoding="utf-8")
    app_js = (WEBUI / "app.js").read_text(encoding="utf-8")
    styles = (WEBUI / "styles.css").read_text(encoding="utf-8")

    for marker in (
        "btn-run-eval",
        "eval-walkforward",
        "eval-wf-meta",
        "Phase 6",
        "ov-risk",
        "eval-forward",
        "eval-forward-meta",
    ):
        assert marker in index_html, marker
    for marker in (
        "renderRisk",
        "OUTCOME_CLASS",
        "outcomeBadge",
        "outcome_detail",
        "api/v1/evaluation/run",
        "runEvaluation",
        "settings-template",
        "walk_forward",
        "Release gate criteria",
        "Template comparison",
        "release_status",
    ):
        assert marker in app_js, marker
    for marker in (".panel-actions", ".wf-equity"):
        assert marker in styles, marker


def test_phase3_diagnostics_panel_control_section_and_optional_toggle():
    index_html = (WEBUI / "index.html").read_text(encoding="utf-8")
    app_js = (WEBUI / "app.js").read_text(encoding="utf-8")
    styles = (WEBUI / "styles.css").read_text(encoding="utf-8")
    assert 'id="ov-diagnostics"' in index_html
    assert 'data-settings-section="control"' in index_html
    for marker in (
        "renderDiagnostics",
        "toggle-optional-sources",
        "showOptionalSources",
        "market_data.mt5_reconnect_interval_seconds",
        "Engine Control",
    ):
        assert marker in app_js, marker
    for marker in (".diag-list", ".diag-item", ".settings-toggle-row"):
        assert marker in styles, marker


def test_phase4_phase5_signal_policy_labels_in_webui_and_ea():
    js = (WEBUI / "app.js").read_text(encoding="utf-8")
    for marker in (
        "fallback: belum ada laporan validated",
        "directional_provisional",
        "PROVISIONAL — belum tervalidasi",
        "'strategy.signal_policy'",
        "presetModelLabel",
    ):
        assert marker in js, marker
    assert "stub_rule@" not in js

    mq5 = (EA_DIR / "Predictive_Engine_Connector.mq5").read_text(encoding="utf-8")
    for marker in (
        "fallback: belum ada laporan validated",
        "g_sigVerdict",
        "g_sigBlockers",
        "g_sigProvisionalLbl",
        "BLOCKER : ",
        "VERDICT : ",
    ):
        assert marker in mq5, marker
    json_src = (EA_DIR / "MQL5_resources" / "PES_Json.mqh").read_text(encoding="utf-8")
    assert "PeJsonGetArray" in json_src
