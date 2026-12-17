"""The Attribute Check: a candidate counts only when nothing that both texts state differs (work, size, material, type,
pattern, colour, method, concrete strength, place of use ...). A detail that only one side states never rejects a pair.

No model is called here. A language model has listed the attributes of each wording once (attribute_check_prompt.txt): the local
one those of the public wordings (data_intake/build_same_item_library.py), DeepSeek those of a new line (support/deepseek.py). Of
that list only the type field is used, and only where the wording's own text holds the value. Everything else is read from the
text's own words through fixed vocabularies; words outside a vocabulary never reject a pair.

  prompt(), question(text, item)   what a model gets to list the attributes of one wording; item: its TxDOT item or ""
  parse(reply)               the attributes in its reply
  stated(text, attributes)   what one wording states (read once, kept)
  differences(a, b)          [(kind, text)]: what both state and is not the same; a, b from stated()
  agrees(a, b)               True when there is no difference

How the values are compared:
  - as canonical names: asphaltic concrete, asphalt, HMAC are asphalt; ty is type; I is 1;
  - two sides that each list several values differ only when they share none (TY I & TY II against TY I);
  - kinds of work differ, except new, replace and repair, which bidders price alike;
  - one side that is only a part (a lid, a frame, a top) differs from the whole structure.
"""
import functools
import re

from .same_item_judge import read_prompt

PROMPT, PROMPT_MD5 = "attribute_check_prompt.txt", "b4adc30598754eae96a1e0dc58e08c48"
FIELDS = ("item", "work", "size", "material", "type", "pattern", "color", "method", "variant", "includes")
_LINE = re.compile(r"^\s*[*`-]*\s*([a-z ]+?)\s*[*`]*\s*:\s*(.*)$", re.I)
_NONE = re.compile(r"^\s*(none\b.*|nothing\b.*|no\s.*|not\s.*|n/?a|unspecified|unknown|-|—|null|various.*|varies.*|"
                   r"any\b.*|all sizes.*)?\s*[.;,]?\s*$", re.I)


def prompt():
    return read_prompt(PROMPT, PROMPT_MD5)


def question(text, item):
    return "Description: %s%s" % (" ".join(text.split()), " [TxDOT item %s]" % item if item else "")


def parse(raw):
    """The model's ten lines as {field: value or None}."""
    out, first = {}, None
    for line in (raw or "").splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        k, v = m.group(1).strip().lower(), m.group(2).strip()
        if k in FIELDS:
            out[k] = v
        elif first is None and len(k.split()) <= 4:
            first = v if v else k                      # "headwall: type p headwall" or "line: striping"
    if "item" not in out and first:
        out["item"] = first
    return {k: (None if v is None or _NONE.match(v) else v.lower().strip(" .")) for k, v in
            ((k, out.get(k)) for k in FIELDS)}


# ---- words and sizes of a text -------------------------------------------------------------------------------------
ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8"}


def words(text):
    s = (text or "").lower().replace('"', " in ").replace("''", " in ")
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", s)


NUM = r"(\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
UNITS = ((r'\s*(?:"|\'\'|-?\s?inch(?:es)?(?![a-z])|-?in(?![a-wyz]))', "in"),
         (r"\s*(?:'|-?\s?f(?:ee)?t(?![a-wyz])|-?foot(?![a-z]))", "ft"), (r"\s*mils?(?![a-z])", "mil"))
DIMS = re.compile(NUM + r"\s*(?:'|\"|ft|in)?\s*[x\u00d7]\s*" + NUM + r"\s*(?:'|\"|ft|in)?", re.I)


def _value(n):
    if "-" in n and "/" in n:
        w, f = n.split("-", 1)
        a, b = f.split("/")
        return round(int(w) + int(a) / max(1, int(b)), 4)
    if "/" in n:
        a, b = n.split("/")
        return round(int(a) / max(1, int(b)), 4)
    return round(float(n), 4)


