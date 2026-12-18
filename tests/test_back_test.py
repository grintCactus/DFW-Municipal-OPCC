"""back_test.py: which projects and lines count, that both sides are summed over the same lines, and how the locked test set is kept.

    .venv/bin/python -m unittest tests/test_back_test.py

On made-up bids and made-up prices: no table of data/clean, no model, a second.
"""
import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import back_test as B                                                           # noqa: E402 (through folders.py it finds web/ and shared/)
from test_estimate import JOB, panel, read, row                                 # noqa: E402

THREE = ("first", "second", "third")


def job(name=JOB, bidders=THREE, **more):
    """Four lines of a job, each priced by all of its bidders: 10, 11, 12 a unit for 100, 200, 300 and 400 units."""
    return [row(10 + i, b, project_key=name, desc_norm="item %d" % n, description="Item %d" % n, quantity=100 * n, **more)
            for n in (1, 2, 3, 4) for i, b in enumerate(bidders)]


def projects(rows):
    quotes, dates, _ = read(rows)
    return B.projects(quotes, dates)


class WhatCounts(unittest.TestCase):
    def test_the_lines_of_a_project(self):
        extra = [row(9, "first", desc_norm="priced by one", quantity=5), row(9, "first", desc_norm="priced by two", quantity=5),
                 row(8, "second", desc_norm="priced by two", quantity=5), row(9, "first", desc_norm="no quantity", quantity="")]
        extra += [row(500, b, desc_norm=w, unit=u, quantity=1) for b in THREE for w, u in (("mobilization", "LS"), ("owner allowance", "EA"))]
        p, = projects(job() + extra)
        self.assertEqual([(it["description"], it["desc_norm"], it["unit"], it["quantity"]) for it in p.items][:2],
                         [("Item 1", "item 1", "LF", 100.0), ("Item 2", "item 2", "LF", 200.0)])
        self.assertEqual([it["desc_norm"] for it in p.items], ["item 1", "item 2", "item 3", "item 4", "priced by two"])
        self.assertEqual((p.name, p.date, p.bidders, p.awarded), (JOB, "2024-03-05", 3, "first"))
        self.assertEqual(p.amounts[0], {"first": 1000.0, "second": 1100.0, "third": 1200.0})

    def test_the_projects(self):
        """Three bidders or more, one of them awarded the job, and a date; the earliest first."""
        rows = job("late", bid_date="2025-01-02") + job("early") + job("two bidders", THREE[:2])
        rows += job("nobody awarded", is_low_bidder="False") + job("two awarded", is_low_bidder="True")
        rows += job("no date", bid_date="", date_precision="")
        self.assertEqual([p.name for p in projects(rows)], ["early", "late"])


class Comparison(unittest.TestCase):
    """estimate() stands in: every line 20 a unit at the level of the middle bidder, P70 nine tenths of it."""

    def scored(self, rows, without=()):
        p, = projects(rows)

        def estimate(tab, items, bidders, date):
            self.assertEqual((bidders, date), (p.bidders, p.date))
            trace = [{"price": None if it["desc_norm"] in without else 20.0, "n_projects": 7, "same_item": "found"} for it in items]
            total = sum(20.0 * it["quantity"] for it, t in zip(items, trace) if t["price"])
            return {"trace": trace, "market_total": total, "expected_low": 0.8 * total, "expected_low_p70": 0.9 * total,
                    "expected_low_p80": total}
        with mock.patch.object(B.estimate_low_bid, "estimate", estimate):
            return B.scored(None, p)

    def test_both_sides_are_summed_over_the_same_lines(self):
        s = self.scored(job(), without=("item 4",))
        self.assertEqual((s.low, s.middle, s.p80, s.unpriced), (6000.0, 6600.0, 12000.0, 1))
        self.assertEqual([tuple(x) for x in s.lines], [(7, 20.0 * q, 0.9, 11.0 * q) for q in (100, 200, 300)])
        f = B.figures([s])
        self.assertAlmostEqual(f["line, times off"], 20 * 0.9 / 11)
        self.assertAlmostEqual(f["P70, off the middle total"], 10800 / 6600 - 1)
        self.assertEqual((f["low bid above P70"], f["low bid above P80"], f["lines"]), (0, 0, 3))

    def test_a_project_that_cannot_be_compared(self):
        self.assertIsNone(self.scored(job(), without=("item 3", "item 4")))                          # two lines are left
        a_line_the_winner_left_out = [r for r in job() if (r["desc_norm"], r["bidder_norm"]) != ("item 1", "first")]
        self.assertIsNone(self.scored(a_line_the_winner_left_out))
        self.assertIsNotNone(self.scored(a_line_the_winner_left_out, without=("item 1",)))


