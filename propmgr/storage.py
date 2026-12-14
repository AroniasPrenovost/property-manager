"""Reading + writing application data via PostgreSQL.

Public API is unchanged from the previous JSON-file implementation so no
other module needs to be touched.
"""
import calendar
import json
import sys
import uuid
from datetime import date, datetime, timedelta

import psycopg2.extras

from . import config, db


def _geocode(address, city, state, zip_code) -> tuple:
    """Return (lat, lng) by querying Nominatim, or (None, None) on failure."""
    import urllib.request, urllib.parse
    parts = " ".join(p for p in [address, city, state, zip_code] if p)
    if not parts:
        return None, None
    params = urllib.parse.urlencode({"q": parts, "format": "json", "limit": 1})
    req = urllib.request.Request(
        f"https://nominatim.openstreetmap.org/search?{params}",
        headers={"User-Agent": "PropertyManager/1.0 (private)"},
    )
    try:
        import urllib.error
        with urllib.request.urlopen(req, timeout=4) as r:
            results = json.loads(r.read())
            if results:
                return float(results[0]["lat"]), float(results[0]["lon"])
    except Exception:
        pass
    return None, None

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _row(r) -> dict:
    """Convert a RealDictRow (or None) to a plain dict."""
    return dict(r) if r else None


def _json(value):
    """Wrap a Python value for a JSONB column."""
    return psycopg2.extras.Json(value)


# ---------------------------------------------------------------------------
# Registry (property number -> address / owner / notes / status)
# ---------------------------------------------------------------------------

PROPERTY_STATUSES = {
    "rented":         "Rented",
    "owner_occupied": "Owner-Occupied",
    "vacant":         "Vacant",
    "late_rent":      "Late on Rent",
    "notice_14":      "14 Day Notice",
    "eviction":       "Eviction in Progress",
}


def format_address(entry: dict) -> str:
    """Compose a single display string from split address fields."""
    parts = [entry.get("address") or ""]
    city_state_zip = " ".join(filter(None, [
        entry.get("city"),
        entry.get("state"),
        entry.get("zip"),
    ]))
    if city_state_zip:
        parts.append(city_state_zip)
    return ", ".join(p for p in parts if p)


def load_registry() -> dict:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.number, p.address, p.city, p.state, p.zip,
                       p.owner, p.notes, p.status, p.shell_id,
                       p.lat, p.lng, p.lease_end,
                       p.annual_property_tax, p.monthly_hoa, p.parcel_number,
                       s.name AS shell_name
                FROM properties p
                LEFT JOIN shells s ON s.id = p.shell_id
                """
            )
            return {
                r["number"]: {
                    "address":             r["address"],
                    "city":                r["city"],
                    "state":               r["state"],
                    "zip":                 r["zip"],
                    "owner":               r["owner"],
                    "notes":               r["notes"],
                    "status":              r["status"],
                    "shell_id":            r["shell_id"],
                    "shell_name":          r["shell_name"],
                    "lat":                 float(r["lat"]) if r["lat"] is not None else None,
                    "lng":                 float(r["lng"]) if r["lng"] is not None else None,
                    "lease_end":           r["lease_end"],
                    "annual_property_tax": float(r["annual_property_tax"]) if r["annual_property_tax"] is not None else None,
                    "monthly_hoa":         float(r["monthly_hoa"]) if r["monthly_hoa"] is not None else None,
                    "parcel_number":       r["parcel_number"],
                }
                for r in cur.fetchall()
            }


def save_registry(reg: dict) -> None:
    """Sync the entire registry dict to the DB (upsert all, delete removed)."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for num, entry in reg.items():
                cur.execute(
                    """
                    INSERT INTO properties (number, address, city, state, zip, owner, notes, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (number) DO UPDATE SET
                        address = EXCLUDED.address,
                        city    = EXCLUDED.city,
                        state   = EXCLUDED.state,
                        zip     = EXCLUDED.zip,
                        owner   = EXCLUDED.owner,
                        notes   = EXCLUDED.notes,
                        status  = EXCLUDED.status
                    """,
                    (num, entry.get("address"), entry.get("city"),
                     entry.get("state"), entry.get("zip"),
                     entry.get("owner"), entry.get("notes"), entry.get("status")),
                )
            if reg:
                cur.execute(
                    "DELETE FROM properties WHERE number <> ALL(%s)",
                    (list(reg.keys()),),
                )
            else:
                cur.execute("DELETE FROM properties")


_PROP_COLS = "address, city, county, state, zip, owner, notes, status, security_deposit, lease_start, lease_end, lease_type, shell_id, lat, lng, annual_property_tax, monthly_hoa, parcel_number, assessed_land_value, assessed_improvement_value, assessed_taxable_value, land_acres, assessor_changed_at, listing_url, qr_code"


def get_property(number: str) -> dict | None:
    if not number:
        return None
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_PROP_COLS} FROM properties WHERE number = %s",
                (str(number),),
            )
            return _row(cur.fetchone())


def ensure_property(number: str) -> dict:
    """Return the registry entry for `number`, creating a stub if it's new."""
    number = str(number)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO properties (number, address, city, state, zip, owner, notes, status)
                VALUES (%s, NULL, NULL, NULL, NULL, NULL, NULL, NULL)
                ON CONFLICT (number) DO NOTHING
                """,
                (number,),
            )
            cur.execute(
                f"SELECT {_PROP_COLS} FROM properties WHERE number = %s",
                (number,),
            )
            return _row(cur.fetchone())


def update_property(number: str, address=None, city=None, county=None, state=None, zip=None,
                    owner=None, notes=None, status=None,
                    security_deposit=None, lease_start=None, lease_end=None,
                    lease_type=None, shell_id=None,
                    lat=None, lng=None,
                    annual_property_tax=None, monthly_hoa=None,
                    parcel_number=None,
                    assessed_land_value=None, assessed_improvement_value=None,
                    assessed_taxable_value=None, land_acres=None,
                    assessor_changed_at=None) -> dict:
    number = str(number)
    address_changed = any(v is not None for v in [address, city, state, zip])
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO properties (number, address, city, state, zip, owner, notes, status)
                VALUES (%s, NULL, NULL, NULL, NULL, NULL, NULL, NULL)
                ON CONFLICT (number) DO NOTHING
                """,
                (number,),
            )
            for col, val in [("address", address), ("city", city), ("county", county),
                              ("state", state), ("zip", zip), ("owner", owner),
                              ("notes", notes), ("status", status),
                              ("lease_start", lease_start), ("lease_end", lease_end),
                              ("lease_type", lease_type), ("shell_id", shell_id)]:
                if val is not None:
                    cur.execute(
                        f"UPDATE properties SET {col} = %s WHERE number = %s",
                        (val or None, number),
                    )
            # Numeric / text columns
            for col, val in [("security_deposit", security_deposit),
                              ("annual_property_tax", annual_property_tax),
                              ("monthly_hoa", monthly_hoa),
                              ("parcel_number", parcel_number),
                              ("assessed_land_value", assessed_land_value),
                              ("assessed_improvement_value", assessed_improvement_value),
                              ("assessed_taxable_value", assessed_taxable_value),
                              ("land_acres", land_acres),
                              ("assessor_changed_at", assessor_changed_at)]:
                if val is not None:
                    cur.execute(
                        f"UPDATE properties SET {col} = %s WHERE number = %s",
                        (val, number),
                    )
            if lat is not None and lng is not None:
                cur.execute(
                    "UPDATE properties SET lat = %s, lng = %s WHERE number = %s",
                    (lat, lng, number),
                )
            cur.execute(
                f"SELECT {_PROP_COLS} FROM properties WHERE number = %s",
                (number,),
            )
            row = _row(cur.fetchone())

    # Geocode after commit if address fields changed and no manual coords given
    if address_changed and lat is None:
        entry = row or {}
        g_lat, g_lng = _geocode(
            entry.get("address"), entry.get("city"),
            entry.get("state"), entry.get("zip"),
        )
        if g_lat is not None:
            with db.get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE properties SET lat = %s, lng = %s WHERE number = %s",
                        (g_lat, g_lng, number),
                    )
            row["lat"] = g_lat
            row["lng"] = g_lng

    return row


def delete_property(number: str) -> bool:
    number = str(number)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM properties WHERE number = %s", (number,))
            return cur.rowcount > 0


def save_qr_code(number: str, listing_url: str, qr_b64: str) -> None:
    number = str(number)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE properties SET listing_url = %s, qr_code = %s WHERE number = %s",
                (listing_url, qr_b64, number),
            )


def delete_qr_code(number: str) -> None:
    number = str(number)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE properties SET listing_url = NULL, qr_code = NULL WHERE number = %s",
                (number,),
            )


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

def load_categories() -> dict:
    """Return {"categories": [{name, aliases}, ...], "fallback": str|None}."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name, aliases, is_fallback FROM categories ORDER BY position"
            )
            rows = cur.fetchall()

    if not rows:
        # Seed defaults on first run
        data = {
            "categories": [dict(c) for c in config.DEFAULT_CATEGORIES],
            "fallback": config.DEFAULT_FALLBACK_CATEGORY,
        }
        save_categories(data)
        return data

    cats = [{"name": r["name"], "aliases": r["aliases"]} for r in rows]
    fallback = next((r["name"] for r in rows if r["is_fallback"]), None)
    return {"categories": cats, "fallback": fallback}


def save_categories(data: dict) -> None:
    cats = data.get("categories", [])
    fallback = (data.get("fallback") or "").lower().strip()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM categories")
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
                    """,
                    (name, _json(aliases), is_fb, i),
                )


def category_names() -> list:
    return [c["name"] for c in load_categories()["categories"]]


def category_synonyms() -> dict:
    syn = {}
    for c in load_categories()["categories"]:
        syn[c["name"].lower()] = c["name"]
        for a in c["aliases"]:
            syn[a.lower()] = c["name"]
    return syn


def category_fallback() -> str | None:
    return load_categories().get("fallback")


def add_or_update_category(name: str, aliases=None) -> dict:
    name = str(name).strip()
    aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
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
    data = load_categories()
    data["fallback"] = next(
        (c["name"] for c in data["categories"] if c["name"].lower() == name.lower()),
        None,
    ) if name else None
    save_categories(data)


# ---------------------------------------------------------------------------
# Receipts
# ---------------------------------------------------------------------------

_RECEIPT_COLS = (
    "id", "property_number", "property_address", "property_known",
    "year", "category", "amount", "amount_basis", "is_item_circled",
    "vendor", "receipt_date", "confidence", "notes", "needs_review",
    "review_reasons", "agreement", "runs", "source_image", "preview_image",
    "source_filename", "source_hash", "model", "scanned_at", "edited",
    "item_id",
)


