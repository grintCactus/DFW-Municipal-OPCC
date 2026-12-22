"""The rules of Same-Item Matching and of the city price, on a small made-up library. No table, no model, some seconds.

    .venv/bin/python -m unittest tests/test_same_item_matching.py
"""
import http.server
import json
import math
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import folders                                                                  # noqa: E402, F401 (puts web/, shared/ and data_intake/ on the path)
import city_line_price                                                          # noqa: E402
import city_reference_list                                                      # noqa: E402
from same_item_matching import attribute_check, same_item_judge                 # noqa: E402
from same_item_matching.matching import SameItemMatching                        # noqa: E402
from same_item_matching.support import deepseek, uniform_writing                # noqa: E402
from same_item_matching.support.city_history import Bid, CityHistory            # noqa: E402
from same_item_matching.support.library import LINKS, WORD_COUNTS, WORDINGS, Library    # noqa: E402
from same_item_matching.support.meaning import Vectors                          # noqa: E402

LINE, MAIN, PIPE, BIG, BARE = ("8 in pvc water line", "8 in pvc water main", "8 in pvc pipe for water", "12 in pvc water line",
                               "water line")
NEW = "8 in pvc water line with tracer wire"                 # no city has bid it
TODAY = "2025-01-01"
ROWS = [("A", LINE, 50.0, "2024-03-01"), ("B", MAIN, 52.0, "2023-03-01"), ("C", PIPE, 48.0, "2022-03-01"),
        ("D", BIG, 90.0, "2024-04-01"), ("E", BARE, 70.0, "2024-05-01"), ("F", LINE, 99.0, "2025-01-01")]
TIES = [(LINE, MAIN), (MAIN, PIPE), (LINE, BIG), (BARE, PIPE)]
OLD_COUNTS = uniform_writing._counts["path"]


def tearDownModule():
    uniform_writing.use_counts(path=OLD_COUNTS)


class Judge:
    """In DeepSeek's place: marks from a table {candidate: mark}, others N."""

    def __init__(self, marks=None):
        self.marks, self.asked, self.lists = marks or {}, [], []

    def available(self):
        return True

    def ask(self, questions):
        for kind, question in questions:
            self.asked.append(kind)
            yield (kind, question), "item: water line\ntype: none" if kind == "attributes" else self.judge(question)

    def judge(self, question):
        new, rows = question.split("\nCandidates:\n")
        texts = [re.sub(r" \[units.*", "", row.split(". ", 1)[1]) for row in rows.split("\n\n")[0].split("\n")]
        self.lists.append((new, texts))
        return "\n".join("%d|%s" % (i, self.marks.get(t, "N")) for i, t in enumerate(texts, 1))


def matching(model, rows=ROWS, ties=TIES):
    wordings = sorted({w for _, w, _, _ in rows})
    with tempfile.TemporaryDirectory() as folder:
        def write(name, rows_):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write("\n".join(map(json.dumps, rows_)))
        write(WORDINGS, [{"key": w, "text": w, "item": "", "label": ["install", "water line", ""], "attributes": {}}
                         for w in wordings])
        write(LINKS, [{"a": a, "b": b, "unit": "LF"} for a, b in ties])
        write(WORD_COUNTS, [{}])
        library = Library(folder)
        uniform_writing.word_counts()                        # read while the folder is there
    texts = [*wordings, NEW]
    vocabulary = sorted({x for t in texts for x in t.split()})
    matrix = np.array([[float(x in t.split()) for x in vocabulary] for t in texts])
    vectors = Vectors(matrix / np.linalg.norm(matrix, axis=1, keepdims=True), {t: i for i, t in enumerate(texts)})
    history = CityHistory([(p, w, "LF", price, 100.0, d[:4]) for p, w, price, d in rows], {p: d for p, _, _, d in rows})
    return SameItemMatching(library, history, vectors, model)


def read(m, wording, unit="LF", date=TODAY):
    """(state, {reference: how it came in}) after the model has read the line."""
    line = m.line(wording, unit, date, wording)
    m.prepare([line])
    found = m.find(line)
    return found.state, dict(found.wordings)


