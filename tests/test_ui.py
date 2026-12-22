"""Regression tests for the estimator UI on the production estimator.

    .venv/bin/python tests/test_ui.py            # everything
    .venv/bin/python tests/test_ui.py Safety     # one class
    .venv/bin/python web/run.py --test           # every test of this folder

stdlib unittest only. The data-backed tests read the live data/clean and
the programs and assert invariants (equality with the estimator's own output,
direction, refusal, provenance) rather than specific prices, so a data
rebuild changes the numbers without breaking the suite.

The UI prices ONLY through web/estimate_low_bid.py (web/engine_production.py).
How a line is matched with earlier bids, its price and the projects behind it
are tested in test_city.py; the estimator's own numbers in
tests/test_estimate.py. A test that needs a price is skipped where this
checkout has no library of same items.

Rules pinned here:
  * the OPCC / engineer's estimate is never an input (400);
  * no company (internal) or locked-test row reaches a price, a reference or
    the bidder history;
  * P50 / P70 / P80 are the estimator's own numbers, to the last bit;
  * nothing is silently priced: a line without a price and owner-set money
    are said out loud;
  * what a person enters in the worksheet never reaches an estimate.
"""

from __future__ import annotations

import ast
import csv
import io
import json
import math
import random
import re
import os
import shutil
import statistics
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from folders import ROOT, WEB     # noqa: E402 (puts web/, shared/ and data_intake/ on the path)
import app                        # noqa: E402
import engine_production as ep    # noqa: E402
import exporter                   # noqa: E402
import made_up_model              # noqa: E402
import upstream                   # noqa: E402
import city_bids                  # noqa: E402
from ingest import takeoff        # noqa: E402

E = upstream.estimator
ENG = app.ENGINE


def setUpModule():
    made_up_model.use(made_up_model.engine())     # no test asks DeepSeek


def library():
    """Skips a test that needs a price where no line can be priced: not
    every checkout has the library of same items."""
    if ENG.tab.same_item is None:
        raise unittest.SkipTest(ENG.tab.same_item_missing)


def has_cjk(x):
    """Whether a text of the app holds a Chinese, Japanese or Korean sign."""
    return re.search(r"[\u3000-\u9fff\uf900-\ufaff\uff00-\uffef]", x if isinstance(x, str)
                     else json.dumps(x, ensure_ascii=False)) is not None


def item(desc, unit, qty, n=None, **kw):
    d = {"row_id": "r%s" % (n or desc[:12]), "item_no": str(n or ""),
         "description": desc, "unit": unit, "quantity": qty}
    d.update(kw)
    return d


#: A small municipal creek job used throughout.
CREEK = [
    item("Mobilization", "LS", 1, 1),
    item("Unclassified Channel Excavation", "CY", 4200, 2),
    item("Grouted Rock Riprap, 18 inch", "SY", 2600, 3),
    item("Gabion Mattress, 12 inch", "SY", 880, 4),
    item("Block Sod, Bermuda", "SY", 9500, 5),
    item("8 inch PVC SDR-26 Sanitary Sewer Pipe", "LF", 1450, 6),
    item("Trench Safety System", "LF", 1450, 7),
]


def request(items, n=4, bid_date="2026-03-02", **kw):
    return dict({"n_bidders": n, "bid_date": bid_date, "owner": "",
                 "work_type": "erosion", "items": items}, **kw)


def read(items, bid_date="2026-03-02"):
    """The made-up model reads the lines, as the page has them read before
    an estimate."""
    library()
    matching = ENG.tab.same_item
    lines = [ENG.city._matched(it, bid_date, matching)[1] for it in items]
    while matching.step(matching.waiting(lines)):
        pass


def estimate(items, n=4, bid_date="2026-03-02", **kw):
    read(items, bid_date)
    return ENG.estimate(request(items, n, bid_date, **kw))


def direct(items, n=4, bid_date="2026-03-02", discount_f=None):
    """The same input straight into estimate_low_bid.estimate() (discount_f:
    the expected discount the page used for a suggested count)."""
    its, _ = ENG.build_items(ENG._request(request(items, n, bid_date))["raw"])
    return E.estimate(ENG.tab, its, n, bid_date, discount_f)


def api(method, path, body=None, ctype="application/json"):
    """The API in-process (no socket): (status, decoded body)."""
    data = json.dumps(body).encode() if isinstance(body, dict) else (body or b"")
    st, ct, out, _ = app.dispatch(method, path, {"Content-Type": ctype}, data)
    return st, (json.loads(out) if "json" in ct else out)


# ===========================================================================
class Safety(unittest.TestCase):
    """Each of these is a way to get a confident, wrong number with no
    warning. Do not relax them."""

    def test_heavy_line_on_thin_evidence_is_named(self):
        """2026-11-21: a single line priced from one earlier letting carried
        half the expected low bid. The results must name such a line."""
        def alerts(*lines):
            return {a["code"]: a for a in ep.ProductionEngine._alerts(
                {"expected_low": 1000.0}, [dict(
                    {"description": d, "item_no": "", "status": "priced",
                     "amount_p50": a, "n_projects": n, "amount_missing": False})
                    for d, a, n in lines], {"extrapolated": False})}
        al = alerts(("Concrete Sidewalk", 300.0, 40), ("Embankment Fill", 600.0, 1),
                    ("Silt Fence", 100.0, 1))["thin_heavy_lines"]
        self.assertIn("1 big line rests on only 1–2 past jobs (60%", al["title"])
        self.assertEqual(al["items"], ["Embankment Fill — $600, 1 past job"])
        self.assertLess(len(al["title"]), 90)
        self.assertNotIn("thin_heavy_lines", alerts(
            ("Concrete Sidewalk", 300.0, 40), ("Embankment Fill", 700.0, 3)))

    def test_contingency_line_as_a_share_of_the_rest(self):
        """2026-11-21 (user: a contingency is a share, not a number): an
        owner-set line given as amount_pct is priced at that share of the
        other lines' expected low bid (less their own owner-set money), taken
        at face value; the same amount through the estimator directly gives
        the same P50 (UI = production)."""
        rest = [item("Rock Riprap 18 inch", "CY", 640, 1),
                item("Block Sod, Bermuda", "SY", 9500, 2)]
        cont = item("Owner's Contingency Allowance", "LS", 1, 3)
        cont["amount_pct"] = 10
        r = estimate(rest + [cont], n=5, bid_date="2026-11-21")
        r0 = estimate(rest, n=5, bid_date="2026-11-21")
        base = r0["headline"]["p50"] - (r0["totals"]["fixed_total"] or 0.0)
        ln = r["lines"][-1]
        self.assertEqual(ln["status"], "owner_set")
        self.assertAlmostEqual(ln["amount_p50"], round(0.10 * base, 2), places=2)
        self.assertEqual(ln["amount_from_pct"]["pct"], 10.0)
        self.assertNotIn("allowance_missing", {a["code"] for a in r["alerts"]})
        self.assertIn("10% of the subtotal", ln["basis"])
        fixed = dict(cont, amount=ln["amount_p50"])
        fixed.pop("amount_pct")
        d = direct(rest + [fixed], n=5, bid_date="2026-11-21")
        self.assertEqual(r["headline"]["p50"], d.get("expected_low"))
        # an entered amount wins over a share
        both = dict(cont, amount=12345.0)
        r2 = estimate(rest + [both], n=5, bid_date="2026-11-21")
        self.assertEqual(r2["lines"][-1]["amount_p50"], 12345.0)
        self.assertIsNone(r2["lines"][-1]["amount_from_pct"])

    def test_subtotal_then_contingency_then_total(self):
        """2026-11-21 (user): the subtotal first, the contingency below it,
        then the total. The share is of the subtotal, owner-set allowances
        included; P50 and P80 each split into subtotal + contingency, and at
        P80 the contingency is still that share of P80's subtotal."""
        rest = [item("Rock Riprap 18 inch", "CY", 640, 1),
                item("Block Sod, Bermuda", "SY", 9500, 2),
                item("Testing Allowance", "LS", 1, 3, amount=25000.0)]
        cont = item("Owner's Contingency Allowance", "LS", 1, 4, amount_pct=10)
        r0 = estimate(rest, n=5, bid_date="2026-11-21")
        r = estimate(rest + [cont], n=5, bid_date="2026-11-21")
        h0, h = r0["headline"], r["headline"]
        self.assertIsNone(h0["contingency"])
        self.assertAlmostEqual(h["p50"], 1.10 * h0["p50"], places=2)   # allowance in the base
        self.assertAlmostEqual(h["p80"], 1.10 * h0["p80"], places=2)
        c = h["contingency"]
        self.assertEqual((c["row_ids"], c["pct"], c["fixed"]), (["r4"], 10.0, 0))
        for k in ("p50", "p80"):
            s, cv = c[k]["subtotal"], c[k]["contingency"]
            self.assertAlmostEqual(s + cv, h[k], places=4)
            self.assertAlmostEqual(cv, 0.10 * s, places=4)
            self.assertAlmostEqual(s, h0[k], places=2)
        self.assertEqual([ln["below_subtotal"] for ln in r["lines"]],
                         [False, False, False, True])
        # the owner's fixed amount stays at face value at P50 and P80
        fixed = item("Owner's Contingency Allowance", "LS", 1, 4, amount=50000.0)
        rf = estimate(rest + [fixed], n=5, bid_date="2026-11-21")
        cf = rf["headline"]["contingency"]
        self.assertEqual((cf["pct"], cf["fixed"]), (None, 50000.0))
        self.assertEqual((cf["p50"]["contingency"], cf["p80"]["contingency"]), (50000.0, 50000.0))
        # a "contingency item" measured in SY is a bid item: in the subtotal
        ci = estimate(rest + [item("Contingency Item: Sidewalk Repair", "SY", 50, 5)],
                      n=5, bid_date="2026-11-21")
        self.assertFalse(ci["lines"][-1]["below_subtotal"])
        self.assertIsNone(ci["headline"]["contingency"])

    def test_missing_quantity_is_not_priced_and_says_so(self):
        for qty in (None, 0, -5):
            with self.subTest(qty=qty):
                r = estimate(CREEK + [item("Rock Riprap", "SY", qty, 99)])
                ln = r["lines"][-1]
                self.assertEqual(ln["status"], "unpriced")
                self.assertIsNone(ln["amount_p50"])
                self.assertTrue(any(w["level"] == "severe"
                                    for w in ln["warnings"]))
                self.assertIn("your_price",
                              {a["code"] for a in r["alerts"]})

    def test_single_bidder_gets_no_discount(self):
        r = estimate(CREEK, n=1)
        self.assertEqual(r["competition"]["f"], 1.0)
        self.assertTrue(r["competition"]["note"])

    def test_a_bidder_count_above_the_table_takes_its_last_count(self):
        """A bidder count above the discount table's last one is priced with
        the last one, not refused; any count above it gets the same
        discount."""
        r40, r60 = estimate(CREEK, n=40), estimate(CREEK, n=60)
        for r in (r40, r60):
            self.assertIsNotNone(r["headline"]["p50"])
            self.assertGreater(r["headline"]["p80"], r["headline"]["p50"])
            self.assertNotIn("no_estimate", {a["code"] for a in r["alerts"]})
        self.assertEqual(r40["competition"]["f"], r60["competition"]["f"])
        self.assertLess(r40["competition"]["f"], 1.0)

    def test_nothing_priced_is_a_refusal_not_zero(self):
        r = estimate([item("Unobtainium Lattice Deflector", "XX", 0, 1)])
        self.assertIsNone(r["headline"]["p50"])
        self.assertFalse(r["ok"])
        self.assertTrue(any(a["level"] == "severe" for a in r["alerts"]))

    def test_p50_always_comes_with_p80_and_bands(self):
        r = estimate(CREEK)
        h = r["headline"]
        self.assertGreater(h["p80"], h["p50"])
        lo, hi = h["p50_band"]
        self.assertLess(lo, h["p50"])
        self.assertGreater(hi, h["p50"])
        lo80, hi80 = h["p80_band"]
        self.assertLess(lo80, lo)
        self.assertGreater(hi80, hi)
        self.assertGreater(h["calibration_n"], 40)

    def test_no_cjk_text_reaches_the_page(self):
        r = estimate(CREEK + [
            item("Submersible Pump, 15 HP", "EA", 2, 8, amount=84000),
            item("Owner's Contingency Allowance", "LS", 1, 9, amount=50000),
            item("Traffic Control", "LS", 1, 10)])
        self.assertFalse(has_cjk(r), "CJK text in the estimate result")
        self.assertFalse(has_cjk(ENG.options()))
        self.assertFalse(has_cjk(ENG.classify(
            [{"row_id": "a", "description": "Mobilization", "unit": "LS"}])))
        self.assertFalse(has_cjk(exporter.to_csv(r).decode("utf-8-sig")))

    def test_unit_less_line_is_flagged(self):
        c = ENG.city.classify_one("Rock Riprap", "")
        self.assertTrue(any("no unit" in x for x in c["issues"]))


# ===========================================================================
class ProductionParity(unittest.TestCase):
    """The UI's numbers are the production estimator's numbers (test_city.py
    compares them line by line)."""

    def test_equal_to_the_command_line_on_the_same_lines(self):
        """run_schedule() reads a schedule CSV and loads its own tables."""
        import integration_check as ic
        lines = [item("4 in Concrete Sidewalk", "SY", 800, 1),
                 item("Concrete Curb and Gutter", "LF", 1500, 2),
                 item("Trench Safety System", "LF", 1450, 3),
                 item("Testing Allowance", "LS", 1, 4, amount=25000.0)]
        ui = estimate(lines, 5, "2027-01-04")
        # both with what the made-up model has answered about the lines
        r, printed = ic.production_path(lines, ENG.classify(lines, "2027-01-04"),
                                        5, "2027-01-04", {"r4": 25000.0},
                                        ENG.tab.same_item.answers)
        self.assertGreater(ui["headline"]["p50"], 25000)
        self.assertEqual([ui["headline"][k] for k in ("p50", "p70", "p80")],
                         [r["expected_low" + k] for k in ("", "_p70", "_p80")])
        self.assertIn("Trench Safety System", printed)

    def test_lines_add_up_to_p50(self):
        r = estimate(CREEK + [item("Owner's Contingency Allowance", "LS", 1,
                                   9, amount=25000)])
        s = sum(l["amount_p50"] or 0 for l in r["lines"])
        self.assertAlmostEqual(s, r["headline"]["p50"],
                               delta=1e-6 * r["headline"]["p50"])

    def test_same_input_same_answer(self):
        """The estimator memoises as it goes; a repeat must not drift."""
        a = estimate(CREEK)
        estimate(CREEK + [item("Rock Riprap", "SY", 40, 40)], n=6)
        b = estimate([dict(x) for x in CREEK])
        for k in ("p50", "p70", "p80"):
            self.assertEqual(a["headline"][k], b["headline"][k])


# ===========================================================================
class OwnerSet(unittest.TestCase):
    """Owner-set money (allowances, contingencies, force accounts) is taken
    at face value, without the discount."""

    def _with(self, amount):
        return estimate(CREEK + [item("Owner's Contingency Allowance", "LS",
                                      1, 9, amount=amount)])

    def test_amount_is_taken_at_face_value(self):
        r = self._with(50000)
        ln = r["lines"][-1]
        self.assertEqual(ln["status"], "owner_set")
        self.assertEqual(ln["amount_p50"], 50000)
        self.assertIsNone(ln["market_unit_price"])
        self.assertEqual(r["totals"]["fixed_total"], 50000)
        self.assertEqual(r["headline"]["fixed_total"], 50000)

    def test_amount_passes_straight_into_p50(self):
        a, b = self._with(50000), self._with(250000)
        self.assertAlmostEqual(a["headline"]["p50"] - 50000,
                               b["headline"]["p50"] - 250000, places=6)
        base = estimate(CREEK)
        self.assertAlmostEqual(a["headline"]["p50"] - 50000,
                               base["headline"]["p50"], places=6)

    def test_allowance_without_amount_is_flagged(self):
        r = self._with(None)
        ln = r["lines"][-1]
        self.assertEqual(ln["status"], "unpriced")
        self.assertTrue(ln["owner_set_like"] and ln["amount_missing"])
        self.assertIn("allowance_missing", {a["code"] for a in r["alerts"]})


