#!/usr/bin/env python3
"""Manually process one or more receipt files (for testing / reprocessing).

Usage:
    python tools/process.py path/to/receipt.jpg [more.pdf ...]
"""
import sys
from pathlib import Path

# allow running from anywhere
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from propmgr import processor  # noqa: E402


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    for arg in argv:
        rec = processor.process_file(arg)
        if rec:
            print(f"  -> id={rec['id']} property={rec['property_number']} "
                  f"amount={rec['amount']} needs_review={rec['needs_review']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
