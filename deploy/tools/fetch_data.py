"""Gets the data of the page and of its tests from a GitHub release of the project. All of it was made from public documents.

    python deploy/tools/fetch_data.py                 downloads the file that deploy/data_bundle.json names
    python deploy/tools/fetch_data.py --from FILE     takes that file from this computer
    ... --replace                                     writes over files that are already there

  data/clean/                              the bid prices, the library of same items, the vectors, the public page of each letting
  data/test_holdout/                       the locked test set: public projects that no price is made from
  data/llm_labels/deepseek_answers_release/answers.jsonl
                                           what DeepSeek answered about the public lines, for tests/back_test.py (the page
                                           keeps answers for one opening only and reads none of them)

The file has to match the SHA-256 in deploy/data_bundle.json. Without --replace it stops where one of the files is there already: the
tables of the computer on which they were built hold more than these.
"""
import argparse
import hashlib
import json
import os
import ssl
import sys
import tarfile
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WHAT = os.path.join("deploy", "data_bundle.json")
ADDRESS = "https://github.com/grintCactus/DFW-Municipal-OPCC/releases/download/%s/%s"
ANSWERS = "answers.jsonl"                                   # of the file: put where the back-test reads stored answers
STORED = os.path.join("data", "llm_labels", "deepseek_answers_release", ANSWERS)


def download(address, out):
    context = ssl.create_default_context()
    if os.path.exists("/etc/ssl/cert.pem"):                 # a python.org build of macOS brings no certificates of its own
        context.load_verify_locations("/etc/ssl/cert.pem")
    request = urllib.request.Request(address, headers={"User-Agent": "dfw-municipal-opcc-fetch-data/1.0"})
    with urllib.request.urlopen(request, timeout=300, context=context) as r, open(out, "wb") as f:
        while block := r.read(1 << 20):
            f.write(block)


def unpack(file, what, root=ROOT, replace=False):
    """Checks the file and puts its content into the checkout. Returns a sentence for each part."""
    with open(file, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != what["sha256"]:
            sys.exit("STOP: the file is not the one that %s names; nothing was unpacked" % WHAT)
    with tarfile.open(file) as t:
        tables = [m for m in t.getmembers() if m.isfile() and m.name != ANSWERS]
        names = [m.name for m in tables] + [STORED]
        there = [name for name in names if os.path.exists(os.path.join(root, name))]
        if there and not replace:
            sys.exit("STOP: %d of the %d files are there already (%s ...). Nothing was changed; --replace writes over them"
                     % (len(there), len(names), there[0]))
        t.extractall(root, members=tables, filter="data")
        answers = t.extractfile(ANSWERS).read()
    os.makedirs(os.path.dirname(os.path.join(root, STORED)), exist_ok=True)
    with open(os.path.join(root, STORED), "wb") as f:
        f.write(answers)
    return ["%d files" % len(tables), "%d answers of DeepSeek" % answers.count(b"\n")]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="file", metavar="FILE")
    parser.add_argument("--replace", action="store_true")
    a = parser.parse_args()
    with open(os.path.join(ROOT, WHAT), encoding="utf-8") as f:
        what = json.load(f)
    if a.file:
        done = unpack(a.file, what, replace=a.replace)
    else:
        with tempfile.TemporaryDirectory() as folder:
            file = os.path.join(folder, what["file"])
            address = ADDRESS % (what["release"], what["file"])
            print("getting %s (%.0f MB)" % (address, what["bytes"] / 1e6), flush=True)
            try:
                download(address, file)
            except OSError as e:
                sys.exit("STOP: it could not be downloaded: %s" % e)
            done = unpack(file, what, replace=a.replace)
    print("in place: %s; the last of the lettings was bid on %s" % (", ".join(done), what["last_bid_date"]))


if __name__ == "__main__":
    main()
