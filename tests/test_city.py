"""A takeoff in the app: matching with earlier bids, prices, references, the worksheet and the exports.

    .venv/bin/python tests/test_city.py            # or web/run.py --test

A made-up model reads the lines (made_up_model.py), so no test asks DeepSeek. The assertions hold whatever the
library says: the app's numbers are the estimator's, a price rests on earlier public bids of the same item and on nothing else,
and a line without one is left to a person. The rules of the matching and of the price are in tests/test_same_item_matching.py.
"""

from __future__ import annotations

import collections
import contextlib
import csv
import io
import json
import math
import os
import re
import statistics
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from folders import ROOT, WEB                                 # noqa: E402 (puts web/, shared/ and data_intake/ on the path)
import app                                                    # noqa: E402
import city_engine                                            # noqa: E402
import made_up_model                                          # noqa: E402
import upstream                                               # noqa: E402
import city_bids                                              # noqa: E402
import city_estimate                                          # noqa: E402
from same_item_matching.support.deepseek import Answers, ModelError       # noqa: E402
from same_item_matching.support.ignore_rule import ignored    # noqa: E402

E, ENG = upstream.estimator, app.ENGINE
PAST, FUTURE = "2026-03-02", "2027-01-04"


def setUpModule():
    made_up_model.engine()
    if ENG.tab.same_item is None:
        raise unittest.SkipTest(ENG.tab.same_item_missing)


def has_cjk(x):
    """Whether a text of the app holds a Chinese, Japanese or Korean sign."""
    return re.search(r"[\u3000-\u9fff\uf900-\ufaff\uff00-\uffef]", x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) is not None


def item(n, description, unit, quantity, **more):
    return dict({"row_id": "r%d" % n, "item_no": str(n), "description": description, "unit": unit, "quantity": quantity}, **more)


#: lines that earlier city bids can price: the seventh in a wording of its own
PRICED = [item(1, "Unclassified Channel Excavation", "CY", 4200), item(2, "Grouted Rock Riprap, 18 inch", "SY", 2600),
          item(3, "Block Sod, Bermuda", "SY", 9500), item(4, "8 inch PVC SDR-26 Sanitary Sewer Pipe", "LF", 1450),
          item(5, "4 in Concrete Sidewalk", "SY", 800), item(6, "Trench Safety System", "LF", 1450),
          item(7, "Gabion Mattress, 12 inch, Furnished and Placed on the Creek Bank", "SY", 300)]
#: lines that a person prices, and why the app says so
YOURS = [(item(11, "Traffic Control", "LS", 1), "lump_sum", "a lump sum"),
         (item(12, "Unobtainium Lattice Deflector", "EA", 3), "no_history", "no earlier city bid of the same item"),
         (item(13, "Rock Riprap", "", 40), "no_unit", "no unit"),
         (item(14, "Mobilization", "LS", 1), None, "a lump sum"),
         (item(15, "Testing Allowance", "EA", 1), None, "an owner-set amount")]
CREEK = PRICED + [x for x, _, _ in YOURS]


def api(method, path, body=None):
    """(status, decoded body) of the API in-process."""
    st, ct, out, _ = app.dispatch(method, path, {"Content-Type": "application/json"}, json.dumps(body).encode() if body else b"")
    return st, json.loads(out) if "json" in ct else out


def match(items=CREEK, date=PAST, **more):
    st, r = api("POST", "/api/match", {"lines": items, "bid_date": date, **more})
    assert st == 200, r
    return r


def read(items=CREEK, date=PAST):
    """match() until the made-up model has read every line."""
    end = time.time() + 60
    while time.time() < end:
        r = match(items, date)
        if r["state"] != "reading":
            return r
        time.sleep(0.01)
    raise AssertionError("the matching does not end: %s" % r["state"])


def request(items=CREEK, n=4, date=PAST, **more):
    return dict({"n_bidders": n, "bid_date": date, "owner": "", "work_type": "erosion", "items": items}, **more)


def estimate(items=CREEK, n=4, date=PAST, **more):
    """The app's estimate of lines that the model has read."""
    read(items, date)
    return ENG.estimate(request(items, n, date, **more))


class City(unittest.TestCase):
    def setUp(self):
        self.model = made_up_model.use(ENG)
        ENG.city.reader = city_engine.Reader()

    @contextlib.contextmanager
    def matching(self, value, missing=""):
        """The engine's matching is another one, or None."""
        tab, old = ENG.tab, (ENG.tab.same_item, ENG.tab.same_item_missing)
        tab.same_item, tab.same_item_missing = value, missing
        try:
            yield
        finally:
            tab.same_item, tab.same_item_missing = old


