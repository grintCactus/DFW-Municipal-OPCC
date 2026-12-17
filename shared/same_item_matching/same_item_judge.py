"""The Same-Item Judge: DeepSeek reads one new line with its candidates and marks every candidate
  S same item   D same item, one text more exact   W same item, one text also names work that comes with it anyway
  K very alike  R related (one side names a step or part that the other does not have)   N not the same.

S, D and W all mean the same item. Such a mark counts only where the Attribute Check (attribute_check.py) agrees.

  prompt()                                 (what is sent before the question, what is sent at its end)
  question(text, unit, item, candidates)   the text the model gets; candidates: [(text, TxDOT item or "")]
  marks(reply, texts)                      {candidate number: "S" | "K" | "R" | "N"}; a candidate without a mark is left out
"""
import functools
import hashlib
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PROMPT, PROMPT_MD5 = "same_item_judge_prompt.txt", "62ca7da19fde3f6e1f359299066cd29d"
END = "---- after the candidates"
LONGEST = 240                    # characters of a text that is not public (a public text is already cut to this)
_MARK = re.compile(r"^\s*(\d+)\s*\|(?:.*\|)?\s*([SDWKRN])\s*$", re.M)
_STOP = set("and or with w the a an of in for to by on all any new existing including include includes incl per as is are complete "
            "place install furnish installation".split())


@functools.cache
def read_prompt(name, md5):
    """A prompt of this folder. A changed one stops the program: every stored answer and every graded test belongs to the old one."""
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        text = f.read().strip()
    if hashlib.md5(text.encode()).hexdigest() != md5:
        raise RuntimeError("%s has changed; the stored answers belong to the old one" % name)
    return text


def prompt():
    before, _, end = read_prompt(PROMPT, PROMPT_MD5).partition(END)
    return before.strip(), end.strip()


def _line(text, unit, item):
    return "%s [units: %s%s]" % (text, unit or "none", "; TxDOT item %s" % item if item else "")


def question(text, unit, item, candidates):
    return "Query: %s\nCandidates:\n%s\n\n%s" % (_line(text, unit, item), "\n".join(
        "%d. %s" % (n, _line(t, unit, i)) for n, (t, i) in enumerate(candidates, 1)), prompt()[1])


def _words(text):
    return {w[:5] for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in _STOP}


def marks(reply, texts):
    """texts: the candidates' texts. The first line of the reply says about the new line what it names besides the item itself, and
    whether that adds to the cost. When it does, a candidate that names none of it is related (R), not the same item."""
    out = {}
    for n, mark in _MARK.findall(reply):
        if 1 <= int(n) <= len(texts):
            out.setdefault(int(n), "S" if mark in "SDW" else mark)
    first = reply.split("\n")[0].split("|")
    if len(first) > 2 and first[-1].strip().lower().startswith("yes"):
        addition = _words(first[-2])
        for n, text in enumerate(texts, 1):
            if addition and out.get(n) == "S" and not addition & _words(text):
                out[n] = "R"
    return out
