"""The estimate of a city bid schedule: what it is priced with, and the way in.

  tab = Tables()                               the public city bids and what goes with them, read once
  read_lines(tab, items, date)                 has DeepSeek compare the lines that it has not compared yet
  estimate(tab, items, n_bidders, date)        the price of every line and the expected low bid: P50, P70, P80

What DeepSeek answers is kept in memory while the program runs, and nowhere else. The page keeps it for each opening of its own
(web/city_engine.py) and hands that matching to estimate().

A line is priced from the earlier city bids of the same item and from nothing else. Same-Item Matching (same_item_matching/) finds
them, city_line_price.py makes one price of them, and city_estimate.py adds up the schedule. This module hands them the bids
(city_bids.py), the price index of the cities, and the numbers that stand fixed (fixed_numbers.py): the competition discount and
the divisors of P70 and P80. A schedule is priced from the lettings dated before its own bid date, also when that date is past.

  .venv/bin/python -B web/estimate_low_bid.py --schedule FILE.csv [--bidders 4] [--bid-date YYYY-MM-DD]
"""
import bisect
import collections
import csv
import datetime as _dt
import math
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shared"))
import city_bids  # noqa: E402
import city_estimate  # noqa: E402
import fixed_numbers  # noqa: E402
from same_item_matching import matching  # noqa: E402
from same_item_matching.support import city_history, deepseek, library, meaning  # noqa: E402
from same_item_matching.support.ignore_rule import ignored  # noqa: E402

FEWEST_ITEMS = 10                     # items bid in both years, for a yearly change of the index


class Index:
    """The price index of the cities, from the lettings before a date. An item is one wording of one city, so a city's prices are
    compared with its own.

      1. The price of an item in a year is the middle of its lettings' prices.
      2. The change from one year to the next is the middle, over the items bid in both years, of the ratio of the two prices.
         With fewer than ten such items the level stays as it was.
      3. The level of a year is 100 times all changes up to it. The first year has none, so the index begins with the second.
    """

    def __init__(self, lines):
        """lines: [(day of the letting, item, year, price)], city_bids.read()"""
        self._lines = sorted(lines)
        self._days = [x[0] for x in self._lines]
        self._levels = {}

    def levels(self, date):
        """{year: level}"""
        n = bisect.bisect_left(self._days, date)
        if n not in self._levels:
            self._levels[n] = self._chain(self._lines[:n])
        return self._levels[n]

    @staticmethod
    def _chain(lines):
        years = collections.defaultdict(lambda: collections.defaultdict(list))
        for _, item, year, price in lines:
            years[year][item].append(price)
        price = {year: {item: statistics.median(v) for item, v in items.items()} for year, items in years.items()}
        level, out = 100.0, {}
        for year in sorted(price):
            if year - 1 in price:
                changes = [p / price[year - 1][item] for item, p in price[year].items() if item in price[year - 1]]
                level *= statistics.median(changes) if len(changes) >= FEWEST_ITEMS else 1.0
                out[year] = level
        return out

    def factors(self, date):
        """year -> what a price of that year is multiplied with to bring it to the year of `date`; None when the index does not
        have it. A year that the index does not reach yet has the level of the last one."""
        levels, to = self.levels(date), int(date[:4])
        early, end = fixed_numbers.EARLY_LEVELS, max(fixed_numbers.EARLY_LEVELS)
        now = levels.get(to) or (levels[max(levels)] if levels and max(levels) < to else None)

        def factor(year):
            if year == to:
                return 1.0
            if year == fixed_numbers.EARLY_YEAR:
                return early[min(to, end)] / early[year] * (now / levels[end] if to > end else 1.0)
            return now / levels[year] if now and year in levels else None
        return factor


def discount(n_bidders):
    """What the awarded bid comes to for that many bidders, as a share of the middle bid: the row of fixed_numbers.DISCOUNT for the
    nearest number. One bidder has no competition and no discount."""
    if n_bidders <= 1:
        return {"f": 1.0, "p25": 1.0, "p75": 1.0, "lettings": 0, "bin": 1, "extrapolated": False,
                "note": "single bid: no competition, no discount"}
    nearest = min(fixed_numbers.DISCOUNT, key=lambda n: abs(n - n_bidders))
    return dict(fixed_numbers.DISCOUNT[nearest], bin=nearest, extrapolated=nearest != n_bidders)


def expected_discount(numbers):
    """The discount when the number of bidders is not known: the geometric mean over the numbers of similar earlier lettings."""
    return math.exp(sum(math.log(discount(n)["f"]) for n in numbers) / len(numbers))


class Tables:
    """What an estimate reads. missing: what is not on this computer, "" when everything is."""

    def __init__(self):
        self.missing = "" if os.path.exists(city_bids.PANEL) else "data/clean/master_panel.csv"
        self.quotes, self.dates, lines = city_bids.read() if not self.missing else ([], {}, [])
        self.latest = max((d for d in self.dates.values() if d != city_bids.NEVER), default="")
        self.index = Index(lines)
        self.same_item, self.same_item_missing = self._matching()

    def _matching(self):
        """(Same-Item Matching over the city bids, ""), or (None, what is missing on this computer)"""
        wordings, vectors = library.Library(), meaning.stored()
        if wordings.missing:
            return None, "the library of same items is missing: run deploy/tools/fetch_data.py"
        if vectors is None:
            return None, "the vectors of the public wordings are missing: run deploy/tools/fetch_data.py"
        history = city_history.CityHistory([(q.project, q.wording, q.unit, q.price, q.quantity, q.year) for q in self.quotes],
                                           self.dates)
        return matching.SameItemMatching(wordings, history, vectors, deepseek.DeepSeek(), deepseek.Answers(None)), ""


