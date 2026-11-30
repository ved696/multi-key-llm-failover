"""Builds the downloadable app for the OS you run this on (PyInstaller cannot cross-compile).

    pip install -r requirements-dev.txt
    python build.py

Windows: dist/MultiKeyFailover.exe, a windowed app (own window, no console, own icon).
Other systems: dist/MultiKeyFailover, which opens in your browser.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is not installed. Run: pip install -r requirements-dev.txt", file=sys.stderr)
        return 1

    windows = sys.platform == "win32"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", "MultiKeyFailover",
        "--add-data", f"{ROOT / 'mkf' / 'static'}{os.pathsep}mkf/static",   # the app's screens
        "--collect-data", "certifi",                                         # CA bundle for HTTPS to providers
    ]
    if windows:
        cmd += ["--windowed", "--collect-all", "webview", "--icon", str(ROOT / "assets" / "icon.ico")]
    else:
        cmd += ["--exclude-module", "webview"]   # no native window outside Windows: browser mode
    cmd.append(str(ROOT / "app.py"))
    subprocess.check_call(cmd, cwd=ROOT)

    dist = ROOT / "dist"
    shutil.copy(ROOT / ".env.example", dist / ".env.example")
    exe = dist / ("MultiKeyFailover.exe" if windows else "MultiKeyFailover")
    print(f"\nBuilt {exe}\nOptional server-side keys go in .env.local next to the app (see .env.example).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
