"""
Reads every bid tabulation under data/ and writes data/clean/line_items.csv: one row is one bidder's unit price for one line item.

shared/parse_bidtabs.py reads one document; the page uses the same reader. This program runs it over all documents, several at a
time and with a cache, and does what only the data work needs: the letting date, the printed totals, the repair of quantities, units
and descriptions that a document shows elsewhere, the item class (item_classes.py), the copies of one letting, and the audit tables
beside line_items.csv. Nothing is silently dropped: every exclusion is counted and reported.

Run through data_intake/rebuild_all.sh. The rules are tested in tests/test_parser_rules.py.
"""
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict

import openpyxl
import pdfplumber

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "clean")
REPORTS = os.path.join(ROOT, "reports")
sys.path.insert(0, os.path.join(ROOT, "shared"))
import dedup  # noqa: E402
import local_config  # noqa: E402
import parse_ocr_sidecars as pos  # noqa: E402
import public_holdout  # noqa: E402
from item_classes import add_classes, size_is_thickness  # noqa: E402
from parse_bidtabs import (  # noqa: E402
    _dates_in, _FIRM_WORD_RE, _ITEM_CODE_RE, _QTY_TOL, _SUBTOTAL_LINE_RE, _TOTAL_LINE_RE, canon_bidder, COMPUTED_COL_RE,
    desc_is_code_only, ENGINEER_RE, find_dates, KNOWN_UNITS, looks_like_bidder, NONBIDDER_RE, norm_desc, norm_unit,
    NOT_BID_DATE_RE, num, NUMERIC_UNIT_RE, PARSER_VERSION, PLACEHOLDER_RE, printed_amounts, read_pdf_best, read_xlsx,
    section_total_line, set_description, total_line_amounts, txt, unit_from_description)


# A column DERIVED from a bid after the opening is not a bid either.  Richardson
# 38-23 (Apollo Road) prints 'BID Opening | Value Engineered | Explanation of
# Changes': the low bid as opened, then the price the city negotiated with that
# bidder afterwards.  Read as two more bidders, the first counts the low bid
# twice and the second adds a negotiated, non-competitive price list.
DERIVED_COL_RE = re.compile(
    r"^\W*(?:bid\s*opening|as\s*opened|value[\s-]*engineer(?:ed|ing)?|v\.?\s*e\.?\s+(?:price|bid|total)|"
    r"negotiated(?:\s+(?:price|bid|total|amount))?|explanation\s+of\s+changes?)\W*$", re.I)

# ---- a computed column found by its VALUES, not its header ----------------
# COMPUTED_COL_RE judges the LABEL, so it cannot see a computed column whose
# label is not the string the parser stored as its name.  Two shapes, both
# from Coppell:
#   * E. Bethel Bridge prints `BIDDER 1 | BIDDER 2 | BIDDER 3 | AVERAGE COST |
#     Engineers OPCC`.  The coordinate strategy fused the last two labels into
#     one name, `AVERAGE COST Engineers OPCC`; ENGINEER_RE matched it, so the
#     column of the bidders' AVERAGE was carried as the engineer's OPCC (16
#     line_items rows, 6 in the panel, 26 rows of bid_vs_opcc.csv comparing the
#     bids with their own mean).  The real OPCC column is empty (#REF!).
#   * South Royal Lane (2025-10-02) and Arbor Brook (2026-01-14) print
#     `Avg. Unit Price` BETWEEN the unit column and the first bidder, where a
#     bidder sits.  A parser that takes the first money column after the unit
#     as bidder 1 replaces that bidder's prices with the mean -- $828,637.82
#     for mobilization -- under a real contractor's name, which no header test
#     can ever catch.  Both files parse to 0 rows today, so here this is a
#     guard: on their printed numbers, laid out that way, the test below
#     finds the column 127/127 and 76/76.
# A computed column is a FUNCTION OF ITS NEIGHBOURS, and no wording hides
# that: row by row it equals the mean (or median) of the other columns.
#
# What counts as evidence -- one row TESTS the hypothesis only when a real
# bidder could not satisfy it by a tie or by coarse rounding:
#   * at least two other priced columns, and they DISAGREE by at least 20x the
#     tolerance.  An owner-set allowance ($25,000 from every bidder) agrees
#     with everything; so does a $0.06 printing price at cent granularity.
#   * tolerance half a cent or 0.05%, whichever is larger, so an average the
#     tab rounded to cents still matches.  An average rounded to whole
#     dollars below $1,000 does not (Airline's completion-DAYS rows are the
#     only measured case, and that column is caught by its header anyway).
#   * mean: tested only when the mean is not itself one of the other values.
#   * median: tested only when it is not the mean; either no other column sits
#     on it (the midpoint of two distinct middles) or exactly one does -- and
#     then the column must tie with at least two DIFFERENT partners across its
#     rows, or it is a duplicated column, which is another defect.
# The "others" are taken four ways, because the average is not always over
# every other column: all of them; minus engineer/header-computed columns;
# only the columns to the LEFT (Average printed after the bidders, beside an
# OPCC); only those to the RIGHT (Coppell's Avg. Unit Price before them).
#
# THRESHOLD, measured on the run that built line_items.csv (92,486 records
# before cleaning, 510 files with rows) plus the 32 files that arrived after
# it: 3,243 columns could be judged.
#   * per informative row, a REAL column equals the mean of the others 0.31%
#     of the time, the midpoint median 0.51%, a tied median 2.3%;
#   * per column, the highest agreement any real column reached on >= 5
#     informative rows is 0.40 (a sub-dollar printing tab);
#   * every computed column with >= 8 informative rows agrees 0.949-1.000:
#     the 10 whose header says so (Average Bid, AVERAGE COST, Averages, ...)
#     and the E. Bethel column above, 11 in all, 329 rows.
# The flagged set is the same 11 for any agreement threshold from 0.6 to 0.9
# and any minimum from 4 to 8 rows; 0.9 over >= 8 rows sits inside that empty
# gap.  Below 8 informative rows the column is NOT judged -- 793 columns,
# 3,444 rows, all still subject to the header test.  Tables of fewer than
# three columns cannot be judged at all (667 columns, 11,011 rows): beside a
# single bidder, an average is that bidder.
COMPUTED_MIN_ROWS = 8
COMPUTED_MIN_AGREE = 0.9
COMPUTED_SPREAD_MULT = 20


def _stat_tol(t):
    return max(0.0051, 0.0005 * abs(t))


def _row_stat_tests(pc, others):
    """The hypotheses ONE row can test about a column priced `pc`.

    `others` is [(col_key, price)] for the other columns of the row.  Returns
    {stat: (matched, tie_partner)} for each test this row is informative for.
    """
    out = {}
    if len(others) < 2:
        return out
    vals = [v for _, v in others]
    hi = max(vals)
    if hi - min(vals) < COMPUTED_SPREAD_MULT * _stat_tol(hi):
        return out

    def eq(a, b):
        return abs(a - b) <= _stat_tol(b)

    mu = sum(vals) / len(vals)
    if not any(eq(v, mu) for v in vals):
        out["mean"] = (eq(pc, mu), None)
    if len(vals) >= 3:
        s = sorted(vals)
        n = len(s)
        md = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0
        if not eq(md, mu):
            tied = [k for k, v in others if eq(v, md)]
            if not tied:
                out["median"] = (eq(pc, md), None)
            elif len(tied) == 1:
                out["median_tied"] = (eq(pc, md), tied[0])
    return out


def _grid_rows(sheet_recs):
    """Rebuild one sheet's grid rows from extraction order.

    Every strategy emits a grid row's cells together, left to right, so a row
    is a run of records sharing (section, item, description, unit, quantity);
    a NAMED column seen twice starts the next row (two identical rows in a
    row).  A column is keyed (name, occurrence), so unnamed columns stay
    apart.  Records cached before a column index existed carry nothing else.
    """
    rows, cur, curkey, seen = [], None, None, None
    for r in sheet_recs:
        key = (r.get("bid_section"), r.get("item_no"), r.get("description"),
               r.get("unit_raw"), r.get("quantity"))
        name = r.get("bidder_raw") or ""
        if cur is None or key != curkey or (name and seen[name]):
            cur = []
            rows.append(cur)
            curkey, seen = key, Counter()
        cur.append(((name, seen[name]), r))
        seen[name] += 1
    return rows


def find_computed_columns(recs):
    """Mark every record of a column that is, row by row, the mean or median of
    the other columns of its own row: r["computed_by_value"] = the evidence,
    e.g. "left_mean 56/59".  Returns one finding per column.  Run it BEFORE any
    row is dropped -- an unnamed bidder column is still one of the columns the
    tab averaged over."""
    by_sheet = {}
    for r in recs:
        by_sheet.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    found = []
    for (f, sh), srecs in by_sheet.items():
        rows = _grid_rows(srecs)
        cols = []
        for row in rows:
            for k, _ in row:
                if k not in cols:
                    cols.append(k)
        if len(cols) < 3:
            continue
        for c in cols:
            tally = {}
            for row in rows:
                keys = [k for k, _ in row]
                if c not in keys:
                    continue
                ic = keys.index(c)
                pc = row[ic][1].get("unit_price")
                if pc is None:
                    continue
                priced = [(k, rr["unit_price"]) for k, rr in row
                          if k != c and rr.get("unit_price") is not None]
                variants = {
                    "all": priced,
                    "bids": [(k, v) for k, v in priced
                             if not ENGINEER_RE.search(k[0])
                             and not COMPUTED_COL_RE.match(k[0])],
                    "left": [(k, rr["unit_price"]) for k, rr in row[:ic]
                             if rr.get("unit_price") is not None],
                    "right": [(k, rr["unit_price"]) for k, rr in row[ic + 1:]
                              if rr.get("unit_price") is not None],
                }
                for vn, others in variants.items():
                    for stat, (hit, partner) in _row_stat_tests(pc, others).items():
                        t = tally.setdefault((vn, stat), [0, 0, set()])
                        t[0] += 1
                        if hit:
                            t[1] += 1
                            if partner is not None:
                                t[2].add(partner)
            best = None
            for (vn, stat), (n, k, partners) in tally.items():
                if n < COMPUTED_MIN_ROWS or k < COMPUTED_MIN_AGREE * n:
                    continue
                if stat == "median_tied" and len(partners) < 2:
                    continue
                if best is None or (k / n, n) > (best[2] / best[1], best[1]):
                    best = ("%s_%s" % (vn, stat), n, k)
            if best is None:
                continue
            ev = "%s %d/%d" % (best[0], best[2], best[1])
            n_rows = 0
            for row in rows:
                for k, rr in row:
                    if k == c:
                        rr["computed_by_value"] = ev
                        n_rows += 1
            found.append({"src_file": f, "src_sheet": sh, "column": c[0],
                          "evidence": ev, "rows": n_rows,
                          "header_says_computed": bool(
                              c[0] and COMPUTED_COL_RE.match(c[0]))})
    return found


# ---- the TIME half of a cost-plus-time (A+B) bid ---------------------------
# An A+B tab ranks bids on A (the priced work) plus B (days bid x a daily road
# user cost the owner sets); the contract is A.  Coppell's Airline Drive tab
# (TAX 2016B) prints 'BASE BID B - SECTION XI - TOTAL TIME TO COMPLETE
# PROJECT': four milestones at '1,500 | $ PER DAY' with each bidder's DAYS in
# the unit-price column, the engineer's OPCC $0.00, and the sum labelled
# 'TOTAL AMOUNT BIDS (A) + (B) Basis for Comparison' -- the contract amount is
# 'TOTAL AMOUNT - BASE BID A'.  Read as base, the B days became $600,000 of
# "work" on McMahon's $4,454,084.65.  A section naming a time bid, a time to
# complete or the contract time is not base scope (main(): role 'other').
TIME_BID_SEC_RE = re.compile(
    r"\btime\s+(?:bid|to\s+complete|of\s+completion|for\s+completion)\b|"
    r"\bcontract\s+time\b|\bbid\s*\(?b\)?\s*[-:(]?\s*time\b", re.I)


# ---- an Office file published under a .pdf name ----------------------------
# Legistar serves some attachments with a .pdf name and Office content: of the
# 2026-11-19 corpus, 13 files under legistar/ are ZIP packages -- 3 Excel
# workbooks (Mansfield 23-5642 Exhibit A, a three-bidder unit-price tab; NRH
# 5788; Farmers Branch 24-18) and 10 Word documents (Lewisville bid tabs,
# Keller 26-809).  pdfminer raised 'No /Root object! - Is this really a PDF?'
# on every one, main() printed FAILED and the file contributed nothing.  The
# CONTENT decides: a workbook goes to read_xlsx; a Word document has no reader
# here (those ten print bidder totals, or one vendor's prices, not a tab) and
# is recorded as skipped instead of failing.
def sniff_office(path):
    """'xlsx' / 'docx' for an Office (OOXML) package, whatever the file is
    called; '' for anything else."""
    import zipfile
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"PK\x03\x04":
                return ""
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
    except (OSError, zipfile.BadZipFile):
        return ""
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "word/document.xml" in names:
        return "docx"
    return ""


def _shown_decimals(q):
    """Decimals the printed quantity carried, read back from its float."""
    s = ("%.6f" % q).rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


