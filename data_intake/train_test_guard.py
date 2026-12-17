"""Prove that no test data reaches a price: take the test rows out, let them in, and compare what an estimate reads.

The files the company supplied (source_set 'internal') and the locked public test set ('public_test', public_holdout.py) are
test data. Only public bids ('external') may price a line. Everything an estimate learns from bids it reads through city_bids.py
from data/clean/master_panel.csv: the quotes behind a line, the lettings behind the usual number of bidders, and the price index.
That code is run as it is, on the panel and on copies of it:

  the panel as it stands
  public rows only        every row with another label taken out
  one test set let in     the public rows, and the rows of one test set relabelled 'external'

  as it stands == public rows only     no row labelled as test data gets in, by any path
  one test set let in: it differs      the comparison could have seen that set; if not, it proves nothing for it, and says so

A row with the wrong label is found by provenance_check.py. The numbers of fixed_numbers.py were built from public lettings alone;
the former version of this guard, which worked them out again to prove it, is in the commit before that file (c9dfb9e).

  .venv/bin/python -B data_intake/train_test_guard.py        exit code 1 when test data gets in
"""
import collections
import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shared"))
import city_bids  # noqa: E402

PUBLIC = "external"
TEST_SETS = {"internal": "the company's files", "public_test": "the locked public test set"}


def copies(panel, folder):
    """({name: path of the copy}, {label: number of rows}). The copies are 'public rows only' and one for each test set that has
    rows, all in the order of the panel."""
    names = ["public rows only", *TEST_SETS]
    paths = {name: os.path.join(folder, "%d.csv" % i) for i, name in enumerate(names)}
    files = {name: open(path, "w", encoding="utf-8-sig", newline="") for name, path in paths.items()}
    labels = collections.Counter()
    csv.field_size_limit(10 ** 8)
    try:
        out = {name: csv.writer(f) for name, f in files.items()}
        with open(panel, encoding="utf-8-sig", newline="") as f:
            rows = csv.reader(f)
            head = next(rows)
            i = head.index("source_set")
            for writer in out.values():
                writer.writerow(head)
            for row in rows:
                label = row[i]
                labels[label] += 1
                if label == PUBLIC:
                    for writer in out.values():
                        writer.writerow(row)
                elif label in TEST_SETS:
                    row[i] = PUBLIC
                    out[label].writerow(row)
    finally:
        for f in files.values():
            f.close()
    return {name: path for name, path in paths.items() if name not in TEST_SETS or labels[name]}, labels


def check(panel=city_bids.PANEL, read=city_bids.read):
    """(what differs between the panel as it stands and its public rows alone, {test set: whether letting it in changes what is
    read}, {label: number of rows})"""
    def learned(path):
        quotes, dates, lines = read(path)
        return {"the quotes": quotes, "the lettings": city_bids.lettings(quotes, dates, city_bids.totals(quotes)),
                "the price index": lines}
    with tempfile.TemporaryDirectory(prefix="train_test_guard_") as folder:
        paths, labels = copies(panel, folder)
        public = learned(paths.pop("public rows only"))
        stands = learned(panel)
        seen = {name: learned(path) != public for name, path in paths.items()}
    return [what for what in public if stands[what] != public[what]], seen, labels


def main():
    leaks, seen, labels = check()
    print("rows of the panel: " + ", ".join("%s %d" % (k or "(no label)", n) for k, n in labels.most_common()))
    for label, name in TEST_SETS.items():
        print("  %s (%s): %s" % (name, label, "no rows in the panel, so nothing is proven for them" if label not in seen else
                                 "let in, they would change what an estimate reads" if seen[label] else
                                 "let in, they would change nothing, so this comparison proves nothing for them"))
    if leaks:
        print("FAILED: test data reaches an estimate: the panel as it stands and its public rows alone differ in "
              + ", ".join(leaks))
        return 1
    print("PASSED: the panel as it stands gives an estimate exactly what its public rows alone give it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
