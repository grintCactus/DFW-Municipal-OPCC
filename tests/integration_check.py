"""Wiring check: one takeoff priced through the UI's HTTP API and through the
production estimator's own entry point must give identical totals.

    .venv/bin/python tests/integration_check.py TAKEOFF.csv \\
        --bidders 5 --bid-date 2025-10-09 \\
        [--owner legistar/coppell] [--work-type erosion] \\
        [--amount 126=80000]          # an owner-set allowance, repeatable

1. UI path: starts the UI server in this process on a free loopback port,
   uploads the file to POST /api/takeoff/file, classifies the lines with
   POST /api/classify and prices them with POST /api/estimate -- real HTTP.
   Owner-set amounts come from --amount (by item number) or, as in the page,
   from the file's amount / unit-price column on allowance lines.
   Before that it asks POST /api/match until every line has been read, as
   the page does: DeepSeek compares the lines (some seconds; the description
   and unit of a line are sent). Without a key only the lines answered below
   have a price, on both paths.
2. Production path: writes the same lines, with the unit and desc_norm the UI
   reported and the same owner-set amounts (amount + owner_fixed=yes, as
   run_schedule reads them), to a schedule CSV in a temporary directory and
   runs estimate_low_bid.run_schedule() on it -- the CLI's own code path
   (`estimate_low_bid.py --schedule`), which loads its own tables.
3. Compares P50, trial P70, the retained P80 baseline, the total before the
   competition discount, the owner-set money and every line's price exactly.

Both paths use the same answers of DeepSeek. Those stored for the takeoff
stand beside it, in a file of the same name ending in .answers.jsonl (the
fixture's: tests/fixtures/takeoff_public_creek_bank.answers.jsonl). They are
read first; DeepSeek is asked only what they do not answer, and its replies
are added to that file. Without such a file the answers stay in memory.

A job whose own bids are already in the price history is a wiring check,
not an accuracy test. Nothing is written into the repository; the takeoff
file is read where it is.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request

import folders  # noqa: F401 (puts web/, shared/ and data_intake/ on the path)
from same_item_matching.support import deepseek


def _post(base, path, body, ctype="application/json"):
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def _multipart(name, data):
    boundary = "----bidestimator%d" % time.time_ns()
    head = ('--%s\r\nContent-Disposition: form-data; name="file"; '
            'filename="%s"\r\nContent-Type: text/csv\r\n\r\n'
            % (boundary, name)).encode("utf-8")
    return (head + data + ("\r\n--%s--\r\n" % boundary).encode("ascii"),
            "multipart/form-data; boundary=%s" % boundary)


def stored_answers(takeoff):
    """DeepSeek's answers about this takeoff: from the file beside it
    (NAME.answers.jsonl), which new ones are added to, or in memory only."""
    path = os.path.splitext(takeoff)[0] + ".answers.jsonl"
    return deepseek.Answers(path if os.path.exists(path) else None)


def ui_path(path, n, bid_date, owner, work_type, amounts=None, answers=None):
    """(result, lines, classification, owner-set amounts by row id) through
    the HTTP API. `amounts`: {item_no: amount}. `answers`: what DeepSeek has
    answered (stored_answers); its requests send no opening of the page, so
    they use the tables' own matching, which takes these."""
    amounts = amounts or {}
    import app
    srv = app.make_server("127.0.0.1", 0)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        app.ENGINE.load()
        if answers is not None and app.ENGINE.tab.same_item is not None:
            app.ENGINE.tab.same_item.answers = answers
            app.ENGINE.tab.same_item._found.clear()
        with open(path, "rb") as fh:
            body, ctype = _multipart("takeoff" + os.path.splitext(path)[1],
                                     fh.read())
        parsed = _post(base, "/api/takeoff/file", body, ctype)
        lines = parsed["lines"]
        cls = _post(base, "/api/classify", json.dumps(
            {"lines": [{"row_id": l["row_id"], "description": l["description"],
                        "unit": l["unit"], "quantity": l["quantity"],
                        "file_amount": l.get("amount"),
                        "file_unit_price": l.get("unit_price")}
                       for l in lines]}).encode())["lines"]
        while True:
            m = _post(base, "/api/match", json.dumps(
                {"bid_date": bid_date,
                 "lines": [{k: l[k] for k in ("row_id", "description", "unit",
                                              "quantity")}
                           for l in lines]}).encode())
            if m["state"] != "reading":
                print("matching    : %s, %d of %d lines %s"
                      % (m["state"], m["ready"], m["total"], m["message"]))
                break
            time.sleep(1.0)
        by = {c["row_id"]: c for c in cls}
        amt = {}
        for l in lines:
            a = amounts.get(l["item_no"])
            if a is None:
                a = by[l["row_id"]].get("import_amount")
            if a:
                amt[l["row_id"]] = float(a)
        payload = {"n_bidders": n, "bid_date": bid_date,
                   "owner": owner, "work_type": work_type,
                   "items": [{"row_id": l["row_id"], "item_no": l["item_no"],
                              "description": l["description"],
                              "unit": l["unit"], "quantity": l["quantity"],
                              "amount": amt.get(l["row_id"])}
                             for l in lines]}
        res = _post(base, "/api/estimate", json.dumps(payload).encode())
        return res, lines, cls, amt
    finally:
        srv.shutdown()
        srv.server_close()


