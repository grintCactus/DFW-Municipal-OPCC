"""Uniform writing of a pay-item description, by code (no model, nothing about any one item).

  write(text) -> {"text": the description in uniform writing, with ( ) and , kept as clause marks,
                  "plain": the same without them, "codes": [...], "band": quantity band or "", "dropped": [...]}

Steps, in order:
  1. PDF glyph codes are repaired ((cid:415) ti, (cid:425) tt, (cid:332) ft); run-together words are split where the
     source changes case (ConcreteManhole); a number glued to a unit word is split (24IN, 3600psi).
  2. A double quote (or two single quotes) after a number means inches, a single quote after a number means feet;
     any other quote is dropped (Type "D" -> type d).
  3. Sizes and numbers get one form: 12" / 12-inch / 12 in. -> 12 in; 4'x4' -> 4 ft x 4 ft; 4,000 psi -> 4000 psi;
     1-1/2" -> 1 1/2 in; s.y. -> sy.
  4. Codes go to their own field: a leading item number (3341.2002), spec references (Spec No. 162-6002, item 247,
     section 02240), six-digit section numbers (321823). Quantity bands (0-20 sy, 51 to 250 sy, over 250 sy) go to
     their own field. Stations (sta 13+22) and blank lines (____) are dropped.
  5. General abbreviations are written out (w/ with, & and, F&I furnish and install, R&R remove and replace,
     C&G curb and gutter, rem remove, conc concrete, pvmt pavement, ...). TxDOT's own ones are in uniform_spelling.py.
  6. Boilerplate phrases are removed (complete in place, as per details and specifications, ...).
  7. Word repair from the word counts of the public city descriptions (same_item_word_counts.json): a rare long
     word is split into two or three common words (concretepaving -> concrete paving); a rare word one edit away from
     exactly one common word is corrected (inelt -> inlet); a common compound written as two words is joined
     (rip rap -> riprap, flex base -> flexbase); plurals become singular when the singular is a known word.
"""
import collections
import json
import os
import re

CID = {"(cid:415)": "ti", "(cid:425)": "tt", "(cid:332)": "ft"}
QUOTES = {"“": '"', "”": '"', "″": '"', "„": '"', "‘": "'", "’": "'", "′": "'",
          "´": "'", "`": "'", "×": " x ", "–": "-", "—": "-", "ø": " dia ", "Ø": " dia "}

# step 5: generic abbreviations (applied to lower-case text with punctuation still present)
ABBR = [
    (r"\bw/o\b", " without "), (r"\bw/\s*", " with "), (r"\bw\.\s", " with "),
    (r"\bf\s*&\s*i\b", " furnish and install "), (r"\br\s*&\s*r\b", " remove and replace "),
    (r"\bc\s*&\s*g\b", " curb and gutter "), (r"\bc/g\b", " curb and gutter "), (r"\bs/w\b", " sidewalk "),
    (r"\band\s*/\s*or\b", " or "), (r"&", " and "), (r"\bf\s+and\s+i\b", " furnish and install "),
    (r"\br\s+and\s+r\b", " remove and replace "), (r"\bc\s+and\s+g\b", " curb and gutter "),
    (r"\bincl\b\.?", " including "), (r"\bincl\.", " including "),
    (r"\brem\b\.?", " remove "), (r"\bremov\b", " remove "), (r"\brepl\b\.?", " replace "),
    (r"\breinf\b\.?", " reinforced "), (r"\brein\b\.?", " reinforced "), (r"\bconc\b\.?", " concrete "),
    (r"\basph\b\.?", " asphalt "), (r"\b(?:pvmt|pvmnt|pavt|pvm't|pvmt's)\b\.?", " pavement "),
    (r"\b(?:exist|exst|exstg|exis|exist's)\b\.?", " existing "), (r"\b(?:instl|inst)\b\.?", " install "),
    (r"\b(?:furn|fur)\b\.?", " furnish "), (r"\bresil\b\.?", " resilient "), (r"\b(?:const|constr)\b\.?", " construct "), (r"\btemp\b\.?", " temporary "),
    (r"\b(?:stab|stabil)\b\.?", " stabilized "), (r"\bdisp\b\.?", " dispose "), (r"\bexcav\b\.?", " excavation "),
    (r"\bbkfl\b", " backfill "), (r"\bsdwlk\b", " sidewalk "), (r"\b(?:mh|manh)\b\.?", " manhole "),
    (r"\bped\b\.?", " pedestrian "), (r"\belec\b\.?", " electrical "), (r"\bmaint\b\.?", " maintenance "),
    (r"\bapprox\b\.?", " approximately "), (r"\bex\b\.?", " existing "), (r"\bc[\s\-.]?i[\s\-.]?p\b", " cast in place "), (r"\bstd\b\.?", " standard "), (r"\bmtl\b", " metal "),
    (r"\bagg\b\.?", " aggregate "), (r"\bcem\b\.?", " cement "), (r"\bdrnge\b", " drainage "),
    (r"\bfdn\b", " foundation "), (r"\bassy\b\.?", " assembly "), (r"\bconn\b\.?", " connection "),
    (r"\bthk\b\.?", " thick "), (r"\bthickness\b", " thick "), (r"\bea\.", " ea "), (r"\bno\.\s*(?=\d)", " no "),
]

