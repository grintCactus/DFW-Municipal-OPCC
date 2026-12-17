"""The Vague-Item Rule: a reference that says too little of the new line is used alone.

A reference is vague when 40% or more of the new line's words are not in it, both texts in the uniform spelling. Every word
counts the same; there is no word list and nothing about any one item. A reference that is not vague also brings in what the
Same-Item Graph ties to it; a vague one does not (the owner's decision, 2026-12-15).
"""
from .support.uniform_spelling import words

VAGUE = 40          # percent of the new line's words that the reference does not say


def unsaid(new, start):
    """(words of the new line that are not in the reference, words of the new line)"""
    n = words(new)
    return len(n - words(start)), len(n)


def is_vague(new, start):
    missing, total = unsaid(new, start)
    return total > 0 and 100 * missing >= VAGUE * total