# ===========================================================================
class Matching(City):
    """/api/match: how far the matching is, and what the page is told when nothing can read the lines."""

    def test_the_lines_are_read_in_the_background(self):
        go, ask = threading.Event(), self.model.ask
        self.model.ask = lambda questions: go.wait(30) and ask(questions)
        first = match()
        self.assertEqual((first["state"], first["total"]), ("reading", len(CREEK)))
        self.assertLess(first["ready"], first["total"])
        by = {x["row_id"]: x for x in first["lines"]}
        self.assertEqual(by["r7"]["same_item"], {"state": "unread", "projects": 0, "complete": False})
        self.assertIsNone(by["r7"]["needs_price"])                     # not the person's yet: it is still being read
        same = by["r5"]["same_item"]                                   # many projects have bid it in the same words
        self.assertEqual((same["state"], same["complete"]), ("found", False))       # they count at once; it is read all the same
        self.assertGreater(same["projects"], 5)
        go.set()
        last = read()
        self.assertEqual((last["state"], last["ready"]), ("ready", len(CREEK)))
        self.assertTrue(all(x["same_item"]["complete"] for x in last["lines"]))
        n = len(self.model.asked)
        self.assertGreater(n, 0)
        self.assertEqual(read(), last)
        self.assertEqual(len(self.model.asked), n)                     # what is read stays read

    def test_ready_means_that_the_lines_sent_back_are_complete(self):
        """The last answers come in while the lines of a reply are being looked up."""
        look, seen, m = ENG.city._matched, [], ENG.tab.same_item

        def late(ln, date, matching):
            out = look(ln, date, matching)
            seen.append(out[1])
            if len(seen) == len(CREEK):
                m.prepare(seen)
            return out
        with mock.patch.object(ENG.city, "_matched", late):
            r = match()
        self.assertFalse(all(x["same_item"]["complete"] for x in r["lines"]))
        self.assertEqual(r["state"], "reading")
        self.assertEqual(read()["state"], "ready")

    def test_the_lines_a_person_has_to_price(self):
        by = {x["row_id"]: x for x in read()["lines"]}
        for it in PRICED:
            x = by[it["row_id"]]
            self.assertEqual((x["same_item"]["state"], x["needs_price"]), ("found", None), it["description"])
            self.assertGreater(x["same_item"]["projects"], 0)
            self.assertIn("typically", x["accuracy"]["text"])
        for it, needs, _ in YOURS:
            self.assertEqual(by[it["row_id"]]["needs_price"], needs, it["description"])
            self.assertEqual(by[it["row_id"]]["same_item"]["projects"], 0)
        st, c = api("POST", "/api/classify", {"bid_date": PAST, "lines": CREEK})
        self.assertEqual([x["needs_price"] for x in c["lines"]], [by[it["row_id"]]["needs_price"] for it in CREEK])
        self.assertTrue(c["lines"][-2]["mobilization"] and c["lines"][-1]["owner_set_like"])

    def test_without_a_model_the_unread_lines_are_the_persons(self):
        ENG.tab.same_item.model = None
        r = match()
        self.assertEqual((r["state"], r["message"]), ("no_model", city_engine.NO_MODEL))
        by = {x["row_id"]: x for x in r["lines"]}
        self.assertEqual((by["r7"]["needs_price"], by["r5"]["needs_price"]), ("not_matched", None))
        got = ENG.estimate(request())
        status = {x["row_id"]: x["status"] for x in got["lines"]}
        self.assertEqual((status["r7"], status["r5"]), ("unpriced", "priced"))
        self.assertGreater(got["headline"]["p50"], 0)

    def test_without_the_library_every_line_is_the_persons(self):
        with self.matching(None, "the library is missing"):
            r = match()
            self.assertEqual(r["state"], "no_library")
            self.assertIn("the library is missing", r["message"])
            self.assertEqual({x["needs_price"] for x in r["lines"][:len(PRICED)]}, {"not_matched"})
            got = ENG.estimate(request(date=FUTURE))
            self.assertIsNone(got["headline"]["p50"])
            self.assertEqual({x["status"] for x in got["lines"]}, {"unpriced"})
            self.assertFalse(ENG.status()["city"]["matching"])

    def test_after_an_error_nothing_is_read_until_somebody_asks(self):
        calls = []

        def broken(questions):
            calls.append(len(questions))
            yield from ask(questions[:1])                              # one reply comes in before it stops
            raise ModelError("The balance is used up")
        ask, self.model.ask = self.model.ask, broken
        with self.assertLogs("ui.city", "WARNING"):
            r = read()
        self.assertEqual((r["state"], r["message"]), ("error", city_engine.STOPPED % "The balance is used up"))
        self.assertEqual({x["row_id"]: x["needs_price"] for x in r["lines"]}["r7"], "not_matched")
        self.assertEqual((read()["state"], len(calls)), ("error", 1))
        self.assertEqual(len(ENG.tab.same_item.answers), 1)            # what was answered is kept
        self.model.ask = ask
        match(retry=True)
        self.assertEqual(read()["state"], "ready")

    def test_a_malformed_request_is_answered(self):
        for lines in (None, "abc", [1, 2], {"a": 1}, []):
            r = match(lines)
            self.assertEqual((r["state"], r["lines"]), ("ready", []), lines)