# ===========================================================================
class Allowances(unittest.TestCase):
    """An allowance is owner-set money: its amount comes from the bid form,
    goes in at face value, and is never quietly replaced by a historical
    price."""

    @classmethod
    def setUpClass(cls):
        cls.items = public_schedule("Hunterwood")
        cls.allow = [it for it in cls.items if ENG.city.classify_one(
            it["description"], it["unit"])["owner_set_like"]]
        cls.kw = dict(n=5, bid_date="2025-10-09", work_type="")

    def test_the_printed_amount_goes_in_at_face_value(self):
        """Project Allowance = $80,000 (every bidder's figure on the public
        tab)."""
        self.assertEqual(len(self.allow), 1)
        items = [dict(it, amount=80000.0) if it in self.allow else it
                 for it in self.items]
        ui = estimate(items, **self.kw)
        d = direct(items, 5, "2025-10-09")
        self.assertEqual(ui["headline"]["p50"], d["expected_low"])
        self.assertEqual(d["fixed_total"], 80000.0)
        ln = [l for l in ui["lines"] if l["row_id"] == self.allow[0]["row_id"]][0]
        self.assertEqual((ln["status"], ln["amount_p50"], ln["amount_missing"]),
                         ("owner_set", 80000.0, False))
        self.assertNotIn("allowance_missing", {a["code"] for a in ui["alerts"]})

    def test_missing_amount_is_said(self):
        ui = estimate(self.items, **self.kw)
        ln = [l for l in ui["lines"] if l["row_id"] == self.allow[0]["row_id"]][0]
        self.assertEqual((ln["status"], ln["amount_p50"]), ("unpriced", None))
        self.assertTrue(ln["amount_missing"])
        self.assertIn({"level": "severe", "code": "allowance_missing",
                       "text": ep.ALLOWANCE_MISSING}, ln["warnings"])
        al = [a for a in ui["alerts"] if a["code"] == "allowance_missing"]
        self.assertEqual(len(al), 1)
        self.assertEqual(al[0]["level"], "severe")
        self.assertEqual(al[0]["placement"], "above_headline")
        # short and clear (2026-11-21): what is wrong, what to do, which lines
        self.assertEqual(al[0]["title"], "1 owner-set allowance has no amount, so the totals are too low.")
        self.assertIn("Project details", al[0]["action"])
        self.assertEqual(len(al[0]["items"]), 1)
        self.assertIn(al[0]["title"], al[0]["text"])

    def test_detection(self):
        # the matching's allowance rule alone (ignore_rule.py): the owner's
        # name in a line does not make it owner-set money (the owner,
        # 2026-12-17; most such public lines are items bidders price)
        yes = ("Project Allowance", "Owner's Contingency", "Force Account Work",
               "Cash Allowance for Testing")
        no = ("Owner Furnished Pipe, Install", "Mobilization", "Rock Riprap",
              "Owner Directed Work",
              "Remove and Replace Fence (Per Owner Direction)")
        for d in yes:
            with self.subTest(d=d):
                self.assertTrue(ENG.city.classify_one(d, "LS")["owner_set_like"])
        for d in no:
            with self.subTest(d=d):
                self.assertFalse(ENG.city.classify_one(d, "LS")["owner_set_like"])

    def test_file_amounts_apply_to_allowance_lines_only(self):
        out = ENG.classify([
            {"row_id": "a", "description": "Project Allowance", "unit": "EA",
             "quantity": 1, "file_amount": 80000},
            {"row_id": "b", "description": "Force Account", "unit": "LS",
             "quantity": 2, "file_unit_price": 12500},
            {"row_id": "c", "description": "Rock Riprap", "unit": "SY",
             "quantity": 42, "file_amount": 6894.72}])
        by = {c["row_id"]: c["import_amount"] for c in out}
        self.assertEqual(by, {"a": 80000.0, "b": 25000.0, "c": None})

    def test_a_contingency_is_marked_by_the_server(self):
        """ignore_rule.contingency: an allowance worded as a contingency that
        holds one sum. The page shows its share control by this mark."""
        out = ENG.classify([
            {"row_id": "a", "description": "Owner's Contingency Allowance",
             "unit": "LS", "quantity": 1},
            {"row_id": "b", "description": "Contingency", "unit": "EA",
             "quantity": 1},
            {"row_id": "c", "description": "Contingency", "unit": "EA",
             "quantity": 3},
            {"row_id": "d", "description": "Contingency Item, Excavation",
             "unit": "CY", "quantity": 50},
            {"row_id": "e", "description": "Project Allowance", "unit": "LS",
             "quantity": 1}])
        self.assertEqual([c["is_contingency"] for c in out],
                         [True, True, False, False, False])

    def test_parser_reads_amount_and_unit_price_columns(self):
        p = takeoff.from_text(
            "Item No.,Description,Quantity,Unit,Unit Price,Amount\n"
            "101,Mobilization,1,LS,46156.50,46156.50\n"
            "126,Project Allowance,1,EA,\"80,000.00\",\"80,000.00\"\n")
        self.assertEqual([(l.unit_price, l.amount) for l in p.lines],
                         [(46156.5, 46156.5), (80000.0, 80000.0)])
        p = takeoff.from_text("Item\tDescription\tUnit\tQty\tTotal Price\n"
                              "7\tForce Account Work\tLS\t1\t25000\n")
        self.assertEqual((p.lines[0].amount, p.lines[0].unit_price),
                         (25000.0, None))


# ===========================================================================
_KEYS = None


