"""Read a receipt image with the OpenAI vision model.

Each receipt is read CONSENSUS_RUNS times (default 3). If all runs agree on the
three fields that matter for taxes — property number, category, and amount — the
result is treated as confident. If they disagree, we keep the best (majority)
guess but flag the record `needs_review` so the manager can confirm it in the UI.
"""
import base64
import io
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    import fitz  # PyMuPDF
    from openai import OpenAI
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:
        pass
    _VISION_DEPS_OK = True
except ImportError:
    _VISION_DEPS_OK = False

from . import config, storage

_client = None

MAX_DIM = 2200
JPEG_QUALITY = 85
MAX_PDF_PAGES = 3

SYSTEM_PROMPT = (
    "You read photos/scans of repair & hardware receipts for a property manager. "
    "He handwrites two things on each receipt before scanning: a PROPERTY NUMBER "
    "(the leading digits of a street address, e.g. '3445') usually at the top, and "
    "a WORK CATEGORY (one word). You extract structured data and return ONLY JSON."
)

def _property_rule(known_properties) -> str:
    """The property_number instruction. When the manager's property list is set
    up, inject the known numbers so the model snaps the handwritten number to a
    real property (the same way it snaps categories to the known list)."""
    rule = (
        "- property_number: the handwritten number (digits only, as a string). It is "
        "the number the manager wrote, usually at the top. null if you truly cannot "
        "read it.\n"
    )
    if known_properties:
        listed = "; ".join(
            num + (f" = {(info or {}).get('address')}" if (info or {}).get("address") else "")
            for num, info in known_properties.items()
        )
        rule += (
            "  The manager's KNOWN property numbers are: " + listed + ". The handwritten "
            "number is almost always one of these — snap your reading to the closest "
            "matching known number. Only return a number outside this list if you are "
            "certain it belongs to none of them.\n"
        )
    return rule


# Built per-call so the current property list + categories are always injected.
def _user_prompt(known_properties=None) -> str:
    return (
        "Extract the following from this receipt and return a single JSON object.\n\n"
        "Fields:\n"
        + _property_rule(known_properties)
        + "- category: the type of work. MUST be exactly one of: "
        + ", ".join(storage.category_names()) + ". Use the handwritten word as "
        "the strongest signal; if absent, infer from the items. "
        + (f"Use '{storage.category_fallback()}' for anything that doesn't fit the "
           "others. " if storage.category_fallback() else "")
        + "null if unsure.\n"
        "- amount: a number (no currency symbol). RULE: if any single line item or price is "
        "CIRCLED or hand-marked, return THAT item's price. Otherwise return the receipt's "
        "GRAND TOTAL (the amount actually paid, including tax). null if unreadable.\n"
        "- amount_basis: 'circled_item' if a specific item was circled/marked, else "
        "'receipt_total', else 'unknown'.\n"
        "- is_item_circled: true/false — was a specific line item circled or hand-marked?\n"
        "- vendor: store/merchant name, or null.\n"
        "- receipt_date: the purchase date as 'YYYY-MM-DD', or null.\n"
        "- confidence: your confidence 0.0-1.0 that amount + property_number are correct.\n"
        "- notes: a short note about anything ambiguous (e.g. 'handwriting smudged'). May be empty.\n\n"
        "Read amounts and the handwritten number very carefully. Return ONLY the JSON object."
    )


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        if not config.OPENAI_API_KEY:
            raise RuntimeError("OPENAI_API_KEY is not set (check .env or ../tv-script/.env)")
        _client = OpenAI(api_key=config.OPENAI_API_KEY)
    return _client