# ===========================================================================
class Openings(City):
    """Each opening of the page keeps what DeepSeek answered for itself, in memory only (the owner, 2026-12-17)."""

    def ask(self, path, body, opening, header="X-Opening"):
        st, ct, out, _ = app.dispatch("POST", path, {"Content-Type": "application/json", header: opening}, json.dumps(body).encode())
        self.assertEqual(st, 200, out[:300])
        return json.loads(out)

    def read(self, opening, items=CREEK, header="X-Opening"):
        """/api/match from this opening until its lines are read. The number of questions that were asked meanwhile."""
        n, end = len(self.model.asked), time.time() + 60
        while (r := self.ask("/api/match", {"lines": items, "bid_date": PAST}, opening, header))["state"] == "reading":
            self.assertLess(time.time(), end)
            time.sleep(0.01)
        self.assertEqual(r["state"], "ready")
        return len(self.model.asked) - n

    def test_a_line_is_asked_once_in_an_opening_and_again_in_another(self):
        first = self.read("one")
        self.assertGreater(first, 0)
        self.assertEqual(self.read("one", header="x-opening"), 0)         # the same opening asks nothing again
        self.assertEqual(self.read("two"), first)                          # another one asks again
        self.assertEqual(self.read("one"), 0)
        self.assertEqual(len(ENG.tab.same_item.answers), 0)                # and the tables' own matching has none of it

    def test_an_opening_does_not_see_what_another_has_read(self):
        self.read("one")
        by = {x["row_id"]: x for x in self.ask("/api/classify", {"lines": CREEK, "bid_date": PAST}, "two")["lines"]}
        self.assertEqual(by["r7"]["same_item"], {"state": "unread", "projects": 0, "complete": False})
        status = lambda opening: {x["row_id"]: x["status"] for x in self.ask("/api/estimate", request(), opening)["lines"]}
        self.assertEqual((status("one")["r7"], status("two")["r7"]), ("priced", "unpriced"))
        refs = self.ask("/api/references", {"request": request(), "row_id": "r7"}, "one")
        self.assertEqual((refs["status"], len(refs["references"]) > 0), ("priced", True))

    def test_the_answers_stay_in_memory(self):
        self.read("one")
        answers = ENG.city.openings.get("one", ENG.tab.same_item).matching.answers
        self.assertGreater(len(answers), 0)
        self.assertIsNone(answers.path)

    def test_a_request_without_a_number_or_with_another_text_uses_the_tables_own_matching(self):
        for number in ("", None, "x" * 65, "a b", "../x", "é"):
            with ENG.opening(number):
                self.assertIs(ENG.city.matching, ENG.tab.same_item, number)
        self.assertEqual(len(ENG.city.openings), 0)
        with ENG.opening("ok-1_A"):
            self.assertIsNot(ENG.city.matching, ENG.tab.same_item)
            with ENG.opening(""):
                self.assertIs(ENG.city.matching, ENG.tab.same_item)
            self.assertIs(ENG.city.matching, ENG.city.openings.get("ok-1_A", ENG.tab.same_item).matching)
        self.assertIs(ENG.city.matching, ENG.tab.same_item)

    def test_an_opening_is_forgotten_after_a_day_without_a_request(self):
        now, base = [0.0], ENG.tab.same_item
        openings = city_engine.Openings(lambda: now[0])
        one, two = openings.get("one", base), openings.get("two", base)
        now[0] = city_engine.KEEP / 2
        self.assertIs(openings.get("two", base), two)
        now[0] = city_engine.KEEP + 1
        openings.get("three", base)
        self.assertEqual(len(openings), 2)
        self.assertIs(openings.get("two", base), two)
        self.assertIsNot(openings.get("one", base), one)                   # one starts anew

    def test_too_many_openings_the_one_used_longest_ago_goes(self):
        base = ENG.tab.same_item
        openings = city_engine.Openings()
        with mock.patch.object(city_engine, "MOST", 2):
            a, b = openings.get("a", base), openings.get("b", base)
            openings.get("a", base)
            openings.get("c", base)
            self.assertEqual(len(openings), 2)
            self.assertIs(openings.get("a", base), a)
            self.assertIsNot(openings.get("b", base), b)

    def test_new_tables_start_every_opening_anew(self):
        openings = city_engine.Openings()
        one = openings.get("one", ENG.tab.same_item)
        other = ENG.tab.same_item.opening(Answers())
        self.assertIsNot(openings.get("one", other).base, one.base)


