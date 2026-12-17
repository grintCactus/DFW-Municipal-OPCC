"""What Texas cities have bid before, by wording and unit. Every price that Same-Item Matching uses is read here.

  history = CityHistory(rows, dates)
  history.before(wording, unit, date)    the Bids of the lettings dated before `date`

One letting gives one Bid for a wording and unit: the median of its bidders' unit prices and of their quantities. A letting
without a date is never used. Nothing here reads an engineer's estimate or a TxDOT letting: the caller passes city bids only.
"""
import bisect
import collections
import statistics

NEVER = "9999-12-31"

Bid = collections.namedtuple("Bid", "date project price quantity year")


class CityHistory:
    def __init__(self, rows, dates):
        """rows: (project, wording, unit, unit price, quantity or None, year or None) of every public city bid;
        dates: project -> the date it could first be seen, NEVER without one."""
        groups = {}
        for project, wording, unit, price, quantity, year in rows:
            if not wording or not unit or not price or price <= 0:
                continue
            prices, quantities = groups.setdefault((wording, unit), {}).setdefault((project, year), ([], []))
            prices.append(price)
            if quantity is not None:
                quantities.append(quantity)
        self._bids, self._dates = {}, {}
        for key, by in groups.items():
            bids = sorted((Bid(dates.get(project, NEVER), project, statistics.median(p),
                               statistics.median(q) if q else None, year) for (project, year), (p, q) in by.items()),
                          key=lambda b: (b.date, b.project))
            self._bids[key], self._dates[key] = bids, [b.date for b in bids]

    def before(self, wording, unit, date):
        key = (wording, unit)
        return self._bids[key][:bisect.bisect_left(self._dates[key], date)] if key in self._bids else []

    def first_date(self, wording, unit):
        return self._dates[(wording, unit)][0]

    def wordings(self, unit):
        """Every wording of a unit, sorted."""
        return sorted(w for w, u in self._bids if u == unit)

    def keys(self):
        return self._bids.keys()

    def __len__(self):
        return len(self._bids)
