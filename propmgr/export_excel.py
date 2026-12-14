"""Export receipts to an Excel workbook geared toward year-end taxes.

Year export layout:
  - "Properties" sheet: registry snapshot with status.
  - "Rent — YYYY" sheet: rent payments for the year.
  - "Summary" sheet: one row per property, one column per expense category + total.
  - one sheet per property: every receipt itemized.

Full export adds all years' rent and receipts in one workbook.
"""
import io
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import config, storage

_HEADER_FILL = PatternFill("solid", fgColor="2F5496")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_TOTAL_FONT = Font(bold=True)
_MONEY = "$#,##0.00"

_MONTH_NAMES = {
    "01": "January", "02": "February", "03": "March", "04": "April",
    "05": "May", "06": "June", "07": "July", "08": "August",
    "09": "September", "10": "October", "11": "November", "12": "December",
}


def _safe_sheet_name(name: str) -> str:
    name = re.sub(r"[\[\]\:\*\?\/\\]", "-", str(name))
    return name[:31] or "sheet"


def _style_header(ws, ncols: int) -> None:
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center")


def _autosize(ws) -> None:
    for col in ws.columns:
        width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(width + 3, 55)


def _add_properties_sheet(wb: Workbook) -> None:
    ws = wb.create_sheet("Properties", 0)
    headers = ["Property #", "Address", "Owner", "Status", "Notes"]
    ws.append(headers)
    _style_header(ws, len(headers))
    reg = storage.load_registry()
    for num in sorted(reg.keys()):
        info = reg[num]
        status_key = info.get("status") or ""
        status_label = storage.PROPERTY_STATUSES.get(status_key, "")
        ws.append([
            num,
            info.get("address") or "",
            info.get("owner") or "",
            status_label,
            info.get("notes") or "",
        ])
    _autosize(ws)


def _add_rent_sheet(wb: Workbook, rent_records: list, title: str) -> None:
    ws = wb.create_sheet(title)
    headers = ["Property #", "Address", "Year", "Month", "Amount", "Date Received", "Format", "Late", "Notes"]
    ws.append(headers)
    _style_header(ws, len(headers))
    reg = storage.load_registry()
    for rec in rent_records:
        prop = rec.get("property_number", "")
        address = (reg.get(prop) or {}).get("address") or ""
        month_key = (rec.get("month") or "")[-2:]  # last two chars = MM
        month_name = _MONTH_NAMES.get(month_key, rec.get("month", ""))
        ws.append([
            prop,
            address,
            rec.get("year") or "",
            month_name,
            rec.get("amount") if rec.get("amount") is not None else "",
            rec.get("date_received") or "",
            (rec.get("format") or "").title(),
            "Yes" if rec.get("late") else "No",
            rec.get("notes") or "",
        ])
    # money format on Amount column (col 5)
    for r in range(2, ws.max_row + 1):
        ws.cell(row=r, column=5).number_format = _MONEY
    _autosize(ws)


