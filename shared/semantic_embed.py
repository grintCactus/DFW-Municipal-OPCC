"""Local description embeddings for the Candidate Search of Same-Item Matching (same_item_matching/candidate_search.py).

The model is BAAI/bge-small-en-v1.5 (MIT licence) in ONNX form, run on the CPU with onnxruntime. It turns a pay-item
description into 384 numbers; descriptions that mean the same thing get vectors with a high cosine. The model has
never seen a price. Nothing leaves the machine.

Files (local, not versioned):
  models/bge-small-en-v1.5/model.onnx, tokenizer.json    the model and its vocabulary
  data/clean/semantic_desc_index.json                    every desc_norm of the panel and of the list of wordings, sorted
  data/clean/semantic_desc_vectors.npy                   their vectors (float32, L2-normalised); row i = index[i]

The tokenizer here is a plain-Python copy of the model's own (tokenizer.json: BertNormalizer with lower case and
accent stripping, BertPreTokenizer, WordPiece with "##", [CLS] ... [SEP], at most 256 tokens). It was checked token for
token against the reference `tokenizers` library on every description of the panel, so the app needs no package
beyond onnxruntime and numpy.

Without the model or onnxruntime, available() is False: a description that is not in the stored index then finds no
candidates, and the line is the preparer's to price.

data_intake/build_wording_vectors.py makes the index and the vectors.
"""
import json
import os
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(ROOT, "models", "bge-small-en-v1.5")
CLEAN = os.path.join(ROOT, "data", "clean")
INDEX_NAME = "semantic_desc_index.json"
VECTORS_NAME = "semantic_desc_vectors.npy"
MAX_LEN = 256
THREADS = 2
BATCH = 16   # 300 lines: 0.6 s and +89 MB (64: 1.2 s, +425 MB; agent sem2)

_CJK = ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x20000, 0x2A6DF), (0x2A700, 0x2B73F), (0x2B740, 0x2B81F),
        (0x2B820, 0x2CEAF), (0xF900, 0xFAFF), (0x2F800, 0x2FA1F))


def _is_control(c):
    if c in ("\t", "\n", "\r"):
        return False
    return unicodedata.category(c).startswith("C")


def _is_punct(c):
    cp = ord(c)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return unicodedata.category(c).startswith("P")


def _is_cjk(cp):
    return any(a <= cp <= b for a, b in _CJK)


def normalize(text):
    """BertNormalizer(clean_text, handle_chinese_chars, strip_accents=None -> on with lower case, lowercase)."""
    out = []
    for c in text:
        cp = ord(c)
        if cp == 0 or cp == 0xFFFD or _is_control(c):
            continue
        if c in ("\t", "\n", "\r") or c.isspace():
            out.append(" ")
        elif _is_cjk(cp):
            out.extend((" ", c, " "))
        else:
            out.append(c)
    s = unicodedata.normalize("NFD", "".join(out))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.lower()


def pre_tokenize(text):
    """BertPreTokenizer: split on whitespace (dropped) and on punctuation (each its own word)."""
    words = []
    for chunk in text.split():
        cur = []
        for c in chunk:
            if _is_punct(c):
                if cur:
                    words.append("".join(cur))
                    cur = []
                words.append(c)
            else:
                cur.append(c)
        if cur:
            words.append("".join(cur))
    return words


class WordPiece:
    """The model's WordPiece vocabulary and its encode(): [CLS] pieces [SEP], at most MAX_LEN ids."""

    def __init__(self, tokenizer_json):
        with open(tokenizer_json, encoding="utf-8") as f:
            t = json.load(f)
        m = t["model"]
        assert m["type"] == "WordPiece", m["type"]
        self.vocab = m["vocab"]
        self.unk = self.vocab[m["unk_token"]]
        self.prefix = m["continuing_subword_prefix"]
        self.max_chars = m["max_input_chars_per_word"]
        self.cls, self.sep = self.vocab["[CLS]"], self.vocab["[SEP]"]

    def _word(self, w):
        if len(w) > self.max_chars:
            return [self.unk]
        out, start = [], 0
        while start < len(w):
            end, cur = len(w), None
            while start < end:
                sub = w[start:end]
                if start > 0:
                    sub = self.prefix + sub
                cur = self.vocab.get(sub)
                if cur is not None:
                    break
                end -= 1
            if cur is None:
                return [self.unk]
            out.append(cur)
            start = end
        return out

    def encode(self, text, max_len=MAX_LEN):
        ids = []
        for w in pre_tokenize(normalize(text)):
            ids.extend(self._word(w))
        return [self.cls] + ids[:max_len - 2] + [self.sep]


class Embedder:
    """The ONNX model: embed(texts) -> float32 array (n, 384), the [CLS] vector L2-normalised."""

    def __init__(self, model_dir=MODEL_DIR, threads=THREADS):
        import numpy as np
        import onnxruntime as ort
        self.np = np
        self.tok = WordPiece(os.path.join(model_dir, "tokenizer.json"))
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(os.path.join(model_dir, "model.onnx"), sess_options=so,
                                         providers=["CPUExecutionProvider"])
        self.inputs = [i.name for i in self.sess.get_inputs()]

    def embed(self, texts, batch=BATCH):
        np = self.np
        enc = [self.tok.encode(t) for t in texts]
        dim = self.sess.get_outputs()[0].shape[-1]
        E = np.zeros((len(enc), dim), dtype=np.float32)
        order = sorted(range(len(enc)), key=lambda i: len(enc[i]))
        for s in range(0, len(order), batch):
            ids = order[s:s + batch]
            L = max(len(enc[i]) for i in ids)
            x = np.zeros((len(ids), L), dtype=np.int64)
            a = np.zeros((len(ids), L), dtype=np.int64)
            for r, i in enumerate(ids):
                x[r, :len(enc[i])] = enc[i]
                a[r, :len(enc[i])] = 1
            feed = {"input_ids": x, "attention_mask": a}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.zeros_like(x)
            h = self.sess.run(None, feed)[0][:, 0, :]
            E[ids] = h / np.linalg.norm(h, axis=1, keepdims=True)
        return E


_STATE = {}


def available(model_dir=MODEL_DIR):
    """True when the model files and onnxruntime are both present (no loading)."""
    if not (os.path.exists(os.path.join(model_dir, "model.onnx"))
            and os.path.exists(os.path.join(model_dir, "tokenizer.json"))):
        return False
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return True


def embedder(model_dir=MODEL_DIR):
    """The shared Embedder, loaded once; None when the model or onnxruntime is missing."""
    key = os.path.abspath(model_dir)
    if key not in _STATE:
        e = None
        if available(model_dir):
            try:
                e = Embedder(model_dir)
            except Exception:
                e = None
        _STATE[key] = e
    return _STATE[key]


def vectors_for(texts, model_dir=MODEL_DIR):
    """{text: vector} for texts not seen before in this process (memoised); {} without the model."""
    memo = _STATE.setdefault(("memo", os.path.abspath(model_dir)), {})
    todo = sorted({t for t in texts if t and t not in memo})
    if todo:
        e = embedder(model_dir)
        if e is None:
            return {}
        for t, v in zip(todo, e.embed(todo)):
            memo[t] = v
    return {t: memo[t] for t in texts if t in memo}
