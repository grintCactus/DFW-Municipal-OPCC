"""A made-up language model for the tests.

It answers at once, by the words that two descriptions share, and what it answers stays in memory. With it no test sends anything to
DeepSeek.

    import made_up_model
    engine = made_up_model.engine()              # the page's engine; the tests are skipped where there are no bid prices
    model = made_up_model.use(engine)            # None where this computer has no same-item library

The page with it, for the browser tests:

    .venv/bin/python tests/made_up_model.py PORT
"""

import os
import re
import sys
import unittest

import folders                         # noqa: F401 (puts web/ and shared/ on the path)
import city_bids
from same_item_matching.support.deepseek import Answers

os.environ["DEEPSEEK_API_KEY"] = ""    # a test that forgets the made-up model has no key to ask the real one with


def words(text):
    return set(re.findall(r"[a-z0-9]+", re.sub(r"\[units.*", "", text.lower())))


class MadeUpModel:
    """The interface of same_item_matching.support.deepseek.DeepSeek. asked: the questions it has answered."""

    def __init__(self):
        self.asked = []

    def available(self):
        return True

    def ask(self, questions):
        for kind, question in questions:
            self.asked.append((kind, question))
            yield (kind, question), self.judge(question) if kind == "judge" else "item: something\ntype: none"

    @staticmethod
    def judge(question):
        """The same item: the new line has at least half of the candidate's words, and the candidate has more than two."""
        new, rows = question.split("\nCandidates:\n")
        mine, marks = words(new.replace("Query: ", "")), []
        for row in rows.split("\n\n")[0].split("\n"):
            number, text = row.split(".", 1)
            theirs = words(text)
            same = len(theirs) > 2 and 2 * len(mine & theirs) >= len(theirs)
            marks.append("%s|%s" % (number, "S" if same else "N"))
        return "\n".join(marks)


def bid_prices():
    """Skips the tests that ask for it where the bid prices are missing: a fresh checkout has none."""
    if not os.path.exists(city_bids.PANEL):
        raise unittest.SkipTest("the bid prices are not in this checkout: run deploy/tools/fetch_data.py")


def engine():
    """The engine of the page, loaded."""
    import app
    bid_prices()
    app.ENGINE.load()
    if not app.ENGINE.state["ready"]:
        raise RuntimeError("the production estimator did not load: %s" % app.ENGINE.state["error"])
    return app.ENGINE


def use(engine):
    """Put it in the place of the real model. The engine is loaded."""
    matching = engine.tab.same_item
    if matching is None:
        return None
    matching.model, matching.answers = MadeUpModel(), Answers(path=None)
    matching._found.clear()            # what another model has found
    engine.city.openings.clear()       # the openings of the page are copies with the model they were made with
    return matching.model


if __name__ == "__main__":
    import app
    use(engine())
    app.serve(port=int(sys.argv[1]))
