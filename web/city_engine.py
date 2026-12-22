"""What the page shows about a line. All of it comes from Same-Item Matching (shared/same_item_matching).

  CityEngine.classify(lines, bid_date)    each takeoff line: its unit, the earlier projects found, whether a person has to price it
  CityEngine.match(lines, bid_date)       the same, and has DeepSeek compare the lines that it has not compared yet
  CityEngine.basis, .accuracy             the words under a line of the result, and how close such prices have come
  CityEngine.references(...)              the earlier projects behind a line's price, in the order of city_reference_list.py
  CityEngine.worksheet_line(...)          the same for the OPCC worksheet, with the price that a line can start from
  CityEngine.opening(number)              the requests within come from this opening of the page (Openings)

The earlier bids of the same item price a line, and where there is none a person does. The estimate itself is web/city_estimate.py,
called by estimate_low_bid.estimate(); engine_production.py asks for it and puts the result together.
"""

from __future__ import annotations

import collections
import contextlib
import datetime as _dt
import json
import logging
import os
import re
import statistics
import threading
import time

import upstream                        # puts shared/ on the path
import city_bids
import city_estimate
import city_reference_list
from same_item_matching.support import deepseek, ignore_rule

log = logging.getLogger("ui.city")

ACCURACY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "city_accuracy.json")
LISTED = 5                             # references that the page shows before "show all"
#: why a line has no price, by the matching's state
NO_PRICE = {"none": "no earlier city bid of the same item", "unread": "not matched with earlier bids yet",
            "lump sum": "a lump sum", "allowance": "an owner-set amount", "found": "no quantity"}
NO_MODEL = ("There is no DeepSeek key here to compare the lines with earlier bids. Only a line that a city has bid before in the same words "
            "gets a price; enter your price for the others.")
RULE = "Same-Item Matching (shared/same_item_matching): earlier city bids of the same item only"
RANGE_NOTE = ("Reference range: the middle bids of the earlier projects for the same item (public lettings dated before the bid date), "
              "at this bid's year and quantity.")
STOPPED = "%s. Try again, or enter your price for the lines that are still open."
#: the number that the page sends with every request of one opening (X-Opening)
OPENING = re.compile(r"[A-Za-z0-9_-]{1,64}")
KEEP, MOST = 24 * 3600, 300            # seconds that an opening is kept without a request; openings kept at once


def no_price(t, it):
    """Why a line of the estimate has no price."""
    return "no unit" if t["same_item"] == "none" and not it.get("unit") else NO_PRICE[t["same_item"]]