def today():
    return _dt.date.today().isoformat()


def read_lines(tab, items, date=None, progress=None):
    """Has DeepSeek compare the lines that it has not compared yet, some seconds for a schedule; estimate() only looks the answers
    up. progress(lines ready, lines). The number of lines that could not be compared: there is no key on this computer."""
    return len(tab.same_item.prepare(city_estimate.lines_of(tab.same_item, items, date or today()), progress)) if tab.same_item else 0


def estimate(tab, items, n_bidders, date=None, discount_f=None, matching=None):
    """items: see city_estimate.estimate(). date: the bid date; today without one. discount_f: expected_discount(), when the
    number of bidders is not known and n_bidders only a guess. matching: the one of an opening of the page; tab.same_item without."""
    date, d = date or today(), discount(n_bidders)
    if discount_f is not None:
        d = dict(d, f=discount_f, expected=True, extrapolated=False)
    matching = tab.same_item if matching is None else matching
    return city_estimate.estimate(items, date, matching, tab.index.factors(date), d, tab.same_item_missing)


# ---- the command line --------------------------------------------------------------------------------------------------------
def read_schedule(path):
    """The lines of a schedule. Columns: description, unit, quantity; also item_no, desc_norm, amount (or quote, vendor_quote),
    unit_price, owner_fixed; capitals, spaces and points in a column's name do not matter. A unit price counts only for the
    owner's own money: an allowance, or owner_fixed = yes. The program prices every other line itself."""
    from parse_bidtabs import norm_desc
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        head = [re.sub(r"\W+", "_", name.strip().lower()).strip("_") for name in next(rows, [])]
        if not {"description", "unit", "quantity"} <= set(head):
            sys.exit("the schedule needs the columns description, unit and quantity")
        for r in (dict(zip(head, row)) for row in rows):
            text = lambda *names: next((r[n].strip() for n in names if (r.get(n) or "").strip()), "")
            number = lambda *names: max(city_bids.number(text(*names).replace(",", "").lstrip("$")) or 0.0, 0.0)
            wording, unit, quantity = text("description"), text("unit"), number("quantity")
            amount = number("quote", "vendor_quote", "amount")
            if not amount and (text("owner_fixed").lower() in ("1", "true", "yes", "y") or ignored(wording, unit) == "allowance"):
                amount = number("unit_price") * quantity
            out.append({"item_no": text("item_no"), "description": wording, "desc_norm": text("desc_norm") or norm_desc(wording),
                        "unit": unit, "quantity": quantity, "amount": amount})
    return out


def run_schedule(path, n_bidders=4, date=None, answers=None):
    """Prices a schedule and prints how every number came about. answers: a deepseek.Answers to start from (the known-answer check
    gives the ones stored beside its schedule); without, DeepSeek is asked about every line that it has to read."""
    items, tab = read_schedule(path), Tables()
    if tab.missing:
        sys.exit("missing: %s (deploy/tools/fetch_data.py gets it)" % tab.missing)
    if answers is not None and tab.same_item is not None:
        tab.same_item.answers = answers
    read_lines(tab, items, date, lambda done, n: print("same-item matching: %d of %d lines read" % (done, n), file=sys.stderr))
    r = estimate(tab, items, n_bidders, date)
    money = lambda v: "{:,.2f}".format(v) if v else "-"
    print("%-6s %-44s %-5s %12s %14s %16s  %s" % ("item", "description", "unit", "quantity", "unit price", "amount", "notes"))
    for it, t in zip(items, r["trace"]):
        print("%-6s %-44s %-5s %12s %14s %16s  %s" % (
            it["item_no"][:6], it["description"][:44], it["unit"][:5], money(it["quantity"]), money(t["price"]),
            money(t.get("fixed_amount") or (t["price"] or 0.0) * it["quantity"]), "; ".join(t["why"])))
    print("\nlines with a price or an amount: %d of %d" % (r["priced"], r["n_items"]))
    print("the priced lines, before the competition among bidders  %18s" % money(r["market_total"]))
    print("times the discount for %d bidders, %.4f" % (n_bidders, discount(n_bidders)["f"]))
    print("the amounts that were entered                           %18s" % money(r["fixed_total"]))
    for name, key in (("P50, the expected low bid", "expected_low"), ("P70", "expected_low_p70"), ("P80", "expected_low_p80")):
        print("%-55s %18s" % (name, money(r.get(key))))
    for name, key in (("half of the lettings land in", "p50_band"), ("80% of the lettings land in", "p80_band")):
        if r.get(key):
            print("%-55s %18s to %s" % (name, *map(money, r[key])))
    for w in r["warnings"]:
        print("NOTE: %s" % w)
    return r


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Price a city bid schedule.")
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--bidders", type=int, default=4)
    parser.add_argument("--bid-date")
    arguments = parser.parse_args()
    run_schedule(arguments.schedule, arguments.bidders, arguments.bid_date)
