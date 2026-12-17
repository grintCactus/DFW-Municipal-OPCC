"""Similar projects: the earlier city projects that are most like a schedule, for a person to look at.

No price uses them. They are looked for after the schedule is priced, among the references that its lines already have, so every one
of them was bid before the bid date and nothing is asked of the language model. Only a project whose lowest bidder is known counts
(city_bids.lettings): in the others a bidder's total may lack part of the lines, and would mislead.

A project is listed only when it has at least half of the schedule's items (LEAST_SHARED): five of ten. It has an item when it is a
reference of the line. Lump sums and allowances are compared with nothing and are not counted; a line without a reference is.

The LISTED projects with the highest score are shown, often fewer and often none. The score is the product of five numbers:

  1. Overlap. The mean of the share of the items that the project has and of the share of the money in them (of the money in the
     lines with a price).
  2. Size. The project's unit-priced lines against the schedule's lines with a price: 1 for the same size, 0.71 for twice or half
     of it, 0.32 for ten times or a tenth (one over the square root).
  3. The same owner counts ALIKE times.
  4. The same type of work counts ALIKE times.
  5. Age. Every HALF_LIFE years before the bid date halve it.
"""
import collections
import datetime

from same_item_matching.support.ignore_rule import ignored

LEAST_SHARED = 0.5
ALIKE = 1.5
HALF_LIFE = 3                         # years
LISTED = 4


def score(overlap, size, same_owner, same_work_type, years):
    """size: how many times as large as the schedule the project is."""
    return overlap * min(size, 1 / size) ** 0.5 * ALIKE ** (same_owner + same_work_type) * 0.5 ** (years / HALF_LIFE)


def find(lines, panel, work_type):
    """lines: every line of the schedule with its references (city_engine.CityEngine.references). panel: what is known of the
    earlier projects (engine_production.PanelIndex). work_type: the schedule's type of work, or "".

    The similar projects, the most similar first, each with the lines that it shares with the schedule."""
    known = {x.project: x for x in panel.lettings if x.project in panel.unit_total}
    compared = [x for x in lines if not ignored(x["description"], x["unit"])]
    priced = [x for x in lines if x["status"] == "priced"]
    amount = lambda x: x["market_unit_price"] * x["quantity"]
    total = sum(map(amount, priced))
    shared = collections.defaultdict(list)
    for x in priced:
        for reference in x["references"]:
            if reference["key"] in known:
                shared[reference["key"]].append((x, reference))
    found = []
    for key, pairs in shared.items():
        share = len(pairs) / len(compared)
        if share < LEAST_SHARED:
            continue
        project, (line, reference) = known[key], pairs[0]
        money, size = sum(amount(x) for x, _ in pairs) / total, panel.unit_total[key] / total
        same_owner, same_work_type = reference["same_owner"], bool(work_type) and project.work_type == work_type
        age = datetime.date.fromisoformat(line["bid_date"]) - datetime.date.fromisoformat(project.date)
        found.append((score((share + money) / 2, size, same_owner, same_work_type, age.days / 365.25), project.date, key, {
            "key": key, "project": reference["project"], "date": project.date, "owner": reference["owner"], "same_owner": same_owner,
            "work_type": project.work_type, "same_work_type": same_work_type, "bidders": project.bidders,
            "low_total": reference["low_total"], "middle_total": project.total, "size": size,
            "shared_lines": len(pairs), "compared_lines": len(compared), "shared_money": money,
            "lines": [dict({k: x[k] for k in ("item_no", "description", "unit", "p50_unit_price")}, match=r["match"])
                      for x, r in pairs]}))
    return [project for *_, project in sorted(found, key=lambda x: x[:3], reverse=True)[:LISTED]]
