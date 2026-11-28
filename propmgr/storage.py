"""Reading + writing the local data.

Layout:
  data/properties.json                 -> registry: { "3445": {address, owner, notes}, ... }
  data/receipts/<property>/<year>.json -> list[receipt records]

A "record" is a plain dict (see processor.build_record for the shape).
Everything is plain JSON so it stays human-readable and easy to back up.
"""
import json
import re
import threading
from datetime import datetime
from pathlib import Path

from . import config

# One lock guards all writes — the watcher (background thread) and the web UI
# (request threads) can both touch these files.
_LOCK = threading.RLock()

_SAFE_SEG = re.compile(r"^[\w\-]+$")


def _safe_segment(value: str) -> str:
    """Raise ValueError if value contains path-traversal characters."""
    s = str(value)
    if not _SAFE_SEG.match(s):
        raise ValueError(f"Unsafe path segment: {s!r}")
    return s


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


PROPERTY_STATUSES = {
    "vacant":    "Vacant",
    "late_rent": "Late on Rent",
    "notice_14": "14 Day Notice",
    "eviction":  "Eviction in Progress",
}


def update_property(number: str, address=None, owner=None, notes=None, status=None) -> dict:
    number = str(number)
    with _LOCK:
        reg = load_registry()
        entry = reg.get(number, {"address": None, "owner": None, "notes": None, "status": None})
        if address is not None:
            entry["address"] = address or None
        if owner is not None:
            entry["owner"] = owner or None
        if notes is not None:
            entry["notes"] = notes or None
        if status is not None:
            entry["status"] = status or None
        reg[number] = entry
        save_registry(reg)
        return entry


def delete_property(number: str) -> bool:
    """Remove a property from the registry. Any receipts already filed under
    that number are left untouched on disk."""
    number = str(number)
    with _LOCK:
        reg = load_registry()
        if number in reg:
            del reg[number]
            save_registry(reg)
            return True
        return False


# ----------------------------------------------------------------------------
# Categories (user-editable; number -> {name, aliases}, plus a fallback)
# ----------------------------------------------------------------------------
def load_categories() -> dict:
    """Return {"categories": [{"name", "aliases": [...]}, ...], "fallback": str|None}.

    Seeds from config defaults when the file doesn't exist yet, and tolerates a
    bare list of names for hand-edited files.
    """
    if config.CATEGORIES_PATH.exists():
        with open(config.CATEGORIES_PATH) as f:
            data = json.load(f)
        if isinstance(data, list):  # a plain ["electrical", ...] file
            data = {"categories": [{"name": str(c), "aliases": []} for c in data],
                    "fallback": None}
    else:
        data = {"categories": [dict(c) for c in config.DEFAULT_CATEGORIES],
                "fallback": config.DEFAULT_FALLBACK_CATEGORY}
    # Normalize shape so callers can rely on the keys.
    cats = []
    for c in data.get("categories", []):
        if isinstance(c, str):
            c = {"name": c, "aliases": []}
        cats.append({"name": str(c.get("name", "")).strip(),
                     "aliases": [str(a).strip() for a in c.get("aliases", []) if str(a).strip()]})
    cats = [c for c in cats if c["name"]]
    return {"categories": cats, "fallback": data.get("fallback")}


def save_categories(data: dict) -> None:
    with _LOCK:
        config.CATEGORIES_PATH.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(config.CATEGORIES_PATH, data)


def category_names() -> list:
    """Ordered list of canonical category names (drives columns + the prompt)."""
    return [c["name"] for c in load_categories()["categories"]]


def category_synonyms() -> dict:
    """alias/name (lowercased) -> canonical name. Each name maps to itself."""
    syn = {}
    for c in load_categories()["categories"]:
        syn[c["name"].lower()] = c["name"]
        for a in c["aliases"]:
            syn[a.lower()] = c["name"]
    return syn


def category_fallback() -> str | None:
    return load_categories().get("fallback")


def add_or_update_category(name: str, aliases=None) -> dict:
    """Add a category, or replace its aliases if the name already exists."""
    name = str(name).strip()
    aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
    with _LOCK:
        data = load_categories()
        for c in data["categories"]:
            if c["name"].lower() == name.lower():
                c["aliases"] = aliases
                break
        else:
            data["categories"].append({"name": name, "aliases": aliases})
        save_categories(data)
        return data