# ===========================================================================
class Estimate(City):
    """The app's numbers are estimate_low_bid.estimate()'s, and no line has a price of another item."""

    def direct(self, items, n, date, **kw):
        its, _ = ENG.build_items(ENG._request(request(items, n, date))["raw"])
        return E.estimate(ENG.tab, its, n, date, **kw)

    def test_the_numbers_are_the_estimators(self):
        for date, n in ((PAST, 4), (FUTURE, 7), (FUTURE, "auto")):
            with self.subTest(date=date, n=n):
                r = estimate(n=n, date=date)
                c = r["competition"]
                d = self.direct(CREEK, c["n_bidders"], date, discount_f=c["expected_discount"])
                self.assertEqual([r["headline"][k] for k in ("p50", "p70", "p80")],
                                 [d[k] for k in ("expected_low", "expected_low_p70", "expected_low_p80")])
                self.assertEqual([x["market_unit_price"] for x in r["lines"]], [t["price"] for t in d["trace"]])
                self.assertEqual(r["as_of"], date if date == PAST else None)
                self.assertTrue(r["headline"]["p50"] < r["headline"]["p70"] < r["headline"]["p80"])
                self.assertAlmostEqual(sum(x["amount_p50"] or 0 for x in r["lines"]), r["headline"]["p50"], places=4)

    def test_a_line_without_the_same_item_has_no_price(self):
        r = estimate()
        by = {x["row_id"]: x for x in r["lines"]}
        for it in PRICED:
            x = by[it["row_id"]]
            self.assertEqual(x["status"], "priced")
            self.assertRegex(x["basis"], r"^\d+ earlier projects? of the same item · ")
        for it, _, why in YOURS:
            x = by[it["row_id"]]
            self.assertEqual((x["status"], x["amount_p50"], x["basis"]), ("unpriced", None, "Your price: " + why))
        alone = estimate(PRICED)
        self.assertEqual(alone["headline"]["p50"], r["headline"]["p50"])
        self.assertTrue({"your_price", "allowance_missing"} <= {a["code"] for a in r["alerts"]})
        self.assertFalse({"your_price", "allowance_missing"} & {a["code"] for a in alone["alerts"]})
        none = estimate([x for x, _, _ in YOURS])
        self.assertIsNone(none["headline"]["p50"])
        self.assertIn("no_estimate", {a["code"] for a in none["alerts"]})

    def test_entered_amounts_count_at_face_value(self):
        base = estimate()["headline"]
        given = [dict(it, **more) for it, more in zip(CREEK, [{}] * len(PRICED) + [
            {"amount": 30000}, {"amount": 4500}, {}, {}, {"amount": 25000}])]
        r = estimate(given)
        for k in ("p50", "p70", "p80"):                                # neither discounted nor enlarged
            self.assertAlmostEqual(r["headline"][k], base[k] + 59500, places=4)
        by = {x["row_id"]: x for x in r["lines"]}
        self.assertEqual([(by[k]["status"], by[k]["amount_p50"]) for k in ("r11", "r12", "r15")],
                         [("owner_set", 30000), ("owner_set", 4500), ("owner_set", 25000)])
        self.assertNotIn("allowance_missing", {a["code"] for a in r["alerts"]})

    def test_a_line_without_a_quantity_is_not_priced(self):
        for quantity in (None, 0, -5):
            x = estimate(PRICED + [item(20, "Rock Riprap", "SY", quantity)])["lines"][-1]
            self.assertEqual((x["status"], x["amount_p50"], x["basis"]), ("unpriced", None, "Your price: no quantity"))

    def test_the_result_is_plain(self):
        r = app._clean(estimate())
        self.assertEqual(r["context"]["lettings"], ENG.city.accuracy.projects["lettings"])
        self.assertFalse(has_cjk(r))
        json.dumps(r, allow_nan=False)

    def test_a_bid_date_before_every_earlier_bid_leaves_all_to_the_person(self):
        early = estimate(date=min(ENG.tab.dates.values()))
        self.assertIsNone(early["headline"]["p50"])
        self.assertEqual({x["status"] for x in early["lines"]}, {"unpriced"})


