"""Reading + writing the local data.

Layout:
  data/properties.json                 -> registry: { "3445": {address, owner, notes}, ... }
  data/receipts/<property>/<year>.json -> list[receipt records]

A "record" is a plain dict (see processor.build_record for the shape).
Everything is plain JSON so it stays human-readable and easy to back up.
"""
import json
import threading
from datetime import datetime
from pathlib import Path

from . import config

# One lock guards all writes — the watcher (background thread) and the web UI
# (request threads) can both touch these files.
_LOCK = threading.RLock()


# ----------------------------------------------------------------------------
# Registry (property number -> address)
# ----------------------------------------------------------------------------
def load_registry() -> dict:
    if config.REGISTRY_PATH.exists():
        with open(config.REGISTRY_PATH) as f:
            return json.load(f)
    return {}


def save_registry(reg: dict) -> None:
    with _LOCK:
        config.REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(config.REGISTRY_PATH, reg)


def get_property(number: str) -> dict | None:
    if not number:
        return None
    return load_registry().get(str(number))


def ensure_property(number: str) -> dict:
    """Return the registry entry for `number`, creating a stub if it's new."""
    number = str(number)
    with _LOCK:
        reg = load_registry()
        if number not in reg:
            reg[number] = {"address": None, "owner": None, "notes": None}
            save_registry(reg)
        return reg[number]


def update_property(number: str, address=None, owner=None, notes=None) -> dict:
    number = str(number)
    with _LOCK:
        reg = load_registry()
        entry = reg.get(number, {"address": None, "owner": None, "notes": None})
        if address is not None:
            entry["address"] = address or None
        if owner is not None:
            entry["owner"] = owner or None
        if notes is not None:
            entry["notes"] = notes or None
        reg[number] = entry
        save_registry(reg)
        return entry


# ----------------------------------------------------------------------------
# Receipts
# ----------------------------------------------------------------------------
def _year_path(property_number: str, year) -> Path:
    return config.RECEIPTS_DIR / str(property_number) / f"{year}.json"


def load_year(property_number: str, year) -> list:
    p = _year_path(property_number, year)
    if p.exists():
        with open(p) as f:
            return json.load(f)
    return []


def _save_year(property_number: str, year, records: list) -> None:
    p = _year_path(property_number, year)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, records)


def add_receipt(record: dict) -> None:
    """Append a record to the right <property>/<year>.json file."""
    with _LOCK:
        prop = str(record["property_number"]) if record.get("property_number") else "_unknown"
        year = record["year"]
        records = load_year(prop, year)
        records.append(record)
        _save_year(prop, year, records)


def all_records(year=None) -> list:
    """Every record across all properties, optionally filtered to one year."""
    out = []
    if not config.RECEIPTS_DIR.exists():
        return out
    for prop_dir in sorted(config.RECEIPTS_DIR.iterdir()):
        if not prop_dir.is_dir():
            continue
        for year_file in sorted(prop_dir.glob("*.json")):
            if year is not None and year_file.stem != str(year):
                continue
            with open(year_file) as f:
                out.extend(json.load(f))
    return out


def available_years() -> list:
    years = set()
    if config.RECEIPTS_DIR.exists():
        for prop_dir in config.RECEIPTS_DIR.iterdir():
            if prop_dir.is_dir():
                for yf in prop_dir.glob("*.json"):
                    years.add(yf.stem)
    if not years:
        years.add(str(datetime.now().year))
    return sorted(years, reverse=True)


def find_receipt(receipt_id: str):
    """Return (record, property_number, year) for an id, or (None, None, None)."""
    for prop_dir in config.RECEIPTS_DIR.iterdir():
        if not prop_dir.is_dir():
            continue
        for year_file in prop_dir.glob("*.json"):
            with open(year_file) as f:
                records = json.load(f)
            for rec in records:
                if rec.get("id") == receipt_id:
                    return rec, prop_dir.name, year_file.stem
    return None, None, None


def update_receipt(receipt_id: str, fields: dict) -> dict | None:
    """Update a record in place. Handles the record moving files when the
    property number or year changes."""
    with _LOCK:
        rec, prop, year = find_receipt(receipt_id)
        if rec is None:
            return None

        old_prop, old_year = prop, year
        rec.update(fields)

        # Recompute attached address if property number changed.
        if "property_number" in fields:
            entry = get_property(rec["property_number"]) or {}
            rec["property_address"] = entry.get("address")
            rec["property_known"] = bool(entry.get("address"))

        new_prop = str(rec["property_number"]) if rec.get("property_number") else "_unknown"
        new_year = str(rec.get("year", old_year))
        rec["year"] = new_year

        if new_prop != old_prop or new_year != old_year:
            # remove from old file
            old_records = [r for r in load_year(old_prop, old_year) if r.get("id") != receipt_id]
            _save_year(old_prop, old_year, old_records)
            # add to new file
            add_receipt(rec)
        else:
            records = load_year(old_prop, old_year)
            for i, r in enumerate(records):
                if r.get("id") == receipt_id:
                    records[i] = rec
                    break
            _save_year(old_prop, old_year, records)
        return rec


def delete_receipt(receipt_id: str) -> bool:
    with _LOCK:
        rec, prop, year = find_receipt(receipt_id)
        if rec is None:
            return False
        records = [r for r in load_year(prop, year) if r.get("id") != receipt_id]
        _save_year(prop, year, records)
        return True


# ----------------------------------------------------------------------------
# Aggregations for the UI / export
# ----------------------------------------------------------------------------
def year_summary(year) -> dict:
    """Per-property, per-category totals for a year.

    Returns:
      { property_number: {
            "address": str|None,
            "categories": {category: total, ...},
            "total": float,
            "count": int,
            "needs_review": int,
        }, ... }
    """
    reg = load_registry()
    summary = {}
    for rec in all_records(year):
        prop = str(rec.get("property_number") or "_unknown")
        entry = summary.setdefault(prop, {
            "address": (reg.get(prop) or {}).get("address"),
            "categories": {c: 0.0 for c in config.CATEGORIES},
            "total": 0.0,
            "count": 0,
            "needs_review": 0,
        })
        amt = rec.get("amount") or 0.0
        cat = rec.get("category")
        if cat in entry["categories"]:
            entry["categories"][cat] += amt
        else:
            entry["categories"].setdefault("uncategorized", 0.0)
            entry["categories"]["uncategorized"] += amt
        entry["total"] += amt
        entry["count"] += 1
        if rec.get("needs_review"):
            entry["needs_review"] += 1
    # round
    for entry in summary.values():
        entry["categories"] = {k: round(v, 2) for k, v in entry["categories"].items()}
        entry["total"] = round(entry["total"], 2)
    return summary


def needs_review_records() -> list:
    return [r for r in all_records() if r.get("needs_review")]


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def _atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)
