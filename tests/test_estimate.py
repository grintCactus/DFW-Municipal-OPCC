"""What a city estimate is priced with: the public city bids, the price index, the fixed numbers, and the schedule file. And the
two guards that keep test data out of it.

    .venv/bin/python -m unittest tests/test_estimate.py

On a small made-up panel: no table of data/clean, no local model, a second.
"""
import contextlib
import csv
import io
import math
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import folders                                                                  # noqa: E402, F401 (puts web/, shared/ and data_intake/ on the path)
import city_bids                                                                # noqa: E402
import estimate_low_bid as E                                                    # noqa: E402
import fixed_numbers                                                            # noqa: E402
import provenance_check                                                         # noqa: E402
import train_test_guard                                                         # noqa: E402

COLUMNS = ("source_set", "source", "project_key", "bid_date", "date_precision", "is_engineer_estimate", "project_kind",
           "price_basis", "unit_price", "competition_class", "desc_norm", "description", "unit", "quantity", "bidder_norm",
           "bidder", "is_low_bidder", "year", "work_type", "item_key", "a column that nobody reads")
JOB = "external/city/a/job 1.pdf"


def row(price, bidder="first", **more):
    """One bidder's price of one line, as the panel has it. A field given in `more` replaces the usual one."""
    out = dict(source_set="external", source="city_bidtab", project_key=JOB, bid_date="2024-03-05", date_precision="precise",
               is_engineer_estimate="False", project_kind="construction", price_basis="all_bids", unit_price=price,
               competition_class="competitive", desc_norm="8 in pvc pipe", description='8" PVC pipe', unit="LF", quantity=100,
               bidder_norm=bidder, bidder=bidder.title(), is_low_bidder=str(bidder == "first"), year="2024",
               work_type="utility", item_key="pipe|LF|8")
    out.update(more)
    return out


