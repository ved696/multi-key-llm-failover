"""Launcher: starts the local server and opens the browser. This is the PyInstaller entry point."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.request
import webbrowser

from mkf import __version__
from mkf.config import app_dir, load_settings
from mkf.server import APP_ID, make_server

HOST = "127.0.0.1"
DEFAULT_PORT = 8765  # fixed on purpose: the browser keeps keys and chats per origin (host:port)


def is_our_app(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == APP_ID
    except Exception:
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Multi-Key LLM Failover Chat")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to listen on (default {DEFAULT_PORT})")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    args = parser.parse_args(argv)

    url = f"http://{HOST}:{args.port}/"
    if is_our_app(args.port):
        print(f"Already running at {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    settings = load_settings()
    try:
        server = make_server(HOST, args.port, settings)
    except OSError as err:
        print(f"Could not start on port {args.port}: {err}\nTry another port with --port 9000", file=sys.stderr)
        return 1

    print(f"Multi-Key LLM Failover {__version__}", flush=True)
    print(f"Open {url}   (Ctrl+C or close this window to quit)", flush=True)
    print(f"Optional server-side keys: put them in {app_dir() / '.env.local'}", flush=True)
    for warning in settings.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
