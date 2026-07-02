#!/usr/bin/env python3
"""Manually import scans from a mounted card/scanner volume into the inbox.

Usage:
    python tools/import_card.py                 # import from all detected volumes
    python tools/import_card.py /Volumes/ISCAN  # import from a specific volume
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from propmgr import importer  # noqa: E402


def main(argv):
    if argv:
        total = sum(importer.import_from_volume(Path(a)) for a in argv)
    else:
        vols = importer._external_volumes()
        if not vols:
            print("No external volumes mounted. Plug in the scanner / card reader.")
            return 1
        print("Detected volumes:", ", ".join(v.name for v in vols))
        total = sum(importer.import_from_volume(v) for v in vols)
    print(f"Imported {total} new scan(s) into the inbox.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