def panel(folder, rows):
    path = os.path.join(folder, "master_panel.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(rows)
    return path


def read(rows):
    with tempfile.TemporaryDirectory() as folder:
        return city_bids.read(panel(folder, rows))


class CityBids(unittest.TestCase):
    def test_only_public_city_prices_are_read(self):
        left_out = [dict(source_set="company"), dict(source="another_market"), dict(is_engineer_estimate="True"),
                    dict(project_kind="services"), dict(unit_price="0"), dict(unit_price=""),
                    dict(competition_class="thin"), dict(price_basis="uneven_proposal")]
        quotes, dates, _ = read([row(10)] + [row(99, **{"project_key": "external/city/b/job.pdf", **x}) for x in left_out])
        self.assertEqual([(q.project, q.price, q.quantity, q.bidder, q.low, q.year) for q in quotes],
                         [(JOB, 10.0, 100.0, "first", True, 2024)])
        self.assertEqual(dates[JOB], "2024-03-05")

    def test_the_day_a_letting_counts_from(self):
        rows = [row(1, project_key="two dates", bid_date="2024-03-05"), row(1, project_key="two dates", bid_date="2024-04-01"),
                row(1, project_key="only the year", bid_date="2024-01-01", date_precision="year"),
                row(1, project_key="new year's day", bid_date="2024-01-01"),
                row(1, project_key="no date", bid_date="", date_precision="")]
        self.assertEqual(read(rows)[1], {"two dates": "2024-04-01", "only the year": "2024-07-01",
                                         "new year's day": "2024-01-01", "no date": city_bids.NEVER})

    def test_the_index_lines(self):
        """The middle of the bidders' prices, in lettings of any size, without allowances and lump sums."""
        rows = [row(p, b, competition_class=c) for p, b, c in ((10, "first", "thin"), (14, "second", "thin"))]
        rows += [row(500, desc_norm="owner allowance", item_key="allowance|LF|"), row(500, unit="LS", item_key="pipe|LS|"),
                 row(20, item_key=""), row(20, date_precision="year"), row(20, year="1999")]
        rows[-2]["project_key"] = "only the year"
        self.assertEqual(read(rows)[2], [("2024-03-05", "pipe|LF|8", 2024, 12.0)])

    def test_the_lettings_that_tell_how_many_bidders_come(self):
        bids = [row(price * k, bidder, desc_norm=wording, quantity=10) for k, bidder in ((1, "first"), (2, "second"))
                for price, wording in ((1, "pipe"), (2, "curb"), (3, "sod"))]
        quotes, dates, _ = read(bids + [dict(b, project_key="one bidder") for b in bids[:3]]
                                + [dict(b, project_key="two lines") for b in bids if b["desc_norm"] != "sod"]
                                + [dict(b, project_key="no date", bid_date="", date_precision="") for b in bids]
                                + [dict(b, project_key="no award", is_low_bidder="False") for b in bids])
        totals = city_bids.totals(quotes)
        self.assertEqual(totals[JOB], {"first": 60.0, "second": 120.0})
        self.assertEqual(city_bids.lettings(quotes, dates, totals),
                         [city_bids.Letting(JOB, "2024-03-05", 2, "city", "utility", 90.0)])

    def test_the_owner_is_the_folder_of_the_file(self):
        self.assertEqual([city_bids.owner_id(p) for p in (JOB, "external/legistar/a city/job.pdf", "a file")],
                         ["city", "legistar/a city", "a file"])


class TestDataStaysOut(unittest.TestCase):
    ROWS = [row(10), row(12, "second"), row(50, project_key="a company file", source_set="internal"),
            row(70, project_key="external/city/held out.pdf", source_set="public_test")]

    def guard(self, rows, read=city_bids.read):
        with tempfile.TemporaryDirectory() as folder:
            return train_test_guard.check(panel(folder, rows), read)

    def test_test_rows_do_not_reach_an_estimate_and_the_guard_could_see_them(self):
        leaks, seen, labels = self.guard(self.ROWS)
        self.assertEqual((leaks, seen), ([], {"internal": True, "public_test": True}))
        self.assertEqual(labels, {"external": 2, "internal": 1, "public_test": 1})

    def test_without_test_rows_nothing_is_proven(self):
        self.assertEqual(self.guard(self.ROWS[:2])[1], {})

    def test_code_that_forgets_the_label_is_found(self):
        def forgetful(path):
            with open(path, encoding="utf-8-sig", newline="") as f:
                return read([dict(r, source_set="external") for r in csv.DictReader(f)])
        self.assertEqual(self.guard(self.ROWS, forgetful)[0], ["the quotes", "the price index"])

    def test_a_test_file_labelled_public_is_found(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            clean, registry = pathlib.Path(folder, "clean"), pathlib.Path(folder, "test_holdout")
            clean.mkdir()
            registry.mkdir()
            registry.joinpath("public_holdout.csv").write_text("src_file\nexternal/city/held out.pdf\n", encoding="utf-8")
            panel(clean, self.ROWS)
            self.assertEqual(provenance_check.fitted_inputs(clean), 0)
            panel(clean, [dict(r, source_set="external") for r in self.ROWS])
            self.assertEqual(provenance_check.fitted_inputs(clean), 2)


class ThePriceIndex(unittest.TestCase):
    def lines(self, year, price, items=12, day="-06-01"):
        return [("%d%s" % (year, day), "item %d" % i, year, price * (i + 1)) for i in range(items)]

    def test_every_year_is_the_middle_change_of_the_items_bid_in_both(self):
        index = E.Index(self.lines(2021, 10) + self.lines(2022, 11) + self.lines(2023, 22))
        self.assertEqual({y: round(v, 6) for y, v in index.levels("2024-01-01").items()}, {2022: 110.0, 2023: 220.0})
        factor = index.factors("2023-07-01")
        self.assertEqual((factor(2023), round(factor(2022), 6), factor(2021)), (1.0, 2.0, None))

    def test_too_few_items_leave_the_level_as_it_was(self):
        few = E.FEWEST_ITEMS - 1
        index = E.Index(self.lines(2021, 10) + self.lines(2022, 99, items=few))
        self.assertEqual(index.levels("2023-01-01"), {2022: 100.0})

    def test_only_lettings_before_the_date_count(self):
        index = E.Index(self.lines(2021, 10) + self.lines(2022, 11) + self.lines(2022, 50, day="-09-01"))
        self.assertAlmostEqual(index.levels("2022-09-01")[2022], 110.0)
        self.assertGreater(index.levels("2022-09-02")[2022], 110.0)

    def test_a_year_without_lettings_yet_has_the_level_of_the_last(self):
        index = E.Index(self.lines(2021, 10) + self.lines(2022, 11) + self.lines(2023, 22))
        self.assertAlmostEqual(index.factors("2024-01-15")(2022), 2.0)

    def test_prices_of_2020_go_by_the_fixed_levels(self):
        early, last = fixed_numbers.EARLY_LEVELS, max(fixed_numbers.EARLY_LEVELS)
        index = E.Index(self.lines(last - 1, 10) + self.lines(last, 10) + self.lines(last + 1, 15))
        self.assertAlmostEqual(index.factors("2023-05-01")(2020), early[2023] / early[2020])
        self.assertAlmostEqual(index.factors("%d-12-31" % (last + 1))(2020), 1.5 * early[last] / early[2020])


class FixedNumbers(unittest.TestCase):
    def test_the_discount_is_that_of_the_nearest_number_of_bidders(self):
        self.assertEqual([(d["bin"], d["extrapolated"]) for d in map(E.discount, (2, 3, 14, 30))],
                         [(3, True), (3, False), (14, False), (14, True)])
        self.assertEqual((E.discount(1)["f"], E.discount(1)["extrapolated"]), (1.0, False))
        for row_ in fixed_numbers.DISCOUNT.values():
            self.assertTrue(0.5 < row_["p25"] < row_["f"] < row_["p75"] < 1.0, row_)

    def test_the_discount_of_an_unknown_number_is_a_geometric_mean(self):
        f = lambda n: fixed_numbers.DISCOUNT[n]["f"]
        self.assertAlmostEqual(E.expected_discount([3, 5]), math.sqrt(f(3) * f(5)))

    def test_the_divisors_keep_their_order(self):
        c = fixed_numbers.CALIBRATION
        self.assertTrue(c["p10"] < c["p_not_under"] < c["p25"] < c["p30"] < 1.0 < c["p75"] < c["p90"])
        self.assertLessEqual(c["not_under_level"], 0.20)


class AScheduleFile(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "schedule.csv")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return E.read_schedule(path)

    def test_the_amounts_of_a_schedule(self):
        items = self.read("Item No.,Description,UNIT,quantity,unit price,vendor_quote,owner_fixed\n"
                          '1,"6"" Concrete, Curb",LF,"1,200",15,,\n'          # the program prices it: the unit price is left out
                          "2,Submersible Pump,EA,2,,$84000,\n"
                          "3,Owner's Contingency Allowance,LS,1,50000,,\n"
                          "4,City Inspection Fee,EA,2,100,,yes\n"
                          "5,Block Sod,SY,-5,,,\n")
        self.assertEqual([(it["item_no"], it["quantity"], it["amount"]) for it in items],
                         [("1", 1200.0, 0.0), ("2", 2.0, 84000.0), ("3", 1.0, 50000.0), ("4", 2.0, 200.0), ("5", 0.0, 0.0)])
        self.assertTrue(all(it["desc_norm"] for it in items))

    def test_a_file_that_is_no_schedule_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "description, unit and quantity"):
            self.read("name,price\npipe,12\n")

    def test_without_the_library_every_line_is_the_persons(self):
        tab = mock.Mock(same_item=None, same_item_missing="no library here", missing="", index=E.Index([]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(E, "Tables", lambda: tab):
            path = os.path.join(folder, "schedule.csv")
            with open(path, "w", encoding="utf-8") as f:
                f.write("description,unit,quantity,amount\nBlock Sod,SY,100,\nOwner's Allowance,LS,1,500\n")
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                r = E.run_schedule(path, 4, "2026-03-02")
        self.assertEqual((r["expected_low"], r["fixed_total"], r["unpriced"]), (None, 500.0, 1))
        self.assertIn("no library here", said.getvalue())


if __name__ == "__main__":
    unittest.main()
