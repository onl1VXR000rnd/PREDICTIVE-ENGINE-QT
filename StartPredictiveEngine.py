#!/usr/bin/env python3
"""PREDICTIVE ENGINE - launcher (Phase 6: Uji Maju Demo).

Satu perintah:
    python StartPredictiveEngine.py

Alur:
1) preflight dependensi (tabel semua paket requirements.txt) + load/validasi config
2) pilih feed: --feed auto (MT5 jika tersedia, fallback fixture) | mt5 | fixture
3) bind FIXED 127.0.0.1:8089 (tanpa port shifting; berhenti jelas jika terpakai)
4) jalankan server + engine loop, buka WebUI.
5) restart in-process lewat POST /api/v1/engine/restart (opsional ganti feed)
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import socket
import sys
import threading
import time
import webbrowser
from importlib import import_module, metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
REQUIREMENTS_PATH = REPO_ROOT / "requirements.txt"

# Nama distribusi (requirements.txt) -> nama modul yang di-import.
DIST_IMPORT_NAMES = {
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "pydantic": "pydantic",
    "pyyaml": "yaml",
    "jsonschema": "jsonschema",
    "httpx": "httpx",
    "numpy": "numpy",
    "pandas": "pandas",
    "duckdb": "duckdb",
    "pyarrow": "pyarrow",
    "arch": "arch",
    "hmmlearn": "hmmlearn",
    "lightgbm": "lightgbm",
    "pytest": "pytest",
    "metatrader5": "MetaTrader5",
}
# Paket yang boleh tidak ada: pytest (dev/test) dan MetaTrader5 (Windows, opsional).
OPTIONAL_PACKAGES = {"pytest", "metatrader5"}
FEED_CHOICES = ("auto", "fixture", "mt5")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PREDICTIVE ENGINE launcher (Phase 6 - Uji Maju Demo, fixed port 8089)"
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="directory containing settings.yaml, templates/, sessions_default.json, ea_indicators.json",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="runtime data directory (default: <repo>/<general.data_dir>)",
    )
    parser.add_argument(
        "--feed",
        choices=["auto", "fixture", "mt5"],
        default="auto",
        help="market data feed: auto = MT5 if available else deterministic fixture",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open the WebUI in the default browser",
    )
    return parser.parse_args(argv)


def parse_requirements(path: Path | None = None) -> list[tuple[str, str | None]]:
    """Baca requirements.txt -> [(nama_distribusi, versi_pin|None)]."""

    req_path = Path(path) if path is not None else REQUIREMENTS_PATH
    items: list[tuple[str, str | None]] = []
    try:
        text = req_path.read_text(encoding="utf-8")
    except OSError:
        return items
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "http://", "https://", "git+")):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*(?:==\s*([^\s;]+))?", line)
        if not match:
            continue
        items.append((match.group(1), match.group(2)))
    return items


def _probe_package(dist_name: str, pinned: str | None, *, optional: bool) -> dict[str, object]:
    import_name = DIST_IMPORT_NAMES.get(dist_name.lower(), dist_name.replace("-", "_"))
    entry: dict[str, object] = {
        "name": dist_name,
        "import": import_name,
        "pinned": pinned,
        "installed": None,
        "ok": False,
        "optional": optional,
        "required": not optional,
        "error": None,
    }
    try:
        import_module(import_name)
        entry["ok"] = True
        try:
            entry["installed"] = metadata.version(dist_name)
        except metadata.PackageNotFoundError:
            entry["installed"] = None
    except Exception as exc:  # missing package atau DLL rusak
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def check_dependencies(requirements_path: Path | None = None) -> list[dict[str, object]]:
    """Preflight semua dependensi runtime: status import, versi terpasang vs pin."""

    report: list[dict[str, object]] = []
    seen: set[str] = set()
    for dist_name, pinned in parse_requirements(requirements_path):
        key = dist_name.lower()
        if key in seen:
            continue
        seen.add(key)
        report.append(_probe_package(dist_name, pinned, optional=key in OPTIONAL_PACKAGES))
    if "metatrader5" not in seen:
        report.append(_probe_package("MetaTrader5", None, optional=True))
    return report


def print_dependency_report(report: list[dict[str, object]], stream: object | None = None) -> None:
    out = stream if stream is not None else sys.stdout
    out.write(f"Dependency preflight (Python {platform.python_version()}):\n")
    for entry in report:
        name = str(entry["name"])
        pinned = entry.get("pinned")
        installed = entry.get("installed")
        if entry.get("ok"):
            if pinned and installed and str(installed) != str(pinned):
                tag, detail = "[DIFF]", f"{installed} (pinned {pinned})"
            else:
                tag, detail = "[OK]", str(installed or "installed")
        elif entry.get("optional"):
            tag, detail = "[OPTIONAL]", "not installed (optional)"
        else:
            tag = "[MISSING]"
            detail = f"needs {pinned}" if pinned else "not importable"
        out.write(f"  {tag:<10} {name:<14} {detail}\n")


def port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return True
        except OSError:
            return False


def is_git_checkout(root: Path) -> bool:
    return (root / ".git").exists()


def wait_port_free(host: str, port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_available(host, port):
            return True
        time.sleep(0.1)
    return port_available(host, port)


def build_feed(kind: str, settings: object) -> tuple[object, str | None]:
    """Bangun feed sesuai --feed; mode auto fallback ke fixture dengan catatan."""

    from core.data_feed import FixtureFeed

    if kind == "fixture":
        return FixtureFeed(), None

    from core.mt5_feed import MT5Feed

    symbol_cfg = getattr(settings, "symbol")
    broker_symbol = f"{symbol_cfg.symbol}{symbol_cfg.broker_suffix}" if symbol_cfg.broker_suffix else None
    mt5_feed = MT5Feed(broker_symbol=broker_symbol)
    try:
        mt5_feed.connect()
        return mt5_feed, None
    except Exception as exc:
        if kind == "mt5":
            raise RuntimeError(f"MT5 feed unavailable: {exc}") from exc
        return FixtureFeed(), f"MT5 unavailable ({exc}); using deterministic fixture feed."


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # Preflight: tampilkan tabel status semua dependensi sebelum server dijalankan.
    report = check_dependencies()
    print_dependency_report(report)
    missing = [str(entry["name"]) for entry in report if entry.get("required") and not entry.get("ok")]
    if missing:
        print(
            "[ERROR] Missing required dependencies: "
            + ", ".join(missing)
            + ". Run: pip install -r requirements.txt  (or: python SetupPredictiveEngine.py)",
            file=sys.stderr,
        )
        return 2

    import uvicorn

    from core import ENGINE_NAME, ENGINE_VERSION, HOST, PHASE, PORT
    from core.config import ConfigError, ConfigStore
    from core.server import create_app
    from core.signal_engine import utc_now

    try:
        store = ConfigStore(args.config_dir) if args.config_dir is not None else ConfigStore()
    except ConfigError as exc:
        print(f"[ERROR] Configuration error: {exc}", file=sys.stderr)
        return 2

    settings = store.settings
    host = HOST
    port = PORT
    data_dir = args.data_dir if args.data_dir is not None else REPO_ROOT / settings.general.data_dir

    if not port_available(host, port):
        print(
            f"[ERROR] {host}:{port} is already in use. Stop the process using port {port} and run again.",
            file=sys.stderr,
        )
        return 1

    server_holder: dict[str, object] = {"server": None}
    restart_state: dict[str, object] = {"requested": False, "feed": None}

    def request_shutdown() -> None:
        srv = server_holder.get("server")
        if srv is not None:
            srv.should_exit = True

    def request_restart(feed_choice: str | None = None) -> None:
        restart_state["requested"] = True
        restart_state["feed"] = feed_choice
        request_shutdown()

    feed_kind = args.feed
    first_run = True
    while True:
        restart_state["requested"] = False
        want_reconnect = feed_kind != "fixture"
        try:
            feed, feed_note = build_feed(feed_kind, store.settings)
        except RuntimeError as exc:
            if first_run:
                print(f"[ERROR] {exc}", file=sys.stderr)
                return 2
            print(f"[WARN] {exc}; falling back to fixture feed.", file=sys.stderr)
            feed_kind = "fixture"
            feed, feed_note = build_feed("fixture", store.settings)

        reconnect_provider = (
            (lambda: build_feed("mt5", store.settings)[0]) if want_reconnect else None
        )
        app = create_app(
            store=store,
            feed=feed,
            data_dir=data_dir,
            clock=utc_now,
            shutdown_callback=request_shutdown,
            restart_callback=request_restart,
            feed_reconnect=reconnect_provider,
        )

        log_level = store.settings.general.log_level.lower()
        config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level=log_level,
            access_log=False,
            timeout_graceful_shutdown=2,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run,
            name="predictive-engine-server",
            daemon=True,
        )
        thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and thread.is_alive() and not server.started:
            time.sleep(0.05)
        if not server.started:
            server.should_exit = True
            thread.join(timeout=3.0)
            print(f"[ERROR] Could not bind {host}:{port}.", file=sys.stderr)
            return 1

        server_holder["server"] = server
        url = f"http://{host}:{port}/"
        app.state.bus.publish(
            "INFO",
            "engine.started",
            f"{ENGINE_NAME} {ENGINE_VERSION} server listening on {url} (phase {PHASE}, feed={feed.name}).",
        )
        if first_run and not is_git_checkout(REPO_ROOT):
            warning = (
                "Folder ini bukan checkout git (kemungkinan diekstrak dari ZIP); update `git pull` "
                "di folder lain tidak berpengaruh. Engine tetap berjalan dari folder ini."
            )
            print(f"[WARN] {warning}", file=sys.stderr)
            try:
                app.state.bus.publish("WARN", "data.warning", warning)
            except Exception:
                pass
        if store.settings.general.auto_start_engine:
            app.state.engine.start()

        print(f"{ENGINE_NAME} {ENGINE_VERSION} - Phase {PHASE} (L0 - Automated Data)")
        print(f"WebUI : {url}")
        print(f"API   : {url}api/v1/health")
        if feed_note:
            print(f"Note  : {feed_note}")
        print(f"Feed  : {feed.name}")
        print(f"Config: {store.settings_path}")
        print(f"Data  : {Path(data_dir).resolve()}")
        print("Stop  : press Ctrl+C (or POST /api/v1/engine/shutdown)")

        if first_run and not args.no_browser and store.settings.general.open_browser_on_start:
            timer = threading.Timer(0.6, lambda: webbrowser.open(url))
            timer.daemon = True
            timer.start()

        interrupted = False
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            interrupted = True
            print("\nStopping PREDICTIVE ENGINE ...")
        finally:
            try:
                app.state.engine.stop()
            except Exception:
                pass
            shutdown_feed = getattr(feed, "shutdown", None)
            if callable(shutdown_feed):
                try:
                    shutdown_feed()
                except Exception:
                    pass
            server.should_exit = True
            thread.join(timeout=5.0)
            try:
                app.state.bus.publish("INFO", "engine.stopped", f"{ENGINE_NAME} server stopped.")
            except Exception:
                pass

        if interrupted:
            return 0
        if restart_state["requested"]:
            next_feed = str(restart_state["feed"] or feed_kind)
            server_holder["server"] = None
            print(f"Restarting PREDICTIVE ENGINE (feed={next_feed}) ...")
            if not wait_port_free(host, port, timeout=5.0):
                print(
                    f"[ERROR] {host}:{port} is still busy after shutdown; cannot restart.",
                    file=sys.stderr,
                )
                return 1
            feed_kind = next_feed
            first_run = False
            continue
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
