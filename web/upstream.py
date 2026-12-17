"""The single import point for the parser and the OCR engines in shared/, and for the estimator.

What the UI borrows from the bid-tab parser (shared/parse_bidtabs.py), from the estimator (web/estimate_low_bid.py) and from the OCR
modules goes through here, so if one of them is renamed or reorganised there is one file to fix instead of a dozen call sites.

Why borrow rather than reimplement: the earlier bids are keyed by the parser's own functions, desc_norm by norm_desc() and the unit
by norm_unit(). If the UI read a takeoff line with its own, slightly different rules, lookups would miss for reasons nobody could
see. shared/ is read-only for the UI -- nothing here writes to it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys

log = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED_DIR = os.path.join(ROOT, "shared")

if SHARED_DIR not in sys.path:
    sys.path.insert(0, SHARED_DIR)

#: True when shared/parse_bidtabs.py imported cleanly. The UI shows a banner when
#: it did not, because reading a line silently degrades on the fallbacks.
PARSER_AVAILABLE = False
IMPORT_ERROR = ""

try:
    import parse_bidtabs as _pb  # type: ignore

    norm_desc = _pb.norm_desc
    norm_unit = _pb.norm_unit
    unit_from_description = _pb.unit_from_description
    KNOWN_UNITS = set(_pb.KNOWN_UNITS)
    read_xlsx = _pb.read_xlsx
    read_pdf_best = _pb.read_pdf_best
    PARSER_VERSION = getattr(_pb, "PARSER_VERSION", "")
    PARSER_AVAILABLE = True
except Exception as e:  # noqa: BLE001
    IMPORT_ERROR = "%s: %s" % (type(e).__name__, e)
    PARSER_VERSION = ""
    log.error("shared/parse_bidtabs.py did not import (%s); using degraded "
              "fallback normalisers. Lines WILL be read worse.",
              IMPORT_ERROR)

    _FALLBACK_UNITS = {
        "ls": "LS", "lump sum": "LS", "lf": "LF", "sy": "SY", "sf": "SF",
        "cy": "CY", "cf": "CF", "ea": "EA", "each": "EA", "mo": "MO",
        "day": "DAY", "hr": "HR", "ton": "TON", "lb": "LB", "gal": "GAL",
        "ac": "AC", "sta": "STA", "allow": "ALLOW", "alw": "ALLOW",
        "lot": "LOT", "ft": "LF", "vf": "VF",
    }
    KNOWN_UNITS = set(_FALLBACK_UNITS.values())

    def norm_desc(d):  # type: ignore[misc]
        s = str(d or "").lower()
        s = s.replace('"', " in ")
        s = re.sub(r"[^a-z0-9 ]+", " ", s)
        return re.sub(r"\s+", " ", s).strip()

    def norm_unit(v):  # type: ignore[misc]
        s = str(v or "").strip().lower().rstrip(".")
        if not s:
            return ""
        return _FALLBACK_UNITS.get(s, str(v).upper().strip())

    def unit_from_description(unit_raw, desc):  # type: ignore[misc]
        return ""

    def read_xlsx(path, stats):  # type: ignore[misc]
        raise RuntimeError(
            "shared/parse_bidtabs.py is unavailable (%s); bid-tabulation import "
            "is disabled." % IMPORT_ERROR)

    def read_pdf_best(path, stats):  # type: ignore[misc]
        raise RuntimeError(
            "shared/parse_bidtabs.py is unavailable (%s); bid-tabulation import "
            "is disabled." % IMPORT_ERROR)


# An amount per 100 linear feet is not a per-foot price. Preserve the printed
# unit at intake; build_items converts the quantity for the estimator.
_GROUPED_LINEAR_UNIT = re.compile(
    r"^(?:per\s+)?(\d+(?:[.,]\d+)?)\s*(?:l\.?\s*f\.?|ft\.?|linear\s+(?:feet|foot))$", re.I)


def takeoff_unit(value):
    raw = " ".join(str(value or "").split())
    match = _GROUPED_LINEAR_UNIT.fullmatch(raw)
    if match:
        count = match.group(1)
        if re.fullmatch(r"1(?:\.0+)?", count):
            return "LF"
        if re.fullmatch(r"100(?:\.0+)?", count):
            return "100 LF"
        return raw.upper()
    return norm_unit(raw)


def unresolved_linear_unit(value):
    return bool(_GROUPED_LINEAR_UNIT.fullmatch(str(value or "").strip())
                and takeoff_unit(value) not in ("LF", "100 LF"))


def read_line(description, unit_raw):
    """desc_norm, unit and unit_known of a takeoff line, by the parser's own steps: the normalised description, then the unit; a bare
    YD or SQ that the row's own words resolve (unit_from_description) takes that unit."""
    desc = str(description or "").strip()
    raw = str(unit_raw or "").strip()
    printed_unit = takeoff_unit(raw)
    unit = "LF" if printed_unit == "100 LF" else printed_unit
    if raw and unit not in KNOWN_UNITS:
        unit = unit_from_description(raw, desc) or unit
    return {"desc_norm": norm_desc(desc), "unit": unit,
            "unit_known": bool(unit) and unit in KNOWN_UNITS}