def letting_keys():
    """(keys of the public city lettings, every other key) of
    master_panel.csv -- keys only, nothing else is read."""
    global _KEYS
    if _KEYS is None:
        city, other = set(), set()
        with open(city_bids.PANEL, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                (city if (r["source_set"], r["source"]) == (
                    "external", "city_bidtab") else other).add(r["project_key"])
        _KEYS = (city, other)
    return _KEYS


def public_schedule(name):
    """The bid form of the public letting whose file name holds `name`: item
    no., description, unit and quantity."""
    keys = [k for k in ENG.tab.dates if name in k]
    if not keys:
        raise unittest.SkipTest("the public %s letting is not in the data" % name)
    return [item(ln["description"], ln["unit"], ln["quantity"], ln["item_no"])
            for ln in ENG.tabs.view(keys[0], ENG)["lines"]]


class Provenance(unittest.TestCase):
    """No company (internal) or locked-test row as evidence, history or
    price: everything the app knows of earlier bids is a public city
    letting."""

    def test_every_letting_is_a_public_one(self):
        city, other = letting_keys()
        for name, keys in (
                ("prices", {x.project for x in ENG.tab.quotes}),
                ("dates", set(ENG.tab.dates)),
                ("totals", set(ENG.panel.totals) | set(ENG.panel.winner_total)),
                ("names", set(ENG.panel.meta)),
                ("lists", {x.project for x in ENG.panel.lettings}),
                ("bidders", {h[1] for h in ENG.history.H}),
                ("bid tabulations", set(ENG.tabs.keys()))):
            with self.subTest(of=name):
                self.assertTrue(keys)
                self.assertFalse(keys - city)
                self.assertFalse(keys & (other - city))


# ===========================================================================
class ReadingALine(unittest.TestCase):
    """The parser's own per-line rules, so no lookup misses silently."""

    def test_parser_is_linked(self):
        self.assertTrue(upstream.PARSER_AVAILABLE,
                        "shared/parse_bidtabs.py did not import: %s"
                        % upstream.IMPORT_ERROR)

    def test_it_reads_a_line_as_the_pipeline_did(self):
        """read_line(description, unit) on public rows gives back the panel's
        desc_norm and unit."""
        rows = set()
        with open(city_bids.PANEL, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                if (r["source_set"], r["source"]) == ("external", "city_bidtab"):
                    rows.add((r["description"], r["unit"], r["desc_norm"]))
        bad = [(d, u) for d, u, want in random.Random(7).sample(sorted(rows), min(3000, len(rows)))
               if (lambda c: (c["desc_norm"], c["unit"]))(upstream.read_line(d, u)) != (want, u)]
        self.assertEqual(bad[:5], [])

    def test_units_use_the_parsers_rules(self):
        self.assertEqual(upstream.read_line("x", "Lump Sum")["unit"], "LS")
        self.assertEqual(upstream.read_line(
            "Remove 4 inch sidewalk 0-50 s.y.", "Yard")["unit"], "SY")


# ===========================================================================
class ExpectedBidders(unittest.TestCase):
    """Rule N1: the median number of bidders of similar earlier lettings."""

    def test_auto_uses_the_rule_and_says_where_it_came_from(self):
        r = estimate(CREEK, n="auto")
        c = r["competition"]
        self.assertEqual(c["source"], "rule N1")
        s = c["suggestion"]
        self.assertEqual(c["n_bidders"], s["n"])
        self.assertIn(s["cell"], ("work type, size", "size", "all", "default"))
        if s["cell"] != "default":
            self.assertGreaterEqual(s["history_lettings"], ep.N1_MIN)
            self.assertEqual(s["n"], int(math.floor(s["median"] + 0.5)))
        self.assertEqual(r["inputs"]["bidders_source"], "rule N1")

    def test_user_value_wins_and_the_suggestion_is_still_shown(self):
        r = estimate(CREEK, n=7)
        self.assertEqual(r["competition"]["n_bidders"], 7)
        self.assertEqual(r["competition"]["source"], "user")
        self.assertTrue(r["competition"]["suggestion"])

    def test_history_is_strictly_before_the_bid_date(self):
        s = ENG.history.suggest("erosion", 1e6, "1990-01-01")
        self.assertEqual((s["n"], s["cell"]), (ep.N1_DEFAULT, "default"))
        day = ENG.history.dates[len(ENG.history.dates) // 2]
        before = sum(d < day for d in ENG.history.dates)
        s = ENG.history.suggest("no such work", 1e6, day)
        self.assertLessEqual(s["history_lettings"], before)

    def test_size_classes(self):
        self.assertEqual([ep.size_class(x) for x in
                          (0, 499999, 500000, 1999999, 2e6, 9e9)],
                         [0, 0, 1, 1, 2, 2])

    def test_endpoint_matches_the_estimate(self):
        r = estimate(CREEK, n="auto", bid_date="2025-10-09")
        st, s = api("POST", "/api/bidders/suggest", {
            "bid_date": "2025-10-09", "work_type": "erosion", "items": CREEK})
        self.assertEqual(st, 200)
        self.assertEqual(s["n"], r["competition"]["n_bidders"])
        self.assertEqual(s["counts"], r["competition"]["suggestion"]["counts"])

    def test_auto_prices_with_the_expected_discount(self):
        """No count given: the discount is the average (geometric mean) of
        the discount at each bidder count of N1's cell."""
        for bd in ("2027-01-04", "2025-03-10"):
            with self.subTest(bid_date=bd):
                r = estimate(CREEK, n="auto", bid_date=bd)
                c = r["competition"]
                s = c["suggestion"]
                self.assertEqual(r["as_of"], bd if bd <= ENG.tab.latest else None)
                if s["cell"] == "default":
                    self.assertEqual(s["counts"], [ep.N1_DEFAULT])
                    self.assertIsNone(c["expected_discount"])
                    continue
                self.assertEqual(len(s["counts"]), s["history_lettings"])
                ed = c["expected_discount"]
                self.assertEqual((c["f"], E.expected_discount(s["counts"])), (ed, ed))
                d = direct(CREEK, c["n_bidders"], bd, ed)
                self.assertEqual([r["headline"][k] for k in ("p50", "p70", "p80")],
                                 [d["expected_low" + k] for k in ("", "_p70", "_p80")])

    def test_a_typed_count_is_priced_with_its_own_discount(self):
        r = estimate(CREEK, n=5, bid_date="2027-01-04")
        c = r["competition"]
        self.assertIsNone(c["expected_discount"])
        self.assertTrue(c["suggestion"]["counts"])
        d = direct(CREEK, 5, "2027-01-04")
        self.assertEqual(c["f"], d["discount"]["f"])
        self.assertEqual(d["expected_low"], r["headline"]["p50"])

    def test_the_counts_are_earlier_lettings_of_the_cell(self):
        # the counts behind the expected discount are the bidder counts of
        # the earlier lettings (dated strictly before the bid date) of the
        # cell N1 used, the same ones its median reads
        H, sc = ENG.history.H, ep.size_class(1e6)
        for bd in ("2025-03-10", "2027-01-04"):
            s = ENG.history.suggest("erosion", 1e6, bd)
            prior = [h for h in H if h[0] < bd]
            want = {"work type, size": [h[2] for h in prior if h[3] == "erosion" and h[4] == sc],
                    "size": [h[2] for h in prior if h[4] == sc],
                    "all": [h[2] for h in prior],
                    "default": [ep.N1_DEFAULT]}[s["cell"]]
            self.assertEqual(sorted(s["counts"]), sorted(want))
            if s["cell"] != "default":
                self.assertEqual(s["median"], statistics.median(s["counts"]))

    def test_the_page_and_the_export_say_it_is_averaged(self):
        js = _js_function(_js(), "renderCompetition")
        self.assertIn("isNum(c.expected_discount)", js)
        self.assertIn("(the discount is averaged over them)", js)
        r = estimate(CREEK, n="auto", bid_date="2027-01-04")
        if r["competition"]["expected_discount"] is not None:
            self.assertIn("no bidder count entered: the average (geometric mean)",
                          exporter.to_csv(r).decode("utf-8-sig"))
        r = estimate(CREEK, n=5, bid_date="2027-01-04")
        self.assertNotIn("no bidder count entered",
                         exporter.to_csv(r).decode("utf-8-sig"))


# ===========================================================================
class Contract(unittest.TestCase):
    """The JSON shape web/static/app.js draws."""

    def test_estimate_result_shape(self):
        r = estimate(CREEK + [item("Submersible Pump, 15 HP", "EA", 2, 8)])
        for k in ("ok", "as_of", "inputs", "headline", "context", "alerts",
                  "warnings", "lines", "competition", "totals", "engine"):
            self.assertIn(k, r)
        for k in ("p50", "p70", "p80", "p50_band", "p80_band", "calibration_n",
                  "p70_multiplier", "p80_multiplier", "contingency"):
            self.assertIn(k, r["headline"])
        for l in r["lines"]:
            for k in ("row_id", "item_no", "description", "unit", "quantity",
                      "status", "market_unit_price", "unit_price_p50",
                      "amount_p50", "basis", "why", "n_projects", "accuracy",
                      "warnings", "mobilization", "owner_set_like",
                      "amount_missing", "below_subtotal", "is_contingency",
                      "printed_cap"):
                self.assertIn(k, l)
            self.assertIn(l["status"], ("priced", "owner_set", "unpriced"))
            for w in l["warnings"]:
                self.assertIn(w["level"], ("info", "caution", "severe"))
        for a in r["alerts"]:
            self.assertIn(a["level"], ("info", "caution", "severe"))
            self.assertTrue(a["code"] and a["text"])
        json.dumps(app._clean(r), allow_nan=False)

    def test_excluded_lines_are_not_priced(self):
        r = estimate(CREEK + [item("Rock Riprap", "SY", 40, 40,
                                   include=False)])
        self.assertEqual(len(r["lines"]), len(CREEK))

    def test_bad_requests_are_400(self):
        for body in ({"items": []}, {"items": CREEK, "n_bidders": "many"},
                     {"items": CREEK, "bid_date": "next week"}):
            with self.subTest(body=list(body)):
                st, _ = api("POST", "/api/estimate", body)
                self.assertEqual(st, 400)

    def test_options_and_status(self):
        st, o = api("GET", "/api/options")
        self.assertEqual(st, 200)
        for k in ("owners", "work_types", "units", "discount", "accuracy", "today"):
            self.assertTrue(o[k], k)
        st, s = api("GET", "/api/status")
        self.assertTrue(s["ready"])
        self.assertEqual(len(s["estimator"]["md5"]), 32)
        self.assertTrue(s["data"]["latest_letting"])
        self.assertTrue(s["upstream"]["parser_available"])


# ===========================================================================
class Theme(unittest.TestCase):
    """Light and dark themes: every colour is a token defined in both."""

    STATIC = os.path.join(WEB, "static")
    COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(|"
                        r"(?<![\w-])(?:white|black|red|green|blue|gr[ae]y|"
                        r"orange|yellow|purple|pink|silver|navy|teal|maroon)"
                        r"(?![\w-])")

    @classmethod
    def setUpClass(cls):
        cls.css = open(os.path.join(cls.STATIC, "style.css"),
                       encoding="utf-8").read()

    def _block(self, sel):
        i = self.css.index(sel + " {")
        return i, self.css.index("}", i)

    def _tokens(self, sel):
        i, j = self._block(sel)
        return dict(re.findall(r"--([\w-]+):\s*([^;]+);", self.css[i:j]))

    def test_no_colour_outside_the_two_token_blocks(self):
        rest = self.css
        for sel in (':root[data-theme="dark"]', ":root"):
            i, j = self._block(sel)
            rest = rest[:i] + rest[j + 1:]
        rest = re.sub(r"/\*.*?\*/", "", rest, flags=re.S)
        decls = " ".join(re.findall(r"\{([^{}]*)\}", rest))
        self.assertEqual(self.COLOUR.findall(decls), [])

    def test_both_themes_define_the_same_tokens(self):
        light = self._tokens(":root")
        dark = self._tokens(':root[data-theme="dark"]')
        fonts = {"mono", "sans"}
        self.assertEqual(set(light) - fonts, set(dark))
        used = set(re.findall(r"var\(--([\w-]+)\)", self.css))
        self.assertEqual(used - set(light), set())

    def test_scripts_carry_no_colour(self):
        js = open(os.path.join(self.STATIC, "app.js"), encoding="utf-8").read()
        self.assertEqual(re.findall(r"rgba?\(|hsla?\(|#[0-9a-fA-F]{6}\b", js),
                         [])

    def test_theme_is_set_before_first_paint(self):
        html = open(os.path.join(self.STATIC, "index.html"),
                    encoding="utf-8").read()
        head = html[:html.index("</head>")]
        self.assertIn("prefers-color-scheme: dark", head)
        self.assertIn("data-theme", head)
        self.assertIn("try {", head)
        self.assertIn('id="theme-toggle"', html)

    def test_text_contrast_meets_wcag_aa_in_both_themes(self):
        def rgba(h):
            h = h.strip().lstrip("#")
            a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
            return [int(h[k:k + 2], 16) / 255 for k in (0, 2, 4)], a

        def over(fg, bg):
            (c, a), (b, _) = rgba(fg), rgba(bg)
            return [a * x + (1 - a) * y for x, y in zip(c, b)]

        def lum(c):
            f = (lambda v: v / 12.92 if v <= 0.03928
                 else ((v + 0.055) / 1.055) ** 2.4)
            r, g, b = (f(v) for v in c)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        def ratio(a, b):
            la, lb = lum(a), lum(b)
            return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)

        pairs = [("ink", "bg"), ("ink", "panel"), ("ink-dim", "panel-2"),
                 ("ink-faint", "panel"), ("ink-faint", "panel-2"),
                 ("ink-faint", "bg"), ("ink-faint", "sunken"),
                 ("ink-faint", "th"), ("ink-faint", "statusbar"),
                 ("accent", "panel"), ("accent", "panel-2"),
                 ("on-accent", "accent-strong"), ("on-accent", "accent-hover"),
                 ("ok-ink", "ok-bg@panel"), ("warn-ink", "warn-bg@panel"),
                 ("bad-ink", "bad-bg@panel"), ("info-ink", "info-bg@panel"),
                 ("violet-ink", "violet-bg@panel"),
                 ("missing-ink", "missing-bg"), ("bad-ink", "row-bad@panel"),
                 ("ink", "info-bg@panel"), ("warn-ink", "warn-bg@panel-2"),
                 ("bad-ink", "bad-bg@panel-2")]
        for sel in (":root", ':root[data-theme="dark"]'):
            pal = self._tokens(sel)
            for fg, bg in pairs:
                with self.subTest(theme=sel, fg=fg, bg=bg):
                    if "@" in bg:
                        b, base = bg.split("@")
                        bgc = over(pal[b], pal[base])
                    else:
                        bgc = rgba(pal[bg])[0]
                    self.assertGreaterEqual(ratio(rgba(pal[fg])[0], bgc), 4.5)


# ===========================================================================
class ChoiceLists(unittest.TestCase):
    """Owner and work type each have an "Other / not sure" path."""

    def test_duplicate_owner_ids_collapse_into_one_entry(self):
        owners = ENG.options()["owners"]
        names = [o["label"] for o in owners]
        self.assertEqual(len(names), len(set(names)))
        cop = [o for o in owners if o["label"] == "Coppell"]
        self.assertEqual(len(cop), 1)
        self.assertEqual(set(cop[0]["ids"]), {"coppell", "legistar/coppell"})
        # the entry's id is the one with the most history
        n = {i: sum(1 for x in ENG.panel.lettings if x.owner == i)
             for i in cop[0]["ids"]}
        self.assertEqual(cop[0]["id"], max(n, key=n.get))
        self.assertEqual(cop[0]["lettings"], sum(n.values()))

    def test_other_owner_and_work_type_price_like_blank(self):
        blank = estimate(CREEK, n="auto", work_type="")
        other = estimate(CREEK, n="auto", work_type="",
                         owner_text="Town of Smallville Utility District",
                         work_type_text="Pond dredging")
        # an unknown value sent as the id itself is treated the same way
        raw = estimate(CREEK, n="auto", owner="Town of Smallville Utility District",
                       work_type="Pond dredging")
        for r in (other, raw):
            for k in ("p50", "p70", "p80"):
                self.assertEqual(r["headline"][k], blank["headline"][k])
        self.assertEqual(raw["inputs"]["owner"], "")
        self.assertEqual(raw["inputs"]["work_type"], "")

    def test_typed_values_reach_the_header_and_the_export(self):
        r = estimate(CREEK, work_type="", owner_text="Town of Smallville",
                     work_type_text="Pond dredging")
        i = r["inputs"]
        self.assertFalse(i["owner_in_history"])
        self.assertFalse(i["work_type_in_history"])
        self.assertIn("Town of Smallville", i["owner_label"])
        self.assertIn("not in the price history", i["owner_label"])
        self.assertIn("Pond dredging", i["work_type_label"])
        text = exporter.to_csv(app._clean(r)).decode("utf-8-sig")
        self.assertIn("Town of Smallville", text)
        self.assertIn("Pond dredging", text)

    def test_a_typed_known_name_resolves_to_its_history(self):
        q = ENG._request(request(CREEK, owner_text="coppell", work_type="",
                                 work_type_text="Creek erosion / streambank"))
        self.assertEqual((q["owner"], q["work_type"]), ("legistar/coppell", "erosion"))
        self.assertEqual((q["owner_text"], q["work_type_text"]), ("", ""))


# ===========================================================================
class Export(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.r = estimate(CREEK + [
            item("Submersible Pump, 15 HP", "EA", 2, 8),
            item("Owner's Contingency Allowance", "LS", 1, 9, amount=50000)])

    def test_csv_has_every_block(self):
        st, ct, data, hdr = app.dispatch(
            "POST", "/api/export/csv", {"Content-Type": "application/json"},
            json.dumps({"result": app._clean(self.r)}).encode())
        self.assertEqual(st, 200)
        self.assertIn("attachment", hdr["Content-Disposition"])
        text = data.decode("utf-8-sig")
        for s in ("Expected low bid (P50)", "Recommended OPCC (P70)",
                  "Your price", "Lines", "Competition", "Forward accuracy",
                  "Submersible Pump", "The model figures above EXCLUDE these lines"):
            self.assertIn(s, text)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertTrue(any(r and r[0] == "2" for r in rows))

    def test_xlsx_opens(self):
        if not exporter.xlsx_available():
            self.skipTest("openpyxl not installed")
        import openpyxl
        st, ct, data, _ = app.dispatch(
            "POST", "/api/export/xlsx", {"Content-Type": "application/json"},
            json.dumps({"result": app._clean(self.r)}).encode())
        self.assertEqual(st, 200)
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["Summary", "Your price", "Lines"])

    def test_export_of_nothing_is_refused(self):
        for body in ({}, {"result": {"lines": []}}, {"items": CREEK}):
            st, _ = api("POST", "/api/export/csv", body)
            self.assertEqual(st, 400)


# ===========================================================================
class YourPrice(unittest.TestCase):
    """2026-11-29 (owner): a line the model does not price is left out of
    the model and priced by you before Estimate; your price comes first in
    every total. The server says which lines they are (needs_price,
    test_city.py); the page asks for them all before estimating."""

    def test_the_page_asks_for_every_one_before_estimating(self):
        js = _js()
        body = _js_function(js, "requiresTakeoffPrice")
        for k in ("needs_price", "owner_set_like", "mobilization"):
            self.assertIn(k, body)
        reason = _js_function(js, "yourPriceReason")
        for k in ("'lump sum'", "'no unit'", "'no earlier bid of this item'",
                  "'owner-set amount'"):
            self.assertIn(k, reason)
        # one badge and one alert for them all
        self.assertIn("'your_price'", _js_function(js, "renderWarnings"))
        self.assertIn("yourAdjust(r, 'p70')", _js_function(js, "wsTotals"))


class P70Exports(unittest.TestCase):
    """P70 is a separate figure; saved P80 prices and totals stay intact."""

    def setUp(self):
        self.result = {
            "headline": {"p50": 1000.0, "p70": 1200.0, "p80": 1400.0,
                         "p70_multiplier": 1.2, "p80_multiplier": 1.4,
                         "recommended_basis": "p70", "contingency": {
                             "p70": {"subtotal": 1200.0, "contingency": 0.0}}},
            "lines": [
                {"row_id": "a", "item_no": "1", "description": "Public test item",
                 "unit": "CY", "quantity": 10, "status": "priced",
                 "unit_price_p50": 100.0, "amount_p50": 1000.0},
                {"row_id": "b", "item_no": "2", "description": "Equipment",
                 "unit": "EA", "quantity": 1, "status": "unpriced",
                 "unit_price_p50": None, "amount_p50": None}],
            "context": {"label": "Public validation fixture", "lettings": 100,
                        "p50_median_error": 0.2, "p80_under": 0.14,
                        "median_overshoot": 0.45},
        }
        self.ws = {"basis": "p70", "basis_multiplier": 1.2,
                   "contingency_pct": 10, "lines": [
                       {"row_id": "a", "src": "you", "your_unit": 123.45,
                        "src_label": "your price"},
                       {"row_id": "b", "src": "you", "your_unit": 500.0}]}

    def test_totals_keep_p70_p80_and_take_your_prices_first(self):
        """2026-11-29 (owner: "my price comes first"): your price for line a
        (1,234.50) replaces the model's own amount for it at each basis (1,000
        x 1.2 at P70, x 1.4 at P80), and your price for b, which the model
        leaves to you, is added."""
        import worksheet
        t = worksheet.totals(self.result, self.ws)
        self.assertAlmostEqual(t["your_opcc"], 1907.95)
        self.assertEqual(t["p70"], 1200.0)
        self.assertEqual(t["p80"], 1400.0)
        self.assertAlmostEqual(t["model_p70"], 1734.5)
        self.assertAlmostEqual(t["model_p80"], 1734.5)
        self.assertEqual(t["p70_split"], (1200.0, 0.0))
        self.assertAlmostEqual(t["vs_p70"]["amount"], 173.45)
        self.assertAlmostEqual(t["vs_p80"]["amount"], 173.45)
        self.assertAlmostEqual(t["suggested_contingency_pct"], 20.0)

    def test_workbook_uses_true_p70_and_preserves_saved_p80_basis(self):
        import openpyxl
        import worksheet
        for basis, multiplier in (("p70", 1.2), ("p80", 1.4), ("p50", 1.0)):
            with self.subTest(basis=basis):
                ws = dict(self.ws, basis=basis, basis_multiplier=multiplier)
                wb = openpyxl.load_workbook(io.BytesIO(
                    worksheet.to_xlsx(self.result, ws, None)), data_only=True)
                by = {r[0].value: r for r in wb["Summary"].iter_rows() if r[0].value}
                self.assertIn(basis.upper(), by["Prices start from"][1].value)
                self.assertAlmostEqual(by["Recommended OPCC (P70) with your prices"][1].value, 1734.5)
                self.assertAlmostEqual(by["P80 baseline with your prices"][1].value, 1734.5)
                self.assertAlmostEqual(by["Project Total"][1].value, 1907.95)
                line = next(r for r in wb["OPCC"].iter_rows()
                            if r[1].value == "Public test item")
                self.assertEqual(line[4].value, 123.45)
                self.assertEqual(line[5].value, 1234.5)
                self.assertIn("independent P70 validation is not yet available",
                              " ".join(str(c.value) for r in wb["Summary"] for c in r if c.value))

    def test_estimate_export_separates_trial_and_baseline_statistics(self):
        blocks = {name: rows for name, _, rows in exporter.sections(self.result)}
        figures = {r[0]: r for r in blocks["Estimate"]}
        self.assertEqual(figures["Recommended OPCC (P70)"][1], 1200.0)
        self.assertEqual(figures["P80 baseline"][1], 1400.0)
        history = str(blocks["Forward accuracy (P50 / P80 baseline)"])
        self.assertIn("P80 under the low bid on 14%", history)
        self.assertNotIn("P70 under", history)

    def test_legacy_result_keeps_p80_recommendation(self):
        import copy
        import worksheet
        old = copy.deepcopy(self.result)
        for key in ("p70", "p70_multiplier", "recommended_basis"):
            old["headline"].pop(key)
        self.assertEqual(exporter.recommended_basis(old), "p80")
        self.assertIn("P80 (recommended OPCC", worksheet.price_basis_label(old, {"basis": "p80"}))
        figures = dict((name, rows) for name, _, rows in exporter.sections(old))["Estimate"]
        self.assertTrue(any(row[0] == "Recommended OPCC (P80)" and row[1] == 1400 for row in figures))

    def test_p70_numeric_validation_refuses_bool_and_infinite_text(self):
        for value in (True, "Infinity", "1e999"):
            for field in ("p70", "p70_multiplier"):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(app.ApiError):
                        app._validate_worksheet_export_numbers({"headline": {field: value}}, {})


class SameItemPriceExports(unittest.TestCase):
    """A worksheet that starts from the same-item prices keeps the prices and
    the projects it was saved with."""

    def setUp(self):
        base = P70Exports()
        base.setUp()
        self.result = base.result
        selected = []
        for key, date, median, factor, quantity in (
                ("public-a", "2023-04-05", 70.25, 1.1, 1.0),
                ("public-b", "2024-06-12", 80.12, 1.07, 0.9),
                ("public-c", "2025-01-10", 90.5, 1.0, 1.2)):
            selected.append({
                "key": key, "project": key.title(), "owner": "Public owner",
                "date": date, "item": "Public test item",
                "unit": "CY", "quantity": 10, "n_bids": 4,
                "median_unit": median, "adjusted_median": median * factor * quantity,
                "escalation": factor, "quantity_factor": quantity,
                "source": {"document": key + ".pdf", "url": "https://example.org/" + key}})
        self.start = statistics.median(p["adjusted_median"] for p in selected)
        self.history = {
            "status": "available", "unit_price": self.start, "n_projects": 3,
            "references": selected, "reason": "", "evidence": ["How the price comes from them."],
            "method": "same_item", "price_basis": "middle bids of the same item, at this bid's year and quantity",
            "target_year": "2025"}
        self.ws = {"basis": "history", "basis_multiplier": None, "round": "off",
                   "contingency_pct": 0, "lines": [
                       {"row_id": "a", "src": "history", "your_unit": self.start,
                        "raw": self.start, "history_price": self.history,
                        "source": "Stale model P70 label"},
                       {"row_id": "b", "src": "you", "your_unit": 500.0}]}

    def references(self, refs=None):
        import worksheet
        _, header, rows = next(x for x in worksheet.sections(self.result, self.ws, refs)
                               if x[0] == "References appendix")
        return [dict(zip(header, row)) for row in rows]

    def test_the_price_and_the_total_are_not_rescaled(self):
        import openpyxl
        import worksheet
        wb = openpyxl.load_workbook(io.BytesIO(
            worksheet.to_xlsx(self.result, self.ws, None)), data_only=True)
        row = next(r for r in wb["OPCC"].iter_rows() if r[1].value == "Public test item")
        self.assertEqual(row[4].value, self.start)
        self.assertAlmostEqual(row[5].value, self.start * 10)
        self.assertIn("Same-item price from 3 earlier projects", row[6].value)
        self.assertNotIn("Stale model P70", row[6].value)
        for p in self.history["references"]:
            self.assertIn(p["date"], row[6].value)
        summary = {r[0].value: r[1].value for r in wb["Summary"].iter_rows() if r[0].value}
        self.assertIn("earlier city bids of the same item", summary["Prices start from"])
        self.assertNotIn("P70", summary["Prices start from"])
        self.assertAlmostEqual(summary["Project Total"], self.start * 10 + 500)
        self.assertEqual(summary["Expected low bid (P50) with your prices"], 1500)
        self.assertEqual(summary["Recommended OPCC (P70) with your prices"], 1700)
        self.assertEqual(summary["P80 baseline with your prices"], 1900)
        headers = [c.value for c in wb["Lines"][2]]
        self.assertIn("Model P50 historical accuracy", headers)
        line = next(r for r in wb["Lines"].iter_rows(min_row=3) if r[1].value == "Public test item")
        self.assertEqual(line[headers.index("Historical starting $/unit")].value, self.start)
        self.assertEqual(line[headers.index("Your $/unit")].value, self.start)
        self.assertEqual(line[headers.index("History evidence")].value, "How the price comes from them.")

    def test_the_saved_projects_survive_missing_or_changed_references(self):
        import copy
        selected = self.history["references"]
        other_item = dict(selected[0], item="Different pay item")
        refs = {"lines": [{"row_id": "a", "picks": [copy.deepcopy(selected[0]), other_item]}]}
        for current, n in ((None, 3), (refs, 4)):
            with self.subTest(references_available=bool(current)):
                by = self.references(current)
                self.assertEqual(len(by), n)
                self.assertEqual([r["Reference key"] for r in by[:3]], [p["key"] for p in selected])
                for original, saved in zip(selected, by):
                    self.assertEqual(saved["Median bid $/unit"], original["median_unit"])
                    self.assertEqual(saved["Median $/unit at this bid's year and quantity"],
                                     original["adjusted_median"])
                    self.assertEqual(saved["Inflation factor"], original["escalation"])
                    self.assertEqual(saved["Quantity factor"], original["quantity_factor"])
                    self.assertEqual(saved["source_url"], original["source"]["url"])
                if current:
                    self.assertEqual(by[-1]["Their item (as bid)"], "Different pay item")

    def test_a_line_without_a_starting_price_says_why(self):
        import worksheet
        self.history.update(status="ineligible", unit_price=None, references=[],
                            reason="Your price: no earlier city bid of the same item.")
        self.ws["lines"][0].update(your_unit=None, raw=None)
        t = worksheet.totals(self.result, self.ws)
        self.assertEqual(t["your_opcc"], 500.0)
        self.assertEqual(t["missing"], ["a"])
        self.assertEqual(self.references(), [{"Item": "(none)"}])
        self.assertIn("no earlier city bid", worksheet.price_source(self.ws["lines"][0]))

    def test_rounding_does_not_change_the_saved_starting_price(self):
        import worksheet
        self.ws["round"] = "up"
        self.ws["lines"][0]["your_unit"] = 90.0
        self.result["lines"] += [
            {"row_id": "c", "description": "No price yet", "status": "unpriced",
             "quantity": 1, "unit_price_p50": None},
            {"row_id": "d", "description": "Fixed allowance", "status": "owner_set",
             "quantity": 1, "fixed_amount": 25},
            {"row_id": "e", "description": "Hand-entered price", "status": "priced",
             "quantity": 2, "unit_price_p50": 100}]
        self.ws["lines"] += [{"row_id": "c", "src": "", "your_unit": None},
                             {"row_id": "d", "src": "owner-set"},
                             {"row_id": "e", "src": "you", "your_unit": 12.3456}]
        t = worksheet.totals(self.result, self.ws)
        self.assertAlmostEqual(t["your_opcc"], 900 + 500 + 25 + 2 * 12.3456)
        self.assertEqual(t["missing"], ["c"])
        self.assertEqual(self.ws["lines"][0]["history_price"]["unit_price"], self.start)
        for basis in ("p50", "p70", "p80"):
            self.assertIn(basis.upper(), worksheet.price_basis_label(self.result, {"basis": basis}))

    def test_nested_history_numbers_reject_bool_and_nonfinite_text(self):
        for field, value in (("adjusted_median", True), ("escalation", "Infinity")):
            with self.subTest(field=field):
                snapshot = {"history_price": {"references": [{field: value}]}}
                with self.assertRaises(app.ApiError) as raised:
                    app._validate_worksheet_export_numbers({}, {"lines": [snapshot]})
                self.assertEqual(raised.exception.status, 400)


class Http(unittest.TestCase):
    """The real server on a socket: upload, classify, estimate, static."""

    @classmethod
    def setUpClass(cls):
        cls.srv = app.make_server("127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _req(self, path, data=None, ctype="application/json"):
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_upload_classify_estimate(self):
        text = ("Item No.,Description,Quantity,Unit\r\n"
                "1,Mobilization,1,LS\r\n"
                "2,Unclassified Channel Excavation,\"4,200\",CY\r\n"
                "3,\"Grouted Rock Riprap, 18\"\" thick\",2600,SY\r\n")
        b = "----t%d" % os.getpid()
        body = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                "filename=\"Créek take-off.csv\"\r\nContent-Type: "
                "text/csv\r\n\r\n" % b).encode("utf-8") + \
            text.encode("utf-8") + ("\r\n--%s--\r\n" % b).encode()
        st, _, out = self._req("/api/takeoff/file", body,
                               "multipart/form-data; boundary=" + b)
        self.assertEqual(st, 200, out[:300])
        lines = json.loads(out)["lines"]
        self.assertEqual([l["quantity"] for l in lines], [1.0, 4200.0, 2600.0])
        read(lines)
        st, _, out = self._req("/api/estimate", json.dumps(
            {"n_bidders": 4, "bid_date": "2026-03-02", "items": lines}).encode())
        self.assertEqual(st, 200, out[:300])
        r = json.loads(out)
        self.assertTrue(r["headline"]["p50"] > 0)

    def test_static_and_traversal(self):
        st, h, out = self._req("/")
        self.assertEqual(st, 200)
        self.assertIn(b"DFW Municipal OPCC", out)
        self.assertIn("no-store", h["Cache-Control"])
        for p in ("/../app.py", "/%2e%2e/app.py", "/static/../../shared/"):
            st, _, _ = self._req(p)
            self.assertEqual(st, 404, p)
        st, _, _ = self._req("/api/nothing-here")
        self.assertEqual(st, 404)

    def test_every_reply_carries_the_build_stamp(self):
        # the reload notice: the page compares this with the stamp it loaded
        # with (owner, 2026-11-29)
        for path in ("/", "/app.js", "/api/status", "/api/nothing-here"):
            with self.subTest(path=path):
                st, h, out = self._req(path)
                self.assertEqual(h["X-App-Build"], app.BUILD)
        st, h, out = self._req("/api/status")
        self.assertEqual(json.loads(out)["build"], app.BUILD)


# ===========================================================================
class AsOfBidDate(unittest.TestCase):
    """A past bid date is priced as the back-test prices a letting: only bids
    dated before it (owner, 2026-11-29: "it would reference its own price --
    an estimate made with the answer in hand"; with no earlier history a line
    has no price and is the user's). The prices: test_city.py."""

    def test_the_result_says_whether_the_history_has_reached_the_date(self):
        latest = ENG.tab.latest
        self.assertEqual(estimate(CREEK, bid_date=latest)["as_of"], latest)
        self.assertIsNone(estimate(CREEK, bid_date="2027-01-04")["as_of"])

    def test_the_page_says_so(self):
        js = _js()
        self.assertIn("'prices from bids before ' + r.as_of", js)
        self.assertIn("Priced as of your bid date: only bids before ", js)


# ===========================================================================
class ReloadNotice(unittest.TestCase):
    """A tab left open across an update is told to reload (owner,
    2026-11-29: an old page asked for fewer of "your prices")."""

    def test_stamp_is_short_hex_and_follows_the_code(self):
        self.assertRegex(app.BUILD, r"^[0-9a-f]{12}$")
        self.assertEqual(app._build_stamp(), app.BUILD)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "app.js"), "w") as fh:
                fh.write("one")
            with mock.patch.object(app, "STATIC_DIR", d):
                a = app._build_stamp()
                with open(os.path.join(d, "app.js"), "w") as fh:
                    fh.write("two")
                b = app._build_stamp()
                self.assertEqual(app._build_stamp(), b)
            self.assertNotEqual(a, b)

    def test_every_line_offers_both_models(self):
        # owner, 2026-11-29: with P70 chosen for the worksheet a line can
        # still take the P50 model, and the reverse; the pick stays when the
        # choice above changes, and follows the current estimate's price
        js = open(os.path.join(WEB, "static", "app.js"), encoding="utf-8").read()
        picks = js[js.index("function wsPicks(l)"):js.index("function wsSource(l, w)")]
        self.assertIn("for (const basis of ['p50', 'p70'])", picks)
        self.assertNotIn("[worksheetBasis()]", picks)
        basis = js[js.index("function setBasis(b)"):js.index("function useTakeoffAssumption")]
        self.assertNotIn("'model_p50', 'model_p70', 'model_p80'].includes(w.src)", basis)
        self.assertIn("w.src = pk.v === 'model_' + worksheetBasis() ? 'model' : pk.v;", js)
        self.assertIn("} else if (w.src === 'model_p50' || w.src === 'model_p70') {", js)
        self.assertIn("function otherModelNote(r)", js)

    def test_every_request_of_the_page_names_its_opening(self):
        # owner, 2026-12-17: what DeepSeek answers is kept for one opening of the page only
        js = open(os.path.join(WEB, "static", "app.js"), encoding="utf-8").read()
        self.assertIn("opts.headers = Object.assign({ 'X-Opening': OPENING }, opts.headers);", js)
        self.assertEqual(js.count("fetch("), js.count("'X-Opening'"))       # the other request (the export) sends it too
        opening = js[js.index("const OPENING"):js.index("async function api(")]
        self.assertNotRegex(opening, r"Storage|cookie")                      # in the page's memory only
        self.assertIn("if (!(await stillMatched())) return;", js)

    def test_page_reads_the_stamp_and_offers_a_reload(self):
        js = open(os.path.join(WEB, "static", "app.js"), encoding="utf-8").read()
        self.assertIn("noteBuild(r.headers.get('X-App-Build'))", js)
        self.assertIn("function showReloadBar()", js)
        self.assertIn("window.location.reload()", js)
        self.assertIn("'visibilitychange'", js)
        css = open(os.path.join(WEB, "static", "style.css"), encoding="utf-8").read()
        self.assertIn(".reload-bar", css)