def text_sizes(text):
    """({unit: sorted numbers} stated in the text, its first A x B pair or None)."""
    s = (text or "").lower()
    out = {}
    for pat, u in UNITS:
        for n in re.findall(NUM + pat, s):
            out.setdefault(u, []).append(_value(n))
    m = DIMS.search(s)
    return ({u: sorted(set(v)) for u, v in out.items()},      # the text and its key state each size once or twice
            tuple(sorted((_value(m.group(1)), _value(m.group(2))))) if m else None)


def _size_differs(a, b):
    """Sizes in the same unit that differ. When both state an A x B pair, the pairs decide (a 5 ft x 5 ft inlet with a
    4 ft apron is a 5 ft x 5 ft inlet; a 5 x 5 box is not an 8 x 5 box)."""
    (sa, da), (sb, db) = a, b
    if da and db:
        return None if da == db else "%s / %s" % (da, db)
    for u in set(sa) & set(sb):
        x, y = sa[u], sb[u]
        short, long_ = (x, y) if len(x) <= len(y) else (y, x)
        pool = list(long_)
        for v in short:
            if v in pool:
                pool.remove(v)
            else:
                return "%s / %s %s" % (x, y, u)
    return None


# ---- vocabularies --------------------------------------------------------------------------------------------------
def _spaced(text):
    return " " + " ".join(words(text)) + " "


def _found(s, vocab):
    return frozenset(name for name, pat in vocab if re.search(pat, s))


def _rewritten(text):
    """Words joined by spaces; asphalt(ic) concrete is asphalt, polymer concrete is polymer."""
    s = _spaced(text)
    s = re.sub(r" (asphaltic|asphalt|bituminous) (concrete|conc) ", " asphalt ", s)
    s = re.sub(r" multi ?poly\w* | mltply ", " multipolymer ", s)
    s = re.sub(r" polymer (concrete|conc) ", " polymer ", s)
    return s


MATERIALS = (("concrete", r" (concrete|conc|rcp|rcb|rcbc|pcc|portland) "),
             ("asphalt", r" (asphalt\w*|asph|hmac|hma|bituminous) "),
             ("pvc", r" (pvc|polyvinyl) "), ("hdpe", r" (hdpe|polyethylene) "),
             ("ductile iron", r" (ductile|dip) "), ("cast iron", r" cast iron "),
             ("steel", r" (steel|stl) "), ("corrugated metal", r" (cmp|corrugated metal) "),
             ("clay", r" (vcp|vitrified|clay) "), ("copper", r" copper "), ("aluminum", r" alumin\w* "),
             ("wood", r" (wood\w*|timber|lumber) "), ("stone", r" (stone|rock) "), ("brick", r" brick\w* "),
             ("fiberglass", r" (fiberglass|frp) "), ("thermoplastic", r" (thermoplastic|thermo) "),
             ("paint", r" (paint\w*|waterborne) "), ("mma", r" (mma|methyl) "), ("epoxy", r" epoxy "),
             ("tape", r" (tape|preformed) "),
             ("bermuda", r" bermuda\w* "), ("zoysia", r" zoysia\w* "), ("st augustine", r" st augustine "),
             ("buffalo", r" buffalo\w* "))
