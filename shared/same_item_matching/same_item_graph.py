"""The Same-Item Graph: which of a new line's candidates are used once the first references are known. No model is called.

The new line and its candidates come in without allowances and lump sums: the matching leaves them out at its entry and in
the Candidate Search's list (support/ignore_rule.py), so nothing here looks for them again.

  1. A start is a candidate that the Same-Item Judge marks as the same item and the Attribute Check agrees with, or the line's
     own wording when a city has bid it before. Starts come in as input and are always used.
  2. A start that is not vague (vague_item_rule.py) also brings in what the graph ties to it: one step only, same unit, and
     only where the Attribute Check agrees. A vague start is used alone.

The graph holds only pairs of public wordings that were judged to be the same item in a review. What the Judge finds for a line
is never written into it.
"""
from .vague_item_rule import is_vague


def references(new, unit, starts, candidates, graph, agrees, text):
    """The candidates used for the new line, in list order: [(wording, "start" or "linked")].

    new         text of the new line
    starts      wordings that are starts
    candidates  wordings of the Candidate Search, in list order
    graph       {(wording, unit): wordings tied to it}
    agrees      wording -> True when the Attribute Check agrees with the new line
    text        wording -> its text
    """
    starts = set(starts)
    heads = [s for s in starts if not is_vague(new, text(s))]
    out = []
    for w in candidates:
        if w in starts:
            out.append((w, "start"))
        elif any(w in graph.get((s, unit), ()) for s in heads) and agrees(w):
            out.append((w, "linked"))
    return out
