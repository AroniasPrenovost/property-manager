#!/usr/bin/env python3
"""One-time migration: import existing JSON data files into PostgreSQL.

Usage:
    DATABASE_URL=postgres://... python scripts/migrate_json_to_pg.py

Run this once against a fresh (empty) database to import any data you
collected while the app was running on flat files.  Safe to run again —
it uses ON CONFLICT DO NOTHING so it won't duplicate rows.
"""
import json
import os
import sys
from pathlib import Path

# Allow running from project root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

import psycopg2
import psycopg2.extras

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    sys.exit("ERROR: DATABASE_URL is not set.")

BASE = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE / "data")))
RECEIPTS_DIR = DATA_DIR / "receipts"
RENT_DIR = DATA_DIR / "rent"
REGISTRY_PATH = DATA_DIR / "properties.json"
CATEGORIES_PATH = DATA_DIR / "categories.json"

conn = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
conn.autocommit = False
cur = conn.cursor()

# ---- Schema (idempotent) ------------------------------------------------
cur.execute("""
CREATE TABLE IF NOT EXISTS properties (
    number  TEXT PRIMARY KEY,
    address TEXT,
    owner   TEXT,
    notes   TEXT,
    status  TEXT
);
CREATE TABLE IF NOT EXISTS categories (
    name        TEXT PRIMARY KEY,
    aliases     JSONB    NOT NULL DEFAULT '[]',
    is_fallback BOOLEAN  NOT NULL DEFAULT FALSE,
    position    INTEGER  NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS receipts (
    id               TEXT PRIMARY KEY,
    property_number  TEXT,
    property_address TEXT,
    property_known   BOOLEAN,
    year             TEXT,
    category         TEXT,
    amount           NUMERIC(12,2),
    amount_basis     TEXT,
    is_item_circled  BOOLEAN,
    vendor           TEXT,
    receipt_date     TEXT,
    confidence       NUMERIC,
    notes            TEXT,
    needs_review     BOOLEAN NOT NULL DEFAULT FALSE,
    review_reasons   JSONB   NOT NULL DEFAULT '[]',
    agreement        NUMERIC,
    runs             JSONB,
    source_image     TEXT,
    preview_image    TEXT,
    source_filename  TEXT,
    source_hash      TEXT,
    model            TEXT,
    scanned_at       TEXT,
    edited           BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS rent_payments (
    property_number TEXT    NOT NULL,
    year            TEXT    NOT NULL,
    month           TEXT    NOT NULL,
    amount          NUMERIC(12,2),
    date_received   TEXT,
    format          TEXT,
    late            BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (property_number, year, month)
);
""")


# ---- Properties ---------------------------------------------------------
props_migrated = 0
if REGISTRY_PATH.exists():
    with open(REGISTRY_PATH) as f:
        reg = json.load(f)
    for num, entry in reg.items():
        cur.execute(
            """
            INSERT INTO properties (number, address, owner, notes, status)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (number) DO NOTHING
            """,
            (num, entry.get("address"), entry.get("owner"),
             entry.get("notes"), entry.get("status")),
        )
        props_migrated += cur.rowcount
print(f"Properties: {props_migrated} imported")


# ---- Categories ---------------------------------------------------------
cats_migrated = 0
if CATEGORIES_PATH.exists():
    with open(CATEGORIES_PATH) as f:
        raw = json.load(f)
    if isinstance(raw, list):
        cats = [{"name": str(c), "aliases": []} for c in raw]
        fallback = None
    else:
        cats = raw.get("categories", [])
        fallback = (raw.get("fallback") or "").lower().strip()
    for i, c in enumerate(cats):
        name = str(c.get("name", "")).strip()
        if not name:
            continue
        aliases = [str(a).strip() for a in c.get("aliases", []) if str(a).strip()]
        is_fb = bool(fallback and name.lower() == fallback)
        cur.execute(
            """
            INSERT INTO categories (name, aliases, is_fallback, position)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (name) DO NOTHING
            """,
            (name, psycopg2.extras.Json(aliases), is_fb, i),
        )
        cats_migrated += cur.rowcount
print(f"Categories: {cats_migrated} imported")


# ---- Receipts -----------------------------------------------------------
_COLS = (
    "id", "property_number", "property_address", "property_known",
    "year", "category", "amount", "amount_basis", "is_item_circled",
    "vendor", "receipt_date", "confidence", "notes", "needs_review",
    "review_reasons", "agreement", "runs", "source_image", "preview_image",
    "source_filename", "source_hash", "model", "scanned_at", "edited",
)
_JSON_COLS = {"review_reasons", "runs"}

receipts_migrated = 0
if RECEIPTS_DIR.exists():
    for prop_dir in sorted(RECEIPTS_DIR.iterdir()):
        if not prop_dir.is_dir():
            continue
        for year_file in sorted(prop_dir.glob("*.json")):
            with open(year_file) as f:
                records = json.load(f)
            for rec in records:
                cur.execute(
                    f"""
                    INSERT INTO receipts ({', '.join(_COLS)})
                    VALUES ({', '.join(['%s'] * len(_COLS))})
                    ON CONFLICT (id) DO NOTHING
                    """,
                    tuple(
                        psycopg2.extras.Json(rec.get(c)) if c in _JSON_COLS else rec.get(c)
                        for c in _COLS
                    ),
                )
                receipts_migrated += cur.rowcount
print(f"Receipts:   {receipts_migrated} imported")


# ---- Rent payments ------------------------------------------------------
rent_migrated = 0
if RENT_DIR.exists():
    for prop_dir in sorted(RENT_DIR.iterdir()):
        if not prop_dir.is_dir():
            continue
        prop = prop_dir.name
        for year_file in sorted(prop_dir.glob("*.json")):
            year = year_file.stem
            with open(year_file) as f:
                data = json.load(f)
            for month, rec in data.items():
                cur.execute(
                    """
                    INSERT INTO rent_payments
                        (property_number, year, month, amount, date_received, format, late)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (property_number, year, month) DO NOTHING
                    """,
                    (
                        prop, year, month,
                        rec.get("amount"),
                        rec.get("date_received"),
                        rec.get("format"),
                        bool(rec.get("late", False)),
                    ),
                )
                rent_migrated += cur.rowcount
print(f"Rent rows:  {rent_migrated} imported")


conn.commit()
cur.close()
conn.close()
print("Done.")
