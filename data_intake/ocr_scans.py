"""OCR the bid tabulations that are image-only scans, and cache the text.

Why this stage exists
---------------------
18 files in the corpus carry no text layer at all: every text extractor
(pdftotext, pdfplumber, PyMuPDF) returns an empty string, because the page is
a photograph of a printed tabulation. They are not junk -- their names are
`Bid Tab`, `Bid Tabulation`, `Unit Prices` -- so leaving them as `unreadable`
silently drops real line-item tables out of the dataset.

Engines.  Every available engine reads the file, and the sidecar keeps the
reading in which the most schedule rows BALANCE (qty x unit price = extended
total, `ocr_verify.verify_file`).  That identity does not depend on the
engine, and a reading cannot gain balanced rows by being damaged, so it is a
fair referee.  Measured 2026-11-19 on the 18 scans that already had a Windows
sidecar (balanced / checkable rows): Windows 169/170, RapidOCR 207/224,
Tesseract psm 4 161/166, psm 6 152/157 -- and no engine won every file
(Coppell 2023-7089: Tesseract 66, Windows 13; Rowlett 2021-14: Windows 94,
Tesseract 4), hence best-of rather than one engine.
shared/ocr_engines.py holds the engines.  Vision fails inside Claude Code's
Bash sandbox and is then skipped for the rest of the run.  The Windows engine
made the 18 original sidecars, which are kept unless another engine balances
strictly more rows (copies in handoff/ocr_windows_sidecars/).
The chosen engine and every engine's score are written into the sidecar's
header and into data/external/_ocr_engine_choice.csv.

Which files, which pages (2026-11-19, round 2).  The audit's `unreadable`
class sees a whole FILE, so a scan inside a file with any text at all was
never OCR'd: Murphy's South Maxwell Creek and Southlake's Florence Tank tabs
are image pages behind a text-layer cover letter, the audit called both
`summary_only`, and they came out of the parse with 0 rows.  So the pages are
chosen one by one, from the PDF itself (page_survey / pages_to_ocr):
  * an IMAGE page -- under 30 characters of text and an image over 30% of
    the page -- is OCR'd;
  * an OVERPRINTED page -- over 15% of its glyphs drawn on a spot another,
    different glyph already holds (two text layers on top of each other) --
    is OCR'd too: what the eye sees there is not what the text layer says;
  * a VECTOR-GLYPH page -- under 200 text characters, no scan image over 30%
    of the page, and 200+ filled curve paths -- is OCR'd too: its words are
    drawn as outlines ("Microsoft: Print To PDF" of a spreadsheet, CAD
    exports), so it has neither a text layer nor an image (added 2026-11-21:
    NRH RFP 25-022's tab carried only its digital signature as text, 69
    characters, so the audit called the file readable and the image rule
    never fired; no sidecar, 0 rows);
  * every other page keeps its text layer.
In a file whose other pages have text, only target pages that look like a
bid tabulation are transcribed (table_pages: TABLE_MONEY amounts on the fast
engine's reading, words of a tabulation, no invoice): a council packet's
scanned letters, maps, invoices and signed forms (a 1295 certificate names
its signer) add nothing the parse can use.  A file with
no such page gets no sidecar.  A file that is scans throughout is read
whole, every page, as before.  A scanned page that carries its
    scanner's invisible OCR layer is read through that layer as before (212
    such pages measured, the worst still 55% clean words); build_line_items
    reads a sidecar only for a file whose text gives it no rows.
Files the audit could not read at all are OCR'd whole, as before.  In a
file with both kinds, the sidecar marks each page: `### PAGE n (OCR)` or
`### PAGE n (text layer)` (the text layer re-laid out from PyMuPDF's word
boxes), so the audit, which prefers a sidecar, still sees the whole document
(audit_external re-reads the text-layer pages with its own extractor), and
parse_ocr_sidecars reads rows from the OCR'd pages only.  Long council
packets carry dozens of scanned pages that are letters, maps and signatures:
each target page is first read with one fast engine (TRIAGE_ENGINES), and
only pages that look like a price table (TABLE_MONEY amounts or more) are
read by every engine.

Sideways scans.  A target page whose fast reading has few amounts is read
again turned 90 and 270 degrees; a turn that reads far more amounts is the
page's orientation for every engine (Midlothian's 2023 one-page tabs are
landscape scans set on portrait pages).

Table rules.  Each OCR'd page is also searched for horizontal table rules
(find_rules: a dark run over a quarter of the page width), written into the
page as `### RULE` lines between the text rows they separate.  A cell's
wrapped description lines then belong to the price row between the same two
rules; parse_ocr_sidecars falls back to the rows' vertical positions where a
page has none (older sidecars, unruled tabs).

The output is a cached sidecar per PDF under `data/external/_ocr/`, NOT a
rewritten PDF. Reasons:
  * OCR is slow and varies between engine versions; caching it keeps every
    later audit run reproducible and free;
  * the original files stay byte-identical, so the duplicate census and the
    provenance/leakage check still see what the city actually published;
  * `_ocr/` is excluded from the audit's own file walk, so the sidecars are
    never mistaken for source documents.

`audit_external.read_pdf_text` looks for the sidecar before trying anything
else, so once this has run the rest of the pipeline needs no special casing.

OCR text is approximate, and digits are its weak point ("5"/"S", "0"/"O",
"1"/"l") -- which is exactly the part that matters in a price table. So every
sidecar carries a header saying it is machine-read, and that header travels
with the text into the audit, so a number sourced from one can be traced back
and re-checked by eye before it is used in a bid.

Usage:
    python data_intake/ocr_scans.py                 # OCR every image page not yet read
    python data_intake/ocr_scans.py --list          # just show what would be done
    python data_intake/ocr_scans.py --dpi 400       # re-render higher and re-OCR
    python data_intake/ocr_scans.py --file <rel>    # one file
    python data_intake/ocr_scans.py --rescore       # also re-read files that HAVE a
                                                    # sidecar; replace it only when an
                                                    # engine balances strictly more rows
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "shared"))
import ocr_verify  # noqa: E402
import parse_ocr_sidecars as pos  # noqa: E402
from ocr_engines import available_engines, ocr_pages, osd_turn, render, rows_to_layout  # noqa: E402

ROOT = Path("data/external")
OCR_DIR = ROOT / "_ocr"
CHOICE_CSV = ROOT / "_ocr_engine_choice.csv"
TARGETS_CSV = ROOT / "_ocr_page_targets.csv"     # the pages the last survey would OCR

ENGINE_NAMES = {
    "vision": "Apple Vision VNRecognizeTextRequest (accurate, en-US, no language correction)",
    "rapid": "RapidOCR (rapidocr-onnxruntime, PaddleOCR models)",
    "tess4": "Tesseract 5 (eng, page segmentation 4)",
    "tess6": "Tesseract 5 (eng, page segmentation 6)",
    "windows": "Windows.Media.Ocr (en-US)",
}

HEADER = (
    "### MACHINE-READ (OCR) -- not a text layer from the PDF.\n"
    "### Source: {src}\n"
    "### Engine: {engine}, page rendered at {dpi} dpi.\n"
    "### Digits here are NOT reliable enough to bid from directly.\n"
    "### Verify any unit price against the PDF by eye before use.\n"
)


def find_rules(page, dpi: int, min_frac: float = 0.25, rot: int = 0):
    """y positions, in pixels at `dpi`, of the page's horizontal rules: a
    pixel row with a dark run (gaps under 4 px bridged) over min_frac of
    the page width.  A skewed scan's rules break into short runs and are
    not found -- the parser then falls back to positions."""
    import numpy as np
    pix = render(page, dpi, rot, gray=True)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    dark = a < 140
    k = 4
    w4 = dark.shape[1] // k
    if w4 == 0:
        return []
    d4 = dark[:, :w4 * k].reshape(dark.shape[0], w4, k).any(axis=2).astype(np.int8)
    need = min_frac * w4
    ys = []
    for y in np.nonzero(d4.sum(axis=1) >= need)[0]:
        e = np.diff(np.concatenate(([0], d4[y], [0])))
        st, en = np.nonzero(e == 1)[0], np.nonzero(e == -1)[0]
        if len(st) and (en - st).max() >= need:
            ys.append(int(y))
    out = []
    for y in ys:                                  # a rule is several pixels thick
        if out and y - out[-1][-1] <= 2:
            out[-1].append(y)
        else:
            out.append([y])
    return [sum(g) / len(g) for g in out]


def ocr_pdf(pdf: Path, dpi: int, tmp: Path, engine: str) -> str:
    """Every page of a PDF OCR'd, as sidecar page blocks (the whole-file form)."""
    texts = ocr_pages(pdf, dpi, tmp, engine)
    return "\n\n".join("### PAGE %d\n%s" % (n, t) for n, t in sorted(texts.items()))


