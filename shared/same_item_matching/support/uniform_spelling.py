"""The uniform spelling of a pay-item description: the uniform writing plus TxDOT's bid-item abbreviations.

TxDOT publishes the abbreviations it uses in bid items (https://www.dot.state.tx.us/business/abbrev.htm, 272 of them).
One is written out here only when
  - the list gives it one meaning, and
  - at least 95% of the public city wordings that hold it as a separate word use it in that meaning (read 2026-12-15).
So the short forms that cities use for something else stay as they are (CMP, GAL, EXT, AM, DC, ACP, CTB, STR), and so do
those that are ordinary words in city texts (PLAN, SOD, SET, BAR, PORT, STAND).
Where the list gives one short form for two forms of a word (PREP: preparation, preparing), both are written the same way.
Nothing here is about any one item: the table is TxDOT's, the rule is the two lines above.

  words(text)      the words and numbers of a text, as the Vague-Item Rule and the order of the reference list read them
  likeness(a, b)   the share of the same words, 0 to 1
"""
import re

from . import uniform_writing as W

PHRASES = {"cont reinf": "continuously reinforced", "rc pipe": "reinforced concrete pipe", "ret wall": "retaining wall",
           "b&b": "balled and burlapped"}
BRACKETS = {"w": "white", "y": "yellow"}              # (W), (Y): only with their brackets
SHORT = dict(p.split("=") for p in """
abnd=abandoned|abut=abutment|additv=additive|aggr=aggregate|alum=aluminum|anch=anchor|assem=assembly|assm=assembly|
atten=attenuator|bkhl=backhoe|bldzr=bulldozer|blnkt=blanket|brdcst=broadcast|brdg=bridge|brk=broken|brls=barrel|bs=base|
btn=button|cal=caliper|cbl=cable|chan=channel|cl=class|cln=clean|cmpl=complete|cnc=concrete|condr=conductor|cont=control|
culv=culvert|cush=cushion|dbl=double|deg=degree|delin=delineator|dens=density|doub=double|dril=drill|drvways=driveway|
dth=depth|elast=elastomeric|elc=electrical|elim=eliminating|embank=embankment|emul=emulsified|emuls=emulsified|
enc=encasement|encse=encasement|equip=equipment|erosn=erosion|ersn=erosion|fen=fence|fib=fiber|fixt=fixture|fl=flexible|
flex=flexible|fnd=foundation|galv=galvanized|gd=guard|gdrail=guardrail|gr=grade|hdlt=headlight|hdwl=headwall|
hndrl=handrail|ht=height|hwy=highway|illm=illumination|instal=install|intrsct=intersection|irrig=irrigation|jct=junction|
jt=joint|jts=joint|lrg=large|ltwt=lightweight|min=minimum|misc=miscellaneous|mono=monolithic|mrk=marking|mrkr=marker|
mrks=marker|mse=mechanically stabilized earth|mst=mast|mtrl=material|obj=object|ord=ordinary|ovhd=overhead|pav=pavement|
perm=permanent|plac=place|plc=place|pneum=pneumatically|pnt=paint|portlnd=portland|prep=preparation|prestr=prestressed|
rais=raised|rd=road|rdsd=roadside|rdside=roadside|rdwy=roadway|reclm=reclaimable|refl=reflectorized|rehab=rehabilitation|
remv=remove|rep=repair|replac=replace|rewrking=reworking|rmv=remove|row=right of way|salv=salvage|san=sanitary|
schd=schedule|sec=section|sedmt=sediment|serv=service|sgl=single|sgn=sign|shldr=shoulder|sig=signal|sld=solid|
slry=slurry|spl=special|srv=service|stkpl=stockpile|stl=steel|subgr=subgrade|supt=support|surf=surface|sys=system|
tim=timber|tmp=temporary|tpl=triple|traf=traffic|trf=traffic|ty=type|unddr=underdrain|veh=vehicle|watrpf=waterproofing|
wht=white|wir=wire|wlkwy=walkway|wrk=work|wthr=weather|wtr=water|zn=zone
""".replace("\n", "").strip("|").split("|"))
SAME = {"preparing": "preparation", "installation": "install", "vehicular": "vehicle", "asphaltic": "asphalt"}
_ALONE = re.compile(r"(?<![a-z0-9])(%s)(?![a-z0-9])\.?" % "|".join(sorted(map(re.escape, SHORT), key=len, reverse=True)), re.I)
_PHRASE = [(re.compile(r"(?<![a-z0-9])%s(?![a-z0-9])\.?" % r"\.?\s+".join(map(re.escape, k.split())), re.I), v)
           for k, v in PHRASES.items()]
_BRACKET = re.compile(r"\(\s*([wy])\s*\)", re.I)
_memo = {"compounds": None, "words": {}, "counts": None}


def _fresh():
    """The memo belongs to one set of word counts."""
    if _memo["counts"] is not W.word_counts():
        _memo.update(compounds=None, words={}, counts=W.word_counts())
    return _memo


def compounds():
    """The uniform writing puts a common pair of words together (flex base -> flexbase); when a part is a short form, the
    pair is written out again, so that FLEX BASE, FLEXBASE and FLEXIBLE BASE come out alike."""
    m = _fresh()
    if m["compounds"] is None:
        join, split = W.compounds(W.word_counts())
        both = {ab: pair for pair, ab in join.items()}
        both.update({ab: tuple(p) for ab, p in split.items()})
        m["compounds"] = {ab: " ".join(SHORT.get(x, x) for x in pair) for ab, pair in both.items()
                          if set(pair) & set(SHORT) and ab not in SHORT.values()}   # SERV ICE is a broken "service"
    return m["compounds"]


def uniform(text):
    s = str(text or "")
    for pat, full in _PHRASE:
        s = pat.sub(" %s " % full, s)
    s = _BRACKET.sub(lambda m: "(%s)" % BRACKETS[m.group(1).lower()], s)
    s = _ALONE.sub(lambda m: " %s " % SHORT[m.group(1).lower()], s)
    out = []
    for w in W.write(s)["text"].lower().split():
        out += compounds().get(w, SHORT.get(w, SAME.get(w, w))).split()
    return " ".join(out)


def words(text):
    memo = _fresh()["words"]
    if text not in memo:
        memo[text] = frozenset(re.findall(r"[a-z]+|\d+(?:\.\d+)?", uniform(text)))
    return memo[text]


def likeness(a, b):
    """The share of the same words, 0 to 1: words that both texts have over all words of both."""
    x, y = words(a), words(b)
    return len(x & y) / len(x | y) if x | y else 0.0
