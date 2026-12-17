"""Which lines of a takeoff a person should check before the estimate, because they were not read well.

  assess(line, c)                     why a line should be checked: no unit or one the parser does not know, no quantity, a quantity
                                      that no bid form prints (a lump sum other than 1, a count with a fraction), or the reader
                                      itself was unsure (a line that it flagged)
  annotate(lines, classified)         the same for every line that /api/classify just classified

Deterministic, and nothing here changes how a line is priced. Which earlier bids are the same item is found by the matching
(web/city_engine.py).
"""

from __future__ import annotations

from typing import List

#: Reader issues that the unit / quantity checks already report.
_COVERED_ISSUES = ("no quantity found", "no unit found", "unrecognised unit")


def _unit_reasons(c: dict) -> List[dict]:
    if not c.get("unit"):
        return [{"code": "no_unit", "text": "no unit"}]
    if not c.get("unit_known", True):
        return [{"code": "unknown_unit",
                 "text": "unit %r is not one the parser knows"
                         % c.get("unit")}]
    return []


def _quantity_reasons(line: dict, c: dict) -> List[dict]:
    q = line.get("quantity")
    try:
        qok = q is not None and float(q) > 0
    except (TypeError, ValueError):
        qok = False
    if not qok:
        return [{"code": "no_quantity", "text": "no quantity"}]
    # a quantity a bid form would not print: a lump sum other than 1, a
    # count with a fraction -- usually a price or a page number read as
    # the quantity (an OCR'd "MOBILIZATION LS 5200" was priced as 5,200
    # lump sums without a flag)
    u, qf = str(c.get("unit") or "").upper(), float(q)
    if u == "LS" and abs(qf - 1.0) > 1e-9:
        return [{"code": "odd_quantity",
                 "text": "a lump sum with quantity %s (bid forms "
                         "print 1)" % ("%g" % qf)}]
    if u == "EA" and abs(qf - round(qf)) > 1e-9:
        return [{"code": "odd_quantity",
                 "text": "a count with a fraction (%s EA)" % ("%g" % qf)}]
    return []


def _reader_reasons(line: dict) -> List[dict]:
    reasons = []
    issues = [str(x) for x in (line.get("issues") or [])]
    assumed = [x for x in issues if x.startswith("assumed")]
    if assumed:
        # the reader filled in a unit / quantity (a lump sum with neither)
        reasons.append({"code": "assumed", "text": assumed[0]})
    if str(line.get("confidence") or "") == "low":
        # the reader's own notes, minus the missing unit / quantity already
        # reported above and an assumption reported on its own
        why = [x for x in issues if not x.startswith(_COVERED_ISSUES)
               and not x.startswith("assumed")][:2]
        if why:
            reasons.append({"code": "reader_unsure",
                            "text": "the reader was unsure: " + "; ".join(why)})
    return reasons


def assess(line: dict, c: dict) -> dict:
    """Why a line should be checked (an empty list: it need not be). c: its classification."""
    reasons = [] if c.get("owner_set_like") else (
        _unit_reasons(c) + _quantity_reasons(line, c) + _reader_reasons(line))
    return {"low": bool(reasons), "reasons": reasons}


def annotate(lines: List[dict], classified: List[dict]) -> List[dict]:
    return [dict(c, intake=assess(ln, c)) for ln, c in zip(lines, classified)]
