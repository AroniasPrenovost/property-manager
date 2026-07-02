#!/usr/bin/env python3
"""Run everything: the folder watcher (background thread) + the web UI.

This is what the macOS LaunchAgent runs so the app is always available.
"""
from waitress import serve

from propmgr import config, importer, watcher, webapp


def main():
    config.ensure_dirs()
    # Auto-import scans from a plugged-in scanner / SD card into the inbox...
    importer.start(block=False)
    # ...then the inbox watcher reads and files them.
    watcher.start(block=False)
    app = webapp.create_app()
    print(f"[web] http://{config.WEB_HOST}:{config.WEB_PORT}")
    serve(app, host=config.WEB_HOST, port=config.WEB_PORT, threads=8)


if __name__ == "__main__":
    main()
