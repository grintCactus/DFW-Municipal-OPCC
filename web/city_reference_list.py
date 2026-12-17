"""The order of the references in the list that a person sees. It has no part in the price (city_line_price.py).

  1. How alike the texts are, in four steps: 80% or more of the words the same, 60 to 80, 40 to 60, under 40.
  2. How old the bid is, in steps of 12 months back from the bid date.
  3. How many times larger or smaller the quantity is.
  4. The newer one first.
A project that holds several matching lines is listed once, at the place of its best line.
"""
import math

from city_line_price import months_back
from same_item_matching.support.uniform_spelling import words

STEPS = (80, 60, 40)                  # percent of the words of both texts
AGE_STEP = 12                         # months


def alike(new, reference):
    """(words that both texts have, words of the two together)"""
    x, y = words(new), words(reference)
    return (1, 1) if new == reference else (len(x & y), len(x | y))


def step(new, reference):
    """0: 80% or more of the words of both texts are the same, 1: 60 to 80, 2: 40 to 60, 3: under 40."""
    same, total = alike(new, reference)
    return next((i for i, cut in enumerate(STEPS) if total and 100 * same >= cut * total), len(STEPS))


def age(date, earlier):
    """0: within 12 months before the bid date, 1: 12 to 24 months, ..."""
    n = 0
    while earlier < months_back(date, AGE_STEP * (n + 1)):
        n += 1
    return n


def quantity_distance(quantity, reference_quantity):
    if reference_quantity and reference_quantity > 0 and quantity and quantity > 0:
        return abs(math.log(quantity / reference_quantity))
    return math.inf


def in_order(found, text, date, quantity, text_of):
    """found: city_line_price.projects(); text: the new line's text; text_of: wording -> its text.
    [(project, best line first in its lines)] in the order of the list."""
    out = []
    for p in found:
        lines = sorted((((step(text, text_of(w)), age(date, b.date), quantity_distance(quantity, b.quantity)), w, b, price)
                        for price, w, b in p.lines), key=lambda x: x[:2])
        out.append((lines[0][0], [-ord(c) for c in p.date], p.project, p, [(price, w, b) for _, w, b, price in lines]))
    out.sort(key=lambda x: x[:3])
    return [(p, lines) for _, _, _, p, lines in out]