def text_layer_page(page) -> str:
    """One page's own text layer, re-laid out from PyMuPDF's word boxes the
    way audit_external.read_pdf_text_mupdf does (points, ~5 pt a character)."""
    words = [(w[4], w[0], w[1]) for w in page.get_text("words")]
    return rows_to_layout(words, char_w=5.0, row_tol=3.0)


# ---------------------------------------------------------------- which pages

IMAGE_MAX_CHARS = 30      # a page with fewer text characters than this ...
IMAGE_MIN_COVER = 0.30    # ... and an image over this share of it is a scan
OVERPRINT_SHARE = 0.15    # glyphs drawn where a different glyph already is
OUTLINE_MAX_CHARS = 200   # a page with fewer text characters than this ...
OUTLINE_MIN_PATHS = 200   # ... and this many filled curve paths draws its words


def _glyph_paths(page) -> int:
    """Filled paths with a curve segment: letters and digits drawn as vector
    outlines.  Table rules and cell boxes are straight; chart lines are
    stroked, not filled.  Measured 2026-11-21 on data/external: outlined tabs
    281-3,194 per page (NRH, Carrollton, Frisco, Richardson), a CAD motor drawing 168,
    the TxDOT index binder's charts 102."""
    n = 0
    for d in page.get_drawings():
        if d.get("fill") is not None and any(it[0] == "c" for it in d.get("items", ())):
            n += 1
    return n