def _insert_receipt(rec: dict) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO receipts ({', '.join(_RECEIPT_COLS)})
                VALUES ({', '.join(['%s'] * len(_RECEIPT_COLS))})
                ON CONFLICT (id) DO UPDATE SET
                    {', '.join(f'{c} = EXCLUDED.{c}' for c in _RECEIPT_COLS if c != 'id')}
                """,
                tuple(
                    _json(rec.get(c)) if c in ("review_reasons", "runs") else rec.get(c)
                    for c in _RECEIPT_COLS
                ),
            )


def add_receipt(record: dict) -> None:
    _insert_receipt(record)


def load_year(property_number: str, year) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM receipts WHERE property_number = %s AND year = %s",
                (str(property_number), str(year)),
            )
            return [dict(r) for r in cur.fetchall()]


def count_receipts_year(property_number: str, year) -> int:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS count FROM receipts WHERE property_number = %s AND year = %s",
                (str(property_number), str(year)),
            )
            return cur.fetchone()["count"]


def all_records(year=None) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if year is not None:
                cur.execute(
                    "SELECT * FROM receipts WHERE year = %s ORDER BY scanned_at",
                    (str(year),),
                )
            else:
                cur.execute("SELECT * FROM receipts ORDER BY scanned_at")
            return [dict(r) for r in cur.fetchall()]


def available_years() -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT year FROM receipts ORDER BY year DESC"
            )
            years = [r["year"] for r in cur.fetchall()]
    if not years:
        years = [str(datetime.now().year)]
    return years


def find_receipt(receipt_id: str):
    """Return (record, property_number, year) or (None, None, None)."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM receipts WHERE id = %s", (receipt_id,))
            row = cur.fetchone()
    if row is None:
        return None, None, None
    rec = dict(row)
    return rec, rec.get("property_number"), rec.get("year")


def update_receipt(receipt_id: str, fields: dict) -> dict | None:
    rec, _prop, _year = find_receipt(receipt_id)
    if rec is None:
        return None

    rec.update(fields)

    if "property_number" in fields:
        entry = get_property(rec["property_number"]) or {}
        rec["property_address"] = format_address(entry)
        rec["property_known"] = bool(format_address(entry))

    rec["year"] = str(rec.get("year", _year))
    _insert_receipt(rec)
    return rec


def delete_receipt(receipt_id: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM receipts WHERE id = %s", (receipt_id,))
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Rent payments
# ---------------------------------------------------------------------------

def load_rent_year(property_number: str, year) -> dict:
    """Return {month: {entries, total_paid, has_late}} from rent_payment_entries."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, month, amount, date_received, format, late, notes
                FROM rent_payment_entries
                WHERE property_number = %s AND year = %s
                ORDER BY month, date_received NULLS LAST, id
                """,
                (str(property_number), str(year)),
            )
            result: dict = {}
            for r in cur.fetchall():
                mk = r["month"]
                if mk not in result:
                    result[mk] = {"entries": [], "total_paid": 0.0, "has_late": False}
                result[mk]["entries"].append(dict(r))
                if r["amount"] is not None:
                    result[mk]["total_paid"] = round(
                        result[mk]["total_paid"] + float(r["amount"]), 2
                    )
                if r["late"]:
                    result[mk]["has_late"] = True
            return result


def add_rent_entry(property_number: str, year, month: str,
                   amount, date_received, format_, late, notes) -> dict:
    eid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO rent_payment_entries
                    (id, property_number, year, month, amount, date_received, format, late, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, amount, date_received, format, late, notes
                """,
                (
                    eid, str(property_number), str(year), month,
                    amount,
                    date_received or None,
                    format_ or None,
                    bool(late),
                    notes or None,
                ),
            )
            return dict(cur.fetchone())


def delete_rent_entry(entry_id: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM rent_payment_entries WHERE id = %s",
                (entry_id,),
            )
            return cur.rowcount > 0


def all_rent_records() -> list:
    """Return all rent payment entries — one row per individual payment."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, property_number, year, month, amount,
                       date_received, format, late, notes
                FROM rent_payment_entries
                ORDER BY property_number, year, month, date_received NULLS LAST, id
                """
            )
            return [dict(r) for r in cur.fetchall()]


def delete_rent(property_number: str, year, month: str) -> bool:
    """Delete all payment entries for a given month."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM rent_payment_entries
                WHERE property_number = %s AND year = %s AND month = %s
                """,
                (str(property_number), str(year), month),
            )
            return cur.rowcount > 0


def get_month_rent_summary(year: str, month: str) -> dict:
    """Return {property_number: {paid, late, amount, date_received}} for dashboard."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT property_number,
                       SUM(amount)        AS total_amount,
                       MAX(date_received) AS last_received,
                       BOOL_OR(late)      AS any_late
                FROM rent_payment_entries
                WHERE year = %s AND month = %s
                GROUP BY property_number
                """,
                (str(year), str(month)),
            )
            return {
                r["property_number"]: {
                    "paid":          True,
                    "late":          bool(r["any_late"]),
                    "amount":        r["total_amount"],
                    "date_received": r["last_received"],
                }
                for r in cur.fetchall()
            }


def get_rent_tracked_properties() -> set:
    """Return property numbers where rent status should be shown.

    Includes rented/active-status properties plus any with rate history or payments.
    """
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT number FROM properties
                WHERE status IN ('rented', 'late_rent', 'notice_14', 'eviction')
                UNION
                SELECT DISTINCT property_number FROM rent_history
                UNION
                SELECT DISTINCT property_number FROM rent_payment_entries
                """
            )
            return {r["number"] for r in cur.fetchall()}


# ---------------------------------------------------------------------------
# Aggregations (logic unchanged — now backed by SQL queries above)
# ---------------------------------------------------------------------------

def to_cents(amount) -> int:
    return round((amount or 0.0) * 100)


def sum_amounts(amounts) -> float:
    return sum(to_cents(a) for a in amounts) / 100


def year_summary(year) -> dict:
    reg = load_registry()
    cats = category_names()
    summary = {}
    for rec in all_records(year):
        prop = str(rec.get("property_number") or "_unknown")
        entry = summary.setdefault(prop, {
            "address":      format_address(reg.get(prop) or {}),
            "categories":   {c: 0 for c in cats},
            "total":        0,
            "count":        0,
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
    for entry in summary.values():
        entry["categories"] = {k: v / 100 for k, v in entry["categories"].items()}
        entry["total"] = entry["total"] / 100
    return summary


def needs_review_records() -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM receipts WHERE needs_review = TRUE ORDER BY scanned_at DESC")
            return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------

def get_tenants(property_number: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, phone, email FROM tenants WHERE property_number = %s ORDER BY name",
                (str(property_number),),
            )
            return [dict(r) for r in cur.fetchall()]


def add_tenant(property_number: str, name: str, phone: str, email: str) -> dict:
    tid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tenants (id, property_number, name, phone, email) VALUES (%s, %s, %s, %s, %s)",
                (tid, str(property_number), name or None, phone or None, email or None),
            )
    return {"id": tid, "property_number": property_number, "name": name, "phone": phone, "email": email}


def update_tenant(tid: str, name: str, phone: str, email: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE tenants SET name = %s, phone = %s, email = %s WHERE id = %s",
                (name or None, phone or None, email or None, tid),
            )
            return cur.rowcount > 0


def delete_tenant(tid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            return cur.rowcount > 0


def get_tenant_prop(tid: str) -> str | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT property_number FROM tenants WHERE id = %s", (tid,))
            row = cur.fetchone()
            return row["property_number"] if row else None


# ---------------------------------------------------------------------------
# Rent history (contractual monthly rate + change log)
# ---------------------------------------------------------------------------

def get_rent_history(property_number: str) -> list:
    """All rate entries for a property, newest first."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, monthly_amount, effective_date, notes
                FROM rent_history
                WHERE property_number = %s
                ORDER BY effective_date DESC, id DESC
                """,
                (str(property_number),),
            )
            return [dict(r) for r in cur.fetchall()]


def get_current_rent_rate(property_number: str) -> dict | None:
    """Most recent rate whose effective_date is on or before today."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, monthly_amount, effective_date, notes
                FROM rent_history
                WHERE property_number = %s
                  AND effective_date::DATE <= CURRENT_DATE
                ORDER BY effective_date DESC, id DESC
                LIMIT 1
                """,
                (str(property_number),),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def add_rent_rate(property_number: str, monthly_amount: float,
                  effective_date: str, notes: str) -> dict:
    rid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO rent_history (id, property_number, monthly_amount, effective_date, notes)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (rid, str(property_number), monthly_amount, effective_date, notes or None),
            )
    return {"id": rid, "monthly_amount": monthly_amount,
            "effective_date": effective_date, "notes": notes}


def delete_rent_rate(rid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM rent_history WHERE id = %s", (rid,))
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

def log_audit(action: str, entity_type: str, entity_id: str = None,
              prop: str = None, details: dict = None, username: str = None) -> None:
    try:
        aid = str(uuid.uuid4())
        with db.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_log (id, action, entity_type, entity_id, prop, details, username)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (aid, action, entity_type, entity_id, prop,
                     _json(details) if details else None, username),
                )
    except Exception as exc:
        print(f"[audit] log_audit failed: {exc}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Mortgage
# ---------------------------------------------------------------------------

def get_mortgage(property_number: str) -> dict | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM mortgages WHERE property_number = %s",
                (str(property_number),),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def upsert_mortgage(property_number: str, lender=None, lender_url=None,
                    loan_type=None, original_amount=None, interest_rate=None,
                    loan_term_years=None, monthly_payment=None,
                    origination_date=None, notes=None) -> dict:
    existing = get_mortgage(property_number)
    mid = existing["id"] if existing else str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO mortgages (id, property_number, lender, lender_url,
                    loan_type, original_amount, interest_rate, loan_term_years,
                    monthly_payment, origination_date, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (property_number) DO UPDATE SET
                    lender           = EXCLUDED.lender,
                    lender_url       = EXCLUDED.lender_url,
                    loan_type        = EXCLUDED.loan_type,
                    original_amount  = EXCLUDED.original_amount,
                    interest_rate    = EXCLUDED.interest_rate,
                    loan_term_years  = EXCLUDED.loan_term_years,
                    monthly_payment  = EXCLUDED.monthly_payment,
                    origination_date = EXCLUDED.origination_date,
                    notes            = EXCLUDED.notes
                """,
                (mid, str(property_number), lender, lender_url, loan_type,
                 original_amount, interest_rate, loan_term_years,
                 monthly_payment, origination_date, notes),
            )
    return get_mortgage(property_number)


def delete_mortgage(property_number: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM mortgages WHERE property_number = %s",
                (str(property_number),),
            )
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Shells (blind trusts / LLCs that group properties)
# ---------------------------------------------------------------------------

def get_shells() -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.name, s.notes,
                       COUNT(p.number) AS property_count
                FROM shells s
                LEFT JOIN properties p ON p.shell_id = s.id
                GROUP BY s.id, s.name, s.notes
                ORDER BY s.name
                """
            )
            return [dict(r) for r in cur.fetchall()]


def add_shell(name: str, notes=None) -> dict:
    sid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO shells (id, name, notes) VALUES (%s, %s, %s)",
                (sid, name, notes or None),
            )
    return {"id": sid, "name": name}


def update_shell(sid: str, name: str, notes=None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE shells SET name=%s, notes=%s WHERE id=%s",
                (name, notes or None, sid),
            )
            return cur.rowcount > 0


