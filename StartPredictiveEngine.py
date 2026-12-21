#!/usr/bin/env python3
"""PREDICTIVE ENGINE - launcher (Phase 0: Foundation & Contracts).

Satu perintah:
    python StartPredictiveEngine.py

Alur:
1) cek dependensi + load/validasi config
2) cari port loopback yang bebas (port settings + 0..10)
3) start server FastAPI/uvicorn di background thread
4) start SignalEngine loop (bila auto_start_engine true)
5) buka WebUI di browser default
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
MAX_PORT_ATTEMPTS = 11  # port diminta + 10 port berikutnya


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PREDICTIVE ENGINE launcher (Phase 0 - Foundation & Contracts)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="override server port from settings.yaml (loopback only; default: settings general.port)",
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
        choices=["fixture"],
        default="fixture",
        help="market data feed (Phase 0 supports the deterministic fixture feed only)",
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


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.port is not None and not (1024 <= args.port <= 65535):
        print("[ERROR] --port must be within 1024..65535", file=sys.stderr)
        return 2

    # Cek dependensi lebih awal dengan pesan yang jelas untuk pengguna.
    try:
        import fastapi  # noqa: F401
        import jsonschema  # noqa: F401
        import pydantic  # noqa: F401
        import uvicorn
        import yaml  # noqa: F401
    except ImportError as exc:
        print(
            f"[ERROR] Missing dependency '{exc.name}'. Run: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 2

    from core import ENGINE_NAME, ENGINE_VERSION, PHASE
    from core.config import ConfigError, ConfigStore
    from core.data_feed import FixtureFeed
    from core.server import create_app
    from core.signal_engine import utc_now

    try:
        store = ConfigStore(args.config_dir) if args.config_dir is not None else ConfigStore()
    except ConfigError as exc:
        print(f"[ERROR] Configuration error: {exc}", file=sys.stderr)
        return 2

    settings = store.settings
    host = "127.0.0.1"
    requested_port = args.port if args.port is not None else settings.general.port
    data_dir = args.data_dir if args.data_dir is not None else REPO_ROOT / settings.general.data_dir
    feed = FixtureFeed()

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
    server = None
    port = None
    thread = None
    for offset in range(MAX_PORT_ATTEMPTS):
        candidate_port = requested_port + offset
        if candidate_port > 65535 or not port_available(host, candidate_port):
            continue
        config = uvicorn.Config(
            app,
            host=host,
            port=candidate_port,
            log_level=log_level,
            access_log=False,
        )
        candidate_server = uvicorn.Server(config)
        candidate_thread = threading.Thread(
            target=candidate_server.run,
            name="predictive-engine-server",
            daemon=True,
        )
        candidate_thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and candidate_thread.is_alive() and not candidate_server.started:
            time.sleep(0.05)
        if candidate_server.started:
            server, port, thread = candidate_server, candidate_port, candidate_thread
            break
        candidate_server.should_exit = True
        candidate_thread.join(timeout=3.0)

    if server is None or port is None or thread is None:
        print(
            f"[ERROR] Could not bind {host}:{requested_port}-{requested_port + MAX_PORT_ATTEMPTS - 1}.",
            file=sys.stderr,
        )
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

    print(f"{ENGINE_NAME} {ENGINE_VERSION} - Phase {PHASE} (Foundation & Contracts)")
    print(f"WebUI : {url}")
    print(f"API   : {url}api/v1/health")
    if port != requested_port:
        print(f"Note  : port {requested_port} was busy; using {port} instead.")
    print(f"Feed  : {feed.name} (deterministic synthetic candles; MT5 feed arrives in Phase 1)")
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
        server.should_exit = True
        thread.join(timeout=5.0)
        try:
            app.state.bus.publish("INFO", "engine.stopped", f"{ENGINE_NAME} server stopped.")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
