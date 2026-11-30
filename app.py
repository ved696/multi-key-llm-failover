"""Launcher and PyInstaller entry point.

Opens the app in its own desktop window (pywebview). If the window cannot be created
(for example the WebView2 runtime is missing) it falls back to the default browser.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
import webbrowser
from typing import Optional

from mkf import __version__
from mkf.config import app_dir, data_dir, load_settings
from mkf.server import APP_ID, make_server

HOST = "127.0.0.1"
DEFAULT_PORT = 8765  # fixed on purpose: the window keeps keys and chats per address (host:port)
TITLE = "Multi-Key LLM Failover"


def running_instance(port: int) -> Optional[dict]:
    """Returns the health info when this app is already running on the port."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=1.5) as r:
            data = json.loads(r.read().decode())
            return data if data.get("app") == APP_ID else None
    except Exception:
        return None


def focus_instance(port: int) -> None:
    try:
        req = urllib.request.Request(f"http://{HOST}:{port}/api/focus", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).read()
    except Exception:
        pass


def run_window(server, url: str) -> bool:
    """Shows the app in a native window. Returns False if no window could be opened."""
    try:
        import webview
    except Exception:
        return False
    try:
        server.native = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        window = webview.create_window(
            TITLE, url, width=1120, height=820, min_size=(800, 560),
            background_color="#101216", text_select=True, zoomable=True,
        )

        def focus() -> None:
            window.restore()
            window.show()

        server.on_focus = focus
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True   # Export JSON
        except Exception:
            pass
        webview.start(private_mode=False, storage_path=str(data_dir()))  # keeps keys and chats between launches
        return True
    except Exception as err:
        print(f"Could not open the app window ({err}); using your browser instead.", file=sys.stderr)
        server.native = False
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to listen on (default {DEFAULT_PORT})")
    parser.add_argument("--browser", action="store_true", help="use the default browser instead of an app window")
    parser.add_argument("--no-browser", action="store_true", help="start the server only (implies --browser)")
    args = parser.parse_args(argv)

    url = f"http://{HOST}:{args.port}/"
    existing = running_instance(args.port)
    if existing:
        if existing.get("native"):
            focus_instance(args.port)
        elif not args.no_browser:
            webbrowser.open(url)
        print(f"Already running at {url}")
        return 0

    settings = load_settings()
    try:
        server = make_server(HOST, args.port, settings)
    except OSError as err:
        print(f"Could not start on port {args.port}: {err}\nTry another port with --port 9000", file=sys.stderr)
        return 1
    for warning in settings.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"{TITLE} {__version__}", flush=True)
    print(f"Optional server-side keys: put them in {app_dir() / '.env.local'}", flush=True)

    if not (args.browser or args.no_browser):
        if run_window(server, url):   # returns when the window is closed
            server.shutdown()
            server.server_close()
            return 0

    # Browser mode (also the fallback). The UI shows a Quit button because there is no window to close.
    server.on_quit = lambda: os._exit(0)
    print(f"Open {url}   (Ctrl+C to quit)", flush=True)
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
