"""Build web/city_accuracy.json: how close the city estimate has come, forward in time.

Reads the scored back-test of Same-Item Matching (docs/METHOD.md): public city lettings, every line priced only from lettings dated
before its own, the same lines summed on both sides. Writes two parts:

  projects   the project totals: P50 against the actual low bid, how often the low bid came in above P70 and P80, by how much P80
             was above the low bid where it was not under it (median_overshoot), and under_curve, the share of lettings whose low
             bid came in above m x P50 (the page's contingency guide reads it)
  lines      the unit prices by the number of earlier projects behind them: half of the lines were within half_within of the
             median bid. The page shows this figure beside every city line.

    .venv/bin/python tests/build_city_accuracy.py SCORE_JSON

Run it again after a change of the city method or a data rebuild, once the back-test has been scored. Only aggregates are written.
"""
import hashlib
import json
import os
import statistics
import sys

from folders import WEB

OUT = os.path.join(WEB, "city_accuracy.json")
GROUPS = ((1, 1), (2, 2), (3, 4), (5, 9), (10, 19), (20, None))
CURVE = [round(0.8 + 0.05 * i, 2) for i in range(25)]


def build(score, key="half"):
    share = lambda tests: round(sum(tests) / len(tests), 4)
    P = score["projects"]
    ratio = [p[key] / p["low"] for p in P]
    p80 = [p[key] / p["p80"] / p["low"] for p in P]
    dates = sorted(p["D"] for p in P)
    projects = {
        "lettings": len(P), "first": dates[0], "last": dates[-1], "lines": sum(p["lines"] for p in P),
        "p50_median_error": round(statistics.median(abs(r - 1) for r in ratio), 4),
        "p70_under": share([p[key] / p["p70"] < p["low"] for p in P]),
        "p80_under": share([r < 1 for r in p80]),
        "median_overshoot": round(statistics.median(r - 1 for r in p80 if r >= 1), 4),
        "under_curve": [[m, share([m * r < 1 for r in ratio])] for m in CURVE]}
    lines = []
    for least, most in GROUPS:
        L = [x for x in score["lines"] if x["refs"] >= least and (most is None or x["refs"] <= most)]
        r = [x[key] / x["med"] for x in L]
        lines.append({"from": least, "to": most, "lines": len(L), "lettings": len({x["pk"] for x in L}),
                      "half_within": round(statistics.median(abs(v - 1) for v in r), 4),
                      "within_20": share([abs(v - 1) <= 0.2 for v in r]), "ratio": round(statistics.median(r), 4)})
    return {"projects": projects, "lines": lines}


def main(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out = dict(build(json.loads(text)), source={"score_md5": hashlib.md5(text.encode()).hexdigest()},
               method="Public city lettings, each line priced from earlier lettings only; the number of bidders is the real one.")
    curve = out["projects"].pop("under_curve")
    rows = lambda xs, n: "[\n  %s]" % ",\n  ".join(", ".join(json.dumps(x) for x in xs[i:i + n]) for i in range(0, len(xs), n))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write('{"method": %s,\n "source": %s,\n "projects": %s, "under_curve": %s},\n "lines": %s}\n' % (
            json.dumps(out["method"]), json.dumps(out["source"]), json.dumps(out["projects"])[:-1], rows(curve, 5),
            rows(out["lines"], 1)))
    for x in out["lines"]:
        print("%3s to %-4s projects: %5d lines, half within %.1f%%" % (x["from"], x["to"] or "", x["lines"], 100 * x["half_within"]))
    print(json.dumps(out["projects"]))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
