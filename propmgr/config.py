"""Central configuration. Reads from environment / .env with sensible defaults.

The OpenAI key is looked up in this order:
  1. real environment variable OPENAI_API_KEY
  2. this project's .env
  3. ../tv-script/.env  (fallback, so it "just works" on this machine)
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# 1 + 2: project .env (does not override anything already in the real env)
load_dotenv(BASE_DIR / ".env")

# 3: fallback to the tv-script repo key if we still don't have one
if not os.getenv("OPENAI_API_KEY"):
    _fallback = BASE_DIR.parent / "tv-script" / ".env"
    if _fallback.exists():
        load_dotenv(_fallback, override=False)


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(p)).resolve()


# --- Database ---
DATABASE_URL = os.getenv("DATABASE_URL", "")

# --- OpenAI ---
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")

# --- Folders ---
WATCH_DIR = _expand(os.getenv("WATCH_DIR", "~/PropertyReceipts/inbox"))
DATA_DIR = _expand(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
RECEIPTS_DIR = DATA_DIR / "receipts"
RENT_DIR = DATA_DIR / "rent"
REGISTRY_PATH = DATA_DIR / "properties.json"
CATEGORIES_PATH = DATA_DIR / "categories.json"

IMAGES_DIR = _expand(os.getenv("IMAGES_DIR", str(BASE_DIR / "images")))
DOCUMENTS_DIR = _expand(os.getenv("DOCUMENTS_DIR", str(BASE_DIR / "documents")))
DOCUMENTS_CATALOG = DATA_DIR / "documents.json"
PUBLIC_FORMS_DIR = _expand(os.getenv("PUBLIC_FORMS_DIR", str(BASE_DIR / "public_forms")))
PROCESSED_DIR = IMAGES_DIR / "processed"
FAILED_DIR = IMAGES_DIR / "failed"
DUPLICATES_DIR = IMAGES_DIR / "duplicates"

LOGS_DIR = _expand(os.getenv("LOGS_DIR", str(BASE_DIR / "logs")))

# --- Domain ---
# The category list is user-editable (Categories tab -> data/categories.json).
# These defaults only seed that file the first time; each category can carry
# aliases the vision model might return, which normalize back to the name.
DEFAULT_CATEGORIES = [
    {"name": "electrical", "aliases": ["electric", "elec"]},
    {"name": "plumbing", "aliases": ["plumb", "plumber"]},
    {"name": "appliance", "aliases": ["appliances"]},
    {"name": "labor", "aliases": ["labour"]},
    {"name": "wood", "aliases": ["lumber", "carpentry", "framing", "trim"]},
    {"name": "paint", "aliases": ["painting"]},
    {"name": "general", "aliases": ["misc", "miscellaneous", "other", "supplies", "hardware"]},
]
# The catch-all bucket an unrecognized word falls back to (null = flag for review).
DEFAULT_FALLBACK_CATEGORY = "general"

# --- Reading / consensus ---
CONSENSUS_RUNS = int(os.getenv("CONSENSUS_RUNS", "3"))
CONSENSUS_TEMPERATURE = float(os.getenv("CONSENSUS_TEMPERATURE", "0.35"))

# --- Auto-import from scanner / SD card ---
# If set (volume name like "ISCAN" or a full path), only that volume is imported
# and its whole contents are trusted. If blank, only volumes containing a DCIM
# folder are imported (so a random data/backup drive is never crawled).
SCANNER_VOLUME = os.getenv("SCANNER_VOLUME", "").strip()
IMPORT_POLL_SECONDS = int(os.getenv("IMPORT_POLL_SECONDS", "4"))

# --- Web UI ---
# Railway injects PORT; fall back to WEB_PORT for local dev.
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "5000")))

# --- Misc ---
NOTIFY = os.getenv("NOTIFY", "true").lower() in ("1", "true", "yes", "on")

SUPPORTED_EXTS = {
    ".jpg", ".jpeg", ".png", ".pdf", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic",
}


# --- Public forms ---
# Edit this list to add or remove downloadable forms on the /apply page.
# Drop PDF/DOC files into the public_forms/ directory and reference them here.
FORMS_CONFIG: list[dict] = [
    # {
    #   "name": "Rental Application",
    #   "filename": "rental_application.pdf",
    #   "description": "Complete and return to apply for a unit.",
    # },
]

# --- Property listing docs ---
# Documents shown on every public /listing/<num> page.
# Replace with real filenames once files are uploaded to public_forms/.
LISTING_DOCS: list[dict] = [
    {"name": "Rental Application", "description": "Complete and return to apply for this unit."},
    {"name": "Pet Policy Addendum", "description": "Required for all pets. Contact us for details."},
    {"name": "Move-in Inspection Checklist", "description": "Documents the unit condition at move-in."},
]


def ensure_dirs() -> None:
    """Create every folder the app writes to."""
    for d in (WATCH_DIR, DATA_DIR, RECEIPTS_DIR, RENT_DIR, IMAGES_DIR,
              PROCESSED_DIR, FAILED_DIR, DUPLICATES_DIR, LOGS_DIR, DOCUMENTS_DIR,
              PUBLIC_FORMS_DIR):
        d.mkdir(parents=True, exist_ok=True)
