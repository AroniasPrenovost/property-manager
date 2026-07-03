"""Turn a freshly-scanned file into a saved receipt record.

process_file() is the single entry point used by both the folder watcher and the
manual CLI tool.
"""
import hashlib
import shutil
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from . import config, notify, storage, vision


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _already_processed(file_hash: str) -> bool:
    for rec in storage.all_records():
        if rec.get("source_hash") == file_hash:
            return True
    return False


def build_record(extracted: dict, src_path: Path, file_hash: str,
                 preview_rel: str, source_rel: str) -> dict:
    """Assemble the final record dict from a vision result."""
    prop = extracted.get("property_number")

    # Attach the human address from the registry.
    address, property_known = None, False
    if prop:
        registry = storage.load_registry()
        entry = registry.get(str(prop))
        if entry is not None:
            address = entry.get("address")
            property_known = bool(address)
        elif not registry:
            # No property list set up yet — bootstrap a stub so the number is
            # tracked (first-run / pre-setup behavior).
            entry = storage.ensure_property(prop)
            address = entry.get("address")
            property_known = bool(address)
        else:
            # A property list exists but this number isn't in it — likely a
            # misread. Keep the number but flag it for review instead of
            # silently inventing a new property.
            extracted.setdefault("review_reasons", []).append(
                f"Property #{prop} is not in your property list")
            extracted["needs_review"] = True
    else:
        extracted.setdefault("review_reasons", []).append("No property number read")
        extracted["needs_review"] = True

    # Year for filing: prefer the receipt date, else today.
    rdate = extracted.get("receipt_date")
    if rdate:
        year = rdate[:4]
    else:
        year = str(datetime.now().year)

    return {
        "id": uuid.uuid4().hex[:12],
        "property_number": prop,
        "property_address": address,
        "property_known": property_known,
        "year": year,
        "category": extracted.get("category"),
        "amount": extracted.get("amount"),
        "amount_basis": extracted.get("amount_basis"),
        "is_item_circled": extracted.get("is_item_circled"),
        "vendor": extracted.get("vendor"),
        "receipt_date": rdate,
        "confidence": extracted.get("confidence"),
        "notes": extracted.get("notes", ""),
        "needs_review": extracted.get("needs_review", False),
        "review_reasons": extracted.get("review_reasons", []),
        "agreement": extracted.get("agreement"),
        "runs": extracted.get("runs"),
        "source_image": source_rel,
        "preview_image": preview_rel,
        "source_filename": src_path.name,
        "source_hash": file_hash,
        "model": config.OPENAI_MODEL,
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "edited": False,
    }


def process_file(path) -> dict | None:
    """Read, store, and archive one scanned file. Returns the saved record.

    On failure the file is moved to images/failed/ and a notification is sent.
    """
    path = Path(path)
    config.ensure_dirs()

    try:
        file_hash = _file_hash(path)
        if _already_processed(file_hash):
            print(f"[skip] already processed: {path.name}")
            try:
                config.DUPLICATES_DIR.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    shutil.move(str(path),
                                str(config.DUPLICATES_DIR / f"{path.stem}_{file_hash[:6]}{path.suffix.lower()}"))
            except Exception:
                pass
            return None

        print(f"[read] {path.name} ...")
        extracted = vision.extract(path, known_properties=storage.load_registry())

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        prop = extracted.get("property_number") or "unknown"
        base = f"{stamp}_{prop}_{file_hash[:6]}"

        # Archive the original file.
        source_dest = config.PROCESSED_DIR / f"{base}{path.suffix.lower()}"
        shutil.move(str(path), source_dest)

        # Write a JPEG preview (page 1) for the web UI.
        preview_dest = config.PROCESSED_DIR / f"{base}.preview.jpg"
        preview_dest.write_bytes(extracted.pop("preview_jpeg"))

        source_rel = source_dest.relative_to(config.IMAGES_DIR).as_posix()
        preview_rel = preview_dest.relative_to(config.IMAGES_DIR).as_posix()

        record = build_record(extracted, path, file_hash, preview_rel, source_rel)
        storage.add_receipt(record)

        _notify_result(record)
        print(f"[saved] property={record['property_number']} "
              f"category={record['category']} amount={record['amount']} "
              f"needs_review={record['needs_review']}")
        return record

    except Exception as exc:  # noqa: BLE001 — keep the watcher alive
        traceback.print_exc()
        try:
            config.FAILED_DIR.mkdir(parents=True, exist_ok=True)
            if path.exists():
                shutil.move(str(path), str(config.FAILED_DIR / path.name))
        except Exception:
            pass
        notify.notify("Receipt failed to scan",
                      f"{path.name}: {exc}. Moved to images/failed/.")
        return None


def _notify_result(record: dict) -> None:
    amt = record.get("amount")
    amt_s = f"${amt:,.2f}" if amt is not None else "amount unread"
    prop = record.get("property_number") or "??"
    cat = record.get("category") or "uncategorized"
    if record.get("needs_review"):
        notify.notify("Receipt needs review",
                      f"#{prop} {cat} {amt_s} — open Property Manager to confirm.")
    else:
        notify.notify("Receipt saved",
                      f"#{prop} {cat} {amt_s}")
