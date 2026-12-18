"""The known answer: a public schedule with what DeepSeek answered about its lines, and the P50, P70 and P80 that have to come out.

    python known_answer/check.py                  prices schedule.csv and compares with expected.json; asks DeepSeek nothing
    python known_answer/check.py --ask            also puts one question to DeepSeek, which shows that the key works
    python known_answer/check.py write ANSWERS    while the package is built (deploy/tools/build_package.py): takes the answers about
                                                  this schedule out of the file ANSWERS (the one stored beside it in the checkout's
                                                  tests/fixtures/) and writes answers.jsonl and expected.json

It stands in the package beside web/ and shared/ and runs in the server's container before a new version is started.
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "web"), os.path.join(ROOT, "shared")]
import estimate_low_bid  # noqa: E402
from same_item_matching import attribute_check  # noqa: E402
from same_item_matching.support import deepseek  # noqa: E402

BIDDERS, BID_DATE = 5, "2025-03-10"        # of the letting that the schedule was taken from
SCHEDULE, ANSWERS, EXPECTED = (os.path.join(HERE, name) for name in ("schedule.csv", "answers.jsonl", "expected.json"))


class Used(deepseek.Answers):
    """Remembers which answers were looked up."""

    def __init__(self, path):
        super().__init__(path)
        self.used = {}

    def get(self, key, default=None):
        reply = super().get(key, default)
        if reply is not None:
            self.used[key] = reply
        return reply


def priced(answers):
    """What comes out of the schedule with these answers."""
    tab = estimate_low_bid.Tables()
    if tab.missing or tab.same_item is None:
        sys.exit("missing: %s" % (tab.missing or tab.same_item_missing))
    tab.same_item.model, tab.same_item.answers = None, answers
    items = estimate_low_bid.read_schedule(SCHEDULE)
    not_compared = estimate_low_bid.read_lines(tab, items, BID_DATE)
    r = estimate_low_bid.estimate(tab, items, BIDDERS, BID_DATE)
    return {"lines": r["n_items"], "lines with a price or an amount": r["priced"], "lines not compared": not_compared,
            "P50": r["expected_low"], "P70": r["expected_low_p70"], "P80": r["expected_low_p80"]}


def write(source):
    answers = Used(source)
    result = priced(answers)
    if result["lines not compared"]:
        sys.exit("%d lines of the schedule have no answer in %s: run tests/integration_check.py on the schedule once with a "
                 "DeepSeek key, which adds DeepSeek's answers to that file" % (result["lines not compared"], os.path.basename(source)))
    open(ANSWERS, "w").close()
    deepseek.Answers(ANSWERS).update(answers.used)
    with open(EXPECTED, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    return result


def check(ask):
    with open(EXPECTED, encoding="utf-8") as f:
        expected = json.load(f)
    result, wrong = priced(deepseek.Answers(ANSWERS)), 0
    for name, value in expected.items():
        same = math.isclose(result[name], value, rel_tol=1e-9)
        wrong += not same
        print("%-34s %18s  %s" % (name, "{:,.2f}".format(result[name]), "as expected" if same else
                                  "EXPECTED " + "{:,.2f}".format(value)))
    if ask:
        try:
            question = attribute_check.question("CONCRETE RIPRAP 18 INCH", "")
            (_, reply), = deepseek.DeepSeek().ask([("attributes", question)])
            print("DeepSeek answers in %d lines" % len(reply.splitlines()))
        except deepseek.ModelError as e:
            wrong += 1
            print("DeepSeek does not answer: %s" % e)
    print("KNOWN ANSWER: %s" % ("IDENTICAL" if not wrong else "%d DIFFERENCES" % wrong))
    return 1 if wrong else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["write"]:
        print(json.dumps(write(sys.argv[2])))
    else:
        sys.exit(check("--ask" in sys.argv[1:]))
