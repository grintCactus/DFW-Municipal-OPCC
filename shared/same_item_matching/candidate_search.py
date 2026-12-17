"""The Candidate Search: the 40 earlier wordings that are most like the new line. Text only: no price, date or grade.

The wordings of the same unit that a city has bid before the line's own date come in by likeness of meaning (the local text
model's vectors, semantic_embed.py). This module puts them in their final order, and the first 40 are the candidates:
  - wordings that state another size or another colour go to the end;
  - then the same action and the same item label first, then the same action and an item label that holds the other one,
    then the rest; by likeness of meaning within each group.
The labels (action, item, size) were written once for every public wording. A line whose wording is not public has none: it
takes the action and the item of the public wording nearest in meaning, without its size (on 1,243 graded lines whose own
label was taken away this kept 89% of the graded same items among the 40; without any label 73%).
The Same-Item Judge (same_item_judge.py) reads the candidates one by one.
"""
import functools
import re

FIRST = 40
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:in\b|inch|\"|ft\b|foot|feet|mm\b|x\s*\d)")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
COLOUR = {"white": "white", "w": "white", "wht": "white", "yellow": "yellow", "y": "yellow", "yel": "yellow",
          "ylw": "yellow", "red": "red", "blue": "blue", "black": "black", "green": "green"}
NO_LABEL = ("", "", "")


def _norm(s):
    return " ".join(str(s or "").lower().split())


def make_label(act, item, size):
    return (_norm(act), _norm(item), str(size or ""))


@functools.lru_cache(maxsize=50000)
def _sizes(wording):
    return frozenset(SIZE.findall(wording.replace("-", " ")))


@functools.lru_cache(maxsize=50000)
def _colours(wording):
    return frozenset(COLOUR[x] for x in wording.split() if x in COLOUR)


def _differ(a, b):
    return bool(a and b and not a <= b and not b <= a)


def order(wording, found, label, own=None):
    """The found wordings in their final order.

    wording   the new line's normalised wording
    found     the available wordings by likeness of meaning
    label     wording -> (action, item, size) from make_label(), or None
    own       the new line's label when its wording has none
    """
    q = label(wording) or own or NO_LABEL
    q_items, q_label_size = set(q[1].split()), set(NUMBER.findall(q[2]))
    q_sizes, q_colours = _sizes(wording), _colours(wording)

    def key(i):
        w = found[i]
        lab = label(w) or NO_LABEL
        colours = _colours(w)
        conflict = (_differ(q_sizes, _sizes(w)) or _differ(q_label_size, set(NUMBER.findall(lab[2])))
                    or bool(q_colours and colours and not q_colours & colours))
        items = set(lab[1].split())
        if not q_items or lab[0] != q[0]:
            tier = 2
        elif items == q_items:
            tier = 0
        else:
            tier = 1 if items and (items <= q_items or q_items <= items) else 2
        return conflict, tier, i
    return [found[i] for i in sorted(range(len(found)), key=key)]


def candidates(wording, found, label, own=None):
    """The candidates of the new line: the first 40 in the final order."""
    return order(wording, found, label, own)[:FIRST]