# ===========================================================================
class TakeoffTemplate(unittest.TestCase):
    """2026-11-21 (user): a blank Excel takeoff to download, fill in and
    paste back (or upload), laid out like the OPCC it becomes ("the same
    format as the output, just not filled in"). It must read back exactly,
    by both paths."""

    # item no., description, units, quantity, total cost (an allowance's
    # printed amount only)
    ROWS = [("101", "Mobilization", "LS", 1, None),
            ("102", "Unclassified Channel Excavation", "CY", 4200, None),
            ("103", "Grouted Rock Riprap, 18 inch", "SY", 2600, None),
            ("104", "Testing Allowance", "LS", 1, 25000),
            ("105", "Owner's Contingency Allowance", "LS", 1, None)]
    WANT = [("101", "Mobilization", "LS", 1.0, None),
            ("102", "Unclassified Channel Excavation", "CY", 4200.0, None),
            ("103", "Grouted Rock Riprap, 18 inch", "SY", 2600.0, None),
            ("104", "Testing Allowance", "LS", 1.0, 25000.0),
            ("105", "Owner's Contingency Allowance", "LS", 1.0, None)]

    @classmethod
    def setUpClass(cls):
        st, ct, cls.data, hdr = app.dispatch(
            "GET", "/api/takeoff/template.xlsx", {}, b"")
        cls.status, cls.ctype, cls.hdr = st, ct, hdr
        cls.dir = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    @staticmethod
    def got(parse):
        return [(l["item_no"], l["description"], l["unit"], l["quantity"],
                 l["amount"]) for l in parse["lines"]]

    def filled(self):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(self.data))
        ws = wb.active
        first = exporter.TEMPLATE_HEAD_ROW + 1
        for k, (no, desc, unit, qty, amt) in enumerate(self.ROWS):
            for j, v in ((1, no), (2, desc), (3, unit), (4, qty), (6, amt)):
                if v is not None:
                    ws.cell(row=first + k, column=j, value=v)
        return wb

    def test_it_downloads_as_one_sheet_laid_out_like_the_opcc(self):
        import openpyxl
        import worksheet
        self.assertEqual(self.status, 200)
        self.assertIn("spreadsheetml", self.ctype)
        self.assertIn('attachment; filename="takeoff_template.xlsx"',
                      self.hdr["Content-Disposition"])
        wb = openpyxl.load_workbook(io.BytesIO(self.data))
        self.assertEqual(wb.sheetnames, ["Takeoff"])
        ws = wb.active
        # the OPCC's title, project block, heading and columns
        self.assertEqual(ws["A1"].value, worksheet.OPCC_TITLE)
        self.assertEqual([ws["D3"].value, ws["D4"].value, ws["D5"].value],
                         ["DATE:", "PREPARED BY:", "PROJECT NO.:"])
        self.assertEqual(ws["A7"].value, "ESTIMATED QUANTITIES")
        head = exporter.TEMPLATE_HEAD_ROW
        self.assertEqual([c.value for c in ws[head]][:6], exporter.TEMPLATE_HEADER)
        self.assertEqual(exporter.TEMPLATE_HEADER, worksheet.OPCC_HEADER[:6])
        self.assertFalse(ws.sheet_view.showGridLines)
        b = ws.cell(row=head + 5, column=3).border
        self.assertEqual([b.left.style, b.right.style, b.top.style, b.bottom.style], ["thin"] * 4)
        # the OPCC's serif title, gray band and US Letter paper
        self.assertEqual(ws["A1"].font.name, "Times New Roman")
        self.assertEqual(ws["A7"].fill.fgColor.rgb[-6:], "BFBFBF")
        self.assertEqual(str(ws.page_setup.paperSize), "1")
        kinds = sorted(dv.type for dv in ws.data_validations.dataValidation)
        self.assertEqual(kinds, ["decimal", "decimal", "list"])
        self.assertIsNone(app.pm.blocked("GET", "/api/takeoff/template.xlsx"))

    def test_a_filled_template_brings_its_project_block(self):
        """2026-11-21 (user): the template's project name, project no. and
        prepared by head the worksheet and the export without retyping."""
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(self.data))
        ws = wb.active
        ws["A3"] = "City of Example\nCreek Bank Repair"
        ws["F4"] = "AB"
        ws["F5"] = "Bid 26-001"
        head = exporter.TEMPLATE_HEAD_ROW
        for k, (d, u, q) in enumerate((("Mobilization", "LS", 1), ("Grouted Rock Riprap", "SY", 900))):
            ws.cell(row=head + 1 + k, column=1, value=k + 1)
            ws.cell(row=head + 1 + k, column=2, value=d)
            ws.cell(row=head + 1 + k, column=3, value=u)
            ws.cell(row=head + 1 + k, column=4, value=q)
        p = os.path.join(self.dir, "filled.xlsx")
        wb.save(p)
        r = takeoff.from_file(p, "filled.xlsx").to_dict()
        self.assertEqual(len(r["lines"]), 2)
        self.assertEqual(r["project"], {"name": "City of Example \u2013 Creek Bank Repair",
                                        "prepared_by": "AB", "project_no": "Bid 26-001"})
        blank = takeoff.from_file(self._blank(), "t.xlsx").to_dict()
        self.assertEqual(blank["project"], {})            # "(project name)" is not a name

    def _blank(self):
        p = os.path.join(self.dir, "blank2.xlsx")
        with open(p, "wb") as fh:
            fh.write(self.data)
        return p

    def test_blank_reads_as_nothing_not_as_unreadable_rows(self):
        p = os.path.join(self.dir, "blank.xlsx")
        with open(p, "wb") as fh:
            fh.write(self.data)
        r = takeoff.from_file(p, "takeoff_template.xlsx").to_dict()
        self.assertEqual((len(r["lines"]), r["n_unread"]), (0, 0))

    def test_filled_in_reads_back_by_upload_and_by_paste(self):
        wb = self.filled()
        p = os.path.join(self.dir, "filled.xlsx")
        wb.save(p)
        self.assertEqual(self.got(takeoff.from_file(p, "filled.xlsx").to_dict()), self.WANT)
        # what Excel copies: tab-separated, numbers as displayed
        def cell(v, j):
            return "" if v is None else ("{:,.2f}".format(v) if j >= 4 else
                                         "{:,}".format(v) if j == 3 else str(v))
        rows = "\n".join("\t".join(cell(v, j) for j, v in enumerate((no, d, u, q, None, a)))
                         for no, d, u, q, a in self.ROWS)
        paste = "\t".join(exporter.TEMPLATE_HEADER) + "\n" + rows
        self.assertEqual(self.got(takeoff.from_text(paste).to_dict()), self.WANT)
        # select-all of the whole sheet: the title, the project block and the
        # notes beside them come along and are skipped
        ws = wb.active
        last = exporter.TEMPLATE_HEAD_ROW + len(self.ROWS)
        whole = "\n".join("\t".join(cell(c.value, j) if j in (3, 4, 5) and isinstance(c.value, (int, float))
                                     else ("" if c.value is None else str(c.value))
                                     for j, c in enumerate(r[:8]))
                          for r in ws.iter_rows(min_row=1, max_row=last))
        r = takeoff.from_text(whole).to_dict()
        self.assertEqual((self.got(r), r["n_unread"]), (self.WANT, 0))


