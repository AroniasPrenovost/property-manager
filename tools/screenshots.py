#!/usr/bin/env python3
"""Capture UI screenshots for the README using Selenium + system Chrome.

Seeds a temp data directory, starts Flask on port 5099 (subprocess so config
loads fresh with the right DATA_DIR), captures pages, and writes PNGs to
docs/screenshots/.

Usage:
    ./venv/bin/python tools/screenshots.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "docs" / "screenshots"
PORT = 5099


def seed(data_dir: Path) -> None:
    reg = {
        "3445": {"address": "3445 Scenic Drive SE, Auburn WA 98198",
                 "owner": None, "notes": None, "status": "late_rent"},
        "1220": {"address": "1220 North Steele, Tacoma WA 98406",
                 "owner": None, "notes": None, "status": None},
        "1127": {"address": "1127 North Oakes St, Tacoma WA 98406",
                 "owner": None, "notes": None, "status": "vacant"},
    }
    (data_dir / "properties.json").write_text(json.dumps(reg, indent=2))

    cats = {
        "categories": [
            {"name": "electrical", "aliases": ["electric"]},
            {"name": "plumbing",   "aliases": ["plumber"]},
            {"name": "appliance",  "aliases": []},
            {"name": "labor",      "aliases": []},
            {"name": "general",    "aliases": ["misc"]},
        ],
        "fallback": "general",
    }
    (data_dir / "categories.json").write_text(json.dumps(cats, indent=2))

    def rec(id_, prop, date, vendor, cat, amount, review=False, reasons=None):
        return {
            "id": id_, "property_number": prop, "year": date[:4],
            "receipt_date": date, "vendor": vendor, "category": cat,
            "amount": amount, "needs_review": review,
            "review_reasons": reasons or [], "edited": False,
            "amount_basis": "receipt_total",
            "scanned_at": date + "T09:00:00",
            "source_filename": f"{id_}.jpg",
            "source_image": None, "preview_image": None,
            "property_address": reg[prop]["address"], "property_known": True,
        }

    receipts_dir = data_dir / "receipts"
    p3445 = receipts_dir / "3445"
    p3445.mkdir(parents=True, exist_ok=True)
    (p3445 / "2026.json").write_text(json.dumps([
        rec("r001", "3445", "2026-01-15", "Home Depot",    "electrical", 142.50),
        rec("r002", "3445", "2026-02-10", "Roto-Rooter",   "plumbing",   310.00),
        rec("r003", "3445", "2026-03-05", "Lowe's",        "general",     87.25,
            review=True, reasons=["property number unclear"]),
        rec("r004", "3445", "2026-04-18", "ABC Electric",  "electrical", 215.00),
        rec("r005", "3445", "2026-05-02", "City Plumbing", "plumbing",   195.75),
    ], indent=2))

    p1220 = receipts_dir / "1220"
    p1220.mkdir(parents=True, exist_ok=True)
    (p1220 / "2026.json").write_text(json.dumps([
        rec("r006", "1220", "2026-01-20", "GE Appliances", "appliance", 549.00),
        rec("r007", "1220", "2026-03-14", "Home Depot",    "general",    43.80),
    ], indent=2))

    p1127 = receipts_dir / "1127"
    p1127.mkdir(parents=True, exist_ok=True)
    (p1127 / "2026.json").write_text(json.dumps([
        rec("r008", "1127", "2026-02-28", "Local Roofer", "labor", 1200.00),
    ], indent=2))

    rent_dir = data_dir / "rent" / "3445"
    rent_dir.mkdir(parents=True, exist_ok=True)
    (rent_dir / "2026.json").write_text(json.dumps({
        "2026-01": {"amount": 1250.00, "date_received": "2026-01-03", "format": "check", "late": False},
        "2026-02": {"amount": 1250.00, "date_received": "2026-02-14", "format": "check", "late": True},
        "2026-03": {"amount": 1250.00, "date_received": "2026-03-02", "format": "bank",  "late": False},
        "2026-04": {"amount": 1250.00, "date_received": "2026-04-01", "format": "check", "late": False},
        "2026-05": {"amount": 1250.00, "date_received": "2026-05-05", "format": "cash",  "late": False},
    }, indent=2))

    rent_dir2 = data_dir / "rent" / "1220"
    rent_dir2.mkdir(parents=True, exist_ok=True)
    (rent_dir2 / "2026.json").write_text(json.dumps({
        "2026-01": {"amount": 950.00, "date_received": "2026-01-05", "format": "check", "late": False},
        "2026-02": {"amount": 950.00, "date_received": "2026-02-07", "format": "check", "late": False},
        "2026-03": {"amount": 950.00, "date_received": "2026-03-10", "format": "bank",  "late": False},
    }, indent=2))


def wait_for_server(timeout=20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1)
            return True
        except Exception:
            time.sleep(0.3)
    return False


def capture(driver, url, filename):
    driver.get(url)
    time.sleep(0.6)
    out = OUT_DIR / filename
    # Expand full page height
    total_h = driver.execute_script("return document.body.scrollHeight")
    driver.set_window_size(1280, max(900, total_h + 60))
    time.sleep(0.2)
    driver.save_screenshot(str(out))
    print(f"  {filename}  ({out.stat().st_size // 1024} KB)")


def main() -> None:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from webdriver_manager.chrome import ChromeDriverManager

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        images_dir = Path(tmp) / "images"
        (images_dir / "processed").mkdir(parents=True)
        (images_dir / "failed").mkdir()
        (images_dir / "duplicates").mkdir()
        data_dir.mkdir()
        seed(data_dir)

        env = {
            **os.environ,
            "DATA_DIR":       str(data_dir),
            "IMAGES_DIR":     str(images_dir),
            "WEB_PORT":       str(PORT),
            "WEB_HOST":       "127.0.0.1",
            "OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY", "sk-placeholder"),
        }

        proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "run_web.py")],
            env=env, cwd=str(BASE_DIR),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )

        try:
            print("Waiting for server...", end=" ", flush=True)
            if not wait_for_server():
                err = proc.stderr.read().decode()
                print(f"\nERROR: server did not start.\n{err}")
                sys.exit(1)
            print("up.")

            opts = Options()
            opts.add_argument("--headless=new")
            opts.add_argument("--no-sandbox")
            opts.add_argument("--disable-dev-shm-usage")
            opts.add_argument("--disable-gpu")
            opts.add_argument("--window-size=1280,900")
            opts.binary_location = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

            service = Service(ChromeDriverManager().install())
            driver = webdriver.Chrome(service=service, options=opts)

            try:
                base = f"http://127.0.0.1:{PORT}"
                pages = [
                    ("/?year=2026",               "dashboard.png"),
                    ("/properties",               "properties.png"),
                    ("/property/3445?year=2026",  "property-detail.png"),
                    ("/categories",               "categories.png"),
                    ("/review",                   "review.png"),
                ]
                for path, fname in pages:
                    capture(driver, base + path, fname)
            finally:
                driver.quit()

        finally:
            proc.terminate()
            proc.wait()

    print(f"\nDone — {len(pages)} screenshots in {OUT_DIR}")


if __name__ == "__main__":
    main()
