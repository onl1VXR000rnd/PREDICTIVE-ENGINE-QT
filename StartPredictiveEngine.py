#!/usr/bin/env python3
"""PREDICTIVE ENGINE - launcher (Phase 4: L2+L3 Predictor & Confidence).

Satu perintah:
    python StartPredictiveEngine.py

Alur:
1) cek dependensi + load/validasi config
2) pilih feed: --feed auto (MT5 jika tersedia, fallback fixture) | mt5 | fixture
3) bind FIXED 127.0.0.1:8089 (tanpa port shifting; berhenti jelas jika terpakai)
4) jalankan server + engine loop, buka WebUI.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PREDICTIVE ENGINE launcher (Phase 4 - L2+L3 Predictor & Confidence, fixed port 8089)"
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


def port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return True
        except OSError:
            return False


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

    # Cek dependensi lebih awal dengan pesan yang jelas untuk pengguna.
    try:
        import duckdb  # noqa: F401
        import fastapi  # noqa: F401
        import jsonschema  # noqa: F401
        import pyarrow  # noqa: F401
        import pydantic  # noqa: F401
        import uvicorn
        import yaml  # noqa: F401
    except ImportError as exc:
        print(
            f"[ERROR] Missing dependency '{exc.name}'. Run: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 2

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

    try:
        feed, feed_note = build_feed(args.feed, settings)
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    server_holder: dict[str, object] = {"server": None}

    def request_shutdown() -> None:
        srv = server_holder.get("server")
        if srv is not None:
            srv.should_exit = True

    app = create_app(
        store=store,
        feed=feed,
        data_dir=data_dir,
        clock=utc_now,
        shutdown_callback=request_shutdown,
    )

    log_level = settings.general.log_level.lower()
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=log_level,
        access_log=False,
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
    if settings.general.auto_start_engine:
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

    if not args.no_browser and settings.general.open_browser_on_start:
        timer = threading.Timer(0.6, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()

    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