def delete_shell(sid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            # FK constraint (fk_properties_shell ON DELETE SET NULL) handles nulling out
            # properties.shell_id automatically — no manual UPDATE needed.
            cur.execute("DELETE FROM shells WHERE id = %s", (sid,))
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Public forms
# ---------------------------------------------------------------------------

def get_public_forms(active_only=False) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            where = "WHERE active = TRUE" if active_only else ""
            cur.execute(f"SELECT id, name, description, url, filename, position, active FROM public_forms {where} ORDER BY position, name")
            return [dict(r) for r in cur.fetchall()]


def add_public_form(name: str, description=None, url=None, filename=None, position=0) -> dict:
    fid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public_forms (id, name, description, url, filename, position, active) VALUES (%s, %s, %s, %s, %s, %s, TRUE)",
                (fid, name, description or None, url or None, filename or None, position),
            )
    return {"id": fid, "name": name}


def update_public_form(fid: str, name: str, description=None, url=None, filename=None, position=0, active=True) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if filename is not None:
                cur.execute(
                    "UPDATE public_forms SET name=%s, description=%s, url=%s, filename=%s, position=%s, active=%s WHERE id=%s",
                    (name, description or None, url or None, filename, position, active, fid),
                )
            else:
                cur.execute(
                    "UPDATE public_forms SET name=%s, description=%s, url=%s, position=%s, active=%s WHERE id=%s",
                    (name, description or None, url or None, position, active, fid),
                )
            return cur.rowcount > 0


def delete_public_form(fid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public_forms WHERE id = %s", (fid,))
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------

def get_items(property_number: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.name, a.type, a.location, a.make, a.model, a.serial,
                       a.manual_url, a.purchase_date, a.cost, a.status, a.notes,
                       (SELECT service_date FROM item_service
                        WHERE item_id = a.id
                        ORDER BY service_date DESC, id DESC LIMIT 1) AS last_service_date,
                       (SELECT description FROM item_service
                        WHERE item_id = a.id
                        ORDER BY service_date DESC, id DESC LIMIT 1) AS last_service_desc
                FROM property_items a
                WHERE a.property_number = %s
                ORDER BY a.name
                """,
                (str(property_number),),
            )
            return [dict(r) for r in cur.fetchall()]


def add_item(property_number: str, name: str, type=None, location=None, make=None,
             model=None, serial=None, manual_url=None, purchase_date=None,
             cost=None, notes=None) -> dict:
    aid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO property_items
                    (id, property_number, name, type, location, make, model,
                     serial, manual_url, purchase_date, cost, status, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active', %s)
                """,
                (aid, str(property_number), name, type or None, location or None,
                 make or None, model or None, serial or None, manual_url or None,
                 purchase_date or None, cost, notes or None),
            )
    return {"id": aid, "property_number": property_number, "name": name}


def update_item(aid: str, name: str, type=None, location=None, make=None, model=None,
                serial=None, manual_url=None, purchase_date=None,
                cost=None, status="active", notes=None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE property_items
                SET name=%s, type=%s, location=%s, make=%s, model=%s, serial=%s,
                    manual_url=%s, purchase_date=%s, cost=%s, status=%s, notes=%s
                WHERE id=%s
                """,
                (name, type or None, location or None, make or None, model or None,
                 serial or None, manual_url or None, purchase_date or None,
                 cost, status or "active", notes or None, aid),
            )
            return cur.rowcount > 0


def delete_item(aid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM property_items WHERE id = %s", (aid,))
            return cur.rowcount > 0


def get_item_service(item_id: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, service_date, description, cost, notes
                FROM item_service
                WHERE item_id = %s
                ORDER BY service_date DESC, id DESC
                """,
                (item_id,),
            )
            return [dict(r) for r in cur.fetchall()]


def get_all_item_service(property_number: str) -> dict:
    """Returns {item_id: [service rows]} for all items in a property."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.item_id, s.service_date, s.description, s.cost, s.notes
                FROM item_service s
                JOIN property_items pi ON pi.id = s.item_id
                WHERE pi.property_number = %s
                ORDER BY s.service_date DESC, s.id DESC
                """,
                (str(property_number),),
            )
            result: dict = {}
            for r in cur.fetchall():
                row = dict(r)
                result.setdefault(row['item_id'], []).append(row)
    return result


def get_item_cost_events(property_number: str) -> list:
    """Returns all dated cost events (purchases + services) for a property's items.

    Each row: {item_id, item_name, item_type, event_type, event_date, amount, description}
    Rows with no cost or no date are excluded. Sorted newest-first.
    Intended for cross-property analytics and future reporting.
    """
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT pi.id          AS item_id,
                       pi.name        AS item_name,
                       pi.type        AS item_type,
                       'purchase'     AS event_type,
                       pi.purchase_date AS event_date,
                       pi.cost        AS amount,
                       'Purchase / install' AS description
                FROM property_items pi
                WHERE pi.property_number = %s
                  AND pi.cost IS NOT NULL
                  AND pi.purchase_date IS NOT NULL

                UNION ALL

                SELECT s.item_id,
                       pi.name        AS item_name,
                       pi.type        AS item_type,
                       'service'      AS event_type,
                       s.service_date AS event_date,
                       s.cost         AS amount,
                       s.description
                FROM item_service s
                JOIN property_items pi ON pi.id = s.item_id
                WHERE pi.property_number = %s
                  AND s.cost IS NOT NULL

                ORDER BY event_date DESC NULLS LAST
                """,
                (str(property_number), str(property_number)),
            )
            return [dict(r) for r in cur.fetchall()]


def add_item_service(item_id: str, service_date: str,
                     description=None, cost=None, notes=None) -> dict:
    sid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO item_service
                    (id, item_id, service_date, description, cost, notes)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (sid, item_id, service_date, description or None, cost, notes or None),
            )
    return {"id": sid, "item_id": item_id, "service_date": service_date}


def delete_item_service(sid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM item_service WHERE id = %s", (sid,))
            return cur.rowcount > 0


def get_item_prop(aid: str) -> str | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT property_number FROM property_items WHERE id = %s", (aid,))
            row = cur.fetchone()
            return row["property_number"] if row else None


def get_item_service_prop(sid: str) -> str | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.property_number FROM item_service s
                JOIN property_items a ON a.id = s.item_id
                WHERE s.id = %s
                """,
                (sid,),
            )
            row = cur.fetchone()
            return row["property_number"] if row else None


def get_audit_log(entity_type=None, prop=None, date_from=None,
                  date_to=None, limit=500) -> list:
    clauses, params = [], []
    if entity_type:
        clauses.append("entity_type = %s"); params.append(entity_type)
    if prop:
        clauses.append("prop = %s"); params.append(prop)
    if date_from:
        clauses.append("ts::DATE >= %s"); params.append(date_from)
    if date_to:
        clauses.append("ts::DATE <= %s"); params.append(date_to)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT id, ts, action, entity_type, entity_id, prop, details "
                f"FROM audit_log {where} ORDER BY ts DESC LIMIT %s",
                params,
            )
            return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------------------
# Vendors
# ---------------------------------------------------------------------------

def get_vendors() -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.id, v.name, v.phone, v.website, v.notes,
                       COUNT(DISTINCT pv.property_number) AS property_count,
                       COUNT(DISTINCT iv.item_id) AS item_count
                FROM vendors v
                LEFT JOIN property_vendors pv ON pv.vendor_id = v.id
                LEFT JOIN item_vendors iv ON iv.vendor_id = v.id
                GROUP BY v.id
                ORDER BY v.name
                """
            )
            return [dict(r) for r in cur.fetchall()]


def get_vendor(vid: str) -> dict | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, phone, website, notes FROM vendors WHERE id = %s",
                (vid,),
            )
            return _row(cur.fetchone())


def add_vendor(name: str, phone=None, website=None, notes=None) -> dict:
    vid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO vendors (id, name, phone, website, notes) VALUES (%s, %s, %s, %s, %s)",
                (vid, name, phone or None, website or None, notes or None),
            )
    return {"id": vid, "name": name}


def update_vendor(vid: str, name: str, phone=None, website=None, notes=None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE vendors SET name=%s, phone=%s, website=%s, notes=%s WHERE id=%s",
                (name, phone or None, website or None, notes or None, vid),
            )
            return cur.rowcount > 0


def delete_vendor(vid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM vendors WHERE id = %s", (vid,))
            return cur.rowcount > 0


def get_property_vendors(property_number: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.id, v.name, v.phone, v.website, v.notes
                FROM vendors v
                JOIN property_vendors pv ON pv.vendor_id = v.id
                WHERE pv.property_number = %s
                ORDER BY v.name
                """,
                (str(property_number),),
            )
            return [dict(r) for r in cur.fetchall()]


def tag_property_vendor(property_number: str, vendor_id: str) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO property_vendors (property_number, vendor_id)
                VALUES (%s, %s)
                ON CONFLICT DO NOTHING
                """,
                (str(property_number), vendor_id),
            )


def untag_property_vendor(property_number: str, vendor_id: str) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM property_vendors WHERE property_number=%s AND vendor_id=%s",
                (str(property_number), vendor_id),
            )


def get_all_item_vendors(property_number: str) -> dict:
    """Returns {item_id: [vendor rows]} for all items in a property."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT iv.item_id, v.id, v.name, v.phone, v.website, v.notes
                FROM vendors v
                JOIN item_vendors iv ON iv.vendor_id = v.id
                JOIN property_items pi ON pi.id = iv.item_id
                WHERE pi.property_number = %s
                ORDER BY v.name
                """,
                (str(property_number),),
            )
            result: dict = {}
            for r in cur.fetchall():
                row = dict(r)
                result.setdefault(row['item_id'], []).append(row)
    return result


def get_item_vendors(item_id: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.id, v.name, v.phone, v.website, v.notes
                FROM vendors v
                JOIN item_vendors iv ON iv.vendor_id = v.id
                WHERE iv.item_id = %s
                ORDER BY v.name
                """,
                (item_id,),
            )
            return [dict(r) for r in cur.fetchall()]


def tag_item_vendor(item_id: str, vendor_id: str) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO item_vendors (item_id, vendor_id)
                VALUES (%s, %s)
                ON CONFLICT DO NOTHING
                """,
                (item_id, vendor_id),
            )


def untag_item_vendor(item_id: str, vendor_id: str) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM item_vendors WHERE item_id=%s AND vendor_id=%s",
                (item_id, vendor_id),
            )


def get_vendor_associations(vid: str) -> dict:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.number, p.address, p.city, p.state
                FROM properties p
                JOIN property_vendors pv ON pv.property_number = p.number
                WHERE pv.vendor_id = %s
                ORDER BY p.number
                """,
                (vid,),
            )
            props = [dict(r) for r in cur.fetchall()]
            cur.execute(
                """
                SELECT a.id, a.name AS item_name, a.property_number
                FROM property_items a
                JOIN item_vendors iv ON iv.item_id = a.id
                WHERE iv.vendor_id = %s
                ORDER BY a.property_number, a.name
                """,
                (vid,),
            )
            items = [dict(r) for r in cur.fetchall()]
    return {"properties": props, "items": items}