class Matching(unittest.TestCase):
    def test_the_judges_pick_and_what_is_tied_to_it(self):
        m = matching(Judge({LINE: "S", BIG: "S", MAIN: "K"}))
        # 12 inch: marked the same, stopped by the Attribute Check, as a start and as a link. One step along the graph only.
        self.assertEqual(read(m, NEW), ("found", {LINE: "start", MAIN: "linked"}))
        line = m.line(NEW, "LF", TODAY, NEW)
        self.assertEqual([b.project for _, b in m.bids(line, m.find(line).wordings)], ["A", "B"])     # F is of the same day

    def test_a_vague_start_is_used_alone(self):
        self.assertEqual(read(matching(Judge({BARE: "S"})), NEW), ("found", {BARE: "start"}))

    def test_no_same_item_is_no_reference(self):
        model = Judge({LINE: "K", MAIN: "R", BIG: "S"})      # 12 inch: marked the same, stopped by the Attribute Check
        self.assertEqual(read(matching(model), NEW), ("none", {}))
        self.assertEqual(model.asked, ["attributes", "judge"])

    def test_a_wording_bid_before_is_its_own_reference_and_the_judge_reads_the_others(self):
        many = [("P%d" % i, LINE, 50.0, "2024-06-0%d" % i) for i in range(1, 10)]
        for rows in (ROWS, ROWS + many):                     # in how many projects it was bid before makes no difference
            model = Judge({PIPE: "S"})
            m = matching(model, rows)
            before = m.find(m.line(LINE, "LF", TODAY, LINE))
            self.assertEqual((before.state, dict(before.wordings), before.complete), ("found", {LINE: "own", MAIN: "linked"}, False))
            self.assertEqual(read(m, LINE), ("found", {LINE: "own", MAIN: "linked", PIPE: "start", BARE: "linked"}))
            self.assertEqual(model.asked, ["judge"])         # once
            self.assertNotIn(LINE, model.lists[0][1])

    def test_the_judge_reads_40_others_beside_the_lines_own_wording(self):
        others = [("Q%d" % i, "%s type %d" % (LINE, i), 50.0, "2024-01-01") for i in range(50)]
        model = Judge()
        m = matching(model, ROWS + others)
        read(m, LINE)
        self.assertEqual(len(model.lists[0][1]), 40)
        self.assertNotIn(LINE, model.lists[0][1])

    def test_only_lettings_before_the_bid_date_and_of_the_unit(self):
        self.assertEqual(read(matching(Judge({LINE: "S", PIPE: "S"})), NEW, date="2023-01-01"), ("found", {PIPE: "start"}))
        self.assertEqual(read(matching(Judge({LINE: "S"})), NEW, date="2022-03-01"), ("none", {}))
        self.assertEqual(read(matching(Judge({LINE: "S"})), NEW, unit="EA"), ("none", {}))
        model = Judge()
        read(matching(model), NEW, date="2023-03-01")        # MAIN was first bid on that day
        self.assertEqual(model.lists[0][1], [PIPE])

    def test_allowances_and_lump_sums_are_left_to_a_person(self):
        model = Judge({LINE: "S"})
        m = matching(model)
        for text, unit, why in (("testing allowance", "EA", "allowance"), ("water line, lump sum", "LF", "lump sum"),
                                (LINE, "LS", "lump sum"), ("mobilization", "EA", "lump sum")):
            found = m.find(m.line(text, unit, TODAY, text))
            self.assertEqual((found.state, found.reason, found.wordings), ("ignored", why, []), text)
        self.assertEqual(model.asked, [])

    def test_a_line_is_read_once_and_the_library_stays_as_it_is(self):
        model = Judge({LINE: "S"})
        m = matching(model)
        ties = {k: set(v) for k, v in m.library.graph.items()}
        self.assertEqual(read(m, NEW), read(m, NEW))
        self.assertEqual(model.asked, ["attributes", "judge"])
        self.assertEqual(m.library.graph, ties)
        self.assertNotIn(NEW, m.library)

    def test_without_a_model_a_new_wording_stays_unread(self):
        m = matching(None)
        line, known = m.line(NEW, "LF", TODAY, NEW), m.line(LINE, "LF", TODAY, LINE)
        self.assertEqual(m.prepare([line, known]), [line, known])
        self.assertEqual((m.find(line).state, m.find(known).state), ("unread", "found"))

    def test_an_opening_of_the_page_has_answers_of_its_own(self):
        model = Judge({LINE: "S"})
        m = matching(model)
        one, two = m.opening(deepseek.Answers()), m.opening(deepseek.Answers())
        self.assertEqual(read(one, NEW), ("found", {LINE: "start", MAIN: "linked"}))
        self.assertEqual(model.asked, ["attributes", "judge"])
        self.assertEqual(two.find(two.line(NEW, "LF", TODAY, NEW)).state, "unread")     # what one has read is not two's
        self.assertEqual((len(m.answers), len(two.answers)), (0, 0))
        self.assertEqual(read(two, NEW), read(one, NEW))
        self.assertEqual(model.asked, ["attributes", "judge"] * 2)                       # two asks again, one does not
        self.assertIs(two._lists, one._lists)                                             # the candidate lists are shared
        self.assertIs(two.model, m.model)