def _overprint(page) -> float:
    """Share of a page's glyphs drawn on the spot (to 1 pt) of a different
    glyph: two text layers printed over each other.  A glyph drawn twice in
    place (fake bold) is the same glyph and does not count."""
    seen, dup, n = {}, 0, 0
    for b in page.get_text("rawdict")["blocks"]:
        for ln in b.get("lines", []):
            for sp in ln.get("spans", []):
                for c in sp.get("chars", []):
                    ch = c["c"]
                    if not ch.strip():
                        continue
                    n += 1
                    k = (round(c["bbox"][0]), round(c["bbox"][1]))
                    if k in seen and seen[k] != ch:
                        dup += 1
                    seen.setdefault(k, ch)
    return dup / max(1, n)


def page_survey(pdf: Path, max_pages: int = 400):
    """Per page: text characters, image cover (share of the page), the
    overprinted-glyph share, and (near-empty pages only) the filled curve
    paths that draw outlined words."""
    import fitz
    out = []
    doc = fitz.open(str(pdf))
    try:
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            n_chars = len("".join(page.get_text("text").split()))
            area = abs(page.rect) or 1.0
            cover = 0.0
            try:
                for im in page.get_image_info():
                    cover += abs(fitz.Rect(im["bbox"]) & page.rect)
            except Exception:                                     # noqa: BLE001
                pass
            cover = min(1.0, cover / area)
            glyphs = 0
            if n_chars < OUTLINE_MAX_CHARS and cover <= IMAGE_MIN_COVER:
                try:   # only near-empty pages pay for get_drawings()
                    glyphs = _glyph_paths(page)
                except Exception:                                 # noqa: BLE001
                    glyphs = 0
            out.append({"page": i + 1, "chars": n_chars, "img_cover": cover,
                        "overprint": _overprint(page) if n_chars >= 80 else 0.0,
                        "glyphs": glyphs})
    finally:
        doc.close()
    return out


def pages_to_ocr(survey) -> dict:
    """{page number: reason} of the pages a reader can only get by OCR."""
    out = {}
    for s in survey:
        if s["chars"] < IMAGE_MAX_CHARS and s["img_cover"] > IMAGE_MIN_COVER:
            out[s["page"]] = "image"
        elif s["overprint"] > OVERPRINT_SHARE:
            out[s["page"]] = "overprinted text layer"
        elif (s["chars"] < OUTLINE_MAX_CHARS and s["img_cover"] <= IMAGE_MIN_COVER
              and s.get("glyphs", 0) >= OUTLINE_MIN_PATHS):
            out[s["page"]] = "vector glyphs"
    return out


def _survey_one(path):
    try:
        return path, pages_to_ocr(page_survey(Path(path))), ""
    except Exception as exc:                                      # noqa: BLE001
        return path, {}, str(exc)[:80]