class TakeoffParsing(unittest.TestCase):
    """ingest/takeoff.py -- unchanged, still the input path."""

    def test_total_rows_are_dropped(self):
        for s in ("TOTAL BASE BID", "Total", "SUBTOTAL ALT #1", "GRAND TOTAL",
                  "BASE BID TOTAL", "Alternate 1 Total", "Bid Schedule",
                  "SCHEDULE OF ITEMS", "Summary", "Part II", "Division 2",
                  "Page 3", "Continued", "Amount in Words"):
            with self.subTest(s=s):
                self.assertTrue(takeoff._is_not_item(s))

    def test_real_items_containing_total_words_are_kept(self):
        """"Total Station Survey Equipment" is a real surveying pay item."""
        for s in ("Total Station Survey Equipment",
                  "Bidder Supplied Fill Material", "Mobilization",
                  "Concrete Sidewalk, 4 inch", "Grouted Rock Riprap, 18 inch",
                  "Clearing and Grubbing"):
            with self.subTest(s=s):
                self.assertFalse(takeoff._is_not_item(s))

    def test_tab_separated_paste(self):
        p = takeoff.from_text(
            "Mobilization\tLS\t1\n"
            "Unclassified Channel Excavation\tCY\t4,200\n"
            "Grouted Rock Riprap, 18 inch\tSY\t2,600\n")
        self.assertEqual(len(p.lines), 3)
        self.assertEqual(p.lines[1].quantity, 4200.0)

    def test_csv_with_item_numbers_and_quoted_commas(self):
        p = takeoff.from_text(
            "Item No.,Description,Quantity,Unit\n"
            "103,Clearing and Grubbing,\"1,745\",SY\n"
            "112,\"12\"\" Gabion Mattress\",108,CY\n")
        self.assertEqual([(l.item_no, l.quantity) for l in p.lines],
                         [("103", 1745.0), ("112", 108.0)])
        self.assertIn("Gabion", p.lines[1].description)

    def test_common_header_layouts_all_parse(self):
        """A bare "Item" column once stole the description role and the
        takeoff came back EMPTY with no error."""
        layouts = [
            ["Item", "Description", "Unit", "Quantity", "Unit Price"],
            ["Item No.", "Description", "Unit", "Est. Quantity", "Unit Price"],
            ["ITEM", "DESCRIPTION", "UNIT", "QTY", "UNIT COST", "AMOUNT"],
            ["No.", "Bid Item Description", "UOM", "Plan Qty"],
            ["#", "Item Description", "U/M", "Quantity"],
            ["Description", "Unit", "Qty"],
        ]
        fill = {"desc": "Unclassified Channel Excavation", "unit": "CY",
                "qty": "4,200", "item_no": "1", "price": "85.00"}
        for header in layouts:
            with self.subTest(header=header):
                _, cmap = takeoff._find_header([header])
                row = [fill.get(next((k for k, v in cmap.items() if v == j),
                                     "?"), "x") for j in range(len(header))]
                p = takeoff._lines_from_grid([header, row], "t.xlsx", "test")
                self.assertEqual(len(p.lines), 1)
                self.assertEqual(p.lines[0].quantity, 4200.0)

    def test_price_column_is_never_read_as_quantity(self):
        grid = [["Item", "Description", "Unit", "Quantity", "Unit Price"],
                ["1", "Unclassified Channel Excavation", "CY", "4200", "85.00"]]
        p = takeoff._lines_from_grid(grid, "t.xlsx", "test")
        self.assertEqual(p.lines[0].quantity, 4200.0)

    def test_missing_unit_or_quantity_is_flagged_not_dropped(self):
        p = takeoff.from_text("Some Mystery Item With No Numbers At All\n")
        self.assertEqual(len(p.lines), 1)
        self.assertEqual(p.lines[0].confidence, "low")

    def test_empty_input(self):
        p = takeoff.from_text("")
        self.assertEqual(p.lines, [])
        self.assertTrue(p.notes)


# ===========================================================================
class OCRGate(unittest.TestCase):
    """Images must fail loudly, never invent line items."""

    def test_reports_unavailable_without_an_engine(self):
        from ingest import ocr
        if upstream.OCR_AVAILABLE:
            self.skipTest("a real OCR engine is installed")
        self.assertFalse(ocr.available())
        with self.assertRaises(ocr.OCRUnavailable):
            ocr.extract_words("nope.png")

    def test_contract_violation_is_caught(self):
        from ingest import ocr
        for bad in ({"text": "x"}, {"x0": 1, "x1": 2, "top": 3}, "a string"):
            with self.subTest(bad=bad):
                with self.assertRaises(ocr.OCRContractError):
                    ocr._coerce(bad)


# ===========================================================================
class IntakeAssist(unittest.TestCase):
    """/api/classify says why a line that was not read well should be
    checked."""

    def classify(self, *lines):
        st, r = api("POST", "/api/classify", {"lines": list(lines)})
        self.assertEqual(st, 200, r)
        return r["lines"]

    def codes(self, **line):
        c, = self.classify(dict({"row_id": "a", "description": "Block Sod, Bermuda",
                                 "unit": "SY", "quantity": 900}, **line))
        self.assertEqual(c["intake"]["low"], bool(c["intake"]["reasons"]))
        return [x["code"] for x in c["intake"]["reasons"]]

    def test_a_clean_line_is_not_flagged(self):
        self.assertEqual(self.codes(), [])

    def test_missing_or_odd_units_and_quantities_are_reasons(self):
        self.assertEqual(self.codes(unit="", quantity=None), ["no_unit", "no_quantity"])
        self.assertEqual(self.codes(unit="ZZZ"), ["unknown_unit"])
        self.assertEqual(self.codes(unit="EA", quantity=2.5), ["odd_quantity"])
        self.assertEqual(self.codes(description="Mobilization", unit="LS", quantity=5200),
                         ["odd_quantity"])
        self.assertEqual(self.codes(description="Mobilization", unit="LS", quantity=1), [])

    def test_the_readers_own_doubt_is_a_reason(self):
        self.assertEqual(self.codes(confidence="low", issues=["two numbers in one cell"]),
                         ["reader_unsure"])
        self.assertEqual(self.codes(issues=["assumed LS, quantity 1"]), ["assumed"])