# ===========================================================================
class References(City):
    """The list behind a price: the earlier public projects of the same item, each once, all of them in the price."""

    def lists(self, date=PAST):
        r = estimate(date=date)
        return r, [ENG.references(request(date=date), it["row_id"]) for it in CREEK]

    def test_they_reproduce_the_price(self):
        for date in (PAST, FUTURE):
            r, lists = self.lists(date)
            for x, ln in zip(lists[:len(PRICED)], r["lines"]):
                with self.subTest(date=date, line=ln["description"]):
                    self.assertTrue(x["reproduced"]["price_match"] and x["reproduced"]["rows_match"], x["reproduced"])
                    self.assertEqual(x["market_unit_price"], ln["market_unit_price"])
                    self.assertAlmostEqual(x["p50_unit_price"], ln["unit_price_p50"])
                    rows = x["references"]
                    self.assertEqual(len(rows), ln["n_projects"])
                    self.assertEqual(len(rows), len({y["key"] for y in rows}))         # one project, one reference
                    for y in rows:
                        self.assertLess(y["date"], date)
                        self.assertIn(y["key"], ENG.tab.dates)
                        self.assertNotIn("_", y["project"][:1])
                        lines = y["lines"] or [y]
                        self.assertAlmostEqual(y["adjusted_unit"], statistics.median(z["adjusted_unit"] for z in lines))
                        for z in lines:
                            self.assertEqual(z["unit"], ln["unit"])
                            self.assertAlmostEqual(z["median_unit"], statistics.median(b["unit_price"] for b in z["bids"]))
                            self.assertAlmostEqual(z["adjusted_unit"],
                                                   z["median_unit"] * (z["escalation"] or 1) * z["quantity_factor"])
                            self.assertTrue(0.2499 < z["quantity_factor"] < 4.0001)

    def test_a_line_brings_all_its_projects_to_its_quantity_with_one_slope_of_its_own(self):
        slopes = set()
        for x in self.lists()[1][:len(PRICED)]:
            rows = [z for y in x["references"] for z in y["lines"] or [y]]
            times = [(x["quantity"] / z["quantity"], z["quantity_factor"]) for z in rows if z["quantity"]]
            seen = [math.log(f) / math.log(t) for t, f in times if not 0.9 < t < 1.1 and 0.2501 < f < 3.999]
            with self.subTest(line=x["description"]):
                self.assertTrue(seen)
                self.assertLess(max(seen) - min(seen), 1e-9)
                self.assertTrue(-0.6 <= seen[0] <= 0.1)
                self.assertIn("; %s." % city_estimate.quantity_words(seen[0]), x["derivation"])
            slopes.add(round(seen[0], 6))
        self.assertGreater(len(slopes), 1)

    def test_only_public_city_projects_are_listed(self):
        with open(city_bids.PANEL, encoding="utf-8-sig", newline="") as f:
            other = {r["project_key"] for r in csv.DictReader(f) if (r["source_set"], r["source"]) != ("external", "city_bidtab")}
        for x in self.lists()[1]:
            self.assertFalse({y["key"] for y in x["references"]} & other)
        self.assertFalse({project for project, _, _, _ in ENG.city._quotes} & other)

    def test_the_order_of_the_list(self):
        _, lists = self.lists()
        for x in lists[:len(PRICED)]:
            def place(y):
                step = next((i for i, cut in enumerate((0.8, 0.6, 0.4)) if y["word_match"] >= cut), 3)
                age = (int(PAST[:4]) - int(y["date"][:4])) * 12 + int(PAST[5:7]) - int(y["date"][5:7]) - (y["date"][8:] >= PAST[8:])
                q = y["quantity"]
                return step, age // 12, round(abs(math.log(x["quantity"] / q)), 9) if q and q > 0 else math.inf
            places = [place(y) for y in x["references"]]
            self.assertEqual(places, sorted(places), x["description"])
            self.assertEqual(x["top"], 5)                              # the page shows these, and all on a click
        req = dict(request(), n_bidders=4)
        self.assertEqual([len(x["references"]) for x in ENG.top_references(req)][:len(PRICED)],
                         [min(5, len(x["references"])) for x in lists[:len(PRICED)]])

    def test_a_line_without_references_says_why(self):
        read()
        given = [dict(it, amount=25000) if it["row_id"] == "r15" else it for it in CREEK]
        for it, _, why in YOURS:
            x = ENG.references(request(), it["row_id"])
            self.assertEqual((x["special"], x["references"]), ("unpriced", []))
            self.assertIn(why, x["text"])
        x = ENG.references(request(given), "r15")
        self.assertEqual(x["special"], "owner_set")
        self.assertIn("$25,000.00", x["text"])

    def test_the_route(self):
        read()
        st, x = api("POST", "/api/references", {"request": request(), "row_id": "r1"})
        self.assertEqual((st, x["row_id"], x["status"]), (200, "r1", "priced"))
        self.assertEqual(api("POST", "/api/references", {"request": request()})[0], 400)