_MONEY = re.compile(r"\$?\d{1,3}(?:,\d{3})*\.\d{2}\b")
WIN_BACKUP = Path("handoff/ocr_windows_sidecars")   # the PC's Windows readings


def score(full_text: str):
    """Sort key for one reading of a scan (header included).

    First what the sidecar parser can actually USE (parse_ocr_sidecars.
    yield_score): cells it keeps -- each passed qty x price = total and sits
    unambiguously under a named bidder -- counted in full when the row has a
    unit and half when it has none (a price without a unit stays in the
    letting's totals but never reaches a unit-price table; Coppell 2023-7089's
    Windows reading keeps 340 cells, 96 with a unit, its Tesseract reading
    320, all with units), and the bidders it names.  Then balanced
    multiplicative rows, balanced lump-sum rows, money tokens read.  The
    balanced-row count alone, used first on 2026-11-19, cannot see a reading
    that loses bidder names or the empty-cell markers that keep prices in
    their columns: NRH 4690 keeps 43 cells from its Windows reading and 24
    from the Vision one that count preferred.  No part of the key can rise
    because a reading got worse."""
    t = ocr_verify.verify_file(full_text)
    try:
        d = pos.yield_detail(full_text)
    except Exception:                                             # noqa: BLE001
        d = {"cells": 0, "with_unit": 0, "bidders": 0, "usable": 0.0}
    t.update(d)
    return (d["usable"], d["bidders"], t["mult_ok"], t["ls_ok"],
            len(_MONEY.findall(full_text))), t


def read_all(pdf: Path, dpi: int, engines, dead: set, pages=None, rules=None, rots=None):
    """{engine: {page: text}} from every live engine; {engine: Exception}
    where one failed (Vision is marked dead after its first failure)."""
    out = {}
    for eng in engines:
        if eng in dead:
            continue
        try:
            with tempfile.TemporaryDirectory() as td:
                out[eng] = ocr_pages(pdf, dpi, Path(td), eng, pages, rules, rots)
        except Exception as exc:                                  # noqa: BLE001
            if eng == "vision":
                dead.add(eng)      # sandboxed: fails every time, don't retry
            out[eng] = exc
    return out


def _fmt(t):
    return "%dc(%du)/%db %d/%d" % (t["cells"], t["with_unit"], t["bidders"], t["mult_ok"], t["mult"])


SKIP_DIRS = ("_ocr", "_pre2020", "dol", "txdot_archive")
TRIAGE_ENGINES = ("tess4", "rapid", "tess6", "vision", "windows")   # first available reads first
TABLE_MONEY = 6           # amounts on a page that make it worth every engine


def targets(survey: bool = True, only=None):
    """{relative path: {page: reason} or None (= every page)}.

    Files the audit could not read are OCR'd whole.  Read from _audit.csv
    rather than a hardcoded list: the set shrinks as the text extractors
    improve.  The existence check is not cosmetic: _audit.csv keeps rows for
    files the quarantine step moved out of the corpus (177 at the time of
    writing), and OCR would otherwise spend its time on excluded bids.

    Every other PDF is surveyed page by page (pages_to_ocr): a file whose
    image or overprinted pages the audit never looked at -- because some
    OTHER page had text -- gets those pages OCR'd.
    """
    out = {}
    ap = ROOT / "_audit.csv"
    if ap.exists():
        for r in csv.DictReader(ap.open(encoding="utf-8-sig")):
            if (r.get("classification") in ("unreadable", "") and r["file"].lower().endswith(".pdf")
                    and (ROOT / r["file"]).exists()):
                out[r["file"]] = None
    else:
        print("note: _audit.csv is missing (run data_intake/audit_external.py); surveying pages only")
    if not survey:
        return out
    from concurrent.futures import ProcessPoolExecutor
    files = [p for p in sorted(ROOT.rglob("*.pdf"))
             if not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)]
    files = [str(p) for p in files if p.relative_to(ROOT).as_posix() not in out]
    if only:
        files = [f for f in files if only in f]
    with ProcessPoolExecutor(max_workers=8) as ex:
        for path, pages, err in ex.map(_survey_one, files, chunksize=4):
            if pages:
                out[Path(path).relative_to(ROOT).as_posix()] = pages
    if not only:
        # every page a reader can only get by OCR, for qc_report's alarm on
        # scanned pages that were never read (qc_report.scans_not_read)
        with TARGETS_CSV.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["file", "page", "reason"])
            for rel in sorted(out):
                if out[rel] is None:
                    w.writerow([rel, "all", "audit: unreadable"])
                else:
                    for pg, why in sorted(out[rel].items()):
                        w.writerow([rel, pg, why])
    return out


