"""Puts together what goes to the server: deploy/dfw_package/, the folder from which Docker builds the page.

    .venv/bin/python deploy/tools/build_package.py [COMMIT]     the last commit when none is given

  web/, shared/          as they stand in that commit, so nothing that is only on this computer
  Dockerfile and so on   deploy/package/, from the same commit
  data/clean/            what the page reads, and of that only what is public:
      master_panel.csv        the rows of the public city bid tabulations, with the columns that the page reads
      project_metadata.csv    the rows about their files
      same_item_*             the library of same items; a wording in it that is not public stops the build
      semantic_desc_*         the vectors of the public wordings
      source_links.json       the public page of each letting
  models/                the small text model (its SHA-256 is checked)
  known_answer/          a public schedule, what DeepSeek answered about it (the answers stored beside it in tests/fixtures/),
                         and the P50, P70 and P80 that have to come out
  MANIFEST.json          the commit, the rows of each table and the MD5 of every file

The private test set and the locked public test set never go in. A public text that holds one of the private patterns of this
computer (scan_public.py) gets a neutral word in its place, the same one in every file. A person, a telephone number or an e-mail
address that a tabulation prints with a bidder's name is cut off. At the end the whole folder is scanned: a hit stops the build, and
the package before it stays. Nothing that was found is printed, only counts.

Then: deploy/tools/check_package.py, and deploy/upload.sh.
"""
import collections
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time

import numpy as np

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(TOOLS))
sys.path[:0] = [TOOLS, os.path.join(REPO, "web"), os.path.join(REPO, "shared")]
import city_bids  # noqa: E402
import fetch_model  # noqa: E402
import lettings  # noqa: E402
import scan_public  # noqa: E402
import semantic_embed  # noqa: E402
from same_item_matching.support import library  # noqa: E402

PACKAGE = os.path.join(REPO, "deploy", "dfw_package")
CLEAN = os.path.join(REPO, "data", "clean")
SCHEDULE = os.path.join(REPO, "tests", "fixtures", "takeoff_public_creek_bank.csv")
ANSWERS = os.path.splitext(SCHEDULE)[0] + ".answers.jsonl"      # what DeepSeek answered about it (tests/integration_check.py)
COLUMNS = tuple(dict.fromkeys(city_bids.COLUMNS + lettings.COLS))       # of the bid prices: what the page reads
NUMBERS = ("bid_date", "year", "quantity", "unit_price")       # never rewritten; a pattern in one of them stops the build
CONTACT = re.compile(r"\bcontact\b|[\w.+-]+@(?=[\w-]+\.)|(?<![\d.$,-])\(?\d{3}\)?[-. ]{1,2}\d{3}[-. ]\d{4}(?![\d-])", re.I)