MATERIALS_WIDE = (("concrete", r" (concrete|conc|rcp|rcb|rcbc|pcc|portland|rc) "),
                  ("asphalt", r" (asphalt\w*|asph|hmac|hma|bituminous) "),
                  ("pvc", r" (pvc|polyvinyl|c 900|c 909) "), ("hdpe", r" (hdpe|polyethylene|c 906) "),
                  ("ductile iron", r" (ductile|dip|d i) "), ("cast iron", r" cast iron "),
                  ("steel", r" (steel|stl) "), ("corrugated metal", r" (cmp|corrugated metal) "),
                  ("clay", r" (vcp|vitrified|clay) "), ("copper", r" copper "), ("aluminum", r" alumin\w* "),
                  ("wood", r" (wood\w*|timber|lumber) "), ("stone", r" (stone|rock) "), ("brick", r" brick\w* "),
                  ("fiberglass", r" (fiberglass|frp|fgl|fbrgls|grp) "), ("thermoplastic", r" (thermoplastic|thermo) "),
                  ("paint", r" (paint\w*|waterborne) "), ("mma", r" (mma|methyl) "), ("epoxy", r" epoxy "),
                  ("tape", r" (tape|preformed|prefabricated|prefab) "), ("multipolymer", r" multipolymer "),
                  ("polymer", r" polymer "),
                  ("bermuda", r" bermuda\w* "), ("zoysia", r" zoysia\w* "), ("st augustine", r" st augustine "),
                  ("buffalo", r" buffalo\w* "))
MARKING = re.compile(r" (mrk\w*|mark|marks|marking|markings|pm|stripe|striping) ")
RAISED = re.compile(r" (ty|type) (i|1|ii|2) ([acr]|[acr]{2}|b) | "
                    r"(mrkr\w*|rpm\w*|rrpm\w*|button\w*|marker|markers|reflector|reflectors) ")
PATTERNS = (("solid", r" (solid|sld) "), ("broken", r" (broken|brk|skip) "),
            ("dotted", r" (dotted|dot|dots|puppy) "), ("dashed", r" (dashed|dash) "))
COLOURS = (("white", r" (white|wht) "), ("yellow", r" (yellow|yel|ylw) "), ("red", r" red "), ("blue", r" blue "),
           ("green", r" green "), ("black", r" black "))
COLOURS_WIDE = (("green", r" grn "), ("orange", r" (orange|org) "))
METHODS = (("trenchless", r" (bore|bored|boring|jack|jacked|jacking|tunnel\w*|auger\w*|directional|hdd|trenchless|"
                          r"other than open cut) "),
           ("open cut", r" (open cut|open trench) "), ("precast", r" (precast|pre cast) "),
           ("cast in place", r" (cast in place|cip|poured in place) "))
CARRIER = (("trenchless", r" carrier "),)                    # a carrier pipe lies in a casing
IN_CASING = (("trenchless", r" (casing spacer\w*|in casing|in steel casing|in encasement) "),)
USES = (("street", r" (street|streets|roadway|roadways|road|roads|rdwy) "), ("alley", r" (alley|alleys) "),
        ("driveway", r" (driveway|driveways|dwy|drwy|drive approach\w*) "), ("parking", r" parking "),
        ("sidewalk", r" (sidewalk|sidewalks|sdwlk) "), ("trail", r" trail\w* "), ("channel", r" channel\w* "),
        ("bridge", r" bridge\w* "))
RIVALS = ({"short", "long"}, {"single", "double", "triple", "dual"}, {"temporary", "permanent"},
          {"upstream", "downstream"}, {"residential", "commercial"}, {"bare", "insulated"})


def _materials(text):
    """Materials read from the rewritten words, and for pavement markings TxDOT's TY I (thermoplastic) and TY II (paint
    and beads). The type of a raised marker (TY I-C, TY II-A-A, RPM, button) is no material."""
    s = _rewritten(text)
    out = set(_found(s, MATERIALS_WIDE))
    if MARKING.search(s) and not RAISED.search(s):
        if re.search(r" (ty|type) (i|1) ", s):
            out.add("thermoplastic")
        if re.search(r" (ty|type) (i )?(ii|2) |(ty|type) i ii ", s):
            out.add("paint")
    return frozenset(out)


def _colours(text):
    out = set(_found(_spaced(text), COLOURS))
    raw = (text or "").lower()
    if re.search(r"\(\s*w\s*\)", raw):
        out.add("white")
    if re.search(r"\(\s*y\s*\)", raw):
        out.add("yellow")
    return frozenset(out)


def _methods(text, vocab):
    out = set(_found(_spaced(text), vocab))
    if re.search(r"other than open cut", " ".join(words(text))):
        out.discard("open cut")
    return frozenset(out)


