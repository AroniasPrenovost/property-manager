"""Auto-import scans from a plugged-in scanner / SD card into the inbox.

A wand scanner saves to a microSD card; plugging it in (or inserting the card via
a reader) mounts it under /Volumes. This polls for a newly-mounted volume and
copies any new receipt images/PDFs into WATCH_DIR, where the folder watcher then
picks them up.

Safety:
  - If config.SCANNER_VOLUME is set, ONLY that volume is imported (whole volume).
  - Otherwise, only a volume that has a DCIM folder is imported, and only the
    DCIM folder is crawled — so a random data/backup drive is never vacuumed up.
  - Every imported file's content hash is remembered, so re-plugging the same
    card never re-imports. Originals are copied (not moved) — the card keeps them.
"""
import hashlib
import json
import shutil
import threading
import time
from pathlib import Path

from . import config, notify

VOLUMES = Path("/Volumes")
INDEX_PATH = config.DATA_DIR / "imported_index.json"

# Never treat these as a scanner.
IGNORE_VOLUMES = {
    "Macintosh HD", "Macintosh HD - Data", "Recovery", "Preboot", "VM", "Update",
    "com.apple.TimeMachine.localsnapshots",
}
# Don't crawl into these folders on a card.
IGNORE_DIRS = {".Spotlight-V100", ".Trashes", ".fseventsd", ".TemporaryItems",
               "System Volume Information"}
MAX_FILE_BYTES = 50 * 1024 * 1024

_lock = threading.RLock()


# ----------------------------------------------------------------------------
# imported-hash index (so the same scan is never imported twice)
# ----------------------------------------------------------------------------
def _load_index() -> set:
    if INDEX_PATH.exists():
        try:
            return set(json.loads(INDEX_PATH.read_text()))
        except Exception:
            return set()
    return set()


def _save_index(idx: set) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = INDEX_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(idx)))
    tmp.replace(INDEX_PATH)


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------
# crawling a volume
# ----------------------------------------------------------------------------
def _candidate_files(root: Path):
    for p in sorted(root.rglob("*")):
        try:
            if not p.is_file() or p.name.startswith("."):
                continue
            if any(part in IGNORE_DIRS for part in p.parts):
                continue
            if p.suffix.lower() not in config.SUPPORTED_EXTS:
                continue
            size = p.stat().st_size
            if size == 0 or size > MAX_FILE_BYTES:
                continue
            yield p
        except OSError:
            continue


def _scan_roots(volume: Path) -> list:
    """Folders on `volume` we're willing to import from."""
    if config.SCANNER_VOLUME:
        return [volume]
    dcim = volume / "DCIM"
    return [dcim] if dcim.is_dir() else []


def import_from_volume(volume: Path) -> int:
    """Copy any new scans from `volume` into the inbox. Returns count imported."""
    volume = Path(volume)
    roots = _scan_roots(volume)
    if not roots:
        print(f"[import] {volume.name}: no DCIM folder and SCANNER_VOLUME not set "
              f"— skipping (set SCANNER_VOLUME={volume.name} in .env to import it)")
        return 0

    config.ensure_dirs()
    copied = 0
    with _lock:
        idx = _load_index()
        for root in roots:
            for src in _candidate_files(root):
                try:
                    h = _file_hash(src)
                except OSError:
                    continue
                if h in idx:
                    continue
                dest = config.WATCH_DIR / f"{src.stem}_{h[:6]}{src.suffix.lower()}"
                tmp = config.WATCH_DIR / (dest.name + ".tmp")
                try:
                    shutil.copy2(src, tmp)
                    tmp.replace(dest)  # rename in place -> watcher sees a complete file
                except OSError as exc:
                    print(f"[import] failed copying {src}: {exc}")
                    tmp.unlink(missing_ok=True)
                    continue
                idx.add(h)
                copied += 1
        if copied:
            _save_index(idx)

    if copied:
        print(f"[import] {volume.name}: imported {copied} new scan(s)")
        notify.notify("Scanner connected",
                      f"Importing {copied} new receipt(s) from {volume.name}…")
    else:
        print(f"[import] {volume.name}: no new scans to import")
    return copied


# ----------------------------------------------------------------------------
# volume detection (poll /Volumes)
# ----------------------------------------------------------------------------
def _external_volumes() -> list:
    vols = []
    if not VOLUMES.exists():
        return vols
    for v in VOLUMES.iterdir():
        try:
            if v.is_symlink() or not v.is_dir():
                continue
            if v.name in IGNORE_VOLUMES:
                continue
            if config.SCANNER_VOLUME and v.name != config.SCANNER_VOLUME \
                    and str(v) != config.SCANNER_VOLUME:
                continue
            vols.append(v)
        except OSError:
            continue
    return vols


def _poll_loop():
    seen = set()
    while True:
        current = {str(v): v for v in _external_volumes()}
        for key, vol in current.items():
            if key in seen:
                continue
            time.sleep(2)  # let the mount settle / become readable
            try:
                import_from_volume(vol)
            except Exception as exc:  # noqa: BLE001
                print(f"[import] error on {vol}: {exc}")
        seen = set(current.keys())
        time.sleep(config.IMPORT_POLL_SECONDS)


def start(block: bool = False):
    config.ensure_dirs()
    where = config.SCANNER_VOLUME or "any volume with a DCIM folder"
    print(f"[import] auto-import active — source: {where}")
    t = threading.Thread(target=_poll_loop, daemon=True)
    t.start()
    if block:
        t.join()
    return t
