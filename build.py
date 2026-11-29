"""Builds a single-file executable for the OS you run this on (PyInstaller cannot cross-compile).

    pip install -r requirements-dev.txt
    python build.py

Output: dist/MultiKeyFailover (dist/MultiKeyFailover.exe on Windows)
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

    static = ROOT / "mkf" / "static"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", "MultiKeyFailover",
        "--add-data", f"{static}{os.pathsep}mkf/static",   # the web UI
        "--collect-data", "certifi",                         # CA bundle for HTTPS to providers
        str(ROOT / "app.py"),
    ]
    subprocess.check_call(cmd, cwd=ROOT)

    dist = ROOT / "dist"
    shutil.copy(ROOT / ".env.example", dist / ".env.example")
    exe = next(p for p in dist.iterdir() if p.name.startswith("MultiKeyFailover") and p.suffix in ("", ".exe") and p.is_file())
    print(f"\nBuilt {exe}\nShip it together with .env.example (optional server-side keys go in .env.local next to the exe).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