def get_all_items_for_export(property_number: str = None) -> list:
    """All items optionally filtered to one property, ordered for export."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if property_number:
                cur.execute(
                    """
                    SELECT property_number, name, type, location, make, model,
                           serial, manual_url, purchase_date, cost, status, notes
                    FROM property_items
                    WHERE property_number = %s
                    ORDER BY name
                    """,
                    (str(property_number),),
                )
            else:
                cur.execute(
                    """
                    SELECT property_number, name, type, location, make, model,
                           serial, manual_url, purchase_date, cost, status, notes
                    FROM property_items
                    ORDER BY property_number, name
                    """
                )
            return [dict(r) for r in cur.fetchall()]


def get_all_item_service_for_export(property_number: str = None) -> list:
    """All service records with item and property context, for export."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if property_number:
                cur.execute(
                    """
                    SELECT a.property_number, a.name AS item_name,
                           s.service_date, s.description, s.cost, s.notes
                    FROM item_service s
                    JOIN property_items a ON s.item_id = a.id
                    WHERE a.property_number = %s
                    ORDER BY s.service_date DESC
                    """,
                    (str(property_number),),
                )
            else:
                cur.execute(
                    """
                    SELECT a.property_number, a.name AS item_name,
                           s.service_date, s.description, s.cost, s.notes
                    FROM item_service s
                    JOIN property_items a ON s.item_id = a.id
                    ORDER BY a.property_number, s.service_date DESC
                    """
                )
            return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------------------
# Item tasks (recurring maintenance reminders)
# ---------------------------------------------------------------------------

def _add_months(d: date, months: int) -> date:
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _next_due_date(from_date: date, interval: str) -> str:
    if interval == 'weekly':
        return (from_date + timedelta(days=7)).isoformat()
    if interval == 'biweekly':
        return (from_date + timedelta(days=14)).isoformat()
    if interval == 'monthly':
        return _add_months(from_date, 1).isoformat()
    if interval == 'bimonthly':
        return _add_months(from_date, 2).isoformat()
    if interval == 'quarterly':
        return _add_months(from_date, 3).isoformat()
    if interval == 'yearly':
        try:
            return from_date.replace(year=from_date.year + 1).isoformat()
        except ValueError:
            return from_date.replace(year=from_date.year + 1, day=28).isoformat()
    return _add_months(from_date, 1).isoformat()


def _task_status(next_due_str: str) -> str:
    today = date.today()
    try:
        nd = date.fromisoformat(next_due_str)
    except (ValueError, TypeError):
        return 'ok'
    days = (nd - today).days
    if days < 0:
        return 'overdue'
    if days <= 7:
        return 'due_soon'
    if days <= 30:
        return 'due_month'
    return 'ok'


def get_all_item_tasks(property_number: str) -> dict:
    """Returns {item_id: [task rows]} for all items in a property."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.item_id, t.name, t.interval, t.last_completed,
                       t.next_due, t.start_from, t.notes
                FROM item_tasks t
                JOIN property_items pi ON pi.id = t.item_id
                WHERE pi.property_number = %s
                ORDER BY t.next_due
                """,
                (str(property_number),),
            )
            result: dict = {}
            for r in cur.fetchall():
                row = dict(r)
                row['status'] = _task_status(row['next_due'])
                result.setdefault(row['item_id'], []).append(row)
    return result


def get_item_tasks(item_id: str) -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, interval, last_completed, next_due, start_from, notes "
                "FROM item_tasks WHERE item_id = %s ORDER BY next_due",
                (item_id,),
            )
            rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r['status'] = _task_status(r['next_due'])
    return rows


def add_item_task(item_id: str, name: str, interval: str, notes=None, start_from=None) -> dict:
    tid = str(uuid.uuid4())
    anchor = date.fromisoformat(start_from) if start_from else date.today()
    next_due = _next_due_date(anchor, interval)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO item_tasks (id, item_id, name, interval, next_due, start_from, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (tid, item_id, name, interval, next_due, anchor.isoformat(), notes or None),
            )
    return {"id": tid, "item_id": item_id, "name": name, "interval": interval, "next_due": next_due, "start_from": anchor.isoformat()}


