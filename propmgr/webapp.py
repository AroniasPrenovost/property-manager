"""Simple local web UI: dashboard, per-property detail, review queue, Excel export."""
import base64
import io
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta
from threading import Lock

from flask import (Flask, abort, flash, jsonify, redirect,
                   render_template, request, send_file, send_from_directory,
                   session, url_for)
from markupsafe import Markup

from . import config, db, export_excel, storage

# ---------------------------------------------------------------------------
# Brute-force login protection
# Tracks failed attempts per IP. After _MAX_ATTEMPTS failures within the
# rolling window, the IP is locked out for _LOCKOUT_SECONDS.
# ---------------------------------------------------------------------------
_MAX_ATTEMPTS   = 4
_LOCKOUT_SECONDS = 300  # 5 minutes

_login_attempts: dict[str, list[datetime]] = defaultdict(list)
_login_lock = Lock()

_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _parse_aliases(raw):
    """Split a comma/newline-separated aliases field into a clean list."""
    return [a.strip() for a in (raw or "").replace("\n", ",").split(",") if a.strip()]


def _parse_money(raw) -> float | None:
    """Parse a form money field to float, returning None for blank/invalid."""
    v = (raw or "").strip()
    try:
        return float(v) if v else None
    except ValueError:
        return None


_VALID_TABS = {"info", "rental", "receipts", "documents", "items", "vendors"}


def _back_to_prop(prop, default_tab=None):
    """Redirect back to a property detail page, restoring the active tab."""
    if not prop:
        return redirect(url_for("index"))
    tab = request.form.get("_tab", default_tab or "")
    base = url_for("property_detail", prop=prop)
    return redirect(base + ("#" + tab if tab in _VALID_TABS else ""))


