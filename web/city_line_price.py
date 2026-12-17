"""The price of a city line from its references (same_item_matching finds them).

  1. Every reference is brought to this bid first: to its year with the city inflation index, to its quantity with the line's
     own quantity slope. The line reads that slope from these same references: how much less, or more, a unit cost in the
     earlier projects that bought more of the item (quantity_slope()).
  2. An earlier project counts once. When several of its lines are the same item, the middle of their prices counts.
  3. The price is half and half, as a geometric mean: the middle of all projects, and the middle of those in the newest window
     that holds one (the last 12 months, else 24, else 36; when none is that new, the middle of all).
Every reference found is used. There is no limit on their number and no order among them; the order of the list that a person
sees is in city_reference_list.py.
"""
import collections
import math
import statistics

WINDOWS = (12, 24, 36)                # months before the bid date
# The quantity slope: a unit price goes with quantity ** slope. Where the numbers come from: docs/METHOD.md, section 2.25.
COMMON = -0.10                        # the slope that a line starts from: twice the quantity, 7% less
PULL = math.exp(2.5)                  # how strongly it is held there against what its references say
LOWEST, HIGHEST = -0.6, 0.1           # it stays between these: twice the quantity, 34% less to 7% more
LEAST, MOST = 0.25, 4.0               # the quantity factor of a reference stays between these

Project = collections.namedtuple("Project", "date project price lines")
Price = collections.namedtuple("Price", "price middle window projects newest lines slope")


def months_back(date, months):
    """The date that many months earlier, the day cut to the month's last (ISO dates)."""
    y, m, d = int(date[:4]), int(date[5:7]) - months, int(date[8:10])
    while m <= 0:
        y, m = y - 1, m + 12
    last = (29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28) if m == 2 else 30 if m in (4, 6, 9, 11) else 31
    return "%04d-%02d-%02d" % (y, m, min(d, last))


def at_this_year(bid, inflation):
    """The bid's price at this bid's year. inflation: year -> factor, or None when the index has no such year."""
    return bid.price * ((inflation(bid.year) if bid.year else None) or 1.0)


def by_project(bids):
    """bids: [(wording, Bid)] -> [((date, project), its [(wording, Bid)])], the newest project first."""
    by = collections.defaultdict(list)
    for wording, bid in bids:
        by[(bid.date, bid.project)].append((wording, bid))
    return sorted(by.items(), reverse=True)


def quantity_slope(bids, inflation):
    """How the unit price of a line's item goes with the quantity, read from the line's own references.

    Every earlier project is one point: the middle quantity of its lines, and the middle of their prices at this bid's year. The
    slope is that of the straight line through the points, both on logarithms, held towards COMMON. With one project, or with
    projects of nearly one size, it stays at COMMON; many projects of very different sizes outweigh it."""
    points = []
    for _, lines in by_project(bids):
        quantities = [bid.quantity for _, bid in lines if bid.quantity and bid.quantity > 0]
        if quantities:
            points.append((math.log(statistics.median(quantities)),
                           math.log(statistics.median(at_this_year(bid, inflation) for _, bid in lines))))
    if not points:
        return COMMON
    x0, y0 = (statistics.fmean(values) for values in zip(*points))
    xx = sum((x - x0) ** 2 for x, _ in points)
    xy = sum((x - x0) * (y - y0) for x, y in points)
    return min(HIGHEST, max(LOWEST, (xy + COMMON * PULL) / (xx + PULL)))


def quantity_factor(quantity, reference_quantity, slope):
    if reference_quantity and reference_quantity > 0 and quantity and quantity > 0:
        return min(MOST, max(LEAST, (quantity / reference_quantity) ** slope))
    return 1.0


def projects(bids, quantity, inflation, slope):
    """bids: [(wording, Bid)] -> one Project for each earlier project, the newest first. Its price and the first field of its
    lines are at this bid's year and quantity."""
    out = []
    for (date, project), lines in by_project(bids):
        lines = [(at_this_year(bid, inflation) * quantity_factor(quantity, bid.quantity, slope), wording, bid)
                 for wording, bid in lines]
        out.append(Project(date, project, statistics.median(x[0] for x in lines), lines))
    return out


def line_price(bids, quantity, date, inflation):
    """bids: [(wording, Bid)], the references of a line; date: its bid date. (Price, its Projects), or (None, []) without one."""
    if not bids:
        return None, []
    slope = quantity_slope(bids, inflation)
    found = projects(bids, quantity, inflation, slope)
    middle = statistics.median(p.price for p in found)
    lines = sum(len(p.lines) for p in found)
    for window in WINDOWS:
        new = [p.price for p in found if months_back(date, window) <= p.date < date]
        if new:
            return Price(math.sqrt(middle * statistics.median(new)), middle, window, len(found), len(new), lines, slope), found
    return Price(middle, middle, None, len(found), 0, lines, slope), found
