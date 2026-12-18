"""Makes the data file of a GitHub release: what deploy/tools/fetch_data.py puts in place on another computer. It sends nothing.

    .venv/bin/python deploy/tools/build_data.py NAME ANSWERS [ANSWERS ...]

NAME is the name of the release, for example data-2026-12-17. ANSWERS are files with DeepSeek's answers about public lines, in the
form of same_item_matching/support/deepseek.py. Never a file of web/.local/: the page kept its answers there until 2026-12-17, and
they may hold an answer about a line that somebody typed.

  data/clean/            the tables of the server's package (build_package.py), which has to have passed its check: public rows only
  data/test_holdout/     the locked test set: its README, the list of its files, and locked_projects.csv, its rows in the same columns
  answers.jsonl          the answers. Those about the package's known schedule come first: DeepSeek may have been asked twice and have
                         marked a candidate differently, and the schedule has to give the known prices on the other computer too

Where a text holds a private pattern of this computer, the package has a neutral word. The same word stands here, and the answer about
such a line goes in under the question with that word: for this the full questions (questions.jsonl.gz) stand beside the answers.
Everything is scanned (scan_public.py), and a hit stops the build.

The file goes to deploy/dfw_package_data/, which is never committed. deploy/data_bundle.json, which is, says which file it is:
fetch_data.py takes no other.
"""
import csv
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(TOOLS))
sys.path[:0] = [TOOLS, os.path.join(REPO, "web"), os.path.join(REPO, "shared")]
import build_package  # noqa: E402
import city_bids  # noqa: E402
import fetch_data  # noqa: E402
import scan_public  # noqa: E402
from same_item_matching.support import library  # noqa: E402

CLEAN = os.path.join(build_package.PACKAGE, "data", "clean")
PAGE = os.path.join(REPO, "web", ".local")      # where the page kept what DeepSeek answered until 2026-12-17
KNOWN = os.path.join(build_package.PACKAGE, "known_answer", "answers.jsonl")
LOCKED = os.path.join("data", "test_holdout")
OUT = build_package.PACKAGE + "_data"


def same_words(here, there):
    """Neutral() with the words that the package has: read off the library here and the one there."""
    neutral = build_package.Neutral()
    with open(here, encoding="utf-8") as f, open(there, encoding="utf-8") as g:
        for a, b in zip(f, g, strict=True):
            if a != b:
                pairs = zip(re.findall("[A-Za-z]+", a), re.findall("[A-Za-z]+", b), strict=True)
                neutral.words.update({x.lower(): y.lower() for x, y in pairs if x != y})
    return neutral


def locked(panel, out, neutral):
    """Writes the rows of the locked test set. Their number."""
    n, names = 0, build_package.bidders(panel)
    with open(panel, encoding="utf-8-sig", newline="") as f, open(out, "w", encoding="utf-8", newline="") as g:
        rows, write = csv.reader(f), csv.writer(g, lineterminator="\n")
        head = next(rows)
        at = {name: head.index(name) for name in build_package.COLUMNS}
        write.writerow(at)
        for row in rows:
            if (row[at["source_set"]], row[at["source"]]) == ("public_test", "city_bidtab"):
                write.writerow([row[i] if name in build_package.NUMBERS else neutral(names.get(row[i], row[i]))
                                for name, i in at.items()])
                n += 1
    return n


def answers(files, out, neutral):
    """Writes the answers of these files, the first one to each question. (Their number, the number of questions with a neutral word)"""
    md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
    rows, anew = {}, {}
    for file in files:
        if os.path.realpath(file).startswith(os.path.realpath(PAGE) + os.sep):
            sys.exit("STOP: %s is one of the page's own files; it may hold an answer about a line that somebody typed" % file)
        full = os.path.join(os.path.dirname(file), "questions.jsonl.gz")
        if os.path.exists(full):
            with gzip.open(full, "rt", encoding="utf-8") as f:
                for question in (json.loads(line)["question"] for line in f):
                    if neutral(question) != question:
                        anew[md5(question)] = md5(neutral(question))
        with open(file, encoding="utf-8") as f:
            for row in map(json.loads, f):
                row.update(question=anew.get(row["question"], row["question"]), reply=neutral(row["reply"]))
                rows.setdefault((row["kind"], row["prompt"], row["question"]), row)
    with open(out, "w", encoding="utf-8") as g:
        g.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows.values())
    return len(rows), len(anew)


def pack(folder, file, built):
    """The folder as one compressed file. Every member has the day on which the tables were built: the page shows it."""
    with open(file, "wb") as raw, gzip.GzipFile("", "wb", fileobj=raw, mtime=0) as z, tarfile.open(fileobj=z, mode="w") as t:
        for path, folders, names in os.walk(folder):
            folders.sort()
            for name in sorted(names):
                one = os.path.join(path, name)
                member = t.gettarinfo(one, os.path.relpath(one, folder))
                member.uid = member.gid = 0
                member.uname = member.gname = ""
                member.mode, member.mtime = 0o644, built
                with open(one, "rb") as f:
                    t.addfile(member, f)


def main(name, files):
    if subprocess.run([sys.executable, "-B", os.path.join(TOOLS, "check_package.py"), "--passed"]).returncode:
        sys.exit("STOP: build the server's package first and have it pass its check (build_package.py, check_package.py)")
    panel = os.path.join(CLEAN, "master_panel.csv")
    neutral, n = same_words(os.path.join(library.FOLDER, library.WORDINGS), os.path.join(CLEAN, library.WORDINGS)), {}
    with tempfile.TemporaryDirectory() as new:
        shutil.copytree(CLEAN, os.path.join(new, "data", "clean"))
        os.makedirs(os.path.join(new, LOCKED))
        for one in ("README.md", "public_holdout.csv"):
            shutil.copyfile(os.path.join(REPO, LOCKED, one), os.path.join(new, LOCKED, one))
        n["rows of the locked test set"] = locked(city_bids.PANEL, os.path.join(new, LOCKED, "locked_projects.csv"), neutral)
        n["answers"], n["questions with a neutral word"] = answers([KNOWN, *files], os.path.join(new, fetch_data.ANSWERS), neutral)
        scan = scan_public.scan([new])
        if not scan["clean"] or scan["hits"].get("email"):
            sys.exit("STOP: private patterns or e-mail addresses in the files: %s" % scan["hits"])
        os.makedirs(OUT, exist_ok=True)
        file = os.path.join(OUT, "dfw-opcc-%s.tar.gz" % name)
        pack(new, file, int(os.path.getmtime(panel)))
    with open(file, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    last = max(day for day in city_bids.read(panel)[1].values() if day != city_bids.NEVER)
    with open(os.path.join(REPO, fetch_data.WHAT), "w", encoding="utf-8") as f:
        json.dump({"release": name, "file": os.path.basename(file), "bytes": os.path.getsize(file), "sha256": digest,
                   "last_bid_date": last}, f, indent=1)
        f.write("\n")
    print(n)
    print("%s, %.1f MB, nothing sent" % (os.path.relpath(file, REPO), os.path.getsize(file) / 1e6))


if __name__ == "__main__":
    if len(sys.argv) < 3 or not re.fullmatch(r"[\w.-]+", sys.argv[1]):
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2:])