# ===========================================================================
class Worksheet(City):
    def setUp(self):
        super().setUp()
        self.result = app._clean(estimate())
        st, self.refs = api("POST", "/api/worksheet/refs", {"request": request()})
        self.assertEqual(st, 200, self.refs)

    def test_a_line_can_start_from_its_own_price(self):
        by = {x["row_id"]: x for x in self.refs["lines"]}
        for ln in self.result["lines"]:
            x = by[ln["row_id"]]
            start = x["history_price"]
            self.assertEqual(start["method"], "same_item")
            if ln["status"] != "priced":
                self.assertEqual((start["status"], start["unit_price"], x["range"]), ("ineligible", None, None))
                self.assertIn("Your price", start["reason"])
                continue
            self.assertEqual((start["status"], start["unit_price"]), ("available", ln["market_unit_price"]))
            self.assertEqual(start["n_projects"], x["n_refs"])
            self.assertEqual(len(start["references"]), min(5, x["n_refs"]))
            rows = ENG.references(request(), ln["row_id"])["references"]
            prices = [y["adjusted_unit"] for y in rows]
            self.assertEqual([x["range"][k] for k in ("low", "median", "high")],
                             [min(prices), statistics.median(prices), max(prices)])
            self.assertEqual(x["latest"]["date"], max(y["date"] for y in rows))

    def sheet(self):
        starts = {x["row_id"]: x["history_price"] for x in self.refs["lines"]}
        return {"contingency_pct": 10, "basis": "history", "project_name": "Creek test", "lines": [
            {"row_id": x["row_id"], "src": "history", "your_unit": starts[x["row_id"]]["unit_price"],
             "history_price": starts[x["row_id"]]} if x["status"] == "priced" else
            {"row_id": x["row_id"], "src": "you", "your_unit": 1000.0} for x in self.result["lines"]]}

    def export(self, path):
        st, _, data, _ = app.dispatch("POST", path, {"Content-Type": "application/json"}, json.dumps(
            {"result": self.result, "request": request(), "worksheet": self.sheet()}).encode())
        self.assertEqual(st, 200, data[:300])
        return data

    def test_the_workbook_lists_the_projects_behind_each_price(self):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(self.export("/api/worksheet/export/xlsx")), data_only=True)
        self.assertEqual(wb.sheetnames, ["OPCC", "Summary", "Lines", "References"])
        text = " ".join(str(c.value) for s in wb.worksheets for row in s.iter_rows() for c in row if c.value is not None)
        self.assertIn("Same-item price from", text)
        self.assertIn("earlier city bids of the same item, at this bid's year and quantity", text)
        self.assertFalse(has_cjk(text))
        rows = list(wb["References"].iter_rows(min_row=2, values_only=True))
        head, rows = rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]
        for h in ("Median $/unit at this bid's year and quantity", "Quantity factor", "Inflation factor", "source_url"):
            self.assertIn(h, head)
        self.assertEqual({r["Reference use"] for r in rows}, {"Behind the model's price"})
        self.assertEqual(len(rows), sum(min(5, x["n_refs"]) for x in self.refs["lines"]))
        self.assertTrue(all(r["Letting date"] < PAST for r in rows))

    def test_the_pdf_is_made(self):
        self.assertTrue(self.export("/api/worksheet/export/pdf").startswith(b"%PDF"))

    def test_the_estimates_own_export(self):
        st, _, data, _ = app.dispatch("POST", "/api/export/csv", {"Content-Type": "application/json"}, json.dumps(
            {"result": self.result, "request": request()}).encode())
        self.assertEqual(st, 200)
        blocks = [r[0] for r in csv.reader(io.StringIO(data.decode("utf-8-sig"))) if r and r[0].startswith("## ")]
        self.assertIn("## Line references (top 5 per line)", blocks)