def build_workbook(year) -> Workbook:
    wb = Workbook()
    # Remove the default empty sheet; we'll add named sheets in order.
    default = wb.active
    wb.remove(default)

    _add_properties_sheet(wb)

    # Rent sheet for this year
    rent_all = storage.all_rent_records()
    rent_year = [r for r in rent_all if r.get("year") == str(year)]
    _add_rent_sheet(wb, rent_year, f"Rent — {year}")

    # Expense summary
    summary = wb.create_sheet("Summary")
    cats = storage.category_names()
    headers = ["Property #", "Address"] + [c.title() for c in cats] + ["Total", "Receipts", "Needs review"]
    summary.append(headers)
    _style_header(summary, len(headers))

    data = storage.year_summary(year)
    for prop in sorted(data.keys()):
        entry = data[prop]
        row = [prop, entry.get("address") or ""]
        row += [entry["categories"].get(c, 0.0) for c in cats]
        row += [entry["total"], entry["count"], entry["needs_review"]]
        summary.append(row)

    grand = {c: storage.sum_amounts(data[p]["categories"].get(c, 0.0) for p in data) for c in cats}
    grand_total = storage.sum_amounts(data[p]["total"] for p in data)
    grand_count = sum(data[p]["count"] for p in data)
    grand_review = sum(data[p]["needs_review"] for p in data)
    total_row = ["TOTAL", ""] + [grand[c] for c in cats] + [grand_total, grand_count, grand_review]
    summary.append(total_row)
    last = summary.max_row
    for c in range(1, len(headers) + 1):
        summary.cell(row=last, column=c).font = _TOTAL_FONT

    money_first, money_last = 3, 3 + len(cats)
    for r in range(2, summary.max_row + 1):
        for c in range(money_first, money_last + 1):
            summary.cell(row=r, column=c).number_format = _MONEY
    _autosize(summary)

    # Per-property detail sheets
    detail_headers = ["Date", "Vendor", "Category", "Amount", "Basis",
                      "Needs review", "Notes", "Receipt", "Scanned", "Source file"]
    img_col = detail_headers.index("Receipt") + 1
    link_font = Font(color="2F5496", underline="single")
    for prop in sorted(data.keys()):
        records = sorted(storage.load_year(prop, year),
                         key=lambda r: r.get("receipt_date") or "")
        if not records:
            continue
        ws = wb.create_sheet(_safe_sheet_name(prop))
        ws.append(detail_headers)
        _style_header(ws, len(detail_headers))
        for rec in records:
            ws.append([
                rec.get("receipt_date") or "",
                rec.get("vendor") or "",
                rec.get("category") or "",
                rec.get("amount") if rec.get("amount") is not None else "",
                rec.get("amount_basis") or "",
                "YES" if rec.get("needs_review") else "",
                rec.get("notes") or "",
                "",
                rec.get("scanned_at") or "",
                rec.get("source_filename") or "",
            ])
            r = ws.max_row
            ws.cell(row=r, column=4).number_format = _MONEY
            img_rel = rec.get("source_image")
            if img_rel:
                abs_path = config.IMAGES_DIR / img_rel
                cell = ws.cell(row=r, column=img_col)
                cell.value = "Open scan"
                try:
                    cell.hyperlink = abs_path.as_uri()
                    cell.font = link_font
                except Exception:
                    cell.value = img_rel
        _autosize(ws)

    return wb


def build_full_workbook() -> Workbook:
    """All data across all years: properties, all rent, all receipts."""
    wb = Workbook()
    default = wb.active
    wb.remove(default)

    _add_properties_sheet(wb)
    _add_rent_sheet(wb, storage.all_rent_records(), "All Rent")

    # One flat receipts sheet across all years
    ws = wb.create_sheet("All Receipts")
    detail_headers = ["Year", "Property #", "Address", "Date", "Vendor", "Category",
                      "Amount", "Basis", "Needs review", "Notes", "Scanned"]
    ws.append(detail_headers)
    _style_header(ws, len(detail_headers))
    link_font = Font(color="2F5496", underline="single")
    reg = storage.load_registry()
    for rec in sorted(storage.all_records(), key=lambda r: (r.get("year") or "", r.get("receipt_date") or "")):
        prop = str(rec.get("property_number") or "")
        address = (reg.get(prop) or {}).get("address") or ""
        ws.append([
            rec.get("year") or "",
            prop,
            address,
            rec.get("receipt_date") or "",
            rec.get("vendor") or "",
            rec.get("category") or "",
            rec.get("amount") if rec.get("amount") is not None else "",
            rec.get("amount_basis") or "",
            "YES" if rec.get("needs_review") else "",
            rec.get("notes") or "",
            rec.get("scanned_at") or "",
        ])
        ws.cell(row=ws.max_row, column=7).number_format = _MONEY
    _autosize(ws)

    return wb