def create_app() -> Flask:
    app = Flask(__name__,
                template_folder=str(config.BASE_DIR / "templates"),
                static_folder=str(config.BASE_DIR / "static"))
    _secret = os.environ.get("SECRET_KEY", "")
    if not _secret:
        import sys as _sys
        print("WARNING: SECRET_KEY not set — sessions are insecure. Set SECRET_KEY in .env or Railway.", file=_sys.stderr)
        _secret = "property-manager-local"
    app.secret_key = _secret

    db.init_schema()
    storage.seed_wa_lease_template()

    # Build user table from env vars: APP_USER_1_NAME / APP_USER_1_PASS (slots 1–3)
    _USERS = {}
    for _i in ("1", "2", "3"):
        _n = os.environ.get(f"APP_USER_{_i}_NAME", "").strip()
        _p = os.environ.get(f"APP_USER_{_i}_PASS", "").strip()
        if _n and _p:
            _USERS[_n] = _p

    _AUTH_ENABLED = bool(_USERS)

    _PUBLIC_ENDPOINTS = {"login", "logout", "health", "static"}

    def _audit(action, entity_type, entity_id=None, prop=None, details=None):
        storage.log_audit(action, entity_type, entity_id, prop=prop,
                          details=details, username=session.get("username"))

    @app.before_request
    def require_login():
        if not _AUTH_ENABLED:
            return
        if request.endpoint in _PUBLIC_ENDPOINTS:
            return
        if not session.get("logged_in") or not session.get("username"):
            session.clear()
            return redirect(url_for("login", next=request.path))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not _AUTH_ENABLED:
            return redirect(url_for("index"))

        ip = request.remote_addr or "unknown"

        # Check lockout before processing the form
        with _login_lock:
            cutoff = datetime.now() - timedelta(seconds=_LOCKOUT_SECONDS)
            _login_attempts[ip] = [t for t in _login_attempts[ip] if t > cutoff]
            locked = len(_login_attempts[ip]) >= _MAX_ATTEMPTS

        if locked:
            remaining = int((_login_attempts[ip][0] + timedelta(seconds=_LOCKOUT_SECONDS) - datetime.now()).total_seconds())
            flash(f"Too many failed attempts. Try again in {max(remaining, 1)} seconds.")
            return render_template("login.html", next=request.args.get("next", ""), locked=True)

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if _USERS.get(username) == password:
                with _login_lock:
                    _login_attempts.pop(ip, None)
                session["logged_in"] = True
                session["username"] = username
                next_url = request.form.get("next", "").strip()
                # Reject any absolute or protocol-relative URLs to prevent open redirect
                if next_url and (next_url.startswith("//") or "://" in next_url):
                    next_url = ""
                return redirect(next_url or url_for("index"))
            with _login_lock:
                _login_attempts[ip].append(datetime.now())
                remaining_attempts = _MAX_ATTEMPTS - len(_login_attempts[ip])
            if remaining_attempts <= 0:
                flash(f"Too many failed attempts. Try again in {_LOCKOUT_SECONDS // 60} minutes.")
            else:
                flash(f"Incorrect username or password. {remaining_attempts} attempt{'s' if remaining_attempts != 1 else ''} remaining.")
        return render_template("login.html", next=request.args.get("next", ""), locked=False)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.template_filter("money")
    def money(v):
        try:
            return f"${float(v):,.2f}"
        except (ValueError, TypeError):
            return "—"

    @app.template_filter("fmt_date")
    def fmt_date(v):
        if not v:
            return "—"
        try:
            from datetime import date as _date
            return _date.fromisoformat(str(v)).strftime("%b %-d, %Y")
        except (ValueError, TypeError):
            return str(v)

    @app.template_filter("item_age")
    def item_age(purchase_date):
        if not purchase_date:
            return None
        try:
            from datetime import date as _date
            bought = _date.fromisoformat(str(purchase_date))
            today  = _date.today()
            if bought > today:
                return None
            years  = today.year - bought.year - ((today.month, today.day) < (bought.month, bought.day))
            months = (today.month - bought.month - (today.day < bought.day)) % 12
            if years == 0 and months == 0:
                days = (today - bought).days
                return f"{days}d old" if days > 0 else "new"
            if years == 0:
                return f"{months}mo old"
            if months == 0:
                return f"{years}yr old"
            return f"{years}yr {months}mo old"
        except (ValueError, TypeError):
            return None

    @app.template_filter("ts_fmt")
    def ts_fmt(v):
        if v is None:
            return "—"
        if hasattr(v, "strftime"):
            return v.strftime("%b %d, %Y %I:%M %p")
        return str(v)

    @app.context_processor
    def inject_globals():
        _now = datetime.now()
        return {
            "now_year": _now.year,
            "now_date": _now.strftime("%B %-d, %Y"),
            "global_review_count": len(storage.needs_review_records()),
            "property_statuses": storage.PROPERTY_STATUSES,
        }

    def _current_year() -> str:
        years = storage.available_years()
        req = request.args.get("year")
        return req if req in years else years[0]

    # ---- Dashboard ------------------------------------------------------
    @app.route("/")
    def index():
        year = _current_year()
        summary = storage.year_summary(year)
        review_count = len(storage.needs_review_records())
        grand_total = storage.sum_amounts(e["total"] for e in summary.values())
        reg = storage.load_registry()
        counts = {}
        for r in storage.all_records():
            p = str(r.get("property_number") or "_unknown")
            counts[p] = counts.get(p, 0) + 1
        props = sorted(reg.items(), key=lambda kv: kv[0])
        today = datetime.now()
        today_date = today.date()
        curr_year = today.strftime("%Y")
        curr_month = today.strftime("%Y-%m")
        rent_this_month = storage.get_month_rent_summary(curr_year, curr_month)
        rent_tracked = storage.get_rent_tracked_properties()
        shells = storage.get_shells()
        # Compute days until lease expiry for each property (None = no date set)
        from datetime import date as _date
        lease_days = {}
        for num, info in props:
            le = info.get("lease_end")
            if le:
                try:
                    lease_days[num] = (_date.fromisoformat(le) - today_date).days
                except ValueError:
                    pass
        # Group props by shell; preserve sort order within each group
        grouped = {s["id"]: {"shell": s, "props": []} for s in shells}
        ungrouped = []
        for num, info in props:
            sid = info.get("shell_id")
            if sid and sid in grouped:
                grouped[sid]["props"].append((num, info))
            else:
                ungrouped.append((num, info))
        return render_template(
            "index.html",
            year=year, years=storage.available_years(),
            summary=summary, categories=storage.category_names(),
            grand_total=grand_total, review_count=review_count,
            props=props, counts=counts,
            rent_this_month=rent_this_month,
            rent_tracked=rent_tracked,
            day_of_month=today.day,
            shells=shells, grouped=grouped, ungrouped=ungrouped,
            task_summary=storage.get_task_summary_by_property(),
            lease_days=lease_days,
        )

    # ---- Property detail ------------------------------------------------
    @app.route("/property/<prop>")
    def property_detail(prop):
        year = _current_year()
        _do_assessor_fetch(prop)
        entry = storage.get_property(prop) or {}
        totals = storage.year_summary(year).get(prop, {})
        rent = storage.load_rent_year(prop, year)
        tenants = storage.get_tenants(prop)
        rent_history = storage.get_rent_history(prop)
        current_rate = storage.get_current_rent_rate(prop)
        mortgage = storage.get_mortgage(prop)
        items = storage.get_items(prop)
        shells = storage.get_shells()
        all_vendors = storage.get_vendors()
        prop_vendors = storage.get_property_vendors(prop)
        receipts_count = storage.count_receipts_year(prop, year)
        city = (entry.get("city") or "").strip().lower()
        _PIERCE_CITIES = {"tacoma","puyallup","lakewood","gig harbor","university place",
                          "fife","sumner","bonney lake","buckley","ruston","fircrest",
                          "steilacoom","dupont","milton","orting","eatonville"}
        _KING_CITIES   = {"seattle","bellevue","redmond","kirkland","renton","kent",
                          "sammamish","issaquah","mercer island","shoreline","burien",
                          "tukwila","des moines","seatac","sea-tac","newcastle",
                          "covington","maple valley","bothell","kenmore","woodinville","duvall"}
        if city in _PIERCE_CITIES:
            assessor_county = "Pierce County"
            assessor_source_url = "https://www.piercecountywa.gov/572/Property-Tax"
        elif city in _KING_CITIES:
            assessor_county = "King County"
            assessor_source_url = "https://kingcounty.gov/en/dept/assessor/buildings-and-property/real-property"
        else:
            assessor_county = None
            assessor_source_url = None
        return render_template(
            "property.html",
            prop=prop, entry=entry, year=year, years=storage.available_years(),
            receipts_count=receipts_count, totals=totals,
            categories=storage.category_names(),
            rent=rent, tenants=tenants,
            rent_history=rent_history, current_rate=current_rate,
            mortgage=mortgage, items=items, shells=shells,
            all_vendors=all_vendors, prop_vendors=prop_vendors,
            assessor_county=assessor_county, assessor_source_url=assessor_source_url,
        )

    @app.route("/property/<prop>/tab/items")
    def property_items_tab(prop):
        if not storage.get_property(prop):
            abort(404)
        items = storage.get_items(prop)
        all_svc = storage.get_all_item_service(prop)
        all_vnd = storage.get_all_item_vendors(prop)
        all_tsk = storage.get_all_item_tasks(prop)
        for a in items:
            a["service"] = all_svc.get(a["id"], [])
            a["vendors"] = all_vnd.get(a["id"], [])
            a["tasks"]   = all_tsk.get(a["id"], [])
            svc_total = sum(float(s["cost"] or 0) for s in a["service"])
            purchase  = float(a.get("cost") or 0)
            a["service_cost_total"] = svc_total if svc_total else None
            a["total_cost"]         = (purchase + svc_total) or None
        from datetime import date as _date
        return render_template("_tab_items.html", prop=prop, items=items,
                               all_vendors=storage.get_vendors(),
                               today=_date.today().isoformat())

    @app.route("/property/<prop>/tab/receipts")
    def property_receipts_tab(prop):
        if not storage.get_property(prop):
            abort(404)
        year = request.args.get("year", _current_year())
        records = sorted(storage.load_year(prop, year),
                         key=lambda r: r.get("receipt_date") or "", reverse=True)
        totals = storage.year_summary(year).get(prop, {})
        return render_template("_tab_receipts.html", prop=prop, year=year,
                               records=records, totals=totals,
                               categories=storage.category_names())

    @app.route("/property/<prop>/tab/documents")
    def property_documents_tab(prop):
        prop_entry = storage.get_property(prop)
        if not prop_entry:
            abort(404)
        all_templates = storage.get_doc_templates()
        p_state  = (prop_entry.get("state")  or "").strip().upper()
        p_county = (prop_entry.get("county") or "").strip().lower()
        p_city   = (prop_entry.get("city")   or "").strip().lower()
        def _match_score(t):
            ts  = (t.get("state")  or "").strip().upper()
            tc  = (t.get("county") or "").strip().lower()
            tci = (t.get("city")   or "").strip().lower()
            if ts and ts != p_state:
                return -1
            if tc and tc != p_county:
                return -1
            if tci and tci != p_city:
                return -1
            return bool(ts) + bool(tc) + bool(tci)
        templates = sorted(
            [t for t in all_templates if _match_score(t) >= 0],
            key=_match_score, reverse=True,
        )
        loc_parts = [p for p in [p_state, p_county.title(), p_city.title()] if p]
        location_label = " · ".join(loc_parts) if loc_parts else None
        return render_template("_tab_documents.html", prop=prop,
                               templates=templates,
                               location_label=location_label)

    @app.route("/property/<prop>/template/<tid>/generate")
    def generate_doc_from_template(prop, tid):
        entry = storage.get_property(prop)
        if not entry:
            abort(404)
        tmpl = storage.get_doc_template(tid)
        if not tmpl:
            abort(404)
        tenants = storage.get_tenants(prop)
        sections = _apply_property_subs(tmpl["sections"], entry, tenants)
        filled = {**tmpl, "sections": sections}
        return render_template("doc_template_print.html", tmpl=filled,
                               prop=prop, prop_entry=entry)

    def _apply_property_subs(sections: list, entry: dict, tenants: list) -> list:
        full_address = storage.format_address(entry)
        owner = (entry.get("owner") or "").strip()
        tenant_names = ", ".join(t["name"] for t in tenants if t.get("name"))

        subs = {}
        if full_address:
            subs["[Full Street Address, City, State, ZIP]"] = full_address
        if owner:
            subs["[Full Name or Entity]"] = owner
        if tenant_names:
            subs["[Full Name(s)]"] = tenant_names

        if not subs:
            return sections

        result = []
        for s in sections:
            body = s.get("body", "")
            for placeholder, value in subs.items():
                body = body.replace(placeholder, value)
            result.append({**s, "body": body})
        return result

    # ---- Properties (redirects to dashboard — list lives there now) --------
    @app.route("/properties")
    def properties():
        return redirect(url_for("index"))

    @app.route("/properties/add", methods=["POST"])
    def add_property():
        f = request.form
        # Match how receipts store the number: digits only.
        number = "".join(ch for ch in (f.get("number") or "") if ch.isdigit())
        if not number:
            flash("Enter the property number (digits) the manager writes on receipts.")
            return redirect(url_for("index"))
        existed = storage.get_property(number) is not None
        # Blank fields mean "leave unchanged" here (None), so re-adding an
        # existing number never wipes its saved fields. Clearing is done from
        # the per-row Edit form instead.
        lat = lng = None
        raw_lat = (f.get("lat") or "").strip()
        raw_lng = (f.get("lng") or "").strip()
        if raw_lat and raw_lng:
            try:
                lat = float(raw_lat)
                lng = float(raw_lng)
            except ValueError:
                flash("Invalid coordinates — latitude and longitude must be numbers.")
                return redirect(url_for("index"))
        storage.update_property(number,
                                address=f.get("address") or None,
                                city=f.get("city") or None,
                                county=f.get("county") or None,
                                state=f.get("state") or None,
                                zip=f.get("zip") or None,
                                owner=f.get("owner") or None,
                                notes=f.get("notes") or None,
                                status=f.get("status") or None,
                                lat=lat, lng=lng)
        _audit("update_property" if existed else "add_property",
                          "property", number, prop=number,
                          details={"address": f.get("address"), "owner": f.get("owner")})
        flash(f"Property #{number} {'updated' if existed else 'added'}.")
        return redirect(url_for("index"))

    @app.route("/properties/<prop>/delete", methods=["POST"])
    def remove_property(prop):
        if storage.delete_property(prop):
            _audit("delete_property", "property", prop, prop=prop)
            flash(f"Property #{prop} removed from the list.")
        else:
            flash(f"Property #{prop} not found.")
        return redirect(url_for("index"))

    # ---- Receipts (review queue + categories) ---------------------------
    @app.route("/receipts")
    def receipts_page():
        records = storage.needs_review_records()
        records.sort(key=lambda r: r.get("scanned_at") or "", reverse=True)
        data = storage.load_categories()
        return render_template("receipts.html",
                               records=records,
                               categories=data["categories"],
                               category_names=storage.category_names(),
                               fallback=data.get("fallback"))

    # ---- Audit log ------------------------------------------------------
    _ACTION_LABELS = {
        "confirm_receipt":  "Receipt Confirmed",
        "update_receipt":   "Receipt Updated",
        "delete_receipt":   "Receipt Deleted",
        "add_property":     "Property Added",
        "update_property":  "Property Updated",
        "delete_property":  "Property Deleted",
        "add_category":     "Category Added",
        "update_category":  "Category Updated",
        "delete_category":  "Category Deleted",
        "update_fallback":  "Fallback Updated",
        "add_rent_entry":    "Payment Recorded",
        "delete_rent_entry": "Payment Entry Deleted",
        "save_rent":         "Rent Saved",
        "delete_rent":       "All Month Payments Deleted",
        "add_tenant":       "Tenant Added",
        "update_tenant":    "Tenant Updated",
        "delete_tenant":    "Tenant Deleted",
        "add_rent_rate":    "Rent Rate Added",
        "delete_rent_rate": "Rent Rate Deleted",
        "save_mortgage":        "Mortgage Saved",
        "delete_mortgage":      "Mortgage Removed",
        "add_item":             "Item Added",
        "update_item":          "Item Updated",
        "delete_item":          "Item Deleted",
        "add_item_service":     "Service Record Added",
        "delete_item_service":  "Service Record Deleted",
        "add_item_task":        "Task Reminder Added",
        "update_item_task":     "Task Reminder Updated",
        "complete_item_task":   "Task Marked Complete",
        "delete_item_task":     "Task Reminder Deleted",
        "add_shell":            "Shell Added",
        "update_shell":         "Shell Updated",
        "delete_shell":         "Shell Deleted",
        "add_vendor":           "Vendor Added",
        "update_vendor":        "Vendor Updated",
        "delete_vendor":        "Vendor Deleted",
        "tag_property_vendor":   "Vendor Tagged to Property",
        "untag_property_vendor": "Vendor Removed from Property",
        "tag_item_vendor":       "Vendor Tagged to Item",
        "untag_item_vendor":     "Vendor Removed from Item",
        "create_doc_template":   "Document Template Created",
        "update_doc_template":   "Document Template Renamed",
        "delete_doc_template":   "Document Template Deleted",
        "update_doc_section":    "Template Section Saved",
    }
    _TYPE_LABELS = {
        "receipt":      "Receipt",
        "property":     "Property",
        "category":     "Category",
        "rent":         "Rent",
        "rent_rate":    "Rent Rate",
        "tenant":       "Tenant",
        "mortgage":     "Mortgage",
        "item":         "Item",
        "item_service": "Service Record",
        "item_task":    "Task Reminder",
        "vacancy":      "Vacancy",
        "shell":        "Shell",
        "vendor":       "Vendor",
        "doc_template": "Document Template",
    }
    _AUDIT_LIMIT = 500

    @app.route("/audit")
    def audit_page():
        entity_type = request.args.get("entity_type") or None
        prop        = (request.args.get("prop") or "").strip() or None
        date_from   = request.args.get("date_from") or None
        date_to     = request.args.get("date_to") or None
        rows = storage.get_audit_log(entity_type=entity_type, prop=prop,
                                     date_from=date_from, date_to=date_to,
                                     limit=_AUDIT_LIMIT)
        return render_template(
            "audit.html",
            rows=rows,
            filters={"entity_type": entity_type, "prop": prop,
                     "date_from": date_from, "date_to": date_to},
            any_filter=any([entity_type, prop, date_from, date_to]),
            action_labels=_ACTION_LABELS,
            type_labels=_TYPE_LABELS,
            limit=_AUDIT_LIMIT,
        )

    # Legacy redirects so old bookmarks keep working
    @app.route("/categories")
    def categories_page():
        return redirect(url_for("receipts_page") + "?tab=categories")

    @app.route("/review")
    def review():
        return redirect(url_for("receipts_page"))

    @app.route("/categories/add", methods=["POST"])
    def add_category():
        f = request.form
        name = (f.get("name") or "").strip().lower()
        if not name:
            flash("Enter a category name.")
            return redirect(url_for("receipts_page") + "?tab=categories")
        existed = name in [c["name"].lower() for c in storage.load_categories()["categories"]]
        storage.add_or_update_category(name, _parse_aliases(f.get("aliases")))
        _audit("update_category" if existed else "add_category",
                          "category", name,
                          details={"aliases": f.get("aliases")})
        flash(f"Category '{name}' {'updated' if existed else 'added'}.")
        return redirect(url_for("receipts_page") + "?tab=categories")

    @app.route("/categories/<name>/update", methods=["POST"])
    def update_category(name):
        storage.add_or_update_category(name, _parse_aliases(request.form.get("aliases")))
        _audit("update_category", "category", name,
                          details={"aliases": request.form.get("aliases")})
        flash(f"Category '{name}' updated.")
        return redirect(url_for("receipts_page") + "?tab=categories")

    @app.route("/categories/<name>/delete", methods=["POST"])
    def delete_category(name):
        if storage.delete_category(name):
            _audit("delete_category", "category", name)
            flash(f"Category '{name}' removed.")
        else:
            flash(f"Category '{name}' not found.")
        return redirect(url_for("receipts_page") + "?tab=categories")

    @app.route("/categories/fallback", methods=["POST"])
    def set_category_fallback():
        fallback_val = request.form.get("fallback")
        storage.set_category_fallback(fallback_val)
        _audit("update_fallback", "category", fallback_val or "none",
                          details={"fallback": fallback_val})
        flash("Catch-all category updated.")
        return redirect(url_for("receipts_page") + "?tab=categories")

    # ---- Mutations ------------------------------------------------------
    @app.route("/receipt/<rid>/update", methods=["POST"])
    def update_receipt(rid):
        f = request.form
        amount = f.get("amount", "").strip()
        try:
            amount_val = round(float(amount), 2) if amount else None
        except ValueError:
            amount_val = None

        receipt_date = (f.get("receipt_date") or "").strip() or None
        fields = {
            "property_number": (f.get("property_number") or "").strip() or None,
            "category": (f.get("category") or "").strip() or None,
            "amount": amount_val,
            "vendor": (f.get("vendor") or "").strip() or None,
            "receipt_date": receipt_date,
            "notes": (f.get("notes") or "").strip(),
            "edited": True,
        }
        # Tax year: derive from the date when we have one (the date wins), else
        # fall back to the explicit "Tax year" field the user can set by hand.
        if receipt_date and receipt_date[:4].isdigit():
            fields["year"] = receipt_date[:4]
        elif (f.get("tax_year") or "").strip().isdigit():
            fields["year"] = f.get("tax_year").strip()
        # "confirm" button clears the review flag.
        if f.get("action") == "confirm":
            fields["needs_review"] = False
            fields["review_reasons"] = []
        if storage.update_receipt(rid, fields) is None:
            flash("Receipt not found.")
        else:
            action = "confirm_receipt" if f.get("action") == "confirm" else "update_receipt"
            prop_num = fields.get("property_number")
            log_detail = {}
            for k in ("property_number", "category", "vendor", "receipt_date"):
                if fields.get(k):
                    log_detail[k] = str(fields[k])
            if fields.get("amount") is not None:
                log_detail["amount"] = str(fields["amount"])
            _audit(action, "receipt", rid, prop=prop_num,
                              details=log_detail or None)
            flash("Receipt updated.")
        return redirect(request.referrer or url_for("receipts_page"))

    # ---- Rent payments --------------------------------------------------
    @app.route("/property/<prop>/rent", methods=["POST"])
    def save_rent(prop):
        f = request.form
        month = (f.get("month") or "").strip()
        if not month or not _MONTH_RE.match(month):
            flash("Invalid month (expected YYYY-MM).")
            return redirect(url_for("property_detail", prop=prop))
        year = month[:4]
        amount_raw = (f.get("amount") or "").strip()
        try:
            amount = round(float(amount_raw), 2) if amount_raw else None
        except ValueError:
            flash("Invalid amount.")
            return _back_to_prop(prop, "rental")
        if amount is None:
            flash("Amount is required.")
            return _back_to_prop(prop, "rental")
        entry = storage.add_rent_entry(
            prop, year, month,
            amount=amount,
            date_received=(f.get("date_received") or "").strip() or None,
            format_=(f.get("format") or "").strip() or None,
            late=f.get("late") == "1",
            notes=(f.get("notes") or "").strip() or None,
        )
        _audit("add_rent_entry", "rent", f"{prop}/{month}", prop=prop,
               details={"month": month, "amount": str(amount),
                        "notes": entry.get("notes")})
        flash("Payment recorded.")
        return _back_to_prop(prop, "rental")

    @app.route("/property/<prop>/rent/entry/<eid>/delete", methods=["POST"])
    def delete_rent_entry(prop, eid):
        if storage.delete_rent_entry(eid):
            _audit("delete_rent_entry", "rent", eid, prop=prop,
                   details={"entry_id": eid})
            flash("Payment entry deleted.")
        else:
            flash("Entry not found.")
        return _back_to_prop(prop, "rental")

    @app.route("/property/<prop>/rent/<month>/delete", methods=["POST"])
    def delete_rent(prop, month):
        if not _MONTH_RE.match(month):
            abort(400)
        year = month[:4]
        if storage.delete_rent(prop, year, month):
            _audit("delete_rent", "rent", f"{prop}/{month}", prop=prop,
                              details={"month": month})
            flash("All payment entries for this month deleted.")
        else:
            flash("No entries found for this month.")
        return _back_to_prop(prop, "rental")

    # ---- Rent rate history ----------------------------------------------
    @app.route("/property/<prop>/rent-rate/add", methods=["POST"])
    def add_rent_rate(prop):
        f = request.form
        raw = (f.get("monthly_amount") or "").strip()
        try:
            amount = round(float(raw), 2)
        except ValueError:
            flash("Enter a valid monthly amount.")
            return _back_to_prop(prop, "rental")
        effective_date = (f.get("effective_date") or "").strip()
        if not effective_date:
            flash("Enter an effective date.")
            return _back_to_prop(prop, "rental")
        storage.add_rent_rate(prop, amount, effective_date,
                              (f.get("notes") or "").strip())
        _audit("add_rent_rate", "rent_rate", f"{prop}/{effective_date}", prop=prop,
                          details={"monthly_amount": str(amount), "effective_date": effective_date})
        flash("Rent rate saved.")
        return _back_to_prop(prop, "rental")

    @app.route("/rent-rate/<rid>/delete", methods=["POST"])
    def delete_rent_rate(rid):
        if storage.delete_rent_rate(rid):
            _audit("delete_rent_rate", "rent_rate", rid)
            flash("Rent rate entry removed.")
        else:
            flash("Rent rate entry not found.")
        return redirect(request.referrer or url_for("index"))  # called from rent tab, referrer works

    # ---- Tenants --------------------------------------------------------
    @app.route("/property/<prop>/tenants/add", methods=["POST"])
    def add_tenant(prop):
        f = request.form
        tenant = storage.add_tenant(
            prop,
            name=(f.get("name") or "").strip(),
            phone=(f.get("phone") or "").strip(),
            email=(f.get("email") or "").strip(),
        )
        _audit("add_tenant", "tenant", tenant["id"], prop=prop,
                          details={"name": f.get("name")})
        flash("Tenant added.")
        return _back_to_prop(prop, "rental")

    @app.route("/tenant/<tid>/update", methods=["POST"])
    def update_tenant(tid):
        f = request.form
        storage.update_tenant(
            tid,
            name=(f.get("name") or "").strip(),
            phone=(f.get("phone") or "").strip(),
            email=(f.get("email") or "").strip(),
        )
        _audit("update_tenant", "tenant", tid,
                          details={"name": f.get("name")})
        flash("Tenant updated.")
        return _back_to_prop(storage.get_tenant_prop(tid) or "", "tenants")

    @app.route("/tenant/<tid>/delete", methods=["POST"])
    def delete_tenant(tid):
        prop = storage.get_tenant_prop(tid)
        if storage.delete_tenant(tid):
            _audit("delete_tenant", "tenant", tid, prop=prop)
            flash("Tenant removed.")
        else:
            flash("Tenant not found.")
        return _back_to_prop(prop or "", "tenants")

    @app.route("/receipt/<rid>/delete", methods=["POST"])
    def delete_receipt(rid):
        rec, prop_num, _year = storage.find_receipt(rid)
        if storage.delete_receipt(rid):
            _audit("delete_receipt", "receipt", rid, prop=prop_num,
                              details={"property_number": prop_num} if prop_num else None)
            flash("Receipt deleted.")
        else:
            flash("Receipt not found.")
        return redirect(request.referrer or url_for("index"))

    @app.route("/property/<prop>/update", methods=["POST"])
    def update_property(prop):
        f = request.form
        kwargs = dict(
            address=f.get("address", ""),
            city=f.get("city", ""),
            county=f.get("county") or None,
            state=f.get("state", ""),
            zip=f.get("zip", ""),
            owner=f.get("owner", ""),
            notes=f.get("notes", ""),
            status=f.get("status") or None,
        )
        # Lease fields are only submitted from the property detail form, not the
        # dashboard edit panel — check presence to avoid wiping them on dashboard saves.
        if "lease_start" in f:
            kwargs["lease_start"] = f.get("lease_start") or None
            kwargs["lease_end"]   = f.get("lease_end") or None
            kwargs["lease_type"]  = f.get("lease_type") or None
        if "security_deposit" in f:
            raw = (f.get("security_deposit") or "").strip()
            try:
                kwargs["security_deposit"] = float(raw) if raw else None
            except ValueError:
                pass
        if "shell_id" in f:
            kwargs["shell_id"] = f.get("shell_id") or None
        if "lat" in f:
            raw_lat = (f.get("lat") or "").strip()
            raw_lng = (f.get("lng") or "").strip()
            try:
                kwargs["lat"] = float(raw_lat) if raw_lat else None
                kwargs["lng"] = float(raw_lng) if raw_lng else None
            except ValueError:
                flash("Invalid coordinates — latitude and longitude must be numbers.")
                return _back_to_prop(prop, "info")
        for field in ("annual_property_tax", "monthly_hoa"):
            if field in f:
                raw = (f.get(field) or "").strip()
                try:
                    kwargs[field] = float(raw) if raw else None
                except ValueError:
                    pass
        if "parcel_number" in f:
            kwargs["parcel_number"] = f.get("parcel_number") or None
        for field in ("assessed_land_value", "assessed_improvement_value",
                      "assessed_taxable_value", "land_acres"):
            if field in f:
                raw = (f.get(field) or "").strip()
                try:
                    kwargs[field] = float(raw) if raw else None
                except ValueError:
                    pass
        storage.update_property(prop, **kwargs)
        _audit("update_property", "property", prop, prop=prop,
                          details={"address": f.get("address"), "status": f.get("status")})
        flash("Property updated.")
        return _back_to_prop(prop, "info")

    @app.route("/property/<prop>/lease/save", methods=["POST"])
    def update_lease(prop):
        f = request.form
        kwargs = {}
        kwargs["lease_start"] = f.get("lease_start") or None
        kwargs["lease_end"]   = f.get("lease_end") or None
        kwargs["lease_type"]  = f.get("lease_type") or None
        raw = (f.get("security_deposit") or "").strip()
        try:
            kwargs["security_deposit"] = float(raw) if raw else None
        except ValueError:
            pass
        storage.update_property(prop, **kwargs)
        flash("Lease updated.")
        return _back_to_prop(prop, "rental")

    # ---- Mortgage -------------------------------------------------------
    @app.route("/property/<prop>/mortgage/save", methods=["POST"])
    def save_mortgage(prop):
        f = request.form

        def _num(key):
            v = (f.get(key) or "").strip()
            try:
                return float(v) if v else None
            except ValueError:
                return None

        term_raw = (f.get("loan_term_years") or "").strip()
        storage.upsert_mortgage(
            prop,
            lender=f.get("lender") or None,
            lender_url=f.get("lender_url") or None,
            loan_type=f.get("loan_type") or None,
            original_amount=_num("original_amount"),
            interest_rate=_num("interest_rate"),
            loan_term_years=int(term_raw) if term_raw.isdigit() else None,
            monthly_payment=_num("monthly_payment"),
            origination_date=f.get("origination_date") or None,
            notes=f.get("notes") or None,
        )
        _audit("save_mortgage", "mortgage", prop, prop=prop,
                          details={"lender": f.get("lender"),
                                   "rate": f.get("interest_rate")})
        flash("Mortgage info saved.")
        return _back_to_prop(prop, "info")

    @app.route("/property/<prop>/mortgage/delete", methods=["POST"])
    def delete_mortgage_route(prop):
        if storage.delete_mortgage(prop):
            _audit("delete_mortgage", "mortgage", prop, prop=prop)
            flash("Mortgage info removed.")
        else:
            flash("No mortgage info found.")
        return _back_to_prop(prop, "info")

    # ---- QR code --------------------------------------------------------

    @app.route("/property/<prop>/qr/generate", methods=["POST"])
    def generate_qr(prop):
        import qrcode as qrlib
        listing_url = (request.form.get("listing_url") or "").strip()
        if not listing_url:
            flash("A listing URL is required to generate a QR code.")
            return _back_to_prop(prop, "info")
        img = qrlib.make(
            listing_url,
            error_correction=qrlib.constants.ERROR_CORRECT_H,
            box_size=20,
            border=4,
        )
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        storage.save_qr_code(prop, listing_url, qr_b64)
        _audit("generate_qr", "property", prop, prop=prop,
               details={"listing_url": listing_url})
        flash("QR code generated.")
        return _back_to_prop(prop, "info")

    @app.route("/property/<prop>/qr/delete", methods=["POST"])
    def delete_qr(prop):
        entry = storage.get_property(prop)
        old_url = (entry or {}).get("listing_url")
        storage.delete_qr_code(prop)
        _audit("delete_qr", "property", prop, prop=prop,
               details={"listing_url": old_url})
        flash("QR code removed.")
        return _back_to_prop(prop, "info")

    @app.route("/property/<prop>/qr/download.pdf")
    def download_qr_pdf(prop):
        from fpdf import FPDF
        entry = storage.get_property(prop)
        if not entry or not entry.get("qr_code"):
            abort(404)
        qr_png = base64.b64decode(entry["qr_code"])
        address = entry.get("address") or prop
        city    = entry.get("city") or ""
        state   = entry.get("state") or ""
        zip_    = entry.get("zip") or ""
        location_line = ", ".join(filter(None, [city, state, zip_]))
        listing_url = entry.get("listing_url") or ""

        pdf = FPDF(unit="in", format="letter")
        pdf.set_margins(0.75, 0.75, 0.75)
        pdf.add_page()

        # QR image: 5" square, centered (letter = 8.5" wide, margins 0.75" each → 7" usable)
        qr_size = 5.0
        x = (8.5 - qr_size) / 2
        pdf.image(io.BytesIO(qr_png), x=x, y=1.0, w=qr_size, h=qr_size)

        # Address text below QR
        pdf.set_y(1.0 + qr_size + 0.35)
        pdf.set_font("Helvetica", "B", 22)
        pdf.cell(0, 0.4, address, align="C", ln=True)
        if location_line:
            pdf.set_font("Helvetica", "", 16)
            pdf.cell(0, 0.3, location_line, align="C", ln=True)

        # URL in small gray text
        if listing_url:
            pdf.ln(0.15)
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(100, 100, 100)
            pdf.cell(0, 0.2, listing_url, align="C", ln=True)

        buf = io.BytesIO()
        pdf.output(buf)
        buf.seek(0)
        filename = f"qr-{prop}.pdf"
        return send_file(buf, mimetype="application/pdf",
                         as_attachment=True, download_name=filename)

    # ---- Export ---------------------------------------------------------
    _XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    @app.route("/export-full.xlsx")
    def export_full():
        from io import BytesIO
        data = export_excel.export_full_bytes()
        ts = datetime.now().strftime("%Y%m%d")
        return send_file(BytesIO(data), as_attachment=True,
                         download_name=f"property-manager-full-{ts}.xlsx",
                         mimetype=_XLSX_MIME)

    @app.route("/export-data.xlsx")
    def export_data():
        from io import BytesIO
        prop = (request.args.get("prop") or "").strip() or None
        year = (request.args.get("year") or "").strip() or None
        datasets = set(request.args.getlist("datasets")) or {"receipts", "rent", "items"}
        data = export_excel.export_data_bytes(prop=prop, year=year, datasets=datasets)
        prop_part = f"-{prop}" if prop else "-all"
        year_part = f"-{year}" if year else ""
        ts = datetime.now().strftime("%Y%m%d")
        return send_file(BytesIO(data), as_attachment=True,
                         download_name=f"data{prop_part}{year_part}-{ts}.xlsx",
                         mimetype=_XLSX_MIME)

    # ---- Images ---------------------------------------------------------
    @app.route("/image/<path:rel>")
    def image(rel):
        try:
            return send_from_directory(config.IMAGES_DIR, rel)
        except Exception:
            abort(404)

    # ---- Documents ------------------------------------------------------
    # ---- Items -------------------------------------------------------------
    @app.route("/property/<prop>/items/add", methods=["POST"])
    def add_item(prop):
        f = request.form
        cost = _parse_money(f.get("cost"))
        a = storage.add_item(
            prop,
            name=f.get("name", "").strip(),
            type=f.get("type", "").strip() or None,
            location=f.get("location", "").strip() or None,
            make=f.get("make", "").strip() or None,
            model=f.get("model", "").strip() or None,
            serial=f.get("serial", "").strip() or None,
            manual_url=f.get("manual_url", "").strip() or None,
            purchase_date=f.get("purchase_date") or None,
            cost=cost,
            notes=f.get("notes", "").strip() or None,
        )
        _audit("add_item", "item", a["id"], prop=prop,
               details={"name": f.get("name")})
        flash("Item added.")
        return _back_to_prop(prop, "items")

    @app.route("/item/<aid>/update", methods=["POST"])
    def update_item(aid):
        f = request.form
        prop = storage.get_item_prop(aid)
        cost = _parse_money(f.get("cost"))
        storage.update_item(
            aid,
            name=f.get("name", "").strip(),
            type=f.get("type", "").strip() or None,
            location=f.get("location", "").strip() or None,
            make=f.get("make", "").strip() or None,
            model=f.get("model", "").strip() or None,
            serial=f.get("serial", "").strip() or None,
            manual_url=f.get("manual_url", "").strip() or None,
            purchase_date=f.get("purchase_date") or None,
            cost=cost,
            status=f.get("status") or "active",
            notes=f.get("notes", "").strip() or None,
        )
        _audit("update_item", "item", aid, prop=prop,
               details={"name": f.get("name"), "status": f.get("status")})
        flash("Item updated.")
        return _back_to_prop(prop, "items")

    @app.route("/item/<aid>/delete", methods=["POST"])
    def delete_item(aid):
        prop = storage.get_item_prop(aid)
        if storage.delete_item(aid):
            _audit("delete_item", "item", aid, prop=prop)
            flash("Item removed.")
        else:
            flash("Item not found.")
        return _back_to_prop(prop or "", "items")

    @app.route("/item/<aid>/service/add", methods=["POST"])
    def add_item_service(aid):
        f = request.form
        prop = storage.get_item_prop(aid)
        cost = _parse_money(f.get("cost"))
        s = storage.add_item_service(
            aid,
            service_date=f.get("service_date", ""),
            description=f.get("description", "").strip() or None,
            cost=cost,
            notes=f.get("notes", "").strip() or None,
        )
        _audit("add_item_service", "item", aid, prop=prop,
               details={"service_date": f.get("service_date")})
        flash("Service record added.")
        return _back_to_prop(prop, "items")

    @app.route("/item-service/<sid>/delete", methods=["POST"])
    def delete_item_service(sid):
        prop = storage.get_item_service_prop(sid)
        storage.delete_item_service(sid)
        _audit("delete_item_service", "item_service", sid, prop=prop)
        flash("Service record removed.")
        return _back_to_prop(prop or "", "items")

    # ---- Item tasks (recurring reminders) -------------------------------

    @app.route("/item/<aid>/tasks/add", methods=["POST"])
    def add_item_task(aid):
        prop = storage.get_item_prop(aid)
        if not prop:
            abort(404)
        f = request.form
        start_from = f.get("start_from", "").strip()
        try:
            from datetime import date as _d; _d.fromisoformat(start_from)
        except ValueError:
            flash("Invalid start date.")
            return _back_to_prop(prop, "items")
        t = storage.add_item_task(
            aid,
            name=f.get("name", "").strip(),
            interval=f.get("interval", "monthly"),
            notes=f.get("notes", "").strip() or None,
            start_from=start_from,
        )
        _audit("add_item_task", "item_task", t["id"], prop=prop,
               details={"name": t["name"], "interval": t["interval"]})
        flash("Task reminder added.")
        return _back_to_prop(prop, "items")

    @app.route("/item-task/<tid>/update", methods=["POST"])
    def update_item_task(tid):
        prop = storage.get_task_prop(tid)
        if not prop:
            abort(404)
        f = request.form
        start_from = f.get("start_from", "").strip()
        try:
            from datetime import date as _d; _d.fromisoformat(start_from)
        except ValueError:
            flash("Invalid start date.")
            return _back_to_prop(prop, "items")
        if storage.update_item_task(
            tid,
            name=f.get("name", "").strip(),
            interval=f.get("interval", "monthly"),
            notes=f.get("notes", "").strip() or None,
            start_from=start_from,
        ):
            _audit("update_item_task", "item_task", tid, prop=prop,
                   details={"name": f.get("name", "").strip(), "interval": f.get("interval")})
            flash("Task reminder updated.")
        else:
            flash("Task not found.")
        return _back_to_prop(prop, "items")

    @app.route("/item-task/<tid>/complete", methods=["POST"])
    def complete_item_task(tid):
        prop = storage.get_task_prop(tid)
        if storage.complete_item_task(tid):
            _audit("complete_item_task", "item_task", tid, prop=prop)
            flash("Task marked complete.")
        else:
            flash("Task not found.")
        return _back_to_prop(prop or "", "items")

    @app.route("/item-task/<tid>/delete", methods=["POST"])
    def delete_item_task(tid):
        prop = storage.get_task_prop(tid)
        if storage.delete_item_task(tid):
            _audit("delete_item_task", "item_task", tid, prop=prop)
            flash("Task reminder removed.")
        else:
            flash("Task not found.")
        return _back_to_prop(prop or "", "items")

    # ---- Shells ---------------------------------------------------------
    @app.route("/shells/add", methods=["POST"])
    def add_shell():
        f = request.form
        s = storage.add_shell(
            name=f.get("name", "").strip(),
            notes=f.get("notes", "").strip() or None,
        )
        _audit("add_shell", "shell", s["id"], details={"name": f.get("name")})
        flash("Shell added.")
        return redirect(url_for("index"))

    @app.route("/shell/<sid>/update", methods=["POST"])
    def update_shell(sid):
        f = request.form
        name = f.get("name", "").strip()
        storage.update_shell(sid, name=name, notes=f.get("notes", "").strip() or None)
        _audit("update_shell", "shell", sid, details={"name": name})
        flash("Shell updated.")
        return redirect(url_for("index"))

    @app.route("/shell/<sid>/delete", methods=["POST"])
    def delete_shell(sid):
        if storage.delete_shell(sid):
            _audit("delete_shell", "shell", sid)
            flash("Shell removed.")
        else:
            flash("Shell not found.")
        return redirect(url_for("index"))

    # ---- Document Templates ---------------------------------------------
    @app.route("/templates")
    def doc_templates_page():
        templates = storage.get_doc_templates()
        library = storage.get_template_library()
        return render_template("doc_templates.html", templates=templates, library=library)

    @app.route("/templates/create", methods=["POST"])
    def create_doc_template():
        f = request.form
        name = (f.get("name") or "").strip()
        library_key = (f.get("library_key") or "").strip()
        if not name:
            flash("Template name is required.")
            return redirect(url_for("doc_templates_page"))
        if library_key:
            tmpl = storage.create_from_library(
                library_key,
                name=name,
                description=(f.get("description") or "").strip() or None,
                username=session.get("username"),
            )
            if not tmpl:
                flash("Library template not found.")
                return redirect(url_for("doc_templates_page"))
        else:
            tmpl = storage.create_doc_template(
                name=name,
                description=(f.get("description") or "").strip() or None,
                state=(f.get("state") or "").strip() or None,
                county=(f.get("county") or "").strip() or None,
                city=(f.get("city") or "").strip() or None,
                prefill=False,
                username=session.get("username"),
            )
        _audit("create_doc_template", "doc_template", tmpl["id"],
               details={"name": name, "library_key": library_key or None})
        flash(f"Template \"{name}\" created.")
        return redirect(url_for("edit_doc_template", tid=tmpl["id"]))

    @app.route("/templates/<tid>")
    def edit_doc_template(tid):
        tmpl = storage.get_doc_template(tid)
        if not tmpl:
            abort(404)
        return render_template("doc_template_edit.html", tmpl=tmpl)

    @app.route("/templates/<tid>/update", methods=["POST"])
    def update_doc_template(tid):
        f = request.form
        name = (f.get("name") or "").strip()
        if not name:
            flash("Template name is required.")
            return redirect(url_for("edit_doc_template", tid=tid))
        storage.update_doc_template(
            tid, name=name,
            description=(f.get("description") or "").strip() or None,
            state=(f.get("state") or "").strip() or None,
            county=(f.get("county") or "").strip() or None,
            city=(f.get("city") or "").strip() or None,
            username=session.get("username"),
        )
        _audit("update_doc_template", "doc_template", tid, details={"name": name})
        flash("Template updated.")
        return redirect(url_for("edit_doc_template", tid=tid))

    @app.route("/templates/<tid>/section/<sid>/save", methods=["POST"])
    def save_doc_section(tid, sid):
        tmpl = storage.get_doc_template(tid)
        if not tmpl:
            return jsonify({"ok": False, "error": "template not found"}), 404
        section_ids = {s["id"] for s in tmpl.get("sections", [])}
        if sid not in section_ids:
            return jsonify({"ok": False, "error": "section not found"}), 404
        body = request.json.get("body", "") if request.is_json else request.form.get("body", "")
        storage.update_doc_section_body(sid, body, username=session.get("username"))
        section = next((s for s in tmpl.get("sections", []) if s["id"] == sid), None)
        _audit("update_doc_section", "doc_template", tid,
               details={"section": section["title"] if section else sid, "template": tmpl["name"]})
        return jsonify({"ok": True})

    @app.route("/templates/<tid>/delete", methods=["POST"])
    def delete_doc_template(tid):
        tmpl = storage.get_doc_template(tid)
        if tmpl and storage.delete_doc_template(tid):
            _audit("delete_doc_template", "doc_template", tid,
                   details={"name": tmpl["name"]})
            flash(f"Template \"{tmpl['name']}\" deleted.")
        else:
            flash("Template not found.")
        return redirect(url_for("doc_templates_page"))

    @app.route("/templates/<tid>/pdf")
    def download_doc_template_pdf(tid):
        tmpl = storage.get_doc_template(tid)
        if not tmpl:
            abort(404)
        return render_template("doc_template_print.html", tmpl=tmpl)

    @app.route("/health")
    def health():
        return {"status": "ok"}

    # ---- Assessor fetch (auto-called on page load) ----------------------
    def _do_assessor_fetch(prop):
        """Fetch assessor data from county API and save if any value changed."""
        import urllib.request as _ur, urllib.parse as _up
        from datetime import datetime, timezone

        entry = storage.get_property(prop) or {}
        address = (entry.get("address") or "").strip()
        city    = (entry.get("city") or "").strip().lower()
        lat, lng = entry.get("lat"), entry.get("lng")

        if not address:
            return

        PIERCE = {"tacoma","puyallup","lakewood","gig harbor","university place",
                  "fife","sumner","bonney lake","buckley","ruston","fircrest",
                  "steilacoom","dupont","milton","orting","eatonville"}
        KING   = {"seattle","bellevue","redmond","kirkland","renton","kent",
                  "sammamish","issaquah","mercer island","shoreline","burien",
                  "tukwila","des moines","seatac","sea-tac","newcastle",
                  "covington","maple valley","bothell","kenmore","woodinville","duvall"}

        if city in PIERCE:
            county = "pierce"
        elif city in KING:
            county = "king"
        else:
            return

        DIRS = {"N","S","E","W","NE","NW","SE","SW",
                "NORTH","SOUTH","EAST","WEST","NORTHEAST","NORTHWEST","SOUTHEAST","SOUTHWEST"}
        SFXS = {"ST","AVE","DR","RD","BLVD","CT","WAY","PL","LN","CIR","HWY","PKWY",
                "STREET","AVENUE","DRIVE","ROAD","BOULEVARD","COURT","LANE","CIRCLE","PLACE","HIGHWAY"}
        parts = address.upper().split()
        num   = parts[0] if parts else ""
        words = [p for p in parts[1:] if p not in DIRS and p not in SFXS]

        def _close(a, b):
            if a is None and b is None:
                return True
            if a is None or b is None:
                return False
            try:
                return abs(float(a) - float(b)) < 0.01
            except (ValueError, TypeError):
                return str(a).strip() == str(b).strip()

        try:
            if county == "pierce":
                if not num or not words:
                    return
                where  = f"Site_Address LIKE '{num}%{words[0]}%'"
                url    = "https://services2.arcgis.com/1UvBaQ5y1ubjUPmd/arcgis/rest/services/Tax_Parcels/FeatureServer/0/query"
                params = _up.urlencode({
                    "where": where,
                    "outFields": "TaxParcelNumber,Site_Address,Land_Value,Improvement_Value,"
                                 "Taxable_Value,Land_Acres,Landuse_Description,Tax_Area_Code,Latitude,Longitude",
                    "f": "json", "resultRecordCount": 3,
                })
                req = _ur.Request(f"{url}?{params}", headers={"User-Agent": "PropertyManager/1.0"})
                with _ur.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read())
                features = data.get("features") or []
                if not features:
                    return
                a = features[0]["attributes"]
                new_vals = {
                    "parcel_number":               a.get("TaxParcelNumber"),
                    "lat":                         a.get("Latitude"),
                    "lng":                         a.get("Longitude"),
                    "assessed_land_value":         a.get("Land_Value"),
                    "assessed_improvement_value":  a.get("Improvement_Value"),
                    "assessed_taxable_value":      a.get("Taxable_Value"),
                    "land_acres":                  a.get("Land_Acres"),
                }
                check = ["parcel_number","assessed_land_value",
                         "assessed_improvement_value","assessed_taxable_value","land_acres"]

            else:  # king
                if not lat or not lng:
                    return
                url    = "https://gismaps.kingcounty.gov/arcgis/rest/services/Property/KingCo_Parcels/MapServer/0/query"
                params = _up.urlencode({
                    "geometry": json.dumps({"x": lng, "y": lat}),
                    "geometryType": "esriGeometryPoint", "inSR": "4326",
                    "spatialRel": "esriSpatialRelIntersects",
                    "outFields": "PIN,MAJOR,MINOR", "f": "json",
                })
                req = _ur.Request(f"{url}?{params}", headers={"User-Agent": "PropertyManager/1.0"})
                with _ur.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read())
                features = data.get("features") or []
                if not features:
                    return
                a = features[0]["attributes"]
                new_vals = {"parcel_number": a.get("PIN") or ""}
                check = ["parcel_number"]

            # Only update assessor_changed_at when a value actually differs
            changed = not entry.get("parcel_number") or not all(
                _close(new_vals.get(f), entry.get(f)) for f in check
            )
            kwargs = {k: v for k, v in new_vals.items() if v is not None}
            if changed:
                kwargs["assessor_changed_at"] = datetime.now(timezone.utc)
            storage.update_property(prop, **kwargs)

        except Exception:
            pass  # fail silently — page still loads normally

    # ---- HUD Fair Market Rents ------------------------------------------
    @app.route("/property/<prop>/fmr-lookup")
    def fmr_lookup(prop):
        import urllib.request as _ur
        try:
            return _fmr_lookup_inner(prop, _ur)
        except Exception as e:
            return jsonify({"error": f"Unexpected error: {e}"}), 500

    def _fmr_lookup_inner(prop, _ur):
        token = os.environ.get("HUD_API_TOKEN", "").strip()
        if not token:
            return jsonify({"error": "HUD_API_TOKEN not configured. Get a free token at https://www.huduser.gov/hudapi/public/register/developer and add it to your Railway environment variables."}), 503

        entry = storage.get_property(prop) or {}
        city = (entry.get("city") or "").strip().lower()

        # Map city → county FIPS (same city sets used by assessor lookup)
        _PIERCE = {"tacoma","puyallup","lakewood","gig harbor","university place",
                   "fife","sumner","bonney lake","buckley","ruston","fircrest",
                   "steilacoom","dupont","milton","orting","eatonville"}
        _KING   = {"seattle","bellevue","redmond","kirkland","renton","kent",
                   "sammamish","issaquah","mercer island","shoreline","burien",
                   "tukwila","des moines","seatac","sea-tac","newcastle",
                   "covington","maple valley","bothell","kenmore","woodinville","duvall"}

        if city in _PIERCE:
            county_name_target = "Pierce County"
        elif city in _KING:
            county_name_target = "King County"
        else:
            return jsonify({"error": f'County not detected for "{city}". King and Pierce counties are currently supported.'}), 400

        hdrs = {"Authorization": f"Bearer {token}", "User-Agent": "PropertyManager/1.0"}

        # Step 1: get HUD entity ID via listCounties (5-digit FIPS is rejected; HUD uses
        #         its own entity ID format, e.g. 10-digit FIPS+99999 or metro codes)
        try:
            lurl = "https://www.huduser.gov/hudapi/public/fmr/listCounties/WA"
            with _ur.urlopen(_ur.Request(lurl, headers=hdrs), timeout=10) as r:
                ldata = json.loads(r.read())
        except Exception as e:
            return jsonify({"error": f"HUD county list error: {e}"}), 502

        # HUD may return a list directly or {"data": [...]}
        counties = ldata if isinstance(ldata, list) else (
            ldata.get("data") if isinstance(ldata, dict) else []
        ) or []

        entity_id = None
        for c in counties:
            if not isinstance(c, dict):
                continue
            name = (c.get("county_name") or c.get("areaname") or
                    c.get("countyname") or c.get("CountyName") or "").strip()
            if county_name_target.lower() in name.lower():
                entity_id = (c.get("fips_code") or c.get("entityid") or
                             c.get("code") or c.get("cbsasub") or "")
                break

        if not entity_id:
            sample = counties[:1] if counties else []
            return jsonify({
                "error": f"HUD has no entry for '{county_name_target}'.",
                "debug": {"response_type": type(ldata).__name__, "sample": sample},
            }), 404

        # Step 2: FMR data
        try:
            furl = f"https://www.huduser.gov/hudapi/public/fmr/data/{entity_id}"
            with _ur.urlopen(_ur.Request(furl, headers=hdrs), timeout=10) as r:
                fdata = json.loads(r.read())
        except Exception as e:
            return jsonify({"error": f"HUD FMR error (entity={entity_id}): {e}"}), 502

        # Normalise: response may be {"data":{"basicdata":{...}}} or {"data":[{...}]}
        fdata_inner = fdata.get("data") if isinstance(fdata, dict) else fdata
        if isinstance(fdata_inner, list):
            fdata_inner = fdata_inner[0] if fdata_inner else {}
        bd = (fdata_inner.get("basicdata") if isinstance(fdata_inner, dict) else None) or {}
        # Some HUD responses put rent fields directly on fdata_inner
        if not bd.get("Efficiency") and fdata_inner.get("Efficiency"):
            bd = fdata_inner
        return jsonify({
            "area_name": bd.get("area_name") or bd.get("metro_name") or bd.get("areaname") or "",
            "year": bd.get("year") or "",
            "efficiency": bd.get("Efficiency") or bd.get("efficiency"),
            "one_bedroom": bd.get("One-Bedroom") or bd.get("one_bedroom"),
            "two_bedroom": bd.get("Two-Bedroom") or bd.get("two_bedroom"),
            "three_bedroom": bd.get("Three-Bedroom") or bd.get("three_bedroom"),
            "four_bedroom": bd.get("Four-Bedroom") or bd.get("four_bedroom"),
        })

    # ---- Vendors --------------------------------------------------------
    @app.route("/vendors")
    def vendors_page():
        vendors = storage.get_vendors()
        for v in vendors:
            v["associations"] = storage.get_vendor_associations(v["id"])
        return render_template("vendors.html", vendors=vendors)

    @app.route("/vendors/add", methods=["POST"])
    def add_vendor():
        f = request.form
        name = f.get("name", "").strip()
        if not name:
            flash("Vendor name is required.")
            return redirect(request.referrer or url_for("vendors_page"))
        v = storage.add_vendor(
            name=name,
            phone=f.get("phone", "").strip() or None,
            website=f.get("website", "").strip() or None,
            notes=f.get("notes", "").strip() or None,
        )
        _audit("add_vendor", "vendor", v["id"], details={"name": name})
        # If tag_prop or tag_item was passed, immediately tag after creation
        tag_prop = f.get("tag_prop", "").strip()
        tag_item = f.get("tag_item", "").strip()
        if tag_prop:
            storage.tag_property_vendor(tag_prop, v["id"])
            _audit("tag_property_vendor", "vendor", v["id"], prop=tag_prop,
                   details={"vendor_name": name})
            flash(f"Vendor \"{name}\" added and tagged to property.")
            return _back_to_prop(tag_prop, "info")
        if tag_item:
            prop = storage.get_item_prop(tag_item)
            if not prop:
                flash(f"Vendor \"{name}\" added, but item not found for tagging.")
                return redirect(url_for("vendors_page"))
            storage.tag_item_vendor(tag_item, v["id"])
            _audit("tag_item_vendor", "vendor", v["id"], prop=prop,
                   details={"vendor_name": name, "item_id": tag_item})
            flash(f"Vendor \"{name}\" added and tagged to item.")
            return _back_to_prop(prop, "items")
        flash(f"Vendor \"{name}\" added.")
        return redirect(url_for("vendors_page"))

    @app.route("/vendor/<vid>/update", methods=["POST"])
    def update_vendor(vid):
        f = request.form
        name = f.get("name", "").strip()
        if not name:
            flash("Vendor name is required.")
            return redirect(request.referrer or url_for("vendors_page"))
        storage.update_vendor(
            vid,
            name=name,
            phone=f.get("phone", "").strip() or None,
            website=f.get("website", "").strip() or None,
            notes=f.get("notes", "").strip() or None,
        )
        _audit("update_vendor", "vendor", vid, details={"name": name})
        flash("Vendor updated.")
        return redirect(request.referrer or url_for("vendors_page"))

    @app.route("/vendor/<vid>/delete", methods=["POST"])
    def delete_vendor(vid):
        v = storage.get_vendor(vid)
        storage.delete_vendor(vid)
        _audit("delete_vendor", "vendor", vid,
               details={"name": v["name"] if v else None})
        flash("Vendor removed.")
        return redirect(url_for("vendors_page"))

    @app.route("/property/<prop>/vendors/tag", methods=["POST"])
    def tag_property_vendor(prop):
        vendor_id = request.form.get("vendor_id", "").strip()
        if not vendor_id:
            flash("Select a vendor to tag.")
            return _back_to_prop(prop, "info")
        storage.tag_property_vendor(prop, vendor_id)
        v = storage.get_vendor(vendor_id)
        _audit("tag_property_vendor", "vendor", vendor_id, prop=prop,
               details={"vendor_name": v["name"] if v else None})
        flash("Vendor tagged to property.")
        return _back_to_prop(prop, "info")

    @app.route("/property/<prop>/vendor/<vid>/untag", methods=["POST"])
    def untag_property_vendor(prop, vid):
        storage.untag_property_vendor(prop, vid)
        _audit("untag_property_vendor", "vendor", vid, prop=prop)
        flash("Vendor removed from property.")
        return _back_to_prop(prop, "info")

    @app.route("/item/<aid>/vendors/tag", methods=["POST"])
    def tag_item_vendor(aid):
        prop = storage.get_item_prop(aid)
        if not prop:
            abort(404)
        vendor_id = request.form.get("vendor_id", "").strip()
        if not vendor_id:
            flash("Select a vendor to tag.")
            return _back_to_prop(prop, "items")
        storage.tag_item_vendor(aid, vendor_id)
        v = storage.get_vendor(vendor_id)
        _audit("tag_item_vendor", "vendor", vendor_id, prop=prop,
               details={"vendor_name": v["name"] if v else None, "item_id": aid})
        flash("Vendor tagged to item.")
        return _back_to_prop(prop, "items")

    @app.route("/item/<aid>/vendor/<vid>/untag", methods=["POST"])
    def untag_item_vendor(aid, vid):
        prop = storage.get_item_prop(aid)
        if not prop:
            abort(404)
        storage.untag_item_vendor(aid, vid)
        _audit("untag_item_vendor", "vendor", vid, prop=prop,
               details={"item_id": aid})
        flash("Vendor removed from item.")
        return _back_to_prop(prop, "items")

    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    return app


if __name__ == "__main__":
    create_app().run(host=config.WEB_HOST, port=config.WEB_PORT, debug=True)