def update_item_task(tid: str, name: str, interval: str, notes=None, start_from=None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if start_from:
                anchor = date.fromisoformat(start_from)
            else:
                cur.execute("SELECT start_from, next_due FROM item_tasks WHERE id = %s", (tid,))
                row = cur.fetchone()
                if not row:
                    return False
                existing = row['start_from'] or row['next_due']
                anchor = date.fromisoformat(existing) if existing else date.today()
            next_due = _next_due_date(anchor, interval)
            cur.execute(
                "UPDATE item_tasks SET name = %s, interval = %s, notes = %s, start_from = %s, next_due = %s WHERE id = %s",
                (name, interval, notes or None, anchor.isoformat(), next_due, tid),
            )
            return cur.rowcount > 0


def complete_item_task(tid: str) -> bool:
    today_str = date.today().isoformat()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT interval FROM item_tasks WHERE id = %s", (tid,))
            row = cur.fetchone()
            if not row:
                return False
            next_due = _next_due_date(date.today(), row['interval'])
            cur.execute(
                "UPDATE item_tasks SET last_completed = %s, next_due = %s WHERE id = %s",
                (today_str, next_due, tid),
            )
            return cur.rowcount > 0


def delete_item_task(tid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM item_tasks WHERE id = %s", (tid,))
            return cur.rowcount > 0


def get_task_prop(tid: str) -> str | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT pi.property_number FROM item_tasks t
                JOIN property_items pi ON pi.id = t.item_id
                WHERE t.id = %s
                """,
                (tid,),
            )
            row = cur.fetchone()
            return row['property_number'] if row else None


# ---------------------------------------------------------------------------
# Document templates
# ---------------------------------------------------------------------------

_WA_LEASE_SECTIONS = [
    {
        "position": 1,
        "title": "Parties",
        "rcw_ref": "59.18.060",
        "rcw_summary": "Landlord must disclose their name and mailing address (or the agent's) in the rental agreement.",
        "is_required": True,
        "body": "LANDLORD: [Full Name or Entity], [Mailing Address], [Phone], [Email]\n\nTENANT(S): [Full Name(s)]\n\nMailing address for notices to Landlord: [Address]",
    },
    {
        "position": 2,
        "title": "Rental Property",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": True,
        "body": "The premises located at:\n[Full Street Address, City, State, ZIP]\n\nUnit number (if applicable): [Unit #]\nParking space(s) included: [Describe or N/A]",
    },
    {
        "position": 3,
        "title": "Lease Term",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": True,
        "body": "Tenancy type:  [ ] Fixed-term lease   [ ] Month-to-month\n\nStart date: ___________\nEnd date (if fixed-term): ___________\n\nIf month-to-month, either party may terminate with 20 days' written notice before the end of a rental period.",
    },
    {
        "position": 4,
        "title": "Rent Amount & Due Date",
        "rcw_ref": "59.18.063",
        "rcw_summary": "A 5-day grace period is required before any late fee can be charged. Landlord must accept check, cashier's check, or money order.",
        "is_required": True,
        "body": "Monthly rent: $__________\nDue on the 1st day of each month.\n\nA grace period of 5 days applies before any late fee is assessed. Rent paid on or before the 5th of the month is considered timely.",
    },
    {
        "position": 5,
        "title": "Late Fees",
        "rcw_ref": "59.18.063",
        "rcw_summary": "Late fees cannot exceed $20 or 20% of the monthly rent amount, whichever is greater. The 5-day grace period must be honored before any late fee applies.",
        "is_required": False,
        "body": "[ ] No late fee applies.\n[ ] Late fee applies after the 5-day grace period:\n    Amount: $__________ (not to exceed $20 or 20% of monthly rent, whichever is greater)",
    },
    {
        "position": 6,
        "title": "Accepted Payment Methods",
        "rcw_ref": "19.150.150",
        "rcw_summary": "Landlord must accept personal checks, cashier's checks, and money orders as payment forms.",
        "is_required": True,
        "body": "Landlord accepts the following payment methods:\n[ ] Personal check\n[ ] Cashier's check\n[ ] Money order\n[ ] Electronic payment (describe): __________\n\nCash payments will be acknowledged with a written receipt.",
    },
    {
        "position": 7,
        "title": "Security Deposit",
        "rcw_ref": "59.18.260; 59.18.270",
        "rcw_summary": "Security deposit must be held in a trust account at a financial institution. Landlord must provide the account name and location. Deposit must be returned with itemized statement within 21 days of move-out.",
        "is_required": False,
        "body": "[ ] No security deposit required.\n[ ] Security deposit amount: $__________\n\nHeld at: [Bank Name], [Branch/City]\nAccount type: [ ] Checking  [ ] Savings\n\nDeposit will be returned with an itemized statement of deductions within 21 days of lease termination and surrender of premises. Deductions may only be made for unpaid rent, damages beyond ordinary wear and tear, or other agreed obligations.",
    },
    {
        "position": 8,
        "title": "Move-In Condition Checklist",
        "rcw_ref": "59.18.260",
        "rcw_summary": "If a security deposit is collected, landlord must provide a move-in checklist for the tenant to sign within 72 hours of occupancy. Failure to provide one limits the landlord's ability to make deductions.",
        "is_required": False,
        "body": "A Move-In Condition Checklist is attached to this agreement and must be signed by both parties within 72 hours of tenant taking occupancy. This checklist documents the pre-existing condition of all rooms, fixtures, and appliances and governs any deductions from the security deposit at move-out.",
    },
    {
        "position": 9,
        "title": "Nonrefundable Fees",
        "rcw_ref": "59.18.285",
        "rcw_summary": "Any nonrefundable fee must be explicitly identified as nonrefundable in writing. Fees not labeled nonrefundable are presumed to be refundable.",
        "is_required": False,
        "body": "[ ] No nonrefundable fees apply.\n[ ] The following fees are NONREFUNDABLE and are separate from any security deposit:\n    Pet fee: $__________\n    Cleaning fee: $__________\n    Other (describe): __________  $__________\n\nAll nonrefundable fees must be explicitly identified as such. Any unlabeled fee is presumed refundable under RCW 59.18.285.",
    },
    {
        "position": 10,
        "title": "Fire Safety & Smoke Detectors",
        "rcw_ref": "59.18.060",
        "rcw_summary": "Landlord must disclose the type of smoke detection device (hard-wired or battery), whether a sprinkler system exists, the smoking policy, and emergency evacuation routes.",
        "is_required": True,
        "body": "Smoke detector type:  [ ] Hard-wired   [ ] Battery-operated\nCarbon monoxide detector:  [ ] Yes   [ ] No\nSprinkler system:  [ ] Yes   [ ] No\nFire alarm system:  [ ] Yes   [ ] No\n\nSmoking policy:\n[ ] No smoking anywhere on the premises or within [__] feet of doors/windows.\n[ ] Smoking permitted only in: __________\n\nEmergency evacuation: [Describe exits and meeting point, or attach diagram]",
    },
    {
        "position": 11,
        "title": "Mold Disclosure",
        "rcw_ref": "59.18.060",
        "rcw_summary": "Landlord must provide the tenant with the state-approved mold information pamphlet at the start of tenancy.",
        "is_required": True,
        "body": "Tenant acknowledges receipt of the Washington State Department of Health mold information pamphlet.\n\nTenant agrees to promptly notify Landlord in writing of any visible mold growth, moisture intrusion, or water damage. Landlord will investigate and remediate confirmed mold growth in compliance with applicable health standards.",
    },
    {
        "position": 12,
        "title": "Lead-Based Paint Disclosure",
        "rcw_ref": "42 USC 4852d (Federal)",
        "rcw_summary": "Required for housing built before 1978. Landlord must disclose known lead-based paint hazards and provide the EPA pamphlet 'Protect Your Family From Lead in Your Home.'",
        "is_required": False,
        "body": "[ ] Property was built in 1978 or later — this section does not apply.\n\n[ ] Property was built before 1978.\n    Known lead-based paint or hazards: [ ] None known  [ ] See attached disclosure\n    Tenant has received the EPA pamphlet 'Protect Your Family From Lead in Your Home.'\n    Tenant signature confirming receipt: ___________________________  Date: __________",
    },
    {
        "position": 13,
        "title": "Utilities & Services",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "TENANT pays for:\n[ ] Electricity   [ ] Gas/Heat   [ ] Water/Sewer   [ ] Garbage   [ ] Internet   [ ] Cable   [ ] Other: __________\n\nLANDLORD pays for:\n[ ] Water/Sewer   [ ] Garbage   [ ] Other: __________\n\nNotes: __________",
    },
    {
        "position": 14,
        "title": "Landlord Entry",
        "rcw_ref": "59.18.150",
        "rcw_summary": "Landlord must give at least 2 days' written notice before entering for repairs or inspections, and at least 1 day's notice for showing the unit. Emergency entry is permitted without notice.",
        "is_required": False,
        "body": "Landlord or Landlord's agent may enter the premises:\n- For repairs or inspections: with at least 2 days' prior written notice, at reasonable times.\n- To show the premises to prospective tenants or buyers: with at least 1 day's prior notice.\n- In an emergency that threatens life or property: without prior notice.\n\nEntry will be during normal business hours (8 AM – 8 PM) unless otherwise agreed.",
    },
    {
        "position": 15,
        "title": "Maintenance & Repairs",
        "rcw_ref": "59.18.060; 59.18.200",
        "rcw_summary": "Landlord must maintain the premises in a habitable condition and complete repairs within 10 days (emergency) or 20 days (non-emergency) of written notice.",
        "is_required": False,
        "body": "Landlord shall maintain the premises in a habitable condition, including:\n- Adequate heat (minimum 68°F)\n- Hot water\n- Functioning smoke and carbon monoxide detectors\n- Pest control (unless caused by tenant)\n- Mold remediation\n\nTenant must report needed repairs in writing. Landlord will complete emergency repairs within 10 days and non-emergency repairs within 20 days of written notice.",
    },
    {
        "position": 16,
        "title": "Tenant Obligations",
        "rcw_ref": "59.18.130",
        "rcw_summary": "Tenants are required to keep the premises clean, dispose of garbage properly, not damage the property beyond ordinary wear and tear, and comply with applicable codes.",
        "is_required": False,
        "body": "Tenant agrees to:\n1. Keep the premises in a clean and sanitary condition.\n2. Properly dispose of all garbage in the provided containers.\n3. Not damage the premises beyond ordinary wear and tear.\n4. Not engage in or permit illegal activity on the premises.\n5. Not make alterations without prior written consent from Landlord.\n6. Allow Landlord entry with proper notice as stated in this agreement.\n7. Comply with all applicable laws, codes, and HOA rules (if any).",
    },
    {
        "position": 17,
        "title": "Pets",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "[ ] No pets permitted.\n[ ] Pets permitted with prior written approval and execution of a Pet Addendum.\n    Approved pet(s): [describe]\n    Pet deposit (refundable): $__________\n    Pet fee (nonrefundable, if applicable): $__________ [must be labeled nonrefundable]",
    },
    {
        "position": 18,
        "title": "Additional Terms",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "[Add any additional terms, rules, or conditions here. Examples: parking assignment, storage access, shared laundry rules, HOA rules reference, subletting restrictions, etc.]",
    },
    {
        "position": 19,
        "title": "Signatures",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": True,
        "body": "By signing below, all parties acknowledge they have read, understand, and agree to the terms of this Residential Rental Agreement.\n\nLandlord signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________",
    },
]


_WA_14DAY_NOTICE_SECTIONS = [
    {
        "position": 1,
        "title": "Notice Header",
        "rcw_ref": "59.18.057",
        "rcw_summary": "This notice must be in writing and state the total financial obligation alleged by the landlord. It must give the tenant 14 days to pay or vacate before an eviction action may be filed.",
        "is_required": True,
        "body": "NOTICE TO PAY RENT OR VACATE PREMISES\nWashington State — RCW 59.18.057\n\nDate of Notice: ___________",
    },
    {
        "position": 2,
        "title": "Parties & Property",
        "rcw_ref": "59.18.057",
        "rcw_summary": "The notice must identify the tenant and the rental premises.",
        "is_required": True,
        "body": "TO: [Full Name(s)] (Tenant(s))\n\nRE: Premises located at:\n[Full Street Address, City, State, ZIP]\n\nYou are hereby notified that you are in default of your rental agreement for failure to pay rent.",
    },
    {
        "position": 3,
        "title": "Amount Owed",
        "rcw_ref": "59.18.057",
        "rcw_summary": "The notice must state the total financial obligation — rent owed plus any other agreed charges. An itemized breakdown is required.",
        "is_required": True,
        "body": "The following amounts are currently past due and unpaid:\n\nMonthly rent (period: ___________):   $__________\nPrevious unpaid balance:               $__________\nLate fees:                             $__________\nOther (describe): ___________:         $__________\n                                       ----------\nTOTAL AMOUNT DUE:                      $__________\n\nPayment should be made to:\n[Full Name or Entity] (Landlord/Agent)\n[Mailing Address]\n[Phone]",
    },
    {
        "position": 4,
        "title": "Demand to Pay or Vacate",
        "rcw_ref": "59.18.057",
        "rcw_summary": "The notice must demand payment of the full amount owed OR vacation of the premises within 14 days.",
        "is_required": True,
        "body": "YOU ARE HEREBY REQUIRED to pay the total amount stated above in full OR vacate and surrender possession of the above-described premises within FOURTEEN (14) DAYS from the date this notice is served upon you.\n\nIf you fail to pay the total amount due or vacate within 14 days, your landlord may commence an eviction (unlawful detainer) action against you in Superior Court.",
    },
    {
        "position": 5,
        "title": "Tenant Rights (Required Language)",
        "rcw_ref": "59.18.057",
        "rcw_summary": "RCW 59.18.057 requires that eviction notices include information about tenant rights and available legal resources.",
        "is_required": True,
        "body": "NOTICE OF TENANT RIGHTS — Required by RCW 59.18.057\n\nYou have the right to seek legal assistance. Free or low-cost legal help may be available:\n  - Washington Law Help:       www.washingtonlawhelp.org\n  - Northwest Justice Project: 1-888-201-1014\n  - 2-1-1 (dial from any phone)\n\nIf you are a victim of domestic violence, sexual assault, unlawful harassment, or stalking, you may have special protections under RCW 59.18.580.\n\nIf a disability affects your ability to pay, you may request a reasonable accommodation from your landlord.\n\nIf you lose an eviction case in court, the court may order you to pay the landlord's court costs and attorney's fees.",
    },
    {
        "position": 6,
        "title": "Service of Notice",
        "rcw_ref": "59.12.040",
        "rcw_summary": "Notice must be served by personal delivery, substitute service (left with adult household member), or posting on main door plus first-class mail. Keep a record of how and when it was served.",
        "is_required": True,
        "body": "This notice was served on: ___________  (date)\n\nMethod of service (check one and complete):\n[ ] Personal service — delivered directly to tenant\n[ ] Substitute service — left with adult household member: ___________\n[ ] Posted and mailed — affixed to main entry door AND mailed first-class to tenant at the premises address on ___________\n\nServed by: ___________________________",
    },
    {
        "position": 7,
        "title": "Landlord Signature",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": True,
        "body": "Landlord / Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\nPhone: ___________________________\nMailing address: ___________________________",
    },
]


_WA_MOVE_IN_CHECKLIST_SECTIONS = [
    {
        "position": 1,
        "title": "Property & Parties",
        "rcw_ref": "59.18.260",
        "rcw_summary": "If a security deposit is collected, landlord must provide this checklist at move-in. Both parties must sign within 72 hours of tenant taking occupancy. Failure to provide limits the landlord's ability to make deductions at move-out.",
        "is_required": True,
        "body": "Property address: [Full Street Address, City, State, ZIP]\nUnit: ___________\nDate of inspection: ___________   Time: ___________\n\nLandlord/Agent: [Full Name or Entity]\nTenant(s): [Full Name(s)]\n\nINSTRUCTIONS: Inspect each item together and note condition using:\n  E = Excellent   G = Good   F = Fair   P = Poor   N/A = Not Applicable\nAdd written comments for any item that is not in good condition.\nThis checklist governs security deposit deductions at move-out.",
    },
    {
        "position": 2,
        "title": "Entry / Hallways",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Item                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nFront door & lock           |         |          |\nScreen/storm door           |         |          |\nEntry floor/mat area        |         |          |\nWalls & paint               |         |          |\nCeiling & light fixture     |         |          |\nCloset (if any)             |         |          |\nOther: ___________          |         |          |",
    },
    {
        "position": 3,
        "title": "Living Room / Common Areas",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Item                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nWalls & paint               |         |          |\nCeiling                     |         |          |\nFloor / Carpet              |         |          |\nWindows & locks             |         |          |\nWindow coverings/blinds     |         |          |\nLight fixtures & switches   |         |          |\nElectrical outlets          |         |          |\nDoors & locks               |         |          |\nFireplace (if any)          |         |          |\nOther: ___________          |         |          |",
    },
    {
        "position": 4,
        "title": "Kitchen",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Item                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nWalls & paint               |         |          |\nFloor                       |         |          |\nCabinets & hardware         |         |          |\nCountertops                 |         |          |\nSink & faucet               |         |          |\nDisposal (if any)           |         |          |\nDishwasher (if any)         |         |          |\nRefrigerator                |         |          |\nStove / Range / Oven        |         |          |\nMicrowave (if any)          |         |          |\nExhaust fan / hood          |         |          |\nLight fixtures              |         |          |\nOther: ___________          |         |          |",
    },
    {
        "position": 5,
        "title": "Bathroom(s)",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Bathroom #1\nItem                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nWalls & paint / tile        |         |          |\nFloor                       |         |          |\nToilet                      |         |          |\nSink & faucet               |         |          |\nShower / Tub                |         |          |\nShower door / curtain rod   |         |          |\nMirror & medicine cabinet   |         |          |\nExhaust fan                 |         |          |\nLight fixture               |         |          |\nCabinets & hardware         |         |          |\n\nBathroom #2 (if applicable)\nItem                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\n(repeat above items)        |         |          |",
    },
    {
        "position": 6,
        "title": "Bedroom(s)",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Bedroom #1\nItem                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nWalls & paint               |         |          |\nCeiling                     |         |          |\nFloor / Carpet              |         |          |\nWindows & locks             |         |          |\nWindow coverings/blinds     |         |          |\nCloset doors & rod          |         |          |\nLight fixtures & switches   |         |          |\nElectrical outlets          |         |          |\nDoor & lock                 |         |          |\n\nBedroom #2 (if applicable)\nItem                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\n(repeat above items)        |         |          |\n\nBedroom #3 (if applicable)\nItem                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\n(repeat above items)        |         |          |",
    },
    {
        "position": 7,
        "title": "Appliances & Systems",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Item                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nWasher (if provided)        |         |          |\nDryer (if provided)         |         |          |\nWater heater                |         |          |\nFurnace / Heating system    |         |          |\nAir conditioning (if any)   |         |          |\nSmoke detectors (qty: ___)  |         |          |\nCO detectors (qty: ___)     |         |          |\nGarage door opener (if any) |         |          |",
    },
    {
        "position": 8,
        "title": "Exterior & Other Areas",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "Item                        | Move-In | Move-Out | Comments\n----------------------------|---------|----------|--------------------\nFront yard / landscaping    |         |          |\nBack yard / patio           |         |          |\nDriveway / parking area     |         |          |\nGarage / carport            |         |          |\nStorage area (if any)       |         |          |\nFences / gates              |         |          |\nExterior lighting           |         |          |\nMailbox                     |         |          |",
    },
    {
        "position": 9,
        "title": "Keys & Access Items",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": True,
        "body": "Item                        | Qty Provided | Qty Returned | Notes\n----------------------------|--------------|--------------|------\nFront door key              |              |              |\nBack door key               |              |              |\nMailbox key                 |              |              |\nStorage key                 |              |              |\nGarage remote               |              |              |\nParking permit              |              |              |\nOther: ___________          |              |              |\n\nAll keys and access items must be returned to Landlord at move-out. Unreturned keys may be deducted from the security deposit.",
    },
    {
        "position": 10,
        "title": "Additional Notes",
        "rcw_ref": None,
        "rcw_summary": None,
        "is_required": False,
        "body": "[Note any additional items, pre-existing damage, or conditions not covered above.]",
    },
    {
        "position": 11,
        "title": "Signatures",
        "rcw_ref": "59.18.260",
        "rcw_summary": "Both landlord and tenant must sign the checklist. Tenant has the right to note disagreements before signing. Must be completed within 72 hours of tenant taking occupancy.",
        "is_required": True,
        "body": "By signing below, both parties confirm they have inspected the premises together and that this checklist accurately reflects the condition at the time of move-in. The tenant has the right to note any disagreements before signing.\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant notes/disagreements (if any):\n___________________________________________________________________________\n___________________________________________________________________________",
    },
]


_WA_10DAY_COMPLY_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": "59.12.030", "rcw_summary": "A 10-day notice to comply or vacate must be served in writing before filing an unlawful detainer for a lease violation.", "is_required": True, "body": "10-DAY NOTICE TO COMPLY OR VACATE\nWashington State — RCW 59.12.030\n\nDate of Notice: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], WA [ZIP]\n\nFROM: [Landlord/Agent Name]\nAddress: [Landlord Address]\nPhone: [Phone]"},
    {"position": 3, "title": "Violation Description", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "You are hereby notified that you have violated the terms of your rental agreement as follows:\n\nViolation: _______________________________________________\nDate(s) of violation: _______________________________________________\nSpecific lease clause violated (if applicable): _______________________________________________\n\nDescription:\n___________________________________________________________________________\n___________________________________________________________________________"},
    {"position": 4, "title": "Cure Instructions", "rcw_ref": "59.12.030", "rcw_summary": "The tenant must have a meaningful opportunity to cure the violation within the notice period.", "is_required": True, "body": "YOU ARE REQUIRED to correct the violation described above within TEN (10) DAYS from the date this notice is served, OR to vacate and surrender possession of the premises.\n\nTo cure this violation you must:\n___________________________________________________________________________\n___________________________________________________________________________"},
    {"position": 5, "title": "Failure to Comply", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "If you fail to comply with this notice within 10 days, your landlord may commence an unlawful detainer (eviction) action against you in Superior Court. You may be liable for attorney fees and court costs if judgment is entered against you."},
    {"position": 6, "title": "Service & Signature", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Method of service: [ ] Personal delivery  [ ] Posted and mailed  [ ] Other: ___________\nDate served: ___________  Time served: ___________\nServed by: ___________________________\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_WA_3DAY_VACATE_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": "59.12.030", "rcw_summary": "A 3-day notice to vacate may be served for waste, nuisance, or unlawful activity. No opportunity to cure is required.", "is_required": True, "body": "3-DAY NOTICE TO VACATE\nWashington State — RCW 59.12.030\n\nDate of Notice: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], WA [ZIP]\n\nFROM: [Landlord/Agent Name]\nAddress: [Landlord Address]\nPhone: [Phone]"},
    {"position": 3, "title": "Grounds for Notice", "rcw_ref": "59.12.030", "rcw_summary": "Grounds include committing or permitting waste, maintaining a nuisance, or unlawful activity. These are not curable — the tenant must vacate.", "is_required": True, "body": "You are hereby notified to vacate the above premises within THREE (3) DAYS based on the following grounds:\n\n[ ] Waste or damage to the property\n[ ] Maintaining a nuisance\n[ ] Unlawful activity on the premises\n\nDescription of grounds:\n___________________________________________________________________________\n___________________________________________________________________________\n\nDate(s) of incident: _______________________________________________"},
    {"position": 4, "title": "Required Notice Language", "rcw_ref": "59.12.030", "rcw_summary": "Notice must be in writing, describe the grounds, and demand the tenant vacate within 3 days.", "is_required": True, "body": "YOU ARE HEREBY REQUIRED to vacate and surrender possession of the above-described premises within THREE (3) DAYS from the date this notice is served.\n\nFailure to vacate within 3 days will result in an unlawful detainer (eviction) action being filed against you in Superior Court."},
    {"position": 5, "title": "Service & Signature", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Method of service: [ ] Personal delivery  [ ] Posted and mailed  [ ] Other: ___________\nDate served: ___________  Time served: ___________\nServed by: ___________________________\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_WA_20DAY_TERMINATE_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": "59.18.200", "rcw_summary": "Either party may terminate a month-to-month tenancy with 20 days' written notice before the end of a rental period.", "is_required": True, "body": "20-DAY NOTICE TO TERMINATE TENANCY\nWashington State — RCW 59.18.200\n\nDate of Notice: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], WA [ZIP]\n\nFROM: [Landlord/Agent Name]\nAddress: [Landlord Address]\nPhone: [Phone]"},
    {"position": 3, "title": "Termination Date", "rcw_ref": "59.18.200", "rcw_summary": "Notice must be given at least 20 days before the end of the rental period on which the tenancy is to terminate.", "is_required": True, "body": "Your month-to-month tenancy at the above address will terminate on: ___________\n\nYou are required to vacate and surrender possession of the premises no later than that date."},
    {"position": 4, "title": "Instructions to Tenant", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Please ensure the following before vacating:\n- Remove all personal property\n- Return all keys to the landlord\n- Leave the property in clean condition\n- Provide a forwarding address for the security deposit return\n\nForwarding address: ___________________________________________________________________________"},
    {"position": 5, "title": "Service & Signature", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Method of service: [ ] Personal delivery  [ ] Posted and mailed  [ ] Other: ___________\nDate served: ___________  Time served: ___________\nServed by: ___________________________\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_WA_MONTH_TO_MONTH_SECTIONS = [
    {"position": 1, "title": "Parties", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "MONTH-TO-MONTH RENTAL AGREEMENT\nWashington State\n\nThis agreement is entered into on: ___________\n\nLandlord: ___________________________  Phone: _______________\nAddress: ___________________________________________________________________________\n\nTenant(s): ___________________________  Phone: _______________\nTenant(s): ___________________________  Phone: _______________"},
    {"position": 2, "title": "Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Rental property address:\n___________________________________________________________________________\nCity: _______________  State: WA  ZIP: _______________\n\nUnit type: [ ] House  [ ] Apartment  [ ] Condo  [ ] Other: ___________\nParking: ___________  Storage: ___________"},
    {"position": 3, "title": "Term & Termination", "rcw_ref": "59.18.200", "rcw_summary": "Month-to-month tenancies may be terminated by either party with 20 days' written notice before the end of a rental period.", "is_required": True, "body": "Tenancy begins: ___________\nThis is a month-to-month tenancy. Either party may terminate with 20 days' written notice prior to the end of a rental period.\n\nRental period: Monthly, beginning the ___ day of each month."},
    {"position": 4, "title": "Rent", "rcw_ref": "59.18.140", "rcw_summary": "Landlord must give 60 days' written notice before raising rent on a month-to-month tenancy.", "is_required": True, "body": "Monthly rent: $___________\nDue on: the ___ day of each month\nPayment method: [ ] Check  [ ] Electronic transfer  [ ] Other: ___________\nPayable to: ___________________________\nPayable at: ___________________________________________________________________________\n\nLate fee: $_________ if rent not received by the ___ day of the month."},
    {"position": 5, "title": "Security Deposit", "rcw_ref": "59.18.260", "rcw_summary": "Security deposit must be held in a trust account and returned with itemized statement within 21 days of move-out.", "is_required": False, "body": "[ ] No security deposit required.\n[ ] Security deposit: $___________\n\nHeld at: [Bank Name], [Branch/City]\nDeposit will be returned with itemized statement within 21 days of lease termination and surrender of premises."},
    {"position": 6, "title": "Utilities & Services", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Landlord provides: [ ] Water/Sewer  [ ] Garbage  [ ] Gas  [ ] Electric  [ ] Internet\nTenant responsible for: [ ] Water/Sewer  [ ] Garbage  [ ] Gas  [ ] Electric  [ ] Internet"},
    {"position": 7, "title": "Rules & Conditions", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Pets: [ ] Not allowed  [ ] Allowed with restrictions: ___________\nSmoking: [ ] Not allowed anywhere on premises  [ ] Allowed in: ___________\nGuests: Long-term guests (over ___ consecutive days) require prior written approval.\nAlterations: No alterations without prior written consent from Landlord."},
    {"position": 8, "title": "Signatures", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "By signing, all parties agree to the terms of this agreement.\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_LEASE_ADDENDUM_SECTIONS = [
    {"position": 1, "title": "Reference to Original Lease", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "LEASE ADDENDUM\n\nThis Addendum modifies and supplements the Rental Agreement dated: ___________\nBetween Landlord: ___________________________\nAnd Tenant(s): ___________________________\nFor property at: ___________________________________________________________________________"},
    {"position": 2, "title": "Additional Terms", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "The following terms are hereby added to or modify the original Rental Agreement:\n\n1. ___________________________________________________________________________\n\n2. ___________________________________________________________________________\n\n3. ___________________________________________________________________________"},
    {"position": 3, "title": "Conflict Clause", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "In the event of a conflict between the terms of this Addendum and the original Rental Agreement, the terms of this Addendum shall control."},
    {"position": 4, "title": "Signatures", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Landlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_WA_MOVE_OUT_CHECKLIST_SECTIONS = [
    {"position": 1, "title": "Property & Parties", "rcw_ref": "59.18.280", "rcw_summary": "Landlord must return security deposit with itemized statement of deductions within 21 days of tenant vacating. This checklist supports any deductions claimed.", "is_required": True, "body": "MOVE-OUT CONDITION CHECKLIST\nWashington State — RCW 59.18.280\n\nProperty address: ___________________________________________________________________________\nCity: _______________  State: WA  ZIP: _______________\n\nTenant(s): ___________________________\nMove-out date: ___________\nKeys returned: [ ] Yes — Number returned: ___  [ ] No\n\nLandlord/Agent: ___________________________"},
    {"position": 2, "title": "Checklist Instructions", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Rate each item: Good (G) | Fair (F) | Poor (P) | N/A\nNote any damage beyond normal wear and tear. Deductions from the security deposit may be made only for damage beyond ordinary wear and tear, unpaid rent, or other agreed charges."},
    {"position": 3, "title": "Living Areas", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "LIVING ROOM / COMMON AREAS\nWalls/Ceiling: ___ Notes: _______________\nFloors/Carpet: ___ Notes: _______________\nDoors/Locks: ___ Notes: _______________\nWindows/Screens: ___ Notes: _______________\nLight fixtures: ___ Notes: _______________\nOutlets/Switches: ___ Notes: _______________\nBlinds/Curtains: ___ Notes: _______________"},
    {"position": 4, "title": "Kitchen", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "KITCHEN\nWalls/Ceiling: ___ Notes: _______________\nFloors: ___ Notes: _______________\nCabinets/Drawers: ___ Notes: _______________\nCountertops: ___ Notes: _______________\nSink/Faucet: ___ Notes: _______________\nStove/Oven: ___ Notes: _______________\nRefrigerator: ___ Notes: _______________\nDishwasher: ___ Notes: _______________"},
    {"position": 5, "title": "Bathrooms", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "BATHROOM(S)\nWalls/Ceiling: ___ Notes: _______________\nFloor: ___ Notes: _______________\nToliet: ___ Notes: _______________\nSink/Faucet: ___ Notes: _______________\nTub/Shower: ___ Notes: _______________\nMirror/Medicine cabinet: ___ Notes: _______________\nVentilation fan: ___ Notes: _______________"},
    {"position": 6, "title": "Bedrooms", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "BEDROOM(S)\nBedroom 1\nWalls/Ceiling: ___ Floors: ___ Closet: ___ Windows: ___ Doors: ___ Notes: _______________\n\nBedroom 2\nWalls/Ceiling: ___ Floors: ___ Closet: ___ Windows: ___ Doors: ___ Notes: _______________\n\nBedroom 3\nWalls/Ceiling: ___ Floors: ___ Closet: ___ Windows: ___ Doors: ___ Notes: _______________"},
    {"position": 7, "title": "Exterior & Other", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "EXTERIOR / OTHER\nGarage/Carport: ___ Notes: _______________\nYard/Landscaping: ___ Notes: _______________\nDeck/Patio: ___ Notes: _______________\nStorage: ___ Notes: _______________\nSmoke/CO detectors: ___ Notes: _______________"},
    {"position": 8, "title": "Move-Out Summary & Signatures", "rcw_ref": "59.18.280", "rcw_summary": "Security deposit must be returned with itemized statement within 21 days. Deductions may only be made for damage beyond ordinary wear and tear, unpaid rent, or other agreed charges.", "is_required": True, "body": "SUMMARY\nSecurity deposit held: $___________\nEstimated deductions (itemized statement to follow within 21 days): $___________\n\nBy signing, both parties confirm they have inspected the premises and that this checklist reflects the condition at move-out.\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nTenant notes/disagreements (if any):\n___________________________________________________________________________"},
]

_WA_DEPOSIT_RETURN_SECTIONS = [
    {"position": 1, "title": "Letter Header", "rcw_ref": "59.18.280", "rcw_summary": "Landlord must return the deposit with an itemized written statement of deductions within 21 days of the tenant vacating and providing a forwarding address.", "is_required": True, "body": "SECURITY DEPOSIT RETURN LETTER\nWashington State — RCW 59.18.280\n\nDate: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nForwarding address: ___________________________________________________________________________\n\nFROM: [Landlord/Agent Name]\nAddress: ___________________________________________________________________________\nPhone: [Phone]\n\nProperty vacated: ___________________________________________________________________________\nMove-out date: ___________  Keys returned: ___________"},
    {"position": 3, "title": "Original Deposit", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Original security deposit amount: $___________\nDate collected: ___________\nHeld at: ___________________________________________________________________________"},
    {"position": 4, "title": "Itemized Deductions", "rcw_ref": "59.18.280", "rcw_summary": "Deductions may only be made for unpaid rent, damages beyond ordinary wear and tear, or other charges specified in the rental agreement. Each deduction must be itemized.", "is_required": True, "body": "ITEMIZED DEDUCTIONS\n\n1. ___________________________: $___________\n2. ___________________________: $___________\n3. ___________________________: $___________\n4. ___________________________: $___________\n5. ___________________________: $___________\n\nTotal deductions: $___________\n\n[ ] No deductions — full deposit returned."},
    {"position": 5, "title": "Balance & Return", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Original deposit:    $___________\nLess total deductions: ($___________)\nBalance returned:     $___________\n\n[ ] Check enclosed (Check #: ___________)\n[ ] Electronic transfer to: ___________\n[ ] No balance — full deposit applied to deductions.\n\nLandlord signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_MAINTENANCE_REQUEST_SECTIONS = [
    {"position": 1, "title": "Tenant & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "MAINTENANCE REQUEST FORM\n\nDate submitted: ___________\n\nTenant name: ___________________________  Phone: _______________\nEmail: _______________\nProperty address: ___________________________________________________________________________\nUnit: ___________"},
    {"position": 2, "title": "Issue Description", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Location of issue: _______________________________________________\nDescription of problem:\n___________________________________________________________________________\n___________________________________________________________________________\n___________________________________________________________________________\n\nHow long has this been an issue? _______________________________________________\nIs this an emergency? [ ] Yes  [ ] No"},
    {"position": 3, "title": "Priority Level", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Priority: [ ] Emergency (immediate health/safety risk)  [ ] Urgent (affecting habitability)  [ ] Routine\n\nEmergency examples: no heat, flooding, gas leak, electrical hazard, broken exterior door/lock."},
    {"position": 4, "title": "Access Authorization", "rcw_ref": "59.18.150", "rcw_summary": "Landlord must provide at least 2 days' advance notice before entering for non-emergency repairs, except when the tenant has abandoned the unit or in a true emergency.", "is_required": True, "body": "[ ] I authorize entry during my absence with proper notice (2 days' advance notice required by RCW 59.18.150).\n[ ] I require the landlord to contact me to schedule a time.\n\nPreferred contact for scheduling: _______________________________________________\nBest times for entry: _______________________________________________"},
    {"position": 5, "title": "Landlord Use Only", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "Date received: ___________\nAssigned to: ___________________________\nScheduled date: ___________\nWork completed: ___________\nResolution notes:\n___________________________________________________________________________\n\nLandlord/Agent signature: ___________________________  Date: __________"},
]

_WA_NOTICE_TO_ENTER_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": "59.18.150", "rcw_summary": "Landlord must give at least 2 days' advance written notice before entering for repairs, inspections, or showings. Emergency entry is allowed without prior notice.", "is_required": True, "body": "NOTICE TO ENTER\nWashington State — RCW 59.18.150\n\nDate of Notice: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], WA [ZIP]\n\nFROM: [Landlord/Agent Name]\nPhone: [Phone]"},
    {"position": 3, "title": "Entry Details", "rcw_ref": "59.18.150", "rcw_summary": "Entry must be at a reasonable time — generally between 8 AM and 9 PM unless agreed otherwise.", "is_required": True, "body": "Entry is scheduled for:\nDate: ___________\nTime: ___________ to ___________\n\nPerson(s) entering: ___________________________"},
    {"position": 4, "title": "Purpose of Entry", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Purpose of entry:\n[ ] Repairs or maintenance: _______________________________________________\n[ ] Inspection\n[ ] Property showing (prospective tenant/buyer)\n[ ] Pest inspection or treatment\n[ ] Other: _______________________________________________"},
    {"position": 5, "title": "Notice Language & Signature", "rcw_ref": "59.18.150", "rcw_summary": "Written notice must be provided at least 2 days in advance. The landlord may not abuse this right of access or use it to harass the tenant.", "is_required": True, "body": "This notice is provided at least TWO (2) DAYS in advance as required by RCW 59.18.150.\n\nIf you have questions or need to reschedule, please contact:\n___________________________  Phone: _______________\n\nLandlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________"},
]

_WA_RENT_INCREASE_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": "59.18.140", "rcw_summary": "For month-to-month tenancies, landlord must provide written notice at least 60 days before the rent increase takes effect. For increases of 10% or more, 180 days' notice is required.", "is_required": True, "body": "NOTICE OF RENT INCREASE\nWashington State — RCW 59.18.140\n\nDate of Notice: ___________"},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], WA [ZIP]\n\nFROM: [Landlord/Agent Name]\nAddress: [Landlord Address]\nPhone: [Phone]"},
    {"position": 3, "title": "Rent Change", "rcw_ref": "59.18.140", "rcw_summary": "Increases of 10% or more require 180 days' notice. All other increases require 60 days' notice.", "is_required": True, "body": "Current monthly rent: $___________\nNew monthly rent: $___________\nIncrease amount: $___________  Percentage increase: ___________%\n\nEffective date of new rent: ___________\n\nNotice period provided:\n[ ] 60 days (increase less than 10%)\n[ ] 180 days (increase of 10% or more — required by law)"},
    {"position": 4, "title": "Required Notice Language", "rcw_ref": "59.18.140", "rcw_summary": "Notice must be in writing and delivered at least 60 (or 180) days before the effective date.", "is_required": True, "body": "Please be advised that effective ___________, your monthly rent for the above property will increase to $___________.\n\nIf you do not wish to continue your tenancy at the new rent rate, you may terminate your month-to-month tenancy by providing 20 days' written notice before the end of your current rental period."},
    {"position": 5, "title": "Landlord Signature", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Landlord/Agent signature: ___________________________  Date: __________\nPrinted name: ___________________________\n\nMethod of delivery: [ ] Personal delivery  [ ] First class mail  [ ] Posted and mailed"},
]

_LATE_RENT_NOTICE_SECTIONS = [
    {"position": 1, "title": "Notice Header", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "LATE RENT NOTICE\n\nDate: ___________\n\nNote: This is a courtesy reminder only — not a formal eviction notice. For formal legal notice, use the 14-Day Notice to Pay or Vacate."},
    {"position": 2, "title": "Parties & Property", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "TO: [Tenant Name(s)]\nAddress: [Property Address]\nCity, State, ZIP: [City], [State] [ZIP]\n\nFROM: [Landlord/Agent Name]\nPhone: [Phone]"},
    {"position": 3, "title": "Amount Due", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Rent for the period of: ___________\nRent amount: $___________\nLate fee (if applicable): $___________\nTotal amount due: $___________\n\nOriginal due date: ___________\nCurrent date: ___________\nDays past due: ___________"},
    {"position": 4, "title": "Payment Instructions", "rcw_ref": None, "rcw_summary": None, "is_required": True, "body": "Please remit payment as soon as possible using one of the following methods:\n\n[ ] Check payable to: ___________________________\n[ ] Electronic transfer: ___________________________\n[ ] Other: ___________________________\n\nIf payment has already been sent, please disregard this notice."},
    {"position": 5, "title": "Contact", "rcw_ref": None, "rcw_summary": None, "is_required": False, "body": "If you are experiencing financial difficulty, please contact us promptly to discuss your situation.\n\nLandlord/Agent: ___________________________\nPhone: _______________  Email: _______________\n\nLandlord signature: ___________________________  Date: __________"},
]


TEMPLATE_LIBRARY = {
    "wa_lease": {
        "key": "wa_lease",
        "name": "WA Residential Lease Agreement",
        "description": "Full residential rental agreement with all RCW 59.18 required disclosures — parties, rent, security deposit, fire safety, mold, lead paint, and more.",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_LEASE_SECTIONS),
        "sections": _WA_LEASE_SECTIONS,
    },
    "wa_14day_notice": {
        "key": "wa_14day_notice",
        "name": "14-Day Notice to Pay or Vacate",
        "description": "Required first step before filing for eviction due to nonpayment of rent. Includes mandatory RCW 59.18.057 tenant rights language.",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_14DAY_NOTICE_SECTIONS),
        "sections": _WA_14DAY_NOTICE_SECTIONS,
    },
    "wa_move_in_checklist": {
        "key": "wa_move_in_checklist",
        "name": "Move-In Condition Checklist",
        "description": "Required by RCW 59.18.260 when collecting a security deposit. Documents pre-existing condition room by room at move-in; governs deductions at move-out.",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_MOVE_IN_CHECKLIST_SECTIONS),
        "sections": _WA_MOVE_IN_CHECKLIST_SECTIONS,
    },
    "wa_10day_comply": {
        "key": "wa_10day_comply",
        "name": "10-Day Notice to Comply or Vacate",
        "description": "Gives the tenant 10 days to cure a lease violation or vacate. Required before filing an unlawful detainer for a non-payment lease violation (RCW 59.12.030).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_10DAY_COMPLY_SECTIONS),
        "sections": _WA_10DAY_COMPLY_SECTIONS,
    },
    "wa_3day_vacate": {
        "key": "wa_3day_vacate",
        "name": "3-Day Notice to Vacate",
        "description": "Requires tenant to vacate within 3 days for waste, nuisance, or unlawful activity. No cure period required (RCW 59.12.030).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_3DAY_VACATE_SECTIONS),
        "sections": _WA_3DAY_VACATE_SECTIONS,
    },
    "wa_20day_terminate": {
        "key": "wa_20day_terminate",
        "name": "20-Day Notice to Terminate Tenancy",
        "description": "Terminates a month-to-month tenancy with 20 days' advance notice before the end of a rental period (RCW 59.18.200).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_20DAY_TERMINATE_SECTIONS),
        "sections": _WA_20DAY_TERMINATE_SECTIONS,
    },
    "wa_month_to_month": {
        "key": "wa_month_to_month",
        "name": "Month-to-Month Rental Agreement",
        "description": "Rolling monthly tenancy agreement for Washington state. Terminable by either party with 20 days' written notice.",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_MONTH_TO_MONTH_SECTIONS),
        "sections": _WA_MONTH_TO_MONTH_SECTIONS,
    },
    "lease_addendum": {
        "key": "lease_addendum",
        "name": "Lease Addendum",
        "description": "General addendum for attaching additional or modified terms to any existing lease or rental agreement.",
        "state": None,
        "county": None,
        "city": None,
        "section_count": len(_LEASE_ADDENDUM_SECTIONS),
        "sections": _LEASE_ADDENDUM_SECTIONS,
    },
    "wa_move_out_checklist": {
        "key": "wa_move_out_checklist",
        "name": "Move-Out Condition Checklist",
        "description": "Documents unit condition at move-out. Supports any security deposit deductions; must accompany itemized statement within 21 days (RCW 59.18.280).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_MOVE_OUT_CHECKLIST_SECTIONS),
        "sections": _WA_MOVE_OUT_CHECKLIST_SECTIONS,
    },
    "wa_deposit_return": {
        "key": "wa_deposit_return",
        "name": "Security Deposit Return Letter",
        "description": "Itemizes any deductions from the security deposit and returns the balance. Must be sent within 21 days of move-out (RCW 59.18.280).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_DEPOSIT_RETURN_SECTIONS),
        "sections": _WA_DEPOSIT_RETURN_SECTIONS,
    },
    "maintenance_request": {
        "key": "maintenance_request",
        "name": "Maintenance Request Form",
        "description": "Tenant-facing form to submit repair or maintenance requests, with access authorization and priority level.",
        "state": None,
        "county": None,
        "city": None,
        "section_count": len(_MAINTENANCE_REQUEST_SECTIONS),
        "sections": _MAINTENANCE_REQUEST_SECTIONS,
    },
    "wa_notice_to_enter": {
        "key": "wa_notice_to_enter",
        "name": "Notice to Enter",
        "description": "Written notice to tenant of landlord entry for repairs, inspection, or showings. 2 days' advance notice required by RCW 59.18.150.",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_NOTICE_TO_ENTER_SECTIONS),
        "sections": _WA_NOTICE_TO_ENTER_SECTIONS,
    },
    "wa_rent_increase": {
        "key": "wa_rent_increase",
        "name": "Rent Increase Notice",
        "description": "Formal notice of a rent increase. Washington requires 60 days' notice for increases under 10%, and 180 days for increases of 10% or more (RCW 59.18.140).",
        "state": "WA",
        "county": None,
        "city": None,
        "section_count": len(_WA_RENT_INCREASE_SECTIONS),
        "sections": _WA_RENT_INCREASE_SECTIONS,
    },
    "late_rent_notice": {
        "key": "late_rent_notice",
        "name": "Late Rent Notice",
        "description": "Courtesy reminder that rent is past due. Not a formal eviction notice — use the 14-Day Notice to Pay or Vacate for legal proceedings.",
        "state": None,
        "county": None,
        "city": None,
        "section_count": len(_LATE_RENT_NOTICE_SECTIONS),
        "sections": _LATE_RENT_NOTICE_SECTIONS,
    },
}


def get_template_library() -> list:
    """Return library metadata (no section bodies) for display in the UI."""
    return [
        {k: v for k, v in entry.items() if k != "sections"}
        for entry in TEMPLATE_LIBRARY.values()
    ]


def create_from_library(library_key: str, name: str = None,
                        description: str = None,
                        username: str = None) -> dict | None:
    """Instantiate a new template from a library key."""
    entry = TEMPLATE_LIBRARY.get(library_key)
    if not entry:
        return None
    tid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO doc_templates (id, name, description, state, county, city, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (tid, name or entry["name"],
                 description or entry["description"],
                 entry.get("state"), entry.get("county"), entry.get("city"),
                 username),
            )
            for s in entry["sections"]:
                sid = str(uuid.uuid4())
                cur.execute(
                    """
                    INSERT INTO doc_template_sections
                        (id, template_id, position, title, body, rcw_ref, rcw_summary, is_required)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (sid, tid, s["position"], s["title"], s["body"],
                     s.get("rcw_ref"), s.get("rcw_summary"), s["is_required"]),
                )
    return get_doc_template(tid)


def get_doc_templates() -> list:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.name, t.description, t.state, t.county, t.city,
                       t.updated_by, t.created_at, t.updated_at,
                       COUNT(s.id) AS section_count
                FROM doc_templates t
                LEFT JOIN doc_template_sections s ON s.template_id = t.id
                GROUP BY t.id
                ORDER BY t.created_at
                """
            )
            return [dict(r) for r in cur.fetchall()]


def get_doc_template(tid: str) -> dict | None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, description, state, county, city, updated_by, created_at, updated_at FROM doc_templates WHERE id = %s",
                (tid,),
            )
            row = cur.fetchone()
            if not row:
                return None
            tmpl = dict(row)
            cur.execute(
                """
                SELECT id, position, title, body, rcw_ref, rcw_summary, is_required
                FROM doc_template_sections
                WHERE template_id = %s
                ORDER BY position
                """,
                (tid,),
            )
            tmpl["sections"] = [dict(r) for r in cur.fetchall()]
            return tmpl


def create_doc_template(name: str, description: str = None,
                        state: str = None, county: str = None,
                        city: str = None, prefill: bool = True,
                        username: str = None) -> dict:
    tid = str(uuid.uuid4())
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO doc_templates (id, name, description, state, county, city, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (tid, name, description or None, state or None, county or None, city or None, username),
            )
            for s in _WA_LEASE_SECTIONS:
                sid = str(uuid.uuid4())
                cur.execute(
                    """
                    INSERT INTO doc_template_sections
                        (id, template_id, position, title, body, rcw_ref, rcw_summary, is_required)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        sid, tid, s["position"], s["title"],
                        s["body"] if prefill else "",
                        s.get("rcw_ref"), s.get("rcw_summary"), s["is_required"],
                    ),
                )
    return get_doc_template(tid)