# step 6: boilerplate, longest first (matched on the cleaned token string, whole words)
BOILER = sorted([
    "complete and in place", "complete in place", "in place complete", "complete in place per unit", "per unit",
    "furnish all labor materials and equipment", "furnish all labor and materials", "all labor materials and equipment",
    "all labor and materials", "labor materials and equipment", "labor and materials", "all material and labor",
    "including all incidentals", "and all incidentals", "and incidentals", "all incidentals", "incidentals",
    "including all appurtenances", "and all appurtenances", "and appurtenances", "all appurtenances", "appurtenances",
    "as per details and specifications", "per details and specifications", "as per plans and specifications",
    "per plans and specifications", "plans and specifications", "as per plans", "per plans", "per the plans",
    "as shown on the plans", "as shown on plans", "as shown in the plans", "as shown in plans", "as shown",
    "as per details", "per details", "per detail", "as per specifications", "per specifications", "per specs",
    "per spec", "as specified herein", "specified herein", "as specified", "as directed by the engineer",
    "as directed by engineer", "as directed", "in accordance with the plans and specifications",
    "in accordance with the specifications", "in accordance with the plans", "in accordance with",
    "per city standard details", "per city standard detail", "per city standards", "per city standard",
    "per city specifications", "per city specs", "city standard details", "city standard detail",
    "standard details", "standard detail", "per standard details", "per standard detail",
    "work fully performed as per", "work fully performed", "fully performed", "for the sum of",
    "dollars and cents per", "dollars and cents", "the contractor shall", "contractor shall",
    "all types", "all depths", "all sizes", "all required", "as required", "if required", "where required",
    "all types and sizes", "all sizes and types", "in conjunction with", "as necessary", "where necessary", "if necessary", "complete", "in place per", "the work", "compl", "complet",
], key=lambda b: (-len(b), b))

PUNCT = {"(", ")", ","}
ROUTINE_UNITS = {"sy", "lf", "cy", "sf", "ea", "each", "ls", "per", "ton", "tons", "unit", "lump", "sum", "vf"}


def _glue_split(s):
    """Run-together words where the source changes case: ConcreteManhole, andAbandon (left part of 2+ lower case
    letters, right part capitalised and 3+ letters); TxDOT, McKinney, DeSoto keep (one lower-case letter)."""
    return re.sub(r"(?<=[a-z]{2})(?=[A-Z][a-z]{2})", " ", s)


