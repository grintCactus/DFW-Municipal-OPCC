"""Which earlier projects are shown beside a schedule, and in which order (web/similar_projects.py).

    .venv/bin/python tests/test_similar_projects.py            # or web/run.py --test

The schedules and the projects are made up, so nothing of data/ is needed. With the real bids: tests/test_city.py, SimilarProjects.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import folders                                                # noqa: E402,F401 (puts web/ and shared/ on the path)
from city_bids import Letting                                 # noqa: E402
import similar_projects                                       # noqa: E402

BID = "2026-03-02"


def line(number, money, *projects, owner=""):
    """A line of the schedule with a price, as city_engine.CityEngine.references hands it over. projects: the earlier ones that have
    the same item. owner: the project of the schedule's own owner."""
    return {"status": "priced", "item_no": str(number), "description": "Item %d" % number, "unit": "SY", "quantity": 10.0,
            "market_unit_price": money / 10, "p50_unit_price": 0.9 * money / 10, "bid_date": BID,
            "references": [{"key": p, "project": "Project " + p, "owner": "City", "same_owner": p == owner, "low_total": 90.0,
                            "match": [{"dn": "item %d" % number, "unit": "SY", "quantity": 10.0}]} for p in projects]}


def panel(**projects):
    """name=(date, total of its unit-priced lines, type of work)"""
    return types.SimpleNamespace(
        lettings=[Letting(p, date, 3, "city", work_type, total) for p, (date, total, work_type) in projects.items()],
        unit_total={p: total for p, (_, total, _) in projects.items()})


def yours(description="Unobtainium Lattice", unit="EA"):
    """A line without a price: a person's."""
    return {"status": "unpriced", "description": description, "unit": unit, "quantity": 1.0, "references": [], "bid_date": BID}


def found(lines, known, work_type=""):
    return [x["key"] for x in similar_projects.find(lines, known, work_type)]


class Rule(unittest.TestCase):
    def test_at_least_half_of_the_items(self):
        known = panel(a=("2026-01-02", 1000, "drainage"), b=("2026-01-02", 1000, "drainage"))
        ten = [line(n, 100, "a", "b") for n in range(1, 5)] + [line(5, 100, "a")] + [line(n, 100) for n in range(6, 11)]
        self.assertEqual(found(ten, known), ["a"])                            # a has five of ten, b four
        self.assertEqual(found(ten + [line(11, 100)], known), [])
        self.assertEqual(found(ten[:9], known), ["a"])                        # five of nine; b has four
        self.assertEqual(found(ten[:8], known), ["a", "b"])                   # four of eight
        self.assertEqual(found([line(1, 9000, "a"), line(2, 10), line(3, 10)], known), [])      # nearly all the money, a third of the items

    def test_what_counts_as_an_item(self):
        known = panel(a=("2026-01-02", 1000, "drainage"))
        lines = [line(1, 100, "a"), yours("Mobilization", "LS"), yours("Traffic Control", "LS"), yours("Testing Allowance")]
        (a,) = similar_projects.find(lines, known, "")                        # lump sums and allowances are not compared
        self.assertEqual((a["shared_lines"], a["compared_lines"], a["shared_money"]), (1, 1, 1))
        (a,) = similar_projects.find(lines + [yours()], known, "")            # an item without an earlier bid is one that a has not
        self.assertEqual((a["shared_lines"], a["compared_lines"], a["shared_money"]), (1, 2, 1))
        self.assertEqual(found(lines + [yours(), yours("Rock Riprap", "")], known), [])
        self.assertEqual(found([yours()], known), [])

    def test_items_and_money_count_one_half_each_in_the_order(self):
        lines = [line(1, 400, "a"), line(2, 300, "a", "b"), line(3, 200, "b"), line(4, 100, "b")]
        a, b = ("2025-03-02", 1000, "drainage"), ("2025-03-02", 1000, "drainage")
        one, two = similar_projects.find(lines, panel(a=a, b=b), "")
        self.assertEqual((one["key"], one["shared_lines"], one["compared_lines"], one["shared_money"]), ("b", 3, 4, 0.6))     # (75% + 60%) / 2
        self.assertEqual((two["key"], two["shared_lines"], two["compared_lines"], two["shared_money"]), ("a", 2, 4, 0.7))     # (50% + 70%) / 2
        self.assertEqual([x["item_no"] for x in one["lines"]], ["2", "3", "4"])
        self.assertEqual(one["lines"][1]["match"], lines[2]["references"][0]["match"])
        self.assertEqual((one["size"], one["bidders"], one["low_total"], one["middle_total"]), (1.0, 3, 90.0, 1000))

    def test_size_owner_work_type_and_age(self):
        score = similar_projects.score
        self.assertAlmostEqual(score(0.4, 1, False, False, 0), 0.4)
        self.assertAlmostEqual(score(1, 2, False, False, 0), 0.7071, places=4)
        self.assertAlmostEqual(score(1, 0.5, False, False, 0), 0.7071, places=4)
        self.assertAlmostEqual(score(1, 10, False, False, 0), 0.3162, places=4)
        self.assertAlmostEqual(score(1, 1, True, False, 0), 1.5)
        self.assertAlmostEqual(score(1, 1, True, True, 0), 2.25)
        self.assertAlmostEqual(score(1, 1, False, False, 3), 0.5)
        self.assertAlmostEqual(score(1, 1, False, False, 6), 0.25)

    def test_the_order_goes_by_them(self):
        near, far = ("2026-01-02", 1000, "drainage"), ("2020-01-02", 1000, "drainage")
        self.assertEqual(found([line(1, 1000, "a", "b")], panel(a=far, b=near)), ["b", "a"])
        self.assertEqual(found([line(1, 1000, "a", "b")], panel(a=("2026-01-02", 8000, "drainage"), b=near)), ["b", "a"])
        water = ("2026-01-02", 1000, "water")
        self.assertEqual(found([line(1, 1000, "a", "b")], panel(a=water, b=near), "water"), ["a", "b"])
        self.assertEqual(found([line(1, 1000, "a", "b")], panel(a=water, b=near), "drainage"), ["b", "a"])
        self.assertEqual(found([line(1, 1000, "a", "b", owner="a")], panel(a=near, b=near)), ["a", "b"])
        self.assertEqual(found([line(1, 1000, "a", "b", owner="b")], panel(a=near, b=near)), ["b", "a"])

    def test_four_at_most(self):
        names = "abcdef"
        known = panel(**{p: ("2025-0%d-02" % n, 1000, "drainage") for n, p in enumerate(names, 1)})
        self.assertEqual(found([line(1, 1000, *names)], known), ["f", "e", "d", "c"])

    def test_a_project_without_a_known_lowest_bidder_is_not_listed(self):
        self.assertEqual(found([line(1, 1000, "a", "b")], panel(a=("2026-01-02", 1000, "drainage"))), ["a"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
