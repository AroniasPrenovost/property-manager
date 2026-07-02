#!/usr/bin/env python3
"""Run only the folder watcher (no web UI)."""
from propmgr import watcher

if __name__ == "__main__":
    watcher.start(block=True)