def table_pages(texts: dict) -> set:
    """Pages of a fast OCR reading that look like a bid tabulation: TABLE_MONEY
    amounts or more, not an invoice or receipt, and words of a tabulation
    ('bid', 'tabulation', 'proposal', 'unit bid') on the page -- or on the
    page before, which this one continues."""
    out, prev = set(), None
    for pg in sorted(texts):
        t = texts[pg]
        ok = (len(_MONEY.findall(t)) >= TABLE_MONEY and not pos.invoice_page(t)
              and (pos._TAB_WORDS.search(t) is not None or prev == pg - 1))
        if ok:
            out.add(pg)
            prev = pg
    return out


def _sidecar_text(rel, dpi, engine_label, n_pages, ocr_texts, layer_texts, reasons, choice=""):
    """A sidecar: the MACHINE-READ header, then every page -- OCR'd pages
    from `ocr_texts`; in a file read only in part, the others from
    `layer_texts`, marked as the PDF's own text layer."""
    head = HEADER.format(src=rel, dpi=dpi, engine=engine_label) + choice
    partial = len(ocr_texts) < n_pages
    if partial:
        by = {}
        for pg, why in sorted((reasons or {}).items()):
            by.setdefault(why, []).append(str(pg))
        head += ("### OCR pages: %s; every other page is the PDF's own text layer.\n"
                 % "; ".join("%s (%s)" % (", ".join(v), k) for k, v in by.items()))
    blocks = []
    for n in range(1, n_pages + 1):
        if n in ocr_texts:
            blocks.append("### PAGE %d%s\n%s" % (n, " (OCR)" if partial else "", ocr_texts[n]))
        elif partial:
            blocks.append("### PAGE %d (text layer)\n%s" % (n, layer_texts.get(n, "")))
    return head + "\n" + "\n\n".join(blocks)


