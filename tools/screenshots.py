#!/usr/bin/env python3
"""Capture UI screenshots for the README using Selenium + system Chrome.

Seeds the PostgreSQL database with demo data, starts Flask on port 5099,
captures pages, and writes PNGs to docs/screenshots/.

Usage:
    ./venv/bin/python tools/screenshots.py

Requires DATABASE_URL in the environment (or in .env).
WARNING: This truncates all database tables and replaces them with demo data.
         Run against a dev database only.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "docs" / "screenshots"
PORT = 5099

sys.path.insert(0, str(BASE_DIR))


def seed() -> None:
    """Truncate all tables and insert clean demo data into PostgreSQL."""
    import uuid
    from propmgr import db

    today = datetime.now()
    curr_year = today.strftime("%Y")
    curr_month = today.strftime("%Y-%m")
    prev_dt = today.replace(day=1) - timedelta(days=1)
    prev_year = prev_dt.strftime("%Y")
    prev_month = prev_dt.strftime("%Y-%m")

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for table in ("receipts", "rent_payments", "rent_history",
                          "tenants", "mortgages", "audit_log", "categories", "properties"):
                cur.execute(f"TRUNCATE TABLE {table} CASCADE")

            # Properties
            cur.execute("""
                INSERT INTO properties (number, address, city, state, zip, status)
                VALUES
                ('3445', '3445 Scenic Drive SE', 'Auburn', 'WA', '98198', 'late_rent'),
                ('1220', '1220 North Steele',    'Tacoma', 'WA', '98406', 'rented'),
                ('1127', '1127 North Oakes St',  'Tacoma', 'WA', '98406', 'vacant')
            """)

            # Categories
            cats = [
                ("electrical", ["electric", "elec"],      False, 0),
                ("plumbing",   ["plumb", "plumber"],       False, 1),
                ("appliance",  ["appliances"],             False, 2),
                ("labor",      ["labour"],                 False, 3),
                ("general",    ["misc", "other"],          True,  4),
            ]
            for name, aliases, is_fb, pos in cats:
                cur.execute(
                    "INSERT INTO categories (name, aliases, is_fallback, position) VALUES (%s, %s, %s, %s)",
                    (name, json.dumps(aliases), is_fb, pos),
                )

            # Receipts
            def rec(prop, dt, vendor, cat, amt, review=False):
                rid = str(uuid.uuid4())
                cur.execute("""
                    INSERT INTO receipts (id, property_number, year, receipt_date,
                        vendor, category, amount, needs_review, review_reasons,
                        edited, amount_basis, scanned_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '[]', FALSE, 'receipt_total', %s)
                """, (rid, prop, dt[:4], dt, vendor, cat, amt, review, dt + "T09:00:00"))

            rec("3445", "2026-01-15", "Home Depot",    "electrical", 142.50)
            rec("3445", "2026-02-10", "Roto-Rooter",   "plumbing",   310.00)
            rec("3445", "2026-03-05", "Lowe's",        "general",     87.25, review=True)
            rec("3445", "2026-04-18", "ABC Electric",  "electrical", 215.00)
            rec("3445", "2026-05-02", "City Plumbing", "plumbing",   195.75)
            rec("1220", "2026-01-20", "GE Appliances", "appliance",  549.00)
            rec("1220", "2026-03-14", "Home Depot",    "general",     43.80)
            rec("1127", "2026-02-28", "Local Roofer",  "labor",     1200.00)

            # Rent rate history (3445 and 1220 have rates; 1127 is vacant)
            cur.execute("""
                INSERT INTO rent_history (id, property_number, monthly_amount, effective_date)
                VALUES (%s, '3445', 1250.00, '2024-01-01'),
                       (%s, '1220',  950.00, '2024-01-01')
            """, (str(uuid.uuid4()), str(uuid.uuid4())))

            # Rent payments:
            #   1220 — paid current month on time  → "Paid" badge
            #   3445 — paid last month (missed current) → "Overdue" badge (day > 5)
            cur.execute("""
                INSERT INTO rent_payments
                    (property_number, year, month, amount, date_received, format, late)
                VALUES
                ('1220', %s, %s, 950.00,  %s, 'check', FALSE),
                ('3445', %s, %s, 1250.00, %s, 'check', TRUE)
            """, (
                curr_year, curr_month, curr_month + "-02",
                prev_year, prev_month, prev_month + "-09",
            ))

            # Mortgage for 3445
            cur.execute("""
                INSERT INTO mortgages
                    (id, property_number, lender, loan_type, original_amount,
                     interest_rate, loan_term_years, monthly_payment, origination_date)
                VALUES (%s, '3445', 'First National Bank', 'conventional',
                        285000, 6.75, 30, 1849.56, '2019-06-01')
            """, (str(uuid.uuid4()),))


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

    print("Seeding database...", end=" ", flush=True)
    seed()
    print("done.")

    env = {
        **os.environ,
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
                ("/property/3445?year=2026",  "property-detail.png"),
                ("/receipts",                 "receipts.png"),
                ("/audit",                    "audit.png"),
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