class Marks(unittest.TestCase):
    """How the Judge's reply is read."""

    TEXTS = ["storm drain inlet", "storm drain inlet with trench safety", "inlet", "drain pipe", "valve"]

    def marks(self, first, letters="SDWKN"):
        return same_item_judge.marks("\n".join([first, *("%d|%s" % x for x in enumerate(letters, 1))]), self.TEXTS)

    def test_three_marks_mean_the_same_item(self):
        self.assertEqual(self.marks("inlet|inlet|install||size||no"), {1: "S", 2: "S", 3: "S", 4: "K", 5: "N"})
        self.assertEqual(self.marks("inlet|inlet|install||size||no", "SD"), {1: "S", 2: "S"})       # the others have no mark
        self.assertEqual(same_item_judge.marks("no marks here\n9|S", self.TEXTS), {})

    def test_an_addition_that_costs_has_to_be_named_by_the_candidate(self):
        self.assertEqual(self.marks("x|inlet|install|||trench safety system|yes"), {1: "R", 2: "S", 3: "R", 4: "K", 5: "N"})
        self.assertEqual(self.marks("x|inlet|install|||trench safety system|no"), {1: "S", 2: "S", 3: "S", 4: "K", 5: "N"})
        self.assertEqual(self.marks("x|inlet|install||||yes"), {1: "S", 2: "S", 3: "S", 4: "K", 5: "N"})


