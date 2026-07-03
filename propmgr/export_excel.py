"""Export receipts to an Excel workbook geared toward year-end taxes.

Layout for a given year:
  - "Summary" sheet: one row per property, one column per category + total.
  - one sheet per property: every receipt itemized.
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


def build_workbook(year) -> Workbook:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"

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

    # Grand total row — summed in integer cents so it's exact to the penny.
    grand = {c: storage.sum_amounts(data[p]["categories"].get(c, 0.0) for p in data)
             for c in cats}
    grand_total = storage.sum_amounts(data[p]["total"] for p in data)
    grand_count = sum(data[p]["count"] for p in data)
    grand_review = sum(data[p]["needs_review"] for p in data)
    total_row = ["TOTAL", ""] + [grand[c] for c in cats] + \
                [grand_total, grand_count, grand_review]
    summary.append(total_row)
    last = summary.max_row
    for c in range(1, len(headers) + 1):
        summary.cell(row=last, column=c).font = _TOTAL_FONT

    # money formatting on summary (cols 3..3+len(cats) inclusive of Total)
    money_first = 3
    money_last = 3 + len(cats)  # last category col + Total col
    for r in range(2, summary.max_row + 1):
        for c in range(money_first, money_last + 1):
            summary.cell(row=r, column=c).number_format = _MONEY
    _autosize(summary)

    # Per-property detail sheets. "Receipt" is a clickable link to the stored
    # scan on disk, so an auditor can open the original from the spreadsheet.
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
                "",  # Receipt link filled in below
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


def export_bytes(year) -> bytes:
    wb = build_workbook(year)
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