# ===========================================================================
class SimilarProjects(City):
    """The similar projects under the worksheet. Their rule: tests/test_similar_projects.py."""

    @classmethod
    def setUpClass(cls):
        """A schedule like an earlier project: its own items, a lump sum, and an item that nobody has bid."""
        rows = collections.defaultdict(dict)
        for x in ENG.tab.quotes:
            if x.low and x.quantity and x.unit and not ignored(x.text, x.unit):
                rows[x.project].setdefault((x.wording, x.unit), x)
        cls.project = max((x.date, x.project) for x in ENG.panel.lettings if x.date < PAST and 6 <= len(rows[x.project]) <= 12)[1]
        cls.own = [item(n, x.text, x.unit, x.quantity) for n, x in enumerate(rows[cls.project].values(), 1)]
        cls.items = cls.own + [YOURS[0][0], YOURS[1][0]]

    def setUp(self):
        super().setUp()
        read(self.items)
        self.similar = self.ask()["similar"]

    def ask(self, items=None, **more):
        st, r = api("POST", "/api/worksheet/refs", {"request": request(items or self.items, **more)})
        self.assertEqual(st, 200, r)
        return r

    def test_they_come_from_the_references_of_the_lines(self):
        self.assertTrue(1 <= len(self.similar) <= 4)
        (own,) = [x for x in self.similar if x["key"] == self.project]
        self.assertEqual(own["shared_lines"], len(self.own))           # the project has all its own items
        keys = {x["item_no"]: {y["key"] for y in ENG.references(request(self.items), x["row_id"])["references"]} for x in self.own}
        for x in self.similar:
            self.assertLess(x["date"], PAST)
            self.assertEqual([y["item_no"] for y in x["lines"]], [n for n, theirs in keys.items() if x["key"] in theirs])
            self.assertEqual((x["shared_lines"], x["compared_lines"]), (len(x["lines"]), len(self.own) + 1))
            self.assertGreaterEqual(2 * x["shared_lines"], x["compared_lines"])
        self.assertFalse(has_cjk(self.similar))

    def test_a_project_with_less_than_half_of_the_items_is_not_listed(self):
        unknown = [item(50 + n, "Unobtainium Lattice Deflector Type %d" % n, "EA", 3) for n in range(len(self.own))]
        for more, listed in ((unknown, True), (unknown + [YOURS[1][0]], False)):
            read(self.own + more)
            keys = [x["key"] for x in self.ask(self.own + more)["similar"]]
            self.assertEqual(self.project in keys, listed, "%d of %d" % (len(self.own), len(self.own + more)))

    def test_a_card_says_what_the_whole_bid_says(self):
        ENG.tabs.ensure()
        for x in self.similar:
            bid = ENG.tabs.view(x["key"], ENG)
            totals = [b["total"] for b in bid["bidders"]]
            self.assertEqual((x["project"], x["work_type"], x["bidders"]), (bid["project"], bid["work_type"], bid["n_bidders"]))
            self.assertAlmostEqual(x["low_total"], min(totals), places=2)
            self.assertAlmostEqual(x["middle_total"], statistics.median(totals), places=2)
            lines = {(y["dn"], y["unit"].upper()) for y in bid["lines"]}
            for m in (m for y in x["lines"] for m in y["match"]):
                self.assertIn((m["dn"], m["unit"].upper()), lines)     # the page marks it there

    def test_no_price_uses_them(self):
        self.assertNotIn("similar", ENG.estimate(request(self.items)))
        users = []
        for name in os.listdir(WEB):
            if name.endswith(".py"):
                with open(os.path.join(WEB, name), encoding="utf-8") as f:
                    users += [name] * bool(re.search(r"^\s*(?:import|from) similar_projects", f.read(), re.M))
        self.assertEqual(users, ["engine_production.py"])
        # the type of work counts for them and for no line
        other = self.ask(work_type="pavement")
        self.assertEqual(other["lines"], self.ask()["lines"])
        self.assertTrue(all(x["same_work_type"] == (x["work_type"] == "Pavement") for x in other["similar"]))


