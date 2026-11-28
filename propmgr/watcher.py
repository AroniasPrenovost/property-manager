"""Watch the inbox folder and process each new scan as it lands.

Scanners often write a file incrementally, so we wait for the file size to stop
changing before reading it.
"""
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from . import config, processor


def _is_candidate(path: Path) -> bool:
    if path.name.startswith(".") or path.name.endswith(".tmp"):
        return False
    return path.suffix.lower() in config.SUPPORTED_EXTS


def _wait_until_stable(path: Path, timeout: float = 30.0) -> bool:
    """Return True once the file size has been steady for ~1.5s."""
    last_size = -1
    stable_for = 0.0
    waited = 0.0
    while waited < timeout:
        if not path.exists():
            return False
        size = path.stat().st_size
        if size == last_size and size > 0:
            stable_for += 0.5
            if stable_for >= 1.5:
                return True
        else:
            stable_for = 0.0
        last_size = size
        time.sleep(0.5)
        waited += 0.5
    return path.exists()


class _Handler(FileSystemEventHandler):
    def __init__(self):
        self._seen = set()
        self._lock = threading.Lock()

    def on_created(self, event):
        self._maybe_process(event)

    def on_moved(self, event):
        # e.g. a download finishing renames foo.crdownload -> foo.jpg
        self._maybe_process(event, attr="dest_path")

    def _maybe_process(self, event, attr="src_path"):
        if event.is_directory:
            return
        path = Path(getattr(event, attr))
        if not _is_candidate(path):
            return
        with self._lock:
            if str(path) in self._seen:
                return
            self._seen.add(str(path))
        threading.Thread(target=self._handle, args=(path,), daemon=True).start()

    def _handle(self, path: Path):
        try:
            if _wait_until_stable(path):
                processor.process_file(path)
        finally:
            with self._lock:
                self._seen.discard(str(path))


def _process_existing():
    """Handle anything already sitting in the inbox at startup."""
    if not config.WATCH_DIR.exists():
        return
    for path in sorted(config.WATCH_DIR.iterdir()):
        if path.is_file() and _is_candidate(path):
            if _wait_until_stable(path, timeout=5):
                processor.process_file(path)


def start(block: bool = True) -> Observer:
    """Start watching. If block=False, returns the Observer (for thread use)."""
    config.ensure_dirs()
    print(f"[watcher] watching {config.WATCH_DIR}")
    _process_existing()

    observer = Observer()
    observer.schedule(_Handler(), str(config.WATCH_DIR), recursive=False)
    observer.start()

    if not block:
        return observer

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()
    return observer