class Neutral:
    """text -> the text with a neutral word in the place of every private pattern, the same word each time."""
    WORDS = ("redacted", "withheld", "omitted", "removed", "elided", "masked")

    def __init__(self):
        self.words, self.changed = {}, 0

    def __call__(self, text):
        if not scan_public.ANY.search(text):
            return text
        out, last = [], 0
        for kind, start, end in sorted((x for x in scan_public.find(text) if x[0] in scan_public.GATES),
                                       key=lambda x: (x[1], -x[2])):
            if start >= last:
                found = text[start:end]
                out += [text[last:start], "Design Engineer" if kind == "employer" else re.sub("[A-Za-z]+", self._word, found)]
                last = end
        self.changed += 1
        return "".join(out) + text[last:]

    def _word(self, match):
        word, n = match.group(), len(self.words)
        new = self.words.setdefault(word.lower(), self.WORDS[n % len(self.WORDS)] + "x" * (n // len(self.WORDS)))
        return new.upper() if word.isupper() else new.capitalize() if word[0].isupper() else new


def git(*words):
    return subprocess.run(["git", "-C", REPO, *words], check=True, capture_output=True).stdout


def programs(commit, out):
    """web/, shared/ and the files of deploy/package/ as they stand in the commit."""
    for tree in ((commit, "web", "shared"), (commit + ":deploy/package",)):
        with tarfile.open(fileobj=io.BytesIO(git("archive", *tree))) as t:
            t.extractall(out, filter="data")


def bidders(panel):
    """{a bidder's name with a contact in it: the company's name alone}, over the public rows. The company's name is the longest beginning
    that a name without a contact has too. Of an e-mail address alone its domain stays."""
    word = re.compile(r"[\w&]+\.?")
    words = lambda name: tuple(w.rstrip(".").lower() for w in word.findall(name))
    known, contacts, seen = set(), {}, set()
    csv.field_size_limit(10 ** 8)
    with open(panel, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["source_set"] in ("external", "public_test"):
                seen.add((row["project_key"], row["bidder_norm"] or row["bidder"]))
                for name in {row["bidder"], row["bidder_norm"]} - known - contacts.keys():
                    if found := CONTACT.search(name):
                        contacts[name] = found.start()
                    else:
                        known.add(name)
    starts = {words(name)[:n] for name in known for n in range(1, len(words(name)) + 1)}
    for name, start in contacts.items():
        ends = [w.end() for w in word.finditer(name[:start]) if words(name[:w.end()]) in starts]
        contacts[name] = name[:ends[-1]] if ends else CONTACT.sub("", name).strip()
    if len({(project, contacts.get(name, name)) for project, name in seen}) < len(seen):
        sys.exit("STOP: without the contacts two bidders of one letting have the same name")
    return contacts


def bids(panel, out, neutral):
    """Writes the rows of public city bid tabulations. Returns (their files, the wordings of every public row: the library of same
    items also holds TxDOT's, the number of rows written)."""
    files, private, public, n, names = set(), set(), set(), 0, bidders(panel)
    with open(panel, encoding="utf-8-sig", newline="") as f, open(out, "w", encoding="utf-8", newline="") as g:
        rows, write = csv.reader(f), csv.writer(g, lineterminator="\n")
        head = next(rows)
        at = {name: head.index(name) for name in COLUMNS}
        write.writerow(at)
        for row in rows:
            file = row[at["project_key"]].split("::")[0]
            if row[at["source_set"]] != "external":
                private.add(file)
                continue
            public.add(row[at["desc_norm"]].strip())
            if row[at["source"]] == "city_bidtab":
                files.add(file)
                write.writerow([row[i] if name in NUMBERS else neutral(names.get(row[i], row[i])) for name, i in at.items()])
                n += 1
    if files & private:
        sys.exit("STOP: %d files stand in public and in private rows" % len(files & private))
    shutil.copystat(panel, out)                    # the page shows the file's time as the day the data were built
    return files, public, n


def facts(source, out, files, neutral):
    """The rows of project_metadata.csv about these files."""
    with open(source, encoding="utf-8-sig", newline="") as f, open(out, "w", encoding="utf-8", newline="") as g:
        rows = csv.DictReader(f)
        write = csv.DictWriter(g, rows.fieldnames, lineterminator="\n")
        write.writeheader()
        kept = [r for r in rows if r["src_file"] in files]
        write.writerows({k: neutral(v or "") for k, v in r.items()} for r in kept)
    return len(kept)


def same_items(folder, out, public, neutral):
    """The library of same items. Every wording in it has to be one of a public row."""
    counts = {}
    for name in (library.WORDINGS, library.LINKS, library.WORD_COUNTS):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            text = f.read()
        if name == library.WORDINGS:
            strange = {json.loads(line)["key"].strip() for line in text.splitlines()} - public
            if strange:
                sys.exit("STOP: %d wordings of the library are in no public row" % len(strange))
        with open(os.path.join(out, name), "w", encoding="utf-8") as g:
            g.write(neutral(text))
        counts[name] = len(text.splitlines())
    return counts


def vectors(folder, out, public, neutral):
    """The stored vectors of the public wordings: the files on this computer also hold those of the private test set."""
    with open(os.path.join(folder, semantic_embed.INDEX_NAME), encoding="utf-8") as f:
        wordings = json.load(f)
    rows = [i for i, wording in enumerate(wordings) if wording in public]
    with open(os.path.join(out, semantic_embed.INDEX_NAME), "w", encoding="utf-8") as g:
        json.dump([neutral(wordings[i]) for i in rows], g)
    np.save(os.path.join(out, semantic_embed.VECTORS_NAME),
            np.load(os.path.join(folder, semantic_embed.VECTORS_NAME), mmap_mode="r")[rows])
    return len(rows)


def links(out, files, neutral):
    """The public page of each letting, from the lists of what was fetched. One whose address holds a private pattern is left out."""
    names = files | {"#base:%s/%s" % (f.split("/")[1], f.rsplit("/", 1)[-1]) for f in files if f.count("/") >= 2}
    kept = {neutral(name): link for name, link in sorted(lettings.load_manifest_links().items())
            if name in names and neutral(link["url"]) == link["url"]}
    with open(out, "w", encoding="utf-8") as g:
        json.dump({"version": 1, "links": kept}, g, indent=0)
    return len(kept)


def text_model(out):
    bad = fetch_model.problems()
    if bad:
        sys.exit("STOP: the text model is not complete (%s): run deploy/tools/fetch_model.py"
                 % ", ".join("%s %s" % x for x in bad))
    os.makedirs(out)
    for name in fetch_model.FILES:
        shutil.copyfile(os.path.join(fetch_model.model_dir(), name), os.path.join(out, name))
    with open(os.path.join(out, "SOURCE.txt"), "w", encoding="utf-8") as g:
        g.write(fetch_model.SOURCE_TXT)


def md5s(folder):
    """{file: MD5} of everything in the folder but its manifest."""
    out = {}
    for path, _, names in os.walk(folder):
        for name in names:
            file = os.path.join(path, name)
            with open(file, "rb") as f:
                out[os.path.relpath(file, folder)] = hashlib.file_digest(f, "md5").hexdigest()
    out.pop("MANIFEST.json", None)
    return dict(sorted(out.items()))


def main(commit="HEAD"):
    started, neutral, new = time.time(), Neutral(), PACKAGE + ".new"
    commit = git("rev-parse", "--short=12", commit).decode().strip()
    changed = git("diff", "--name-only", commit, "--", "web", "shared", "deploy/package").decode().splitlines()
    if changed:
        print("NOTE: %d files are not as in commit %s here; the package has those of the commit" % (len(changed), commit))
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    programs(commit, new)
    data = os.path.join(new, "data", "clean")
    os.makedirs(data)
    rows = collections.OrderedDict()
    files, public, rows["master_panel.csv"] = bids(city_bids.PANEL, os.path.join(data, "master_panel.csv"), neutral)
    rows["project_metadata.csv"] = facts(os.path.join(CLEAN, "project_metadata.csv"),
                                         os.path.join(data, "project_metadata.csv"), files, neutral)
    rows.update(same_items(library.FOLDER, data, public, neutral))
    rows[semantic_embed.INDEX_NAME] = vectors(CLEAN, data, public, neutral)
    rows["source_links.json"] = links(os.path.join(data, "source_links.json"), files, neutral)
    text_model(os.path.join(new, "models", fetch_model.NAME))
    shutil.copyfile(SCHEDULE, os.path.join(new, "known_answer", "schedule.csv"))
    known = subprocess.run([sys.executable, "-B", os.path.join("known_answer", "check.py"), "write", ANSWERS], cwd=new,
                           env=dict(os.environ, DEEPSEEK_API_KEY=""), capture_output=True, text=True)
    if known.returncode:
        sys.exit("STOP: the known answer: %s" % known.stderr.strip()[-400:])
    known = json.loads(known.stdout)
    for path, folders, names in os.walk(new):      # whoever runs the container can read everything
        for name in folders + names:
            os.chmod(os.path.join(path, name), 0o755 if name in folders else 0o644)
    with open(os.path.join(new, "MANIFEST.json"), "w", encoding="utf-8") as g:
        json.dump({"commit": commit, "built": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "files of lettings": len(files), "rows": rows,
                   "md5": md5s(new)}, g, indent=1)
    scan = scan_public.scan([new])
    if not scan["clean"]:
        sys.exit("STOP: the scan finds private patterns (%s) in %s; the package before stays as it was" % (
            {k: n for k, n in scan["hits"].items() if k != "email"},
            ", ".join(sorted({f for k, v in scan["files_with_hits"].items() if k != "email" for f in v}))))
    shutil.rmtree(PACKAGE, ignore_errors=True)
    os.rename(new, PACKAGE)
    for name, n in rows.items():
        print("%-30s %8d" % (name, n))
    print("known answer: P50 %s, P70 %s, P80 %s, %d of %d lines" % (
        *("{:,.2f}".format(known[k]) for k in ("P50", "P70", "P80")), known["lines with a price or an amount"], known["lines"]))
    print("package of commit %s: %d files, %.0f MB, scan CLEAN, %d texts with a neutral word; %.0f s" % (
        commit, scan["files"], scan["bytes"] / 1e6, neutral.changed, time.time() - started))


if __name__ == "__main__":
    main(*sys.argv[1:2])
