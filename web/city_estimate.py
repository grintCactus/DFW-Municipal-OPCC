"""A city schedule: the price of each line and the expected low bid (P50, P70, P80).

  1. A line is priced from the earlier city bids of the same item and from nothing else (same_item_matching finds them,
     city_line_price turns them into one price).
  2. A line without such a bid, a lump sum and an allowance have no price here. A person prices them.
  3. P50 = the sum of unit price x quantity, times the competition discount for the number of bidders, plus the amounts that
     were entered for a line. P70 and P80 = that same sum divided by the divisors in fixed_numbers.py, plus the same amounts.

estimate_low_bid.estimate() calls this and passes the discount and the price index.
"""
import city_line_price
from fixed_numbers import CALIBRATION

KEY = "same_item"                     # the trace's price_key of a line priced here
NO_PRICE = {"allowance": "an allowance: the amount is the owner's",
            "lump sum": "a lump sum: a person prices it",
            "none": "no earlier city bid of the same item",
            "unread": "not compared with the earlier bids yet"}


def lines_of(matching, items, date):
    """The Same-Item Matching line of every item. An item: description, desc_norm (its normalised wording), unit."""
    return [matching.line(it["desc_norm"], it.get("unit") or "", date, it.get("description") or "") for it in items]


def price(matching, line, found, quantity, inflation):
    """(city_line_price.Price or None, its Projects) of a line that find() has references for."""
    return city_line_price.line_price(matching.bids(line, found.wordings), quantity, line.date, inflation)


def quantity_words(slope):
    """What a line's quantity slope means."""
    change = round(100 * (2 ** slope - 1))
    return "a unit is taken to cost about %s at twice the quantity" % (
        "%d%% %s" % (abs(change), "less" if change < 0 else "more") if change else "the same")


def words(p, unit, missing_years):
    """How the price came about, for the estimate's notes."""
    plural = lambda n, w: "%d %s%s" % (n, w, "" if n == 1 else "s")
    first = "%s: middle price %s per %s, at this bid's year and quantity" % (
        plural(p.projects, "earlier project") + (" (%s)" % plural(p.lines, "line") if p.lines != p.projects else ""),
        "{:,.2f}".format(p.middle), unit or "unit")
    if p.window is None:
        out = [first, "none of them in the last %d months" % city_line_price.WINDOWS[-1]]
    else:
        out = [first, "%s in the last %d months; their middle price and the middle of all count half each"
               % (plural(p.newest, "project"), p.window)]
    out.append(quantity_words(p.slope))
    if missing_years:
        out.append("%s not adjusted for inflation: the index has no such year" % plural(missing_years, "project"))
    return out


def _row(it, quantity, **more):
    return dict({"item": it.get("item_no") or it.get("description") or "", "unit": it.get("unit") or "", "quantity": quantity,
                 "price": None, "price_key": None, "usable": "no", "n_projects": 0, "allowance_like": False, "why": []}, **more)


def estimate(items, date, matching, inflation, discount, missing=""):
    """items: [{description, desc_norm, unit, quantity, item_no?, amount?}]; an amount is what a person entered for the line.
    date: the bid date, or today when there is none.

    matching: same_item_matching's SameItemMatching, or None when its library is not on this computer (missing says what to do).
    inflation: year -> factor to the bid's year, or None. discount: estimate_low_bid.discount()."""
    trace, total, fixed, priced, unpriced, n_fixed = [], 0.0, 0.0, 0, 0, 0
    lines = lines_of(matching, items, date) if matching else [None] * len(items)
    for it, line in zip(items, lines):
        quantity = it.get("quantity") or 0.0
        amount = it.get("amount")
        if amount:
            trace.append(_row(it, quantity, price_key="owner_fixed", usable="yes", fixed_amount=amount, allowance_like=True,
                              why=["the amount entered for this line, %s: taken as it is, without the discount"
                                   % "{:,.2f}".format(amount)]))
            fixed, priced, n_fixed = fixed + amount, priced + 1, n_fixed + 1
            continue
        found = matching.find(line) if matching else None
        state = (found.reason if found.state == "ignored" else found.state) if found else "unread"
        if state != "found":
            trace.append(_row(it, quantity, same_item=state, lump_sum_user=state == "lump sum",
                              allowance_like=state == "allowance", why=[NO_PRICE[state]]))
            unpriced += 1
            continue
        p, projects = price(matching, line, found, quantity, inflation)
        lost = sum(all(not (b.year and inflation(b.year)) for _, _, b in x.lines) for x in projects)
        trace.append(_row(it, quantity, same_item=state, price=p.price, price_key=KEY, usable="yes", n_projects=p.projects,
                          n_lines=p.lines, middle_price=p.middle, window_months=p.window, n_recent=p.newest,
                          quantity_slope=p.slope, all_read=found.complete, why=words(p, it.get("unit"), lost)))
        if quantity > 0:
            total, priced = total + p.price * quantity, priced + 1
        else:
            unpriced += 1
    out = {"market_total": total, "fixed_total": fixed, "n_fixed": n_fixed, "n_items": len(items), "priced": priced,
           "unpriced": unpriced, "trace": trace, "expected_low": None, "warnings": []}
    say = out["warnings"].append
    if not matching:
        say(missing)
    unread = sum(t.get("same_item") == "unread" for t in trace) if matching else 0
    if unread:
        say("%d of %d lines are not compared with the earlier bids yet and have no price" % (unread, len(items)))
    if total <= 0:
        say("no line could be priced from earlier bids, so there is no estimate")
        return out
    if unpriced:
        say("%d of %d lines have no price; the total covers only the others and is not a project estimate until a person "
            "prices them" % (unpriced, len(items)))
    out["discount"] = discount
    if discount["extrapolated"]:
        say("the discount is that of %d bidders, the nearest number in the table" % discount["bin"])
    if discount["lettings"] < 20 and not discount.get("expected"):
        say("the discount for this number of bidders rests on %d lettings" % discount["lettings"])
    bid = out["bid_part"] = total * discount["f"]
    out["expected_low"] = bid + fixed
    for low, high, name in (("p25", "p75", "p50_band"), ("p10", "p90", "p80_band")):
        out[name] = (bid / CALIBRATION[high] + fixed, bid / CALIBRATION[low] + fixed)
    for divisor, name in (("p_not_under", "p80"), ("p30", "p70")):
        out[name + "_multiplier"] = 1.0 / CALIBRATION[divisor]
        out["expected_low_" + name] = bid / CALIBRATION[divisor] + fixed
    out.update(not_under_level=CALIBRATION["not_under_level"], calibration_n=CALIBRATION["n"],
               p70_calibration_n=CALIBRATION["p70_n"])
    return out
