#!/usr/bin/env python3
"""Run only the web UI (no watcher)."""
from waitress import serve

from propmgr import config, webapp

if __name__ == "__main__":
    config.ensure_dirs()
    print(f"[web] http://{config.WEB_HOST}:{config.WEB_PORT}")
    serve(webapp.create_app(), host=config.WEB_HOST, port=config.WEB_PORT, threads=8)
