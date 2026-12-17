"""Likeness of meaning between wordings: the cosine of their vectors from the small local text model (shared/semantic_embed.py).

The vectors of all public wordings are stored; a new wording gets its vector when it is asked for. Nothing leaves the computer.
"""
import json
import os
import re

import numpy as np

import semantic_embed


def folded(wording):
    """As the stored wordings are written: lower case, a-z 0-9 / only, single spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 /]", " ", str(wording or "").lower())).strip()


def stored(folder=semantic_embed.CLEAN):
    """The Vectors of all public wordings, or None when they are not on this computer."""
    index, vectors = (os.path.join(folder, name) for name in (semantic_embed.INDEX_NAME, semantic_embed.VECTORS_NAME))
    if not (os.path.exists(index) and os.path.exists(vectors)):
        return None
    with open(index, encoding="utf-8") as f:
        wordings = json.load(f)
    return Vectors(np.load(vectors), {w: i for i, w in enumerate(wordings)})


class Vectors:
    def __init__(self, matrix, row):
        """matrix: one unit vector in each row; row: wording -> its row."""
        self.matrix, self.row = matrix, row

    def vector(self, wording):
        """None when the wording is not stored and the text model is not on this computer."""
        i = self.row.get(wording, self.row.get(folded(wording)))
        if i is not None:
            return self.matrix[i]
        return semantic_embed.vectors_for([wording]).get(wording) if wording else None

    def of(self, wordings, first_date):
        return Wordings(self, [w for w in wordings if w in self.row], first_date)

    def nearest(self, wording, accept, most):
        """The stored wording nearest in meaning that accept() takes, among the `most` nearest."""
        v = self.vector(wording)
        if v is None:
            return None
        likeness = self.matrix @ v
        words = self._stored()
        for i in np.argsort(-likeness, kind="stable")[:most]:
            if words[i] != wording and accept(words[i]):
                return words[i]
        return None

    def _stored(self):
        if not hasattr(self, "_words"):
            self._words = sorted(self.row, key=self.row.get)
        return self._words


class Wordings:
    """The wordings of one unit, with the date each was first bid."""

    def __init__(self, vectors, wordings, first_date):
        self.vectors, self.wordings = vectors, wordings
        self.matrix = vectors.matrix[[vectors.row[w] for w in wordings]] if wordings else None
        self.first = np.array([first_date(w) for w in wordings]) if wordings else None

    def like(self, wording, date):
        """Those bid before the date, the most alike first."""
        v = self.vectors.vector(wording) if self.wordings else None
        if v is None:
            return []
        likeness = self.matrix @ v
        open_ = np.flatnonzero(self.first < date)
        return [self.wordings[i] for i in open_[np.lexsort((open_, -likeness[open_]))]]
