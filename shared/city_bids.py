"""The public city bids of data/clean/master_panel.csv: what a line may be priced from, and from which day.

  read()               (quotes, dates, index lines), in one pass over the file
  lettings(...)        the lettings that tell how many bidders come to a job
  owner_id(project)    whose letting it is

Only public rows of city bid tabulations are read, and never an engineer's estimate.
"""
import collections
import csv
import operator
import os
import re
import statistics

from same_item_matching.support.ignore_rule import ignored

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "clean", "master_panel.csv")
NEVER = "9999-12-31"                  # the date of a letting without one: it is never an earlier one
#: what is read of it, and all that the online page is given of it (deploy/tools/build_package.py)
COLUMNS = ("source_set", "source", "project_key", "bid_date", "date_precision", "is_engineer_estimate", "project_kind",
           "price_basis", "unit_price", "competition_class", "desc_norm", "description", "unit", "quantity", "bidder_norm",
           "bidder", "is_low_bidder", "year", "work_type", "item_key")

#: One bidder's unit price of one line. wording: the normalised description; text: the description as printed; low: whether the
#: bidder was awarded the job.
Quote = collections.namedtuple("Quote", "project wording text unit quantity price bidder low year work_type")
Letting = collections.namedtuple("Letting", "project date bidders owner work_type total")


def number(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _day(dates, exact):
    """The day from which a letting counts as an earlier one: the latest date it carries. Where only the year is known (January 1)
    it is July 1."""
    last = max((d for d in dates if len(d) == 10), default=NEVER)
    return last if exact or last[5:] != "01-01" else last[:4] + "-07-01"


def read(path=PANEL):
    """quotes        [Quote] of the construction lettings with three or more bidders
    dates         project -> the day from which the letting counts as an earlier one
    index lines   [(day, item, year, price)] for the price index: the middle of the bidders' prices of an item (one wording of one
                  city, the panel's item_key) in a construction letting, whatever the number of bidders, when the letting has an
                  exact date. Without allowances and lump sums."""
    quotes, dates, exact = [], collections.defaultdict(set), set()
    items, left_out, texts = collections.defaultdict(list), {}, {}
    csv.field_size_limit(10 ** 8)
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        head = next(rows)
        wanted = operator.itemgetter(*map(head.index, COLUMNS))
        for row in rows:
            (source_set, source, project, date, precision, engineer, kind, basis, price, competition, wording, text, unit, quantity,
             bidder_norm, bidder, low, year, work_type, item) = wanted(row)
            if source_set != "external" or source != "city_bidtab":
                continue
            dates[project].add(date)
            if precision == "precise":
                exact.add(project)
            price, wording = number(price), wording.strip()
            if engineer.lower() in ("true", "1", "yes") or kind != "construction" or not price or price <= 0:
                continue
            project, wording, text, unit, bidder, work_type = (
                texts.setdefault(x, x) for x in (project, wording, text, unit, bidder_norm or bidder, work_type))
            year = int(float(year)) if re.fullmatch(r"(19|20)\d\d(\.0)?", year) else None
            if competition == "competitive" and basis != "uneven_proposal":
                quotes.append(Quote(project, wording, text, unit, number(quantity), price, bidder, low == "True", year, work_type))
            if basis == "all_bids" and precision == "precise" and item and year and year >= 2000:
                if (wording, unit) not in left_out:
                    left_out[(wording, unit)] = bool(ignored(wording, unit))
                if not left_out[(wording, unit)]:
                    items[(item, year, project)].append(price)
    dates = {project: _day(days, project in exact) for project, days in dates.items()}
    return quotes, dates, [(dates[project], item, year, statistics.median(prices))
                           for (item, year, project), prices in items.items()]


def totals(quotes):
    """project -> {bidder: the total of the bidder's lines}"""
    out = collections.defaultdict(lambda: collections.defaultdict(float))
    for q in quotes:
        if q.quantity and q.quantity > 0:
            out[q.project][q.bidder] += q.quantity * q.price
    return {project: dict(by) for project, by in out.items()}


def lettings(quotes, dates, totals):
    """[Letting]: every dated letting with two or more bidders, one of them awarded the job, on three or more different lines.
    total: the middle of the bidders' totals."""
    awarded, lines, work = collections.defaultdict(set), collections.defaultdict(set), {}
    for q in quotes:
        if q.low and q.quantity and q.quantity > 0:
            awarded[q.project].add(q.bidder)
            lines[q.project].add((q.wording, q.unit))
            work.setdefault(q.project, q.work_type)
    return [Letting(project, dates[project], len(totals[project]), owner_id(project), work[project],
                    statistics.median(totals[project].values()))
            for project in sorted(awarded) if len(awarded[project]) == 1 and len(totals[project]) >= 2
            and len(lines[project]) >= 3 and dates[project] != NEVER]


def owner_id(project):
    """The city or agency of a letting: the folder that its file was collected in."""
    parts = project.split("/")
    if len(parts) > 2 and parts[1] == "legistar":
        return "legistar/" + parts[2]
    return parts[1] if len(parts) > 1 else project
