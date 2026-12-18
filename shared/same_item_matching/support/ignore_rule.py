"""What kind of line a line is: every rule of it stands here (the owner, 2026-12-17). The server marks each line from these
rules; the page and its worksheet follow the marks.

Same-Item Matching leaves allowances (money the owner sets) and lump sums out altogether. Their price is the person's. An
ignored item is not matched, is never a reference and is not in the Same-Item Graph (the owner's rule, 2026-12-15).

  allowance    the words allowance, contingency or force account, or an allowance unit: the owner's money, entered from the
               bid form. The owner's name in a line does not make it one.
  lump sum     a lump-sum unit, the words "lump sum" in the text, or a mobilization in any unit
  contingency  an allowance worded as a contingency that holds one sum (a lump-sum or allowance unit, no unit, "$" or a single
               EA) or is given as a share of the other lines: it stands below the subtotal (the owner, 2026-11-21). A
               "contingency item" in SY, CY, TON ... stays among the items.

They are read on the text as written, because the uniform writing drops the words "lump sum" as boilerplate.
"""
import re

ALLOWANCE_UNITS = {"ALLOW", "ALLOWANCE", "ALW", "ALLW", "DOL"}
ALLOWANCE_RE = re.compile(r"\b(?:allowances?|contingenc\w*|force\s*accounts?|cash\s+allow\w*)\b", re.I)
LS_UNITS = frozenset(("LS", "L.S.", "L S", "L/S", "LUMP", "LUMP SUM", "LOT", "JOB"))
LUMP_RE = re.compile(r"\blump[\s\-]*sum\b", re.I)
CONTINGENCY_RE = re.compile(r"contingenc", re.I)
_MOBILIZATION = r"(?:re|de)?[\s\-]?mob(?:i?li{0,3}[sz]\w*)?\b"
MOBILIZATION_RE = re.compile(_MOBILIZATION, re.I)
MOBILIZATION_FIRST_RE = re.compile(r"\W*(?:for\s+)?" + _MOBILIZATION, re.I)


def mobilization(text, unit):
    """A mobilization item: a lump sum that names it, or an item in another unit that begins with it."""
    if (unit or "").strip().upper() in LS_UNITS:
        return bool(MOBILIZATION_RE.search(text or ""))
    return bool(MOBILIZATION_FIRST_RE.match(text or ""))


def ignored(text, unit):
    """"allowance", "lump sum" or "" (not ignored)."""
    u = (unit or "").strip().upper()
    if u in ALLOWANCE_UNITS or ALLOWANCE_RE.search(text or ""):
        return "allowance"
    if u in LS_UNITS or LUMP_RE.search(text or "") or mobilization(text, u):
        return "lump sum"
    return ""


def one_sum(unit, quantity):
    """A unit that holds one sum: a lump-sum or allowance unit, no unit, "$", or a single EA."""
    u = (unit or "").strip().upper()
    if u in ("EA", "EACH"):
        try:
            return not float(quantity or 0) > 1
        except (TypeError, ValueError):
            return True
    return u in LS_UNITS or u in ALLOWANCE_UNITS or u in ("", "$")


def contingency(text, unit, quantity, share=False):
    """An allowance worded as a contingency that holds one sum, or that is given as a share of the other lines (share): it
    stands below the subtotal."""
    return (ignored(text, unit) == "allowance" and bool(CONTINGENCY_RE.search(text or ""))
            and (share or one_sum(unit, quantity)))