def _strength(text):
    """Concrete strength: four-digit psi values, and high early strength."""
    s = (text or "").lower()
    out = {int(n.replace(",", "")) for n in re.findall(r"(?<![\d,])(\d,?\d{3})\s*-?\s*(?:psi|p\.\s?s\.\s?i)", s)}
    if re.search(r"\bhes\b|high[- ]early", s):
        out.add("hes")
    return frozenset(out)


def _use(text):
    """Where the work is (street, alley, driveway ...), without the places named in an including clause."""
    return _found(_rewritten(re.sub(r"\b(includ\w*|incl)\b.*", " ", (text or "").lower())), USES)


def _codes(text):
    """TxDOT item and descriptive codes (432 7041, 432-7031, 0432-7041)."""
    return frozenset(a + "-" + b for a, b in
                     re.findall(r"(?<![\d.])0?(\d{3})\s*[- ]\s*(\d{4})(?![\d.])", (text or "").lower()))


def _supply(text):
    """"install only" when the owner or others furnish the material, "furnish only" for supply items, else None."""
    s = " ".join(words(text))
    if re.search(r"\b(installation|install|labor) only\b|\b(city|owner|others|county|txdot|oncor) (provided|furnished|"
                 r"supplied)\b|\b(provided|furnished|supplied) by (the )?(city|owner|others|county|txdot|oncor)\b|"
                 r"\b(pipe|pipes|valve|valves|material|materials|hydrant|hydrants|meter|meters|sign|signs|pole|poles) "
                 r"(provided|furnished|supplied)\b", s):
        return "install only"
    if re.search(r"\b(furnish|supply|material|materials) only\b", s):
        return "furnish only"
    return None


# ---- the work ------------------------------------------------------------------------------------------------------
WORK = (("relocate", r" (relocat\w*|reinstall\w*|reset|re set|relay\w*|reloc) "),
        ("replace", r" (replac\w*|repl|reconstruct\w*|rebuild\w*) "),
        ("adjust", r" (adjust\w*|adj|raise|raising) "),
        ("abandon", r" (abandon\w*|plug|plugs|plugging|plugged) "),
        ("remove", r" (remov\w*|rmv|demolish\w*|demo|salvag\w*) "),
        ("repair", r" (repair\w*|patch\w*) "),
        ("clean", r" (clean|cleaning|desilt\w*) "),
        ("test", r" (test|testing|televis\w*|inspect\w*) "),
        ("new", r" (furnish\w*|install\w*|construct\w*|provide|place|build|new|supply|plant\w*|apply|pour\w*) "))
ALIKE = {"new", "replace", "repair"}
COMPATIBLE = {frozenset(p) for p in (("new", "replace"), ("new", "repair"), ("replace", "repair"),
                                     ("relocate", "replace"))}


def work_kind(text):
    """The work the wording names: one kind, or None when it names several (install, maintain and remove). A wording
    that names no work is new work (a pay item with no verb is furnished and installed)."""
    s = _spaced(text)
    s = re.sub(r" includ\w* .*", " ", s)               # work named in an including clause is incidental
    s = re.sub(r" (saw ?cut\w*|dispose|disposal|haul\w*|clean ?up|existing|exist) ", " ", s)
    found = [k for k, pat in WORK if re.search(pat, s)]
    if not found:
        return "new"
    for k in ("adjust", "relocate", "replace"):       # these name the whole work (remove, salvage and reinstall)
        if k in found:
            return k
    if "remove" in found and "new" in found and re.search(r" install\w* salvage\w* ", s):
        return "new"                                  # install salvaged signs
    kinds = set(found)
    if kinds <= ALIKE:
        return "new"
    return kinds.pop() if len(kinds) == 1 else None


