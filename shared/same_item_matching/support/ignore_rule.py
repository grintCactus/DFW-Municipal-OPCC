"""Items that Same-Item Matching leaves out altogether: allowances (money the owner sets) and lump sums.

Their price is the person's. An ignored item is not matched, is never a reference and is not in the Same-Item Graph
(the owner's rule, 2026-12-15).

  allowance   the words allowance, contingency or force account, or an allowance unit
  lump sum    a lump-sum unit, the words "lump sum" in the text, or a mobilization in any unit

They are read on the text as written, because the uniform writing drops the words "lump sum" as boilerplate.
"""
import re

ALLOWANCE_UNITS = {"ALLOW", "ALLOWANCE", "ALW", "ALLW", "DOL"}
ALLOWANCE_RE = re.compile(r"\b(?:allowances?|contingenc\w*|force\s*accounts?|cash\s+allow\w*)\b", re.I)
LS_UNITS = frozenset(("LS", "L.S.", "LUMP SUM", "LOT", "JOB"))
LUMP_RE = re.compile(r"\blump[\s\-]*sum\b", re.I)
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
