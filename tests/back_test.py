"""How near the page comes to the bids: every public city project is priced again as of its own bid date, from the projects before it,
and compared with what its bidders asked.

    .venv/bin/python tests/back_test.py                  the public projects; the stored answers are enough, nothing is asked
    .venv/bin/python tests/back_test.py --locked "WHY"   the locked test set: public projects that no price is ever made from

  --since DAY      the projects from this day on (default 2024-01-01)
  --answers FILE   takes DeepSeek's answers from this file, or from several, instead of the stored ones
  --ask            has DeepSeek compare the lines that it has not compared yet, and keeps its answers with the stored ones
                   (data/llm_labels/deepseek_answers_back_test/); without it their number is shown
  --save FILE      every project and line, in the form that tests/build_city_accuracy.py reads

DeepSeek's stored answers are the files data/llm_labels/deepseek_answers_*/answers.jsonl, read in the order of their names; the first
answer to a question counts. deploy/tools/fetch_data.py puts the public ones there. The page itself keeps none: it asks again for
each opening.

The page's own estimate() makes the prices, with the real number of bidders. A line counts that has a quantity, was priced by half of
the bidders or more and is neither a lump sum nor an allowance. A project counts that has a date, three bidders or more, one of them
awarded the job, and three lines or more with a price here, all of them priced by the awarded bidder too. Both sides are summed over
the same lines.

The competition discount and the steps to P70 and P80 are today's (web/fixed_numbers.py), for the older projects too. So the figures
judge the matching, the references and the line prices, not a new discount or new steps.

The locked test set is there to confirm a decision that was made and written down before, not to compare variants. WHY says which one;
each run on it is noted in data/test_holdout/access_log.csv. It is not scored while a line of it has not been compared.
"""
import argparse
import collections
import csv
import datetime
import glob
import json
import math
import os
import statistics
import sys
import tempfile

from folders import ROOT

import city_bids
import estimate_low_bid
from fixed_numbers import CALIBRATION
from same_item_matching.support import deepseek
from same_item_matching.support.ignore_rule import ignored

LOCKED = os.path.join(ROOT, "data", "test_holdout", "locked_projects.csv")
STORED = os.path.join(ROOT, "data", "llm_labels")                 # DeepSeek's stored answers: deepseek_answers_*/answers.jsonl
ASKED = "deepseek_answers_back_test"                             # where --ask keeps what it learns
LOG = os.path.join(ROOT, "data", "test_holdout", "access_log.csv")
GROUPS = ((1, 1), (2, 2), (3, 4), (5, 9), (10, None))        # earlier projects behind a line
LARGEST = math.log(10)                                       # a line counts as ten times off at most
mean, middle = statistics.fmean, statistics.median

#: amounts: {bidder: amount} of every item. The items are what estimate() takes.
Project = collections.namedtuple("Project", "name date bidders awarded items amounts")
#: The three figures, the low bid and the middle of the bidders' totals, all on the same lines. lines: [Line]
Scored = collections.namedtuple("Scored", "name date p50 p70 p80 low middle lines unpriced unread")
#: ours: the amount at the level of the middle bidder; step: what makes a P70 of it; bids: the middle bidder's amount
Line = collections.namedtuple("Line", "projects ours step bids")


def projects(quotes, dates):
    """[Project], by date, of city_bids.read()'s quotes and dates."""
    lines, texts = collections.defaultdict(lambda: collections.defaultdict(dict)), {}
    bidders, awarded = collections.defaultdict(set), collections.defaultdict(set)
    for q in quotes:
        bidders[q.project].add(q.bidder)
        if q.low:
            awarded[q.project].add(q.bidder)
        if q.quantity and q.quantity > 0:
            amounts = lines[q.project][q.wording, q.unit, q.quantity]
            amounts[q.bidder] = amounts.get(q.bidder, 0.0) + q.price * q.quantity
            texts.setdefault((q.project, q.wording), q.text)
    out = []
    for name, by in lines.items():
        n = len(bidders[name])
        if n < 3 or len(awarded[name]) != 1 or dates[name] == city_bids.NEVER:
            continue
        kept = [(line, amounts) for line, amounts in by.items() if 2 * len(amounts) >= n and not ignored(line[0], line[1])]
        items = [{"description": texts[name, w], "desc_norm": w, "unit": u, "quantity": q} for (w, u, q), _ in kept]
        out.append(Project(name, dates[name], n, next(iter(awarded[name])), items, [amounts for _, amounts in kept]))
    return sorted(out, key=lambda p: (p.date, p.name))