# ----------------------------------------------------------------------------
# Image / PDF -> JPEG bytes
# ----------------------------------------------------------------------------
def _img_to_jpeg(img: Image.Image) -> bytes:
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    scale = min(1.0, MAX_DIM / max(w, h))
    if scale < 1.0:
        img = img.resize((int(w * scale), int(h * scale)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def load_as_jpegs(path) -> list[bytes]:
    """Return a list of JPEG byte-strings (one per page) for an image or PDF."""
    path = Path(path)
    ext = path.suffix.lower()
    pages: list[bytes] = []
    if ext == ".pdf":
        doc = fitz.open(path)
        try:
            for i, page in enumerate(doc):
                if i >= MAX_PDF_PAGES:
                    break
                pix = page.get_pixmap(dpi=200)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                pages.append(_img_to_jpeg(img))
        finally:
            doc.close()
    else:
        with Image.open(path) as img:
            pages.append(_img_to_jpeg(img))
    if not pages:
        raise ValueError(f"No pages could be read from {path}")
    return pages


def _data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()


# ----------------------------------------------------------------------------
# Single extraction + normalization
# ----------------------------------------------------------------------------
def _extract_once(data_urls: list[str], temperature: float, known_properties=None) -> dict:
    content = [{"type": "text", "text": _user_prompt(known_properties)}]
    for url in data_urls:
        content.append({"type": "image_url", "image_url": {"url": url, "detail": "high"}})
    resp = _get_client().chat.completions.create(
        model=config.OPENAI_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        temperature=temperature,
        response_format={"type": "json_object"},
        max_tokens=900,
    )
    return _normalize(json.loads(resp.choices[0].message.content))


def _normalize(raw: dict) -> dict:
    return {
        "property_number": _norm_property(raw.get("property_number")),
        "category": _norm_category(raw.get("category")),
        "amount": _norm_amount(raw.get("amount")),
        "amount_basis": _norm_basis(raw.get("amount_basis")),
        "is_item_circled": bool(raw.get("is_item_circled")),
        "vendor": _norm_str(raw.get("vendor")),
        "receipt_date": _norm_date(raw.get("receipt_date")),
        "confidence": _norm_float(raw.get("confidence")),
        "notes": _norm_str(raw.get("notes")) or "",
    }


def _norm_str(v):
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def _norm_property(v):
    if v is None:
        return None
    digits = re.sub(r"\D", "", str(v))
    return digits or None


def _norm_category(v):
    if v is None:
        return None
    key = str(v).strip().lower()
    if not key:
        return None
    syn = storage.category_synonyms()
    if key in syn:
        return syn[key]
    # Any word we don't recognize falls back to the configured catch-all
    # category (or None -> flagged for review, if no catch-all is set).
    return storage.category_fallback()


def _norm_amount(v):
    if v is None or v == "":
        return None
    try:
        cleaned = re.sub(r"[^\d.\-]", "", str(v))
        if cleaned in ("", "-", "."):
            return None
        return round(float(cleaned), 2)
    except (ValueError, TypeError):
        return None


def _norm_basis(v):
    v = (str(v).strip().lower() if v is not None else "")
    return v if v in ("circled_item", "receipt_total", "unknown") else "unknown"


def _norm_float(v):
    try:
        return max(0.0, min(1.0, float(v)))
    except (ValueError, TypeError):
        return None


def _norm_date(v):
    if not v:
        return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%b %d, %Y",
                "%B %d, %Y", "%m/%d", "%Y/%m/%d"):
        try:
            d = datetime.strptime(s, fmt)
            if d.year == 1900:  # formats without a year
                d = d.replace(year=datetime.now().year)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


# ----------------------------------------------------------------------------
# Consensus over N runs
# ----------------------------------------------------------------------------
def _majority(values):
    """Return (value, count) for the most common non-None value, or (None, 0)."""
    vals = [v for v in values if v is not None]
    if not vals:
        return None, 0
    return Counter(vals).most_common(1)[0]


def extract(path, known_properties=None) -> dict:
    """Read a receipt CONSENSUS_RUNS times and merge into one result.

    `known_properties` is the property registry (number -> info); when supplied
    the model is told the valid numbers so it snaps the handwritten reading to a
    real property.

    Returns a dict with the merged fields plus:
      needs_review (bool), review_reasons (list[str]),
      runs (list of the raw per-run results), agreement (dict of counts).
    Also returns `preview_jpeg` (bytes of page 1) for display/archiving.
    """
    pages = load_as_jpegs(path)
    data_urls = [_data_url(j) for j in pages]

    runs = []
    for i in range(config.CONSENSUS_RUNS):
        # First run at temp 0 (most likely reading); later runs warmer to vary.
        temp = 0.0 if i == 0 else config.CONSENSUS_TEMPERATURE
        runs.append(_extract_once(data_urls, temp, known_properties))

    n = len(runs)
    need = 2 if n >= 2 else 1  # majority threshold

    prop, prop_c = _majority([r["property_number"] for r in runs])
    cat, cat_c = _majority([r["category"] for r in runs])
    amt, amt_c = _majority([r["amount"] for r in runs])
    # Date is tax-critical: it decides which year the expense is filed under.
    date, date_c = _majority([r["receipt_date"] for r in runs])

    reasons = []
    if prop is None or prop_c < need:
        reasons.append("Property number unclear across reads")
    if cat is None or cat_c < need:
        reasons.append("Category unclear across reads")
    if amt is None or amt_c < need:
        reasons.append("Amount unclear across reads")
    if date is None or date_c < need:
        reasons.append("Date missing or unclear — sets the tax year")

    unanimous = (prop_c == n and cat_c == n and amt_c == n and date_c == n)
    needs_review = bool(reasons) or not unanimous

    # Secondary fields: take majority / first non-null.
    basis, _ = _majority([r["amount_basis"] for r in runs])
    circled, _ = _majority([r["is_item_circled"] for r in runs])
    vendor, _ = _majority([r["vendor"] for r in runs])
    confidences = [r["confidence"] for r in runs if r["confidence"] is not None]
    avg_conf = round(sum(confidences) / len(confidences), 2) if confidences else None
    notes = next((r["notes"] for r in runs if r.get("notes")), "")

    return {
        "property_number": prop,
        "category": cat,
        "amount": amt,
        "amount_basis": basis or "unknown",
        "is_item_circled": bool(circled),
        "vendor": vendor,
        "receipt_date": date,
        "confidence": avg_conf,
        "notes": notes,
        "needs_review": needs_review,
        "review_reasons": reasons,
        "agreement": {
            "runs": n,
            "property_number": prop_c,
            "category": cat_c,
            "amount": amt_c,
            "receipt_date": date_c,
            "unanimous": unanimous,
        },
        "runs": runs,
        "preview_jpeg": pages[0],
    }