# ---------------------------------------------------------------------------
# The production estimator -- web/estimate_low_bid.py, read-only
# ---------------------------------------------------------------------------
#
# The UI prices ONLY through this module (web/engine_production.py wraps it).

ESTIMATOR_AVAILABLE = False
ESTIMATOR_ERROR = ""
estimator = None
try:
    import estimate_low_bid as estimator  # type: ignore  # noqa: F811
    ESTIMATOR_AVAILABLE = True
except Exception as e:  # noqa: BLE001
    ESTIMATOR_ERROR = "%s: %s" % (type(e).__name__, e)
    log.error("web/estimate_low_bid.py did not import (%s); nothing can be "
              "priced.", ESTIMATOR_ERROR)


def file_md5(path):
    """md5 of a file's bytes (as `md5` prints it), or "" when unreadable."""
    h = hashlib.md5()
    try:
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
    except OSError:
        return ""
    return h.hexdigest()


def program_md5(name):
    """md5 of one of the project's programs, named from the project's folder."""
    return file_md5(os.path.join(ROOT, name))


# ---------------------------------------------------------------------------
# OCR -- owned by the modelling session, not yet delivered.
# ---------------------------------------------------------------------------
#
# Agreed interface:  extract_words(path_or_image) -> list[dict]
# each dict with keys: text, x0, x1, top   (same shape as pdfplumber's
# extract_words(), so the coordinate column-splitting logic is reusable).
#
# Until shared/ocr_extract.py lands, OCR_AVAILABLE is False and the UI refuses to
# produce an estimate from an image rather than inventing line items. See
# web/ingest/ocr.py.

OCR_AVAILABLE = False
OCR_IMPORT_ERROR = "shared/ocr_extract.py not delivered yet"
extract_words = None

try:
    import ocr_extract as _ocr  # type: ignore

    if hasattr(_ocr, "extract_words"):
        extract_words = _ocr.extract_words
        OCR_AVAILABLE = True
        OCR_IMPORT_ERROR = ""
    else:
        OCR_IMPORT_ERROR = ("shared/ocr_extract.py imported but has no "
                            "extract_words(path_or_image) function")
except Exception as e:  # noqa: BLE001
    OCR_IMPORT_ERROR = "%s: %s" % (type(e).__name__, e)


# ---------------------------------------------------------------------------
# OCR for scanned PDFs -- the pipeline's own engines (shared/ocr_engines.py)
# ---------------------------------------------------------------------------
#
# Apple Vision, RapidOCR (in .venv) and Tesseract (tools/), whichever this
# machine has, all offline. ocr_pages() renders each page and lays the words
# out as text rows; web/ingest/takeoff.py parses those rows.

PDF_OCR_ENGINES = []
PDF_OCR_ERROR = ""
try:
    import ocr_engines  # type: ignore
    PDF_OCR_ENGINES = list(ocr_engines.available_engines())
except Exception as e:  # noqa: BLE001
    PDF_OCR_ERROR = "%s: %s" % (type(e).__name__, e)


def _tesseract_turns(path):
    """{page: degrees} that set each page upright, by Tesseract's own
    orientation detection (the pipeline's ocr_engines.osd_turn). Apple Vision
    and RapidOCR find a page's orientation themselves; Tesseract reads a
    sideways scan as noise (a 46-page sideways bid tab: 1.8k characters
    read without the turns, 89k with them)."""
    import fitz
    turns = {}
    doc = fitz.open(str(path))
    try:
        for i, page in enumerate(doc):
            turns[i + 1] = ocr_engines.osd_turn(page) or 0
    finally:
        doc.close()
    return turns


def ocr_pdf_pages(path, dpi=300, engine=None):
    """({page: laid-out text}, engine) for a scanned PDF, or ({}, "")."""
    if not PDF_OCR_ENGINES:
        return {}, ""
    import tempfile
    from pathlib import Path
    eng = engine or PDF_OCR_ENGINES[0]
    rots = _tesseract_turns(path) if eng.startswith("tess") else None
    with tempfile.TemporaryDirectory(prefix="ui_ocr_") as tmp:
        return ocr_engines.ocr_pages(Path(path), dpi, Path(tmp), eng, rots=rots), eng


def status() -> dict:
    return {
        "pdf_ocr_engines": PDF_OCR_ENGINES,
        "pdf_ocr_error": PDF_OCR_ERROR,
        "parser_available": PARSER_AVAILABLE,
        "parser_error": IMPORT_ERROR,
        "parser_version": PARSER_VERSION,
        "estimator_available": ESTIMATOR_AVAILABLE,
        "estimator_error": ESTIMATOR_ERROR,
        "ocr_available": OCR_AVAILABLE,
        "ocr_error": OCR_IMPORT_ERROR,
    }