# ===========================================================================
class FullBidTab(unittest.TestCase):
    """The whole bid of a letting: public rows only, totals as the panel's."""

    @classmethod
    def setUpClass(cls):
        ENG.tabs.ensure()
        pools = sorted(x.project for x in ENG.panel.lettings)
        step = max(1, len(pools) // 12)
        cls.sample = pools[::step][:12]
        cls.sample += [k for k in sorted(ENG.tab.dates) if "Hunterwood" in k][:1]

    def test_the_view_never_contains_an_internal_row(self):
        city, other = letting_keys()
        for pk in self.sample + sorted(city & other)[:10]:
            with self.subTest(project=pk):
                rows = ENG.tabs.rows(pk)
                self.assertTrue(rows)
                self.assertEqual({(r["source_set"], r["source"], r["project_key"]) for r in rows},
                                 {("external", "city_bidtab", pk)})
                v = ENG.tabs.view(pk, ENG)
                self.assertTrue(v["public_only"])
                self.assertEqual(v["n_rows"], len(rows))
        # a letting with no public city row has no view and no HTTP answer
        self.assertFalse(set(ENG.tabs.keys()) & (other - city))
        for i, pk in enumerate(sorted(other - city)[:5]):
            with self.subTest(other=i):
                self.assertIsNone(ENG.tabs.view(pk, ENG))
                st, _ = api("GET", "/api/letting?key=" + urllib.parse.quote(pk))
                self.assertEqual(st, 404)

    def test_bidder_totals_equal_the_panels(self):
        checked = 0
        for pk in self.sample:
            v = ENG.tabs.view(pk, ENG)
            cl = v["classes"]
            if cl["competition_class"] != ["competitive"] or \
                    cl["project_kind"] != ["construction"] or \
                    "uneven_proposal" in cl["price_basis"]:
                continue
            got = sorted(b["total"] for b in v["bidders"] if b["priced_lines"])
            want = ENG.panel.totals[pk]
            with self.subTest(project=v["project"]):
                self.assertEqual(len(got), len(want))
                for a, b in zip(got, want):
                    self.assertAlmostEqual(a, b, delta=max(0.01, 1e-9 * abs(b)))
                low = [b for b in v["bidders"] if b["low"]]
                self.assertEqual(len(low), 1)
                # extended amounts add up to each bidder's total
                for k, b in enumerate(v["bidders"]):
                    s = sum(ln["prices"][k]["amount"] or 0 for ln in v["lines"]
                            if ln["prices"][k])
                    self.assertAlmostEqual(s, b["total"], delta=0.01)
            checked += 1
        self.assertGreaterEqual(checked, 5)

    def test_http_view_and_csv(self):
        pk = self.sample[0]
        st, v = api("GET", "/api/letting?key=" + urllib.parse.quote(pk))
        self.assertEqual(st, 200)
        self.assertEqual(v["key"], pk)
        self.assertTrue(v["lines"] and v["bidders"])
        st, ct, data, hdr = app.dispatch(
            "GET", "/api/letting/csv?key=" + urllib.parse.quote(pk))
        self.assertEqual(st, 200)
        self.assertIn("text/csv", ct)
        self.assertTrue(hdr["Content-Disposition"].startswith("attachment"))
        text = data.decode("utf-8-sig")
        self.assertIn("Full bid tabulation", text)
        self.assertIn("public rows only", text)
        st, _ = api("GET", "/api/letting?key=no-such-letting")
        self.assertEqual(st, 404)

    def test_engineers_estimate_is_labelled_and_never_an_input(self):
        ee = None
        for pk in sorted(ENG.tabs.keys())[:400]:
            v = ENG.tabs.view(pk, ENG)
            if v and v["engineer_estimate"]:
                ee = v
                break
        if ee is None:
            self.skipTest("no public tab with a printed engineer's estimate "
                          "in the first 400 lettings")
        self.assertIn("never an input", ee["engineer_estimate"]["label"])
        self.assertFalse(any(b["name"].lower().startswith("engineer")
                             for b in ee["bidders"]))

    def test_the_source_file_endpoint_stays_inside_data_external(self):
        local = None
        for pk in self.sample + sorted(ENG.tabs.keys()):
            src = ENG.sources.get(pk)
            if src["local_path"]:
                local = src
                break
        if local is None and not os.path.isdir(os.path.join(ROOT, "data", "external")):
            self.skipTest("no source documents in this checkout (it runs on the public bundle)")
        self.assertIsNotNone(local)
        st, ct, data, hdr = app.dispatch(
            "GET", "/api/source-file?path=" + urllib.parse.quote(local["local_path"]))
        self.assertEqual(st, 200)
        self.assertEqual(hdr.get("X-Content-Type-Options"), "nosniff")
        if local["local_path"].lower().endswith(".pdf"):
            self.assertEqual(ct, "application/pdf")
            self.assertTrue(hdr["Content-Disposition"].startswith("inline"))
            self.assertTrue(data.startswith(b"%PDF"))
        top = sorted(f for f in os.listdir(os.path.join(ROOT, "data"))
                     if f.lower().endswith((".pdf", ".xlsx")))
        bad = ["external/../" + f for f in top[:3]] + top[:3] + [
            "external/../clean/master_panel.csv", "../web/.inbox",
            "external/../../web/.cache", "/etc/passwd",
            "external/" + "../" * 6 + "etc/passwd",
            local["local_path"].replace("external/", "external/./", 1),
            "external/_manifest_for_parsing.csv"]
        for rel in bad:
            with self.subTest(path=rel[:40]):
                st, _, _, _ = app.dispatch(
                    "GET", "/api/source-file?path=" + urllib.parse.quote(rel))
                self.assertEqual(st, 404)


# ===========================================================================
class SourceLinksShown(unittest.TestCase):
    """Every project shown carries its public page when one is recorded."""

    @classmethod
    def setUpClass(cls):
        import lettings
        # the links the page itself uses: a working copy's harvest manifests,
        # or the public bundle's own links where there are no manifests
        cls.links = lettings.SourceLinks().links()
        cls.req = request(public_schedule("Hunterwood"), 5, "2025-10-09")
        read(cls.req["items"], "2025-10-09")

    def _check(self, src, pk):
        f = pk.split("::")[0]
        link = self.links.get(f)
        if link:
            self.assertEqual(src["url"], link["url"])
            self.assertTrue(src["label"].startswith("Source page: " + src["host"]))
        if src["url"]:
            self.assertTrue(src["url"].startswith(("http://", "https://")))
        else:
            self.assertEqual(src["no_url_note"], "no public link recorded")
        return bool(link)

    def test_every_reference_with_a_manifest_url_renders_that_url(self):
        with_url = n = 0
        for it in self.req["items"]:
            rr = ENG.references(self.req, it["row_id"])
            for x in rr.get("references") or []:
                n += 1
                with_url += self._check(x["source"], x["key"])
        self.assertGreater(n, 20)
        self.assertGreater(with_url, 0)

    def test_the_page_links_only_http_and_its_own_api(self):
        with open(os.path.join(WEB, "static", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        hrefs = re.findall(r"href:\s*([^,}]+)", js)
        self.assertTrue(hrefs)
        for h in hrefs:
            h = h.strip()
            with self.subTest(href=h[:50]):
                # a checked http(s) URL, the UI's own API, an in-page anchor,
                # or a file the page itself just made (an export download)
                self.assertTrue(h in ("url", "mirror") or h.startswith(
                    ("'/api/", "'#'", "URL.createObjectURL(")), h)
        self.assertIn("const url = safeHttp(src.url);", js)
        self.assertRegex(js, r"function safeHttp\(u\) \{ return /\^https\?:")

    def test_exports_carry_source_url_columns(self):
        name = "Line references (top 5 per line)"
        r = dict(ENG.estimate(self.req), top_references=ENG.top_references(self.req))
        head, rows = {n: (h, x) for n, h, x in exporter.sections(app._clean(r))}[name]
        self.assertEqual(head[-2:], ["source_url", "mirror_url"])
        urls = [row[-2] for row in rows if row[-2]]
        # the mirror column is blank or a link into the public data repository
        mirrors = [row[-1] for row in rows if row[-1]]
        self.assertTrue(urls)
        self.assertTrue(all(m.startswith("https://github.com/grintCactus/texas-public-works-bid-tabs/") for m in mirrors))
        self.assertTrue(all(u.startswith(("http://", "https://")) for u in urls))


# ===========================================================================
class Worksheet(unittest.TestCase):
    """The OPCC worksheet: the estimator's prices next to the model's --
    output only, saved under web/.local/worksheets, exported with sources."""

    @classmethod
    def setUpClass(cls):
        cls.req = request(CREEK)
        read(CREEK)
        cls.result = app._clean(ENG.estimate(cls.req))

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"BID_UI_WORKSHEETS": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir)

    def ws(self, factor=1.0, contingency=None):
        return {"contingency_pct": contingency, "project_name": "Creek test",
                "lines": [{"row_id": l["row_id"],
                           "your_unit": (l["unit_price_p50"] or 0) * factor
                           if l["unit_price_p50"] else None,
                           "src": "you", "src_label": "your price",
                           "note": "test note %s" % l["row_id"]}
                          for l in self.result["lines"]]}

    def test_reference_ranges_are_the_lines_references(self):
        st, x = api("POST", "/api/worksheet/refs", {"request": self.req})
        self.assertEqual(st, 200, x)
        by = {v["row_id"]: v for v in x["lines"]}
        checked = 0
        for it in CREEK:
            refs = ENG.references(self.req, it["row_id"])["references"]
            v = by[it["row_id"]]
            self.assertEqual(v["n_refs"], len(refs))
            prices = sorted(r["adjusted_unit"] for r in refs)
            if not prices:
                self.assertIsNone(v["range"])
                continue
            self.assertAlmostEqual(v["range"]["low"], prices[0])
            self.assertAlmostEqual(v["range"]["high"], prices[-1])
            self.assertAlmostEqual(v["range"]["median"], statistics.median(prices))
            self.assertEqual(v["latest"]["date"], max(r["date"] for r in refs))
            for pk in v["picks"]:
                self.assertTrue(pk["source"]["url"] == "" or
                                pk["source"]["url"].startswith(("http://", "https://")))
            checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_totals_are_recomputed_on_the_server(self):
        import worksheet
        t = worksheet.totals(self.result, self.ws(1.1, 5))
        want = sum(l["unit_price_p50"] * 1.1 * l["quantity"]
                   for l in self.result["lines"] if l["unit_price_p50"])
        self.assertAlmostEqual(t["subtotal"], want, places=4)
        self.assertAlmostEqual(t["your_opcc"], want * 1.05, places=4)
        # your prices come first (2026-11-29): each priced line's model
        # amount is replaced by yours on the model's side too
        own = sum(l["amount_p50"] if l.get("amount_p50") is not None
                  else l["unit_price_p50"] * l["quantity"]
                  for l in self.result["lines"]
                  if l["status"] == "priced" and l["unit_price_p50"])
        m50 = self.result["headline"]["p50"] - own + want
        self.assertAlmostEqual(t["model_p50"], m50, places=4)
        self.assertAlmostEqual(t["vs_p50"]["amount"], want * 1.05 - m50, places=4)
        self.assertAlmostEqual(t["suggested_contingency_pct"], 100 * (
            self.result["headline"][exporter.recommended_basis(self.result)]
            / self.result["headline"]["p50"] - 1))

    def test_a_contingency_share_follows_your_own_line_amounts(self):
        """2026-11-21: a contingency line given as a share (picked from a
        list) sits below the subtotal and is that share of YOUR subtotal
        (every other line, allowances included); in the model's P50 it is the
        share of the model's subtotal. Subtotal, contingency, total."""
        import worksheet
        cont = item("Owner's Contingency Allowance", "LS", 1, 99)
        cont["amount_pct"] = 15
        allow = item("Testing Allowance", "LS", 1, 98, amount=25000.0)
        req = dict(self.req, items=CREEK + [allow, cont])
        res = app._clean(ENG.estimate(req))
        ln = res["lines"][-1]
        self.assertEqual(ln["status"], "owner_set")
        self.assertTrue(ln["below_subtotal"])
        self.assertFalse(res["lines"][-2]["below_subtotal"])     # the allowance
        self.assertEqual(ln["amount_from_pct"]["pct"], 15.0)
        for factor in (1.0, 1.3):
            with self.subTest(factor=factor):
                ws = {"contingency_pct": 5, "lines": [
                    {"row_id": l["row_id"], "src": "you",
                     "your_unit": (l["unit_price_p50"] or 0) * factor
                     if l["unit_price_p50"] else None}
                    for l in res["lines"]]}
                t = worksheet.totals(res, ws)
                items_ = sum(a for l, w, a in t["rows"] if a is not None)
                self.assertNotIn(ln["row_id"], [l["row_id"] for l, w, a in t["rows"]])
                (bl, bw, mine), = t["below"]
                self.assertEqual(bl["row_id"], ln["row_id"])
                self.assertAlmostEqual(t["subtotal"], items_, places=4)
                self.assertAlmostEqual(mine, 0.15 * t["subtotal"], places=4)
                self.assertAlmostEqual(t["schedule_contingency"], mine, places=4)
                self.assertAlmostEqual(t["contingency"], 0.05 * t["subtotal"], places=4)
                self.assertAlmostEqual(t["your_opcc"], t["subtotal"] * 1.20, places=4)
                self.assertAlmostEqual(t["owner_set"], 25000.0, places=4)
        # the export shows SUBTOTAL, the contingency, TOTAL below the items
        body = {"result": res, "request": req, "worksheet": ws}
        st, ct, data, hdr = app.dispatch("POST", "/api/worksheet/export/csv",
                                         {"Content-Type": "application/json"},
                                         json.dumps(body).encode())
        self.assertEqual(st, 200)
        text = data.decode("utf-8-sig")
        a = text.index(",SUBTOTAL,")
        b = text.index("15% of the subtotal", a)
        c = text.index(",PROJECT TOTAL,", a)
        self.assertTrue(a < b < c, (a, b, c))
        self.assertIn("Additional construction contingency (5% of the subtotal)", text)
        # and the deliverable sheet: Sub-Total, the contingency line, the
        # additional construction contingency, Project Total
        a = text.index(",Sub-Total,")
        b = text.index("(15% of the sub-total)", a)
        c = text.index(",Additional Construction Contingency (5%),", a)
        d = text.index(",Project Total,", a)
        self.assertTrue(a < b < c < d, (a, b, c, d))
        # a fixed owner-set amount stays at face value, below the subtotal too
        fixed = dict(cont, amount=50000.0)
        fixed.pop("amount_pct")
        res2 = app._clean(ENG.estimate(dict(self.req, items=CREEK + [fixed])))
        t2 = worksheet.totals(res2, {"lines": []})
        self.assertEqual([a for l, w, a in t2["below"]], [50000.0])

    def test_export_has_prices_notes_totals_and_sourced_references(self):
        body = {"result": self.result, "request": self.req, "worksheet": self.ws(1.0, 10)}
        st, ct, data, hdr = app.dispatch("POST", "/api/worksheet/export/csv",
                                         {"Content-Type": "application/json"},
                                         json.dumps(body).encode())
        self.assertEqual(st, 200)
        text = data.decode("utf-8-sig")
        for s_ in ("YOUR OPCC", "Model P50", "Model P80", "Construction contingency %",
                   "test note r1", "References appendix", "source_url",
                   "output only"):
            self.assertIn(s_, text)
        self.assertIn("http", text)
        st, ct, data, hdr = app.dispatch("POST", "/api/worksheet/export/xlsx",
                                         {"Content-Type": "application/json"},
                                         json.dumps(body).encode())
        self.assertEqual(st, 200)
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["OPCC", "Summary", "Lines", "References"])
        head = [c.value for c in wb["References"][2]]
        self.assertEqual(head[-2:], ["source_url", "mirror_url"])
        # the first sheet is the deliverable, laid out as an OPCC is (user,
        # 2026-11-21): a title and project block, then the items with their
        # unit cost source, Sub-Total, Construction Contingency and Project
        # Total as live formulas, and a blank interim-review block. Generic:
        # no firm and no names.
        import worksheet
        ws = dict(self.ws(1.0, 10), prepared_by="AB", project_no="X-1")
        t = worksheet.totals(self.result, ws)
        sh = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, ws, None)))["OPCC"]
        self.assertEqual(sh["A1"].value, worksheet.OPCC_TITLE)
        self.assertEqual((sh["D4"].value, sh["F4"].value), ("PREPARED BY:", "AB"))
        self.assertEqual((sh["D5"].value, sh["F5"].value), ("PROJECT NO.:", "X-1"))
        # printed: columns A-F on a portrait page; G-H (date, source) are notes
        self.assertIn("$F$", str(sh.print_area))
        self.assertEqual(sh.page_setup.orientation, "portrait")
        rows = {c.row: [x.value for x in sh[c.row]] for c in sh["B"] if c.value is not None}
        head = next(r for r, v in rows.items() if v[:len(worksheet.OPCC_HEADER)] == worksheet.OPCC_HEADER)
        items_ = [r for r in range(head + 1, head + 1 + len(t["rows"]))]
        self.assertEqual([sh.cell(row=r, column=2).value for r in items_],
                         [l["description"] for l, w, a in t["rows"]])
        total = 0.0
        for r in items_:
            f = sh.cell(row=r, column=6).value
            if isinstance(f, str):
                self.assertEqual(f, "=D%d*E%d" % (r, r))
                total += sh.cell(row=r, column=4).value * sh.cell(row=r, column=5).value
            elif f is not None:
                total += f
        self.assertAlmostEqual(total, t["subtotal"], places=4)
        lab = {v[1]: r for r, v in rows.items()}
        sub, cc, pt = lab["Sub-Total"], lab["Construction Contingency (10%)"], lab["Project Total"]
        self.assertTrue(sub < cc < pt)
        self.assertEqual(sh.cell(row=sub, column=6).value, "=SUM(F%d:F%d)" % (items_[0], items_[-1]))
        self.assertEqual(sh.cell(row=cc, column=6).value, "=F%d*0.1" % sub)
        self.assertEqual(sh.cell(row=pt, column=6).value, "=F%d+F%d" % (sub, cc))
        # each line's note shows on the OPCC sheet itself, beside its source
        # (user, 2026-11-21: "I added notes and the export showed nothing")
        # the note sits beside the source, outside the printed OPCC (user,
        # 2026-11-21: "notes go where the cost source is, outside the table")
        self.assertEqual(sh.cell(row=head, column=8).value, "Notes")
        self.assertNotIn("Date", worksheet.OPCC_HEADER)        # no date column (user, 2026-11-21)
        self.assertTrue(str(sh.print_area).startswith("'OPCC'!$A$1:$F$"))
        noted = {sh.cell(row=r, column=2).value: sh.cell(row=r, column=8).value for r in items_}
        # the team's look: a heavy frame and interim box, a gray ESTIMATED QUANTITIES band
        self.assertEqual(sh.cell(row=items_[0], column=1).border.left.style, "medium")
        self.assertEqual(sh.cell(row=items_[0], column=6).border.right.style, "medium")
        self.assertEqual(sh["A7"].fill.fgColor.rgb[-6:], "BFBFBF")
        self.assertEqual(noted[t["rows"][0][0]["description"]], "test note %s" % t["rows"][0][0]["row_id"])
        # the interim-review box sits at the bottom right (C-F), below the
        # Project Total, as the team's OPCC places it
        box = next(c.row for c in sh["C"] if c.value == "INTERIM REVIEW ONLY")
        self.assertGreater(box, pt)
        self.assertIn("C%d:F%d" % (box, box), [str(m) for m in sh.merged_cells.ranges])
        self.assertEqual(sh.cell(row=box, column=3).border.top.style, "medium")
        # from Units to Total Cost, line for line as on the team's printout:
        # left-aligned, close together, with "Company" and the firm
        # registration no. to fill in (user, 2026-11-21); no names
        nb = len(worksheet.INTERIM_LINES)
        self.assertEqual([sh.cell(row=box + k, column=3).value for k in range(nb)],
                         list(worksheet.INTERIM_LINES))
        self.assertIn("Company", worksheet.INTERIM_LINES)
        self.assertTrue(any(x.startswith("TBPE Firm Registration No.") for x in worksheet.INTERIM_LINES))
        self.assertEqual({sh.cell(row=box + k, column=3).alignment.horizontal for k in range(nb)}, {"left"})
        self.assertEqual(sh.cell(row=box + nb - 1, column=6).border.bottom.style, "medium")
        self.assertTrue(str(sh.print_area).endswith("$F$%d" % (box + nb - 1)))   # the box closes the frame
        # every formula carries its result too, so a viewer that does not
        # calculate (Quick Look, phone and mail previews) shows the totals,
        # not $0 (user, 2026-11-21: the export was unreadable)
        data = worksheet.to_xlsx(self.result, ws, None)
        vals = openpyxl.load_workbook(io.BytesIO(data), data_only=True)["OPCC"]
        self.assertAlmostEqual(vals.cell(row=sub, column=6).value, t["subtotal"], places=4)
        self.assertAlmostEqual(vals.cell(row=cc, column=6).value, t["contingency"], places=4)
        self.assertAlmostEqual(vals.cell(row=pt, column=6).value, t["your_opcc"], places=4)
        for r in items_:
            if isinstance(sh.cell(row=r, column=6).value, str):
                self.assertAlmostEqual(vals.cell(row=r, column=6).value,
                                       sh.cell(row=r, column=4).value * sh.cell(row=r, column=5).value)
        # the Summary is one page in the OPCC's style (2026-11-21: a plain
        # list read as unusable in Google Sheets): your OPCC, then the model
        summ = openpyxl.load_workbook(io.BytesIO(data))["Summary"]
        self.assertEqual(summ["A1"].value, "OPCC SUMMARY")
        self.assertFalse(summ.sheet_view.showGridLines)
        by = {str(r[0].value): r for r in summ.iter_rows() if r[0].value}
        self.assertAlmostEqual(by["Project Total"][1].value, t["your_opcc"], places=4)
        self.assertAlmostEqual(by["Construction Contingency (10%)"][1].value, t["contingency"], places=4)
        self.assertEqual(by["Project Total"][1].number_format, '"$"#,##0')
        rec = exporter.recommended_basis(self.result)
        vs = by["Recommended OPCC (%s)%s" % (rec.upper(), " with your prices"
                                              if t["your_prices"] else "")]
        self.assertAlmostEqual(vs[2].value, t["vs_" + rec]["amount"], places=4)
        self.assertAlmostEqual(vs[3].value, t["vs_" + rec]["ratio"], places=6)
        self.assertEqual(vs[3].number_format, "+0.0%;-0.0%;0.0%")
        # it prints as the team's printout (user, 2026-11-21: "this feel", on
        # Letter): no lines inside the table or under the totals, serif
        # headings, Letter paper; the gridlines show the cells on screen only
        op = openpyxl.load_workbook(io.BytesIO(data))["OPCC"]
        self.assertTrue(op.sheet_view.showGridLines)
        self.assertFalse(op.print_options.gridLines)
        self.assertEqual(str(op.page_setup.paperSize), "1")           # US Letter
        for name_ in openpyxl.load_workbook(io.BytesIO(data)).sheetnames:
            self.assertEqual(str(openpyxl.load_workbook(io.BytesIO(data))[name_].page_setup.paperSize), "1")
        b = op.cell(row=items_[0], column=3).border
        self.assertEqual([b.left.style, b.right.style, b.top.style, b.bottom.style], [None] * 4)
        self.assertIsNone(op.cell(row=sub, column=6).border.top.style)
        self.assertIsNone(op.cell(row=pt, column=6).border.bottom.style)
        self.assertEqual(op["A1"].font.name, "Times New Roman")
        self.assertEqual(op["A3"].font.name, "Times New Roman")
        self.assertEqual(op["D4"].font.name, "Times New Roman")
        self.assertEqual(op.cell(row=items_[0], column=2).font.name, "Arial")
        # the references: each past project's own item as it was bid -- its
        # words, unit, quantity and prices (user, 2026-11-21)
        refs = app.ENGINE.worksheet_refs(app._plain_request(self.req))
        wb_r = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, ws, refs)))["References"]
        hd = [c.value for c in wb_r[2]]
        for col in ("Project", "Their item (as bid)", "Their unit", "Their quantity",
                    "Low bid $/unit", "Average bid $/unit", "Median bid $/unit", "Bids"):
            self.assertIn(col, hd)
        self.assertEqual(hd[-2:], ["source_url", "mirror_url"])
        body = [[c.value for c in r] for r in wb_r.iter_rows(min_row=3)]
        self.assertTrue(body)
        ix = {h: k for k, h in enumerate(hd)}
        pick0 = next(x for x in refs["lines"] if x["picks"])["picks"][0]
        row0 = next(r for r in body if r[ix["Project"]] == pick0["project"])
        self.assertEqual(row0[ix["Their item (as bid)"]], pick0["item"])
        self.assertAlmostEqual(row0[ix["Their quantity"]], pick0["quantity"])
        self.assertTrue(all(r[ix["Their item (as bid)"]] for r in body))
        # 0%: the contingency row stays, at $0 (as on the page and in the
        # usual OPCC layout)
        ws0 = dict(ws, contingency_pct=0)
        sh0 = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, ws0, None)))["OPCC"]
        c0 = next(c.row for c in sh0["B"] if c.value == "Construction Contingency (0%)")
        self.assertEqual(sh0.cell(row=c0, column=6).value[:2], "=F")
        v0 = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, ws0, None)), data_only=True)["OPCC"]
        self.assertEqual(v0.cell(row=c0, column=6).value, 0.0)
        # a long description wraps, and its row is given the height it needs
        # (a viewer that does not size rows would cut it off)
        long_ = dict(self.result, lines=[dict(self.result["lines"][0], description=" ".join(
            ["Remove and dispose of existing concrete channel lining, including saw cutting"] * 3))]
            + self.result["lines"][1:])
        sh3 = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(long_, ws, None)))["OPCC"]
        r3 = next(c.row for c in sh3["B"] if str(c.value or "").startswith("Remove and dispose"))
        self.assertTrue(sh3.cell(row=r3, column=2).alignment.wrap_text)
        self.assertGreaterEqual(sh3.row_dimensions[r3].height, 12.75 * 3)
        self.assertEqual(worksheet.text_lines("Short", 62), 1)
        self.assertGreater(worksheet.text_lines("W" * 200, 62), 2)
        # a description that looks like a formula stays text
        bad = dict(self.result, lines=[dict(self.result["lines"][0], description="=HYPERLINK(1)")]
                   + self.result["lines"][1:])
        wb2 = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(bad, ws, None)))
        cell = next(c for c in wb2["OPCC"]["B"] if c.value == "=HYPERLINK(1)")
        self.assertEqual(cell.data_type, "s")

    def test_the_pdf_is_the_opcc_as_printed(self):
        """2026-11-21 (user): a PDF beside the Excel, "the Excel's printed
        first page": title, project block, the items, Sub-Total, the
        contingency, Project Total, the interim-review box, page numbers."""
        import pdfplumber
        ws = dict(self.ws(1.0, 10), prepared_by="AB", project_no="X-1")
        body = {"result": self.result, "request": self.req, "worksheet": ws}
        st, ct, data, hdr = app.dispatch("POST", "/api/worksheet/export/pdf",
                                         {"Content-Type": "application/json"},
                                         json.dumps(body).encode())
        self.assertEqual((st, ct), (200, "application/pdf"))
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn(".pdf", hdr["Content-Disposition"])
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            text = "\n".join(p.extract_text() or "" for p in pdf.pages)
            n = len(pdf.pages)
        import worksheet
        t = worksheet.totals(self.result, ws)
        for s_ in (worksheet.OPCC_TITLE, "Creek test", "PREPARED BY:", "AB", "X-1",
                   "ESTIMATED QUANTITIES", "Sub-Total", "Construction Contingency (10%)",
                   "Project Total", "$" + format(round(t["your_opcc"]), ","),
                   "INTERIM REVIEW ONLY", "Page 1 of %d" % n):
            self.assertIn(s_, text)
        for l, w, a in t["rows"]:
            self.assertIn(l["description"][:20], text)
        self.assertNotIn("Unit Cost Source", text)          # working notes stay out
        # the date is the user's own day, sent by the page (the server is on UTC)
        with pdfplumber.open(io.BytesIO(worksheet.to_pdf(self.result, dict(ws, today="2026-03-02")))) as pdf:
            self.assertIn("03/02/2026", pdf.pages[0].extract_text())
        import openpyxl
        sh_d = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, dict(ws, today="2026-03-02"), None)))["OPCC"]
        self.assertEqual(str(sh_d["F3"].value)[:10], "2026-03-02")
        self.assertEqual(worksheet._today({"today": "not a date"}), __import__("datetime").date.today())
        # a line with no price says so on paper, never a silent blank read as $0
        ws_np = dict(ws, lines=[dict(x, your_unit=None) if k == 0 else x for k, x in enumerate(ws["lines"])])
        pdf_np = worksheet.to_pdf(self.result, ws_np)
        with pdfplumber.open(io.BytesIO(pdf_np)) as pdf:
            self.assertIn("No price yet", pdf.pages[0].extract_text())
        import openpyxl
        sh_np = openpyxl.load_workbook(io.BytesIO(worksheet.to_xlsx(self.result, ws_np, None)))["OPCC"]
        first_desc = worksheet.totals(self.result, ws_np)["rows"][0][0]["description"]
        r_np = next(c.row for c in sh_np["B"] if c.value == first_desc)
        self.assertEqual(sh_np.cell(row=r_np, column=5).value, "No price yet")
        self.assertIsNone(sh_np.cell(row=r_np, column=6).value)
        # US Letter, and as on the printout no lines inside the table: only
        # the frame, the gray band and the interim box are drawn as boxes
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            p0 = pdf.pages[0]
            self.assertEqual((round(p0.width), round(p0.height)), (612, 792))
            # drawn lines: the frame and the interim box (stroked), the title
            # rule; the gray band is the one colored fill (cells are white)
            stroked = [r for r in p0.rects if r.get("stroke")]
            colored = [r for r in p0.rects if r.get("fill")
                       and tuple(r.get("non_stroking_color") or (1, 1, 1)) != (1.0, 1.0, 1.0)]
            self.assertLessEqual(len(stroked), 2)
            self.assertLessEqual(len(p0.lines), 1)
            self.assertEqual(len(colored), 1)
            fonts = {ch["fontname"] for ch in p0.chars}
            words = p0.extract_words()
            last = pdf.pages[-1]
            rects = last.rects
            lwords = last.extract_words()
        self.assertTrue(any("Times" in f for f in fonts))
        # the interim box runs from the Units column to Total Cost, about
        # twice as wide as tall, its lines left-aligned (user, 2026-11-21)
        for s_ in ("Document Incomplete: Not Intended", "P.E. Serial No", "Company",
                   "TBPE Firm Registration No."):
            self.assertIn(s_, text)
        units = next(w for w in words if w["text"] == "Units")
        title = next(w for w in lwords if w["text"] == "INTERIM")
        box = next(r for r in rects if r["x0"] < title["x0"] < r["x1"] and r["top"] < title["top"] < r["bottom"])
        self.assertTrue(units["x0"] - 38 <= box["x0"] <= units["x0"])
        self.assertTrue(1.6 <= box["width"] / box["height"] <= 2.3)
        self.assertLess(title["x0"] - box["x0"], 10)                 # left-aligned, not centred

    def test_save_list_and_reopen(self):
        doc = {"request": self.req, "worksheet": self.ws(1.2), "totals": {"your_opcc": 1.0}}
        st, r = api("POST", "/api/worksheet/save", {"name": "Creek / test 1", "worksheet": doc})
        self.assertEqual(st, 200, r)
        self.assertEqual(os.listdir(self.dir), [r["file"]])
        st, lst = api("GET", "/api/worksheet/list")
        self.assertEqual([w["file"] for w in lst["worksheets"]], [r["file"]])
        st, back = api("GET", "/api/worksheet/load?file=" + urllib.parse.quote(r["file"]))
        self.assertEqual(st, 200)
        self.assertEqual(back["worksheet"]["lines"], doc["worksheet"]["lines"])
        self.assertEqual(back["request"]["items"], self.req["items"])
        for bad in ("../x.json", "/etc/passwd", "a/b.json", "x.txt", "..json", ""):
            st, _ = api("GET", "/api/worksheet/load?file=" + urllib.parse.quote(bad))
            self.assertIn(st, (400, 404), bad)

    def test_the_default_folder_is_local_and_excluded_from_git(self):
        import worksheet
        self.assertEqual(os.path.relpath(worksheet.DEFAULT_DIR, ROOT),
                         os.path.join("web", ".local", "worksheets"))
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
            self.assertIn("web/.local/", fh.read().split())

    def test_your_prices_are_output_only(self):
        """HARD RULE: what the estimator picks never feeds back into the
        estimator, its tables, training or calibration."""
        clean = os.path.join(ROOT, "data", "clean")
        before = {f: os.stat(os.path.join(clean, f)).st_mtime_ns
                  for f in os.listdir(clean)}
        tab_id = id(ENG.tab)
        p50 = ENG.estimate(self.req)["headline"]["p50"]
        wild = self.ws(100.0, 500)
        for kind in ("csv", "xlsx"):
            app.dispatch("POST", "/api/worksheet/export/" + kind,
                         {"Content-Type": "application/json"},
                         json.dumps({"result": self.result, "request": self.req,
                                     "worksheet": wild}).encode())
        api("POST", "/api/worksheet/save", {"name": "wild", "worksheet": {
            "request": self.req, "worksheet": wild}})
        api("POST", "/api/worksheet/refs", {"request": self.req})
        # the estimate is unchanged, the tables are the same objects, and
        # nothing under data/clean was touched
        self.assertEqual(ENG.estimate(self.req)["headline"]["p50"], p50)
        self.assertEqual(id(ENG.tab), tab_id)
        after = {f: os.stat(os.path.join(clean, f)).st_mtime_ns for f in os.listdir(clean)}
        self.assertEqual(before, after)
        self.assertEqual(os.listdir(self.dir), ["wild.json"])
        # a request carrying worksheet prices is refused, not read
        for bad in ({"worksheet": wild}, {"your_opcc": 1e6}, {"contingency_pct": 10}):
            st, r = api("POST", "/api/estimate", dict(self.req, **bad))
            self.assertEqual(st, 400, bad)
        items = [dict(CREEK[0], your_unit=1e6)] + CREEK[1:]
        st, r = api("POST", "/api/estimate", dict(self.req, items=items))
        self.assertEqual(st, 400)
        self.assertIn("output only", r["detail"])
        # the page never puts them into an estimate request
        with open(os.path.join(WEB, "static", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        i = js.index("function estimateRequest(")
        body = js[i:js.index("\n}\n", i)]
        for k in ("S.ws", "your_unit", "your_amount", "contingency", "worksheet"):
            self.assertNotIn(k, body)
        # Pricing modules may mention the worksheet in user-facing messages.
        # They must not import it or consume any of its saved output fields.
        output_keys = {"worksheet", "worksheets", "your_unit", "your_amount", "your_opcc"}
        for mod in ("engine_production.py", "city_engine.py", "upstream.py",
                    "lettings.py"):
            with open(os.path.join(WEB, mod), encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=mod)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn("worksheet", (node.module or "").split("."), mod)
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    for name in node.names:
                        self.assertNotIn("worksheet", name.name.split("."), mod)
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn(node.value, output_keys, mod)


# ===========================================================================
def _js():
    with open(os.path.join(WEB, "static", "app.js"), encoding="utf-8") as fh:
        return fh.read()


def _js_function(js, name):
    i = js.index("function %s(" % name)
    return js[i:js.index("\n}\n", i)]


class QaRegressions20261120(unittest.TestCase):
    """The bugs found by the end-to-end QA pass of 2026-11-20
    (reports/ui_qa_2026-11-20.md), one test each."""

    @classmethod
    def setUpClass(cls):
        cls.js = _js()

    # -- server -------------------------------------------------------------
    def test_a_malformed_items_list_is_a_400_not_a_500(self):
        for items in (["x"], [1, 2], "abc", {"a": 1}):
            st, r = api("POST", "/api/estimate", {"items": items, "n_bidders": 4})
            self.assertEqual(st, 400, (items, r))
            self.assertIn("items", r["detail"])

    def test_exports_never_hold_a_live_formula(self):
        import openpyxl
        items = [item(d, "SY", 10, k) for k, d in enumerate(
            ['=HYPERLINK("http://example.com","x")', "+1 Rock Riprap",
             "-Remove fence", "@SUM(A1)", "Grouted Rock Riprap, 18 inch"], 1)]
        req = request(items)
        read(items)
        result = app._clean(ENG.estimate(req))
        ws = {"lines": [{"row_id": l["row_id"], "your_unit": 5.0, "src": "you",
                         "note": "=1+1 note"} for l in result["lines"]]}
        for path, body in (("/api/export/", {"result": result, "request": req}),
                           ("/api/worksheet/export/", {"result": result, "request": req,
                                                       "worksheet": ws})):
            st, ct, data, _ = app.dispatch("POST", path + "xlsx",
                                           {"Content-Type": "application/json"},
                                           json.dumps(body).encode())
            self.assertEqual(st, 200)
            wb = openpyxl.load_workbook(io.BytesIO(data))
            # the only formulas are the OPCC sheet's own totals (2026-11-21:
            # Total Cost = Quantity x Unit Cost, Sub-Total, contingency,
            # Project Total), written by worksheet.py in column F; no text
            # from a description or a note ever becomes one
            own = re.compile(r"=(D\d+\*E\d+|SUM\(F\d+:F\d+\)|F\d+\*[0-9.e-]+|F\d+(\+F\d+)*|0)")
            formulas = [(sh.title, c.coordinate, c.value) for sh in wb.worksheets
                        for row in sh.iter_rows() for c in row if c.data_type == "f"]
            stray = [f for f in formulas if not (f[0] == "OPCC" and f[1].startswith("F")
                                                 and own.fullmatch(str(f[2])))]
            self.assertEqual(stray, [], path)
            if path == "/api/worksheet/export/":
                self.assertTrue(formulas)
                texts = [c.value for row in wb["OPCC"].iter_rows() for c in row
                         if isinstance(c.value, str) and c.value.startswith(("=", "+", "-", "@"))
                         and c.data_type != "f"]
                self.assertIn('=HYPERLINK("http://example.com","x")', texts)
            else:
                self.assertEqual(formulas, [], path)
            st, ct, data, _ = app.dispatch("POST", path + "csv",
                                           {"Content-Type": "application/json"},
                                           json.dumps(body).encode())
            cells = [v for row in csv.reader(io.StringIO(data.decode("utf-8-sig")))
                     for v in row]
            live = [v for v in cells if v and v[0] in "=+-@"
                    and not re.fullmatch(r"[+\-]?\$?[\d,]*\.?\d+%?", v)]
            self.assertEqual(live, [], path)

    # -- page (static: the suite has no JavaScript engine) -------------------
    def test_rebuilds_wait_for_the_click_that_ended_an_edit(self):
        """Editing a cell and clicking straight into the next one lost the
        click (the change event rebuilt the block under the pointer): grid
        quantity / owner-set cells, the owner-set box, the worksheet's
        price and reference pick."""
        js = self.js
        self.assertIn("function afterInput(", js)
        self.assertIn("function restoreFocus(", js)
        for name in ("renderGrid", "renderWorksheet", "flushAfter"):
            body = _js_function(js, name)
            self.assertIn("focusState()", body, name)
            self.assertIn("restoreFocus(", body, name)
        grid = _js_function(js, "renderGrid")
        self.assertLess(grid.index("renderPricingInputs()"), grid.index("restoreFocus("))
        for name in ("ownerPricingInput", "takeoffPriceInput"):
            self.assertIn("afterInput(renderGrid)", _js_function(js, name), name)
        for m in re.finditer(r"onchange: e => \{(.*?)\n\s*\}", js, re.S):
            body = m.group(1)
            self.assertNotRegex(body, r"(?<!afterInput\()\brender(Grid|PricingInputs|Worksheet|WsNow|WsTotals)\(",
                                body[:120])
        for fk in ("'g', l.row_id, 'quantity'", "'o', l.row_id", "'a', l.row_id",
                   "'ws', l.row_id, 'price'", "'ws', l.row_id, 'pick'"):
            self.assertIn(fk, js)

    def test_did_you_mean_is_not_rebuilt_under_the_click(self):
        body = _js_function(self.js, "renderChoiceNote")
        self.assertIn("note.dataset.key === key", body)

    def test_every_edited_line_is_classified(self):
        self.assertNotIn("debounce(async (l)", self.js)
        self.assertIn("classifyPending.add(l)", self.js)

    def test_a_removed_owner_set_amount_leaves_your_opcc(self):
        self.assertIn("w.src === 'owner-set' && l.status !== 'owner_set'",
                      _js_function(self.js, "wsLine"))

    def test_the_model_side_carries_your_prices(self):
        self.assertIn("m50: plus(h.p50, y50)", _js_function(self.js, "wsTotals"))
        self.assertIn("vs(t.m50)", _js_function(self.js, "renderWsTotals"))

    # -- user requests of the evening (row click, plain words, messy paste) ----
    def test_a_click_on_a_line_opens_its_references(self):
        """The toggle was a tiny dot. Now the whole row is the target (fields
        and controls inside it excepted), with a chevron, keyboard and
        aria-expanded."""
        js = self.js
        self.assertIn("const ROW_CONTROLS = 'input, select, textarea, button, a, label';", js)
        body = _js_function(js, "resultRow")
        for k in ("tabindex: '0'", "'aria-expanded'", "if (rowToggles(e)) toggle();",
                  "e.key !== 'Enter' && e.key !== ' '", "class: 'chev'"):
            self.assertIn(k, body)
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        self.assertIn('href="#result-table">Lines</a>', html)
        self.assertIn('href="#p-worksheet">Worksheet</a>', html)
        self.assertLess(html.index('id="bidtab-fold"'), html.index('id="sec-export"'))
        self.assertIn('id="ws-hint"', html)
        self.assertIn("try {", _js_function(js, "showRowHint"))

    def test_the_status_bar_is_plain_and_the_details_are_under_about(self):
        js = self.js
        bar = _js_function(js, "renderStatusBar")
        for k in ("md5", "Parser", "OCR", "rss_mb", "Claude reading"):
            self.assertNotIn(k, bar)
        self.assertIn("Prices from public bids through", bar)
        self.assertIn("a few seconds", bar)
        about = _js_function(js, "aboutRows")
        for k in ("md5", "Parser", "OCR", "Loaded"):
            self.assertIn(k, about)
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        self.assertIn('id="btn-about">About this tool</button>', html)

    def test_plain_words_on_the_page(self):
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        for gone in ("'Rule N1 suggests'", "'Discount f(n)'", "Bands calibrated on",
                     "Loading the production estimator", "'Model P50 '"):
            self.assertNotIn(gone, self.js)
        for gone in ("TxDOT", "Municipal", "Item type", "item type", "Not covered"):
            for text in (self.js, html):
                self.assertNotIn(gone, re.sub("DFW.Municipal.OPCC", "the page's name", text))
        for gone in ("backtest", "calibration the estimate uses", "1.5&times;",
                     "bid-tab parser's own rules"):
            self.assertNotIn(gone, html)

    def test_quantity_less_lines_are_left_out_and_named(self):
        js = self.js
        req = _js_function(js, "estimateRequest")
        self.assertIn("S.lines.filter(l => l.include && !missingQuantity(l))", req)
        # a short warning you tick once read (2026-11-21), naming the lines
        rw = _js_function(js, "renderWarnings")
        self.assertIn("code: 'left_out'", rw)
        self.assertIn("lo.map(rowName)", rw)
        self.assertIn("leftOutText(out)", js)                    # and on the Estimate button
        grid = _js_function(js, "gridRow")
        # Both percentage-based lines can be sent as 1 LS without a quantity.
        self.assertIn("const share = cont || mob", grid)
        self.assertIn("placeholder: share ? '' : 'needs input'", grid)
        self.assertIn("needQ = !(l.quantity > 0) && !share", grid)
        self.assertIn("if (isContingencyLine(l) || isMobilizationLine(l)) return false;",
                      _js_function(js, "missingQuantity"))
        self.assertIn("const share = isContingencyLine(l) || mobilization !== null", req)
        self.assertIn("unit: share && !String(l.unit || '').trim() ? 'LS' : l.unit", req)
        self.assertIn("quantity: share && !(l.quantity > 0) ? 1 : l.quantity", req)
        self.assertIn("' assumed'", grid)

    def test_no_page_wide_horizontal_scroll_on_a_phone(self):
        """The status bar's nowrap items made a 375 px page 520 px wide.
        On a phone they scroll in their own row; no rule outside a table
        or a scroll box sets a width a 375 px screen (343 px of content)
        cannot hold."""
        css = open(os.path.join(WEB, "static", "style.css"), encoding="utf-8").read()
        i = css.index("@media (max-width: 760px) {\n  header.topbar")
        mobile = css[i:css.index("\n}\n", i)]
        self.assertRegex(mobile, r"\.statusbar #status-items \{[^}]*flex-wrap: nowrap;"
                                 r"[^}]*overflow-x: auto;")
        flat = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        inside_scroll = ("table", "td", "th", ".btwrap", ".bidsbox", ".modal",
                         ".tablewrap")
        for sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", flat):
            for prop, px in re.findall(r"(?<![-\w])(min-width|width):\s*(\d+)px", decls):
                if int(px) <= 343 or any(k in sel for k in inside_scroll):
                    continue
                self.fail("%s { %s: %spx } is wider than a phone" % (sel.strip(), prop, px))
        for sel in (".tablewrap", ".btwrap"):
            self.assertRegex(flat, re.escape(sel) + r" \{[^}]*overflow: auto")

    def test_line_pricing_remains_in_the_takeoff_and_worksheet(self):
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        for section in ("grid-legend", "pricing-inputs", "p-worksheet"):
            self.assertIn(f'id="{section}"', html)

    def test_no_explanatory_text_under_12px_and_no_ellipsis(self):
        """User, 22:35: "the not-covered text, write it bigger" and "check
        and so on are all dots, I cannot see the details". Every text is
        12px or more (only the symbols in small circles are smaller), the
        texts of open lines and warnings are bigger, and nothing is cut with
        an ellipsis the user cannot open."""
        css = open(os.path.join(WEB, "static", "style.css"), encoding="utf-8").read()
        flat = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        small_ok = {".jump .num, .secnum", ".help", ".chev"}
        for sel, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", flat):
            for px in re.findall(r"font-size:\s*([\d.]+)px", decls):
                if float(px) < 12:
                    self.assertIn(" ".join(sel.split()), small_ok, (sel.strip(), px))
        self.assertNotIn("text-overflow", flat)
        for rule, size in ((".notice {", "14px"),
                           (".panel > h2 {", "14px"),
                           (".badge.unc     {", "13px")):
            i = flat.index(rule)
            self.assertIn("font-size: " + size, flat[i:flat.index("}", i)], rule)
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        self.assertNotIn("&hellip;</span>", html)
        self.assertNotIn("slice(0, 21) + '\\u2026'", self.js)
        self.assertIn("ls.map(l => ((l.item_no", self.js)                      # the whole list

    def test_ai_mode_replaces_the_claude_button(self):
        """2026-11-21 (user): "Read a PDF with Claude" is folded into AI mode
        ("Read by AI", not built yet); files go in through the one drop area."""
        html = open(os.path.join(WEB, "static", "index.html"), encoding="utf-8").read()
        self.assertNotIn('id="btn-claude"', html)
        self.assertIn('id="btn-ai-mode"', html)
        self.assertIn('id="btn-ai-read" type="button" disabled>Read by AI<', html)
        self.assertEqual(html.count('class="dropzone"'), 2)      # the takeoff's and the bid tab's
        self.assertNotIn("brew install", html)
        self.assertIn("panel.hidden = !open", _js_function(self.js, "initAiMode"))
        self.assertNotIn("Read with Claude", _js_function(self.js, "aboutRows"))

    def test_the_reference_column_holds_the_source(self):
        """Bug 23 (a 96 px box cut the source to "Model price !"), then
        2026-11-21 (user): the source has a column of its own, "Reference",
        with short names that fit, set to the line's current source
        (browser test: test_browser.py)."""
        body = _js_function(self.js, "resultRow")
        self.assertIn("tr.appendChild(el('td', { class: 'refcell' }, ref));", body)
        self.assertIn("text: p.short || p.label, title: p.label", body)
        self.assertIn("selected: !!cur && p.v === cur.v", body)


# ===========================================================================
class PrintedCap(unittest.TestCase):
    """A mobilization line that prints a cap is offered the cap. It does not
    change P50 / P80."""

    def test_the_cap_parser(self):
        cap = ep.printed_cap
        for d in ("Mobilization (5% Max)", "Mobilization, Max 5% of Total Bid",
                  "Mobilization not to exceed 5%", "MOBILIZATION (5% MAX)",
                  "Mobilization, 5 % maximum", "Mobilization - NTE 5% of contract",
                  "Mobilization (not to exceed 5 percent)"):
            self.assertEqual(cap(d), {"pct": 0.05, "basis": "total", "text": "5%"}, d)
        self.assertEqual(cap("Mobilization, Bonds and Insurance (Max 4.5% of the rest of the bid)"),
                         {"pct": 0.045, "basis": "rest", "text": "4.5%"})
        self.assertEqual(cap("Mobilization 3% max of the remaining items")["basis"], "rest")
        for d in ("Mobilization", "Mobilization 5%", "Mobilization 100% max", "Mobilization, Bonds"):
            self.assertIsNone(cap(d), d)

    def test_only_a_mobilization_line_has_one(self):
        r = estimate(CREEK + [item("Mobilization (5% Max)", "LS", 1, 8),
                              item("Concrete Sidewalk, 5% max slope", "SY", 10, 9)])
        self.assertEqual([x["printed_cap"] for x in r["lines"][-2:]],
                         [{"pct": 0.05, "basis": "total", "text": "5%"}, None])
        self.assertEqual(r["lines"][-2]["status"], "unpriced")

    def test_the_page_offers_it(self):
        js = _js()
        picks = _js_function(js, "wsPicks")
        self.assertIn("v: 'cap'", picks)
        self.assertIn("'Printed cap: ' + l.printed_cap.text", picks)
        amt = _js_function(js, "printedCapAmount")
        self.assertIn("cap.basis === 'rest' ? c * rest : c / (1 - c) * rest", amt)
        self.assertIn("Bidders usually price it at or just under the printed cap.", _js_function(js, "capText"))


# ===========================================================================
class ProjectNames(unittest.TestCase):
    """References show each public letting by its project name, "<owner> –
    <project name>" (web/project_names.json); a letting without one keeps its
    file name. The names are display only: no price may move with them."""

    CITY = "external/frisco/2024-03-21_Bid_2402-066_Hillcrest_Road.pdf::p1t1"

    def test_a_named_letting_shows_its_project_name(self):
        with mock.patch.object(ep, "_PROJECT_NAMES", {self.CITY: "City of Frisco – Hillcrest Road"}):
            self.assertEqual(ep.project_title(self.CITY), "City of Frisco – Hillcrest Road")

    def test_a_letting_without_a_name_keeps_its_file_name(self):
        with mock.patch.object(ep, "_PROJECT_NAMES", {}):
            self.assertEqual(ep.project_title(self.CITY), "Bid 2402-066 Hillcrest Road")

    def test_the_shipped_names_are_plain_and_complete(self):
        if not os.path.exists(ep.PROJECT_NAMES_FILE):
            self.skipTest("no web/project_names.json")
        with open(ep.PROJECT_NAMES_FILE, encoding="utf-8") as fh:
            names = json.load(fh)
        named = sum(k in names for k in ENG.tab.dates)
        self.assertGreater(named, 0.9 * len(ENG.tab.dates))
        owner = re.compile(r"^((City|Town|Village) of [A-Z][\w .'-]+"
                           r"|[A-Z][\w .'-]+ (County|District|Authority)) – \S")
        for k, v in names.items():
            self.assertRegex(v, owner, k)
            self.assertNotIn("…", v, k)
            self.assertFalse(has_cjk(v), k)

    def test_the_names_never_change_a_price(self):
        """Every number of an estimate and of each line's references is the
        same with and without the names; only the "project" labels (and the
        run time) differ."""
        def strip(o):
            if isinstance(o, dict):
                return {k: strip(v) for k, v in o.items()
                        if k not in ("project", "elapsed_s")}
            if isinstance(o, list):
                return [strip(v) for v in o]
            return o

        def run():
            return json.loads(json.dumps([ENG.estimate(request(CREEK))] + [
                ENG.references(request(CREEK), it["row_id"]) for it in CREEK]))

        read(CREEK)
        with mock.patch.object(ep, "_PROJECT_NAMES", {}):
            without = run()
        with mock.patch.object(ep, "_PROJECT_NAMES", None):
            named = run()
        self.assertEqual(strip(without), strip(named))
        if ep.project_names():
            self.assertNotEqual(without, named)    # the labels did change


if __name__ == "__main__":
    unittest.main(verbosity=2)