def main() -> int:
    import fitz
    ap = argparse.ArgumentParser()
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--file", default=None,
                    help="one path relative to data/external")
    ap.add_argument("--redo", action="store_true",
                    help="re-OCR even if cached, and replace the sidecar whatever it scores")
    ap.add_argument("--rescore", action="store_true",
                    help="also re-read files that have a sidecar (every sidecar under _ocr/); "
                         "replace one only when an engine scores strictly higher")
    ap.add_argument("--no-survey", action="store_true",
                    help="only the files the audit could not read (the pre-2026-11-19 behaviour)")
    args = ap.parse_args()

    if args.file:
        found = targets(survey=True, only=args.file)
        todo = {args.file: found.get(args.file)}
        if args.file not in found:
            # asked for by name: its image pages, else (no image page) every page
            pdf = ROOT / args.file
            pg = pages_to_ocr(page_survey(pdf)) if pdf.exists() else {}
            todo[args.file] = pg or None
    else:
        todo = targets(survey=not args.no_survey)
        if args.rescore:
            for p in OCR_DIR.rglob("*.txt"):
                rel = str(p.relative_to(OCR_DIR))[:-4]
                if (ROOT / rel).exists() and rel not in todo:
                    todo[rel] = None
    if not todo:
        print("nothing to OCR")
        return 0

    if args.list:
        judged = set()
        if CHOICE_CSV.exists():
            judged = {r["file"] for r in csv.DictReader(CHOICE_CSV.open(encoding="utf-8-sig"))
                      if r.get("chosen") == "none"}
        for rel in sorted(todo):
            sc = OCR_DIR / (rel + ".txt")
            pages = todo[rel]
            what = ("every page" if pages is None else
                    "pages " + ", ".join("%d %s" % kv for kv in sorted(pages.items())))
            state = "cached" if sc.exists() else "no tab" if rel in judged else "to do "
            print("  %s  %s  [%s]" % (state, rel, what))
        print("\n%d files" % len(todo))
        return 0

    engines = available_engines()
    print("engines: %s" % ", ".join(engines))
    OCR_DIR.mkdir(parents=True, exist_ok=True)
    dead, log = set(), []
    done = kept = skipped = failed = 0
    # files a previous run found no price table on (chosen 'none') are not
    # read again unless asked (--redo / --rescore / --file)
    judged = set()
    if CHOICE_CSV.exists() and not (args.redo or args.rescore or args.file):
        judged = {r["file"] for r in csv.DictReader(CHOICE_CSV.open(encoding="utf-8-sig"))
                  if r.get("chosen") == "none"}
    for n, rel in enumerate(sorted(todo), 1):
        pdf = ROOT / rel
        sidecar = OCR_DIR / (rel + ".txt")
        old = sidecar.read_text(encoding="utf-8") if sidecar.exists() else None
        if (old is not None or rel in judged) and not (args.redo or args.rescore):
            skipped += 1
            continue
        if not pdf.exists():
            print("[%d/%d] MISSING  %s" % (n, len(todo), rel))
            failed += 1
            continue
        reasons = todo[rel]
        with fitz.open(str(pdf)) as doc:
            n_pages = doc.page_count
            want = set(range(1, n_pages + 1)) if reasons is None else set(reasons)
            rules = {i + 1: find_rules(doc[i], args.dpi) for i in range(n_pages) if (i + 1) in want}
            layer = ({} if reasons is None else
                     {i + 1: text_layer_page(doc[i]) for i in range(n_pages)})
        # one fast engine first; only pages that look like a price table go
        # to every engine (a council packet's scanned letters do not)
        tri_eng = next((e for e in TRIAGE_ENGINES if e in engines and e not in dead), None)
        tri = read_all(pdf, args.dpi, [tri_eng], dead, want, rules).get(tri_eng) if tri_eng else None
        if not isinstance(tri, dict):
            tri = {}
        # a page whose reading has few amounts may be a tabulation scanned
        # sideways: it is read turned a quarter each way, and the turn that
        # reads the most amounts (TABLE_MONEY at least, twice the upright
        # reading's) is the page's orientation for every engine
        rots = {}
        # (a page that reads as text upright -- a letter, a form -- is not
        # turned: sideways print reads as debris, not as 40 real words)
        weak = [pg for pg in sorted(want) if len(_MONEY.findall(tri.get(pg, ""))) < TABLE_MONEY
                and len(re.findall(r"\b[A-Za-z][a-z]{2,}\b", tri.get(pg, ""))) < 40]
        # A page the PDF itself turns (/Rotate) may hold a scan set sideways
        # that reads as amounts anyway, column by column (Midlothian's 7th
        # Street tab): Tesseract's orientation detection decides those.
        with fitz.open(str(pdf)) as doc:
            for pg in sorted(want):
                if pg in weak or doc[pg - 1].rotation == 0:
                    continue
                turn = osd_turn(doc[pg - 1])
                if turn:
                    rrules = {pg: find_rules(doc[pg - 1], args.dpi, rot=turn)}
                    alt = read_all(pdf, args.dpi, [tri_eng], dead, {pg}, rrules,
                                   {pg: turn}).get(tri_eng) if tri_eng else None
                    if isinstance(alt, dict) and pg in alt:
                        tri[pg], rots[pg], rules[pg] = alt[pg], turn, rrules[pg]
        if weak and tri_eng:
            with fitz.open(str(pdf)) as doc:
                for rot in (90, 270):
                    rrules = {pg: find_rules(doc[pg - 1], args.dpi, rot=rot) for pg in weak}
                    alt = read_all(pdf, args.dpi, [tri_eng], dead, set(weak), rrules,
                                   {pg: rot for pg in weak}).get(tri_eng)
                    if not isinstance(alt, dict):
                        continue
                    for pg in weak:
                        n_alt = len(_MONEY.findall(alt.get(pg, "")))
                        n_cur = len(_MONEY.findall(tri.get(pg, "")))
                        if n_alt >= TABLE_MONEY and n_alt >= 2 * max(1, n_cur):
                            tri[pg], rots[pg], rules[pg] = alt[pg], rot, rrules[pg]
        table = table_pages(tri)
        whole = reasons is None or len(want) == n_pages
        if whole:
            # a file with no text elsewhere: every engine reads every page
            table = set(want)
        if not whole:
            # In a file that has text elsewhere, only its scanned price
            # tables are transcribed: a signed form, a letter or a map page
            # adds nothing the parse can use (and a 1295 form's signer is no
            # business of this data); no table at all -> no sidecar.
            if not table:
                print("[%d/%d] no table %s  [%s: no page with %d+ amounts]" % (
                    n, len(todo), rel, " ".join("%d:%s" % kv for kv in sorted(reasons.items())),
                    TABLE_MONEY))
                log.append({"file": rel, "chosen": "none", "dpi": args.dpi,
                            "pages": " ".join("%d:%s" % kv for kv in sorted(reasons.items())),
                            "table_pages": "", "scores": "no price table on the target pages",
                            "replaced": "no"})
                skipped += 1
                continue
            want = set(table)
            reasons = {pg: why for pg, why in reasons.items() if pg in want}
        others = [e for e in engines if e != tri_eng]
        bodies = read_all(pdf, args.dpi, others, dead, table, rules, rots) if table else {}
        if tri:
            bodies[tri_eng] = tri
        cands = {}
        for e, b in bodies.items():
            if not isinstance(b, dict):
                continue
            texts = {pg: (b.get(pg) if pg in table else tri.get(pg, "")) for pg in want}
            if any(v is None for v in texts.values()):
                continue
            cands[e] = _sidecar_text(rel, args.dpi, ENGINE_NAMES[e], n_pages, texts, layer, reasons)
        if not args.redo:
            if old is not None:
                cands["existing"] = old
            wb = WIN_BACKUP / (rel + ".txt")
            if wb.exists():
                wtxt = wb.read_text(encoding="utf-8")
                if wtxt != old:
                    cands["windows_backup"] = wtxt
        if not cands:
            print("[%d/%d] FAILED   %s: no engine could read it: %s" % (
                n, len(todo), rel, {e: str(b)[:80] for e, b in bodies.items()}))
            failed += 1
            continue
        scored = {k: score(v) for k, v in cands.items()}
        order = ["existing", "windows_backup"] + engines        # tie-break: keep what is there
        best = max(cands, key=lambda k: (scored[k][0], -order.index(k)))
        pages_s = ("all" if reasons is None else
                   " ".join("%d:%s" % (pg, why) for pg, why in sorted(reasons.items())))
        if rots:
            pages_s += " | turned " + " ".join("%d:%d" % kv for kv in sorted(rots.items()))
        rec = {"file": rel, "chosen": best, "dpi": args.dpi, "pages": pages_s,
               "table_pages": " ".join(str(pg) for pg in sorted(table)),
               "scores": "; ".join(["%s %s" % (k, _fmt(scored[k][1])) for k in cands]
                                   + ["%s error" % e for e, b in bodies.items()
                                      if not isinstance(b, dict)])}
        if old is not None:
            rec["existing"] = _fmt(score(old)[1])
        if best == "existing":
            rec["replaced"] = "no"
            log.append(rec)
            print("[%d/%d] kept     %s  (%s)" % (n, len(todo), rel, rec["scores"]))
            kept += 1
            continue
        rec["replaced"] = "yes" if old is not None else "new"
        if best == "windows_backup":
            text_out = cands[best]                      # the PC's sidecar, as it was
        else:
            choice = ("### Engine choice: most usable cells (sidecar parser; a cell without a "
                      "unit counts half), then balanced rows, of: %s\n" % rec["scores"])
            b = bodies[best]
            texts = {pg: (b.get(pg) if pg in table else tri.get(pg, "")) for pg in want}
            text_out = _sidecar_text(rel, args.dpi, ENGINE_NAMES[best], n_pages, texts, layer,
                                     reasons, choice)
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(text_out, encoding="utf-8")
        log.append(rec)
        print("[%d/%d] %-14s %s  %s  [%s]" % (n, len(todo), best, _fmt(scored[best][1]), rel,
                                              pages_s))
        done += 1

    if log:
        old_rows = []
        if CHOICE_CSV.exists():
            old_rows = [r for r in csv.DictReader(CHOICE_CSV.open(encoding="utf-8-sig"))
                        if r["file"] not in {x["file"] for x in log}]
        cols = ["file", "chosen", "dpi", "pages", "table_pages", "scores", "existing", "replaced"]
        with CHOICE_CSV.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in old_rows + log:
                w.writerow({c: r.get(c, "") for c in cols})

    print("\nOCR'd %d, kept existing %d, already cached %d, failed %d" % (done, kept, skipped, failed))
    print("sidecars -> %s   engine choices -> %s" % (OCR_DIR, CHOICE_CSV))
    if done:
        print("now re-run: python data_intake/audit_external.py && "
              "python data_intake/index_external.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