def recover_display_rounded_quantities(recs, stats=None):
    """Set quantity = q* (qty_source 'display_rounded_verified') on every cell
    of a grid row whose priced columns ALL extend on one q* that the printed
    quantity is a rounded display of.  Returns (grid rows, records) moved."""
    groups = {}
    for r in recs:
        q = r.get("quantity")
        if q is None or q <= 0:
            continue
        k = (r.get("src_file"), r.get("src_sheet"), r.get("bid_section"),
             r.get("item_no"), r.get("description"), r.get("unit_raw"), q)
        groups.setdefault(k, []).append(r)
    moved = n_recs = 0
    for k, grp in groups.items():
        q = k[-1]
        # Display rounding is the ONLY explanation this test may accept, and
        # a common factor in every column's extension looks just like it:
        # printed 5 with every extension 1.1 x 5 x price "recovers" 5.5, a
        # lump sum extended at 1.4 x price (a two-phase sheet) "recovers"
        # 1.4.  So: never a lump sum or a quantity of 1 (there is nothing to
        # round, and a factor is the likelier story); q* must reproduce EVERY
        # column to the cent with at most two decimals (no tolerance-based
        # fallback); and q* must lie strictly within half a unit of the
        # printed quantity's last printed digit -- 5.5 shown as 5 is not a
        # rounding (the exact half: see below).
        # (This drops Farmers Branch R2022-074's and NRH 5428's 0.5 printed as
        # 1; they stay flagged ext_mismatch.)
        if q == 1 or norm_unit(k[5]) == "LS":
            continue
        cells = [r for r in grp if (r.get("unit_price") or 0) > 0
                 and (r.get("extended_reported") or 0) > 0]
        if len(cells) < 2:
            continue                # one column proves nothing about a shared cell

        def fits(qq, cents=False):
            return all(abs(qq * r["unit_price"] - r["extended_reported"])
                       <= (0.0101 if cents else
                           _QTY_TOL * max(abs(r["extended_reported"]), 1.0))
                       for r in cells)
        if fits(q):
            continue                # the printed quantity explains the row
        implied = sorted(r["extended_reported"] / r["unit_price"] for r in cells)
        mid = implied[len(implied) // 2]
        # The fewest decimals (at most two) that reproduce every extension to
        # the cent.
        qstar = next((c for c in (round(mid, d) for d in range(3))
                      if c > 0 and fits(c, cents=True)), None)
        if qstar is None or qstar == q:
            continue
        # The exact half counts only the way a spreadsheet displays it, half
        # AWAY from zero: Cedar Hill PW22-0010 prints item 5 (ductile iron
        # fittings) as 4 TON while all seven columns extend 3.5 TON to the
        # cent ($68,786.55 = 3.5 x $19,653.30 for the low bidder) -- 3.5 shows
        # as 4.  A q* half a unit ABOVE the printed number (4.5 printed 4)
        # is no display of it, and stays refused.
        half = 0.5 * 10 ** -_shown_decimals(q)
        if abs(qstar - q) > half + 1e-9 or (abs(abs(qstar - q) - half) <= 1e-9
                                            and abs(qstar) > abs(q)):
            continue                # not a rounding of the printed number
        for r in grp:
            r["quantity"] = qstar
            r["qty_source"] = "display_rounded_verified"
        moved += 1
        n_recs += len(grp)
    if stats is not None and moved:
        stats["display_rounded_quantity"] = {"grid_rows": moved, "rows": n_recs}
    return moved, n_recs


# ---- a quantity that was never read, given back by the row's own arithmetic --
# A row can carry every bidder's unit price and extension and no quantity: the
# quantity column was not found (Mansfield 22-5047 page 1 prints its 21 paving
# items with the item column holding the descriptions and the quantity column
# unread), or the template has none.  Downstream needs quantity x price, so
# every such row was dropped from the winner's total and the price pool --
# 14,567 rows in 117 files on the 2026-11-19 20:10 build, and 22-5047 reached
# the estimator as $559,053 against a printed $1,158,841.  The quantity is
# extension / unit price.  It is taken only where the row proves it: two or
# more priced columns of the same grid row (bidders, the estimate, unnamed
# columns -- all of them), none with a quantity, every column with a price
# also printing an extension, and ONE quantity of at most two decimals that
# reproduces every column's extension within the ext_mismatch tolerance.  One
# column proves nothing (its "extension" may be another column), and columns
# that imply different quantities are left alone.  qty_source
# 'implied_by_columns', the name parse_ocr_sidecars gives the same proof.
def recover_quantity_from_extensions(recs, stats=None):
    """Set quantity (qty_source 'implied_by_columns') on every cell of a grid
    row that has none, when 2+ priced columns agree on extension / price.
    Returns (grid rows, records) recovered."""
    by_sheet = {}
    for r in recs:
        by_sheet.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    moved = n_recs = 0
    for srecs in by_sheet.values():
        for row in _grid_rows(srecs):
            cells = [r for _, r in row]
            if any(r.get("quantity") is not None for r in cells):
                continue
            priced = [r for r in cells if (r.get("unit_price") or 0) > 0]
            if len(priced) < 2 or any((r.get("extended_reported") or 0) <= 0 for r in priced):
                continue
            implied = sorted(r["extended_reported"] / r["unit_price"] for r in priced)
            mid = implied[len(implied) // 2]

            def fits(qq):
                return all(abs(qq * r["unit_price"] - r["extended_reported"])
                           <= max(0.0101, _QTY_TOL * abs(r["extended_reported"]))
                           for r in priced)
            qstar = next((c for c in (round(mid, d) for d in range(3))
                          if c > 0 and fits(c)), None)
            if qstar is None:
                continue
            for r in cells:
                r["quantity"] = qstar
                r["qty_source"] = "implied_by_columns"
            moved += 1
            n_recs += len(cells)
    if stats is not None and moved:
        stats["quantity_from_extensions"] = {"grid_rows": moved, "rows": n_recs}
    return moved, n_recs


# ---- (round 11, .32) a quantity GLUED to the number printed after it -----------------------------------
# Rockwall's FM 549 utility relocation tab (CIP2020-004, page 1, read with inferred columns) prints each
# quantity hard against the first bidder's unit price, and the cell came back as one number: "1" and
# "15000" as 115,000 (mobilization), "1778" and "37" as 177,837 SY of sod, "2970" and "119" as 2,970,119
# LF of 12" water line -- every column's quantity x price missed its printed extension by orders of
# magnitude.  Frisco's 2023 downtown parking tab glued "475" to "186.53" (475,186.53 TON of asphalt), and
# a decimal point the text layer drops does the same ("20.00" read 2000 LF, "1.00" LS read 100).  The
# quantity is taken back where the row proves it: two or more priced columns of the grid row, each
# printing an extension, agree on ONE quantity q* (at most two decimals, within the ext_mismatch
# tolerance) that the printed quantity does not reproduce, and the printed quantity's digits BEGIN with
# q*'s digits and run on by one number (at most nine more digits: q* = 1778, printed 177837).  Anything
# else -- a factor, a rounding, a disagreement between columns, a whole packed column of numbers -- is
# left as printed and flagged by ext_mismatch.  qty_source 'glued_quantity_prefix'.
def _qty_digits(q):
    s = ("%.2f" % q).rstrip("0").rstrip(".")
    return s.replace(".", "")


def recover_glued_quantity_prefix(recs, stats=None):
    """See above.  Returns (grid rows, records) given back their quantity."""
    by_sheet = {}
    for r in recs:
        by_sheet.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    moved = n_recs = 0
    for srecs in by_sheet.values():
        for row in _grid_rows(srecs):
            cells = [r for _, r in row]
            qs = {r.get("quantity") for r in cells}
            if len(qs) != 1:
                continue
            q = qs.pop()
            if q is None or q <= 0:
                continue
            priced = [r for r in cells if (r.get("unit_price") or 0) > 0]
            if len(priced) < 2 or any((r.get("extended_reported") or 0) <= 0 for r in priced):
                continue

            def fits(qq):
                return all(abs(qq * r["unit_price"] - r["extended_reported"])
                           <= max(0.0101, _QTY_TOL * abs(r["extended_reported"]))
                           for r in priced)
            if fits(q):
                continue
            implied = sorted(r["extended_reported"] / r["unit_price"] for r in priced)
            mid = implied[len(implied) // 2]
            qstar = next((c for c in (round(mid, d) for d in range(3)) if c > 0 and fits(c)), None)
            if qstar is None or qstar >= q:
                continue
            dq, ds = _qty_digits(q), _qty_digits(qstar)
            if len(dq) <= len(ds) or not dq.startswith(ds):
                continue
            if len(ds) == 1 and len(dq) == 2:
                continue                  # 1 under a printed 10-19: too short to tell a glue from a factor
            if len(dq) - len(ds) > 9:
                continue                  # more than one number glued on: a packed column, not a cell
            for r in cells:
                r["quantity"] = qstar
                r["qty_source"] = "glued_quantity_prefix"
            moved += 1
            n_recs += len(cells)
    if stats is not None and moved:
        stats["glued_quantity_prefix"] = {"grid_rows": moved, "rows": n_recs}
    return moved, n_recs


# ---- a numbered line that is the SUBTOTAL of its sub-lines (parser round 3) --
# Some e-bid exports number a group's lines N.1, N.2, ... and print the group
# itself as line N, priced with the group's total: Allen 2025-6-51 (Watters
# Trail, Ionwave 'BidTab by Supplier') prints line 2 'Add-Alternative #1',
# 1 LS, $210,000 over 2.1 (2 EA x $20,000) and 2.2 ($170,000), and line 3
# 'Add-Alternative #2', $521,725, over 3.1-3.29.  Read as items, both groups
# counted twice: 2L Construction summed to $1,871,061.65 against a printed
# $1,139,336.65.  A line N of one bidder is such a subtotal when that bidder has
# two or more lines N.k in the file and their amounts add up to line N's
# (to the dollar, or 0.1%); it is dropped, its sub-lines kept.  And where the
# group line names an alternate -- it opens with the word: 'Add-Alternative
# #1', 'Additive Alternate No. 2', Celina's 2024 street maintenance 'Alternate
# - Dove Creek Street' -- its sub-lines are that alternate (bid_section), so
# the base bid does not take them.  A line N whose sub-lines do not add up to
# it is an item and stays.
_GROUP_ALT_RE = re.compile(
    r"^\s*(?:(?:add(?:itive)?|deduct(?:ive)?)[\s\-]*)?alternat(?:e|ive)s?\b", re.I)


def subtotal_parent_lines(recs, stats=None):
    """Drop group lines N that are the subtotal of their N.k lines (see above);
    returns the records kept."""
    def amt(r):
        e, q, u = r.get("extended_reported"), r.get("quantity"), r.get("unit_price")
        if e is not None:
            return e
        if u is None:
            return None
        return u * (q if q is not None else 1.0)

    groups = defaultdict(list)
    for i, r in enumerate(recs):
        # per bidder over the whole file: a group runs on across a page break
        # (Celina 2024-108's 'Alternate - CR 132' prints 6.1-6.3 on page 1 and
        # 6.4-6.7 on page 2); the sum test is what ties them together
        groups[(r.get("src_file"), r.get("bidder_raw"))].append(i)
    drop, alt_of = set(), {}
    for key, idx in groups.items():
        by_no = defaultdict(list)
        for i in idx:
            by_no[(recs[i].get("item_no") or "").strip()].append(i)
        for no, parents in by_no.items():
            if not re.fullmatch(r"\d{1,3}", no) or len(parents) != 1:
                continue
            kids = [i for i in idx if re.fullmatch(re.escape(no) + r"\.\d{1,3}",
                                                   (recs[i].get("item_no") or "").strip())]
            if len(kids) < 2:
                continue
            pa = amt(recs[parents[0]])
            ka = [amt(recs[i]) for i in kids]
            if pa is None or pa <= 0 or any(a is None for a in ka):
                continue
            if abs(sum(ka) - pa) > max(1.0, 0.001 * pa):
                continue
            drop.add(parents[0])
            d = txt(recs[parents[0]].get("description"))
            if _GROUP_ALT_RE.match(d):
                for i in kids:
                    alt_of[i] = d.upper()[:60]
    if not drop:
        return recs
    for i, lab in alt_of.items():
        recs[i]["bid_section"] = lab
    if stats is not None:
        stats["subtotal_group_lines_dropped"] = stats.get("subtotal_group_lines_dropped", 0) + len(drop)
        stats["group_alternate_lines"] = stats.get("group_alternate_lines", 0) + len(alt_of)
    return [r for i, r in enumerate(recs) if i not in drop]


CACHE_DIR = os.path.join(ROOT, "data", ".cache", "parse")


def _cache_key(path):
    """Content hash, not mtime: the agents feeding this project re-download and
    re-touch files, which would invalidate an mtime-keyed cache for no reason."""
    import hashlib
    h = hashlib.sha1()
    h.update(PARSER_VERSION.encode("ascii"))
    h.update(os.path.basename(path).encode("utf-8", "ignore"))
    with open(path, "rb") as fh:
        while True:
            b = fh.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def cached_parse(path, stats, parse_fn):
    """Parsing 500+ PDFs twice over (table strategy AND coordinate strategy)
    takes about an hour, and more files keep arriving. Cache per file so a
    re-run only touches what is new or changed."""
    import pickle
    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        key = _cache_key(path)
    except OSError:
        return parse_fn(path, stats)
    cf = os.path.join(CACHE_DIR, key + ".pkl")
    if os.path.exists(cf):
        try:
            with open(cf, "rb") as fh:
                recs, audit, strings, sub = pickle.load(fh)
            for k, v in (sub or {}).items():
                if isinstance(v, int):
                    stats[k] = stats.get(k, 0) + v
                elif isinstance(v, dict):
                    stats.setdefault(k, {}).update(v)
            stats["cache_hits"] = stats.get("cache_hits", 0) + 1
            # The unit is read again from the cached text rather than trusted:
            # a spelling that norm_unit learns then lands without re-parsing
            # 1,100 PDFs for an hour.  Extraction is what is expensive and
            # what is cached.  (The item class, the size and the material are
            # worked out after the reading: item_classes.add_classes.)
            for r in recs:
                r["unit"] = norm_unit(r.get("unit_raw") or "")
            return recs, audit, strings
        except Exception:
            pass
    before = {k: v for k, v in stats.items() if isinstance(v, (int, dict))}
    out = parse_fn(path, stats)
    sub = {}
    for k, v in stats.items():
        if isinstance(v, int) and k != "cache_hits":
            d = v - before.get(k, 0)
            if d:
                sub[k] = d
        elif isinstance(v, dict) and k == "pdf_strategy":
            b = os.path.basename(path)
            if b in v:
                sub[k] = {b: v[b]}
    try:
        with open(cf, "wb") as fh:
            pickle.dump((out[0], out[1], out[2], sub), fh,
                        protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:
        pass
    stats["cache_misses"] = stats.get("cache_misses", 0) + 1
    return out


# ---- (round 9, .30) the bid date read against what the FILE NAME says -------------------------------
# The plans pilot (reports/plans_pilot_2026-11-20.md section 8) checked lettings against the owners'
# own records and found three generic date faults:
#   * a January opening printed with LAST year: "Date: January 22,2024" on a tab filed with the
#     council agenda of 2025-02-17 (its sibling item, same agenda, prints January 22, 2025).  A bid is
#     not awarded 13 months after it opens; one year later lands three weeks before the agenda.
#   * a tab whose only date has no cue word -- "Certified on: June 6, 2024", "Thursday, May 19,2022 @
#     11:00A.M." -- was dated by its bid number's YEAR (YYYY-01-01, scored as mid-year) or by the
#     agenda date weeks later.  The lone date of the tab itself is the better reading when it agrees
#     with what the name says (within UNCUED_BEFORE_FN_DAYS before the agenda date, or within a year
#     of the bid number's year) and the document's dates agree with each other (UNCUED_SPAN_DAYS).
#   * (DATE_TXT) capitals: "BID OPENING: JULY 8, 2026" was no date.
# Every corrected date stays approximate (its source is not one of build_master's precise ones), so
# none of them enters the escalation index.
_FN_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_")
_FN_BIDNO_YEAR_RE = re.compile(r"^(20\d{2})-\d{1,4}(?=[^0-9]|$)")
YEARFIX_GAP_DAYS = 300        # an opening this long before the agenda date is no opening of it ...
YEARFIX_WINDOW_DAYS = 120     # ... but one year later it lands this close before the agenda date
UNCUED_BEFORE_FN_DAYS = 120   # a tab's lone date: at most this long before the agenda date
UNCUED_SPAN_DAYS = 31         # and all of the document's dates within a month of each other
WEAK_AFTER_FN_DAYS = 30       # a weak date this long after the file name's date is no opening


def _filename_date(base):
    m = _FN_DATE_RE.match(base or "")
    if not m:
        return ""
    import datetime as _dt
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return ""


def reconcile_bid_date(bd, src, every, base, lines=None):
    """(bid_date, source) after the round-9 checks against the file name (see above).

    bd, src, every: find_dates' result; base: the file's name; lines (optional): the text lines find_dates
    read, so a stamp line's date never counts as the document's own.  A date is changed only
      * '_yearfix': a January / February date more than YEARFIX_GAP_DAYS before the file name's date,
        when the document prints no later date and the same day one year later falls within
        YEARFIX_WINDOW_DAYS before it;
      * 'doc_date_uncued_approx': no cued date at all, and the document's own dates agree (see above);
      * a weak date more than WEAK_AFTER_FN_DAYS after the file name's date is dropped (the caller
        then takes the file name's date)."""
    import datetime as _dt
    D = _dt.date.fromisoformat
    today = _dt.date.today().isoformat()
    fdate = _filename_date(base)
    bn = None if fdate else _FN_BIDNO_YEAR_RE.match(base or "")
    if lines is not None:
        # the document's dates, less those on a line that dates something else (a print / plot stamp,
        # a page footer, a start or completion date: NOT_BID_DATE_RE)
        every = [d for s in lines if s and not NOT_BID_DATE_RE.search(s) for d in _dates_in(s)]
    seen = sorted({d[:10] for d in (every or ()) if d[:10] <= today})
    if bd and fdate and src != "MISSING" and "ambiguous" not in src:
        try:
            d, f = D(bd[:10]), D(fdate)
        except ValueError:
            d = f = None
        if d is not None and d.month <= 2 and (f - d).days > YEARFIX_GAP_DAYS \
                and all((f - D(x)).days > YEARFIX_GAP_DAYS for x in seen):
            try:
                d1 = d.replace(year=d.year + 1)
            except ValueError:                       # 29 February
                d1 = d.replace(year=d.year + 1, day=28)
            if 0 <= (f - d1).days <= YEARFIX_WINDOW_DAYS:
                return d1.isoformat(), src + "_yearfix"
    if bd and fdate and src.startswith("weak") and (D(bd[:10]) - D(fdate)).days > WEAK_AFTER_FN_DAYS:
        # a WEAK date (no opening cue) more than a month after the date the file is filed under is a
        # meeting, award, expiry or print date ("Meeting Date - September 1, 2026" on a tab opened July
        # 8; "Cooperative Contract Expiration Date 5/31/2025"): the file name's date is nearer.  Not
        # within a month: some harvests name a file by an agenda item created BEFORE the opening
        # (measured: cued openings 1-13 days after the file's date in two folders), and a cued
        # opening date after it always stays (an addendum can move the opening).
        return "", "MISSING"
    if not bd and seen:
        c = seen
        if fdate:
            c = [x for x in c if 0 <= (D(fdate) - D(x)).days <= UNCUED_BEFORE_FN_DAYS]
        elif bn:
            y = int(bn.group(1))
            c = [x for x in c if y - 1 <= int(x[:4]) <= y + 1]
        if c and (D(c[-1]) - D(c[0])).days <= UNCUED_SPAN_DAYS and len(c) == len(seen):
            return c[-1], "doc_date_uncued_approx"
    return bd, src


# ---- (round 10, .31) the engineer's column named for the firm that PREPARED the tab -------------
# A tabulation is prepared by the owner or its design engineer, never by a bidder.  Mansfield's Debbie
# Lane tab is a 'Bid Tabulation Report' under the letterhead 'Hanna Survey and Engineering LLC /
# Consulting Engineers', and its first price column is headed by that same firm: the engineer's
# estimate (project subtotal 392,800), which no name rule can see (firms named '... Engineering &
# Construction' DO bid: WG Engineering, Knight Engineering).  A bidder column whose name is, word for
# word, a letterhead line of the document -- one of its first PREPARER_HEAD_LINES text lines, a firm
# alone on its line, carrying a design-profession word itself or on the line right under it -- is
# the preparer's estimate.
PREPARER_HEAD_LINES = 6
_PROFESSION_RE = re.compile(
    r"\bengineer(?:s|ing)\b|\bsurvey(?:ing|ors?)\b|\barchitect(?:s|ure)\b|\bplanners\b", re.I)
_PROFESSION_LINE_RE = re.compile(
    r"^\W*(?:consulting\s+|professional\s+|civil\s+|design\s+)?(?:engineers?|engineering|surveyors?|"
    r"surveying|architects?|planners)\b", re.I)
_FIRM_SUFFIX_KEY_RE = re.compile(r"\b(?:llc|l l c|inc|incorporated|lp|l p|ltd|co|company|corp|"
                                 r"corporation|pllc|p l l c|llp|l l p|pc|p c)\b")


def _firm_key(s):
    """'Hanna Survey and Engineering LLC' -> 'hanna survey and engineering'."""
    s = re.sub(r"[^a-z0-9& ]+", " ", txt(s).lower())
    return " ".join(_FIRM_SUFFIX_KEY_RE.sub(" ", s).split())


def preparer_firms(lines, head=PREPARER_HEAD_LINES):
    """{firm key} of the letterhead lines naming the document's preparer (see above)."""
    ls = [txt(x) for x in (lines or [])[:head + 1]]
    out = set()
    for i, s in enumerate(ls[:head]):
        if (not s or len(s) > 80 or re.search(r"\$|\d{3,}", s) or not _FIRM_WORD_RE.search(s)
                or _PROFESSION_LINE_RE.match(s)):
            continue                      # (a line that opens with the profession names no firm)
        nxt = ls[i + 1] if i + 1 < len(ls) else ""
        if _PROFESSION_RE.search(s) or (nxt and _PROFESSION_LINE_RE.match(nxt)):
            k = _firm_key(s)
            if len(k) >= 6:
                out.add(k)
    return out


def mark_preparer_columns(recs, lines, stats=None):
    """Flag the rows of a bidder column named for the document's preparer as the engineer's
    estimate (preparer_firms); returns the number of rows flagged."""
    prep = preparer_firms(lines)
    if not prep:
        return 0
    n = 0
    for r in recs:
        if not r.get("is_engineer_estimate") and _firm_key(r.get("bidder_raw")) in prep:
            r["is_engineer_estimate"] = True
            n += 1
    if n and stats is not None:
        stats["engineer_column_by_letterhead"] = stats.get("engineer_column_by_letterhead", 0) + n
    return n


def _parse_one_file(job):
    """Parse ONE input file start to finish.

    Module-level and self-contained so it can run in a worker process: it owns
    its own stats dict and returns it for the parent to merge, rather than
    mutating shared state. Parsing is per-file independent and CPU-bound in
    Python (pdfplumber walks content streams), so this is where the parallelism
    lives -- the work is embarrassingly parallel and was running on one core.
    """
    f, path, source_set, owner = job
    stats = {"cells_blank_price": 0, "sheets_no_header": []}
    try:
        # The extension names the reader only for a real PDF: an Office file
        # under a .pdf name is read by what it contains (sniff_office).
        kind = "xlsx" if f.lower().endswith(".xlsx") else sniff_office(path)
        if kind == "xlsx":
            recs, audit, strings = cached_parse(path, stats, read_xlsx)
            if not f.lower().endswith(".xlsx"):
                stats.setdefault("office_files_by_content", []).append(f + " (xlsx)")
        elif kind == "docx":
            recs, audit, strings = [], [], []
            stats.setdefault("office_files_by_content", []).append(f + " (docx: not read)")
        else:
            recs, audit, strings = cached_parse(path, stats, read_pdf_best)
    except Exception as e:
        return {"f": f, "error": "%s: %s" % (type(e).__name__, e), "stats": stats}

    # An image-only scan has no text layer, so every reader above returns
    # nothing.  ocr_scans.py caches an OCR reading of it as a sidecar
    # (data/external/_ocr/<rel>.txt); parse_ocr_sidecars turns that into rows
    # in this same schema, keeping only rows whose qty x unit price = total and
    # whose bidder column is printed in the header.  Public files only: the
    # company's test files are never OCR'd into training anyway.  Not routed
    # through cached_parse, whose key is the PDF's bytes -- those do not change
    # when a scan is re-OCR'd.  Dates read from OCR text are tagged "_ocr" so
    # they never count as precise (build_master's date_precision).
    ocr_dates = False
    doc_lines = strings              # the text the document facts are read from
    if not recs and source_set in ("external", "public_test"):
        try:
            sc = pos.sidecar_for(path)
            if sc is not None:
                recs, audit, ocr_strings, _info = pos.parse_sidecar(sc, stats=stats)
                strings = pos.ocr_date_lines(ocr_strings)
                doc_lines = ocr_strings
                ocr_dates = True
        except Exception as e:                                    # noqa: BLE001
            stats.setdefault("ocr_sidecar_errors", []).append(
                "%s: %s: %s" % (f, type(e).__name__, e))
    # (round 10) a column named for the firm that prepared the tab is its estimate
    mark_preparer_columns(recs, doc_lines, stats)

    bd, src, every = find_dates(strings)
    bd, src = reconcile_bid_date(bd, src, every, os.path.basename(f), strings)   # round 9
    if bd and ocr_dates:
        src += "_ocr"
    # The Legistar harvest encodes the council-agenda date in the filename
    # (<intro_date>_<matter>_<attachment>.pdf). Use it only when the PDF itself
    # gives nothing, and label it honestly: an agenda date falls WEEKS AFTER the
    # bid opening, so it is an upper bound -- fine for a year-level index, not a
    # bid date.
    base = os.path.basename(f)
    fn = re.match(r"^(\d{4})-(\d{2})-(\d{2})_", base)
    if fn and not bd:
        y, mo, dd = int(fn.group(1)), int(fn.group(2)), int(fn.group(3))
        if 1 <= mo <= 12 and 1 <= dd <= 31 and 2000 <= y <= 2035:
            bd = "%04d-%02d-%02d" % (y, mo, dd)
            src = "filename_agenda_date_approx"
    if not bd:
        # Last resort: the solicitation number often leads the filename
        # ("2021-07_Lakeland_Heights..."). That gives a YEAR, but it is
        # the FISCAL year of the solicitation, not the opening date -- one
        # Mesquite file numbered 2020-015 was actually opened in 2019. So it is
        # recorded as approximate and must stay out of the escalation index,
        # which requires a precise source. It is still worth having for coverage
        # reporting and for recency weighting at year granularity.
        # NOT \b after the digits: underscore counts as a word character in
        # regex, so "2021-07_Lakeland..." would not match.
        bn = re.match(r"^(20\d{2})-\d{1,4}(?=[^0-9]|$)", base)
        if bn:
            bd = "%s-01-01" % bn.group(1)
            src = "bid_number_year_approx"
    for r in recs:
        r["src_file"] = f            # relative path, so the owner stays visible
        r["source_set"] = source_set
        r["owner"] = owner
        r["bid_date"] = bd
        r["bid_date_source"] = src
        pdt = r.pop("page_bid_date", "")
        if pdt and src.startswith("bid_open_or_due_ambiguous_span"):
            # the table's own page prints its opening date (page_opening_date)
            r["bid_date"] = pdt
            r["bid_date_source"] = "bid_open_table" + ("_ocr" if ocr_dates else "")
    for a in audit:
        a["src_file"] = f
    try:
        st = parse_summary_totals(path, f, owner)
    except Exception:
        st = []
    return {"f": f, "recs": recs, "audit": audit, "stats": stats,
            "summary": st, "bd": bd, "src": src, "every": every[:15],
            "source_set": source_set, "doc": document_facts(doc_lines)}


def input_source_set(rel):
    """Provenance of one input, by its path under data/:
       'internal'    a company file (top level of data/, no folder) -- test only;
       'public_test' a public file in the LOCKED public test set
                     (data/test_holdout/public_holdout.csv, public_holdout.py);
       'external'    every other public file -- the only set that trains.
    Every fitted artefact admits source_set == 'external' only, so marking a
    held-out file here keeps it out of the price pool, tables, index,
    discount, vocabulary and calibration in one place."""
    rel = (rel or "").replace("\\", "/")
    if "/" not in rel:
        return "internal"
    return "public_test" if public_holdout.is_holdout(rel) else "external"


def _worker_count():
    """Deliberately below the core count: other agent sessions are working in
    this same repo, and only ~6 GB of RAM is free while pdfplumber is memory
    hungry. Override with BIDTAB_WORKERS."""
    env = os.environ.get("BIDTAB_WORKERS")
    if env and env.isdigit():
        return max(1, int(env))
    cores = os.cpu_count() or 2
    return max(1, min(4, cores // 3))


def _merge_stats(dst, src):
    for k, v in (src or {}).items():
        if isinstance(v, int):
            dst[k] = dst.get(k, 0) + v
        elif isinstance(v, list):
            dst.setdefault(k, []).extend(v)
        elif isinstance(v, set):
            dst.setdefault(k, set()).update(v)
        elif isinstance(v, dict):
            dst.setdefault(k, {}).update(v)


# ---- what the document itself holds, for the completeness gate ---------------
# award_identity names a winner only for a letting that is shown complete
# against the DOCUMENT, not just against the other parsed bidders: a parse that
# lost the same items for every bidder (Kee Branch: 5 of 24 items, Cedar Hill
# PW18-0020: 30 of 80, Addison Surveyor: 2 items, OCR Capricorn: 2 of 17) looks
# complete to a comparison between bidders.  So the parser records, per file,
# from whatever text it read (text layer, workbook rows, or the OCR sidecar):
# the printed TOTAL amounts, and how many distinct item lines the text holds --
# a line that opens with an item number, has words, and two or more numbers
# after them; distinct by (item number, first word), so a schedule reprinted
# for each group of bidders counts once and sections that restart their
# numbering do not collapse.
_DOC_ITEM_RE = re.compile(
    r"^\s*#?\s*([A-Za-z]{0,3}[-.]?\d{1,4}(?:[.\-]\d{1,3}){0,2}[A-Za-z]?)[.):]?\s+(.*)$")
_DOC_NUM_RE = re.compile(r"(?<![\w.])\$?\s?\d[\d,]*(?:\.\d+)?(?![\w])")
_DOC_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def doc_item_key(item, words):
    """(normalised item number, first word) -- the identity both sides count."""
    t = (item or "").strip().upper().lstrip("#").strip()
    t = t.split()[0] if t.split() else ""
    t = t.rstrip(".):")
    if t.isdigit():
        t = str(int(t))
    w = _DOC_WORD_RE.search(words or "")
    return (t, w.group(0).upper()[:6] if w else "")


_CELL_NUMBER_RE = re.compile(r"(?<![\w.,])\d{4,}(?:\.\d{1,2})?(?![\w,]|\.\d)")


def document_facts(lines):
    """{'items': distinct item lines, 'totals': amounts printed OFF the item
    lines (cents)}.

    The amounts a winner's total may be found among are every amount the
    document prints except on an item line (an item's own extension), a
    SUBTOTAL line or one section's total line (a part of a column).  Not only
    TOTAL lines: a recommendation prints 'Klutz Construction, LLC 672,774.00'
    or 'in the amount not to exceed $672,774.00', and a summary row prints the
    bidders' totals under a label on the line above ('$ 1,059,420.00
    $ 1,631,700.00 ...', Grand Prairie's Briar Hill packet).  A workbook row
    ('a | b | c') prints its numbers bare ('2954810'), so there a bare number
    of four or more digits counts too."""
    keys, cents = set(), set()
    for s in lines or []:
        s = s or ""
        m = _DOC_ITEM_RE.match(s.replace("|", " "))
        if m:
            rest = m.group(2)
            if len(re.findall(r"[A-Za-z]", rest)) >= 3 and len(_DOC_NUM_RE.findall(rest)) >= 2:
                keys.add(doc_item_key(m.group(1), rest))
                continue
        if _SUBTOTAL_LINE_RE.search(s) or section_total_line(s):
            continue
        cents |= printed_amounts([s])
        if " | " in s:
            cents |= {int(round(float(x) * 100)) for x in _CELL_NUMBER_RE.findall(s)}
    # ... and, apart, the amounts on its TOTAL lines (total_line_amounts): a
    # document that prints its bidders' totals is checked against them
    tl = {c for c in total_line_amounts(lines) if c > 0}
    tl |= {c for c in total_label_amounts(lines) if c > 0}
    return {"items": len(keys), "totals": sorted({c for c in cents if c > 0} | tl),
            "total_lines": sorted(tl), "contract_hint": contract_hint(lines)}


# A TOTAL label printed on a line of its own, its amounts on the line above
# (or below): Dallas County's Riverfront Blvd prints '$99,196,865.85
# $103,984,035.18 $114,401,072.10' over a bare 'TOTAL BID:', so the bidders'
# own totals never reached total_lines and the completeness gate compared the
# winner with whatever amount happened to be near it (tail audit 2026-11-20).
# For the completeness gate only (document_facts); the parse-strategy choice
# (total_line_amounts) is left as it was.
_AMOUNTS_ONLY_RE = re.compile(r"^\s*(?:\(?-?\$\s*-?\d[\d,]*\.\d{2}\)?\s*){2,}$")


def total_label_amounts(strings):
    """printed_amounts of an amounts-only line next to a bare TOTAL label."""
    ls = [s or "" for s in (strings or [])]
    got = set()
    for i, s in enumerate(ls):
        if (len(s) < 60 and _TOTAL_LINE_RE.search(s) and not _SUBTOTAL_LINE_RE.search(s)
                and not section_total_line(s) and not printed_amounts([s])):
            for j in (i - 1, i + 1):
                if 0 <= j < len(ls) and _AMOUNTS_ONLY_RE.match(ls[j]):
                    got |= printed_amounts([ls[j]])
                    break
    return got


# ---- a tab whose quantities are not a project ------------------------------
# An on-call / annual / as-needed contract tabulates estimated or notional
# quantities (Frisco's 2025 On-Call Concrete Repair: tiered quantity bands),
# so its unit prices are real bids but its 'total' is not the price of a job.
# The title says so, at the top of the document.  award_identity reads the
# hint (with the file name) and keeps such a letting out of letting-level
# scoring; its unit prices stay in the pool.  Tail audit 2026-11-20.
# Measured on the 2026-11-20 corpus: 'as needed' is an item note ('sod
# replacement, as needed') and a delivery term ('DELIVERY: As needed'), and
# 'IDIQ' a firm's name ('Basic IDIQ, Inc.'), so neither is a title.  Only the
# title lines count: a council packet lists other agenda items ('5. Annual
# contract for the purchase of irrigation ...') further down its first page.
CONTRACT_HINT_RE = re.compile(
    r"\bon[\s-]?call\b|\bindefinite[\s-]+(?:delivery|quantit)|"
    r"\b(?:annual|term)\s+(?:contract|agreement|requirements?)\b|"
    r"\bunit[\s-]+price\s+(?:contract|agreement)\b|\bprice\s+agreement\b|"
    r"\brequirements?\s+contract\b|"
    # (round 9, .30) "Annual as Needed Street and Alley Maintenance Contract", "Annual Concrete
    # Contract", "Work Order Generated Concrete Repairs": the quantities are notional and the work
    # comes by work order, so the bid total is no project's price
    r"\bannual\s+as[\s-]?needed\b|\bas[\s-]?needed\s+(?:\w+\s+){0,4}?(?:contract|agreement|services?|basis)\b|"
    r"\bannual\s+(?:\w+\s+){1,4}?(?:contract|agreement)s?\b|"
    r"\bwork[\s-]+orders?\s+(?:generated|based|contracts?)\b", re.I)


def contract_hint(lines, head=8):
    """'on_call' when the document's title lines (its first `head` non-blank
    lines) call it so, else ''."""
    top = [s for s in (lines or []) if (s or "").strip()][:head]
    return "on_call" if CONTRACT_HINT_RE.search(" ".join(top)) else ""

# --------------------------------------------------------------------- driver


SUMMARY_HDR_RE = re.compile(
    r"(responding\s+(contractor|supplier|vendor)|respondent|bidder)s?\b.*"
    r"(total|base\s*bid|amount)", re.I)
MONEY_LINE_RE = re.compile(r"^(.{3,80}?)\s+\$\s*([\d, ]+\.?\d{0,2})\s*$")


def parse_summary_totals(path, rel_name, owner):
    """Many solicitations publish only a SUMMARY tab: each responding contractor
    and its total bid, with no line items. Those files yield zero unit prices but
    are still valuable -- a project total plus a bidder count is exactly what the
    competition discount (E[low]/median as a function of N) is estimated from.
    """
    rows, strings = [], []
    try:
        kind = sniff_office(path)          # an Office file under a .pdf name
        if kind == "docx":
            return []
        if path.lower().endswith(".pdf") and not kind:
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages[:4]:
                    strings.extend((page.extract_text() or "").split("\n"))
        else:
            with open(path, "rb") as fh:
                wb = openpyxl.load_workbook(fh, data_only=True, read_only=True)
                try:
                    for ws in wb.worksheets:
                        for r in ws.iter_rows(values_only=True):
                            cells = [txt(c) for c in r]
                            if any(cells):
                                strings.append(" ".join(x for x in cells if x))
                finally:
                    wb.close()
    except Exception:
        return []

    title = ""
    for s in strings[:12]:
        if len(s) > 10 and not re.match(r"^(city of|bid tabulation|solicitation no)", s, re.I):
            title = title or s[:90]
    bd, _src, _all = find_dates(strings)

    start = next((i for i, s in enumerate(strings) if SUMMARY_HDR_RE.search(s)), None)
    if start is None:
        return []
    for s in strings[start + 1:]:
        m = MONEY_LINE_RE.match(s.strip())
        if not m:
            if rows:
                break          # the contractor block has ended
            continue
        name, amt = m.group(1).strip(), num(m.group(2))
        if amt is None or amt < 1000:
            continue
        if NONBIDDER_RE.match(name) or not looks_like_bidder(name):
            continue
        rows.append({"src_file": rel_name, "owner": owner, "project_title": title,
                     "bid_date": bd, "bidder_raw": name,
                     "bidder": canon_bidder(name),
                     "is_engineer_estimate": ENGINEER_RE.search(name) is not None,
                     "total_bid": amt})
    if len(rows) < 2:
        return []
    bids = [r["total_bid"] for r in rows if not r["is_engineer_estimate"]]
    for r in rows:
        r["n_bidders"] = len(bids)
        r["low_bid"] = min(bids) if bids else None
        r["rank"] = (sorted(bids).index(r["total_bid"]) + 1
                     if (not r["is_engineer_estimate"] and r["total_bid"] in bids) else "")
    return rows


def parse_site_totals_tab(path):
    """This tab has no line items -- only Site x Bidder totals, twice over
    ('Bid Total' using as-bid quantities, 'Plan Quantity Total' using plan
    quantities). Both versions are kept and labelled."""
    rows = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for ti, table in enumerate(page.extract_tables()):
                grid = [[txt(c) for c in r] for r in table]
                hdr_i = next((i for i, r in enumerate(grid)
                              if sum(1 for c in r if looks_like_bidder(c)) >= 2), None)
                if hdr_i is None:
                    continue
                names = {i: c for i, c in enumerate(grid[hdr_i]) if looks_like_bidder(c)}
                basis = "plan_quantity" if ti == 1 else "as_bid"
                for r in grid[hdr_i + 1:]:
                    label = txt(r[0]) if r else ""
                    if not re.match(r"^site\s", label, re.I):
                        continue
                    for ci, nm in names.items():
                        v = num(r[ci]) if ci < len(r) else None
                        if v is None or v <= 0:
                            continue
                        rows.append({
                            "src_file": os.path.basename(path),
                            "quantity_basis": basis,
                            "site": label,
                            "bidder_raw": nm,
                            "bidder": canon_bidder(nm),
                            "is_engineer_estimate": ENGINEER_RE.search(nm) is not None,
                            "site_total": v,
                        })
    return rows


def failed_arithmetic_files(recs, min_rows=10, share=0.9):
    """Files whose checkable rows (quantity, price and extension all read)
    number min_rows or more and fail quantity x price = extension in `share`
    or more of them (see main())."""
    arith = defaultdict(lambda: [0, 0])
    for r in recs:
        if r.get("extended_calc") is not None and r.get("extended_reported") is not None:
            arith[r["src_file"]][0] += 1
            arith[r["src_file"]][1] += 1 if r.get("ext_mismatch") == "Y" else 0
    return {f for f, (n, bad) in arith.items() if n >= min_rows and bad >= share * n}


# ---- a "non-scope" section the printed BASE total includes -----------------
# main() gives a CONTINGENCY section the role 'other' (out of the base bid),
# but several tabs total it INTO the base: NRH RFB 24-021 prints 'TOTAL BASE
# BID (SECTIONS I THROUGH V)' with section V the $10,000 project contingency
# (Tex-Pro $100,815, the low bid; read without it, $90,815), NRH 4627 'TOTAL -
# BASE BID' = 'SUBTOTAL - BASE BID' + 'SUBTOTAL - CONTINGENCY', NRH 6123 the
# same; while Colleyville's Roberts Road prints its $180,000 contingency AFTER
# the base, under 'Grand Total Including Contingency'.  So the document
# decides, file by file: the section counts as base when, for the bidders who
# price it, base + section is an amount on the document's TOTAL lines
# (total_line_amounts: no subtotal, no one section's total) and base alone is
# not, for at least one bidder and against none.
def nonbase_sections_in_printed_base(recs, doc_facts):
    """{(src_file, bid_section)} of role-'other' sections inside the printed
    base total."""
    by_file = defaultdict(list)
    for r in recs:
        if r.get("section_role") in ("base", "other"):
            by_file[r["src_file"]].append(r)
    out = set()
    for f, rs in by_file.items():
        secs = {r["bid_section"] for r in rs if r["section_role"] == "other"}
        tl = set((doc_facts.get(f) or {}).get("total_lines") or ())
        if not secs or not tl:
            continue
        base, other = defaultdict(float), defaultdict(float)
        for r in rs:
            e = r.get("extended_reported")
            if e is None and r.get("unit_price") is not None:
                e = r["unit_price"] * (r["quantity"] if r.get("quantity") is not None else 1.0)
            if e is not None:
                (base if r["section_role"] == "base" else other)[r.get("bidder_raw")] += e

        def printed(v):
            c = int(round(v * 100))
            return c > 0 and any(c + d in tl for d in (-1, 0, 1))
        yes = sum(1 for b in other if printed(base[b] + other[b]) and not printed(base[b]))
        no = sum(1 for b in other if printed(base[b]))
        if yes and not no:
            out |= {(f, s) for s in secs}
    return out


# ---- item numbers printed into the description (round 5) ---------------------
# Some readers leave the item number glued to the description: Edinburg
# Brennaleen (coords reader, item_no empty) gives "1Mobilization/Bonds/
# Insurance", "2Traffic Control", ... "724" R.C.P. Class III" -- item 7, a 24"
# pipe, read as a 724 in pipe and priced at $1,184/LF against $87 -- and
# Lewisville 25-4369 / 25-4410 give "#0-71Saw cut full depth concrete" and
# "#0-146" (3750 p.s.i.) concrete for pavement" (item #0-14, 6").  The glued
# number also breaks the family rules ("13stabilized backfill", "71saw cut").
# A leading number is an item number only when the SHEET shows the pattern:
# its descriptions open with a running number (n, n+1, ..., gaps of up to 3,
# restarting at 1 for a new schedule; the same "#D-" section prefix), at
# least three of them with a word right after the number, a run of three
# consecutive numbers, and half the sheet's distinct descriptions in all.  A
# number followed by a unit mark (", ', in, ft, x) is a size and never taken.
_LEAD_CODE_RE = re.compile(r"^\s*(#\s?)?((?:\d{1,2}\s?-\s?)?)(\d{1,3})")
_AFTER_CODE_UNIT_RE = re.compile(
    r"^\s*(?:[\"'\u201d\u2033\u2032]|in\b|inch|ft\b|foot|feet|mm\b|x\s?\d|-\s?(?:in|inch|ft|foot)\b|%|"
    r"(?:st|nd|rd|th)\b)", re.I)


def _lead_code(desc, expect, span):
    """(code, n, section prefix, rest) when `desc` opens with item number n in
    expect .. expect+span-1, else None."""
    m = _LEAD_CODE_RE.match(desc or "")
    if not m:
        return None
    hashp, sect, digits = (m.group(1) or "").strip(), re.sub(r"\s", "", m.group(2) or ""), m.group(3)
    for n in range(expect, expect + span):
        s = str(n)
        if digits.startswith(s):
            rest = digits[len(s):] + desc[m.end():]
            if _AFTER_CODE_UNIT_RE.match(rest):
                return None
            return hashp + sect + s, n, sect, rest
    return None


def strip_leading_item_numbers(recs, stats=None):
    """Move item numbers printed into the description out of it (see above)
    and fill an empty item_no.  Returns the number of rows changed."""
    sheets = {}
    for r in recs:
        sheets.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    changed = items_n = 0
    for rows in sheets.values():
        order, seen = [], set()
        for r in rows:
            d = r.get("description") or ""
            if d and d not in seen:
                seen.add(d)
                order.append(d)
        if len(order) < 3:
            continue
        plan, expect, sect0, prev, run, best, words = {}, 1, None, None, 0, 0, 0
        for d in order:
            c = None
            # an unambiguous number -- a word follows it ("#0-12Remove ...",
            # "#0-39Barrier free ramps") -- (re)starts the count there: the
            # sheet's first numbered item, or after a gap in the numbering
            m0 = _LEAD_CODE_RE.match(d)
            whole = None
            if m0 and re.match(r"[\s.):\-]*[A-Za-z]", d[m0.end():]) \
                    and not _AFTER_CODE_UNIT_RE.match(d[m0.end():]):
                whole = int(m0.group(3))
            if prev is None and whole is not None:
                c = _lead_code(d, whole, 1)
            if c is None:
                c = _lead_code(d, expect, 4)
            if c is not None and sect0 is not None and c[2] != sect0 and c[1] != 1:
                c = None
            if c is None and whole is not None and prev is not None and whole > prev:
                c = _lead_code(d, whole, 1)
                if c is not None and sect0 is not None and c[2] != sect0:
                    c = None
            if c is None and expect != 1:
                c = _lead_code(d, 1, 1)                    # a new schedule
            if c is None:
                continue
            code, n, sect, rest = c
            if sect0 is None or n == 1:
                sect0 = sect
            run = run + 1 if prev is not None and n == prev + 1 else 1
            best = max(best, run)
            prev, expect = n, n + 1
            rest = re.sub(r"^[\s.):\-]+", "", rest)
            if re.match(r"[A-Za-z]{3}", rest):          # a word, not a code ("101S-B")
                words += 1
            plan[d] = (code, rest)
        if words < 3 or best < 3 or 2 * len(plan) < len(order):
            continue
        items_n += len(plan)
        for r in rows:
            p = plan.get(r.get("description") or "")
            if p is None or not p[1]:
                continue
            code, rest = p
            set_description(r, rest)
            if not (r.get("item_no") or "").strip():
                r["item_no"] = code
            changed += 1
    if stats is not None and changed:
        stats["item_number_in_description"] = {"rows": changed, "items": items_n}
    return changed


# ---- a lump sum whose description states its quantity (round 5) --------------
# Mesquite writes the plan quantity into LS earthwork items: "Excavation
# (Roadway) (28,731 Cy)" (25-8014, LS at $1.16M), "Embankment (Final) (Ty D)
# (Density Control) (63,906 Cy)".  Priced as one lump sum from the LS cell
# that line came out at $31.8k.  The stated quantity and unit, in brackets,
# are the line's real quantity and unit: quantity := N, unit := that unit,
# unit_price := the lump sum / N, so quantity x unit_price is still the lump
# sum and no money moves (unit_note 'ls_quantity_in_description', qty_source
# 'ls_description'; unit_raw keeps the printed LS).  Exactly one bracketed
# quantity, of a measured unit, above 1; never a per / max / min figure.
_LS_QTY_RE = re.compile(
    r"\(\s*(?:approx(?:\.|imately)?\s*|est(?:\.|imated)?\s*|plan\s+quantity\s*[:=-]?\s*)?"
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(c\.?\s?y\.?|cu\.?\s?yds?\.?|cubic\s+yards?|s\.?\s?y\.?|sq\.?\s?yds?\.?|square\s+yards?|"
    r"l\.?\s?f\.?|lin\.?\s?ft\.?|linear\s+f(?:ee|oo)t|s\.?\s?f\.?|sq\.?\s?ft\.?|square\s+f(?:ee|oo)t|"
    r"tons?|acres?|ac\.?|gal(?:lons?)?\.?)\s*\)", re.I)


_LS_QTY_QUALIFIED_RE = re.compile(r"\b(?:max(?:imum)?|min(?:imum)?|up\s+to|not\s+to\s+exceed|per|each|every)\b\.?\s*\d", re.I)


def _ls_unit(u):
    u = re.sub(r"[^a-z]", "", u.lower())
    if u.startswith(("cy", "cuyd", "cubic")):
        return "CY"
    if u in ("sy", "sqyd", "sqyds") or u.startswith("squareyard"):
        return "SY"
    if u.startswith(("lf", "linft", "linear")):
        return "LF"
    if u in ("sf", "sqft") or u.startswith("squarefe") or u.startswith("squarefo"):
        return "SF"
    if u.startswith("ton"):
        return "TON"
    if u.startswith("ac"):
        return "AC"
    if u.startswith("gal"):
        return "GAL"
    return None


def ls_quantity_in_description(desc):
    """(quantity, unit) stated in brackets in an LS description, or None."""
    hits = set()
    for m in _LS_QTY_RE.finditer(desc or ""):
        u = _ls_unit(m.group(2))
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if u:
            hits.add((v, u))
    if len(hits) != 1 or _LS_QTY_QUALIFIED_RE.search(desc or ""):
        return None
    v, u = hits.pop()
    return (v, u) if v > 1 else None


_TRAIL_ITEM_QTY_RE = re.compile(r"\s+(\d{1,4})\s+(\d[\d,]*(?:\.\d+)?)\s*$")


def strip_trailing_item_quantity(recs, stats=None):
    """Parser round 8 (.29): the item number and the quantity read into the END of the description
    cell -- Frisco 2406-104's "INSTALL 48-INCH DIP CLASS 200 WATER PIPE BY OPEN CUT 14 4105" (item
    #0-14, 4,105 LF), "MOBILIZATION (5% MAX) 1 1", 70 items in one tab.  A trailing pair is removed
    when its first number is the row's own item number (the last integer of item_no) and its second
    the row's own quantity, and only on a sheet where at least three descriptions show it (one
    coincidence is no layout).  Returns the number of rows changed."""
    sheets = {}
    for r in recs:
        sheets.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    changed = 0
    for rows in sheets.values():
        plan = {}
        for r in rows:
            d = r.get("description") or ""
            m = _TRAIL_ITEM_QTY_RE.search(d)
            q = r.get("quantity")
            if not m or q is None:
                continue
            nums = re.findall(r"\d+", r.get("item_no") or "")
            if not nums or nums[-1].lstrip("0") != m.group(1).lstrip("0"):
                continue
            try:
                qq = float(m.group(2).replace(",", ""))
            except ValueError:
                continue
            if abs(qq - q) > 1e-6 * max(1.0, abs(q)):
                continue
            rest = d[:m.start()].rstrip()
            if re.search(r"[A-Za-z]{3}", rest):
                plan[(d, r.get("item_no"))] = rest
        if len({k[0] for k in plan}) < 3:
            continue
        for r in rows:
            rest = plan.get((r.get("description") or "", r.get("item_no")))
            if rest is None:
                continue
            set_description(r, rest)
            changed += 1
    if stats is not None and changed:
        stats["item_quantity_at_end_of_description"] = changed
    return changed


# ---- (round 11, .32) the UNIT (and quantity) read into the end of the description -------------------
# Where the header names no unit or quantity column the reader can place, the description takes the
# columns after it: Frisco's bid-system export ('Quan(ti)ty Required | Unit of Measure' read as no
# caption) gives "MOBILIZATION (5% MAX) 017113 1 LS" (Frisco on the Green, 1,279 rows; Buffalo Ridge Park,
# Bid 2507-105 traffic signals), Mansfield's 'Project Item Information' template "Mobilization LS 1"
# (Debbie Lane), Northlake's trunk-line tab "8" SDR 26 PVC Wastewater Line (Open Cut) LF", Collin
# County's supplier tabs "... 2 each" -- the units are printed, but every such row went out without one.
# A description that ENDS with a unit of measure, alone ("... LF") or beside a number ("... 1 LS",
# "... LS 1"), gives the row that unit when:
#   * the row has no unit of its own;
#   * the unit is a measure unit (LS, LF, SY, SF, CY, CF, EA / each, MO, TON, AC, STA, GAL, LB, HR, DAY,
#     WK, MG, VF, ALLOW), never FT / IN (a dimension: '6 FT', '12 IN'), never a goods unit (box, case,
#     lot, head: words), never after 'per' or '/' (a rate in words), and a unit alone only as an
#     abbreviation (LS, LF, SY, CY, EA, STA, ...), not a word;
#   * the number beside it is the row's own quantity, or -- the row having none -- number x unit price is
#     the printed extension (the quantity is then taken too); with neither a quantity nor an extension the
#     number proves nothing and only the unit is read;
#   * on the row's sheet at least three descriptions, and at least half of those without a unit, end
#     this way (one coincidence is no column).
# The unit and the number are removed from the description and the row is marked unit_note
# 'unit_in_description'.  A unit and quantity that
# recover_code_only_descriptions removed with the words it took from the item cell ('#1-1 Project Sign
# 15813 EA 1', Frisco Bid 2503-062) are read the same way (r['_desc_tail']).
_TAIL_UNITS = {"LS", "LF", "SY", "SF", "CY", "CF", "EA", "MO", "TON", "AC", "STA", "GAL", "LB", "HR", "DAY",
               "WK", "MG", "VF", "ALLOW"}
_TAIL_UNIT_WORD = (r"(?:l\.?\s?s\.?|lump\s+sum|lsum|l\.?\s?f\.?|lin\.?\s?ft\.?|s\.?\s?y\.?|sq\.?\s?yds?\.?|"
                   r"s\.?\s?f\.?|sq\.?\s?ft\.?|c\.?\s?y\.?|cu\.?\s?yds?\.?|c\.?\s?f\.?|ea\.?|each|mo\.?|mos\.?|"
                   r"months?|tons?|ac\.?|acres?|sta\.?|gal\.?|gallons?|lbs?\.?|hrs?\.?|hours?|days?|wks?\.?|"
                   r"weeks?|mg|v\.?\s?f\.?|vlf|allow(?:ance)?|al|alw)")
_TAIL_ABBR = {"LS", "L.S.", "LF", "L.F.", "SY", "S.Y.", "SF", "S.F.", "CY", "C.Y.", "CF", "EA", "EA.", "MO",
              "MOS", "AC", "STA", "STA.", "GAL", "HR", "HRS", "VF", "VLF", "LSUM", "LBS", "WK", "MG"}
_TAIL_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_TAIL_QU_RE = re.compile(r"^(.*?)(?:(?<=[\s)\]])|^)" + _TAIL_NUM + r"\s*(" + _TAIL_UNIT_WORD + r")\s*$", re.I)
_TAIL_UQ_RE = re.compile(r"^(.*?)\s(" + _TAIL_UNIT_WORD + r")\s+" + _TAIL_NUM + r"\s*$", re.I)
_TAIL_U_RE = re.compile(r"^(.*?)\s(" + _TAIL_UNIT_WORD + r")\s*$", re.I)
_TAIL_RATE_RE = re.compile(r"(?:\bper|/)\s*$", re.I)


def _tail_unit(text):
    """(text before, number or None, unit as printed) of a description ending with a unit, or None."""
    s = txt(text)
    for rx, kind in ((_TAIL_QU_RE, "qu"), (_TAIL_UQ_RE, "uq"), (_TAIL_U_RE, "u")):
        m = rx.match(s)
        if not m:
            continue
        if kind == "qu":
            pre, n, u = m.group(1), m.group(2), m.group(3)
        elif kind == "uq":
            pre, u, n = m.group(1), m.group(2), m.group(3)
        else:
            pre, u, n = m.group(1), m.group(2), None
        if norm_unit(u) not in _TAIL_UNITS:
            continue
        if kind == "u" and (u.upper().replace(" ", "") not in _TAIL_ABBR or re.search(r"\d\s*$", pre)):
            continue                      # a word, or a number beside it the forms above refused
        if _TAIL_RATE_RE.search(pre) or not re.search(r"[A-Za-z]{3}", pre):
            continue
        if kind == "qu" and re.search(r"\d\s*(?:x|/|-|\+)\s*$", pre, re.I):
            continue                      # '2 x 4 LF', '1/2 LS': the number is part of a dimension
        try:
            q = float(n.replace(",", "")) if n is not None else None
        except ValueError:
            continue
        return pre.rstrip(" ,;:-"), q, u
    return None


def units_at_end_of_description(recs, stats=None):
    """See above.  Returns the number of rows given a unit."""
    sheets = {}
    for r in recs:
        sheets.setdefault((r.get("src_file"), r.get("src_sheet")), []).append(r)
    changed = qset = 0
    for rows in sheets.values():
        plan, votes, bad, nounit = {}, {}, set(), set()
        for r in rows:
            tail_txt = r.get("_desc_tail")
            if (r.get("unit_raw") or "").strip() or r.get("unit_price") is None:
                continue
            d = r.get("description") or ""
            nounit.add(d)
            key = (d, r.get("item_no"))
            if tail_txt:
                got = _tail_unit("words " + tail_txt)      # the tail removed with the item cell's words
                got = (d, got[1], got[2]) if got else None
            else:
                got = _tail_unit(d)
            if got is None:
                bad.add(key)                  # the same item read without a unit tail: leave it
                continue
            pre, n, u = got
            prev = plan.get(key)
            if prev is not None and prev != (pre, n, u):
                bad.add(key)                  # the same item read two ways: leave it
                continue
            plan[key] = (pre, n, u)
            # does the number beside the unit say this row's quantity?  (the row's own quantity, or
            # number x unit price = the printed extension); a row with neither says nothing
            v = votes.setdefault(key, [0, 0])
            q, up, ext = r.get("quantity"), r.get("unit_price"), r.get("extended_reported")
            if n is None:
                continue
            if q is not None:
                v[0 if abs(n - q) <= 1e-6 * max(1.0, abs(q)) else 1] += 1
            elif up is not None and ext is not None:
                v[0 if abs(n * up - ext) <= _QTY_TOL * max(abs(ext), 1.0) else 1] += 1
        for k in list(plan):
            pre, n, u = plan[k]
            agree, disagree = votes.get(k, [0, 0])
            if k in bad or (n is not None and disagree and agree <= disagree):
                plan.pop(k)               # the number is not the item's quantity: no column
        hits = {k[0] for k in plan}
        if len(hits) < 3 or len(hits) < 0.5 * len(nounit):
            continue
        for r in rows:
            if (r.get("unit_raw") or "").strip():
                continue
            key = (r.get("description") or "", r.get("item_no"))
            p = plan.get(key)
            if not p:
                continue
            pre, n, u = p
            if r.get("_desc_tail"):
                pre = r.get("description") or ""
            if pre != (r.get("description") or ""):
                set_description(r, pre)
            r["unit_raw"] = u
            r["unit"] = norm_unit(u)
            r["unit_note"] = "unit_in_description"
            if n is not None and r.get("quantity") is None and votes.get(key, [0, 0])[0] > 0:
                # the item's printed quantity, proved on its other rows: a row whose own extension
                # disagrees keeps it and is flagged by ext_mismatch, like any column read
                r["quantity"] = n
                r["qty_source"] = "desc_tail_verified"
                qset += 1
            changed += 1
    for r in recs:
        r.pop("_desc_tail", None)
    if stats is not None and changed:
        stats["unit_in_description"] = {"rows": changed, "quantities": qset}
    return changed


def apply_ls_quantity_in_description(r):
    """See _LS_QTY_RE.  Returns True when the row was converted."""
    if r.get("unit") != "LS" or r.get("unit_suspect") == "Y" or r.get("ext_mismatch") == "Y":
        return False
    q, up = r.get("quantity"), r.get("unit_price")
    if (q is not None and abs(q - 1.0) > 1e-9) or not up:
        return False
    got = ls_quantity_in_description(r.get("description"))
    if got is None:
        return False
    n, unit = got
    amount = up * (q if q is not None else 1.0)
    r["quantity"] = n
    r["unit_price"] = amount / n
    r["unit"] = unit
    r["extended_calc"] = amount
    r["unit_note"] = "ls_quantity_in_description"
    r["qty_source"] = "ls_description"
    return True


# ---- EA by the hundred on a pipe line (round 5) -----------------------------
# A pipe, casing or grout-abandonment line billed "EA" with a quantity of 500
# or more is almost certainly linear feet: Mesquite 26-8209 prints "EA" x
# 1,145 for grouting an abandoned 6" water line ($12.50 each), priced at
# $1,469/EA from the EA cell; a 24" DIP "EA" x 943 was priced at $4,400
# against $492.  The unit is not guessed: the row loses its unit (unit_note
# 'ea_quantity_suspect') so no EA cell prices from it, but its money stays in
# the bidders' totals (main()).
_EA_PIPE_FAMILIES = {"storm_pipe", "sanitary_pipe", "water_pipe", "pipe_bursting",
                     "box_culvert", "encasement"}
_GROUT_ABANDON_RE = re.compile(r"\bgrout\w*\b.{0,60}\bab[ao]nd[ao]n\w*|\bab[ao]nd[ao]n\w*\b.{0,60}\bgrout\w*|"
                               r"\bflowable\s+fill\b.{0,40}\bab[ao]nd[ao]n\w*|"
                               r"\b(?:water|sewer|sanitary|wastewater|storm)\s+(?:line|main|sewer|drain)\s+grouting\b")
EA_SUSPECT_MIN_QTY = 500


# (round 6, .27) conduit, duct and cable are linear too: Highland Park's
# Wycliffe Ave (2026) prints "CONDT (PVC) (SCHD 40) (6")" as EA x 1,240 and
# the 3" as EA x 355, bid at $56 and $34 each (per-foot prices), and the
# sized electrical_lighting|EA cells (ground boxes, foundations) priced them
# at $1,559 and $841 -- $2.2M on two lines.  For these the bar is 100: no
# conduit or cable run is bought by the hundred pieces, while splices,
# terminations, connectors, risers, fittings and boxes are EA items and stay.
_EA_LINEAR_ELEC_RE = re.compile(r"\b(?:conduits?|condt|ducts?|duct\s?banks?|innerducts?|cables?|"
                                r"conductors?|condr|wires?|wiring)\b")
_EA_LINEAR_ELEC_NOT_RE = re.compile(r"\b(?:splices?|terminat\w*|connectors?|risers?|fittings?|boxe?s?|"
                                    r"markers?|tags?|plugs?|caps?|lugs?|clamps?|straps?|sweeps?|elbows?|"
                                    r"couplings?|adapters?|bushings?|heads?|poles?|bases?|foundations?)\b")
_EA_ELEC_FAMILIES = {"electrical_lighting", "traffic_signal"}
EA_SUSPECT_MIN_QTY_LINEAR_ELEC = 100
# (round 7, .28) the same bar, in ANY family, for the utility runs that are
# linear by name: Azle's Walnut Creek force main (2024) prints "Tracer Wire" as
# EA x 4,530 (bid $0.60 each, a per-foot price; `other`, so the conduit rule
# above never saw it) and was priced at $28/EA.  Tracer / locator / toning
# wire and warning / marking / detection / identification tape only -- a roll
# of electrical or Teflon tape is a supply item, and a tracer-wire test
# station, box or splice kit is bought by the piece.
_EA_LINEAR_UTIL_RE = re.compile(r"\b(?:tracer|tracing|trace|locat\w*|toning|toner)\s+wires?\b|"
                                r"\b(?:warning|marking|marker|detect\w*|identification|caution|locat\w*)\s+tapes?\b")
_EA_LINEAR_UTIL_NOT_RE = re.compile(r"\b(?:boxe?s?|stations?|splices?|kits?|connectors?|lugs?|clamps?|"
                                    r"terminals?|anodes?|access\s+points?|rolls?)\b")
# Bedding / embedment AS THE ITEM is pipe-zone material bought by the foot,
# the yard or the ton, never by the piece: White Settlement's Rumfield & Gibbs
# (2022) prints "Cement Stabilized Sand Embedment" as EA x 40 (bid $75 each;
# the sister letting Rowland St prints it LF at $80) and it was priced at
# $1,354/EA.  Only in the bedding-material families (a pipe, service, valve or
# hydrant line "including embedment" is not this item) and only with a
# granular / cement / pipe word (not "BEDDING AND TOWELS: BLANKET").  The bar is
# 20: no bedding is placed in twenty separate pieces.
_EA_BEDDING_FAMILIES = {"flowable_backfill", "borrow_backfill", "embankment_fill", "subgrade_stab", "other"}
_EA_BEDDING_RE = re.compile(r"^(?!.*\b(?:includ\w*|incl|w/|with|towels?|blankets?|pillow\w*|mattress\w*|linens?)\b)"
                            r"(?=.*\b(?:sand|gravel|rock|stone|cement\w*|crushed|aggregate|granular|select|pipe|"
                            r"flowable|clsm|cls)\b)(?:\S+\s+){0,5}?(?:bedding|embedment)\b")
EA_SUSPECT_MIN_QTY_BEDDING = 20


def ea_quantity_suspect(r):
    if (r.get("unit") or "") != "EA":
        return False
    q = r.get("quantity")
    if q is None or q < min(EA_SUSPECT_MIN_QTY, EA_SUSPECT_MIN_QTY_LINEAR_ELEC,
                            EA_SUSPECT_MIN_QTY_BEDDING):
        return False
    dn = r.get("desc_norm") or ""
    if (r.get("item_family") in _EA_ELEC_FAMILIES and _EA_LINEAR_ELEC_RE.search(dn)
            and not _EA_LINEAR_ELEC_NOT_RE.search(dn)):
        return q >= EA_SUSPECT_MIN_QTY_LINEAR_ELEC
    if _EA_LINEAR_UTIL_RE.search(dn) and not _EA_LINEAR_UTIL_NOT_RE.search(dn):
        return q >= EA_SUSPECT_MIN_QTY_LINEAR_ELEC
    if r.get("item_family") in _EA_BEDDING_FAMILIES and _EA_BEDDING_RE.search(dn):
        return q >= EA_SUSPECT_MIN_QTY_BEDDING
    # (round 8, .29) trench safety is priced per LF: "Trench Safety for Storm Drain Systems" EA x 1,514
    # at $1.07 was priced from the EA cell (a $1,500 trench-safety plan) at $6,342 each
    if r.get("item_family") == "trench_safety" and q >= EA_SUSPECT_MIN_QTY_LINEAR_ELEC:
        return True
    if q < EA_SUSPECT_MIN_QTY:
        return False
    return (r.get("item_family") in _EA_PIPE_FAMILIES) or bool(_GROUT_ABANDON_RE.search(dn))


# ---- a lump sum printed with a measure unit (round 6, .27) -------------------
# One "SY" of site grading at $3,000-17,000 is a lump sum: Richardson 05-22
# (2021) prints "Provide site grading improvements ..." as SY x 1, and that row
# was half of grading|SY (the other half riffle micro-grading), which priced
# Azle's 770 SY of site grading at $163/SY.  Per ITEM (every bidder's row of it,
# engineer included): a measure unit (SY / SF / LF / CY), quantity 1 on every
# row, a family whose measure price cannot physically reach $1,000, and a
# median unit price of $1,000 or more -> unit LS, money unchanged
# (unit_note 'measure_qty1_lump_sum').
MEASURE_QTY1_UNITS = {"SY", "SF", "LF", "CY"}
MEASURE_QTY1_MIN_PRICE = 1000.0
MEASURE_QTY1_FAMILIES = {
    "grading", "seeding_sod", "erosion_control", "excavation", "embankment_fill", "borrow_backfill",
    "flowable_backfill", "site_prep_clearing", "sidewalk", "curb_gutter", "barrier_free_ramp",
    "driveway", "flex_base", "subgrade_stab", "asphalt_pavement", "conc_pavement", "pavement_milling",
    "surface_treatment", "sawcut", "pavement_marking", "cleaning_desilting", "demo_pavement",
    "demo_sidewalk", "demo_other", "trm", "trm_permanent", "trm_temporary", "irrigation",
    "mowing_vegetation"}


def measure_qty1_lump_sums(rows):
    """Item keys (see _measure_item_key) of the rows that are lump sums
    printed with a measure unit; the caller sets their unit to LS."""
    by = {}
    for r in rows:
        if (r.get("unit") or "") not in MEASURE_QTY1_UNITS:
            continue
        by.setdefault(_measure_item_key(r), []).append(r)
    out = set()
    for k, rs in by.items():
        if any((r.get("item_family") or "") not in MEASURE_QTY1_FAMILIES for r in rs):
            continue
        if any(r.get("quantity") is None or abs(r["quantity"] - 1.0) > 1e-9 for r in rs):
            continue
        ups = sorted(r["unit_price"] for r in rs
                     if r.get("unit_price") is not None and not r.get("is_engineer_estimate"))
        if not ups:
            continue
        med = ups[len(ups) // 2] if len(ups) % 2 else 0.5 * (ups[len(ups) // 2 - 1] + ups[len(ups) // 2])
        if med >= MEASURE_QTY1_MIN_PRICE:
            out.add(k)
    return out


def _measure_item_key(r):
    return (r.get("src_file"), r.get("src_sheet"), r.get("bid_section"), r.get("item_no"),
            r.get("desc_norm"), r.get("unit"))
_ITEM_WORDS_RE = re.compile(r"^\s*#?\s*((?:[A-Za-z]{1,5}[-.]?)?\d{1,4}[A-Za-z]?(?:[-.]\d{1,4}[A-Za-z]?)*)[.):]?\s+"
                            r"(?:\d{5,6}\s+)?(?=.*[A-Za-z]{3})(.+)$")
_TRAILING_UNIT_QTY_RE = re.compile(r"\s+(?:tx\s?dot\s+)?(?:\d{2,6}\s+)?(?:LS|L\.S\.|EA|EACH|SY|SF|LF|CY|TON|TONS|"
                                   r"GAL|AC|MO|HR|DAY|STA|VF|LB)\s+[\d,.]+\s*$", re.I)
_MULTI_ITEM_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,5}(?:-[A-Za-z0-9]{1,3})*-\d{1,3}(?!\d)")


def _split_item_words(item_no, desc):
    """(item_no, description) for an item cell that holds the words, or None.
    "1. Mobilization" -> ("1", "Mobilization"); "#1-2 Mobilization TX DOT LS 1"
    -> ("1-2", "Mobilization"); "MOBILIZATION" beside "17113" (a spec number)
    -> ("", "MOBILIZATION"); "B-1 Reinforced Concrete Pipe (Class III)" beside
    '(18")' -> ("B-1", 'Reinforced Concrete Pipe (Class III) (18")').  A bare
    number beside the words never becomes the item number: Frisco Dominion
    Trail's "329223 SODDING" stands beside its quantity, 1642.  Not a cell that
    glues two items ("ALT-A-1 ... ALT-A-2 ...")."""
    s = txt(item_no)
    if desc_is_code_only(s) or len(_MULTI_ITEM_RE.findall(s)) >= 2:
        return None
    code, words = "", s
    m = _ITEM_WORDS_RE.match(s)
    if m:
        code, words = m.group(1), m.group(2)
    words = _TRAILING_UNIT_QTY_RE.sub("", words).strip()
    if desc_is_code_only(words):
        return None
    old = txt(desc)
    if old and not re.fullmatch(r"[\d,.\s]+", old) and not _ITEM_CODE_RE.match(old):
        words = words + " " + old            # a continuation: '(18")'
    elif old and not code and _ITEM_CODE_RE.match(old) and re.search(r"[A-Za-z]", old):
        code = old                            # a lettered code ('P05'); a bare number may be the quantity
    return code, words


def _same_item_key(r):
    q = r.get("quantity")
    return (r.get("src_file"), (r.get("bidder_raw") or "").strip(), txt(r.get("item_no")).upper(),
            norm_unit(r.get("unit_raw") or ""), None if q is None else round(abs(q), 4))


def recover_code_only_descriptions(recs, stats=None):
    """Round 7 (.28): give a row whose description is only a code
    (desc_is_code_only) the words the page holds for it -- (a) its own item
    cell (_split_item_words), (b) the same bidder's same item (item number,
    unit, |quantity|) printed in full elsewhere in the file, when that is ONE
    description and it ends with the fragment (Beverly Dr's base-bid "P10 P2)"
    is the alternate's "P10 8" REINFORCED CONCRETE PAVEMENT ... (CL P1 OR
    P2)", -3,460 SY at the same $90).  Returns (rows from the item cell, rows
    from the same item)."""
    n_item = n_same = 0
    for r in recs:
        if not desc_is_code_only(r.get("description")):
            continue
        got = _split_item_words(r.get("item_no"), r.get("description"))
        if got is None:
            continue
        # (round 11) the unit and quantity _split_item_words drops from the words ('#1-1 Project Sign
        # 15813 EA 1'): units_at_end_of_description reads them for a row with no unit
        if not (r.get("unit_raw") or "").strip():
            s_ = txt(r.get("item_no"))
            m_ = _ITEM_WORDS_RE.match(s_)
            t_ = _TRAILING_UNIT_QTY_RE.search(m_.group(2) if m_ else s_)
            if t_:
                r["_desc_tail"] = t_.group(0)
        r["item_no"] = got[0]
        set_description(r, got[1])
        n_item += 1
    full = {}
    for r in recs:
        if txt(r.get("item_no")) and not desc_is_code_only(r.get("description")):
            full.setdefault(_same_item_key(r), set()).add(r["description"])
    for r in recs:
        if not txt(r.get("item_no")) or not desc_is_code_only(r.get("description")):
            continue
        cands = full.get(_same_item_key(r))
        if not cands or len(cands) != 1:
            continue
        cand = next(iter(cands))
        frag = norm_desc(r.get("description"))
        if txt(r.get("description")).upper() == txt(r.get("item_no")).upper():
            frag = ""                         # the item number again: no tail to check
        if frag and not norm_desc(cand).endswith(frag):
            continue
        set_description(r, cand)
        n_same += 1
    if stats is not None and (n_item or n_same):
        stats["code_only_description_recovered"] = {"from_item_cell": n_item, "from_same_item": n_same}
    return n_item, n_same


# ---- the WIDTH of a sidewalk or trail bought by the foot (round 7, .28) ------
# A sidewalk or trail priced per LF is priced by its width: Azle's "6' Concrete
# Sidewalk" (2023, 1,685 LF, bid $45/LF) was priced at $7.90 from sidewalk|LF,
# an unsized cell of 4-5 ft walks, sidewalk lugs and footings ($14-17/LF).  For
# an LF line of the sidewalk family (sidewalk, trail) size_in is the WIDTH IN
# FEET -- like box_culvert's opening area in square feet, a sidewalk|LF cell is
# only ever compared with other sidewalk|LF cells -- so build_master.size_bucket
# splits 4-5 ft (0-6), 6-8 ft (6-9), 10-12 ft (9-13) and 14-18 ft (13-19).  An
# LF sidewalk line that prints no width is unsized: its "4 in" is a thickness,
# which sets no price per foot.  Read from the description AS PRINTED, because
# norm_desc drops the foot mark ("6' Concrete Sidewalk" -> "6 concrete
# sidewalk").  SY / SF lines keep their thickness.
_FT = r"(?:'|\u2019|\u2032|ft\b\.?|foot\b|feet\b)"
_WIDTH_RES = (
    re.compile(r"(?<![\d./x])(\d{1,2}(?:\.\d)?)\s*-?\s*" + _FT + r"\s*-?\s*(?:in\s+)?(?:wide|width)", re.I),
    re.compile(r"(?:\b|(?<=[a-z]))width\s*(?:of\s*|=\s*|:\s*)?(\d{1,2}(?:\.\d)?)\s*" + _FT, re.I),
    re.compile(r"(?<![\d./x])(\d{1,2}(?:\.\d)?)\s*-?\s*" + _FT + r"\s*-?\s*"
               r"(?:(?!(?:tall|high|deep|depth|long|length|height|radius|dia\w*|thick\w*)\b)[a-z&/\-]+\s+){0,3}?"
               r"(?:sidewalks?|trails?|walks?|walkways?|paths?)\b", re.I),
)
_WIDTH_IN_RE = re.compile(r"(?<![\d./x])(\d{2,3})\s*-?\s*(?:\"|\u201d|in\b\.?|inch(?:es)?\b)\s*-?\s*(?:wide|width)", re.I)
WIDTH_FT_MIN, WIDTH_FT_MAX = 3.0, 20.0
WIDTH_LF_FAMILIES = {"sidewalk"}
# A boardwalk, pier or bridge on a trail is a structure at $700-1,500/LF
# (Celina Ousley Park's "Trail - Boardwalk - Metal Grating 8 ft Width"), not a
# walk of that width: it stays unsized rather than join the 6-9 ft walks.
_WIDTH_NOT_WALK_RE = re.compile(r"\b(?:boardwalks?|piers?|bridges?|gratings?|decks?)\b", re.I)


def width_ft(description):
    """The width in feet a description prints ("6' wide", "5-foot-wide",
    "5-ft in width", "width 6ft", "6' Concrete Sidewalk", '60" wide'), or
    None; 3-20 ft only."""
    s = txt(description)
    for rx in _WIDTH_RES:
        m = rx.search(s)
        if m:
            v = float(m.group(1))
            if WIDTH_FT_MIN <= v <= WIDTH_FT_MAX:
                return v
    m = _WIDTH_IN_RE.search(s)
    if m:
        v = float(m.group(1)) / 12.0
        if WIDTH_FT_MIN <= v <= WIDTH_FT_MAX:
            return round(v, 2)
    return None


def lf_width_size(r):
    """size_in of an LF sidewalk / trail row: its width in feet, or None."""
    if (r.get("unit") or "") == "LF" and r.get("item_family") in WIDTH_LF_FAMILIES:
        if _WIDTH_NOT_WALK_RE.search(txt(r.get("description"))):
            return None
        return width_ft(r.get("description"))
    return r.get("size_in")


def unit_cell_repeats_quantity(r):
    """True for a row whose UNIT cell prints the quantity again ('58 | 58')
    and whose arithmetic proves it: quantity x unit price = the printed
    extension.  Mesquite 24-7401 (2024) prints items 37-43 that way, and as
    unit_suspect rows they left every total -- ANA's low bid read $9,287,190
    against the $9,991,724 printed and awarded (tail audit 2026-11-20).  Such a
    row keeps its money in the totals and loses only its unit (main()), like
    clear_lump_sum_with_quantity.  A numeric unit cell that is NOT the quantity
    is a shifted column and stays suspect."""
    raw = (r.get("unit_raw") or "").strip()
    if not raw or not NUMERIC_UNIT_RE.match(raw):
        return False
    try:
        n = float(raw.replace(",", ""))
    except ValueError:
        return False
    q, up, ext = r.get("quantity"), r.get("unit_price"), r.get("extended_reported")
    if q is None or up is None or ext is None or r.get("ext_mismatch") == "Y":
        return False
    if abs(n - q) > 1e-6 * max(1.0, abs(q)):
        return False
    return abs(q * up - ext) <= max(0.01, 0.005 * abs(ext))


# ---- an item EVERY bidder's printed grand total leaves out -----------------
# The document's own total formula decides what the base bid is.  Southlake's
# TW King pump station (2026) prints 'C Total Base Bid with Extra Work Items
# (Sum of A and B-01)': B-02, a 1250 kW generator, is priced by every bidder
# and left out of the total the city awarded on, and read as base it put
# $1.03M-$1.52M on every bidder (Taknek $9,501,245 against the $8,471,944
# printed; the 3rd and 4th bidders swapped; tail audit 2026-11-20).  Proved,
# not guessed, per FILE: no bidder's base total is on the document's TOTAL
# lines (total_line_amounts), and there is exactly ONE item whose removal puts
# every bidder's total there.  That item's rows take the role 'other'.  Not per
# sheet: a page that holds an alternate block and one base line can, less that
# line, equal the alternate's printed total for every bidder (Richardson's
# Jupiter Rd bridge, 2021, would have lost its $25,000 contingency that way).
def items_outside_printed_total(recs, doc_facts):
    """{(src_file, item_no, desc_norm)} of base items outside the printed
    grand total of every bidder in the file."""
    by_file = defaultdict(list)
    for r in recs:
        if r.get("section_role") == "base" and not r.get("is_engineer_estimate"):
            by_file[r["src_file"]].append(r)
    out = set()
    for f, rs in by_file.items():
        tl = set((doc_facts.get(f) or {}).get("total_lines") or ())
        if len(tl) < 2:
            continue
        tot = defaultdict(float)
        per = defaultdict(lambda: defaultdict(float))
        for r in rs:
            e = r.get("extended_reported")
            if e is None and r.get("unit_price") is not None:
                e = r["unit_price"] * (r["quantity"] if r.get("quantity") is not None else 1.0)
            if e is None:
                continue
            b = r.get("bidder_raw")
            tot[b] += e
            per[(r.get("item_no") or "", r.get("desc_norm") or "")][b] += e
        bidders = [b for b in tot if tot[b] > 0]
        if len(bidders) < 2:
            continue

        def printed(v):
            c = int(round(v * 100))
            return c > 0 and any(c + d in tl for d in (-1, 0, 1))
        if any(printed(tot[b]) for b in bidders):
            continue
        hits = [k for k, pb in per.items()
                if all(pb.get(b, 0) > 0 and printed(tot[b] - pb[b]) for b in bidders)]
        if len(hits) == 1:
            out.add((f,) + hits[0])
    return out


def clear_lump_sum_with_quantity(r):
    """A row with unit LS and a quantity above one that is not already flagged
    ext_mismatch loses the unit LS (unit_note 'lump_sum_with_quantity', see
    main()).  It is NOT marked unit_suspect: its quantity x price is the money
    the bidder bid, so it stays in the letting's totals; only its unit is
    unknown, and a row without a unit is left out of every unit-price table.
    Returns True when it did."""
    q = r.get("quantity")
    if r.get("unit") == "LS" and q is not None and q > 1 and r.get("ext_mismatch") != "Y":
        r["unit"] = ""
        r["unit_note"] = "lump_sum_with_quantity"
        return True
    return False


# ---- which files the site-level reader is for --------------------------------
# One company tab (test data only) prints Site x Bidder totals and no line
# items, so it has its own reader.  main() used to call it for every input
# whose name merely CONTAINED one word of that file's name and kept only the
# last result: a public tab with the same word in a road name sorted after the
# company file, read 0 site rows and wiped the rows already read -- and
# site_totals.csv, written only when rows exist, went stale without a word.
# The reader now runs for exactly the files named in the private local
# configuration (shared/local_config.py, key "site_level_files"), top-level only,
# and its rows are collected per file, never overwritten.  A public checkout
# names no such file.
SITE_LEVEL_FILES = frozenset(local_config.get("site_level_files", []))


def site_level_inputs(files, names=None):
    """The inputs the site-level reader runs on: exact top-level names only."""
    names = SITE_LEVEL_FILES if names is None else names
    return [f for f in files if f in names]


# ---- a file whose bidder NAMES are mostly garbage --------------------------
# A text layer made by bad OCR reads every cell, names included, as noise:
# Richardson 02-22 Custer Road ('AXIS (Qml\ACTJNG l~C', "DOM Ccmn'RUCT10fll
# COftPOAATIO!ol", "MiUltOSW.tU;'(ltA r..SONS DC") parsed to 755 rows with
# bidder totals of $0.7-2,900 billion, 470 of them in the panel's price pool.
# When the names are noise the numbers beside them are too.  A name TOKEN is
# garbled when it holds a character no firm name carries (\ ~ ; ! | { } < > ^),
# letters on both sides of digits ('RUCT10fll') or digits on both sides of
# letters ('1x9c'), or flips from lower to upper case twice inside the word
# ('MiUltOSW'; 'McMahon' flips once).  A NAME is garbled when at least a third
# of its tokens are.  A FILE whose bidder columns are garbled two times in
# three or more (at least two columns) is dropped whole and listed; on the
# 2026-11-19 corpus that is the Custer Road tab alone (one other garbled name,
# 'Au,nm C4notructTon, LLC', sits among clean ones and stays).
_GARBLE_CHAR_RE = re.compile(r"[\\~;!|{}<>^]")
_GARBLE_MIX_RE = re.compile(r"[A-Za-z]\d+[A-Za-z]|\d[A-Za-z]+\d")


def _garbled_token(t):
    if _GARBLE_CHAR_RE.search(t):
        return True
    core = t.strip("()[]\"'.,:-")
    if _GARBLE_MIX_RE.search(core):
        return True
    return sum(1 for p, q in zip(core, core[1:]) if p.islower() and q.isupper()) >= 2


def garbled_name(name):
    toks = (name or "").split()
    g = sum(1 for t in toks if _garbled_token(t))
    return bool(toks) and g >= 1 and 3 * g >= len(toks)


def garbled_files(recs):
    """{src_file: (garbled columns, columns)} for files whose non-estimate
    bidder columns are garbled two times in three or more (2+ columns)."""
    cols = defaultdict(set)
    for r in recs:
        b = r.get("bidder_raw")
        # judged over the columns main() would keep as bids: not an estimate,
        # a computed or derived column, or a placeholder (the Custer Road tab's
        # fifth column is its 'AVERAGES', which made 3 of 5 instead of 3 of 4)
        if (b and not r.get("is_engineer_estimate") and not r.get("computed_by_value")
                and not (COMPUTED_COL_RE.match(b) or DERIVED_COL_RE.match(b)
                         or PLACEHOLDER_RE.match(b))):
            cols[r["src_file"]].add(b)
    out = {}
    for f, names in cols.items():
        g = sum(1 for n in names if garbled_name(n))
        if len(names) >= 2 and 3 * g >= 2 * len(names):
            out[f] = (g, len(names))
    return out


def identical_file_groups(files, path_of):
    """Lists of two or more of `files` whose bytes are identical (md5)."""
    import hashlib
    by_hash = defaultdict(list)
    for f in sorted(files):
        try:
            with open(path_of[f], "rb") as fh:
                by_hash[hashlib.md5(fh.read()).hexdigest()].append(f)
        except (OSError, KeyError):
            continue
    return [g for g in by_hash.values() if len(g) >= 2]


# ---- an estimate column reprinted beside a later page's bidders ------------
# A tab too wide for one page prints its last bidders on a second page and
# repeats the engineer's estimate beside them.  main()'s sheet dedup compares
# (bidder, unit, quantity, price), so a reprint under the same caption goes;
# Cedar Hill's Parkerville EST Overflow page 2 overprints 'Roadway Solutions,
# Inc.' (no bid) onto its 'Engineer's Estimate' caption, reads "Engineer's
# EstimRaotaed way", and its 24 estimate rows stayed as a second estimate -- a
# letting of their own with no bidder.  A sheet of nothing but estimate rows
# whose rows (description, unit, quantity, unit price) the estimate column of
# another sheet of the same file -- one with bidders -- already holds is that
# column reprinted, whatever its caption reads.
def reprinted_estimate_sheets(by_sheet):
    """{sheet key: key of the sheet whose estimate column it repeats}."""
    def esig(rows):
        return {(norm_desc(r.get("description") or ""), r.get("unit") or "",
                 None if r.get("quantity") is None else round(float(r["quantity"]), 4),
                 round(float(r["unit_price"]), 2))
                for r in rows if r.get("is_engineer_estimate") and r.get("unit_price") is not None}
    est = {k: esig(v) for k, v in by_sheet.items()}
    out = {}
    for k in sorted(by_sheet):
        if len(est[k]) < 3 or not all(r.get("is_engineer_estimate") for r in by_sheet[k]):
            continue
        for k2 in sorted(by_sheet):
            if (k2 != k and k2[0] == k[0] and est[k] <= est[k2]
                    and any(not r.get("is_engineer_estimate") for r in by_sheet[k2])):
                out[k] = k2
                break
    return out



def main():
    stats = {"cells_blank_price": 0, "sheets_no_header": []}
    all_recs, all_audit, file_dates, summary_totals = [], [], {}, []
    doc_facts = {}            # per file: what the document itself holds (document_facts)

    # Not bid tabulations, so not this script's job -- published average-price
    # reports, item-code dictionaries and bid schedules have their own parsers.
    # Left in, they burn minutes of PDF work and emit meaningless "bids".
    not_a_bidtab = re.compile(
        r"average_bid_price|bid_item_descriptions|bid_schedule|average_cost_manual|"
        r"wage_determination|permtracker|pw_disclosure", re.I)

    # data/            -> our own projects        (source_set "internal")
    # data/external/<owner>/ -> everyone else's    (source_set "external",
    #                           or "public_test" for the locked public test set)
    inputs = []
    for f in sorted(os.listdir(DATA)):
        if f.lower().endswith((".xlsx", ".pdf")) and not f.startswith("~$"):
            inputs.append((f, os.path.join(DATA, f), input_source_set(f), "internal"))
    # Walk the tree, not just one level: some owners nest a second folder
    # (external/legistar/mckinney/...), and a one-level scan silently skipped
    # every file in them.
    # Folders that are deliberately NOT part of the active set:
    #  _pre2020/  quarantined 2019-and-earlier bids -- the user's scope is 2020+,
    #             and pre-COVID prices sit on a different cost regime. Not
    #             deleted; the long history is still used for the time index and
    #             the specialty-item trend, just not for the price level.
    #  dol/       H-1B/PERM wage cases, not construction prices.
    #  txdot*     TxDOT's lettings, collected until December 2026: cities only here.
    EXCLUDE_DIRS = re.compile(
        r"(^|/)(_pre2020|dol|txdot|txdot_archive|other_tx_reference|nrcs_ewp|"
        # Hill County EWP: five 2017 flood-dam abstracts collected after the
        # pre-2020 quarantine ran, so they sit outside _pre2020 but are the same
        # vintage. They currently parse to nothing, which hid the problem --
        # fixing their header vocabulary would have quietly pulled 2017 prices
        # into the 2020+ reference.
        r"hill_county_ewp)(/|$)")

    ext_root = os.path.join(DATA, "external")
    if os.path.isdir(ext_root):
        for dirpath, _dirs, fnames in os.walk(ext_root):
            rel_dir = os.path.relpath(dirpath, DATA).replace("\\", "/")
            if rel_dir == "external":
                continue
            if EXCLUDE_DIRS.search(rel_dir):
                stats.setdefault("skipped_dirs", set()).add(rel_dir)
                continue
            owner = rel_dir.split("/")[1] if "/" in rel_dir else ""
            for f in sorted(fnames):
                if not f.lower().endswith((".xlsx", ".pdf")) or f.startswith("~$"):
                    continue
                rel = "%s/%s" % (rel_dir, f)
                if not_a_bidtab.search(f):
                    stats.setdefault("skipped_not_bidtab", []).append(rel)
                    continue
                inputs.append((rel, os.path.join(dirpath, f), input_source_set(rel), owner))

    files = [i[0] for i in inputs]
    workers = _worker_count()
    print("  (%d input files, %d parallel processes)" % (len(inputs), workers), flush=True)
    if workers > 1:
        from concurrent.futures import ProcessPoolExecutor
        import concurrent.futures.process as _cfp
        # Before building the pool, concurrent.futures probes
        # os.sysconf("SC_SEM_NSEMS_MAX").  Claude Code's Bash sandbox on the Mac
        # denies that call (PermissionError) although the semaphores themselves
        # work (measured 2026-11-19), so the probe alone would stop the parse.
        # Skip the probe only when it is the probe that is refused.
        try:
            os.sysconf("SC_SEM_NSEMS_MAX")
        except PermissionError:
            _cfp._check_system_limits = lambda: None
        except (AttributeError, ValueError, OSError):
            pass
        # Worker recycling can DEADLOCK: on 2026-11-19 06:11 a full re-parse
        # with 2 workers and max_tasks_per_child=20 wrote exactly 40 cache
        # entries (2 x 20), both workers exited to be replaced, no replacement
        # came up, and the parent waited an hour with no error.  So recycling
        # is off unless BIDTAB_TASKS_PER_CHILD asks for it (0 or unset = off).
        tpc = os.environ.get("BIDTAB_TASKS_PER_CHILD", "")
        tpc = int(tpc) if tpc.isdigit() and int(tpc) > 0 else None
        try:
            ex = (ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=tpc)
                  if tpc else ProcessPoolExecutor(max_workers=workers))
        except TypeError:          # max_tasks_per_child needs 3.11+
            ex = ProcessPoolExecutor(max_workers=workers)
        # NOTE: iterate the map generator, do not list() it. map keeps input
        # order so the log stays deterministic, but materialising it first means
        # nothing prints until every file is done -- which makes a healthy long
        # run indistinguishable from a hung one.
        results = ex.map(_parse_one_file, inputs, chunksize=1)
    else:
        ex = None
        results = (_parse_one_file(j) for j in inputs)

    done = 0
    for res in results:
        done += 1
        f = res["f"]
        _merge_stats(stats, res.get("stats"))
        if res.get("error"):
            print("  !! FAILED %s: %s" % (f, res["error"]), file=sys.stderr)
            continue
        recs, audit, st = res["recs"], res["audit"], res["summary"]
        bd, src = res["bd"], res["src"]
        file_dates[f] = {"bid_date": bd, "source": src,
                         "all_dates_seen": res["every"]}
        summary_totals.extend(st)
        all_recs.extend(recs)
        all_audit.extend(audit)
        if res.get("doc") is not None:
            doc_facts[f] = res["doc"]
        print("  %-58s %5d rows  %-8s %s bid_date=%s"
              % (f[-58:], len(recs), res["source_set"],
                 ("tot=%d" % len(st)) if st else "      ", bd or "** MISSING **"))
        if done % 100 == 0:
            print("  ---- %d/%d files, %d rows so far ----"
                  % (done, len(inputs), len(all_recs)), flush=True)

    if ex is not None:
        ex.shutdown(wait=True)

    # ---- site-level only tab (no line items) -----------------------------
    # Exact names only, rows collected per file (site_level_inputs).
    site_rows = []
    for f in site_level_inputs(files):
        got = parse_site_totals_tab(os.path.join(DATA, f))
        site_rows.extend(got)
        print("  %-62s %5d site-total rows (no line items in file)" % (f[:62], len(got)))
    site_rows_n = len(site_rows)

    # ---- item numbers printed into the description (round 5) -------------
    # Before every pass that reads a description (aggregate rows, families,
    # sizes): see strip_leading_item_numbers.
    n_lead = strip_leading_item_numbers(all_recs, stats)
    # ---- a description that is only a code (round 7) ----------------------
    # The words from the item cell or from the same item printed in full
    # elsewhere in the file (recover_code_only_descriptions); what stays a
    # code loses its unit below (unit_note 'desc_code_only').
    n_ci, n_cs = recover_code_only_descriptions(all_recs, stats)
    if n_ci or n_cs:
        print("  code-only descriptions recovered: %d row(s) from the item cell, %d from the "
              "same item elsewhere in the file" % (n_ci, n_cs))
    if n_lead:
        print("  item numbers printed into the description: %d row(s), %d item(s) "
              "moved to item_no" % (n_lead, stats["item_number_in_description"]["items"]))

    # ---- computed columns, found by their VALUES -------------------------
    # COMPUTED_COL_RE (in the cleaning pass) reads the header; this reads the
    # numbers -- see find_computed_columns.  It runs HERE, before the glued-
    # quantity pass and before any drop: that pass fills `quantity` on some
    # cells of a grid row and not others, which would split the row this test
    # rebuilds, and an unnamed bidder column is still one the tab averaged.
    computed_found = find_computed_columns(all_recs)
    stats["computed_columns_by_value"] = computed_found
    if computed_found:
        n_hdr = sum(1 for c in computed_found if c["header_says_computed"])
        print("  computed columns by value: %d column(s), %d row(s); %d also "
              "labelled so, %d found ONLY by value"
              % (len(computed_found), sum(c["rows"] for c in computed_found),
                 n_hdr, len(computed_found) - n_hdr))
        for c in computed_found:
            if not c["header_says_computed"]:
                # The label stored as this column's name does not say
                # "computed", so the labels of this table are not where the
                # parser thinks they are -- worth a look at the other columns.
                print("    !! %s :: %s  %r is %s"
                      % (c["src_file"], c["src_sheet"], c["column"],
                         c["evidence"]))

    # ---- the quantity that leaked into the unit cell ---------------------
    # 631 rows carry a unit cell like '1hour', '2Each', '1000HR': the quantity
    # column was never separated from the unit, so `quantity` is empty on 595 of
    # them.  An empty quantity is quietly expensive -- the row cannot enter any
    # quantity-dependent analysis, and `extended_calc` is None so the
    # arithmetic audit cannot see it either.
    #
    # The number is right there in the cell, but it is NOT always a quantity.
    # In a materials catalogue the same shape is a PART number:
    #     unit_raw='40080LF'  quantity=10  '3/4" X CLOSE MNPT BRASS NIPPLE'
    # so 40080 is a brass-nipple part code, and taking it for a quantity would
    # be wrong by four orders of magnitude.
    #
    # So the row has to PROVE it: recover the number only when the row's own
    # arithmetic confirms it, number x unit_price == extended_reported.  That is
    # a verification, not a heuristic, and it is the same identity the rest of
    # this file is audited with.  Measured: 534 of the 595 prove out, 1
    # contradicts, 60 have no extended column to check against and are left
    # empty -- refused rather than guessed.  Rows that already have a quantity
    # are never touched, which is what keeps the part numbers out.
    GLUED_UNIT_RE = re.compile(r"^([\d,]+)\s*([A-Za-z]{1,6})\.?$")
    qrec = Counter()
    for r in all_recs:
        if r.get("quantity") is not None:
            continue
        m = GLUED_UNIT_RE.match((r.get("unit_raw") or "").strip())
        if not m:
            continue
        try:
            n = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        up, ext = r.get("unit_price"), r.get("extended_reported")
        if up is None or ext is None or n <= 0:
            qrec["no_extended_to_verify"] += 1
            continue
        if abs(n * up - ext) / max(abs(ext), 1.0) <= 0.005:
            r["quantity"] = n
            r["qty_source"] = "glued_unit_verified"
            qrec["recovered"] += 1
        else:
            qrec["contradicted"] += 1
    if qrec:
        print("  quantity glued to the unit cell: %d recovered by arithmetic, "
              "%d contradicted, %d unverifiable (left empty)"
              % (qrec["recovered"], qrec["contradicted"],
                 qrec["no_extended_to_verify"]))
        stats["glued_quantity"] = dict(qrec)

    # ---- the quantity printed rounded ------------------------------------
    # Before ext_mismatch is computed, and over every column of the row (the
    # estimate's and an unnamed one's too): a row recovers only when ALL its
    # priced columns extend on the same unrounded quantity -- see
    # recover_display_rounded_quantities.
    dr_rows, dr_recs = recover_display_rounded_quantities(all_recs, stats)
    if dr_rows:
        print("  quantity printed rounded: %d grid row(s), %d row(s) recovered "
              "by arithmetic" % (dr_rows, dr_recs))
    # ---- the quantity never read: extension / price, agreed by 2+ columns --
    ie_rows, ie_recs = recover_quantity_from_extensions(all_recs, stats)
    if ie_rows:
        print("  quantity not read: %d grid row(s), %d row(s) given extension / "
              "unit price, agreed by every priced column" % (ie_rows, ie_recs))
    # ---- (round 11) the quantity glued to the number printed after it --------------------------------
    gq_rows, gq_recs = recover_glued_quantity_prefix(all_recs, stats)
    if gq_rows:
        print("  quantity glued to the next number: %d grid row(s), %d row(s) given back the quantity every "
              "priced column extends on" % (gq_rows, gq_recs))
    # ---- the item number and quantity read into the END of the description (round 8) --
    # After the quantity passes above: the row's own quantity is what proves the trailing
    # pair (strip_trailing_item_quantity).
    n_trail = strip_trailing_item_quantity(all_recs, stats)
    if n_trail:
        print("  item number and quantity at the end of the description: %d row(s)" % n_trail)
    # ---- (round 11) the unit (and quantity) read into the end of the description --------------------
    # After the quantity passes (the row's own quantity proves the number beside the unit) and before the
    # cleaning passes, which judge every unit the same way (units_at_end_of_description).
    n_tailu = units_at_end_of_description(all_recs, stats)
    if n_tailu:
        print("  unit read into the end of the description: %d row(s) given their printed unit (%d quantities)"
              % (n_tailu, stats["unit_in_description"]["quantities"]))

    # ---- cleaning passes -------------------------------------------------
    drops = Counter()
    no_bidder_by_sheet = Counter()
    # A bidder "name" that is a dollar amount or a bare number means the
    # table's columns are misaligned.  2026-11-19 regression diagnosis:
    # Richardson Custer Road read '$ 5,027_00' as a firm and a ground box at
    # $307k-340k, which priced a Carrollton street-light foundation at
    # $164,182/EA (ratio 9.6).  Measured on the rebuilt line_items: 6 such
    # names, 308 rows, 4 files (Custer Road, Richardson 69-25 '0 0', Frisco
    # 2510-010 two bid totals as names, Frisco 2502-052 '539').  The WHOLE
    # sheet goes, not just those rows: its other columns were mapped by the
    # same broken header, and a letting scored against a wrong total is worse
    # than a missing one.  Runs on cache hits, so no PARSER_VERSION bump.
    money_name_re = re.compile(r"^\s*\$\s*\d|^\s*\d[\d,._ ]*\s*$")
    bad_sheets = {(r["src_file"], r["src_sheet"]) for r in all_recs
                  if r["bidder_raw"] and money_name_re.search(r["bidder_raw"])}
    if bad_sheets:
        print("  %d sheet(s) dropped whole: a bidder name is a dollar amount or "
              "a number (misaligned columns): %s"
              % (len(bad_sheets), "; ".join(sorted("%s::%s" % k
                                                   for k in bad_sheets))[:600]))
    # A file whose bidder names are mostly noise goes whole (garbled_files).
    bad_files = garbled_files(all_recs)
    for f, (g, n) in sorted(bad_files.items()):
        print("  file dropped whole: %d of %d bidder names garbled (bad text layer): %s"
              % (g, n, f))
    stats["files_dropped_garbled_names"] = sorted(bad_files)
    kept = []
    for r in all_recs:
        if r["src_file"] in bad_files:
            drops["file_with_garbled_bidder_names"] += 1
            continue
        if (r["src_file"], r["src_sheet"]) in bad_sheets:
            drops["sheet_with_money_named_bidder"] += 1
            continue
        if not r["bidder_raw"]:
            drops["no_bidder_name"] += 1
            no_bidder_by_sheet[r["src_file"] + "::" + r["src_sheet"]] += 1
            continue
        if PLACEHOLDER_RE.match(r["bidder_raw"]):
            drops["placeholder_bidder"] += 1
            continue
        if COMPUTED_COL_RE.match(r["bidder_raw"]):
            drops["computed_column_not_a_bidder"] += 1
            continue
        if DERIVED_COL_RE.match(r["bidder_raw"]):
            drops["derived_column_not_a_bidder"] += 1
            continue
        # Checked AFTER the header test, so this counter holds only the
        # columns the header missed.  Measured: 16 rows, E. Bethel Bridge.
        if r.get("computed_by_value"):
            drops["computed_column_by_value"] += 1
            continue
        if r["unit_price"] is None or r["unit_price"] <= 0:
            drops["nonpositive_price"] += 1
            continue
        if re.match(r"^(subtotal|total|base bid|bid total|grand)", r["description"], re.I):
            drops["aggregate_row"] += 1
            continue
        kept.append(r)

    # ---- the item class, the size and the material of every line ----------
    # Once, here: no later pass changes a description, and the unit rules
    # below are the first to read them.
    add_classes(kept)

    for r in kept:
        # Row-level version of the unit gate: a unit that is a number means this
        # row's columns are offset, and the arithmetic check cannot see it
        # because the quantity landed somewhere else.
        u, raw = (r.get("unit") or ""), (r.get("unit_raw") or "")
        if raw and u not in KNOWN_UNITS and unit_from_description(raw, r.get("description")):
            u = r["unit"] = unit_from_description(raw, r.get("description"))
        r["unit_suspect"] = "Y" if (NUMERIC_UNIT_RE.match(raw.strip())
                                    or (raw and u not in KNOWN_UNITS)) else ""
        # "ocr" rows come from parse_ocr_sidecars with their engine and check
        r.setdefault("text_source", "text_layer")
        q, up, ext = r["quantity"], r["unit_price"], r["extended_reported"]
        r["extended_calc"] = (q * up) if (q is not None) else None
        r["ext_mismatch"] = ""
        if r["extended_calc"] is not None and ext is not None:
            if abs(r["extended_calc"] - ext) / max(abs(ext), 1.0) > 0.005:
                r["ext_mismatch"] = "Y"
        # A LUMP SUM is one unit.  A row that says LS and has a quantity above
        # one is either priced PER UNIT (quantity x price = extension: the unit
        # is wrong -- Mansfield 22-4735's 12" HDPE pipe bursting prints 'LS',
        # 1,596 and $110, which is $175,560 of LF pipe, and priced as 1,596
        # lump sums it came to about $216M downstream) or its quantity cell
        # holds something else (then the extension already disagrees and the
        # row is flagged ext_mismatch).  Measured on the 2026-11-19 corpus:
        # 125 LS rows with q > 1 extend per unit, 6 have no extension to check.
        # They keep the printed unit_raw but lose the unit LS (unit_note says
        # why), so no price is filed or multiplied as a lump sum.  They are NOT
        # unit_suspect: marking them so (2026-11-19.20) took real money out of
        # the letting totals -- Mansfield 22-4735's low bid lost $175,560
        # (12.8%), Richardson 35-25 its $160,000 allowance, and six lettings
        # stopped matching their printed totals (reports/
        # parser_fixes_independent_check.md).  Without a unit the row stays in
        # the totals and out of every unit-price table (build_master groups on
        # unit; estimate_low_bid refuses a line with no unit).
        # A lump sum whose description states its quantity, "(28,731 CY)":
        # that quantity and unit, the money unchanged (round 5).
        if apply_ls_quantity_in_description(r):
            stats["ls_quantity_in_description"] = stats.get("ls_quantity_in_description", 0) + 1
        if clear_lump_sum_with_quantity(r):
            stats["lump_sum_unit_cleared"] = stats.get("lump_sum_unit_cleared", 0) + 1
        # A unit cell that repeats the quantity (unit_cell_repeats_quantity):
        # the money stays in the totals, the unit is unknown.
        if r["unit_suspect"] == "Y" and unit_cell_repeats_quantity(r):
            r["unit_suspect"] = ""
            r["unit"] = ""
            r["unit_note"] = "unit_cell_repeats_quantity"
            stats["unit_cell_repeats_quantity"] = stats.get("unit_cell_repeats_quantity", 0) + 1
        # EA by the hundred on a pipe or grout-abandonment line (round 5).
        # Main session 2026-11-20: the money stays in the totals and only the
        # unit is cleared, like clear_lump_sum_with_quantity and
        # unit_cell_repeats_quantity above -- marking the row unit_suspect took
        # $9k-$58k out of four lettings' totals and gated Mesquite 25-7561,
        # the failure mode the .20 verification warned about.
        if r["unit_suspect"] != "Y" and ea_quantity_suspect(r):
            r["unit"] = ""
            r["unit_note"] = "ea_quantity_suspect"
            stats["ea_quantity_suspect"] = stats.get("ea_quantity_suspect", 0) + 1
        # A description that is still only a code (round 7, desc_is_code_only):
        # the money stays in the totals, the unit goes, so no cell trains on
        # the line and no catch-all cell prices it.
        if r["unit_suspect"] != "Y" and desc_is_code_only(r.get("description")):
            if r.get("unit"):
                r["unit"] = ""
                r["unit_note"] = "desc_code_only"
                stats["desc_code_only"] = stats.get("desc_code_only", 0) + 1
            elif not r.get("unit_note"):
                r["unit_note"] = "desc_code_only"
                stats["desc_code_only"] = stats.get("desc_code_only", 0) + 1
    # A lump sum printed with a measure unit (round 6, measure_qty1_lump_sums):
    # unit LS, quantity 1 and money unchanged.
    lump = measure_qty1_lump_sums([r for r in kept if r.get("unit_suspect") != "Y"])
    for r in kept:
        if r.get("unit_suspect") != "Y" and (r.get("unit") or "") in MEASURE_QTY1_UNITS \
                and _measure_item_key(r) in lump:
            r["unit"] = "LS"
            r["unit_note"] = "measure_qty1_lump_sum"
            stats["measure_qty1_lump_sum"] = stats.get("measure_qty1_lump_sum", 0) + 1
    # The width of an LF sidewalk / trail as its size, in FEET (round 7,
    # lf_width_size); after every unit rule, because it depends on the unit.
    for r in kept:
        if (r.get("unit") or "") == "LF" and r.get("item_family") in WIDTH_LF_FAMILIES:
            w = lf_width_size(r)
            if w != r.get("size_in"):
                r["size_in"] = w
                stats["lf_width_size"] = stats.get("lf_width_size", 0) + 1
    # (round 9, .30) A thickness is no size on a piece priced EACH or as a lump: "Constr. 4'x4' 4"
    # Thick Reinf. Conc. Pad @ SSMH" (EA, bids $1,000) took size 4 in, and F1 scaled the nearest sized
    # concrete_misc EA cell to $16,887.  Per SY / SF / CY the thickness IS the size and stays.
    for r in kept:
        if (r.get("unit") or "") in ("EA", "LS") and r.get("size_in") is not None \
                and r.get("item_family") not in ("box_culvert",) and size_is_thickness(r.get("desc_norm")):
            r["size_in"] = None
            stats["ea_thickness_size"] = stats.get("ea_thickness_size", 0) + 1

    # ---- a numbered group line that is its sub-lines' subtotal -------------
    # After the cleaning passes, so a sub-line that is itself a total caption
    # ('1.1 Total Material Cost ...', '1.2 Total Labor Cost ...' under Collin
    # County 2024-282's '1 Project Bid Line Total', dropped as aggregate rows)
    # never makes its line a subtotal.
    n0 = len(kept)
    kept = subtotal_parent_lines(kept, stats)
    if len(kept) != n0:
        drops["group_line_subtotal_of_its_sublines"] += n0 - len(kept)
        print("  group lines that are the subtotal of their N.k lines: %d dropped, %d "
              "sub-lines given their alternate" % (n0 - len(kept),
                                                  stats.get("group_alternate_lines", 0)))

    # ---- a reading whose arithmetic fails almost everywhere ---------------
    # A row that fails quantity x price = extension is already ext_mismatch
    # and never reaches the panel; the rows of the SAME reading that print no
    # extension cannot be checked at all, and they came out of the same broken
    # text.  Balch Springs Elam Rd's text layer is two tabs overprinted: every
    # one of its 68 checkable rows fails, and its 58 uncheckable ones (codes
    # read as quantities, $1,500 'PREPARING ROW') were filed as prices.  So in
    # a file with ten or more checkable rows of which 90% or more fail, the
    # uncheckable rows go too.  (2026-11-19 corpus: 11 files; outside Balch
    # Springs they hold 8 uncheckable rows.)
    failed_reading = failed_arithmetic_files(kept)
    if failed_reading:
        before = len(kept)
        kept = [r for r in kept if r["src_file"] not in failed_reading
                or (r.get("extended_calc") is not None and r.get("extended_reported") is not None)]
        drops["uncheckable_row_in_failed_reading"] += before - len(kept)
        stats["files_with_failed_arithmetic"] = sorted(failed_reading)
        print("  %d file(s) whose checkable rows nearly all fail arithmetic: %d "
              "uncheckable row(s) dropped" % (len(failed_reading), before - len(kept)))

    # ---- duplicate SHEETS, not duplicate rows ----------------------------
    # Several workbooks republish the same tab (Waxahachie "Internal Bid Tab",
    # the 2700/8700 fund splits). Row-level dedup is wrong here: the same
    # contractor legitimately bids the same item at the same price on different
    # streets within one tab. So compare whole sheets and drop the redundant one.
    by_sheet = {}
    for r in kept:
        by_sheet.setdefault((r["src_file"], r["src_sheet"]), []).append(r)

    # The signature and the preference order both come from dedup.py, which
    # is also what build_master.py applies to the panel.  They used to be
    # defined here and nowhere else; having ONE definition is the point, because
    # the failure this pass exists to fix was two code paths disagreeing about
    # what counts as the same row.  dedup.sig_of additionally canonicalises
    # numbers, so a missing quantity no longer fails to match its own copy.
    sig_of = dedup.sig_of

    def sheet_pref(key):
        return dedup.sheet_pref(key, by_sheet[key])

    sigs = {k: set(sig_of(x) for x in v) for k, v in by_sheet.items()}
    dropped_sheets, sheet_overlaps = {}, []
    keys = sorted(by_sheet)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = keys[i], keys[j]
            if a[0] != b[0] or a in dropped_sheets or b in dropped_sheets:
                continue
            sa, sb = sigs[a], sigs[b]
            if not sa or not sb:
                continue
            inter = len(sa & sb)
            cover = inter / min(len(sa), len(sb))
            if cover >= 0.9:
                winner, loser = (a, b) if sheet_pref(a) >= sheet_pref(b) else (b, a)
                dropped_sheets[loser] = {
                    "kept_instead": winner[1], "overlap": round(cover, 3),
                    "rows_dropped": len(by_sheet[loser])}
                sheet_overlaps.append({"file": a[0], "sheet_a": a[1], "sheet_b": b[1],
                                       "overlap": round(cover, 3),
                                       "dropped": loser[1], "kept": winner[1]})
    # ... and an estimate column reprinted on a later page under a caption
    # the text layer garbled (reprinted_estimate_sheets)
    for loser, winner in reprinted_estimate_sheets(
            {k: v for k, v in by_sheet.items() if k not in dropped_sheets}).items():
        dropped_sheets[loser] = {"kept_instead": winner[1], "overlap": 1.0,
                                 "basis": "reprinted_estimate",
                                 "rows_dropped": len(by_sheet[loser])}
        sheet_overlaps.append({"file": loser[0], "sheet_a": loser[1], "sheet_b": winner[1],
                               "overlap": 1.0, "basis": "reprinted_estimate",
                               "dropped": loser[1], "kept": winner[1]})

    # ---- the same tab published under two FILE names ---------------------
    # The loop above opens with `if a[0] != b[0]: continue`, so by construction
    # it only ever compared sheets WITHIN one file and cross-file duplicates
    # were invisible.  Confirmed instance in the ACTIVE set (not _pre2020):
    # farmersbranch 2025-04-24 and 2025-06-18 are MD5-identical, 1,351 rows
    # each, both fully ingested -- one $3.2M project counted twice.
    #
    # Double-counting does not just inflate the sample.  The worse effect is
    # that it ARTIFICIALLY NARROWS the distribution: duplicating a letting's
    # bids leaves the median where it was but tightens the IQR, so an item
    # reads as having a stable price when the stability is just the same bids
    # counted again.
    #
    # CAUTION on the threshold: a RE-BID of the same project, or a revised tab
    # that changed only a few items, is a legitimate independent observation and
    # must NOT be deleted as a duplicate.  The signature deliberately ignores the
    # description, which makes it possible for two sections of one project, or a
    # revision, to look identical.  A byte-level census of the active corpus
    # found 23 duplicate groups / 31 redundant copies (2.6% of 1,192 PDFs), all
    # traceable to collectors de-duplicating by URL rather than by content.  If
    # this pass flags materially more than that, the excess is content-SIMILAR
    # rather than content-IDENTICAL: tighten the threshold or put the description
    # back into the signature, do not drop the rows.  Live corpus: 2 file pairs,
    # 9 sheets, 1,034 rows -- well under the census, so the rule is not reaching.
    #
    # The implementation moved to dedup.py, which build_master.py also calls.
    # The version that lived here measured each pair's overlap with the COUNTER
    # built by the inverted index, and that counter was capped at 8 sheets per
    # signature for efficiency.  The cap was meant to bound candidate
    # GENERATION; using its output as the MEASUREMENT meant every generic
    # signature a duplicate pair happened to share pushed that pair's coverage
    # down.  Seven byte-identical farmersbranch sheets scored 0.786-0.899 that
    # way and six of them survived the 0.90 threshold -- 819 rows of one $3.2M
    # letting counted twice.  See dedup.py for the measured figures.
    #
    # Only sheets that SURVIVED the within-file pass are offered here.  A sheet
    # already dropped as a within-file duplicate could otherwise be picked as
    # the winner of a cross-file pair and take its rival down with it, leaving
    # neither copy of that letting in the output.
    sigs_live = {k: s for k, s in sigs.items() if k not in dropped_sheets}
    x_dropped, x_overlaps = dedup.find_duplicate_sheets(
        sigs_live,
        {k: set(sg[1:] for sg in s) for k, s in sigs_live.items()},
        lambda k: by_sheet[k],
        lambda k: (by_sheet[k][0].get("owner") or "") if by_sheet.get(k) else "",
        cross_file_only=True)
    dropped_sheets.update(x_dropped)
    for o in x_overlaps:
        sheet_overlaps.append({"file": o["file_a"] + " | " + o["file_b"],
                               "sheet_a": o["sheet_a"], "sheet_b": o["sheet_b"],
                               "overlap": o["overlap"],
                               "overlap_bidderfree": o["overlap_bidderfree"],
                               "basis": o["basis"],
                               "dropped": o["dropped"], "kept": o["kept"]})

    # ---- the same FILE twice, byte for byte -------------------------------
    # Content comparison works sheet by sheet and can leave a sheet of a copy
    # behind (see dedup's leftover pass); a file whose bytes equal another's
    # is the same document, whatever its sheets look like.  The copy with the
    # most surviving rows stays (ties: dedup's sheet preference, then the
    # path); every surviving sheet of the others goes.  On the 2026-11-19
    # corpus, 19 byte-identical groups exist and content dedup already left
    # rows in only one member of each -- this is the guarantee, not a repair.
    live_rows = Counter(k[0] for k, v in by_sheet.items() if k not in dropped_sheets
                        for _ in v)
    path_of = {rel: p for rel, p, _s, _o in inputs}
    for files_same in identical_file_groups(
            [f for f in live_rows if f in path_of], path_of):
        keep = max(files_same, key=lambda f: (
            live_rows[f],
            max((sheet_pref(k) for k in by_sheet if k[0] == f and k not in dropped_sheets),
                default=()),
            [-ord(ch) for ch in f]))
        for k in sorted(by_sheet):
            if k[0] in files_same and k[0] != keep and k not in dropped_sheets:
                dropped_sheets[k] = {"kept_instead": keep + "::*", "overlap": 1.0,
                                     "basis": "identical_file",
                                     "rows_dropped": len(by_sheet[k]), "cross_file": True}
                sheet_overlaps.append({"file": k[0] + " | " + keep, "sheet_a": k[1],
                                       "sheet_b": "*", "overlap": 1.0,
                                       "basis": "identical_file",
                                       "dropped": k[0] + "::" + k[1], "kept": keep + "::*"})

    deduped = [r for r in kept
               if (r["src_file"], r["src_sheet"]) not in dropped_sheets]
    dup_by_sheet = {k[0] + "::" + k[1]: v for k, v in dropped_sheets.items()}

    # ---- base vs alternate -----------------------------------------------
    # Section labels are the owner's wording, not a schema: Rowlett writes
    # "BASE BID", another owner names the section after the site.  Normalise to a role so
    # downstream work can compare like with like (a project total means the base
    # scope; alternates are priced but may not be awarded).
    # Role is decided by what the section IS, not by which section happens to be
    # the biggest.  The previous rule took the largest non-alternate section per
    # file as base and demoted the rest to "other" -- and five downstream filters
    # drop section_role != "base" outright (build_master, build_vocabulary,
    # build_project_metadata, opcc_analysis, qc_report).  A bid tab with several
    # funding sections therefore lost all but its biggest: 1,273 of arlington's
    # 7,465 rows (17.1%), 32 of 55 files having more than one non-alternate
    # section. Every one of the 3,332 "other" rows in the library was checked and
    # all were legitimate base scope (SITE WORK, HARDSCAPE, WATER IMPROVEMENTS,
    # SECTION IV PAVEMENT MARKING, PAVING IMPROVEMENTS); not one was a real
    # alternate. The loss was also directionally biased: in paving-heavy files
    # it removed DRAINAGE / WATER / SANITARY SEWER / STREETLIGHTS & FIBER /
    # TREES & LANDSCAPING, suppressing exactly those item_family samples while
    # leaving paving intact.
    #
    # So: an alternate is recognised explicitly, a short list of non-scope
    # sections is recognised explicitly, and everything else is base.
    ALT_SEC_RE = re.compile(r"\balt", re.I)
    NONBASE_SEC_RE = re.compile(
        r"\bdeduct|contingenc|\bextra\s+work\b|owner.?s?\s+reserve|\bforce\s+account",
        re.I)
    for r in deduped:
        s = r["bid_section"] or ""
        if ALT_SEC_RE.search(s):
            r["section_role"] = "alternate"
        elif NONBASE_SEC_RE.search(s) or TIME_BID_SEC_RE.search(s):
            r["section_role"] = "other"
        else:
            r["section_role"] = "base"
    # ... unless the document's own base total includes the section (see
    # nonbase_sections_in_printed_base)
    in_base = nonbase_sections_in_printed_base(deduped, doc_facts)
    for r in deduped:
        if r["section_role"] == "other" and (r["src_file"], r["bid_section"]) in in_base:
            r["section_role"] = "base"
    stats["nonbase_sections_in_printed_base"] = sorted("%s::%s" % k for k in in_base)
    # ... and an item every bidder's printed total leaves out is not base
    # either (items_outside_printed_total)
    outside = items_outside_printed_total(deduped, doc_facts)
    for r in deduped:
        if (r["section_role"] == "base"
                and (r["src_file"], r.get("item_no") or "", r.get("desc_norm") or "") in outside):
            r["section_role"] = "other"
    stats["items_outside_printed_total"] = sorted("%s::%s" % k[:2] for k in outside)

    # ---- write -----------------------------------------------------------
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(REPORTS, exist_ok=True)

    cols = ["src_file", "source_set", "owner", "src_sheet", "bid_date", "bid_date_source",
            "bid_section", "section_role", "item_no",
            "description", "desc_norm", "item_family", "size_in", "material",
            "unit_raw", "unit", "quantity",
            # Empty for a quantity read from its own column; set when the
            # quantity had leaked into the unit cell and was recovered only
            # because the row's own arithmetic proved the number.  Carried so a
            # consumer can exclude recovered quantities if it wants to, instead
            # of having to trust them blind.
            "qty_source",
            "bidder_raw", "bidder",
            "is_engineer_estimate", "unit_price", "extended_reported",
            "extended_calc", "ext_mismatch", "unit_suspect",
            # why a printed unit was set aside ('lump_sum_with_quantity')
            "unit_note",
            # provenance of the text: "text_layer", or "ocr" for a scan read
            # from its OCR sidecar, with the engine and the check it passed
            # ("qty_x_price" or the weaker "unit_equals_total")
            "text_source", "ocr_engine", "ocr_check"]
    with open(os.path.join(OUT, "line_items.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(deduped)

    if summary_totals:
        keys = ["src_file", "owner", "project_title", "bid_date", "bidder_raw", "bidder",
                "is_engineer_estimate", "total_bid", "rank", "n_bidders", "low_bid"]
        with open(os.path.join(OUT, "project_totals.csv"), "w", newline="",
                  encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(summary_totals)

    # What each document holds, for award_identity's completeness gate: the
    # distinct item lines its text prints and its printed TOTAL amounts
    # (document_facts).  Always written, one row per file read.
    with open(os.path.join(OUT, "doc_facts.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["src_file", "doc_items", "printed_totals", "total_line_amounts",
                    "contract_hint"])
        for f in sorted(doc_facts):
            d = doc_facts[f]
            w.writerow([f, d["items"], " ".join("%.2f" % (c / 100.0) for c in d["totals"]),
                        " ".join("%.2f" % (c / 100.0) for c in d.get("total_lines", ())),
                        d.get("contract_hint", "")])

    # Always written, so a run that finds no site rows cannot leave an older
    # run's file behind looking current (it did: 50 rows from the PC's 09:10
    # run survived the Mac rebuild that read none).
    site_cols = ["src_file", "quantity_basis", "site", "bidder_raw", "bidder",
                 "is_engineer_estimate", "site_total"]
    with open(os.path.join(OUT, "site_totals.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=site_cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(site_rows)

    with open(os.path.join(OUT, "parse_audit.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["src_file", "src_sheet", "header_row", "n_price_cols", "n_rows", "bidders"])
        for a in all_audit:
            w.writerow([a["src_file"], a["src_sheet"], a["header_row"], a["n_price_cols"],
                        a["n_rows"], " || ".join(a["bidders"])])

    summary = {
        "files_seen": files,
        "file_dates": file_dates,
        "rows_raw": len(all_recs),
        "rows_after_drop": len(kept),
        "rows_final": len(deduped),
        "drops": dict(drops),
        "duplicate_sheets_dropped": dup_by_sheet,
        "sheet_overlap_detail": sheet_overlaps,
        "blank_price_cells": stats["cells_blank_price"],
        "aggregate_rows_skipped": stats.get("agg_rows_skipped", 0),
        "pdf_tables_with_inherited_header": stats.get("tables_with_inherited_header", 0),
        "two_row_headers_merged": stats.get("two_row_headers_merged", 0),
        "headerless_tables_inferred": stats.get("headerless_tables_inferred", 0),
        "bidder_names_inherited": stats.get("bidder_names_inherited", 0),
        "no_bidder_name_top_sheets": no_bidder_by_sheet.most_common(25),
        "summary_total_rows": len(summary_totals),
        "summary_total_files": len(set(r["src_file"] for r in summary_totals)),
        "sheets_no_header": stats["sheets_no_header"],
        "cache_hits": stats.get("cache_hits", 0),
        "cache_misses": stats.get("cache_misses", 0),
        "skipped_not_bidtab": stats.get("skipped_not_bidtab", []),
        "skipped_dirs": sorted(stats.get("skipped_dirs", set())),
        "parses_rejected_bad_units": stats.get("parses_rejected_bad_units", 0),
        "pdf_strategy": stats.get("pdf_strategy", {}),
        "coord_parser_errors": stats.get("coord_parser_errors", []),
        "site_level_rows": site_rows_n,
        # every column the value test called computed, header-named or not
        "computed_columns_by_value": stats.get("computed_columns_by_value", []),
        "display_rounded_quantity": stats.get("display_rounded_quantity", {}),
        # files named .pdf that are Office packages (sniff_office), and the
        # zero-row repairs of 2026-11-19 (see reports/zero_row_files.md)
        "office_files_by_content": sorted(stats.get("office_files_by_content", [])),
        "bidder_names_below_header": stats.get("bidder_names_below_header", 0),
        "bidder_names_above_table": stats.get("bidder_names_above_table", 0),
        "alternate_title_above_table": stats.get("alternate_title_above_table", 0),
        "inherited_header_refused": stats.get("inherited_header_refused", 0),
        "unit_qty_columns_swapped": stats.get("unit_qty_columns_swapped", 0),
        # the 2026-11-19 Mac-verification fixes (reports/parser_fix_verification.md)
        "pdf_strategy_by_printed_totals": stats.get("pdf_strategy_by_printed_totals", 0),
        "item_numbers_split_from_description":
            stats.get("item_numbers_split_from_description", 0),
        "files_dropped_garbled_names": stats.get("files_dropped_garbled_names", []),
        "lump_sum_unit_cleared": stats.get("lump_sum_unit_cleared", 0),
        # parser round 3 (reports/parser_round3.md)
        "subtotal_group_lines_dropped": stats.get("subtotal_group_lines_dropped", 0),
        "group_alternate_lines": stats.get("group_alternate_lines", 0),
        # the 2026-11-19 second round (reports/parser_fix_verification.md section 14)
        "quantity_from_extensions": stats.get("quantity_from_extensions", {}),
        "files_with_failed_arithmetic": stats.get("files_with_failed_arithmetic", []),
        "stacked_cells_spread": stats.get("stacked_cells_spread", 0),
        "site_level_files": site_level_inputs(files),
        # scans read from their OCR sidecars: per file, rows kept / dropped
        "ocr_sidecars": stats.get("ocr_sidecars", {}),
        "ocr_sidecar_errors": stats.get("ocr_sidecar_errors", []),
    }
    # ---- the duplicate decisions, as a TABLE and not only as JSON --------
    # They were only in parse_summary.json under `duplicate_sheets_dropped`,
    # while data/clean/duplicate_lettings.csv was written by build_master.py
    # alone -- so the three Mesquite pairs this stage dropped at source were
    # absent from the table, and a consumer joining against it kept reporting
    # them as "parsed but lost downstream".  That is the exact false signal the
    # table exists to prevent.  One table, both stages, with `stage` saying
    # which pass made the call.
    if sheet_overlaps:
        dcols = ["stage", "file", "sheet_a", "sheet_b", "overlap",
                 "overlap_bidderfree", "basis", "dropped", "kept"]
        with open(os.path.join(OUT, "duplicate_lettings.csv"), "w",
                  newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=dcols, extrasaction="ignore")
            w.writeheader()
            for o in sheet_overlaps:
                row = dict(o)
                row["stage"] = "etl"
                w.writerow(row)
        print("  -> data/clean/duplicate_lettings.csv  (%d sheet drop(s))"
              % len(sheet_overlaps))

    with open(os.path.join(OUT, "parse_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, ensure_ascii=False)

    print(json.dumps({k: v for k, v in summary.items() if k != "files_seen"},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