def export_bytes(year) -> bytes:
    wb = build_workbook(year)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_full_bytes() -> bytes:
    wb = build_full_workbook()
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _add_receipts_data_sheet(wb: Workbook, prop: str = None, year: str = None) -> None:
    ws = wb.create_sheet("Receipts")
    headers = ["Year", "Property #", "Address", "Date", "Vendor", "Category",
               "Amount", "Basis", "Needs review", "Notes", "Scanned"]
    ws.append(headers)
    _style_header(ws, len(headers))
    reg = storage.load_registry()
    records = storage.all_records(year=year)
    if prop:
        records = [r for r in records if str(r.get("property_number") or "") == prop]
    for rec in sorted(records, key=lambda r: (r.get("year") or "", r.get("receipt_date") or "")):
        p = str(rec.get("property_number") or "")
        address = (reg.get(p) or {}).get("address") or ""
        ws.append([
            rec.get("year") or "",
            p,
            address,
            rec.get("receipt_date") or "",
            rec.get("vendor") or "",
            rec.get("category") or "",
            rec.get("amount") if rec.get("amount") is not None else "",
            rec.get("amount_basis") or "",
            "YES" if rec.get("needs_review") else "",
            rec.get("notes") or "",
            rec.get("scanned_at") or "",
        ])
        ws.cell(row=ws.max_row, column=7).number_format = _MONEY
    _autosize(ws)


def _add_items_sheet(wb: Workbook, prop: str = None) -> None:
    ws = wb.create_sheet("Items")
    headers = ["Property #", "Name", "Type", "Location", "Make", "Model",
               "Serial", "Purchase Date", "Cost", "Status", "Notes"]
    ws.append(headers)
    _style_header(ws, len(headers))
    for item in storage.get_all_items_for_export(prop):
        ws.append([
            item.get("property_number") or "",
            item.get("name") or "",
            item.get("type") or "",
            item.get("location") or "",
            item.get("make") or "",
            item.get("model") or "",
            item.get("serial") or "",
            item.get("purchase_date") or "",
            item.get("cost") if item.get("cost") is not None else "",
            item.get("status") or "",
            item.get("notes") or "",
        ])
        ws.cell(row=ws.max_row, column=9).number_format = _MONEY
    _autosize(ws)


def _add_service_sheet(wb: Workbook, prop: str = None) -> None:
    ws = wb.create_sheet("Item Service")
    headers = ["Property #", "Item", "Service Date", "Description", "Cost", "Notes"]
    ws.append(headers)
    _style_header(ws, len(headers))
    for rec in storage.get_all_item_service_for_export(prop):
        ws.append([
            rec.get("property_number") or "",
            rec.get("item_name") or "",
            rec.get("service_date") or "",
            rec.get("description") or "",
            rec.get("cost") if rec.get("cost") is not None else "",
            rec.get("notes") or "",
        ])
        ws.cell(row=ws.max_row, column=5).number_format = _MONEY
    _autosize(ws)


def build_data_workbook(prop: str = None, year: str = None,
                        datasets: set = None) -> Workbook:
    """Flexible export: any combination of receipts, rent, and items."""
    if datasets is None:
        datasets = {"receipts", "rent", "items"}
    wb = Workbook()
    default = wb.active
    wb.remove(default)

    if "receipts" in datasets:
        _add_receipts_data_sheet(wb, prop=prop, year=year)

    if "rent" in datasets:
        rent_records = storage.all_rent_records()
        if prop:
            rent_records = [r for r in rent_records if r.get("property_number") == prop]
        if year:
            rent_records = [r for r in rent_records if r.get("year") == str(year)]
        label = "Rent"
        if prop:
            label += f" — {prop}"
        if year:
            label += f" — {year}"
        _add_rent_sheet(wb, rent_records, _safe_sheet_name(label))

    if "items" in datasets:
        _add_items_sheet(wb, prop=prop)
        _add_service_sheet(wb, prop=prop)

    return wb


def export_data_bytes(prop: str = None, year: str = None,
                      datasets: set = None) -> bytes:
    wb = build_data_workbook(prop=prop, year=year, datasets=datasets)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_to_file(year, path) -> str:
    wb = build_workbook(year)
    wb.save(path)
    return str(path)


if __name__ == "__main__":
    import sys
    yr = sys.argv[1] if len(sys.argv) > 1 else str(datetime.now().year)
    out = config.BASE_DIR / f"property-expenses-{yr}.xlsx"
    export_to_file(yr, out)
    print(f"Wrote {out}")
