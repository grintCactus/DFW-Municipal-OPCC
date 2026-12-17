"""Reads scanned pages with the OCR engines of this machine and lays the words out as rows of text. Nothing leaves the machine.

The page uses it for a scanned upload, data_intake/ocr_scans.py for the scans among the public tabulations.

Engines, in the order of available_engines(): the page takes the first, ocr_scans.py the one that read a file best.
  * `vision` macOS Vision `VNRecognizeTextRequest` through pyobjc.  It fails
             inside Claude Code's Bash sandbox (measured 2026-11-19).
  * `windows` Windows.Media.Ocr through the PowerShell bridge `_win_ocr.ps1`
             (only on Windows).
  * `rapid`  RapidOCR (PaddleOCR models on onnxruntime; pip package
             rapidocr-onnxruntime).  Returns text segments; their words are
             spread across the segment's width.
  * `tess4`, `tess6`  Tesseract 5 (tools/tesseract, conda-forge) with page
             segmentation 4 (columns) and 6 (one block); word boxes from TSV.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

PS1 = Path(__file__).resolve().parent / "_win_ocr.ps1"
TESSERACT = Path(__file__).resolve().parent.parent / "tools" / "tesseract" / "bin" / "tesseract"


RULE_LINE = "### RULE"     # a horizontal table rule between two text rows


def rows_to_layout(words, char_w: float, row_tol: float, rules=None) -> str:
    """Rebuild a column-aligned page from OCR word boxes.

    The line-item patterns need description, unit and price on one line, so
    words are clustered into visual rows by y and padded out by x. char_w is
    in pixels here (the page is rendered at `dpi`), not points.

    rules: y positions (same pixels) of horizontal table rules on the page;
    each is written as a RULE_LINE between the two text rows it lies between
    (below the top of the one, above the top of the next).
    """
    if not words:
        return ""
    words = sorted(words, key=lambda w: (w[2], w[1]))
    rows, cur, cur_y = [], [], None
    for w in words:
        y = w[2]
        if cur_y is None or abs(y - cur_y) <= row_tol:
            cur.append(w)
            cur_y = y if cur_y is None else (cur_y + y) / 2
        else:
            rows.append(cur)
            cur, cur_y = [w], y
    if cur:
        rows.append(cur)
    rules = sorted(rules or [])
    out = []
    k = 0
    for r in rows:
        r.sort(key=lambda w: w[1])
        top = min(w[2] for w in r)
        n = 0
        while k < len(rules) and rules[k] < top:
            k += 1
            n += 1
        if n and out:
            out.append(RULE_LINE)
        line = ""
        for w in r:
            txt, x = w[0], w[1]
            col = int(x / char_w)
            if col < len(line):
                col = len(line) + 1
            line += " " * (col - len(line)) + txt
        out.append(line.rstrip())
    if k < len(rules) and out:
        out.append(RULE_LINE)
    return "\n".join(out)


def render(page, dpi: int, rot: int = 0, gray: bool = False):
    """The page as an image at `dpi`, turned `rot` degrees (a tabulation
    scanned sideways: Midlothian's 2023 one-page tabs are landscape scans
    on portrait pages)."""
    import fitz
    m = fitz.Matrix(dpi / 72.0, dpi / 72.0).prerotate(rot)
    return page.get_pixmap(matrix=m, colorspace=fitz.csGRAY if gray else fitz.csRGB)


def ocr_page_vision(png_bytes: bytes, width: int, height: int):
    """Word boxes from Apple Vision as (text, x_left, y_top) in page pixels.

    Vision gives one observation per text line, with a normalised box whose
    origin is the image's BOTTOM-left.  Each word's own box comes from
    boundingBoxForRange on that word's span of the line; NSString ranges count
    UTF-16 units, hence the encode() below.  Language correction is off: it
    "fixes" item codes and abbreviations into dictionary words, and the digits
    are the part that matters here.
    """
    import Vision
    from Foundation import NSData, NSMakeRange

    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    req.setRecognitionLanguages_(["en-US"])
    data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError("Vision failed: %s" % err)

    def u16(s, i):
        return len(s[:i].encode("utf-16-le")) // 2

    words = []
    for obs in req.results() or []:
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        rt = cands[0]
        line = str(rt.string())
        for m in re.finditer(r"\S+", line):
            a, b = u16(line, m.start()), u16(line, m.end())
            box, _err = rt.boundingBoxForRange_error_(NSMakeRange(a, b - a), None)
            if box is None:
                continue
            bb = box.boundingBox()
            x = bb.origin.x * width
            y = (1.0 - bb.origin.y - bb.size.height) * height
            words.append((m.group(0), x, y))
    return words


def ocr_page(png: Path):
    """Word boxes from Windows.Media.Ocr through the PowerShell bridge."""
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(PS1), str(png)],
        capture_output=True, timeout=600,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[:400])
    words = []
    for ln in r.stdout.decode("utf-8", "replace").splitlines():
        parts = ln.split("\t")
        if len(parts) < 5:
            continue
        try:
            words.append((parts[0], float(parts[1]), float(parts[2])))
        except ValueError:
            continue
    return words


_RAPID = None


def ocr_page_rapid(png: Path):
    """Word boxes from RapidOCR.  It returns text SEGMENTS (often one table
    cell, sometimes a run of cells); the words of a segment are spread across
    its width in proportion to their length, which is what rows_to_layout
    needs to put each number in its column."""
    global _RAPID
    if _RAPID is None:
        from rapidocr_onnxruntime import RapidOCR
        _RAPID = RapidOCR()
    res, _ = _RAPID(str(png))
    words = []
    for box, text, _score in res or []:
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        x0, x1, y0 = min(xs), max(xs), min(ys)
        parts = text.split()
        total = sum(len(w) for w in parts) + len(parts) - 1
        pos = 0
        for w in parts:
            words.append((w, x0 + (x1 - x0) * pos / max(total, 1), y0))
            pos += len(w) + 1
    return words


def ocr_page_tesseract(png: Path, psm: str, dpi: int):
    """Word boxes from Tesseract's TSV output (level 5 = word)."""
    import os
    env = dict(os.environ, OMP_THREAD_LIMIT="1",
               TESSDATA_PREFIX=str(TESSERACT.parent.parent / "share" / "tessdata"))
    r = subprocess.run([str(TESSERACT), str(png), "-", "--psm", psm, "--dpi", str(dpi), "tsv"],
                       capture_output=True, env=env, timeout=600)
    words = []
    for ln in r.stdout.decode("utf-8", "replace").splitlines()[1:]:
        p = ln.split("\t")
        if len(p) < 12 or p[0] != "5" or not p[11].strip():
            continue
        words.append((p[11].strip(), float(p[6]), float(p[7])))
    if not words and r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[:300])
    return words