class LockedSet(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = os.path.join(folder.name, "log.csv")
        table = panel(folder.name, job("open") + job("locked", source_set="public_test"))
        self.tables = mock.Mock(missing="", quotes=read(job("open"))[0], dates={"open": "2024-03-05"})
        self.stored = os.path.join(folder.name, "llm_labels")
        for target, name, value in ((B, "LOCKED", os.path.join(folder.name, "no file")), (B.city_bids, "PANEL", table), (B, "LOG", self.log),
                                    (B.estimate_low_bid, "Tables", lambda: self.tables), (B, "open_questions", lambda tab, some: self.open),
                                    (B, "STORED", self.stored)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.open, self.seen = set(), []

    def run_(self, *words):
        def scored(tab, p):
            self.seen.append(p.name)
            return B.Scored(p.name, p.date, 8.0, 9.0, 10.0, 8.0, 9.0, [B.Line(1, 10.0, 0.9, 9.0)], 0, 0)
        with mock.patch.object(B, "scored", scored), mock.patch.object(sys, "argv", ["back_test.py", *words]), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            B.main()
        return out.getvalue()

    def logged(self):
        with open(self.log, encoding="utf-8", newline="") as f:
            return [(r["action"], r["decision_registered_in"]) for r in csv.DictReader(f)]

    def stored_answer(self, folder, reply):
        B.deepseek.Answers(os.path.join(self.stored, folder, "answers.jsonl")).update({("judge", "a question"): reply})

    def test_the_stored_answers_are_read_in_the_order_of_their_names(self):
        self.stored_answer("deepseek_answers_b", "1|N")
        self.stored_answer("deepseek_answers_a", "1|S")
        self.stored_answer("other_answers", "2|S")
        self.run_()
        answers = self.tables.same_item.answers
        self.assertEqual((len(answers), answers.get(("judge", "a question")), answers.path), (1, "1|S", None))

    def test_the_answers_of_a_file_take_the_place_of_the_stored_ones(self):
        self.stored_answer("deepseek_answers_a", "1|N")
        file = os.path.join(os.path.dirname(self.log), "answers.jsonl")
        B.deepseek.Answers(file).update({("judge", "a question"): "1|S"})
        self.run_("--answers", file)
        answers = self.tables.same_item.answers
        self.assertEqual((len(answers), answers.get(("judge", "a question")), answers.path), (1, "1|S", None))

    def test_what_it_is_asked_is_kept_with_the_stored_answers(self):
        self.run_("--ask")
        self.assertEqual(self.tables.same_item.answers.path, os.path.join(self.stored, B.ASKED, "answers.jsonl"))
        self.assertTrue(B.ASKED.startswith("deepseek_answers_"))

    def test_an_ordinary_run_does_not_see_it(self):
        self.run_()
        self.assertEqual((self.seen, os.path.exists(self.log)), (["open"], False))

    def test_a_run_on_it_is_noted_before_and_after(self):
        self.run_("--locked", "decision 12")
        self.assertEqual(self.seen, ["locked"])
        self.assertEqual(self.logged(), [("back_test.py --locked started", "decision 12"), ("back_test.py --locked done", "decision 12")])

    def test_it_is_not_scored_without_a_reason_or_with_open_questions(self):
        with self.assertRaises(SystemExit):
            self.run_("--locked", " ")
        self.open = {("judge", "a question")}
        with self.assertRaisesRegex(SystemExit, "not scored before"):
            self.run_("--locked", "decision 12")
        self.assertEqual((self.seen, os.path.exists(self.log)), ([], False))


if __name__ == "__main__":
    unittest.main()