def locked():
    """(quotes, dates) of the locked test set: the rows marked public_test, from a file of their own or, where the tables were built,
    from the whole table. They are read through a copy, because the page's reader takes no row with that mark."""
    with tempfile.TemporaryDirectory() as folder:
        copy = os.path.join(folder, "locked.csv")
        csv.field_size_limit(10 ** 8)
        with open(LOCKED if os.path.exists(LOCKED) else city_bids.PANEL, encoding="utf-8-sig", newline="") as f, \
                open(copy, "w", encoding="utf-8", newline="") as g:
            rows, write = csv.reader(f), csv.writer(g)
            head = next(rows)
            mark = head.index("source_set")
            write.writerow(head)
            for row in rows:
                if row[mark] == "public_test":
                    row[mark] = "external"
                    write.writerow(row)
        quotes, dates, _ = city_bids.read(copy)
    return quotes, dates


def open_questions(tab, some):
    """What DeepSeek has not answered yet about the lines of these projects."""
    lines = {tab.same_item.line(it["desc_norm"], it["unit"], p.date, it["description"]) for p in some for it in p.items}
    return {q for line in lines for q in tab.same_item.open_questions(line)}


def scored(tab, project):
    """Scored, or None when too little of the project can be compared."""
    if not project.items:
        return None
    r = estimate_low_bid.estimate(tab, project.items, project.bidders, project.date)
    priced = [(t, it["quantity"], amounts) for t, it, amounts in zip(r["trace"], project.items, project.amounts) if t["price"]]
    everybody = set.intersection(*(set(amounts) for _, _, amounts in priced)) if priced else set()
    if len(priced) < 3 or project.awarded not in everybody:
        return None
    totals = {b: sum(amounts[b] for _, _, amounts in priced) for b in everybody}
    step = r["expected_low_p70"] / r["market_total"]
    return Scored(project.name, project.date, r["expected_low"], r["expected_low_p70"], r["expected_low_p80"], totals[project.awarded],
                  middle(totals.values()), [Line(t["n_projects"], t["price"] * q, step, middle(amounts.values())) for t, q, amounts in priced],
                  len(project.items) - len(priced), sum(t.get("same_item") == "unread" for t in r["trace"]))


def figures(some):
    """What is said about some scored projects."""
    lines = [x for p in some for x in p.lines]
    off = lambda pairs: mean(abs(math.log(a / b)) for a, b in pairs)
    return {"projects": len(some), "lines": len(lines), "lines without a price": sum(p.unpriced for p in some),
            "of these not compared": sum(p.unread for p in some),
            "line, times off": math.exp(mean(min(abs(math.log(x.ours * x.step / x.bids)), LARGEST) for x in lines)),
            "P70, off the middle total": math.exp(off((p.p70, p.middle) for p in some)) - 1,
            "P50, half within": middle(abs(p.p50 / p.low - 1) for p in some),
            "low bid above P70": mean(p.low > p.p70 for p in some), "low bid above P80": mean(p.low > p.p80 for p in some)}