def osd_turn(page, dpi: int = 150):
    """The turn (0, 90 or 270 degrees, as render() takes it) that sets a
    page's print upright, by Tesseract's orientation detection: each turn is
    rendered and asked, and the one Tesseract reads as upright ('Rotate: 0')
    with the most confidence wins.  None without Tesseract's osd data."""
    import os
    osd = TESSERACT.parent.parent / "share" / "tessdata" / "osd.traineddata"
    if not (TESSERACT.exists() and osd.exists()):
        return None
    env = dict(os.environ, OMP_THREAD_LIMIT="1",
               TESSDATA_PREFIX=str(TESSERACT.parent.parent / "share" / "tessdata"))
    best, best_conf = 0, -1.0
    with tempfile.TemporaryDirectory() as td:
        png = Path(td).resolve() / "osd.png"
        for rot in (0, 90, 270):
            render(page, dpi, rot, gray=True).save(str(png))
            r = subprocess.run([str(TESSERACT), str(png), "-", "--psm", "0"],
                               capture_output=True, env=env, timeout=120)
            out = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
            m_rot = re.search(r"Rotate:\s*(\d+)", out)
            m_conf = re.search(r"Orientation confidence:\s*([\d.]+)", out)
            if m_rot and m_conf and int(m_rot.group(1)) == 0 and float(m_conf.group(1)) > best_conf:
                best, best_conf = rot, float(m_conf.group(1))
    return best


def available_engines():
    """Engines this machine can run, in tie-break order (earlier wins a tie)."""
    out = []
    if sys.platform == "darwin":
        try:
            import Vision  # noqa: F401
            out.append("vision")
        except ImportError:
            pass
    if sys.platform == "win32" and PS1.exists():
        out.append("windows")
    try:
        import rapidocr_onnxruntime  # noqa: F401
        out.append("rapid")
    except ImportError:
        pass
    if TESSERACT.exists():
        out += ["tess4", "tess6"]
    return out


def ocr_page_words(page, i: int, dpi: int, tmp: Path, engine: str, rot: int = 0):
    """Word boxes of one rendered page from one engine."""
    pix = render(page, dpi, rot)
    if engine == "vision":
        return ocr_page_vision(pix.tobytes("png"), pix.width, pix.height)
    png = tmp / ("p%03d.png" % i)
    pix.save(str(png))
    try:
        if engine == "windows":
            return ocr_page(png)
        if engine == "rapid":
            return ocr_page_rapid(png)
        if engine in ("tess4", "tess6"):
            return ocr_page_tesseract(png, engine[-1], dpi)
        raise ValueError("unknown OCR engine %r" % engine)
    finally:
        png.unlink(missing_ok=True)


def ocr_pages(pdf: Path, dpi: int, tmp: Path, engine: str, pages=None, rules=None,
              rots=None) -> dict:
    """{page number: laid-out OCR text} for `pages` (1-based; None = all).
    rules: {page number: rule y positions} to write in as RULE lines;
    rots: {page number: degrees} to turn a page before reading it."""
    import fitz

    # Leptonica (inside Tesseract) rewrites any path starting with "/tmp" to
    # its own temp dir, so a page under /tmp/... is "not found"; the real path
    # (/private/tmp/... on macOS) is left alone.
    tmp = Path(tmp).resolve()
    doc = fitz.open(str(pdf))
    try:
        out = {}
        for i, page in enumerate(doc):
            if pages is not None and (i + 1) not in pages:
                continue
            words = ocr_page_words(page, i, dpi, tmp, engine, (rots or {}).get(i + 1, 0))
            # char width and row tolerance scale with render resolution
            out[i + 1] = rows_to_layout(words, char_w=5.0 * dpi / 72.0,
                                        row_tol=12.0 * dpi / 300.0,
                                        rules=(rules or {}).get(i + 1))
        return out
    finally:
        doc.close()