# ---- type, class, grade, schedule, dr ------------------------------------------------------------------------------
MODEL_DESIG = {"ty": "type", "type": "type", "cl": "class", "class": "class", "gr": "grade", "grade": "grade",
               "sch": "schedule", "schedule": "schedule", "dr": "dr", "sdr": "sdr", "psi": "psi"}
TEXT_DESIG = {"ty": "type", "type": "type", "cl": "class", "class": "class", "gr": "grade", "grade": "grade",
              "sch": "schedule", "schedule": "schedule", "sdr": "dr", "dr": "dr"}
NOT_A_VALUE = {"w", "x", "of", "to", "as", "in", "ft", "with", "the", "per", "all", "for", "on", "at", "by", "is", "or",
               "and"}


def _elements(v):
    return [x.strip() for x in re.split(r";|,|/| or | and (?=type|class|grade)", v or "")
            if x.strip() and not _NONE.match(x)]


def _model_types(v, text):
    """{designator: values} from the model's type field, kept only when the value appears in the wording."""
    tw = set(ROMAN.get(w, w) for w in words(text))
    out = {}
    for x in _elements(v):
        w = [ROMAN.get(t, t) for t in words(x)]
        if len(w) < 2 or w[0] not in MODEL_DESIG:
            continue
        if re.search(r"\d{4,}|\d+\.\d+|txdot|item", " ".join(w[1:])):   # item numbers are not types
            continue
        vals = [t for t in w[1:] if t not in ("and", "or", "w", "x", "with") and t in tw]
        if vals:
            out.setdefault(MODEL_DESIG[w[0]], set()).update(vals)     # TY I & II -> {1, 2}
    return out


def _text_types(text):
    """{type|class|grade|schedule|dr: values} read from the text: TY I & TY II -> type {1, 2}; TY A OR B -> {a, b}."""
    s = re.sub(r"\b(sdr|dr|ty|cl|sch)(\d)", r"\1 \2", (text or "").lower())
    t = re.findall(r"[a-z]+\d*|\d+", s)
    out, i = {}, 0
    while i < len(t):
        fam = TEXT_DESIG.get(t[i])
        if not fam:
            i += 1
            continue
        j, vals = i + 1, set()
        while j < len(t):
            x = t[j]
            if x in ("or", "and") and vals:
                j += 1
                continue
            if x in NOT_A_VALUE or x in TEXT_DESIG or not (x in ROMAN or re.fullmatch(r"[a-z]{1,2}\d{0,2}|\d{1,3}", x)):
                break
            vals.add(ROMAN.get(x, x))
            j += 1
        if vals:
            out.setdefault(fam, set()).update(vals)
        i = max(j, i + 1)
    return out


def _types_differ(a, b):
    for d in sorted(set(a) & set(b)):
        if not a[d] & b[d]:
            return "%s %s / %s" % (d, sorted(a[d]), sorted(b[d]))
    return None


# ---- a part against the whole structure ----------------------------------------------------------------------------
STOP = set("a an the and or of for to in on at by as per all any each new existing exist ex complete completed place "
           "placed including incl include includes with w plans plan spec specs specification specifications detail "
           "details shown required necessary associated other items item work materials material labor equipment "
           "appurtenances misc miscellaneous".split())
CUT = r"\b(?:on|at|for|in|into|to|per|from|under|over|by|as|where|when|that|which|complete|with|including|incl)\b|w/"
HEAD_PARTS = {"top", "lid", "cover", "grate", "frame", "ring", "riser", "cone", "lens", "housing"}
LEADING_WORK = r"^\s*(?:(?:furnish|install|provide|construct|place|remove|replace|reconstruct|adjust|repair|salvage|reset|" \
               r"relocate|new|existing|exist|exis|and|&|/|,|-)\s*)+"


