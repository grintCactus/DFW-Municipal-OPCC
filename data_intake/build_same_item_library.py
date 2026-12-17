"""Build the library of Same-Item Matching (shared/same_item_matching/support/library.py) in data/clean. Public bid items only.

  .venv/bin/python -B data_intake/build_same_item_library.py            write the three files
  .venv/bin/python -B data_intake/build_same_item_library.py --read     first let the local language model read the city wordings whose
                                                                attributes are missing (about 1 second each)
  .venv/bin/python -B data_intake/build_same_item_library.py --recount-words
                                                                also count the words of the uniform writing anew (see below)

Reads  data/llm_labels/inputs.jsonl       every public wording with its printed text and TxDOT item (data_intake/llm_labels.py export)
       data/same_item/labels.jsonl        key, act, item, size: written once for every public wording (2026-12-11)
       data/same_item/attributes.jsonl    key, prompt, reply: the local model's reading; --read adds to it (data_intake/local_llm.py)
       data/same_item/links.jsonl         a, b, unit: pairs that a review found to be the same item
       data/same_item/word_counts.json    word counts of the city descriptions
Writes data/clean/same_item_wordings.jsonl, same_item_links.jsonl, same_item_word_counts.json

Run it after every data rebuild: a wording that came in with new lettings has no label and no attributes yet. Its label is then
taken from the labelled wording nearest in meaning, without the size; its attributes are read with --read (until then it is
never a reference, because the Attribute Check agrees only with what has been read). New counts (--recount-words) change how words
are repaired, and with it every comparison of words, so they need a new check against known lines first.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import city_bids                                                                           # noqa: E402
import local_llm                                                                           # noqa: E402
from same_item_matching import attribute_check, candidate_search                           # noqa: E402
from same_item_matching.support import library, meaning, uniform_writing                   # noqa: E402
from same_item_matching.support.ignore_rule import ignored                                 # noqa: E402

SOURCE = os.path.join(ROOT, "data", "same_item")
INPUTS = os.path.join(ROOT, "data", "llm_labels", "inputs.jsonl")
TOGETHER, LONGEST = 12, 220                   # wordings that the local model reads together, tokens of a reply


def rows(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write(name, lines):
    path = os.path.join(library.FOLDER, name)
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)
    os.replace(path + ".new", path)
    print("%s: %d rows" % (name, len(lines)))


def city_wordings(texts):
    """{(wording, unit)} of the public city bids that Same-Item Matching may use."""
    quotes, _, _ = city_bids.read()
    return {k for k in {(q.wording, q.unit) for q in quotes if q.wording and q.unit} if not ignored(texts.get(k[0], k[0]), k[1])}


def read_attributes(wordings, inputs, have):
    """inputs: {wording: (printed text, TxDOT item)}. have: {wording: reply}; what is read is added and written down. The model
    runs in a process of its own, because it has an environment of its own."""
    missing = [w for w in sorted(wordings) if w not in have]
    print("city wordings without read attributes: %d" % len(missing), flush=True)
    if not missing:
        return
    if not local_llm.installed():
        sys.exit("the local language model is not on this computer")
    with open(os.path.join(SOURCE, "attributes.jsonl"), "a", encoding="utf-8") as f, \
            subprocess.Popen([local_llm.PYTHON, "-B", local_llm.__file__, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True, encoding="utf-8") as model:
        def hear(what, n):
            answer = json.loads(model.stdout.readline() or "{}")
            if what not in answer or n and len(answer[what]) != n:
                sys.exit("the local language model stopped: %s" % answer.get("error", "no answer"))
            return answer[what]
        hear("ready", 0)
        for i in range(0, len(missing), TOGETHER):
            group = missing[i:i + TOGETHER]
            model.stdin.write(json.dumps({"system": attribute_check.prompt(), "max_tokens": LONGEST,
                                          "users": [attribute_check.question(*inputs.get(w, (w, ""))) for w in group]}) + "\n")
            model.stdin.flush()
            for w, reply in zip(group, hear("replies", len(group))):
                f.write(json.dumps({"key": w, "prompt": attribute_check.PROMPT_MD5, "reply": reply}, ensure_ascii=False) + "\n")
                have[w] = reply
            f.flush()
            print("  %d of %d" % (i + len(group), len(missing)), flush=True)


def main(args):
    if set(args) - {"--read", "--recount-words"}:
        sys.exit(__doc__)
    inputs = {r["key"]: (r["text"], r["spec"][0][0] if r.get("spec") else "") for r in rows(INPUTS)}
    texts = {k: t for k, (t, _) in inputs.items()}
    labels = {r["key"]: candidate_search.make_label(r["act"], r["item"], r["size"])
              for r in rows(os.path.join(SOURCE, "labels.jsonl"))}
    replies = {r["key"]: r["reply"] for r in rows(os.path.join(SOURCE, "attributes.jsonl"))
               if r["prompt"] == attribute_check.PROMPT_MD5}
    city = {w for w, _ in city_wordings(texts)}
    if "--read" in args:
        read_attributes(city, inputs, replies)
    vectors, derived = meaning.stored(), 0
    if vectors is None:
        sys.exit("the vectors of the wordings are missing: run data_intake/build_wording_vectors.py first")
    out = []
    for k in sorted(set(texts) | city):
        label = labels.get(k)
        row = {"key": k, "text": texts.get(k, k), "item": inputs.get(k, ("", ""))[1]}
        if label is None:
            near = vectors.nearest(k, lambda w: w in labels, 2000)
            label, derived = (*labels[near][:2], "") if near else candidate_search.NO_LABEL, derived + 1
            row["label_from"] = near or ""
        out.append({**row, "label": list(label), "attributes": attribute_check.parse(replies[k]) if k in replies else None})
    write(library.WORDINGS, out)
    write(library.LINKS, rows(os.path.join(SOURCE, "links.jsonl")))
    if "--recount-words" in args:
        counts = uniform_writing.count_words(texts.get(w, w) for w in sorted(city))
        with open(os.path.join(SOURCE, "word_counts.json"), "w", encoding="utf-8") as f:
            json.dump(counts, f, ensure_ascii=False)
    with open(os.path.join(SOURCE, "word_counts.json"), encoding="utf-8") as f:
        counts = json.load(f)
    path = os.path.join(library.FOLDER, library.WORD_COUNTS)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(counts, f, ensure_ascii=False)
    os.replace(path + ".new", path)
    print("%s: %d counts" % (library.WORD_COUNTS, len(counts)))
    print("city wordings %d, of them without read attributes %d; labels taken from the nearest wording %d"
          % (len(city), sum(w not in replies for w in city), derived))


if __name__ == "__main__":
    main(sys.argv[1:])