# ===========================================================================
class Accuracy(unittest.TestCase):
    """city_accuracy.json: how close such prices came, by the number of earlier projects."""

    def setUp(self):
        self.a = ENG.city.accuracy

    def test_every_number_of_projects_has_its_figure(self):
        groups = self.a.lines
        self.assertEqual((groups[0]["from"], groups[-1]["to"]), (1, None))
        for g, following in zip(groups, groups[1:]):
            self.assertEqual(g["to"] + 1, following["from"])
        for g in groups:
            for n in {g["from"], g["to"] or 500}:
                b = self.a.badge(n)
                self.assertEqual(b["text"], "typically ±%.0f%%" % (100 * g["half_within"]))
                self.assertEqual(b["tier"], "good" if g["half_within"] <= 0.25 else "fair" if g["half_within"] <= 0.5 else "poor")
                self.assertIn("median bid", b["tooltip"])
        self.assertEqual((self.a.badge(0)["tier"], self.a.badge(0)["text"]), ("none", ""))

    def test_the_figures_for_whole_schedules(self):
        m = ENG.options()["accuracy"]
        self.assertEqual(m["lettings"], self.a.projects["lettings"])
        self.assertLessEqual(m["p80_under"], 0.20)                     # the floor of every change (docs/METHOD.md)
        shares = [share for _, share in m["under_curve"]]
        self.assertEqual(shares, sorted(shares, reverse=True))

    def test_the_overshoot_is_that_of_the_jobs_where_p80_was_not_under(self):
        import build_city_accuracy as b
        job = lambda low: {"pk": str(low), "D": "2025-01-01", "lines": 3, "low": low, "half": 100.0, "p70": 0.9, "p80": 0.8}
        line = [{"pk": "1", "refs": n, "med": 1.0, "half": 1.0} for n, _ in b.GROUPS]
        out = b.build({"projects": [job(100.0), job(62.5), job(250.0)], "lines": line})["projects"]      # P80 is 125
        self.assertEqual((out["p80_under"], out["median_overshoot"]), (0.3333, 0.625))                  # 25% and 100% above

    def test_the_builder_reproduces_the_file(self):
        import build_city_accuracy as b
        score = os.path.join(ROOT, "data", "llm_labels", "fwdtest", "program", "score_every_line.json")
        if not os.path.exists(score):
            self.skipTest("no scored back-test in this checkout")
        with open(score, encoding="utf-8") as f:
            doc = json.loads(json.dumps(b.build(json.load(f))))
        self.assertEqual((doc["projects"], doc["lines"]), (self.a.projects, self.a.lines))


# ===========================================================================
class Page(unittest.TestCase):
    """What app.js does about the matching (the suite has no JavaScript engine)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(WEB, "static", "app.js"), encoding="utf-8") as f:
            cls.js = f.read()

    def function(self, name):
        i = self.js.index("function %s(" % name)
        return self.js[i:self.js.index("\n}\n", i)]

    def test_it_knows_every_state_of_the_server(self):
        self.assertIn("['waiting', 'reading'].includes(S.match.state)", self.js)
        self.assertIn("const MATCH_OFF = ['no_model', 'no_library'];", self.js)
        self.assertIn("m.state === 'error'", self.function("renderMatchNote"))
        for reason in ("lump_sum", "no_unit", "no_history", "not_matched"):
            self.assertIn(reason, self.function("yourPriceReason"))

    def test_the_similar_projects_come_with_the_references(self):
        self.assertIn("S.ws.similar = x.similar;", self.js)
        self.assertEqual(self.js.count("renderSimilar();"), 3)         # a new result, its references, an error
        for state in ("could not be loaded", "Looking for similar projects", "No earlier city project"):
            self.assertIn(state, self.function("renderSimilar"))
        with open(os.path.join(WEB, "static", "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertTrue(page.index('id="p-worksheet"') < page.index('id="r-similar"') < page.index('id="r-competition"'))
        self.assertIn('href="#p-similar">Similar projects</a>', page)

    def test_an_answer_about_an_older_takeoff_is_dropped(self):
        body = self.function("askMatch")
        self.assertIn("if (round !== matchRound) return;", body)
        self.assertIn("l.classificationVersion !== version", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
