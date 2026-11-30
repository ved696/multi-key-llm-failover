"""Builds the desktop app for the OS you run this on (PyInstaller cannot cross-compile).

    pip install -r requirements-dev.txt
    python build.py

Windows: dist/MultiKeyFailover.exe, a windowed app (own window, no console, own icon).
macOS: dist/MultiKeyFailover.app, a native app bundle.
Linux: dist/MultiKeyFailover, launched from the installed Applications menu.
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
    app_name = "MultiKeyFailover" if windows or sys.platform != "darwin" else "Multi-Key LLM Failover"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", app_name,
        "--add-data", f"{ROOT / 'mkf' / 'static'}{os.pathsep}mkf/static",   # the app's screens
        "--collect-data", "certifi",                                         # CA bundle for HTTPS to providers
    ]
    if windows:
        cmd += ["--windowed", "--collect-all", "webview", "--icon", str(ROOT / "assets" / "icon.ico")]
    elif sys.platform == "darwin":
        cmd += ["--windowed", "--collect-all", "webview", "--osx-bundle-identifier", "com.vedantjadhav.multikeyfailover"]
        mac_icon = ROOT / "assets" / "icon.icns"
        if mac_icon.exists():
            cmd += ["--icon", str(mac_icon)]
    else:
        cmd += ["--exclude-module", "webview"]   # browser window launched from the Linux app menu
    cmd.append(str(ROOT / "app.py"))
    subprocess.check_call(cmd, cwd=ROOT)

    dist = ROOT / "dist"
    shutil.copy(ROOT / ".env.example", dist / ".env.example")
    artifact = dist / "MultiKeyFailover.exe" if windows else (
        dist / "Multi-Key LLM Failover.app" if sys.platform == "darwin" else dist / "MultiKeyFailover"
    )
    print(f"\nBuilt {artifact}\nOptional server-side keys can be configured in .env.local (see .env.example).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
