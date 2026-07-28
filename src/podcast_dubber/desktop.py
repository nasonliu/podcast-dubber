from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path

from .webapp import create_server


def default_data_root() -> Path:
    """Where work/ and outputs/ live when running as a frozen desktop app."""
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "PodcastDubber"
    return Path.cwd()


def main(root: Path | None = None) -> int:
    root = (root or default_data_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    server = create_server(root, "127.0.0.1", 0)
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}"
    try:
        import webview
    except ImportError:
        print(f"Podcast Dubber: {url}", flush=True)
        webbrowser.open(url)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.25},
        daemon=True,
    )
    thread.start()
    try:
        webview.create_window(
            "回声译制台 · Podcast Dubber",
            url,
            width=1280,
            height=860,
            min_size=(960, 640),
        )
        webview.start()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    return 0
