"""Get the semantic same-item tier's text model into models/, so a fresh
checkout prices like the owner's working copy and the public site.

    python deploy/tools/fetch_model.py            # download what is missing
    python deploy/tools/fetch_model.py --check    # verify models/ only

The model is BAAI/bge-small-en-v1.5 (MIT licence) in ONNX form, from the
Hugging Face hub at one fixed revision. shared/semantic_embed.py needs two of
its files: onnx/model.onnx (133 MB) and tokenizer.json. Each is checked
against the SHA-256 recorded here; a file that does not match is not kept.
Without the model the server still runs: the semantic tier then prices only
descriptions already in the bundle's index (shared/semantic_embed.available()).

deploy/tools/build_package.py copies the same files into the package (and
checks them against these digests) with SOURCE.txt below.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import ssl
import sys
import urllib.request

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(TOOLS))
NAME = "bge-small-en-v1.5"
HUB_REPO = "BAAI/bge-small-en-v1.5"
REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
#: local file name -> (path in the hub repository, size, SHA-256)
FILES = {
    "model.onnx": ("onnx/model.onnx", 133093490,
                   "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35"),
    "tokenizer.json": ("tokenizer.json", 711396,
                       "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"),
}
SOURCE_TXT = (
    "BAAI/bge-small-en-v1.5, MIT licence (https://huggingface.co/BAAI/bge-small-en-v1.5).\n"
    "onnx/model.onnx and tokenizer.json from the Hugging Face hub, revision\n"
    "%s.\n"
    "Used by shared/semantic_embed.py (the semantic same-item tier): it turns a pay-item\n"
    "description into a vector; it has never seen a price.\n"
    "SHA-256:\n%s" % (REVISION, "".join("  %s  %s\n" % (v[2], k) for k, v in sorted(FILES.items()))))


def model_dir(root=REPO):
    return os.path.join(root, "models", NAME)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def problems(root=REPO):
    """[(file, what is wrong)] for models/<NAME>; [] when both files match."""
    out = []
    for f, (_, size, digest) in sorted(FILES.items()):
        p = os.path.join(model_dir(root), f)
        if not os.path.exists(p):
            out.append((f, "missing"))
        elif os.path.getsize(p) != size or sha256(p) != digest:
            out.append((f, "differs from the pinned file"))
    return out


def fetch(root=REPO):
    d = model_dir(root)
    os.makedirs(d, exist_ok=True)
    ctx = ssl.create_default_context()
    for f, (path, size, digest) in sorted(FILES.items()):
        dst = os.path.join(d, f)
        if os.path.exists(dst) and sha256(dst) == digest:
            print("%-16s present" % f)
            continue
        url = "https://huggingface.co/%s/resolve/%s/%s" % (HUB_REPO, REVISION, path)
        req = urllib.request.Request(url, headers={"User-Agent": "opcc-estimator-fetch-model/1.0"})
        part = dst + ".part"
        with urllib.request.urlopen(req, timeout=300, context=ctx) as r, open(part, "wb") as fh:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                fh.write(b)
        got = sha256(part)
        if os.path.getsize(part) != size or got != digest:
            os.remove(part)
            print("STOP: %s does not match the pinned SHA-256 (got %s...)" % (f, got[:12]))
            return 1
        os.replace(part, dst)
        print("%-16s %.1f MB, SHA-256 checked" % (f, size / 1e6))
    with open(os.path.join(d, "SOURCE.txt"), "w", encoding="utf-8") as fh:
        fh.write(SOURCE_TXT)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=REPO, help="checkout that gets models/ (default: this one)")
    ap.add_argument("--check", action="store_true", help="only verify models/")
    a = ap.parse_args(argv)
    if a.check:
        bad = problems(a.root)
        for f, what in bad:
            print("%s: %s" % (f, what))
        print("models/%s: %s" % (NAME, "OK" if not bad else "%d problem(s)" % len(bad)))
        return 1 if bad else 0
    return fetch(a.root)


if __name__ == "__main__":
    sys.exit(main())