def _sizes(s):
    s = re.sub(r">=|\u2265", " greater than or equal to ", s)
    s = re.sub(r"<=|\u2264", " less than or equal to ", s)
    s = s.replace(">", " greater than ").replace("<", " less than ")
    s = re.sub(r'\b(type|class|grade|ty|cl|style|model|mix)\s*"\s*([a-z0-9][a-z0-9\-]*)\s*"', r" \1 \2 ", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*'\s*-?\s*(\d+(?:\.\d+)?)\s*\"", r" \1 ft \2 in ", s)       # 5'-6"
    s = re.sub(r"(\d+)\s*-\s*(\d+/\d+)(?=\s*(?:\"|in\b|inch))", r"\1 \2", s)                   # 1-1/2" -> 1 1/2"
    s = re.sub(r"((?:\d+\s+)?\d+/\d+|\d+(?:\.\d+)?)\s*\"", r" \1 in ", s)                      # 12" 3/4" 1 1/2"
    s = re.sub(r"(\d+(?:\.\d+)?)\s*'", r" \1 ft ", s)                                         # 4'
    s = s.replace('"', " ").replace("'", "")
    s = re.sub(r"(\d)\s*#\s*(?=/|per\b)", r"\1 lb ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:inches|inch|in\.|lnch|lnches)(?![a-z])", r"\1 in ", s)
    s = re.sub(r"(\d)\s*-?\s*in(?![a-z])", r"\1 in ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:feet|foot|ft\.?)(?![a-z])", r"\1 ft ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:p\.\s?s\.\s?i\.?|psi)(?![a-z])", r"\1 psi ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:gallons?|gal\.?)(?![a-z])", r"\1 gal ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:mm)(?![a-z])", r"\1 mm ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:mils?)(?![a-z])", r"\1 mil ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:lbs?\.?|pounds?)(?![a-z])", r"\1 lb ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:amps?)(?![a-z])", r"\1 amp ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:ga\.?|gauge|gage)(?![a-z])", r"\1 ga ", s)
    s = re.sub(r"(\d)\s*-?\s*(?:cal\.?|caliper)(?![a-z])", r"\1 cal ", s)
    s = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", s)
    s = re.sub(r"\b(?:diameter|diam\.?|dia\.)", " dia ", s)
    s = re.sub(r"(\d(?:\s*(?:in|ft))?)\s*x\s*(?=\d)", r"\1 x ", s)                             # 4ftx4ft 4x4
    s = re.sub(r"#\s*(?=\d)", " no ", s)
    s = re.sub(r"(\d (?:in|ft))\s*-\s*(?=\d)", r"\1 to ", s)
    s = re.sub(r"\bs\.\s?y\.?(?![a-z])|\bsq\.?\s*yds?\.?(?![a-z])|\bsquare\s+yards?\b", " sy ", s)
    s = re.sub(r"\bl\.\s?f\.?(?![a-z])|\blin\.?\s*ft\.?(?![a-z])|\blinear\s+(?:feet|foot|ft)\b", " lf ", s)
    s = re.sub(r"\bc\.\s?y\.?(?![a-z])|\bcu\.?\s*yds?\.?(?![a-z])|\bcubic\s+yards?\b", " cy ", s)
    s = re.sub(r"\bs\.\s?f\.?(?![a-z])|\bsq\.?\s*ft\.?(?![a-z])|\bsquare\s+(?:feet|foot)\b", " sf ", s)
    s = re.sub(r"\bl\.\s?s\.?(?![a-z])", " ls ", s)
    s = re.sub(r"\bo\.\s?c\.?(?![a-z])", " oc ", s)
    s = re.sub(r"\b(lb)\s*(?:/|per)\s*(sy|cy|sf|gal)\b", r"\1/\2", s)                         # rates
    return s


def _codes(s, codes):
    def take(m):
        codes.append(re.sub(r"\s+", " ", m.group(0).strip(" ()")))
        return " "
    s = re.sub(r"^\s*\d{3,}(?:[.\-]\d+)+\s+", take, s)                                         # 3341.2002
    s = re.sub(r"^\s*\d{3,}\s+\d{3,}\s+", take, s)                                             # 3349 0001
    s = re.sub(r"^\s*[a-z]{2,6}\s+\d{3,}(?:\s*-\s*|\s+)\d{3,}\s+", take, s)                       # xx 529 7002
    s = re.sub(r"^\s*\d{3,}\s*-\s+(?=[a-z])", take, s)                                           # 644 - relocate
    s = re.sub(r"^\s*[a-z]?\d{1,3}[.)]\s+(?=[a-z])", take, s)                                  # 1. / a1)
    s = re.sub(r"\(?\b(?:(?:txdot|tx dot|nctcog|city)\s+)?(?:spec(?:ification)?s?|item|section|sec)\.?\s*"
               r"(?:no\.?|number|#)?\s*\d[\d.\-]*(?:\s+\d{2}\s+\d{2}(?:\.\d+)?)?\)?", take, s)
    s = re.sub(r"\b\d{2} \d{2} \d{2}(?:\.\d+)?\b", take, s)                                    # 33 39 60
    s = re.sub(r"(?<![\d.])\b\d{6}\b(?!\s*(?:psi|gal|lb))", take, s)                           # 321823
    s = re.sub(r"\bsta(?:tion)?\.?\s*\d+\s*\+\s*\d+(?:\.\d+)?(?:\s*(?:to|-)\s*(?:sta(?:tion)?\.?\s*)?\d+\s*\+\s*\d+(?:\.\d+)?)?",
               " ", s)
    s = re.sub(r"_{2,}", " ", s)
    s = re.sub(r"\baddendum\s*(?:no\.?\s*)?\d+", take, s)
    s = re.sub(r"\b(?:sheet|sht)s?\.?\s*(?:no\.?\s*)?[a-z]?-?\d+[a-z0-9.\-]*", take, s)
    return s


def _band(s):
    band = []

    def take(m):
        band.append(re.sub(r"\s+", " ", m.group(0).strip()))
        return " "
    u = r"(?:sy|lf|cy|sf|ea|tons?)"
    s = re.sub(r"\b\d+(?:\.\d+)?\s*(?:to|-|thru|through)\s*\d+(?:\.\d+)?\s*" + u + r"\b", take, s)
    s = re.sub(r"(?:\b(?:over|under|above|below|up to|less than|greater than|more than|in excess of)|[<>])\s*\d+(?:\.\d+)?\s*"
               + u + r"\b", take, s)
    s = re.sub(r"\b\d+(?:\.\d+)?\s*" + u + r"\s*(?:and\s+)?(?:over|or more|or less|and up|and greater|max(?:imum)?|min(?:imum)?)\b",
               take, s)
    return s, "; ".join(band)


COUNTS_NAME = "same_item_word_counts.json"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_counts = {"path": os.path.join(ROOT, "data", "clean", COUNTS_NAME), "words": None}


def word_counts():
    """The word counts of the public city descriptions (count_words() writes them), read once; none without the file."""
    if _counts["words"] is None:
        words = {}
        if os.path.exists(_counts["path"]):
            with open(_counts["path"], encoding="utf-8") as f:
                words = json.load(f)
        _counts["words"] = collections.Counter(words)
    return _counts["words"]


def use_counts(words=None, path=None):
    """Other counts (a test, or the library's folder); every cached writing is dropped."""
    global _CMP
    if path:
        _counts["path"] = path
    _counts["words"] = None if words is None else collections.Counter(words)
    _CMP = None


_SING_KEEP = {"gas", "has", "was", "its", "this", "plus", "bus", "lbs", "hes", "ties", "les", "ups", "sds", "pcs", "rms",
              "ss", "class", "series", "species", "chassis", "lens", "process", "access", "always", "canvas", "mas",
              "aps", "ats", "tees", "fittings"}


def _repair(words, V):
    """Step 7 on a list of words."""
    out = []
    for w in words:
        if not w.isalpha() or V.get(w, 0) > 5 or len(w) < 5:
            out.append(w)
            continue
        best = None
        for i in range(2, len(w) - 1) if len(w) >= 6 else ():                                  # two-way split
            a, b = w[:i], w[i:]
            ca, cb = _cnt(a, V), _cnt(b, V)
            if (len(a) >= 3 or a in ("to", "of", "in")) and (len(b) >= 3 or b in ("to", "of", "in")) and min(ca, cb) >= 30:
                if best is None or min(ca, cb) > best[0]:
                    best = (min(ca, cb), [a, b])
        if best is None and len(w) >= 10:                                                      # three-way split
            for i in range(3, len(w) - 5):
                for j in range(i + 3, len(w) - 2):
                    a, b, c = w[:i], w[i:j], w[j:]
                    m = min(V.get(a, 0), V.get(b, 0), V.get(c, 0))
                    if m >= 30 and (best is None or m > best[0]):
                        best = (m, [a, b, c])
        if best is not None:
            out.extend(best[1])
            continue
        cands = {c for c in _edits1(w) if V.get(c, 0) >= max(50, 10 * V.get(w, 0))}
        if len(cands) == 1 and V.get(w, 0) <= 5:
            out.append(cands.pop())
            continue
        out.append(w)
    return out


def _edits1(w):
    L = "abcdefghijklmnopqrstuvwxyz"
    sp = [(w[:i], w[i:]) for i in range(len(w) + 1)]
    return ([a + b[1:] for a, b in sp if b] + [a + b[1] + b[0] + b[2:] for a, b in sp if len(b) > 1]
            + [a + c + b[1:] for a, b in sp if b for c in L] + [a + c + b for a, b in sp for c in L])


_JOIN_NOT = {("clean", "out"), ("set", "up"), ("tie", "in"), ("back", "up"), ("hook", "up"), ("in", "to")}


_CMP = None


def compounds(V):
    """One-word and two-word spellings of the same compound (flexbase / flex base, rip rap / riprap), seen 8 times or
    more together; mapped toward the commoner form. Returns (join: (a, b) -> ab, split: ab -> [a, b])."""
    global _CMP
    if _CMP is None:
        join, split = {}, {}
        for t, n in V.items():
            if " " in t or not t.isalpha() or len(t) < 6:
                continue
            for i in range(3, len(t) - 2):
                a, b = t[:i], t[i:]
                m = V.get("%s %s" % (a, b), 0)
                if m == 0 or (a, b) in _JOIN_NOT or n + m < 8:
                    continue
                if n >= m:
                    join[(a, b)] = t
                else:
                    split[t] = [a, b]
        _CMP = (join, split)
    return _CMP


def _cnt(a, V):
    return max(V.get(a, 0), V.get(a[:-1], 0) if a.endswith("s") else 0)


def _join(words, V):
    join, split = compounds(V)
    words = [p for w in words for p in split.get(w, [w])]
    out, i = [], 0
    while i < len(words):
        if i + 1 < len(words) and (words[i], words[i + 1]) in join:
            out.append(join[(words[i], words[i + 1])])
            i += 2
            continue
        out.append(words[i])
        i += 1
    return out


def _singular(w, V):
    if len(w) < 4 or not w.isalpha() or w in _SING_KEEP or w.endswith(("ss", "us", "is")):
        return w
    if w.endswith("ies") and V.get(w[:-3] + "y", 0) >= 10:
        return w[:-3] + "y"
    if w.endswith("es") and V.get(w[:-2], 0) >= 10 and V.get(w[:-1], 0) < 10:
        return w[:-2]
    if w.endswith("s") and V.get(w[:-1], 0) >= 10:
        return w[:-1]
    return w


def before_repair(text):
    """Steps 1 to 6, the text before the word repair: (words, codes, band, dropped)."""
    s = str(text or "")
    for k, v in CID.items():
        s = s.replace(k, v)
    s = re.sub(r"\(cid:\d+\)", "", s)
    for k, v in QUOTES.items():
        s = s.replace(k, v)
    s = s.replace("''", '"')
    s = _glue_split(s)
    s = s.lower()
    s = re.sub(r"\b(ty|type)\s+([ivx]+|\d+)\s*-\s+(?=[a-z](?:-[a-z])*\b)", r"\1 \2-", s)
    m = re.match(r"^\s*([a-z][a-z .&/-]{0,40}):\s*(?=\S)", s)
    if m and len(m.group(1).split()) <= 4 and "(" not in m.group(1):
        s = s[m.end():]
    s = re.sub(r"(\d)(in|inch|inches|ft|lf|sy|cy|sf|psi|mm|gal|lb|lbs|mil|ga|amp|ea)\b", r"\1 \2", s)
    s = re.sub(r"\b(ty|type|cl|class|gr|grade|sch|sdr|dr)(\d)", r"\1 \2", s)
    s = _sizes(s)
    s, band = _band(s)
    codes = []
    s = _codes(s, codes)
    for p, r in ABBR:
        s = re.sub(p, r, s)
    s = re.sub(r"\b([a-z]+)\s*/\s*([a-z]+)\b",                                                  # furnish/install
               lambda m: m.group(0) if m.group(1) == "lb" else "%s and %s" % (m.group(1), m.group(2)), s)
    s = re.sub(r"(?<=\d)\s*-\s*(?=\d)", "-", s)                                                # 1-2, 64-22
    s = re.sub(r"[\[{(]", " ( ", s)
    s = re.sub(r"[\]})]", " ) ", s)
    s = re.sub(r"[,;:]", " , ", s)
    s = re.sub(r"[^a-z0-9/.\-(), ]", " ", s)
    s = re.sub(r"(?<![0-9])\.|\.(?![0-9])", " ", s)                                           # keep decimals only
    s = re.sub(r"(?<![0-9])-|-(?![0-9])", " ", s)                                             # keep 1-2 only
    s = re.sub(r"(?<![0-9a-z])/|/(?![0-9a-z])", " ", s)
    s = re.sub(r"(?<=[a-z])-(?=\d)|(?<=\d)-(?=[a-z])", " ", s)
    s = " " + re.sub(r"\s+", " ", s).strip() + " "
    dropped = []
    for b in BOILER:
        if " %s " % b in s:
            dropped.append(b)
            s = s.replace(" %s " % b, " ")
            while " %s " % b in s:
                s = s.replace(" %s " % b, " ")
    words = [w for w in s.split() if w not in ROUTINE_UNITS]
    return _tidy(words), codes, band, dropped


def _tidy(words):
    """Drops empty brackets and repeated or leading commas from a list that keeps ( ) , as clause marks."""
    out = []
    for w in words:
        if w == ")" and out and out[-1] == "(":
            out.pop()
            continue
        if w == "," and (not out or out[-1] in (",", "(")):
            continue
        if w == ")" and out and out[-1] == ",":
            out.pop()
        out.append(w)
    while out and out[-1] in (",", "("):
        out.pop()
    depth, res = 0, []
    for w in out:                                                    # unbalanced brackets: drop the strays
        if w == "(":
            depth += 1
        elif w == ")":
            if depth == 0:
                continue
            depth -= 1
        res.append(w)
    return res


def write(text):
    words, codes, band, dropped = before_repair(text)
    V = word_counts()
    words = _repair(words, V)
    words = _join(words, V)
    words = _tidy([_singular(w, V) for w in words])
    return {"text": " ".join(words), "plain": " ".join(w for w in words if w not in PUNCT), "codes": codes, "band": band,
            "dropped": dropped}


def count_words(texts):
    """Word counts of the descriptions before the repair, and the counts of neighbouring words under "a b"."""
    V = collections.Counter()
    for t in texts:
        w = before_repair(t)[0]
        V.update(x for x in w if x not in PUNCT)
        V.update("%s %s" % (a, b) for a, b in zip(w, w[1:]) if a not in PUNCT and b not in PUNCT)
    return dict(V)