def update_doc_template(tid: str, name: str, description: str = None,
                        state: str = None, county: str = None,
                        city: str = None, username: str = None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE doc_templates SET name=%s, description=%s, state=%s, county=%s, city=%s, updated_by=%s, updated_at=NOW() WHERE id=%s",
                (name, description or None, state or None, county or None, city or None, username, tid),
            )
            return cur.rowcount > 0


def update_doc_section_body(sid: str, body: str, username: str = None) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE doc_template_sections SET body=%s WHERE id=%s",
                (body, sid),
            )
            updated = cur.rowcount > 0
            if updated:
                cur.execute(
                    """
                    UPDATE doc_templates SET updated_at=NOW(), updated_by=%s
                    WHERE id = (SELECT template_id FROM doc_template_sections WHERE id=%s)
                    """,
                    (username, sid),
                )
            return updated


def delete_doc_template(tid: str) -> bool:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM doc_templates WHERE id = %s", (tid,))
            return cur.rowcount > 0


def seed_wa_lease_template() -> None:
    """Create the WA Residential Lease template from the library if no templates exist."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM doc_templates")
            if cur.fetchone()["n"] > 0:
                return
    create_from_library("wa_lease")


def get_task_summary_by_property() -> dict:
    """Returns {property_number: [{name, next_due, days_until, status}, ...]} sorted by urgency."""
    today = date.today()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    t.id,
                    pi.property_number,
                    pi.name AS item_name,
                    t.name,
                    t.next_due::DATE AS next_due_date
                FROM item_tasks t
                JOIN property_items pi ON pi.id = t.item_id
                ORDER BY pi.property_number, t.next_due::DATE
                """
            )
            result = {}
            for r in cur.fetchall():
                days = (r['next_due_date'] - today).days
                if days < 0:
                    status = 'overdue'
                elif days <= 7:
                    status = 'due_soon'
                elif days <= 30:
                    status = 'due_month'
                else:
                    status = 'ok'
                entry = {
                    'id': r['id'],
                    'name': r['name'],
                    'item_name': r['item_name'],
                    'next_due': r['next_due_date'].isoformat(),
                    'days_until': days,
                    'status': status,
                }
                result.setdefault(r['property_number'], []).append(entry)
            return result
