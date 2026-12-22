#!/usr/bin/env python3
"""PREDICTIVE ENGINE - one-command setup & launcher.

Membuat .venv lokal, menginstal semua dependensi (requirements.txt + MetaTrader5
opsional di Windows), memeriksa aset WebUI (Tailwind sudah bundled lokal, tanpa
npm/CDN), lalu menjalankan StartPredictiveEngine.py dengan Python dari .venv.

Contoh:
    python SetupPredictiveEngine.py
    python SetupPredictiveEngine.py --no-browser
    python SetupPredictiveEngine.py --feed fixture --skip-install
    python SetupPredictiveEngine.py --no-browser --data-dir D:\\pe-data
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
VENV_DIR_NAME = ".venv"
REQUIREMENTS_FILE = "requirements.txt"
WEBUI_REQUIRED_FILES = (
    "webui/index.html",
    "webui/app.js",
    "webui/styles.css",
    "webui/vendor/tailwind-browser.js",
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PREDICTIVE ENGINE setup: buat .venv, install dependensi, lalu jalankan engine."
    )
    parser.add_argument(
        "--skip-install",
        action="store_true",
        help="lewati pembuatan .venv dan pip install; langsung jalankan engine",
    )
    parser.add_argument(
        "--no-mt5",
        action="store_true",
        help="jangan mencoba menginstal paket MetaTrader5 (opsional, Windows)",
    )
    parser.add_argument("--no-browser", action="store_true", help="lanjutkan ke StartPredictiveEngine.py")
    parser.add_argument(
        "--feed",
        choices=["auto", "fixture", "mt5"],
        default="auto",
        help="feed data pasar untuk launcher (default: auto)",
    )
    parser.add_argument("--data-dir", default=None, help="folder data runtime (opsional)")
    parser.add_argument("--config-dir", default=None, help="folder config (opsional)")
    return parser.parse_args(argv)


def venv_python(venv_dir: Path, platform_name: str | None = None) -> Path:
    plat = platform_name if platform_name is not None else sys.platform
    if plat == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def base_python() -> str:
    candidate = sys.executable
    if candidate and Path(candidate).exists():
        return candidate
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return "python"


def missing_webui_assets(repo_root: Path) -> list[str]:
    return [rel for rel in WEBUI_REQUIRED_FILES if not (repo_root / rel).is_file()]


def _runner(run=None):
    return run if run is not None else subprocess.run


def ensure_venv(repo_root: Path, venv_dir: Path, run=None) -> Path:
    run = _runner(run)
    target = venv_python(venv_dir)
    if target.exists():
        print(f"[OK] Virtual environment already exists: {venv_dir}")
        return target
    print(f"[SETUP] Creating virtual environment at {venv_dir} ...")
    result = run([base_python(), "-m", "venv", str(venv_dir)])
    if result.returncode != 0 or not target.exists():
        raise RuntimeError(
            "Could not create the virtual environment. On Debian/Ubuntu install python3-venv; "
            "on Windows install Python from python.org (not the Microsoft Store stub)."
        )
    print("[OK] Virtual environment ready.")
    return target


def ensure_pip(venv_py: Path, run=None) -> None:
    run = _runner(run)
    probe = run([str(venv_py), "-m", "pip", "--version"])
    if probe.returncode != 0:
        print("[SETUP] pip missing in venv; bootstrapping with ensurepip ...")
        result = run([str(venv_py), "-m", "ensurepip", "--upgrade"])
        if result.returncode != 0:
            raise RuntimeError("pip is not available in the virtual environment.")


def install_requirements(venv_py: Path, requirements_path: Path, run=None) -> None:
    run = _runner(run)
    if not requirements_path.is_file():
        raise RuntimeError(f"requirements file not found: {requirements_path}")
    print(f"[SETUP] Installing dependencies from {requirements_path.name} ...")
    result = run(
        [
            str(venv_py),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-r",
            str(requirements_path),
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(
            "pip install failed. Check your internet connection/proxy, then run this script again."
        )
    print("[OK] Dependencies installed.")


def install_mt5(venv_py: Path, platform_name: str | None = None, run=None) -> None:
    run = _runner(run)
    plat = platform_name if platform_name is not None else sys.platform
    if plat != "win32":
        print("[SKIP] MetaTrader5 package is Windows-only; engine will use the fixture feed if MT5 is absent.")
        return
    print("[SETUP] Installing optional MetaTrader5 package (Windows) ...")
    result = run(
        [str(venv_py), "-m", "pip", "install", "--disable-pip-version-check", "MetaTrader5"]
    )
    if result.returncode == 0:
        print("[OK] MetaTrader5 installed.")
    else:
        print("[WARN] MetaTrader5 could not be installed; engine will fall back to the fixture feed.")


def check_webui_assets(repo_root: Path) -> bool:
    missing = missing_webui_assets(repo_root)
    if missing:
        print("[ERROR] Missing WebUI assets: " + ", ".join(missing))
        return False
    print(
        "[OK] WebUI assets present (bundled local Tailwind at webui/vendor/tailwind-browser.js; "
        "no npm install or CDN needed)."
    )
    return True


def launch_args(venv_py: Path, repo_root: Path, args: argparse.Namespace) -> list[str]:
    cmd = [str(venv_py), str(repo_root / "StartPredictiveEngine.py")]
    if args.no_browser:
        cmd.append("--no-browser")
    if args.feed and args.feed != "auto":
        cmd += ["--feed", args.feed]
    if args.data_dir:
        cmd += ["--data-dir", args.data_dir]
    if args.config_dir:
        cmd += ["--config-dir", args.config_dir]
    return cmd


def main(argv: list[str] | None = None, repo_root: Path | None = None) -> int:
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    args = parse_args(argv)
    print("PREDICTIVE ENGINE setup")
    print(f"Repository : {root}")
    print(f"Python     : {sys.version.split()[0]} ({sys.executable})")
    print(f"Platform   : {sys.platform}")
    if os.name == "nt":
        print("Tip        : run this from PowerShell or cmd in the repository folder.")

    if not check_webui_assets(root):
        return 1

    venv_dir = root / VENV_DIR_NAME
    target = venv_python(venv_dir)
    try:
        if args.skip_install:
            if not target.exists():
                print(
                    f"[ERROR] {venv_dir} not found and --skip-install was given. "
                    "Run again without --skip-install."
                )
                return 1
            print("[SKIP] Install steps skipped; using existing virtual environment.")
        else:
            target = ensure_venv(root, venv_dir)
            ensure_pip(target)
            install_requirements(target, root / REQUIREMENTS_FILE)
            if not args.no_mt5:
                install_mt5(target)
            else:
                print("[SKIP] MetaTrader5 install skipped (--no-mt5).")
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    cmd = launch_args(target, root, args)
    print("[RUN] " + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(root))
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