def report(some):
    f = figures(some)
    print("%d projects bid from %s to %s, each priced from the projects before it" % (f["projects"], some[0].date, some[-1].date))
    print("%d lines have a price, %d have none%s" % (f["lines"], f["lines without a price"],
                                                     "" if not f["of these not compared"] else
                                                     "; DeepSeek has not compared %d of these yet (--ask)" % f["of these not compared"]))
    print("  a line, at the P70 level     %.3f times off the middle bidder's price on average" % f["line, times off"])
    print("  P70                          %.1f%% off the middle of the bidders' totals on average" % (100 * f["P70, off the middle total"]))
    print("  P50                          half of the projects within %.1f%% of the low bid" % (100 * f["P50, half within"]))
    print("  the low bid was above P70    on %.1f%% of the projects" % (100 * f["low bid above P70"]))
    print("  the low bid was above P80    on %.1f%% of the projects (at most 20%%)" % (100 * f["low bid above P80"]))
    print("earlier projects with the same item, lines, half of them within:")
    for least, most in GROUPS:
        x = [abs(a.ours / a.bids - 1) for p in some for a in p.lines if a.projects >= least and (most is None or a.projects <= most)]
        if x:
            print("  %-9s %6d lines   %.0f%% of the middle bidder's price" % (
                "%d or more" % least if most is None else least if least == most else "%d to %d" % (least, most), len(x), 100 * middle(x)))
    print("by year:")
    for year in sorted({p.date[:4] for p in some}):
        y = figures([p for p in some if p.date[:4] == year])
        print("  %s  %3d projects   line %.3f times   P70 %.1f%% off   P50 half within %.1f%%   above P80 %.1f%%" % (
            year, y["projects"], y["line, times off"], 100 * y["P70, off the middle total"], 100 * y["P50, half within"],
            100 * y["low bid above P80"]))
    return f


def save(path, some):
    """The form that tests/build_city_accuracy.py reads: amounts, and the divisors that make P70 and P80 of a P50."""
    with open(path, "w", encoding="utf-8") as g:
        json.dump({"projects": [{"pk": p.name, "D": p.date, "lines": len(p.lines), "low": p.low, "half": p.p50, "p70": CALIBRATION["p30"],
                                 "p80": CALIBRATION["p_not_under"]} for p in some],
                   "lines": [{"pk": p.name, "refs": x.projects, "half": x.ours, "med": x.bids} for p in some for x in p.lines]}, g)


def note(action, why, result=""):
    """One line about the locked test set."""
    new = not os.path.exists(LOG)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8", newline="") as f:
        write = csv.writer(f)
        if new:
            write.writerow(("when", "action", "decision_registered_in", "result"))
        write.writerow((datetime.datetime.now().astimezone().isoformat(timespec="seconds"), action, why, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--locked", metavar="WHY")
    parser.add_argument("--since", default="2024-01-01", metavar="DAY")
    parser.add_argument("--answers", nargs="+", default=[], metavar="FILE")
    parser.add_argument("--ask", action="store_true")
    parser.add_argument("--save", metavar="FILE")
    a = parser.parse_args()
    if a.locked is not None and not a.locked.strip():
        parser.error("--locked needs the decision that the run confirms, and where it was written down")
    tab = estimate_low_bid.Tables()
    if tab.missing or tab.same_item is None:
        sys.exit("the bid prices or the library of same items are missing: run deploy/tools/fetch_data.py")
    tab.same_item.answers = deepseek.Answers(None)
    for file in a.answers or sorted(glob.glob(os.path.join(STORED, "deepseek_answers_*", "answers.jsonl"))):
        tab.same_item.answers.read(file)
    if a.ask:
        tab.same_item.answers.path = os.path.join(STORED, ASKED, "answers.jsonl")
    some = [p for p in projects(*(locked() if a.locked else (tab.quotes, tab.dates))) if p.date >= a.since]
    if not some:
        sys.exit("no project of that kind from %s on" % a.since)
    questions = open_questions(tab, some)
    if questions:
        print("%d questions to DeepSeek are open" % len(questions), flush=True)
        if a.ask:
            tab.same_item.prepare([tab.same_item.line(it["desc_norm"], it["unit"], p.date, it["description"]) for p in some for it in p.items],
                                  lambda done, n: print("  %d of %d lines compared" % (done, n), flush=True))
            questions = open_questions(tab, some)
        if a.locked and questions:
            sys.exit("The locked test set is not scored before all of its lines are compared (--ask, with a key).")
    if a.locked:
        note("back_test.py --locked started", a.locked)
    results = [x for x in (scored(tab, p) for p in some) if x]
    if not results:
        sys.exit("none of the %d projects can be compared" % len(some))
    f = report(results)
    if a.locked:
        note("back_test.py --locked done", a.locked, json.dumps({k: round(v, 4) for k, v in f.items()}))
    if a.save:
        save(a.save, results)


if __name__ == "__main__":
    main()