def production_path(lines, cls, n, bid_date, amounts=None, answers=None):
    """run_schedule() on a schedule CSV holding the same lines and the same
    owner-set amounts ({row_id: amount}, written as amount +
    owner_fixed=yes), with the same answers of DeepSeek as the UI path."""
    amounts = amounts or {}
    import upstream
    E = upstream.estimator
    by = {c["row_id"]: c for c in cls}
    d = tempfile.mkdtemp(prefix="ui_integration_")
    sched = os.path.join(d, "schedule.csv")
    try:
        with open(sched, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["item_no", "description", "desc_norm", "unit",
                        "quantity", "amount", "owner_fixed"])
            for l in lines:
                c = by[l["row_id"]]
                w.writerow([l["item_no"], l["description"], c["desc_norm"],
                            c["unit"], repr(float(l["quantity"] or 0.0)),
                            repr(float(amounts[l["row_id"]]))
                            if amounts.get(l["row_id"]) else "",
                            "yes" if amounts.get(l["row_id"]) else ""])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = E.run_schedule(sched, n, bid_date, answers)
        return r, out.getvalue()
    finally:
        try:
            os.remove(sched)
            os.rmdir(d)
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("takeoff")
    ap.add_argument("--bidders", type=int, required=True)
    ap.add_argument("--bid-date", required=True)
    ap.add_argument("--owner", default="")
    ap.add_argument("--work-type", default="")
    ap.add_argument("--amount", action="append", default=[],
                    metavar="ITEM=AMOUNT",
                    help="an owner-set amount for the line with this item "
                         "number (repeatable)")
    ap.add_argument("--json", help="also write the comparison to this file")
    a = ap.parse_args(argv)

    amounts = {}
    for x in a.amount:
        k, _, v = x.partition("=")
        amounts[k.strip()] = float(v.replace(",", ""))
    t0 = time.time()
    answers = stored_answers(a.takeoff)
    before = len(answers)
    res, lines, cls, amt = ui_path(a.takeoff, a.bidders, a.bid_date, a.owner,
                                   a.work_type, amounts, answers)
    t1 = time.time()
    r, printout = production_path(lines, cls, a.bidders, a.bid_date, amt,
                                  answers)
    t2 = time.time()

    pairs = [
        ("P50 (expected low bid)", res["headline"]["p50"], r.get("expected_low")),
        ("P70 (trial OPCC)", res["headline"].get("p70"), r.get("expected_low_p70")),
        ("P80 (retained baseline)", res["headline"]["p80"],
         r.get("expected_low_p80")),
        ("before the discount", res["totals"]["market_total"],
         r.get("market_total")),
        ("owner-set money", res["totals"]["fixed_total"], r.get("fixed_total")),
    ]
    same = all(u == p for _, u, p in pairs)
    lines_same = [t.get("price") for t in r["trace"]] == \
        [l["market_unit_price"] if l["status"] == "priced" else None
         for l in res["lines"]]
    print("takeoff     : %s (%d lines)" % (os.path.basename(a.takeoff),
                                           len(lines)))
    print("inputs      : %d bidders, bid date %s, owner %r, work type %r"
          % (a.bidders, a.bid_date, a.owner, a.work_type))
    print("DeepSeek    : %d answers stored%s, %d asked now" % (
        before, " in " + os.path.basename(answers.path) if answers.path
        else "", len(answers) - before))
    print("owner-set   : %s" % (", ".join(
        "%s = %s" % (l["item_no"], "{:,.2f}".format(amt[l["row_id"]]))
        for l in lines if l["row_id"] in amt) or "none"))
    print("%-26s %20s %20s" % ("", "UI (HTTP API)", "run_schedule()"))
    for lab, u, p in pairs:
        f = (lambda v: "-" if v is None else "{:,.6f}".format(v))
        print("%-26s %20s %20s  %s" % (lab, f(u), f(p),
                                        "same" if u == p else "DIFFERENT"))
    print("line prices : %s" % ("identical" if lines_same else "DIFFERENT"))
    print("time        : UI %.1fs, production %.1fs" % (t1 - t0, t2 - t1))
    print("RESULT      : %s" % ("IDENTICAL" if same and lines_same
                                else "MISMATCH"))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"pairs": pairs, "identical": same and lines_same,
                       "inputs": vars(a)}, fh, indent=1)
    return 0 if same and lines_same else 1


if __name__ == "__main__":
    sys.exit(main())