def _stem(w):
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def head_word(text):
    """The head word of a wording's item phrase: words in parentheses and everything after the first comma or cut word
    (with, including, to, per ...) dropped, leading work words dropped, the last word left, singular ("20' standard curb
    inlet top" -> top; "adjust manhole lid to grade" -> lid)."""
    s = (text or "").split("\x1f")[0].lower()
    s = re.sub(r"\bground\s+cover\b", "groundcover", re.sub(r"\(.*?\)", " ", s))
    s = re.split(r"[,;:]", s)[0]
    s = re.split(CUT, s)[0]
    s = re.sub(LEADING_WORK, "", s)
    heads = []
    for seg in re.split(r"\band\b|&", s):
        ws = [_stem(w) for w in re.findall(r"[a-z]+", seg) if w not in STOP and len(w) > 1]
        if ws:
            heads.append(ws[-1])
    if not heads:
        return None
    if len(heads) > 1 and not all(h in HEAD_PARTS for h in heads):
        return "+".join(heads)          # "precast box and safety grate lid": the whole structure, not only the lid
    return heads[-1]


def _part_differs(a, b):
    """One side is only a part (its head word is top, lid, cover, grate ...) that the other side does not name. Adjusting
    to grade is the same job either way, so adjust work is left out."""
    if "adjust" in (a.work, b.work):
        return None
    for x, other in ((a, b), (b, a)):
        if x.head in HEAD_PARTS and x.head not in other.stems:
            return "one side is only the %s" % x.head
    return None


# ---- the check -----------------------------------------------------------------------------------------------------
class _Stated:
    """What one wording states."""
    __slots__ = ("work", "sizes", "sets", "model_types", "text_types", "words", "stems", "supply", "head")

    def __init__(self, text, types):
        s = _spaced(text)
        self.work, self.sizes = work_kind(text), text_sizes(text)
        colours = _colours(text)
        self.sets = (("material", _found(s, MATERIALS)), ("material", _materials(text)),
                     ("colour", colours), ("colour", colours | _found(s, COLOURS_WIDE)),
                     ("pattern", _found(s, PATTERNS)),
                     ("method", _methods(text, METHODS)), ("method", _methods(text, METHODS + CARRIER)),
                     ("method", _methods(text, METHODS + CARRIER + IN_CASING)),
                     ("concrete strength", _strength(text)), ("place", _use(text)), ("TxDOT code", _codes(text)))
        self.model_types, self.text_types = _model_types(types, text), _text_types(text)
        self.words = frozenset(words(text))
        self.stems = frozenset(_stem(w) for w in self.words)
        self.supply, self.head = _supply(text), head_word(text)


@functools.lru_cache(maxsize=20000)
def _read(text, types):
    return _Stated(text, types)


def stated(text, attributes):
    """text: the wording's public text and its normalised form, joined by " \\x1f "; attributes: parse() of the model's
    answer, or None when they have not been read (then nothing agrees with it)."""
    return None if attributes is None else _read(text, attributes.get("type") or "")


def differences(a, b):
    out = []
    if a.work and b.work and a.work != b.work and frozenset((a.work, b.work)) not in COMPATIBLE:
        out.append(("work", "%s / %s" % (a.work, b.work)))
    d = _size_differs(a.sizes, b.sizes)
    if d:
        out.append(("size", d))
    for (kind, x), (_, y) in zip(a.sets, b.sets):
        if x and y and not x & y:
            out.append((kind, "%s / %s" % (sorted(x, key=str), sorted(y, key=str))))
    for d in (_types_differ(a.model_types, b.model_types), _types_differ(a.text_types, b.text_types)):
        if d:
            out.append(("type", d))
    for g in RIVALS:
        x, y = a.words & g, b.words & g
        if x and y and not x & y:
            out.append(("variant", "%s / %s" % (sorted(x), sorted(y))))
            break
    if a.supply != b.supply:
        out.append(("supply", "%s / %s" % (a.supply, b.supply)))
    d = _part_differs(a, b)
    if d:
        out.append(("part", d))
    return out


def agrees(a, b):
    """True when nothing that both state differs. A wording whose attributes have not been read never agrees."""
    return a is not None and b is not None and not differences(a, b)