def delete_category(name: str) -> bool:
    name = str(name)
    with _LOCK:
        data = load_categories()
        kept = [c for c in data["categories"] if c["name"].lower() != name.lower()]
        if len(kept) == len(data["categories"]):
            return False
        data["categories"] = kept
        if (data.get("fallback") or "").lower() == name.lower():
            data["fallback"] = None
        save_categories(data)
        return True


def set_category_fallback(name) -> None:
    name = str(name).strip() if name else ""
    with _LOCK:
        data = load_categories()
        # Store the canonical name, matched case-insensitively; blank clears it.
        data["fallback"] = next(
            (c["name"] for c in data["categories"] if c["name"].lower() == name.lower()),
            None) if name else None
        save_categories(data)


# ----------------------------------------------------------------------------
# Receipts
# ----------------------------------------------------------------------------
def _year_path(property_number: str, year) -> Path:
    return config.RECEIPTS_DIR / _safe_segment(property_number) / f"{_safe_segment(str(year))}.json"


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
    if not config.RECEIPTS_DIR.exists():
        return None, None, None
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
# Rent payments  (data/rent/<property>/<year>.json  keyed by "YYYY-MM")
# ----------------------------------------------------------------------------
def _rent_path(property_number: str, year) -> Path:
    return config.RENT_DIR / _safe_segment(property_number) / f"{_safe_segment(str(year))}.json"


def load_rent_year(property_number: str, year) -> dict:
    p = _rent_path(property_number, year)
    if p.exists():
        with open(p) as f:
            return json.load(f)
    return {}


def _save_rent_year(property_number: str, year, data: dict) -> None:
    p = _rent_path(property_number, year)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, data)


def upsert_rent(property_number: str, year, month: str, record: dict) -> None:
    with _LOCK:
        data = load_rent_year(property_number, year)
        data[month] = record
        _save_rent_year(property_number, year, data)


def all_rent_records() -> list:
    """Flat list of all rent records across all properties and years."""
    out = []
    if not config.RENT_DIR.exists():
        return out
    for prop_dir in sorted(config.RENT_DIR.iterdir()):
        if not prop_dir.is_dir():
            continue
        prop = prop_dir.name
        for year_file in sorted(prop_dir.glob("*.json")):
            year = year_file.stem
            with open(year_file) as f:
                data = json.load(f)
            for month, rec in sorted(data.items()):
                out.append({"property_number": prop, "year": year, "month": month, **rec})
    return out


def delete_rent(property_number: str, year, month: str) -> bool:
    with _LOCK:
        data = load_rent_year(property_number, year)
        if month in data:
            del data[month]
            _save_rent_year(property_number, year, data)
            return True
        return False


# ----------------------------------------------------------------------------
# Aggregations for the UI / export
# ----------------------------------------------------------------------------
def to_cents(amount) -> int:
    """A dollar amount (or None) as whole cents — the exact unit for summing money.

    All money is added up in integer cents so totals are exact to the penny;
    binary floats can't represent e.g. 0.10 exactly, so summing them directly
    would drift. Amounts are stored 2-decimal, so amount*100 rounds cleanly.
    """
    return round((amount or 0.0) * 100)


def sum_amounts(amounts) -> float:
    """Sum dollar amounts exactly (via integer cents) and return dollars."""
    return sum(to_cents(a) for a in amounts) / 100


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
    cats = category_names()
    summary = {}
    for rec in all_records(year):
        prop = str(rec.get("property_number") or "_unknown")
        # Accumulate in integer cents to stay exact to the penny.
        entry = summary.setdefault(prop, {
            "address": (reg.get(prop) or {}).get("address"),
            "categories": {c: 0 for c in cats},
            "total": 0,
            "count": 0,
            "needs_review": 0,
        })
        cents = to_cents(rec.get("amount"))
        cat = rec.get("category")
        if cat in entry["categories"]:
            entry["categories"][cat] += cents
        else:
            entry["categories"].setdefault("uncategorized", 0)
            entry["categories"]["uncategorized"] += cents
        entry["total"] += cents
        entry["count"] += 1
        if rec.get("needs_review"):
            entry["needs_review"] += 1
    # Convert cents -> dollars once, at the end.
    for entry in summary.values():
        entry["categories"] = {k: v / 100 for k, v in entry["categories"].items()}
        entry["total"] = entry["total"] / 100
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
