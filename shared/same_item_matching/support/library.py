"""The library of Same-Item Matching: what is read once about every public wording, and which wordings are tied.

Files in data/clean, written by data_intake/build_same_item_library.py (not versioned):
  same_item_wordings.jsonl     one row for each public wording: key (normalised), text (as printed), item (TxDOT's item code or
                               ""), label [action, item, size] and attributes (what the local model listed, null when not read)
  same_item_links.jsonl        pairs of wordings that a review found to be the same item: a, b, unit
  same_item_word_counts.json   word counts of the public city descriptions, for the uniform writing

Only public bid items are in it. A user's takeoff lines never are, and neither is anything the Judge finds.
"""
import json
import os

from . import uniform_writing
from ..candidate_search import make_label
from .ignore_rule import ignored

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
FOLDER = os.path.join(ROOT, "data", "clean")
WORDINGS, LINKS, WORD_COUNTS = "same_item_wordings.jsonl", "same_item_links.jsonl", uniform_writing.COUNTS_NAME


class Library:
    def __init__(self, folder=FOLDER):
        self.folder = folder
        self._text, self._item, self._label, self._attributes, self.graph = {}, {}, {}, {}, {}
        path = os.path.join(folder, WORDINGS)
        self.missing = not os.path.exists(path)
        if self.missing:
            return
        with open(path, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                k = r["key"]
                self._text[k], self._label[k] = r["text"], make_label(*r["label"])
                if r.get("item"):
                    self._item[k] = r["item"]
                if r.get("attributes") is not None:
                    self._attributes[k] = r["attributes"]
        with open(os.path.join(folder, LINKS), encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                a, b, unit = r["a"], r["b"], r["unit"]
                if ignored(self.text(a), unit) or ignored(self.text(b), unit):
                    continue
                self.graph.setdefault((a, unit), set()).add(b)
                self.graph.setdefault((b, unit), set()).add(a)
        uniform_writing.use_counts(path=os.path.join(folder, WORD_COUNTS))

    def __contains__(self, wording):
        return wording in self._text

    def __len__(self):
        return len(self._text)

    def text(self, wording):
        """The wording as printed in a public bid tabulation; the wording itself when the library does not have it."""
        return self._text.get(wording, wording)

    def printed(self, wording):
        """As text(), but empty when the library does not have the wording."""
        return self._text.get(wording, "")

    def item(self, wording):
        return self._item.get(wording, "")

    def label(self, wording):
        return self._label.get(wording)

    def attributes(self, wording):
        return self._attributes.get(wording)

    def wordings(self):
        return self._text.keys()