def count(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def amount(q):
    return "{:,.0f}".format(q) if q == int(q) else "{:,.2f}".format(q)


def money(v):
    return "${:,.2f}".format(v)


class Accuracy:
    """How close the prices came in the back-test (city_accuracy.json, written by build_city_accuracy.py)."""

    GOOD, FAIR = 0.25, 0.50            # half of the lines within 25%, within 50%: the colours

    def __init__(self, path=ACCURACY_FILE):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        self.lines, self.projects = doc["lines"], doc["projects"]
        self.years = "%s-%s" % (self.projects["first"][:4], self.projects["last"][2:4])

    def schedules(self):
        """For whole schedules."""
        p = self.projects
        return dict({k: p[k] for k in ("lettings", "p50_median_error", "p80_under", "median_overshoot", "under_curve")},
                    label="City / municipal (DFW) lettings, %s, on the lines priced from earlier bids of the same item" % self.years,
                    as_of="lettings through %s, with the real number of bidders" % p["last"])

    def badge(self, projects):
        """For a line with a price from that many earlier projects. 0: no figure."""
        g = next((g for g in self.lines if g["from"] <= projects and (g["to"] is None or projects <= g["to"])), None)
        if g is None:
            return {"tier": "none", "text": "", "tooltip": ""}
        within, span = g["half_within"], ("%d or more" % g["from"] if g["to"] is None else str(g["from"])
                                          if g["to"] == g["from"] else "%d to %d" % (g["from"], g["to"]))
        return {"tier": "good" if within <= self.GOOD else "fair" if within <= self.FAIR else "poor",
                "text": "typically ±%.0f%%" % (100 * within), "half_within": within, "ratio": g["ratio"], "lines": g["lines"],
                "lettings": g["lettings"], "label": "%s earlier project%s" % (span, "" if span == "1" else "s"),
                "tooltip": "In the back-test on city lettings of %s, half of the %s lines priced from %s earlier project%s were "
                           "within ±%.0f%% of the median bid." % (self.years, "{:,}".format(g["lines"]), span,
                                                                  "" if span == "1" else "s", 100 * within)}

    def of_line(self, status, projects):
        """For a line of the result."""
        return self.badge(projects) if status == "priced" else {
            "tier": "na", "text": "owner-set" if status == "owner_set" else "not priced",
            "tooltip": "No accuracy figure: this line is not priced by the estimator."}


class Reader:
    """Has DeepSeek compare the newest request's lines, one round of questions after another, in a thread of its own."""

    def __init__(self):
        self.error, self._lines, self._thread, self._lock = "", [], None, threading.Lock()

    def read(self, matching, lines, retry=False):
        """lines: all lines of the request. After an error nothing is read until other lines come or retry is True."""
        with self._lock:
            if retry or lines != self._lines:
                self._lines, self.error = lines, ""
            if self._thread is None and not self.error:
                self._thread = threading.Thread(target=self._run, args=(matching,), name="same-item-reader", daemon=True)
                self._thread.start()

    def _run(self, matching):
        error = ""
        while True:
            with self._lock:
                lines = self._lines
            try:
                read = matching.step(matching.waiting(lines))
            except Exception as e:     # whatever it is, the page has to say that nothing is being read
                log.warning("the matching stopped: %s", e)
                read, error = False, STOPPED % (e if isinstance(e, deepseek.ModelError) else "The matching stopped")
            with self._lock:
                if lines is self._lines and not read:
                    self._thread, self.error = None, error
                    return
            error = ""


class Opening:
    """One opening of the page: its own copy of the matching, which keeps what DeepSeek answers for it, and its own Reader."""

    def __init__(self, base):
        self.base, self.matching, self.reader, self.used = base, base.opening(deepseek.Answers(None)), Reader(), 0.0


class Openings:
    """What DeepSeek has answered, for each opening of the page apart and in memory only (the owner, 2026-12-17). The page makes
    a random number when it is opened and sends it with every request (web/static/app.js): while it stays open, a line is not
    sent twice, and a page that is opened again, in another tab or on another computer, starts anew. An opening without a request
    for KEEP seconds is forgotten, the one used longest ago first when there are more than MOST, and all of them when the server
    stops."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock, self._open = clock, threading.Lock(), collections.OrderedDict()

    def __len__(self):
        return len(self._open)

    def clear(self):
        with self._lock:
            self._open.clear()

    def get(self, number, base):
        """The Opening of this number. base: the tables' matching, which every opening is a copy of."""
        now = self._clock()
        with self._lock:
            mine = self._open.pop(number, None)
            while self._open and next(iter(self._open.values())).used < now - KEEP:     # the one used longest ago is first
                self._open.popitem(last=False)
            if mine is None or mine.base is not base:
                mine = Opening(base)
            mine.used, self._open[number] = now, mine
            while len(self._open) > MOST:
                self._open.popitem(last=False)
            return mine


class CityEngine:
    def __init__(self, engine):
        import engine_production       # it knows this module too, so it is imported here
        self.engine, self.ep = engine, engine_production
        self.accuracy, self.reader, self._quotes = Accuracy(), Reader(), {}
        self.openings, self._here = Openings(), threading.local()

    @contextlib.contextmanager
    def opening(self, number):
        """The requests within come from the opening of the page with this number. Without one, or with another kind of text, the
        tables' own matching serves them, as it serves a program of this computer; it too keeps its answers in memory only."""
        before = getattr(self._here, "number", "")
        self._here.number = number if isinstance(number, str) and OPENING.fullmatch(number) else ""
        try:
            yield
        finally:
            self._here.number = before

    def _opening(self):
        """(the matching of the request's opening of the page, its Reader)"""
        base, number = getattr(self.engine.tab, "same_item", None), getattr(self._here, "number", "")
        if base is None or not number:
            return base, self.reader
        mine = self.openings.get(number, base)
        return mine.matching, mine.reader

    @property
    def matching(self):
        return self._opening()[0]

    def status(self):
        m = getattr(self.engine.tab, "same_item", None)
        return {"matching": m is not None, "can_read": bool(m and m.can_read()),
                "missing": getattr(self.engine.tab, "same_item_missing", "") if m is None else ""}

    # ---- the takeoff ------------------------------------------------------------------------------------------------
    def classify_one(self, description, unit_raw, quantity=None):
        """What a line is, before it is matched: its kind from ignore_rule.py alone (an allowance is the owner's money)."""
        text = str(description or "")[:self.ep.MAX_DESC_CHARS]
        c = upstream.read_line(text, unit_raw)
        unit = c["unit"]
        if upstream.takeoff_unit(unit_raw) == "100 LF":
            c["bid_form_unit"] = "100 LF"
        c.update(mobilization=ignore_rule.mobilization(text, unit), owner_set_like=ignore_rule.ignored(text, unit) == "allowance",
                 is_contingency=ignore_rule.contingency(text, unit, quantity), needs_price=None, accuracy=self.accuracy.badge(0))
        c["issues"] = [x for x in ("" if text.strip() else "no description",
                                   "no unit: the line cannot be priced" if not unit else
                                   "" if c["unit_known"] else "unit %r is not one the parser knows" % unit) if x]
        return c

    def _matched(self, ln, date, m):
        """(the line's classification with what the matching m has found so far, its Line or None)"""
        c = self.classify_one(ln.get("description"), ln.get("unit"), ln.get("quantity"))
        c["row_id"] = ln.get("row_id")
        c["import_amount"] = self.engine.import_amount(c, ln.get("file_amount"), ln.get("file_unit_price"), ln.get("quantity"))
        line, state, projects, complete = None, "unread", 0, False
        if m:
            line = m.line(c["desc_norm"], c["unit"], date, str(ln.get("description") or "")[:self.ep.MAX_DESC_CHARS])
            found = m.find(line)
            state, complete = found.reason or found.state, found.complete
            projects = m.projects(line, found.wordings)
        c["same_item"] = {"state": state, "projects": projects, "complete": complete}
        c["accuracy"] = self.accuracy.badge(projects)
        if not c["unit"]:
            c["needs_price"] = "no_unit"
        elif c["mobilization"] or c["owner_set_like"]:
            pass                       # the page asks for a mobilization's share and for the owner's amount in their own way
        elif state == "unread":        # a person prices it when nothing here can read it
            c["needs_price"] = None if self.engine.tab is None or m and m.can_read() else "not_matched"
        else:
            c["needs_price"] = {"lump sum": "lump_sum", "none": "no_history"}.get(state)
        return c, line

    def classify(self, lines, bid_date=None):
        date, m = bid_date or _dt.date.today().isoformat(), self.matching
        return [self._matched(ln, date, m)[0] for ln in lines or []]

    def match(self, lines, bid_date=None, retry=False):
        """Where the matching of these lines stands. Lines that were not read yet are read in the background: the page asks again
        until the state is no longer "reading"."""
        (m, reader), date = self._opening(), bid_date or _dt.date.today().isoformat()
        pairs = [self._matched(ln, date, m) for ln in lines or []]
        ours = [line for _, line in pairs if line]
        # from what was just looked up: the reader goes on meanwhile, and "ready" has to mean that the lines sent back are complete
        waiting, state, message = {line for c, line in pairs if line and not c["same_item"]["complete"]}, "ready", ""
        if not m:
            state, message = "no_library", "Lines cannot be matched with earlier bids: %s." % self.engine.tab.same_item_missing
        elif waiting and not m.can_read():
            state, message = "no_model", NO_MODEL
        elif waiting:
            reader.read(m, ours, retry)
            state, message = ("error", reader.error) if reader.error else ("reading", "")
        if state == "error":
            for c, _ in pairs:
                if c["same_item"]["state"] == "unread" and not (c["needs_price"] or c["mobilization"] or c["owner_set_like"]):
                    c["needs_price"] = "not_matched"
        return {"state": state, "message": message, "total": len(pairs), "ready": sum(line not in waiting for _, line in pairs),
                "lines": [{k: c[k] for k in ("row_id", "same_item", "needs_price", "accuracy")} for c, _ in pairs]}

    # ---- the result -------------------------------------------------------------------------------------------------
    def basis(self, t, c, status, it):
        """(what a line's price rests on in a few words, the warnings of the line)"""
        out, quantity = [], it.get("quantity") or 0

        def warn(level, text, **more):
            out.append(dict({"level": level, "text": text}, **more))
        if status == "owner_set":
            share = it.get("amount_from_pct")
            return ("Contingency: %g%% of the subtotal (%s), below it at face value" % (share["pct"], "${:,.0f}".format(share["base"]))
                    if share else "Owner-set amount, taken at face value (no discount)"), out
        if c["owner_set_like"]:
            warn("severe", self.ep.ALLOWANCE_MISSING, code="allowance_missing")
        if status == "priced":
            n = t["n_projects"]
            if n <= 2:
                warn("caution", "rests on %s only" % count(n, "earlier project"))
            if not t["all_read"]:
                warn("info", "not compared with every similar earlier item yet")
            return "%s of the same item · %s" % (
                count(n, "earlier project"), "%d in the last %d months" % (t["n_recent"], t["window_months"])
                if t["window_months"] else "none in the last 3 years"), out
        if not quantity > 0:
            warn("severe", "no quantity: not priced")
        elif not c["owner_set_like"]:
            warn("info", "your price needed: the model leaves this line to you")
        return "Your price: " + no_price(t, it), out

    # ---- the references ---------------------------------------------------------------------------------------------
    def index(self, quotes):
        """quotes: the public city bids (city_bids.read). Every bidder's price of each earlier line."""
        out = collections.defaultdict(list)
        for q in quotes:
            out[(q.project, q.wording, q.unit, q.year)].append((q.price, q.bidder, q.quantity, q.low))
        self._quotes = {k: sorted(v, key=lambda x: x[0]) for k, v in out.items()}

    def _earlier_line(self, line, inflation, price, wording, bid):
        """One earlier line that is the same item. price: its middle bid brought to this bid's year and quantity."""
        quotes = self._quotes[(bid.project, wording, line.unit, bid.year)]
        prices, low = [x[0] for x in quotes], [x[0] for x in quotes if x[3]]
        year, factor, mean = (inflation(bid.year) if bid.year else None), price / bid.price, statistics.mean(prices)
        low = statistics.median(low) if low else None
        same, words = city_reference_list.alike(line.text, self.engine.tab.same_item.library.text(wording))
        return {"item": self.engine.panel.rawdesc.get((bid.project, wording)) or wording, "unit": line.unit, "year": bid.year,
                "quantity": bid.quantity, "median_unit": bid.price, "mean_unit": mean, "low_unit": low,
                "min_unit": prices[0], "max_unit": prices[-1], "n_bids": len(prices),
                "escalation": year, "quantity_factor": factor / (year or 1.0),
                "adjusted_unit": price, "adjusted_mean": mean * factor, "adjusted_low": low * factor if low else None,
                "word_match": same / words if words else 0.0,
                "bids": [{"bidder": b.title(), "unit_price": p, "quantity": q, "low": w} for p, b, q, w in quotes],
                "match": {"dn": wording, "unit": line.unit, "quantity": bid.quantity}}

    def _row(self, project, lines, line, inflation, own):
        """An earlier project as the page lists it. lines: its lines of the same item, the best one first. When there are
        several, the project counts with the middle of their prices."""
        engine, key = self.engine, project.project
        meta, totals = engine.panel.meta.get(key) or {}, engine.panel.totals.get(key) or []
        owner = city_bids.owner_id(key)
        ours = [self._earlier_line(line, inflation, *x) for x in lines]

        def middle(field):
            values = [x[field] for x in ours if x[field]]
            return statistics.median(values) if values else None
        return dict(ours[0], key=key, project=self.ep.project_title(key),
                    title=meta.get("title") or "", owner=self.ep.owner_name(owner),
                    same_owner=bool(own) and self.ep.owner_name(owner) == self.ep.owner_name(own),
                    date=project.date, bidders=len(totals) or None,
                    low_total=engine.panel.winner_total.get(key) or (totals[0] if totals else None),
                    adjusted_unit=project.price, adjusted_low=middle("adjusted_low"), adjusted_mean=middle("adjusted_mean"),
                    match=[x["match"] for x in ours], lines=ours if len(ours) > 1 else [],
                    source=engine.sources.get(key, meta))

    @staticmethod
    def derivation(p, unit, quantity, year, s50):
        """How the price comes from the projects, in words."""
        n, head = p.projects, "%s/%s = " % (money(p.price), unit)
        if n == 1:
            head += "the middle bid of the one earlier project"
        elif p.window is None:
            head += "the middle price of the %d earlier projects; none of them is from the last 36 months" % n
        elif p.newest == n:
            head += "the middle price of the %d earlier projects, all from the last %d months" % (n, p.window)
        else:
            head += ("half and half the middle price of all %d earlier projects, %s, and the middle price of the %d from the last "
                     "%d months, %s" % (n, money(p.middle), p.newest, p.window, money(p.price ** 2 / p.middle)))
        head += ". Every project's middle bid was first brought to %s prices and to a quantity of %s %s; %s." % (
            year, amount(quantity), unit, city_estimate.quantity_words(p.slope))
        if s50:
            head += " For the competition among bidders it is multiplied by %.4f: %s/%s at P50." % (s50, money(p.price * s50), unit)
        return head

    def references(self, q, c, it, t, s50):
        """The earlier projects behind a line of an estimate, as the page shows them. q: the request (engine_production._request),
        c, it, t: the line's classification, its item and its row of the estimate's trace, s50: what brings a price to P50."""
        tab, status, unit, quantity = self.engine.tab, self.engine.line_status(t, it), it.get("unit") or "", it.get("quantity") or 0.0
        date = q["bid_date"] or _dt.date.today().isoformat()
        inflation, year = tab.index.factors(date), date[:4]
        out = {"row_id": c["row_id"], "item_no": it.get("item_no"), "description": it.get("description"), "unit": unit,
               "quantity": it.get("quantity"), "status": status, "bid_date": date, "to_year": year,
               "references": [], "top": LISTED}
        if status == "owner_set":
            return dict(out, special="owner_set", text="Owner-set amount taken at face value (%s): the owner writes it into the bid "
                        "form and every bidder copies it." % money(t["fixed_amount"]))
        if status != "priced":
            return dict(out, special="unpriced", text="Your price: %s. Your number is used at face value." % no_price(t, it))
        m = self.matching
        line = m.line(it["desc_norm"], unit, date, it.get("description") or "")
        p, projects = city_estimate.price(m, line, m.find(line), quantity, inflation)
        rows = [self._row(project, lines, line, inflation, q["owner"]) for project, lines in
                city_reference_list.in_order(projects, line.text, date, quantity, m.library.text)]
        return dict(out, references=rows, derivation=self.derivation(p, unit, quantity, year, s50),
                    reproduced={"price": p.price, "price_match": p.price == t["price"],
                                "rows_match": statistics.median(x["adjusted_unit"] for x in rows) == p.middle},
                    market_unit_price=t["price"], p50_unit_price=t["price"] * s50 if s50 else None)

    def start_price(self, x):
        """The price that a worksheet line can start from: the line's own, before the competition among bidders. x: references()."""
        out = {"method": "same_item", "price_basis": "middle bids of the same item, at this bid's year and quantity",
               "status": "ineligible", "unit_price": None, "n_projects": 0, "target_year": x["to_year"], "references": [],
               "evidence": [], "reason": ""}
        if x["status"] != "priced":
            return dict(out, reason=x["text"])
        refs = [dict({k: rf[k] for k in ("key", "project", "owner", "date", "item", "unit", "quantity", "n_bids", "median_unit",
                                         "mean_unit", "low_unit", "escalation", "quantity_factor", "source")},
                     adjusted_median=rf["adjusted_unit"]) for rf in x["references"][:LISTED]]
        return dict(out, status="available", unit_price=x["market_unit_price"], n_projects=len(x["references"]),
                    references=refs, evidence=[x["derivation"]])

    def worksheet_line(self, x):
        """What the OPCC worksheet shows beside a line. x: references(). Every price is at this bid's year and quantity."""
        rows = x["references"]
        prices = [rf["adjusted_unit"] for rf in rows]

        def pick(rf):
            return dict({k: rf[k] for k in ("key", "project", "owner", "date", "median_unit", "low_unit", "mean_unit", "escalation",
                                            "quantity_factor", "word_match", "item", "unit", "quantity", "n_bids", "source")},
                        median_esc=rf["adjusted_unit"], low_esc=rf["adjusted_low"], mean_esc=rf["adjusted_mean"])
        return {"row_id": x["row_id"], "status": x["status"], "special": x.get("special"), "to_year": x["to_year"],
                "n_refs": len(rows),
                "range": {"low": min(prices), "median": statistics.median(prices), "high": max(prices),
                          "mean": statistics.mean(rf["adjusted_mean"] for rf in rows)} if rows else None,
                "latest": pick(max(rows, key=lambda rf: rf["date"])) if rows else None,
                "picks": [pick(rf) for rf in rows[:LISTED]], "thin": 0 < len(rows) < 3,
                "history_price": self.start_price(x)}
