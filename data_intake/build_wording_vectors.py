"""The vectors of all wordings, for the Candidate Search of Same-Item Matching: data/clean/semantic_desc_index.json and
semantic_desc_vectors.npy.

Every desc_norm of data/clean/master_panel.csv and of the list of wordings (data/llm_labels/inputs.jsonl, llm_labels.py export) goes
through the small local text model (shared/semantic_embed.py). Nothing leaves the machine.

usage (the first is a step of data_intake/rebuild_all.sh):
  python -B data_intake/build_wording_vectors.py          embed every wording again
  python -B data_intake/build_wording_vectors.py check    embed a sample of the index and compare with the stored vectors
"""
import csv
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORDINGS = os.path.join(ROOT, "data", "llm_labels", "inputs.jsonl")
sys.path.insert(0, os.path.join(ROOT, "shared"))
from semantic_embed import CLEAN, Embedder, INDEX_NAME, MODEL_DIR, VECTORS_NAME  # noqa: E402


def panel_descriptions(clean=CLEAN):
    """Every unique stripped desc_norm of master_panel.csv, sorted (as the forward pass interns it)."""
    csv.field_size_limit(10 ** 8)
    seen = set()
    with open(os.path.join(clean, "master_panel.csv"), encoding="utf-8-sig", newline="") as f:
        rd = csv.reader(f)
        h = next(rd)
        i_d = h.index("desc_norm")
        for row in rd:
            seen.add((row[i_d] or "").strip())
    seen.discard("")
    return sorted(seen)


def listed_descriptions(path=WORDINGS):
    """The desc_norm of the list of wordings, which also holds some that are not in the panel; empty without the list."""
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {json.loads(line)["key"].strip() for line in f} - {""}


def build(clean=CLEAN, model_dir=MODEL_DIR, threads=8):
    t0 = time.time()
    descs = sorted(listed_descriptions().union(panel_descriptions(clean)))
    e = Embedder(model_dir, threads)
    E = e.embed(descs, batch=128)
    with open(os.path.join(clean, INDEX_NAME), "w", encoding="utf-8") as f:
        json.dump(descs, f)
    np.save(os.path.join(clean, VECTORS_NAME), E)
    print("embedded %d descriptions in %.1fs -> %s, %s" % (len(descs), time.time() - t0, INDEX_NAME, VECTORS_NAME))


def check(clean=CLEAN, model_dir=MODEL_DIR, n=2000):
    with open(os.path.join(clean, INDEX_NAME), encoding="utf-8") as f:
        descs = json.load(f)
    E = np.load(os.path.join(clean, VECTORS_NAME))
    step = max(1, len(descs) // n)
    sample = descs[::step][:n]
    t0 = time.time()
    V = Embedder(model_dir).embed(sample)
    rows = [descs.index(d) for d in sample] if len(descs) < 50 else None
    idx = {d: i for i, d in enumerate(descs)} if rows is None else None
    err = max(float(np.abs(V[k] - E[idx[d] if idx else rows[k]]).max()) for k, d in enumerate(sample))
    print("%d descriptions re-embedded in %.1fs; max |diff| vs stored vectors %.2e" % (len(sample), time.time() - t0,
                                                                                      err))
    return err


if __name__ == "__main__":
    {(): build, ("check",): check}[tuple(sys.argv[1:])]()