class Asking(unittest.TestCase):
    """DeepSeek's side is a made-up server on this computer. answers: what it says in turn, a status or a (finish reason, text)."""

    def setUp(self):
        test, self.answers, self.got = self, [], []

        class Server(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                test.got.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                now = test.answers.pop(0) if test.answers else ("stop", "1|S")
                body = b"" if isinstance(now, int) else json.dumps(
                    {"choices": [{"finish_reason": now[0], "message": {"content": now[1]}}]}).encode()
                self.send_response(now if isinstance(now, int) else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for patch in (mock.patch.object(deepseek, "URL", "http://127.0.0.1:%d/" % server.server_address[1]),
                      mock.patch.object(deepseek.time, "sleep"), mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "made up"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.model = deepseek.DeepSeek()

    def test_what_is_sent(self):
        line, unit, others = "8 in pvc water line", "LF", [("8 in pvc water main", "")]
        questions = [("judge", same_item_judge.question(line, unit, "", others)), ("attributes", attribute_check.question(line, ""))]
        self.assertEqual(dict(self.model.ask(questions)), dict.fromkeys(questions, "1|S"))
        sent = {body["messages"][1]["content"]: body for _, body in self.got}
        self.assertEqual(set(sent), {q for _, q in questions})
        for kind, q in questions:
            body = sent[q]
            self.assertEqual((body["model"], body["thinking"], body["messages"][0]["content"]),
                             ("deepseek-flash", {"type": "disabled"}, deepseek.KINDS[kind][0]))
        self.assertTrue(questions[0][1].startswith("Query: 8 in pvc water line [units: LF]\nCandidates:\n1. 8 in pvc water main [units: LF]\n\n"))
        self.assertEqual({h["Authorization"] for h, _ in self.got}, {"Bearer made up"})

    def test_a_passing_failure_is_tried_again(self):
        self.answers += [503, 429, ("length", "1|S"), ("stop", "1|K")]          # busy, too many, cut off, then an answer
        self.assertEqual(list(self.model.ask([("judge", "q")])), [(("judge", "q"), "1|K")])
        self.answers += [500] * deepseek.TRIES
        with self.assertRaisesRegex(deepseek.ModelError, "no answer"):
            list(self.model.ask([("judge", "q")]))

    def test_a_refusal_stops_at_once_and_keeps_what_was_answered(self):
        for status, why in ((401, "does not accept the key"), (402, "balance is used up"), (400, "rejected")):
            self.got.clear()
            self.answers += [("stop", "1|S"), status]
            replies = []
            with mock.patch.object(deepseek, "AT_ONCE", 1), self.assertRaisesRegex(deepseek.ModelError, why) as e:
                for x in self.model.ask([("judge", str(i)) for i in range(50)]):
                    replies.append(x)
            self.assertEqual(replies[0], (("judge", "0"), "1|S"))
            self.assertLess(len(self.got), 50)
            self.assertNotIn("made up", str(e.exception))

    def test_without_a_key_nothing_can_be_asked(self):
        self.assertTrue(self.model.available())
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            self.assertFalse(deepseek.DeepSeek().available())

    def test_answers_stay_in_memory_unless_a_file_is_named(self):
        answers = deepseek.Answers()
        with mock.patch("builtins.open", side_effect=AssertionError("a file was opened")):
            answers.update({("judge", "q"): "1|S"})
        self.assertEqual((answers.path, answers.get(("judge", "q")), len(answers)), (None, "1|S", 1))

    def test_a_stand_in_can_only_be_on_this_computer(self):
        for url, to in (("http://127.0.0.1:9/x", "http://127.0.0.1:9/x"), ("http://localhost:9/", "http://localhost:9/"),
                        ("https://example.com/x", deepseek.URL), ("http://127.0.0.1.example.com:9/", deepseek.URL),
                        ("http://localhost:9@example.com/", deepseek.URL), ("", deepseek.URL)):
            with mock.patch.dict(os.environ, {"DEEPSEEK_URL": url}):
                self.assertEqual(deepseek.DeepSeek()._address, to, url)

    def test_answers_are_kept_and_belong_to_the_model_and_its_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "more", "answers.jsonl")
            deepseek.Answers(path).update({("judge", "q"): "1|S", ("attributes", "q"): "item: pipe"})
            with open(path, "a", encoding="utf-8") as f:
                f.write('{"kind": "judge", "prompt": "x", "question": "y", "reply": "of another prompt"}\n{"kind": "ju')
            again = deepseek.Answers(path)
            self.assertEqual((len(again), again.get(("judge", "q")), again.get(("judge", "z"))), (2, "1|S", None))
            with mock.patch.object(deepseek, "MODEL", "another model"):
                self.assertEqual(len(deepseek.Answers(path)), 0)


class Price(unittest.TestCase):
    INDEX = staticmethod(lambda year: {"2024": 1.1, "2025": 1.0}.get(year))

    def price(self, bids, quantity=100.0):
        return city_line_price.line_price([("w", b) for b in bids], quantity, "2025-06-30", self.INDEX)[0]

    def slope(self, bids):
        return city_line_price.quantity_slope([("w", b) for b in bids], self.INDEX)

    def test_half_all_projects_and_half_the_newest(self):
        p = self.price([Bid("2025-02-01", "A", 60.0, 100.0, "2025"), Bid("2025-02-01", "A", 80.0, 100.0, "2025"),
                        Bid("2024-03-01", "B", 50.0, 100.0, "2024"), Bid("2020-03-01", "C", 40.0, 100.0, "2020")])
        # A counts once with the middle of its two lines: 70; B 50 x 1.1 = 55; C is too old for the index: 40
        self.assertEqual((p.projects, p.lines, p.window, p.newest, p.middle), (3, 4, 12, 1, 55.00000000000001))
        self.assertAlmostEqual(p.price, math.sqrt(55.0 * 70.0))

    def test_the_window_widens_until_it_holds_a_project(self):
        old = Bid("2019-01-01", "Z", 10.0, 100.0, "2025")
        for date, window in (("2024-06-30", 12), ("2024-06-29", 24), ("2023-06-30", 24), ("2022-06-30", 36), ("2022-06-29", None)):
            p = self.price([old, Bid(date, "A", 40.0, 100.0, "2025")])
            self.assertEqual(p.window, window, date)
            self.assertAlmostEqual(p.price, 25.0 if window is None else math.sqrt(25.0 * 40.0))
        self.assertIsNone(self.price([]))

    def test_one_project_takes_the_common_slope(self):
        bid = Bid("2025-02-01", "A", 10.0, 100.0, "2025")
        self.assertAlmostEqual(self.price([bid], quantity=200.0).price, 10.0 * 2 ** -0.1)
        self.assertAlmostEqual(self.price([bid], quantity=200.0).slope, -0.1)
        p = self.price([bid._replace(quantity=None)], quantity=5.0)
        self.assertEqual((p.price, p.slope), (10.0, -0.1))

    def test_the_quantity_factor_stays_between_a_quarter_and_four(self):
        bid = Bid("2025-02-01", "A", 10.0, 100.0, "2025")
        self.assertEqual([self.price([bid], quantity=q).price for q in (1e9, 1e-5)], [2.5, 40.0])

    @staticmethod
    def sizes(slope, n=13):
        """n projects, each e times as large as the one before; their prices go with the quantity exactly as slope says."""
        return [Bid("2025-01-%02d" % (i + 1), "P%d" % i, 50.0 * math.exp(slope * i), math.exp(i), "2025") for i in range(n)]

    def test_a_line_reads_its_slope_from_its_own_projects(self):
        s, pull = 182.0, math.exp(2.5)                             # 182: the squares of -6 .. 6
        for true in (-0.4, -0.2, 0.0):
            self.assertAlmostEqual(self.slope(self.sizes(true)), (true * s - 0.1 * pull) / (s + pull))
        p = self.price(self.sizes(-0.4), quantity=math.exp(6))
        self.assertAlmostEqual(p.slope, self.slope(self.sizes(-0.4)))
        self.assertAlmostEqual(p.price, 50.0 * math.exp(-2.4))     # the line is as large as the middle project

    def test_the_slope_has_its_limits(self):
        self.assertEqual([self.slope(self.sizes(x)) for x in (-2.0, 1.0)], [-0.6, 0.1])

    def test_projects_of_nearly_one_size_leave_the_common_slope(self):
        a, b = Bid("2025-01-01", "A", 10.0, 100.0, "2025"), Bid("2025-01-02", "B", 20.0, 110.0, "2025")
        self.assertAlmostEqual(self.slope([a, b]), -0.1, delta=0.005)

    def test_in_the_slope_a_project_counts_once_and_without_inflation(self):
        other = Bid("2025-02-01", "B", 8.0, 900.0, "2025")
        lines = [Bid("2024-03-01", "A", 10.0, 100.0, "2024"), Bid("2024-03-01", "A", 30.0, 300.0, "2024"), other]
        once = [Bid("2024-03-01", "A", 22.0, 200.0, "2025"), other]
        self.assertAlmostEqual(self.slope(lines), self.slope(once))
        self.assertEqual(self.slope(lines), self.slope(lines + [Bid("2025-03-01", "C", 500.0, None, "2025")]))

    def test_months_back_keeps_to_the_months_last_day(self):
        back = city_line_price.months_back
        self.assertEqual([back("2024-03-31", 1), back("2023-03-31", 1), back("2025-01-15", 12), back("2024-02-29", 12)],
                         ["2024-02-29", "2023-02-28", "2024-01-15", "2023-02-28"])


class ListOrder(unittest.TestCase):
    def test_likeness_then_age_then_quantity_then_the_newer_one(self):
        far, near = "concrete driveway", "8 in pvc water line"
        bids = [(far, Bid("2025-05-01", "far but new", 1.0, 100.0, "2025")),
                (near, Bid("2023-05-01", "two years old", 1.0, 100.0, "2023")),
                (near, Bid("2025-01-01", "new, other quantity", 1.0, 900.0, "2025")),
                (near, Bid("2024-08-01", "new, same quantity", 1.0, 100.0, "2024")),
                (near, Bid("2024-09-01", "newer, same quantity", 1.0, 100.0, "2024")),
                (far, Bid("2025-01-01", "new, other quantity", 1.0, 100.0, "2025"))]
        found = city_line_price.projects(bids, 100.0, lambda year: 1.0, -0.2)
        rows = city_reference_list.in_order(found, near, "2025-06-30", 100.0, lambda w: w)
        self.assertEqual([p.project for p, _ in rows], ["newer, same quantity", "new, same quantity", "new, other quantity",
                                                        "two years old", "far but new"])
        self.assertEqual([w for _, w, _ in rows[2][1]], [near, far])       # listed once, its best line first

    def test_the_four_steps_of_likeness(self):
        new = "alpha bravo carbon delta echo"
        for n, step in ((5, 0), (4, 0), (3, 1), (2, 2), (1, 3), (0, 3)):
            self.assertEqual(city_reference_list.step(new, " ".join(new.split()[:n]) or "zulu"), step, n)


if __name__ == "__main__":
    unittest.main()
