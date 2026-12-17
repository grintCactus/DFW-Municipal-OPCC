"""
Reads ONE bid tabulation, a workbook or a PDF, into rows: one row is one bidder's unit price for one line item.

The page uses it for an uploaded tabulation or takeoff, and data_intake/build_line_items.py for the whole corpus.

Design notes
------------
* Layouts differ per city, so columns are DETECTED, not hard-coded. A price
  column is found as an adjacent header pair
  (unit price|unit cost|unit) -> (total|extended|...).
  This disambiguates the bid-price "Unit" column from the UOM "Unit" column,
  because UOM is never followed by a total column.
* The engineer's estimate (OPCC) is kept as just another "bidder" with
  is_engineer_estimate=True, so it can be compared like-for-like.
* Nothing is silently dropped. Every exclusion is counted and reported.

The rules are tested in tests/test_parser_rules.py.
"""
import os, re, unicodedata
from collections import Counter, defaultdict

import openpyxl
import pdfplumber

import local_config

# ---------------------------------------------------------------- normalizers

UNIT_MAP = {
    "ls": "LS", "l.s.": "LS", "lump-sum": "LS", "lump sum": "LS", "lumpsum": "LS",
    "lf": "LF", "linear foot/feet": "LF", "linear foot": "LF", "linear feet": "LF", "l.f.": "LF",
    "sy": "SY", "square yard": "SY", "square yards": "SY", "s.y.": "SY",
    "sf": "SF", "square foot": "SF", "square feet": "SF", "s.f.": "SF",
    "cy": "CY", "cubic yard": "CY", "cubic yards": "CY", "c.y.": "CY",
    "cf": "CF", "cubic foot": "CF", "cubic feet": "CF",
    "ea": "EA", "each": "EA",
    "mo": "MO", "month": "MO", "months": "MO", "mos": "MO", "mon": "MO",
    "day": "DAY", "days": "DAY", "hr": "HR", "hour": "HR", "hours": "HR",
    "ton": "TON", "tons": "TON", "tn": "TON",
    "lb": "LB", "lbs": "LB", "gal": "GAL", "ac": "AC", "acre": "AC", "acres": "AC",
    "sta": "STA", "station": "STA", "allow": "ALLOW", "allowance": "ALLOW",
    # 'B.A.' = bid allowance (Rockwall Lake Rockwall Estates prints five owner
    # allowances, $270,000 a bidder, in that unit; read as an unknown unit they
    # were unit_suspect and left every total) -- dotted form only, a bare 'BA'
    # is not claimed
    "b.a": "ALLOW", "bid allowance": "ALLOW",
    "lft": "LF", "sft": "SF", "cyd": "CY", "syd": "SY", "cft": "CF",
    "l.f": "LF", "s.y": "SY", "c.y": "CY", "sq yd": "SY", "cu yd": "CY",
    "al": "ALLOW", "alw": "ALLOW", "lot": "LOT",
    "cycles": "CYC", "cycle": "CYC", "cyc": "CYC",
    "ft": "LF", "feet": "LF", "foot": "LF",
    # Goods-procurement units. Mapped so they are recognised rather than looking
    # like a broken column, but the projects they belong to are filtered out as
    # non-construction anyway.
    "pair": "PAIR", "case": "CASE", "box": "BOX", "ream": "REAM",
    "gallon": "GAL", "gallons": "GAL", "thousand": "MIL", "dozen": "DOZ",
    "al ": "ALLOW",                # "AL" = allowance (sprinkler adjustments)
    "hd": "HD", "head": "HD",      # priced "per head" (sprinkler heads)
    "vf": "VF",                    # vertical foot (extra manhole depth)
    # THOUSAND GALLONS -- TxDOT item 168 VEGETATIVE WATERING is paid by the MG
    # (1,000 gal); owners print it as MG, TGL, or spelled out with the code in
    # parentheses ('THOUSAND GALLONS (TGL)', see norm_unit).  None of the three
    # was in this map, so every such row came back unit_suspect='Y' and the
    # panel filter dropped it FOR EVERY BIDDER: Collin County IFB 2023-303
    # lost item 168 ($1,215,119 for the low bidder and the estimate alike),
    # Lewisville 25-98-C, Farmers Branch 25-17 and 26-20 lost theirs too.
    # Measured on line_items.csv: 31 rows / 7 files carry MG, TGL or the
    # spelled-out form (8 of them CCOL 3B's 'MG 29,976', the quantity glued
    # on), every one of them vegetative watering; no other unit moves.
    # No key starts with a number: '1000 GAL' in a unit cell is as likely a
    # quantity glued to GAL (build_line_items' glued-quantity pass) as a unit, and
    # neither form occurs in the corpus.
    "mg": "MG", "tgl": "MG", "m gal": "MG", "mgal": "MG", "kgal": "MG",
    "thousand gallons": "MG", "thousand gallon": "MG",
    # 2026-11-19 (parser round 3): units the corpus prints that were not keys,
    # so every such row was unit_suspect and left the panel FOR EVERY BIDDER
    # (runs/before: 1,511 unit_suspect rows).  Only spellings whose meaning is
    # unambiguous: the Mesquite tabs' flashing-arrow-board item (10 weeks,
    # 'Week' / 'WEEK' / 'Wkly'; nine lettings' winners each lost $5,000-
    # $12,000), Richardson 35-25's 'PER LINEAR' (a cell too short for 'PER
    # LINEAR FOOT': -$346,579 on the low bid), 'SQ FT' / 'Sq. Ft.' / 'Sq.
    # Feet', 'SQ Yard', 'Hourly', 'VLF' (vertical linear foot), 'MI' (mile),
    # 'pound', 'LSUM', 'SFF' (square foot of wall face: stone veneer, form
    # liner, brick veneer in 8 files), and Richardson's 'ALL' (allowance: in
    # every one of its 36 rows a contingency or allowance amount, quantity 1;
    # Bid 05-24's low bid lost its $10,000 irrigation allowance).  A bare
    # 'YD' / 'YARD' (CY or SY?) or 'SQ' (a roofing square?) is NOT a key --
    # unit_from_description resolves it only where the row's own words say.
    "linear": "LF", "lin ft": "LF", "lin feet": "LF",
    "sq ft": "SF", "sq feet": "SF", "sq foot": "SF", "sqft": "SF", "sff": "SF",
    "sq yard": "SY", "sq yards": "SY", "sq yds": "SY", "squard yard": "SY",
    "week": "WK", "weeks": "WK", "wk": "WK", "wks": "WK", "wkly": "WK", "weekly": "WK",
    "hourly": "HR", "hrs": "HR", "daily": "DAY", "monthly": "MO",
    "vlf": "VF",
    "mi": "MI", "mile": "MI", "miles": "MI",
    "pound": "LB", "pounds": "LB", "lsum": "LS", "all": "ALLOW",
    # goods-procurement units, recognised like the ones above (pair, case, box)
    "bottle": "BTL", "bottles": "BTL", "pack": "PKG", "pkg": "PKG",
}

# Rows whose ITEM NO (not description) marks them as an aggregate, e.g.
# "Total Base Bid", "SUBTOTAL ALT #1". These carry a project total in the price
# column and must never enter a unit-price table.
AGG_ITEM_RE = re.compile(r"^\s*(total|subtotal|sub-total|sum|grand)\b", re.I)

# ---- an aggregate whose caption does not START with the total word --------
# AGG_ITEM_RE only sees a caption that BEGINS with it.  Rowlett prints
# 'BASE BID TOTAL' and 'ALTERNATE BID TOTAL' in the item column, Farmers Branch
# 'BRINCREST WATER MAIN REPLACEMENT TOTAL:', Mansfield 'PAVING SUBTOTAL',
# McKinney 'STREET REPAIRS: Totals', Grand Prairie 'PROJECT TOTAL BASE BID'.
# Each was kept as a line item whose "unit price" is the section total, which
# DOUBLES the section for every bidder it is kept for (Rowlett 2021-09's
# estimate read $1,336,866 against a printed $668,433).
# A total word alone is not enough -- 'Total Labor Cost Incorporated in
# Project', 'Mobilization (not to exceed 5% of the Grand Total Bid Amount)' are
# real pay items -- so an aggregate must ALSO be unmeasured: no quantity and
# no recognisable unit (a sum is not measured in anything), and its caption
# must not open with an item number ('1.2 Total Labor Cost ...').
#
# ... and the caption must BE a total caption, not merely contain the word.
# 'total' anywhere dropped real pay items whose tab has no unit or quantity
# column to protect them: 'Erosion control (total for all phases)', Collin
# 2023-138's mowing line '... approximately (212) total acres ...', Irving's
# 'Contractor Mobilization, not to exceed 3% of the total contract amount',
# Collin 2023-400's 'State total Cost for Project Management'.  A total
# caption OPENS with the total phrase ('Total Base Bid', 'TOTALS:',
# 'Subtotal', 'Grand Total', 'Base Bid Total', 'PROJECT TOTAL BASE BID',
# 'Category 1 Total ...') or CLOSES with it ('PAVING SUBTOTAL', 'BRINCREST
# WATER MAIN REPLACEMENT TOTAL:', 'Section A Total:', '... GRAND-TOTAL AMOUNT
# BASE BID (E21, E20 & E8):'), judged on the whole caption and on each of its
# colon-separated parts ('STREET REPAIRS: Totals', "Contractor's Submitted
# Bid Totals: April 14, 2023"); a colon-terminated label naming a total is
# one too ('NOT TO EXCEED TOTAL BASE BID AMOUNT:').
# The item-number test now also knows '#0-44' (Lewisville), 'COFB 01'
# (Farmers Branch), '(12)', 'Item 5', 'No. 5' -- but not a SECTION word with a
# number: 'UNIT 1 TOTAL', 'SITE 3 TOTAL', 'ALT 1 TOTAL' are totals, and read
# as numbered pay items they would double their section.
TOTAL_WORD_RE = re.compile(r"\b(?:sub-?)?totals?\b", re.I)
LEADING_ITEM_NO_RE = re.compile(
    r"^\s*(?:(?:item|no\.?)\s*#?\s*"
    r"|(?!(?:unit|site|part|alt|lot|area|zone|base|bid|add|ded|opt|sch|sec|sect|"
    r"grp|div|seg|ph|phs|cat|loc|blk)\s)[A-Za-z]{1,4}[-.\s]?)?"
    r"#?\s*\(?\d+(?:[.\-]\d+)*[A-Za-z]?[.):]?(?:\s|$)", re.I)
_TOTAL_PHRASE = r"(?:sub[\s.-]*|grand[\s.-]*)?totals?"
_TOTAL_OPEN_RE = re.compile(
    r"^\W*(?:(?:category|section|schedule|group|part|phase|unit|site|lot)\s*#?\s*"
    r"[\w.-]{1,4}\W+)?"
    r"(?:(?:base|alternates?|alt|additive|deductive|bid|project|contract|grand|sub)"
    r"\b\W*){0,3}" + _TOTAL_PHRASE + r"\b", re.I)
_TOTAL_CLOSE_RE = re.compile(
    r"\b" + _TOTAL_PHRASE + r"(?:\W+(?:amount|base|bids?|alternates?|alt|cost|"
    r"price|sum|project|contract|value))*\W*$", re.I)


def is_total_caption(lab):
    """'Total Base Bid', 'PAVING SUBTOTAL', 'STREET REPAIRS: Totals' -> True;
    'Erosion control (total for all phases)' -> False."""
    s = txt(lab)
    if not s or not TOTAL_WORD_RE.search(s):
        return False
    if re.search(r":\s*$", s) and TOTAL_WORD_RE.search(re.sub(r"\([^()]*\)", " ", s)):
        return True                      # a label naming a total, ending in ':'
    # a trailing parenthetical qualifies the caption and is not part of it:
    # 'BID GRAND TOTAL (BASE BID+ ALTERNATE 1):', 'Mobilization (not to
    # exceed 5% of the Grand Total Bid Amount)'
    core = re.sub(r"(?:\s*\([^()]*\))+\W*$", "", s)
    for seg in [core] + core.split(":"):
        if seg.strip() and (_TOTAL_OPEN_RE.match(seg) or _TOTAL_CLOSE_RE.search(seg)):
            return True
    return False


def is_total_label_row(item_no, desc, unit_raw, qty):
    if qty is not None or norm_unit(unit_raw) in KNOWN_UNITS:
        return False
    if LEADING_ITEM_NO_RE.match(item_no or ""):
        return False   # a numbered row is a pay item, whatever its text mentions
    for lab in (item_no, desc):
        if lab and is_total_caption(lab) and not LEADING_ITEM_NO_RE.match(lab):
            return True
    return False

# Several tabs encode the bid section in the item number: "ALT 1.1", "I.1".
ALT_ITEM_RE = re.compile(r"^\s*(?:alt|alternate)\.?\s*#?\s*([0-9ivx]+)", re.I)
# An item whose WORDS say it is an alternate, with no number to open a section
# by (GLUED_ALT_RE needs one): Addison's Surveyor tab lists 'A  Additive
# Alternative: Driveway with Porous Pavers - Adds to Bid Item 1' and 'D
# Deductive Alternative: Gravel Driveway - Replaces Bid Item 1' under the base
# items, and both went into the base bid.  That row alone is the alternate.
ROW_ALT_RE = re.compile(r"^\s*(?:additive|deductive|add|deduct)\s+alternat(?:e|ive)s?\b", re.I)

# bidder aliases -> canonical firm name (same firm spelled differently per city)
BIDDER_ALIASES = {
    "kik underground": "KIK Underground",
    "kik undergroundcom tom koble": "KIK Underground",
    "kik underground com tom koble": "KIK Underground",
    "kik": "KIK Underground",
    "jeske construction": "Jeske Construction",
    "jeske": "Jeske Construction",
    "estrada concrete": "Estrada Concrete",
    "estrada": "Estrada Concrete",
    "tri con services": "Tri-Con Services",
    "tri con": "Tri-Con Services",
    "syb construction": "SYB Construction",
    "syb": "SYB Construction",
    "tiseo paving": "Tiseo Paving",
    "tiseo": "Tiseo Paving",
    "axis contracting": "Axis Contracting",
    "axis": "Axis Contracting",
    "garret shields infrastructure": "Garret Shields Infrastructure",
    "garret shields": "Garret Shields Infrastructure",
    "a d paving": "A&D Paving",
    # The Garland "Bid Tab" header abbreviates names the Summary tab spells out.
    "aushill": "Aushill Construction",
    "camino": "Camino Construction",
    "hernandez": "Hernandez Underground Contracting",
    "iron t": "Iron T Construction",
    "vlex": "Vlex Construction",
    "tri con services": "Tri-Con Services",
    "3d paving contracting": "3D Paving & Contracting",
    "3d paving": "3D Paving & Contracting",
    "stoic civil construction": "Stoic Civil Construction",
    "stoic": "Stoic Civil Construction",
    "austin filter systems": "Austin Filter Systems",
    "vescorp construction": "Vescorp Construction",
    "vescorp": "Vescorp Construction",
    "reliable paving": "Reliable Paving",
    "ddm construction": "DDM Construction",
    "mcmahon contracting": "McMahon Contracting",
    "flow line construction": "Flow-Line Construction",
    "flowline construction": "Flow-Line Construction",
    "western municipal construction of texas": "Western Municipal Construction of TX",
    "willco underground": "WillCo Underground",
    "humphrey morton construction": "Humphrey & Morton Construction",
    "texas standard construction": "Texas Standard Construction",
    "quality excavation": "Quality Excavation",
    "xit paving construction": "XIT Paving & Construction",
    "grod construction": "GRod Construction",
    "jb": "J.B. & Co.",
    "ark contracting services": "Ark Contracting Services",
    "aushill construction": "Aushill Construction",
    "iron t construction": "Iron T Construction",
    "hernandez underground contracting": "Hernandez Underground Contracting",
    "vlex construction": "Vlex Construction",
    "jl construction": "J&L Construction",
    "camino construction": "Camino Construction",
    "ccgmg series b lexus": "CCGMG LLC Series B",
    "ccgmg": "CCGMG LLC Series B",
    # One tab's header row types this firm as "R&L"; its summary sheet names
    # it "J&L Construction, LLC." and the two totals agree exactly, so "R&L"
    # is a typo in the source.
    "r l": "J&L Construction",
    "treg erosion control specialists": "TREG Erosion Control Specialists",
    "bernal commercial construction": "Bernal Commercial Construction",
    "central north": "Central North",
    "c greenscapeing": "C. Greenscaping",
    "northrock": "Northrock",
    "nouveau": "Nouveau",
    "hqs": "HQS",
    "cole construction": "Cole Construction",
    "american landscape systems": "American Landscape Systems",
}

SUFFIX_RX = (r"\b(llc|l\.l\.c\.|inc|incorporated|lp|l\.p\.|ltd|co|company|"
             r"corporation|corp|series\s+b|the)\b")

# Extra labels that mark an engineer's-estimate column, from the private local
# configuration (shared/local_config.py, key "engineer_label_patterns"); a public
# checkout has none.
_ENGINEER_LABEL_EXTRA = "".join(
    p + "|" for p in local_config.get("engineer_label_patterns", []))

ENGINEER_RE = re.compile(
    _ENGINEER_LABEL_EXTRA +
    # `\be?opcc\b`: Irving CIP tabs label the engineer column "EOPCC" (Engineer's
    # Opinion of Probable Construction Cost), e.g. external/irving 096D-20F
    # Oakdale-Rindie, where `\bopcc\b` cannot match because no word boundary sits
    # between the E and the O.  Measured on line_items.csv: of 1,393 distinct
    # bidder_raw values the `e?` flips 0 flags -- it only adds "EOPCC".
    r"\be?opcc\b|engineer.?s?\s*(opcc|estimate|opinion)|"
    r"engineers?\s*estimate|opinion\s+of\s+probable|enigneer|"
    # Consulting engineers whose ESTIMATE columns some tabs print under the
    # firm's own name with no "estimate" wording.  Found by the v2 model audit,
    # 2026-11-19: Grand Prairie 2024-11-26 Phase 3 Water Line ("Freese and
    # Nichols, Inc. ... Jane Doe, P.E.", prices = round numbers x 1.18)
    # and Coppell 2020-08-03 Airline ("Kimley-Horn and Associates, Inc.", 68
    # rows of round prices).  A design consultant does not bid construction,
    # and a P.E. seal in a bidder cell marks the engineer, so either means the
    # column is an estimate.  Measured over all 1,393 distinct bidder_raw values
    # in line_items.csv: these terms match exactly those two names and nothing
    # else.  (?<![.\w]) keeps "C.P.E. Construction" from matching.
    r"freese\s*(?:and|&)\s*nichols|kimley[\s-]*horn|halff\s+associates|"
    r"teague\s+nall|pacheco\s+koch|lockwood,?\s+andrews|huitt[\s-]*zollars|"
    r"binkley\s*(?:and|&)\s*barfield|dunaway\s+associates|pape[\s-]*dawson|"
    # The seal marks the engineer only in a cell that is not ALSO labelled as a
    # bidder's: Balch Springs Elam Rd's only bidder column read 'n, P.E.
    # 4/1/2025 BIDDER 1' (an overprinted signature line ran into its caption)
    # and went out as an estimate (2026-11-19 independent check).
    r"^(?![\s\S]*\b(?:bidder|contractor|vendor|proposer)s?\b)[\s\S]*?(?<![.\w])p\.\s?e\.(?=\s|,|$)|"
    # 2026-11-19 Mac verification (handoff/scratchpad/parser_verify): estimate
    # columns the words above missed, each read as a BIDDER in the rebuild --
    #   * a bare caption: Frisco 2510-007 Dallas Pkwy Ph 5 heads its estimate
    #     'Engineer' (200 rows, n_bidders 5 instead of 4); 'Estimate', 'OPC';
    #   * 'EOPC' (Engineer's Opinion of Probable Cost, Rowlett 2021-17) and an
    #     estimate whose label the text layer garbled ("Engineer's EstimRaotaed
    #     way", Cedar Hill 2022-02): the engineer's word followed by any
    #     estimate word, matched on its stem;
    #   * an estimate printed under the consultant's name only: Frisco
    #     2603-054 heads 'Engineer OPCC' over 'Westwood Professional Services'
    #     (169 rows).  Firms here design and estimate; they do not bid work.
    #     Firms named 'Consulting'/'Consultants' DO bid (Tellus Consulting won
    #     Colleyville's Preston Manor; Westra Consultants bid NRH 24-021), so
    #     no generic word is added -- only named design firms.
    r"^\W*(?:the\s+)?(?:engineer|engineers|engineer's|engineers'|engineering|estimate|"
    r"estimated\s+cost|eng\.?\s*est\.?|opc|e?opcc|eopc)\W*$|"
    r"\beopc\b|\bengineer'?s?'?\s*(?:e?opcc?|estim\w*|est\.(?:\s|$))|"
    r"\b(?:engineering|design|consultant'?s?|city'?s?|owner'?s?)\s+(?:estimate|est\.)(?=\W|$)|"
    r"westwood\s+professional|\bgarver\b|\blja\s+engineering|neel[\s-]*schaffer|\bstantec\b|"
    r"\baecom\b|jacobs\s+engineering|\bhdr\s+engineering|burns\s*(?:&|and)\s*mc\s*donnell|"
    r"\bparkhill\b|cobb[\s,]*fendley|\bkleinfelder\b|gorrondona|graham\s+associates|"
    r"birkhoff,?\s+hendricks|\bbge,?\s+inc|\bcp\s*&\s*y\b|wier\s*(?:&|and)\s*associates|"
    r"baird,?\s+hampton|lina\s+t\.?\s+ramey|peloton\s+land|plummer\s+associates|"
    r"\bcarollo\s+engineers|\bdannenbaum\b|gresham\s+smith|bowman\s+consulting|"
    r"shield\s+engineering|spiars\s+engineering|lee\s+engineering|criado\s*(?:&|and)\s*assoc|"
    r"pate\s+engineers|arredondo,?\s+zepeda|"
    # (round 10, .31) the engineer's caption MISSPELT: Kennedale's Briar Court tab heads its
    # estimate 'ENGINEER OPION OF COST' (771,110), which matched nothing above and went out as a
    # bidder -- the second-lowest 'bid'.  The engineer's word (any spelling: Enginer, Engneer) followed
    # by an 'o...' word and 'of (probable) (construction) cost'; an 'op...n of ... cost' opinion on
    # its own; and the engineer's 'probable / estimated cost'.  Measured over the 2026-11-21 corpus'
    # distinct bidder_raw values: these flip no name that bids.
    r"\beng\w{0,6}r'?s?'?\s+o\w{1,7}\s+of\s+(?:probable\s+)?(?:construction\s+|project\s+)?costs?\b|"
    r"\bop\w{0,6}n\s+of\s+(?:probable\s+)?(?:construction\s+|project\s+)?costs?\b|"
    r"\beng\w{0,6}r'?s?'?\s+(?:probable|estimated)\s+(?:construction\s+|project\s+)?costs?\b",
    re.I,
)
# The number is OPTIONAL: one Keller tab labels its columns `BIDDERS`,
# plural and unnumbered, and a pattern requiring digits treats the bare
# header word as a company name.  A cell holding only this word is a
# column label whether or not it was numbered.
PLACEHOLDER_RE = re.compile(r"^\s*(contractor|bidder|vendor)s?\s*#?\s*\d*\s*$", re.I)

# A computed column, not a bidder: must never enter the price table.
# A column the TAB computed from the other columns.  It is not a bid, and
# admitting one does a specific kind of damage: a synthetic observation sitting
# at the mean of the real bids leaves the median about where it was and pulls
# the spread IN, so the item reads as better agreed than the bidders agreed --
# the same damage as a duplicated letting, from a different cause.  It also
# adds one to n_bidders, which feeds the competition discount.
#
# The pattern used to be anchored on the bare word, so it caught `AVERAGE` and
# missed every real heading in this corpus.  Measured: 226 such rows were in
# the training pool -- `Average Bid` 86, `AVERAGE COST` 65, `Average of Bids`
# 48, `AVERAGE BID` 18, and 9 rows of `Variance (Estimate - Average)`, whose
# "price" is a DIFFERENCE and which survived only where the difference happened
# to be positive, so even the surviving subset is biased.
#
# `AVERAGE COST Engineers OPCC` (16 rows) was caught by ENGINEER_RE and tagged
# is_engineer_estimate, so it never trained -- but it is NOT an OPCC: its
# values are the bidders' mean in 11 of 11 testable rows (E. Bethel's real
# OPCC column is empty).  find_computed_columns below now drops it.
COMPUTED_COL_RE = re.compile(
    r"^\s*(?:the\s+)?"
    # ... and with the bidders named first: 'BIDDER AVERAGE' (Cedar Hill
    # PW18-0020, 30 rows read as a bidder in the 2026-11-19 rebuild), 'Bid
    # Average', "All Bidders' Average".
    r"(?:(?:all\s+)?(?:bidders?'?s?'?|bids?)\s+)?"
    r"(?:averages?|avg\.?|mean|median|low|high|min|max|range|std|std\.?\s*dev|"
    r"variance|varience|%\s*diff|difference|spread|delta)"
    # optional trailing words: "Average BID", "AVERAGE COST", "Average of Bids",
    # "Variance (Estimate - Average)", "Average Unit Price".
    r"(?:\s*(?:of|is|the)\b)?"
    r"(?:[\s\-(),/]*(?:bids?|cost|costs|price|prices|unit\s*price|amount|"
    r"amounts|value|total|totals|estimate|estimates|per\s*unit|each|"
    r"average|averages|low|high|all)\b)*"
    r"[\s\-(),/.]*$", re.I)


# Mailing addresses sit directly under bidder names in several tabs; never a name.
ADDRESS_RE = re.compile(
    r"^\s*(p\s*\.?\s*o\s*\.?\s*box\b|\d+\s)|,\s*[A-Z]{2}\s*\d{5}|"
    r"\b\d+\s+[\w.]+\s+(dr|rd|blvd|st|ave|hwy|ln|trl|ste|suite|pkwy|cir|ct|way|pl)\b\.?",
    re.I)

# Column/section labels that look like text but are not bidder names.
NONBIDDER_RE = re.compile(
    r"^\s*(base\s*bid|total\s*price|total\s*cost|total|subtotal|as[- ]read|corrected|"
    r"estimated|est\.?\s*qty\.?|quantity|qty|uom|unit|units|description|item|item\s*no\.?|"
    r"line\s*#|bid\s*qty|mfgr|mfgno|additive\s*alternate.*|add\s*alternate.*|alternate.*|"
    r"alt\.?\s*#?\s*\d*|supplier\s*notes|manufacturer.*|price|extended.*|bid\s*no\..*|"
    r"bid\s*tabulation|summary|notes?|"
    # A BID STATUS printed where the company name goes.  Arlington's Lower
    # Johnson Creek pond dredging prints NONRESPONSIVE in four of its bidder
    # columns -- those firms were disqualified -- and the table strategy read
    # the word as the company.  It is not a template placeholder like
    # "BIDDER 1"; it is a real fact about a real bid, and the distinction
    # matters for what to do about it.
    #
    # Rejecting it here is enough, and the reason is the long format: each
    # bidder is its OWN ROW, so a disqualified column's rows drop while every
    # other bidder's price for the same item stays.  Nothing is lost but the
    # void bid, which was never a price.
    #
    # It also repairs the strategy choice for free.  read_pdf_best prefers the
    # extraction with bidders over the one without; with these words counted as
    # names, the table sheets looked like they had four bidders and won, and
    # the coordinate sheet -- which recovered 83 rows and the two RESPONSIVE
    # firms, Austin Filter Systems and The Fain Group -- lost. Once the words
    # stop counting, the existing preference picks the coordinate sheet itself.
    r"non[\s-]?responsive|non[\s-]?responsible|no\s*bid|did\s*not\s*bid|"
    r"disqualified|withdrawn|void|rejected|incomplete\s*bid)\s*$", re.I)

# ---- caption vocabulary of the price PAIR ----------------------------------
# A pair is only ever formed from a price caption IMMEDIATELY followed by a
# total caption (detect_price_pairs), so a word added here can only open a pair
# where it sits right after a unit-price column.  The 2026-11-19 zero-row census
# found whole templates lost for want of one spelling, each with item rows and
# every bidder's prices on the page:
#   'Unit Price | Subtotal'       Mesquite 2021-22 annual concrete tabs (5 lettings)
#   'UNIT COST | SUBTOTAL COST'   Frisco 2510-007 Dallas Parkway Ph 5 (1,158 cells)
#   'UNIT PRICE | BID TOTAL'      Rowlett 2022-07 Miller Rd paving/drainage
#   'Unit Price | Bid Value'      the 'Project Item Information' template (Keller
#                                 26-743, Mansfield 25-6447, NRH 6473, Fort Worth)
#   'Unit Price Bid | Amount Bid' Coppell 2025-8298 / 2026-0038
#   'UNIT $ | TOTAL $'            Coppell 2023-7379, Hickory Creek BID2024-03
#   'UNIT PRICE | TOTAL ITEM COST' McKinney 22-0149 (illumination, 7 bidders)
#   'UNIT PRICE | BID ESTIMATE'   Halff's split-box tabs (Seagoville PW2501): the
#                                 bidder's bid quantity x unit price, per bidder
# (a bare 'Cost' only completes a header: see detect_price_pairs)
# 'TOTAL UNIT PRICE' (Dallas County) is deliberately NOT a price caption: Farmers
# Branch prints 'Unit Price | Total Unit Price | Total' where the middle cell is
# one bidder's 'Total' run into the next one's 'Unit Price', and as a price
# caption it would pair with the wrong 'Total' and shift every column.
PRICE_HDR = re.compile(r"^\s*(unit\s*price|unit\s*cost|unit|price|bid\s*unit\s*price|"
                       r"unit\s*price\s*bid|unit\s*bid\s*price|unit\s*\$)\s*$", re.I)
TOTAL_HDR = re.compile(
    r"^\s*(total|total\s*cost|total\s*amount|total\s*price|extended|extended\s*cost|"
    r"extended\s*price|unit\s*total|amount|item\s*total|item\s*cost|line\s*total|"
    r"bid\s*amount|total\s*bid|extension|extended\s*amount|"
    r"sub-?\s*total(?:\s*(?:cost|price|amount))?|bid\s*total|bid\s*value|amount\s*bid|"
    r"total\s*\$|total\s*item\s*cost|bid\s*estimate)\s*$", re.I)
ITEM_HDR = re.compile(r"item|line\s*#|line\s*no", re.I)
# The description header comes in two strengths and they must not be treated
# alike.  "DESCRIPTION" is unambiguous.  A bare "ITEM"/"ITEMS"/"BID ITEMS" is a
# FALLBACK for tabs whose description column is headed "Bid Items" with no
# separate DESCRIPTION column -- but it also matches the plain "ITEM" column of
# a normal "ITEM | DESCRIPTION | UNIT | QTY" header.  When it did, detect_meta_cols
# bound desc to the item column, locked it (first hit wins), and never reached the
# real DESCRIPTION column, so every description read back as an item number.
# Measured blast radius: 17,503-23,545 rows across 158 projects and 7 owners,
# which then scored item_family='other' -> constr_share ~ 0 ->
# project_kind='non_construction' -> 41 genuine construction projects dropped
# out of price_reference entirely.  Keep both patterns, but let the strong one win.
# A bare "DESC" is an unambiguous description caption too, and r"descri" does
# not match it -- which left "ITEM | DESC | UOM | QTY" binding desc to the item
# column, the very failure this split exists to prevent.  parse_coords.find_header
# has always accepted DESCRIPTION / ITEMS / DESC; keep the two in step.
DESC_HDR_STRONG = re.compile(r"descri|^\s*desc\.?\s*$", re.I)
DESC_HDR_WEAK = re.compile(r"^\s*(bid\s*)?items?\s*$", re.I)
DESC_HDR = re.compile(r"descri|^\s*(bid\s*)?items?\s*$", re.I)  # kept for callers
UOM_HDR = re.compile(r"^\s*(uom|unit|units|unit\s*of\s*measure)\s*$", re.I)
# (round 11, .32) more spellings of the unit-of-measure caption: 'U/M' (Hickory Creek BID2024-03, Coppell
# 2023-7379: every row of both read without a unit), 'U.O.M.', 'Units of Measure', 'Unit Measure', and a
# bare 'Measure' (Collin County's 'Quantity | Measure | Unit Cost' tabs).  Matched as a whole cell, like
# UOM_HDR, and only where UOM_HDR finds no unit caption (detect_meta_cols).
UOM_HDR_MORE = re.compile(r"^\s*(?:u\s*[/.]\s*m\.?|u\s*[/.]\s*o\s*[/.]\s*m\.?|uom\.|units\s*of\s*measure(?:ment)?|"
                          r"unit\s*of\s*measurement|unit\s*measure|measure|meas\.)\s*$", re.I)
# "QUANTITIES" (plural) is a real header spelling and r"quantity" misses it.
QTY_HDR = re.compile(r"qty|quantit(?:y|ies)", re.I)

# 'Bid Alternate' is Farmers Branch's word order for 'Alternate Bid' (Bids
# 25-17, 26-02, 26-20 all use it); without it the alternate block read as base.
# 'ALT B:' / 'ALT-A:' -- an alternate LETTERED rather than numbered (Cedar
# Hill Complete Streets 2A: 'ALT-A: EDC PARKING LOT', 'ALT B: BROAD ST ...').
SECTION_RE = re.compile(
    r"^\s*(base\s*bid|additive\s*alternate|add\s*alternate|alternate|alt\.?\s*#?\s*\d+|"
    r"alt\.?\s*[#\-]?\s*[a-z]\b|"
    r"bid\s*alternates?\b|"
    r"deductive\s*alternate|site\s*\d+|part\s*[a-z0-9]+|group\s*[a-z0-9]+)", re.I)

# ---- a banner is a LABEL, not a sentence -----------------------------------
# SECTION_RE matches a PREFIX, so a price-less NOTE that merely begins with a
# section word opened a section: 'Bid alternates are priced on sheet 3 and are
# not part of this tab' above the base items made every base item after it an
# alternate, and the base bid disappeared.  A banner is the section word,
# optionally qualified ('Bid', 'Items', 'Schedule', 'Option', 'Total'),
# optionally numbered or lettered, and then nothing, a separator and a title
# (':', '-', '(', '+', '/', ','), or -- after a number -- a title.  Every
# banner the corpus prints has that shape: BASE BID, Bid Alternate, ALTERNATE
# BID ITEMS, Add Alternate # 1, ALTERNATE #1 PAVING ITEMS, BASE BID A -
# SECTION I - MISC., Alternate 1: Bowser Road & Windsong Trail, BID ALTERNATE
# #1 (5 ITEMS), Base Bid:, BASE BID + Alt #1, GROUP 1: TOTAL.  A sentence goes
# on in words after the section word, and is refused.
_SEC_KW = (r"(?:base\s*bids?|(?:additive|add|deductive|deduct)\s*alternates?|"
           r"bid\s*alternates?|alternates?|alt\.?|site|part|group)")
_SEC_QUAL = (r"(?:bids?|items?|schedules?|sections?|options?|deduct|additive|"
             r"sub\s*-?\s*totals?|totals?)")
BANNER_RE = re.compile(
    r"^\W*" + _SEC_KW + r"\b(?:\s+" + _SEC_QUAL + r"\b)*"
    r"(?:\s*(?:#|no\.|no\b|number\b)?\s*(?:\d{1,3}[a-z]?|[ivx]{1,5}|[a-z])\b"
    r"(?:\s+\S.*)?)?"
    r"\s*(?:[:\-(+/,].*)?$", re.I)


# (round 11, .32) the words of a NUMBERED group heading that open a section (rows_from_grid): the section
# word alone, numbered or lettered, with at most a title after ':' or '-' -- parse_coords.SECTION_BANNER_RE.
_NUMBERED_BANNER_RE = re.compile(
    r"^\W*(?:base\s+bid(?:\s+items?)?|(?:bid\s+|add(?:itive)?\s+|deduct(?:ive)?\s+)?alternates?"
    r"(?:\s+bid)?(?:\s*(?:#|no\.?)?\s*(?:\d{1,2}|[a-z]|[ivx]{1,4})\b)?(?:\s*[:\-].{0,60})?)\W*$", re.I)


def _one_edit_apart(a, b):
    """At most one insertion, deletion, substitution or adjacent swap."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    i = 0
    while i < min(la, lb) and a[i] == b[i]:
        i += 1
    if la == lb:
        return (a[i + 1:] == b[i + 1:] or
                (i + 1 < la and a[i] == b[i + 1] and a[i + 1] == b[i] and a[i + 2:] == b[i + 2:]))
    return a[i + 1:] == b[i:] if la > lb else a[i:] == b[i + 1:]


def _fix_alternate_typo(s):
    """A one-letter slip in 'alternate' -- North Richland Hills Bid 26-001
    prints its alternate as 'ALTERNAE BID #1' -- read as the word itself, so
    the section rules see it.  'Alternative' is not a slip (three edits)."""
    def fix(m):
        w = m.group(0)
        lw = w.lower()
        if lw in ("alternate", "alternates"):
            return w
        for t in ("alternate", "alternates"):
            if _one_edit_apart(lw, t):
                return t.upper() if w.isupper() else t.capitalize()
        return w
    return re.sub(r"\b[Aa][Ll][Tt][A-Za-z]{4,8}\b", fix, s or "")


# ... and two shapes a banner also takes (parser round 3).  A NUMBERED
# section whose title is itself a banner: NRH RFB 24-021 opens its alternate
# with 'SECTION VI - ALTERNATE BID #1' after 'SECTION I - GENERAL AND
# REMOVALS' .. 'SECTION V - CONTINGENCY', so the alternate's item A-1 stayed in
# section V.  And two banners in one cell, the block's caption over the first
# block's own: Cedar Hill Complete Streets 2A prints 'ALTERNATE ITEMS' over
# 'ALT-A: EDC PARKING LOT' in one merged cell, so ALT-A-1 and ALT-B-1 were read
# as base bid ($69,760 on the low bidder).  A numbered title that is not a
# banner ('SECTION I - GENERAL AND REMOVALS') still opens nothing here.
_NUMBERED_SECTION_RE = re.compile(
    r"^\s*(?:section|part|division|schedule)\s+(?:no\.?\s*)?(?:[ivxlc]{1,6}|\d{1,3}[a-z]?)"
    r"\s*[-:.\u2013]\s*(?P<title>\S.*)$", re.I)

# An alternate may be NAMED by its ordinal word: Cedar Hill PW23-0004 titles
# its two alternate tables 'FIRST ADD ALTERNATE' and 'SECOND ADD ALTERNATE'.
# The ordinal is passed over (only in front of an alternate word) and the
# banner judged on the rest; the label keeps it.
_ORDINAL_ALT_RE = re.compile(
    r"^\W*(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"\d{1,2}(?:st|nd|rd|th))\s+(?=(?:(?:additive|add|deductive|deduct|bid)\s+)?alternat)",
    re.I)


_ALT_IN_SECTION_TITLE_RE = re.compile(r"\b(?:(?:add(?:itive)?|deduct(?:ive)?|bid)\s+)?alternates?\b", re.I)


def section_banner(text):
    """The section a price-less banner opens -- 'BID ALTERNATE #1' -- or ''."""
    s = _fix_alternate_typo(txt(text))
    k = _ORDINAL_ALT_RE.sub("", s)
    if k and len(k) < 120 and SECTION_RE.match(k) and BANNER_RE.match(k):
        return s.upper()[:60]
    m = _NUMBERED_SECTION_RE.match(s or "")
    if s and len(s) < 120 and m and section_banner(m.group("title")):
        return s.upper()[:60]
    # A numbered section whose TITLE names an alternate anywhere, not only at
    # its start: Dallas County's Riverfront Blvd (2024) prints its add
    # alternates as 'SCHEDULE 13 -- LANDSCAPE AND IRRIGATION ADD ALTERNATE L1'
    # .. 'SCHEDULE 21 -- DRAINAGE ALTERNATE 2' after the base 'TOTAL BID:', and
    # all nine were read as base bid (+$4.8M on the low bidder, the low bid
    # 4.8% high; tail audit 2026-11-20).  A title that also says BASE BID is
    # left alone.  The label keeps an 'ALT' word inside the 60 characters
    # build_line_items' role rule reads.
    if (s and len(s) < 120 and m and _ALT_IN_SECTION_TITLE_RE.search(m.group("title"))
            and not re.search(r"\bbase\s+bid", m.group("title"), re.I)):
        lab = s.upper()
        return lab[:60] if re.search(r"\balt", lab[:60], re.I) else ("ALT " + lab)[:60]
    if s and len(s) < 120 and SECTION_RE.match(s):
        for sp in re.finditer(r"\s+", s):
            head, tail = s[:sp.start()], s[sp.end():]
            if (BANNER_RE.match(head) and SECTION_RE.match(tail) and BANNER_RE.match(tail)):
                return s.upper()[:60]
    return ""


# ---- an alternate banner glued onto the first item of its block -----------
# When a table loses the rule under a banner row, the banner becomes the first
# LINE of the next item's description: NRH Bid 26-001 prints 'ALTERNAE BID
# #1' over its four alternate items and the table reads item 1 as 'ALTERNAE
# BID #1 / 6 Inch Thick Flex Base' -- a PRICED row, which the banner test
# never sees, so the alternate stayed in the base bid (+$294,147 on the low
# bidder).  A priced row whose description OPENS with an unmistakable
# alternate caption -- the word with an explicit '#' / 'No.' number, a
# one-letter slip in it allowed -- opens that alternate as a banner row
# would.  ('Alternate 8 inch PVC' has no '#' / 'No.' and is left alone.)
GLUED_ALT_RE = re.compile(
    r"^\s*(?P<banner>(?:(?:additive|add|deductive|deduct|bid)\s+)?alternates?"
    r"(?:\s+bid)?\s*(?:#|no\.|number)\s*\d{1,2}[a-z]?)\b", re.I)

# ---- ... and the BASE BID banner glued onto item 1 ---------------------------
# The same loss for the base banner.  Frisco's tabs prepared by Quiddity (3rd &
# Maple 2024, Research Rd 2024) print 'BASE BID' on the line above item 1 in
# the description cell, so the table reads item 1 as 'BASE BID Mobilization
# (5% Max of Base)' -- a PRICED row -- and build_line_items' aggregate filter (a
# description opening 'base bid' is a total) dropped it: every bidder lost its
# mobilization ($30,000-$90,809), the low bid read 4.6-5.0% short (tail audit
# 2026-11-20).  A priced row with a unit or a quantity whose description opens
# with the banner and goes on in an item's words keeps the words and opens the
# base section.  'BASE BID TOTAL', 'Base Bid Amount', 'Base Bid + Alt 1',
# 'Base Bid Items' alone are not items and are left to the rules that drop them.
GLUED_BASE_RE = re.compile(
    r"^\s*(?P<banner>base\s+bid(?:\s+items?)?)\s*[:\-\u2013]?\s+"
    r"(?P<rest>(?!(?:sub\s*-?\s*)?totals?\b|amounts?\b|bids?\b|prices?\b|with\b|plus\b|"
    r"and\b|items?\b|schedule\b|section\b|alt)[A-Za-z(].*)$", re.I)

DATE_NUM = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
# (round 9, .30) A month name in ANY case, or abbreviated.  The old pattern took only "June 6,
# 2024": capitals ("BID OPENING: JULY 8, 2026", "BID OPENING 2:00 PM, THURSDAY, SEPTEMBER 2, 2021")
# and "Sept. 2, 2021" were no date at all, so the tab fell back to a council meeting date printed in
# Title Case two months later, or to its bid number's year (YYYY-01-01).  The month word must be
# one of MONTHS (full or three-letter, "sept"), so "Item 12, 2024" is still no date.
DATE_TXT = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})(?!\d)")
MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS["sept"] = 9


def txt(v):
    if v is None:
        return ""
    s = unicodedata.normalize("NFKC", str(v))
    for bad, good in (("‐", "-"), ("‑", "-"), ("–", "-"), ("—", "-"),
                      ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'")):
        s = s.replace(bad, good)
    return re.sub(r"\s+", " ", s).strip()


NUM_STATS = Counter()


def num(v):
    """Parse a money/qty cell -> float or None. Handles '$ 1 51,000.00' PDF artifacts.

    Gluing digits across whitespace is DELIBERATE: PDFs split a single number
    into several text runs, and refusing to rejoin them loses real prices.

    It was briefly changed to reject any cell holding more than one
    digit-bearing token, on a report that this pipeline had invented unit
    prices of 1,417.25 and 1,132.42 for Briar Hill (Bid 26020).  That premise
    was FALSE and the change is reverted.  Verified directly against the source:
    both values, and their extended amounts 51,021.00 and 40,767.12, appear on
    page 157 as item 122 "Concrete Channel Grade Control Walls", 36 CY --
    1,417.25 x 36 = 51,021.00 and 1,132.42 x 36 = 40,767.12, both exact.  The
    real defect there is MIS-ATTRIBUTION (item 122's true prices carrying item
    123's gabion description, with quantity lost), not fabrication.

    The lesson worth keeping: the guard against a glued-together wrong value is
    not refusing to glue, it is the arithmetic check that already exists
    (quantity x unit_price == printed extended, `ext_mismatch`).  A spuriously
    glued number fails it; a legitimately rejoined one passes.  Existence of a
    value in the source text is the WEAKER test -- it cannot tell a real price
    that was mis-filed from one that was concatenated -- so audit with the
    arithmetic, not with a string search.

    NUM_STATS counts multi-token cells so the exposure stays visible without
    discarding anything.
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = txt(v)
    if not s:
        return None
    if len([t for t in re.split(r"\s+", s.strip())
            if any(c.isdigit() for c in t)]) > 1:
        NUM_STATS["multi_token_cells_glued"] += 1
    neg = s.startswith("(") and s.endswith(")")
    s = s.replace("$", "").replace(",", "").replace("(", "").replace(")", "").replace(" ", "")
    if s in ("-", "--", "", ".", "n/a", "na"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return -f if neg else f


def norm_unit(v):
    s = txt(v).lower().rstrip(".")
    if not s:
        return ""
    if s in UNIT_MAP:
        return UNIT_MAP[s]
    s2 = re.sub(r"[^a-z/ ]", "", s).strip()
    if s2 in UNIT_MAP:
        return UNIT_MAP[s2]
    # A unit spelled out with its code in parentheses -- 'THOUSAND GALLONS
    # (TGL)', 'CUBIC YARD (CY)'.  Neither the whole string nor its letters-only
    # form is a key, so the unit read as unknown and the row as unit_suspect.
    # The text OUTSIDE the parentheses is the unit whenever it is one: a
    # parenthetical is as often a CONVERSION as a code -- 'MG (1000 GAL)',
    # 'TON (2000 LB)', 'CY (27 CF)', 'AC (43,560 SF)', 'SY (9 SF)',
    # 'MO (30 DAYS)', 'DAY (8 HR)' -- and trying the parenthetical first read
    # each of those as the unit it converts INTO, a 1,000x / 2,000x / 27x
    # error in every price per unit.  So the outside decides; the parenthetical
    # is read only when the outside is not a unit ('PIPE (LF)'), and a
    # parenthetical that is not one either ('LS (SEE NOTE 3)') falls through
    # to the raw string.  'THOUSAND GALLONS (TGL)' reads MG either way.
    m = re.match(r"^(.*?)\s*\(\s*([^()]{1,16}?)\s*\)\s*$", s)
    if m:
        for part in (m.group(1), m.group(2)):
            p = part.strip().rstrip(".")
            if p in UNIT_MAP:
                return UNIT_MAP[p]
            p2 = re.sub(r"[^a-z/ ]", "", p).strip()
            if p2 in UNIT_MAP:
                return UNIT_MAP[p2]
    # A unit written as a RATE -- 'PER LUMP SUM', 'PER SQUARE YARD', 'PER TON'
    # (Richardson Bid 35-25), '$ Per SY' (Mansfield 22-4816).  No row in the
    # 2026-11-19 line_items carries this form: every file that prints it was
    # rejected whole by read_pdf_best's unit gate, so it changes no parsed row.
    # Only a known unit after the 'per' counts ('Per truck' stays as printed).
    m = re.match(r"^\$?\s*per\s+(.+)$", s)
    if m:
        u = norm_unit(m.group(1))
        if u in KNOWN_UNITS:
            return u
    # ONE stray letter in front of a unit -- the last glyph of a description
    # that overflows into the unit cell, shown cut at the cell's edge (round 3:
    # Chalk Hill Trail's item 7767 'A ALW', the low bidder's $50,000 allowance
    # left the panel as unit_suspect; 'N LF', 'P SY', 'Y EA' in five more tabs).
    m = re.match(r"^[a-z]\s+(\S.*)$", s)
    if m:
        u = norm_unit(m.group(1))
        if u in KNOWN_UNITS:
            return u
    return txt(v).upper()


# ---- an ambiguous unit the row's own words resolve -------------------------
# A bare 'YD' / 'YARD' is a cubic or a square yard, a bare 'SQ' a square foot,
# a square yard or a roofing square, so UNIT_MAP keeps none of them and the
# row stays unit_suspect.  The row can say which: Lewisville 25-4410 prints
# 'Yard' for '#0-7 Remove 4 inch to 5 inch concrete sidewalk 0-50 s.y.' (22
# rows, 11 bidders).  Read only from an explicit square/cubic yard or square
# foot wording in the description, and only when it names exactly one.
_AMBIG_UNIT_RE = re.compile(r"^\s*(?:per\s+)?(?:yds?|yards?|sq)\s*\.?\s*$", re.I)
_DESC_UNIT_RES = (
    ("SY", re.compile(r"\bs\.\s?y\.|\bsq\.?\s*yds?\b|\bsquare\s+yards?\b", re.I)),
    ("CY", re.compile(r"\bc\.\s?y\.|\bcu\.?\s*yds?\b|\bcubic\s+yards?\b", re.I)),
    ("SF", re.compile(r"\bs\.\s?f\.|\bsq\.?\s*f(?:ee)?t\b|\bsquare\s+f(?:oo|ee)t\b", re.I)),
)


def unit_from_description(unit_raw, desc):
    """The unit a bare 'YD' / 'YARD' / 'SQ' stands for when the description
    names it ('... sidewalk 0-50 s.y.'), else ''."""
    if not _AMBIG_UNIT_RE.match(unit_raw or ""):
        return ""
    said = {u for u, rx in _DESC_UNIT_RES if rx.search(desc or "")}
    if len(said) != 1:
        return ""
    u = said.pop()
    # a yard is never a square foot; a bare 'SQ' is never a cubic yard
    if re.search(r"y", unit_raw, re.I) and u == "SF":
        return ""
    if re.search(r"sq", unit_raw, re.I) and u == "CY":
        return ""
    return u


# A caption printed in front of every firm: 'BID OF Atkins Bros. Equip. Co.,
# Inc.' (55 columns in the 2026-11-19 new files: Murphy, Rockwall).  Left on,
# the firm is two bidders downstream ('bidofatkins...' never joins 'atkins...').
# 'LOW BID' / 'Low Bidder' is NOT stripped here: it is the owner's statement of
# rank, read by bidder_identity.rank_of, which removes it itself.
_BID_OF_RE = re.compile(r"^\s*bid\s+(?:of|from|by)\s*[:\-]?\s+(?=\S{2})", re.I)


def canon_bidder(name):
    name = _BID_OF_RE.sub("", txt(name))
    s = txt(name)
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\.com\b", " ", s, flags=re.I)
    s = s.lower()
    s = re.sub(r"[,.&']", " ", s)
    s = re.sub(SUFFIX_RX, " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return BIDDER_ALIASES.get(s, txt(name))


def norm_desc(d):
    s = txt(d).lower()
    s = s.replace('"', " in ").replace("''", " in ")
    s = re.sub(r"\binch(es)?\b", " in ", s)
    s = re.sub(r"\brem\.?\b", "remove", s)
    s = re.sub(r"\bdisp\.?\b", "dispose", s)
    s = re.sub(r"\breinf\.?\b", "reinforced", s)
    s = re.sub(r"\bconc\.?\b", "concrete", s)
    s = re.sub(r"\basph\.?\b", "asphalt", s)
    s = re.sub(r"\bpvmt\.?\b", "pavement", s)
    # TxDOT truncates item names hard ("REMOV STR (PIPE)", "EXCAV (ROADWAY)",
    # "MTL W-BEAM GD FEN", "RC PIPE (CL III)"). Expanding the abbreviations here
    # fixes the vocabulary once for every classification rule downstream.
    for pat, rep in (
        (r"\bremov\b", "remove"), (r"\bexcav\b", "excavation"),
        (r"\bmtl\b", "metal"), (r"\bgd fen\b", "guard fence"),
        (r"\bstr\b", "structure"), (r"\bsler\b", "sealer"),
        (r"\brc pipe\b", "rcp"), (r"\bcl\b", "class"),
        (r"\bfurn\b", "furnish"), (r"\binstl\b", "install"),
        (r"\bfdn\b", "foundation"), (r"\bshldr\b", "shoulder"),
        (r"\bexist\b", "existing"), (r"\bagg\b", "aggregate"),
        (r"\bmbr\b", "member"), (r"\bsdwlk\b", "sidewalk"),
        (r"\bdrnge\b", "drainage"), (r"\bmanh\b", "manhole"),
        (r"\bbkfl\b", "backfill"), (r"\bcem\b", "cement"),
        (r"\bstabil\b", "stabilized"), (r"\bsurf\b", "surface"),
    ):
        s = re.sub(pat, rep, s)
    s = re.sub(r"[^a-z0-9 /]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Tier 1 = the bid opening/closing event itself (what we want to date the prices by).
# Tier 2 = weaker signals (advertised, issued, received) used only as a fallback.
BID_DATE_T1 = re.compile(
    r"bids?\s*open|opened|bid\s*due|due\s*date|close\s*date|closing|bid\s*opening|"
    r"solicitation\s*due|bids?\s*received|tabulat", re.I)
BID_DATE_T2 = re.compile(r"issue\s*date|received|advertis|addend|date|"
                         # (round 9, .30) the opening line of a tab that names no event: a weekday
                         # ("Thursday, May 19, 2022 @ 11:00 A.M."), a clock time ("2:00 PM on Monday,
                         # August 11, 2025") or the engineer's "Certified on: June 6, 2024"
                         r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|"
                         # (an opening is set on the quarter hour; "4:59 PM", "11:18 AM" or a time with
                         # seconds, "12:05:04 PM", is a print / plot stamp)
                         r"(?<![:\d])\d{1,2}:(?:00|15|30|45)(?!:\d)\s*[ap]\.?\s?m\b|\bcertif\w*\s+(?:on|date)\b", re.I)
# A 'date' line that dates the WORK, not the bid (parser round 3): Tarrant
# County F2025208 (Off-System Bridge Repairs) prints only each bidder's
# 'Earliest Possible Start Date 11/2/2025 12/1/2025 11/3/2025', and the latest
# of them, 2025-12-01, became the bid date -- three weeks after the
# 2025-11-11 award.  Such a line is no weak bid date (a line that also names
# the opening, BID_DATE_T1, still counts).
NOT_BID_DATE_RE = re.compile(
    r"start(?:ing)?\s*date|date\s*(?:of|to)\s*start|completion\s*date|"
    r"notice\s*to\s*proceed|substantial(?:ly)?\s*complet|"
    # (round 9) a print or plot stamp is no bid date: "Printed ...", a page footer "Page 1 of 12
    # 6/27/2025 4:59 PM" (a day after the opening), a CAD plot "5/19/2022 12:05:04 PM ...\EXH-PLAN.dgn"
    r"\bprint(?:ed)?\b|\bgenerated\b|\bpage\s+\d+\s+of\s+\d+\b|\.(?:dgn|dwg|dxf|xlsx?|docx?|pdf)\b|"
    r"\b[a-z]:\\", re.I)


def _dates_in(s):
    out = []
    for m in DATE_NUM.finditer(s):
        mm, dd, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31 and 2000 <= yy <= 2035:
            out.append("%04d-%02d-%02d" % (yy, mm, dd))
    for m in DATE_TXT.finditer(s):
        mm = MONTHS.get(m.group(1).lower())
        if mm:
            dd, yy = int(m.group(2)), int(m.group(3))
            if 1 <= dd <= 31 and 2000 <= yy <= 2035:
                out.append("%04d-%02d-%02d" % (yy, mm, dd))
    return out


def find_dates(strings):
    """Return (bid_date, source, all dates seen).

    Strings must be whole ROWS, not single cells: spreadsheets routinely put the
    label ("Solicitation Due Date:") and the value ("6/16/2026 at 2:00pm") in
    adjacent cells, so per-cell scanning finds the date with no context.
    Where several opening dates appear (an addendum extended the deadline) the
    LATEST is the real one.
    """
    t1, t1_tab, t2, every = [], [], [], []
    for s in strings:
        ds = _dates_in(s)
        if not ds:
            continue
        every.extend(ds)
        if BID_DATE_T1.search(s):
            # A line that says only 'tabulation' dates the TAB -- often the
            # day it was printed, in the page footer beside the workbook's
            # name ('6/19/2023 Page 7 of 14 Day-Miar-Bid-Bid-Tabulation-
            # 20230619.xlsx' under 'Bid Opening Date: June 14, 2023', Mansfield
            # 23-5444).  It counts only where no line names the opening
            # itself (_PAGE_OPENING_RE) -- parser round 3.
            (t1 if _PAGE_OPENING_RE.search(s) else t1_tab).extend(ds)
        elif BID_DATE_T2.search(s) and not NOT_BID_DATE_RE.search(s):
            t2.extend(ds)
    # Taking the LATEST candidate is right for ONE solicitation -- an addendum
    # that extends the deadline makes the later date the real one.  It is wrong
    # for a council AGENDA PACKET, which bundles many unrelated documents: the
    # latest opening-ish date in a 170-page bundle belongs to some other item,
    # or to a later tabulation or award memo.
    #
    # Measured: 115 files hold T1 candidates spanning more than 60 days, 95 of
    # them spanning more than a YEAR.  Grand Prairie's packets are the extreme
    # case -- Kirby Creek has 15 distinct dates spanning 8,353 days.  Verified
    # damage: Dry Branch Channel Slope Reconstruction was dated 2024-04-30
    # against a true bid opening of 2023-11-13, which puts a 2023 letting into
    # 2024 and therefore into the wrong inflation year.
    #
    # The real fix is to resolve the date PER SECTION, from the nearest
    # preceding "BID OPENING" header above each table.  Until that exists, a
    # wide spread is marked in the SOURCE rather than silently trusted: the
    # downstream `date_precision` guard tests for exactly "bid_open_or_due", so
    # this suffix automatically keeps these rows out of the escalation index
    # while leaving their prices usable for everything date-insensitive.
    def _span_days(ds):
        try:
            xs = sorted({d[:10] for d in ds})
            if len(xs) < 2:
                return 0
            import datetime
            a = datetime.date.fromisoformat(xs[0])
            b = datetime.date.fromisoformat(xs[-1])
            return (b - a).days
        except Exception:
            return 0

    # A bid cannot open in the future, so a future candidate is something else
    # the document happens to mention -- a contract end date, a warranty expiry,
    # a debt-service schedule.  Combined with "take the latest", such a date
    # always wins.  Measured: 134 rows across 2 collin_county files, one dated
    # 2028-12-31 from a maintenance contract's end date (102 rows parked in a
    # year that does not exist yet).  Dropping them lets the date fall back to a
    # weaker but real tier rather than staying wrong -- a graded fallback, never
    # an empty date, because no date at all pushes the file into unknown_date
    # and that is worse than an imperfect one.
    import datetime as _dt
    _today = _dt.date.today().isoformat()
    if not [x for x in t1 if x[:10] <= _today]:
        t1 = t1 + t1_tab
    t1 = [x for x in t1 if x[:10] <= _today]
    t2 = [x for x in t2 if x[:10] <= _today]

    AMBIG_DAYS = 60
    if t1:
        suffix = "_ambiguous_span" if _span_days(t1) > AMBIG_DAYS else ""
        return max(t1), "bid_open_or_due" + suffix, sorted(set(every))
    if t2:
        suffix = "_ambiguous_span" if _span_days(t2) > AMBIG_DAYS else ""
        return max(t2), "weak_issue_or_received" + suffix, sorted(set(every))
    return "", "MISSING", sorted(set(every))

# ----------------------------------------------------------------- core parse


def merged_price_total_caption(cell):
    """'UNIT TOTAL PRICE AMOUNT' -- the two-line captions 'UNIT PRICE' and
    'TOTAL AMOUNT' of two adjacent columns, read as ONE cell when the table
    lost the rule between them (line by line: UNIT TOTAL / PRICE AMOUNT) --
    or the same two captions side by side ('UNIT PRICE TOTAL COST')."""
    w = txt(cell).split()
    # line-interleaved: line 1 holds the first word of each caption, line 2
    # the second ('UNIT TOTAL / PRICE AMOUNT', 'Unit Total / Price')
    if (len(w) == 4 and PRICE_HDR.match(w[0] + " " + w[2])
            and TOTAL_HDR.match(w[1] + " " + w[3])):
        return True
    if len(w) == 3 and PRICE_HDR.match(w[0] + " " + w[2]) and TOTAL_HDR.match(w[1]):
        return True
    # side by side ('UNIT PRICE TOTAL COST', 'UNITCOST TOTAL')
    for k in (1, 2):
        if (0 < k < len(w) and PRICE_HDR.match(" ".join(w[:k]))
                and TOTAL_HDR.match(" ".join(w[k:]))):
            return True
    return False


# The total captions added 2026-11-19 pair only with an EXPLICIT price
# caption, never with a bare 'UNIT': that word is as often the unit-of-measure
# column.  Richardson 86-23 (Cottonwood Park pedestrian bridge) heads its
# names row 'ITEM NO. | DESCRIPTION | UNIT | BID TOTAL | Dean Construction ...',
# where 'BID TOTAL' captions the QUANTITY column; read as a pair, the names
# row became a one-pair header and all 133 priced rows of the letting were
# lost.  The captions that were already in TOTAL_HDR keep their old behaviour.
_TOTAL_HDR_ADDED = re.compile(
    r"^\s*(sub-?\s*total(?:\s*(?:cost|price|amount))?|bid\s*total|bid\s*value|amount\s*bid|"
    r"total\s*\$|total\s*item\s*cost|bid\s*estimate)\s*$", re.I)
_BARE_UNIT_HDR = re.compile(r"^\s*unit\s*$", re.I)
# A bare 'Cost' is no total caption of its own (see detect_price_pairs).
_BARE_COST_HDR = re.compile(r"^\s*cost\s*$", re.I)
_EXPLICIT_PRICE_HDR = re.compile(
    r"^\s*(unit\s*price|unit\s*cost|bid\s*unit\s*price|unit\s*price\s*bid|unit\s*bid\s*price)\s*$",
    re.I)


def _is_price_pair(a, b):
    return bool(PRICE_HDR.match(a) and TOTAL_HDR.match(b)
                and not (_BARE_UNIT_HDR.match(a) and _TOTAL_HDR_ADDED.match(b)))


def detect_price_pairs(header_cells):
    pairs = []
    for i in range(len(header_cells) - 1):
        if _is_price_pair(header_cells[i], header_cells[i + 1]):
            pairs.append((i, i + 1))
    # ---- a bidder column whose two captions merged into one cell ----------
    # North Richland Hills Bid 26-001 heads its first bidder (DDM, the low
    # bid) 'UNIT TOTAL / PRICE AMOUNT' in ONE cell with an empty cell beside
    # it, while every other bidder has 'UNIT PRICE' | 'TOTAL AMOUNT'; the data
    # rows still put the unit price under the merged cell and the extension
    # beside it.  Read only where the row already holds ordinary pairs -- the
    # merged caption then completes a header that was found, it never makes
    # a header row of its own -- and only into an empty right-hand cell.
    if pairs:
        taken = {c for p in pairs for c in p}
        for i in range(len(header_cells) - 1):
            if (i not in taken and (i + 1) not in taken and not header_cells[i + 1]
                    and merged_price_total_caption(header_cells[i])):
                pairs.append((i, i + 1))
                taken.update((i, i + 1))
            # ... and a bare 'Cost' after an explicit unit-price caption, in a row
            # that already holds ordinary pairs: NRH RFB 24-021 heads bidders 2
            # and 4 of its five 'Unit Price | Cost' (the others 'Unit Price | Item
            # Cost'), and both were lost.  Never a header on its own: Grand
            # Prairie's Kirby Creek packet has a cost-participation table 'UNIT
            # PRICE | COST', Rowlett's tank tab 'UNIT / PRICE | COST' captions.
            elif (i not in taken and (i + 1) not in taken
                  and _EXPLICIT_PRICE_HDR.match(header_cells[i])
                  and _BARE_COST_HDR.match(header_cells[i + 1])):
                pairs.append((i, i + 1))
                taken.update((i, i + 1))
        pairs.sort()
    # ---- a price caption spanning two columns ------------------------------
    # North Richland Hills 6222 gives every bidder THREE columns, 'Unit Bid
    # Price | (blank) | Amount Bid': the price caption is merged over two
    # columns, the price sits under its first half and the extension two
    # columns on.  No adjacent pair exists in such a row, so it was no header.
    # Read only then, only for a multi-word price caption (never a bare
    # 'Unit', which is as often the UOM column), and only as a SERIES of two or
    # more such blocks -- one bidder's gap is not a template.
    if not pairs:
        gapped = [(i, i + 2) for i in range(len(header_cells) - 2)
                  if len(header_cells[i].split()) >= 2 and PRICE_HDR.match(header_cells[i])
                  and not header_cells[i + 1] and TOTAL_HDR.match(header_cells[i + 2])]
        if len(gapped) >= 2:
            pairs = gapped
    return pairs


def detect_meta_cols(header_cells, price_start):
    cols = {"item": None, "desc": None, "unit": None, "qty": None}
    limit = price_start if price_start else len(header_cells)
    # An explicit "DESCRIPTION" always beats the bare-"ITEM" fallback, whatever
    # order they appear in.  Without this, "ITEM | DESCRIPTION" binds desc to
    # the item column and the real descriptions are never read -- see DESC_HDR_WEAK.
    # A tab headed "BID ITEMS | UNIT | QTY" has no DESCRIPTION column at all, so
    # desc and item pointing at the same column is CORRECT there and is left alone.
    desc_strong = False
    for i, h in enumerate(header_cells[:limit]):
        if not h:
            continue
        # 'UNI T', 'DESCRIPTIO N': a caption broken by a stray space is read
        # squeezed as well (_squeeze_letters) -- for the item, description and
        # unit columns.  NOT for the quantity: on Crowley's TNP pump-station
        # tab a squeezed 'QUANTIT Y' gave the table parse (12 of 42 rows) the
        # only checkable arithmetic, and read_pdf_best's "evidence beats no
        # evidence" rule then threw away the fuller coordinate parse.
        hs = _squeeze_letters(h) or h
        if cols["item"] is None and (ITEM_HDR.search(h) or ITEM_HDR.search(hs)):
            cols["item"] = i
        if DESC_HDR_STRONG.search(h) or DESC_HDR_STRONG.search(hs):
            if not desc_strong:
                cols["desc"] = i
                desc_strong = True
        elif not desc_strong and cols["desc"] is None and (DESC_HDR_WEAK.match(h)
                                                            or DESC_HDR_WEAK.match(hs)):
            cols["desc"] = i
        if cols["unit"] is None and (UOM_HDR.match(h) or UOM_HDR.match(hs)):
            cols["unit"] = i
        # A caption cell that also named the ITEM and the DESCRIPTION columns
        # is a merged caption ('Line # Description Mfg QTY' over Lancaster RFP
        # 2022-12's item numbers, legible once the clipped text over it is
        # gone): it is not the quantity column, whose numbers stand elsewhere.
        if cols["qty"] is None and QTY_HDR.search(h) and not (i == cols["item"] == cols["desc"]):
            cols["qty"] = i
    if cols["unit"] is None:
        # (round 11) the other unit captions (UOM_HDR_MORE), never the item, description or quantity column
        for i, h in enumerate(header_cells[:limit]):
            if h and i not in (cols["item"], cols["desc"], cols["qty"]) and \
                    (UOM_HDR_MORE.match(h) or UOM_HDR_MORE.match(_squeeze_letters(h) or h)):
                cols["unit"] = i
                break
    return cols


CITY_STATE_RE = re.compile(
    r"^[A-Z][A-Za-z.\-' ]*,\s*(TX|OK|AR|LA|NM|KS|MO|CO|AZ|CA|FL|GA|TN|MS|AL|IL|OH|"
    r"PA|NY|NC|SC|VA|UT|NV|IA|NE|Texas|Oklahoma|Arkansas|Louisiana)"
    r"\.?([,\s]+\d{5}(-\d{4})?)?$", re.I)     # 'Dallas, TX, 75204': a comma before the ZIP too
# The letting authority printed above the bidder columns is not a bidder.
OWNER_RE = re.compile(r"^(city|town|county|village|borough)\s+of\s+[A-Za-z .'\-]+$", re.I)

# Unanchored versions, for finding where an address STARTS inside a cell that
# glued the name and the address together with single spaces.  ADDRESS_RE and
# CITY_STATE_RE are anchored (`^`) because they are used to judge a whole
# segment; these are used to locate a cut point, which is a different question.
# FM / CR: a Texas Farm-to-Market or County Road names the road BEFORE its
# number ('1017 S. FM 157'), so without them the cut fell at the city and
# left 'SYB CONSTRUCTION CO., INC 1017 S. FM 157' as the bidder (NRH 26-001).
_ST_TYPE = (r"(?:dr|rd|blvd|st|ave|hwy|ln|trl|ste|suite|pkwy|cir|ct|way|pl|"
            r"road|drive|street|avenue|highway|lane|court|place|boulevard|"
            r"circle|parkway|trail|freeway|fwy|expressway|expwy|fm|cr)")
_ADDR_ANY_RE = re.compile(
    # "P.O. Box 999"
    r"\bp\s*\.?\s*o\s*\.?\s*box\b"
    # "4006 Belt Line Road", "5112 Sun Valley Dr.", "3934 S. Hwy 287" -- the
    # street name runs up to three words, which is why a one-word pattern cut
    # "DDM Construction Corp. 4006 Belt Line Road" in the wrong place.
    r"|\b\d{1,6}\s+(?:[A-Za-z.'\-]+\s+){0,3}" + _ST_TYPE + r"\b\.?"
    # "Addison, TX 75001"
    r"|\b[A-Z][A-Za-z.\-' ]{1,24},\s*(?:TX|OK|AR|LA|NM|KS|MO|CO|AZ|CA|FL|GA|TN|"
    r"MS|AL|IL|OH|PA|NY|NC|SC|VA|UT|NV|IA|NE)\b", re.I)
_PHONE_RE = re.compile(r"\b\(?\d{3}\)?[ .\-]\d{3}[ .\-]\d{4}\b")

# ---- a firm name running straight into its city ----------------------------
# CITY_STATE_RE judges a WHOLE segment, and '[A-Z][A-Za-z.\-' ]*,' happily
# swallows a firm in front of the city when nothing separates them:
# Arlington's Lower Johnson Creek pond dredging heads its only responsive
# bidder 'Dredgit Corporation Houston, Texas' in one single-spaced cell, the
# cell read as a city line, the name was discarded with it, and all 20 of the
# letting's priced rows dropped as no_bidder_name.  The firm ends at its legal
# suffix, so a segment that is <firm ending in Inc/LLC/Corporation/...> +
# <a city line> keeps the firm.  Greedy, so 'Renda Co Inc Roanoke, Texas'
# keeps 'Renda Co Inc'; a bare city line has no suffix and still goes.
_FIRM_THEN_CITY_RE = re.compile(
    r"^(?P<firm>.*\b(?:inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|"
    r"company|lp|l\.p|llp|pllc)\b\.?)[\s,]+(?P<city>\S.*)$", re.I)


def _firm_before_city(p):
    """'Dredgit Corporation Houston, Texas' -> 'Dredgit Corporation'; '' for a
    segment that is not a suffixed firm followed by a city line."""
    m = _FIRM_THEN_CITY_RE.match(p or "")
    if m and len(m.group("firm").strip()) >= 3 and CITY_STATE_RE.match(m.group("city")):
        return m.group("firm").strip(" ,")
    # A firm with no legal suffix, ending in its trade word, followed by a full
    # city line with its ZIP: Arlington PWSW21001 (Safe Route to School) heads
    # its bidders 'Palmer Hall Construction / Dallas, TX, 75204' and 'Fain Group
    # / Fort Worth, TX, 76161'.  The city must be one to three capitalised
    # words and the ZIP must be there, so no firm is cut inside its own name.
    m = _FIRM_TRADE_THEN_CITY_RE.match(p or "")
    if m and len(m.group("firm").strip()) >= 3:
        return m.group("firm").strip(" ,")
    return ""


_FIRM_TRADE_THEN_CITY_RE = re.compile(
    r"^(?P<firm>.*\b(?:construction|constructors?|contracting|contractors?|services?|group|"
    r"enterprises?|industries|paving|utilit(?:y|ies)|concrete|excavation|excavating|builders?|"
    r"infrastructure|development|sitework|civil|underground|pipeline|trucking|erosion|"
    r"environmental|structures|demolition|grading|earthworks?|landscap\w*)\b\.?),?\s+"
    r"(?P<city>[A-Z][A-Za-z.'\-]*(?:\s+[A-Z][A-Za-z.'\-]*){0,2},\s*(?:TX|Texas|OK|Oklahoma|"
    r"LA|Louisiana|AR|Arkansas|NM)\.?[,\s]+\d{5}(?:-\d{4})?)$", re.I)


# ... and into its street address, on one single-spaced line: Mansfield
# 21-4017 heads every bidder 'Ed Bell Constructin Co. 10605 Harry Hines
# Dallas, Texas 75220 214-358-6581'.  The split in strip_address needs a line
# break or a double space, the anchored address patterns test a segment from
# its start, so the whole line was kept as the name.  The address begins at a
# street number (or P.O. Box) whose remainder reaches ', <state>' without
# passing a legal suffix -- 'Excel 4 Construction, LLC 5733 Hart Street Fort
# Worth, Texas' cuts at 5733, not at the 4 inside the firm's name.
_STATE_NAME = (r"(?:TX|Texas|OK|Oklahoma|AR|Arkansas|LA|Louisiana|NM|KS|MO|CO|AZ|CA|FL|GA|"
               r"TN|MS|AL|IL|OH|PA|NY|NC|SC|VA|UT|NV|IA|NE|Nebraska)")
_ADDR_TAIL_RE = re.compile(
    r"^(?:\d{1,6}\b|p\s*\.?\s*o\s*\.?\s*box\b)(?:(?!\b(?:inc|llc|l\.l\.c|corp|ltd|l\.p|lp)\b).)*?"
    r",\s*" + _STATE_NAME + r"\b", re.I)
# ... or a street address that never reaches a comma before its state: Dallas
# County IFB 2026-006-7091 heads Vendor No. 3 'CGC General Contractors, 3212
# Friendly Lane Haltom City TX 76117 PH: 682-730-6933' in one cell, and the
# whole line went out as the firm.  A street number followed by at most three
# words and a street type ('3212 Friendly Lane', '4006 Belt Line Road') starts
# an address as well.
_STREET_START_RE = re.compile(
    r"^\d{1,6}\s+(?:[A-Za-z.'\-]+\s+){0,3}" + _ST_TYPE + r"\b\.?", re.I)
# A legal suffix 'Co.' after a comma is the firm's, not Colorado's: Keller 25-346
# names 'Bernal Commercial Construction, Co.', which CITY_STATE_RE took for a
# city line, so the name went out as 'Bernal'.  Only after a trade or legal
# word (_FIRM_WORD_RE) -- 'Denver, CO' stays a city.
_FIRM_CO_RE = re.compile(r",\s*co\.?\s*$", re.I)


def _firm_comma_co(p):
    m = _FIRM_CO_RE.search(p or "")
    return bool(m and _FIRM_WORD_RE.search(p[:m.start()]))


def _firm_before_address(p):
    """'Ed Bell Constructin Co. 10605 Harry Hines Dallas, Texas 75220' ->
    'Ed Bell Constructin Co.'; '' when the segment holds no such address, or
    when what precedes it is no firm (an address-only cell stays as before)."""
    for m in re.finditer(r"(?<![\w-])(?:\d{1,6}\b|p\s*\.?\s*o\s*\.?\s*box\b)", p or "", re.I):
        tail = (_ADDR_TAIL_RE.match(p[m.start():]) or _STREET_START_RE.match(p[m.start():])
                # (round 10) a P.O. Box starts an address whatever follows it: Cockrell Hill's
                # 'Saber Development Corp. P . O . Box 540186 Dallas,' breaks before the state
                or _PO_BOX_START_RE.match(p[m.start():])
                if m.start() >= 3 else None)
        # an address names no trade: 'Item 12. Ed Bell Construction 10605
        # Harry Hines Blvd. Dallas, Texas' starts its address at 10605, not
        # at the agenda number 12 (Grand Prairie Kirby Creek)
        if not tail or _FIRM_WORD_RE.search(tail.group(0)):
            continue
        head = p[:m.start()].strip(" ,;-")
        if (len(head) >= 3 and re.search(r"[A-Za-z]{2}", head) and not head[0].isdigit()
                and not _ADDR_ANY_RE.search(head) and not OWNER_RE.match(head)
                and not _caption_only(head)):
            return head
        return ""
    return ""


# ... or into a STREET address with no city or state after it: Grand Prairie's
# Phase 3 Water Line tab heads the engineer's column 'Freese and Nichols, Inc.
# 801 Cherry Street, Suite 2800 Jane Doe, P.E. (555)555-0100
# jane.doe@example.com' in one cell, and the whole cell was kept as the
# name.  The firm ends at its legal suffix; what follows must open with a
# street number and a street type within four words ('801 Cherry Street').
_SUFFIX_END_RE = re.compile(
    r"\b(?:inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|"
    r"lp|l\.p|llp|pllc)\b\.?,?$", re.I)
_STREET_START_RE = re.compile(r"^\d{1,6}\s+(?:[A-Za-z.'\-]+\s+){0,3}" + _ST_TYPE + r"\b", re.I)


def _firm_before_street(p):
    """'Freese and Nichols, Inc. 801 Cherry Street, Suite 2800 ...' ->
    'Freese and Nichols, Inc.'; '' when no suffixed firm runs into a street."""
    for m in re.finditer(r"(?<![\w-])\d{1,6}\b", p or ""):
        head = p[:m.start()].strip(" ,;-")
        if (len(head) >= 3 and _SUFFIX_END_RE.search(head)
                and _STREET_START_RE.match(p[m.start():])):
            return head.rstrip(",")
    return ""


# (round 10, see strip_address) a contact line, a firm named with a leading number, a spaced P.O. Box,
# a template's unfilled address placeholders ('Contractor 7 / Address Line 1 / Address Line 2' over
# Kennedale's Briar Court seventh column)
_CONTACT_LINE_RE = re.compile(
    r"^\s*(?:contact(?:\s+(?:person|name))?|attn|attention|representative|submitted\s+by|signed\s+by)"
    r"\s*[:.\-]", re.I)
_NUMBERED_FIRM_RE = re.compile(r"^\s*\d{1,5}(?:st|nd|rd|th)?\s+\d{0,3}[A-Za-z]")
_PO_BOX_START_RE = re.compile(r"p\s*\.?\s*o\s*\.?\s*box\s*#?\s*\d+", re.I)
_TEMPLATE_ADDR_ANY_RE = re.compile(
    r"\baddress\s+line\s*\d\b|\bcity\s*,\s*state(?:\s*,?\s*zip(?:\s*code)?)?\b", re.I)


def strip_address(v):
    """Return the company name with any postal address glued to it removed.

    Bid tabs routinely put the bidder's name and its address in ONE cell, often
    on separate lines.  looks_like_bidder used to reject the whole cell because
    it contained an address, discarding the NAME along with it -- and a row with
    no bidder name is dropped outright, which made this the largest single
    contributor to the 11,158 rows lost to `no_bidder_name`.

    Splits on line breaks and on runs of 2+ spaces after a word character,
    which is how these cells are laid out, then drops the address-shaped and
    owner-shaped pieces and keeps the rest.
    """
    raw = str(v or "")
    # (round 10) a template's unfilled address placeholders run into the name on one line
    # ('Contractor 7 Address Line 1 Address Line 2'): cut out wherever they stand
    raw = _TEMPLATE_ADDR_ANY_RE.sub("   ", raw)
    parts = re.split(r"[\r\n]+|(?<=[A-Za-z.)])\s{2,}", raw)
    keep = []
    for p in parts:
        p = p.strip(" ,;\t")
        if not p:
            continue
        # A firm with its city on the same line keeps the firm: 'Dredgit
        # Corporation Houston, Texas' (read whole, a city line), and 'SYB
        # Construction Company, Inc. Irving, Texas' -- 1,979 rows of the
        # 2026-11-19 line_items (34 names) carry the city in the bidder name,
        # which splits one contractor into several for bidder identity.
        firm = _firm_before_city(p) or _firm_before_address(p) or _firm_before_street(p)
        if firm:
            keep.append(firm)
            continue
        if _firm_comma_co(p) and not ADDRESS_RE.search(p):
            keep.append(p)                    # 'Bernal Commercial Construction, Co.'
            continue
        # (round 10) a contact line is no part of a name: Dallas County's Cockrell Hill tab prints
        # 'Contact: Mike Atkins, Pres.' under each firm (four bidders went out under their contact
        # lines).  (A template's unfilled 'Address Line 1' is cut out above, _TEMPLATE_ADDR_ANY_RE.)
        if _CONTACT_LINE_RE.match(p):
            continue
        # (round 10) ... and a firm whose NAME starts with a number is no street address:
        # Anna's 2022 parking tab names '308 Construction' over its first column, ADDRESS_RE
        # took the leading number for a street number, and its rows went unnamed (10 there, 34
        # in the 2023 re-bid).  A number, a trade or legal word, and no street type, city line
        # or phone number ('7 2L Construction LLC': a rank number over a firm, see bidder_names_for).
        if (_NUMBERED_FIRM_RE.match(p) and _FIRM_WORD_RE.search(p) and not _ADDR_ANY_RE.search(p)
                and not _PHONE_RE.search(p) and not CITY_STATE_RE.match(p)):
            keep.append(p)
            continue
        if ADDRESS_RE.search(p) or CITY_STATE_RE.match(p) or OWNER_RE.match(p):
            continue
        keep.append(p)
    if keep:
        return " ".join(keep).strip()

    # ---- the cell could not be SPLIT, so nothing survived ----------------
    # The splitter above needs a line break or a run of 2+ spaces.  Some
    # templates emit the merged header cell with SINGLE spaces:
    #
    #   'DDM Construction Corp. 4006 Belt Line Road, Ste. 230 Addison, TX 75001
    #    972-322-2021'
    #
    # which splits into one part, that one part contains an address, and the
    # loop above therefore discarded the company name along with it and
    # returned "".  looks_like_bidder judges what this function returns, so the
    # cell stopped looking like a bidder, the search walked PAST it to the
    # 'BIDDER 1' / 'BIDDER 2' column labels one row higher -- which do look like
    # names -- and every row was then dropped as a placeholder bidder.  2,714
    # rows corpus-wide, 708 of them from one North Richland Hills letting.
    #
    # The layout is always NAME first, ADDRESS after, so cut at the earliest
    # address marker and keep the prefix.  This changes nothing for the
    # splittable forms: it only runs when the old path produced nothing.
    s = raw.strip()
    if not s:
        return ""
    cuts = []
    for rx in (_ADDR_ANY_RE, _PHONE_RE):
        m = rx.search(s)
        if m and m.start() > 0:
            cuts.append(m.start())
    if cuts:
        head = s[:min(cuts)].strip(" ,;\t-")
        # A one- or two-character head is punctuation, not a company.
        if len(head) >= 3 and not OWNER_RE.match(head):
            return head
    return ""


# ---- a bidder-ORDINAL caption printed in the same cell as the name ---------
# Rowlett's Jones|Carter template heads each bidder block with ONE merged cell:
#     'BID NO. 1 Texas Civil Construction 121 Alexander Lane Royse City, TX 75189'
# NONBIDDER_RE rejects any cell that STARTS with "bid no." -- that alternative
# is there for the solicitation-number label ('Bid No. 2021-09') -- so the
# whole cell, company name included, was thrown away, bidder_names_for walked
# on up and found nothing, and every price under it dropped as
# no_bidder_name.  Only the engineer's column, whose cell carries no caption,
# survived: Rowlett 2021-09 Alley Group G reached the panel as an estimate with
# zero bids (152 of 171 rows lost, 8 of 8 bidders).
# The caption is an ORDINAL -- one or two digits -- with more text after it.
# A solicitation number is not stripped ('Bid No. 2021-09', 'Bid No. 25-17':
# the digits run on into a hyphen), and a caption standing alone ('BIDDER 3')
# is left whole for PLACEHOLDER_RE to drop.
#
# Two limits keep the caption from manufacturing bidders:
# * what follows it must be a FIRM, not a note on the column -- stripped,
#   'Contractor 1 (low bid)' left '(low bid)', which passed for a name;
# * an ordinal numbers a SERIES of bidder columns (BID NO. 1 ... BID NO. 8).
#   A lone 'BID NO. 12 Main Street Paving' over an unnamed column is the
#   solicitation number glued to the project title, and stripped it became
#   a bidder called 'Main Street Paving'.  So a caption is honoured only when
#   the header carries two or more distinct ordinals, or a lone No. 1 (a
#   one-bidder tab: Rowlett 2023-24's 'Contractor 1 - FNH Construction') --
#   see ordinal_series_ok, applied by bidder_names_for and read_pdf_coords.
BIDDER_CAPTION_RE = re.compile(
    r"^\s*(?:bid(?:der)?|contractor|vendor|respondent|proposer|offeror)s?"
    r"\s*(?:no\.?|number|#)?\s*#?\s*(?P<ord>\d{1,2})\s*[:.)\-]?\s+(?=\S*[A-Za-z])", re.I)
_GENERIC_NAME_RE = re.compile(
    r"^\W*(?:the\s+)?(?:apparent\s+)?(?:low(?:est)?|high(?:est)?|base|alternates?|alt|"
    r"totals?|estimates?|engineer'?s?|opcc|bids?|bidders?|prices?|amounts?|"
    r"unit\s+prices?|responsive|non-?responsive|awarded|recommended|selected|"
    r"winning|first|second|third)\b"
    r"(?:\s+(?:bids?|bidders?|prices?|amounts?|estimates?|totals?))?\W*$", re.I)


# ... and a RANK caption in front of the firm: Frisco 2412-042 (prepared by
# Quiddity) heads its first column 'BID NO. 1 - LOWEST BASE BID FLOW-LINE
# CONSTRUCTION, INC.', and the bidder read 'LOWEST BASE BID FLOW-LINE ...'
# (tail audit 2026-11-20).  The rank words go when a firm follows them; a rank
# caption standing alone ('Low Bidder') is left for _RANK_CAPTION_RE.
_RANK_PREFIX_RE = re.compile(
    r"^\W*(?:the\s+)?(?:apparent\s+)?(?:low(?:est)?|recommended|awarded|winning)\s+"
    r"(?:base\s+)?(?:bid(?:der)?s?|vendor|contractor|offer(?:or)?)\b\s*[:\-\u2013]?\s*", re.I)


def strip_rank_caption(s):
    """'LOWEST BASE BID FLOW-LINE CONSTRUCTION, INC.' -> 'FLOW-LINE
    CONSTRUCTION, INC.'; 'Low Bidder' alone comes back whole."""
    s = s or ""
    m = _RANK_PREFIX_RE.match(s)
    if not m:
        return s
    tail = s[m.end():]
    if not re.match(r"\s*[A-Za-z0-9&]", tail) or _GENERIC_NAME_RE.match(strip_address(tail) or tail):
        return s
    return tail


def strip_bidder_caption(v):
    """'BID NO. 1 Texas Civil Construction ...' -> 'Texas Civil Construction
    ...'; a caption followed by anything but a firm ('Contractor 1 (low bid)')
    comes back whole.  A rank caption before the firm goes too
    (strip_rank_caption)."""
    s = v or ""
    m = BIDDER_CAPTION_RE.match(s)
    if not m:
        return strip_rank_caption(s)
    rest = s[m.end():]
    if not re.match(r"\s*[A-Za-z0-9&]", rest):
        return s                         # '(low bid)', '- see note': an annotation
    if _GENERIC_NAME_RE.match(strip_address(rest) or rest):
        return s                         # 'apparent low bidder', 'base bid', 'estimate'
    return strip_rank_caption(rest)


def caption_ordinal(v):
    """The ordinal of a caption strip_bidder_caption would remove, else None."""
    m = BIDDER_CAPTION_RE.match(v or "")
    if not m or strip_bidder_caption(v) == (v or ""):
        return None
    return int(m.group("ord"))


def ordinal_series_ok(ords):
    """Two or more distinct ordinals, or a lone No. 1, number bidder columns."""
    s = {o for o in ords if o is not None}
    return len(s) >= 2 or s == {1}


# ---- an ALTERNATE caption printed in the bidder-name cell ------------------
# Some tabs price an alternate in a column block of its own and say so in the
# NAME cell instead of a section banner:
#     'HomeRun Construction, LLC Alternate# 1'   (Mesquite RFP 2022-062, p.2)
#     'Valvoline (Alternate)'   'Centerline Supply, Inc. ALT'
#     'Estrada Concrete Company LLC Alternate (Item 8-12)'
# Read as a name, each is a NEW BIDDER in the BASE bid.  Mesquite's Latimore
# Park reached the panel with ten base bidders, five of them its Alternate #1
# page, and its "low bid" became HomeRun's $750 alternate instead of its
# $350,130 base bid: the 119x out-of-fold outlier.  The caption must END the
# cell (an optional parenthetical may follow it) or be a parenthetical of its
# own, so a firm that merely has the word in its name ('Alternative Energy
# Services LLC') is not split.  The column then belongs to section ALT <n>
# (or ALT) and its bidder is the firm, which already bids the base.
#
# The caption must also be UNMISTAKABLE, because a wrong split takes a real
# base bid out of the base -- the low one, if the firm is low.  'Alternative'
# is never a caption ('Green Alternative', 'The Paving Alternative'), nor is
# a bare 'Alt'/'Alternate' ending a name ('Smith & Alt'), nor a parenthetical
# that merely STARTS with the word ('Acme Paving (Alternate bid included)' is
# a base bid that includes the alternate).  A caption is:
#   * 'Alternate' / 'Alt' with its NUMBER: 'Alternate# 1', 'Alternate 1',
#     'ALT #2', 'Alternate Bid No. 3' (a parenthetical may follow);
#   * exactly '(Alternate)', '(Alternate Bid)', '(Alternate #2)', '(Alt. 1)';
#   * 'Alternate (Item 8-12)' -- the item range stands for the number;
#   * a bare 'ALT' / 'Alternate' AFTER the firm's legal suffix, where no firm
#     name goes on: 'Centerline Supply, Inc. ALT'.
_ALT_CAP = r"(?:alternates?|alt\.?)"
NAME_ALT_TAIL_RE = re.compile(
    r"(?:[\s,;\-]*\(\s*" + _ALT_CAP + r"(?:\s*bid)?(?:\s*(?:no\.?|#))?\s*"
    r"(?P<pnum>\d{1,2})?\s*\)"
    r"|[\s,;\-]+" + _ALT_CAP + r"(?:\s*bid)?(?:\s*(?:no\.?|#))?\s*(?P<num>\d{1,2})\b\.?"
    r"(?:\s*\([^()]*\))?"
    r"|[\s,;\-]+" + _ALT_CAP + r"\s*\(\s*items?\s*\d[\d\s,&\-]*\))\s*$", re.I)
_SUFFIX_ALT_RE = re.compile(
    r"\b(?:inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|lp|l\.p|"
    r"llp|pllc)\.?\s*[,;\-]?\s*(?P<cap>" + _ALT_CAP + r")\s*$", re.I)


def split_alternate_caption(name):
    """('HomeRun Construction, LLC Alternate# 1') -> ('HomeRun Construction,
    LLC', 'ALT 1'); a name without such a tail comes back unchanged with ''."""
    s = name or ""
    m = NAME_ALT_TAIL_RE.search(s)
    if m:
        cut, num = m.start(), (m.group("num") or m.group("pnum") or "").strip(" #")
    else:
        m = _SUFFIX_ALT_RE.search(s)
        if not m:
            return s, ""
        cut, num = m.start("cap"), ""
    head = s[:cut].strip(" ,;-")
    if len(head) < 3 or not looks_like_bidder(head):
        return s, ""
    if re.search(r"(?:&|\+|\band|\bof|\bthe)\s*$", head, re.I):
        return s, ""                     # 'Smith & Alt 2': the word is the name's
    return head, ("ALT " + num.upper()) if num else "ALT"


# ---- a caption word broken by a stray space --------------------------------
# pdfplumber splits a word that wraps inside a narrow header cell: Mansfield
# 22-5047 (Pond Street) heads its quantity column 'QUANTIT Y'.  The anchored
# caption tests cannot see it, so the walk up from the price header took it as
# the first bidder's NAME (21 rows of the low bidder, McClendon, filed under
# 'QUANTIT Y' while the next pages named him), and the quantity column itself
# went unread.  A cell with a lone letter beside a longer word is also tested
# with its spaces squeezed out -- only ever to REJECT it as a name or to
# recognise a header, so a real firm with a lone initial ('A T Construction')
# is unaffected: squeezed, it matches no caption.
_LONE_LETTER_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z](?![A-Za-z0-9])")


def _squeeze_letters(s):
    """'QUANTIT Y' -> 'QUANTITY'; '' for a cell with no lone letter."""
    s = txt(s)
    if not s or not _LONE_LETTER_RE.search(s) or not re.search(r"[A-Za-z]{2}", s):
        return ""
    return re.sub(r"\s+", "", s)


def looks_like_bidder(v, captions=True):
    """Reject headers, section labels, addresses, numbers and computed columns."""
    # Judge the name, not an ordinal caption glued in front of it -- unless
    # the caller has found the caption to be no ordinal (captions=False).
    if captions:
        v = strip_bidder_caption(v)
    if not v or len(v) < 3:
        return False
    if re.match(r"^[\d.,$\s%/-]+$", v) or not re.search(r"[A-Za-z]", v):
        return False                      # no letter: '1~ 1 0.00' (OCR'd check marks)
    if PRICE_HDR.match(v) or TOTAL_HDR.match(v) or NONBIDDER_RE.match(v):
        return False
    sq = _squeeze_letters(v)
    if sq and (PRICE_HDR.match(sq) or TOTAL_HDR.match(sq) or NONBIDDER_RE.match(sq)):
        return False
    # Judge what is LEFT after the address is removed, not the raw cell: a cell
    # holding "ACME Paving, Inc. / 1234 Main St, Dallas, TX 75201" is a bidder.
    s = strip_address(v)
    if len(s) < 3:
        return False                      # the cell was nothing but an address
    if OWNER_RE.match(s) or NONBIDDER_RE.match(s):
        return False
    # (round 10) a form answer, an award remark or a legend printed over a bidder's column
    # (Dallas County's Cockrell Hill tab: 'Yes' / 'No' rows, 'Recommended for Award' over the
    # first firm, 'light gray shading - line item error' over the third)
    if _FORM_ANSWER_RE.match(s) or _REMARK_RE.search(s):
        return False
    return True


# (round 10, see looks_like_bidder)
_FORM_ANSWER_RE = re.compile(
    r"^\W*(?:yes|no|n/?a|none|y|n|x|true|false|ok|received|acknowledged|included|submitted|"
    r"provided|attached)\W*$", re.I)
_REMARK_RE = re.compile(
    r"^\W*(?:recommended|selected|approved)\s+(?:for\s+)?(?:award|contract|approval)\b|"
    # a RANK caption over a firm: 'Low Bidder', 'LOWEST BIDDER', Rockwall FM 549's '2nd LOWEST' ...
    # '9th LOWEST' (seven columns went out under their ranks)
    r"^\W*(?:(?:\d{1,2}(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|"
    r"tenth)\s+(?:low(?:est)?|high(?:est)?)|(?:the\s+)?(?:apparent\s+)?(?:low(?:est)?|high(?:est)?))"
    r"(?:\s+(?:responsive\s+|responsible\s+)*(?:bid(?:der)?|vendor|offer(?:or)?))?\W*$|"
    # a bid-form answer row: 'Bid Bond: 5% G.A.B', 'Addendum #1: Acknowledged (5/28/2021)'
    r"^\W*(?:bid\s+bond|bond|addend(?:um|a)[^:]{0,12})\s*:|"
    r"\b(?:shad(?:ing|ed)|highlighted|denotes?)\b|"
    r"\bline\s+item\s+errors?\b|\b(?:math(?:ematical)?|calculation|extension|arithmetic)\s+errors?\b",
    re.I)


# ---- a column CAPTION is not a firm ----------------------------------------
# The paths added for the 2026-11-19 zero-row files read names from rows the
# old walk never reached -- the real caption row above an inferred header, the
# rows under a header, the text above a ruled table -- and those rows are full
# of captions that looks_like_bidder lets through: Dallas County 2026-030 heads
# every bidder 'Total Unit Price', Collin County 2025-101 'NET PRICE PER UNIT'
# and 'PERCENT DISCOUNT (ENTER NEGATIVE VALUE)'.  A cell made of nothing but
# caption words names no firm.  Applied on those new paths only: the 147 rows
# line_items.csv already files under such a name ('Bid Amount', 'Item 13',
# 'each' -- Grand Prairie Fish Creek and Kirby Creek, Mesquite) come from a
# REAL header's walk, which this does not touch; they are reported, not moved.
_CAPTION_WORDS = frozenset("""
unit units price prices pricing cost costs amount amounts total totals subtotal sub
extended extension ext bid bids value values quantity quantities qty est estimated item
items no description desc uom of measure net per catalog current percent discount enter
negative vendor sku number annual usage line spec specification section required approx
approximate approximately plan contract schedule pay name in figures words and or the
each lump sum
""".split())


# ... and neither is a column's ordinal or rank label.  Frisco 2102-050 heads
# every page 'Low Bidder' over the first column, then 'BIDDER 1 ... BIDDER 5',
# then the firms: read from the rows under the inferred header, the labels
# named four columns 'BIDDER 2'..'BIDDER 5' and 832 priced rows dropped as
# placeholders.  (An engineer's estimate is NOT a label -- it is kept.)
_RANK_CAPTION_RE = re.compile(
    r"^\W*(?:the\s+)?(?:apparent\s+)?(?:low(?:est)?|high(?:est)?|first|second|third|"
    r"recommended|awarded|winning)\s+(?:bid|bidder|bids|vendor|contractor)\W*$", re.I)


def _caption_run(w):
    """True when the letters w ('quantity', 'unitprice') split into caption
    words of two or more letters."""
    if not w:
        return False
    ok = [True] + [False] * len(w)
    for i in range(1, len(w) + 1):
        ok[i] = any(ok[j] and w[j:i] in _CAPTION_WORDS for j in range(max(0, i - 14), i - 1))
    return ok[len(w)]


def _caption_only(s):
    """'Total Unit Price', 'NET PRICE PER UNIT', 'BIDDER 2', 'Low Bidder',
    'QUANTIT Y' -> True; any firm (or an engineer's estimate) -> False."""
    s = txt(s)
    if s and (PLACEHOLDER_RE.match(s) or _RANK_CAPTION_RE.match(s)):
        return True
    ws = re.findall(r"[a-z]+", s.lower())
    if bool(ws) and all(w in _CAPTION_WORDS for w in ws):
        return True
    sq = _squeeze_letters(s)
    return bool(sq) and _caption_run(re.sub(r"[^a-z]", "", sq.lower()))


def _money_caption(c):
    """'Unit Price', 'TOTAL', 'UNIT PRICE (NUMBER ONLY)' -> True."""
    s = re.sub(r"\([^()]*\)", " ", txt(c)).strip()
    return bool(s) and bool(PRICE_HDR.match(s) or TOTAL_HDR.match(s))


def bidder_names_for(grid, header_row, pairs, lookback=8, skip_captions=False, rank_key=None):
    """Walk up from the header row; a bidder name sits at (or just left of) its price col.

    Keeps walking past addresses / 'BASE BID' / 'Total Price' style labels rather than
    stopping at the first non-empty cell, which is what makes this robust across tabs.
    skip_captions: walk past caption-only cells too (_caption_only) -- set for an
    INFERRED header, whose real caption row may sit above it.
    rank_key: the file whose rank series a lone rank number may continue (round 11).
    """
    grid = _strip_rank_numbers(grid, header_row, pairs, lookback, rank_key)    # (round 10, 11)
    skip = set()
    if skip_captions:
        # Above an inferred header, a row with a PRICE caption over a money
        # column is the table's own caption row -- one whose pair went
        # unrecognised ('Unit Price | Value of Completed Work' in Grand
        # Prairie's materials-testing pay estimates) -- and its other cells
        # are captions too: 'Approved Quantity' and 'Value of Completed Work'
        # were read as two bidders of the Dry Branch and Briar Hill packets.
        money = {c for p in pairs for c in p}
        for r in range(max(0, header_row - lookback), header_row):
            if any(c < len(grid[r]) and _money_caption(grid[r][c]) for c in money):
                skip.add(r)

    first = min(p for p, _ in pairs) if pairs else 0

    def lone_code(row, c):
        # a CODE alone in the bidder columns' part of its row (see _CODE_TOKEN_RE)
        return bool(_CODE_TOKEN_RE.match(txt(row[c]))) and not any(
            txt(row[k]) for k in range(max(0, first - 1), len(row)) if k != c)

    # (round 10) A FORM row under the firms -- every cell over the bidder columns a form answer
    # ('Yes' / 'No'), an award remark, a legend or a contact line -- does not count against
    # `lookback`: Dallas County's Cockrell Hill tab prints seven of them between its firms and
    # the caption row (contact, bid bond, addenda, MWBE, taxpayer, a shading legend, 'Recommended
    # for Award'), and the firms sat one row past the walk.  Only such rows widen the window; an
    # empty row still counts, as before.
    def form_row(row):
        cells = [txt(row[k]) for k in range(max(0, first - 1), len(row)) if txt(row[k])]
        return bool(cells) and all(_FORM_ANSWER_RE.match(c) or _REMARK_RE.search(c)
                                   or _CONTACT_LINE_RE.match(c) for c in cells)

    def walk(pc, captions):
        budget, r = lookback, header_row
        while budget > 0:
            r -= 1
            if r < 0:
                break
            row = grid[r]
            if not form_row(row):
                budget -= 1
            if r in skip:
                continue
            for c in (pc, pc - 1):
                if (0 <= c < len(row) and looks_like_bidder(row[c], captions)
                        and not (skip_captions and _caption_only(row[c]))
                        and not (c != pc and lone_code(row, c))
                        and not (c != pc and pc < len(row) and re.search(r"\d", txt(row[pc])))):
                    # (the last: a LABEL left of the bidder's value in its own
                    # column -- 'Selected ($) | $ 0', 'Selected # | 1- 1 0.00'
                    # in Richardson 70-25 -- is no name)
                    return r, row[c]
        return None, ""

    # ---- a CAPTION row between the names and the header ------------------
    # Templates print acknowledgement rows under the bidder names -- 'Bid
    # Bond Received: Yes | Yes', 'Addendums Returned: Yes | Yes', 'Addendum
    # 1 | Addendum 1 | ...', 'Cooperative | Cooperative' -- and the walk took
    # the nearest of them for every column: Dallas County 2022-014-6929 put
    # both its bidders' 616 rows under one bidder called 'Yes', NRH RFB 24-021
    # all of its under 'Addendum 2'.  Names DIFFER from column to column; a
    # row that gives every column it names the same text is a caption row,
    # and the walk goes on past it.
    found = {pc: walk(pc, True) for pc, _ in pairs}
    for _ in range(lookback):
        by_row = {}
        for r, cell in found.values():
            if r is not None:
                by_row.setdefault(r, []).append(txt(cell).lower())
        caps = {r for r, vals in by_row.items() if len(vals) >= 2 and len(set(vals)) == 1}
        if not caps:
            break
        skip |= caps
        found = {pc: walk(pc, True) for pc, _ in pairs}
    cells = {pc: cell for pc, (r, cell) in found.items()}
    cut_rows = set()
    for pc, tc in pairs:
        r = found[pc][0]
        if r is not None and txt(cells[pc]) == txt(grid[r][pc]) and tc < len(grid[r]):
            joined = _name_split_at_rule(cells[pc], grid[r][tc])
            if joined != cells[pc]:
                cells[pc] = joined
                cut_rows.add(r)
    # A row the rules cut mid-word cuts every name in it, between words too:
    # Cedar Hill PW23-0009 page 2 also prints 'Engineer's | Estimate'.
    for pc, tc in pairs:
        r = found[pc][0]
        if (r in cut_rows and txt(cells[pc]) == txt(grid[r][pc]) and tc < len(grid[r])
                and _name_rest_at_rule(grid[r][tc])):
            cells[pc] = txt(cells[pc]) + " " + txt(grid[r][tc])
    # A 'BID NO. n' caption is an ordinal only as one of a series across the
    # bidder columns (ordinal_series_ok); a lone 'BID NO. 12 Main Street
    # Paving' is not, and its column is searched again without captions.
    ords = {pc: caption_ordinal(c) for pc, c in cells.items()}
    series = ordinal_series_ok(ords.values())
    if not series:
        for pc, o in ords.items():
            if o is not None:
                cells[pc] = walk(pc, False)[1]
    names = {}
    for pc, cell in cells.items():
        # Store the NAME, not the name-plus-address cell, so the same
        # contractor in two tabs canonicalises to one bidder.  Nor the
        # 'BID NO. 1' caption in front of it.
        if series:
            cell = strip_bidder_caption(cell)
        cell = _AGENDA_STAMP_RE.sub("", cell) if cell else cell
        names[pc] = _block_label_strip(strip_address(cell) or cell) if cell else ""
    # ---- an ESTIMATE caption over the pair's own column -------------------
    # The walk takes the cell just LEFT of a pair's price column when its own
    # is empty.  An engineer's estimate printed as the last column under a
    # caption on the row above the firms, with no firm of its own, then takes
    # its neighbour's name: Dallas County IFB 2026-006-7091 heads its columns
    # 'Vendor No. 1 .. Vendor No. 9 | ENGINEER's ESTIMATE' over a row of firms
    # that ends with 'Dredge Heavy Construction' (Vendor No. 9, non-responsive,
    # its prices blank), and the estimate's $3,813,475.43 went out as Dredge's
    # bid.  A pair whose name did not come from its own column, and whose own
    # column carries an estimate caption anywhere above the header, is the
    # estimate.
    for pc, _tc in pairs:
        if ENGINEER_RE.search(names.get(pc) or ""):
            continue
        if cells.get(pc) and any(pc < len(row) and row[pc] == cells[pc]
                                 for row in grid[:header_row]):
            continue                          # named from its own column
        for r in range(header_row - 1, -1, -1):
            v = txt(grid[r][pc]) if pc < len(grid[r]) else ""
            if (v and len(v) <= 40 and ENGINEER_RE.search(v) and _EST_CAPTION_RE.search(v)
                    and not re.search(r"\$|\d[\d,]*\.\d\d\b", v)):
                names[pc] = v
                break
    for pc, (r, _cell) in found.items():
        cap = _estimate_caption_above(grid, r, pc, pairs, lookback) if names.get(pc) else ""
        if cap and not ENGINEER_RE.search(names[pc]):
            # a name the walk took from the column to the LEFT, under a caption
            # in the pair's own column, is the neighbour's: the caption alone
            borrowed = pc < len(grid[r]) and not txt(grid[r][pc])
            own = any(pc < len(grid[rr]) and txt(grid[rr][pc]) == cap
                      for rr in range(max(0, r - lookback), r))
            names[pc] = cap if (borrowed and own) else cap + " " + names[pc]
    # ---- (round 10) a bidder FORM: labels in the price column, values in the total column ---------
    # Forney's tabs head each bidder 'Contractor | S-Co Incorporated', 'Address | 2329 County Road 348',
    # 'City | Jewett' ...; the label rows repeat over every pair and the walk skips them as caption rows,
    # so the firms went unnamed (or, one form merged into one cell -- 'Contractor Address City, State |
    # Triad Service Group, LLC 519 ...' -- the labels were the name).  A pair whose price column holds
    # the firm label ('Contractor', 'Bidder Name', ... followed by address labels only) with a firm
    # in its total column on the same row takes that firm.
    for pc, tc in pairs:
        for r in range(header_row - 1, max(-1, header_row - 1 - lookback), -1):
            row = grid[r]
            lab = txt(row[pc]) if pc < len(row) else ""
            val = txt(row[tc]) if tc < len(row) else ""
            if lab and val and _FORM_FIRM_LABEL_RE.match(lab) and looks_like_bidder(val):
                firm = strip_address(val) or val
                if _name_candidate(firm) and not _FORM_FIRM_LABEL_RE.match(firm):
                    names[pc] = firm
                break
    return names


# ---- (round 10) a RANK number over each firm, read into its name cell ------------------------------
# Watauga's tabs print '1' / 'Matcon LLC', '2' / 'Jeske Construction Company' over the pairs (lowest
# first, two bidders a page), and the table reads each as ONE cell, '1 Matcon LLC'.  Taken for a street
# number, '7 2L Construction LLC' and '5 Urban Ifraconstruction, LCC.' named nobody, and their pages
# took the previous page's names -- 2L's and Urban's prices went out under Westhill's and Tiseo's.  On a
# row above the header where two or more pair columns open with distinct, consecutive small numbers,
# the numbers are a rank series and are cut before the walk; a lone number stays ('308 Construction'
# is a firm, and so is the lone rank of a page with one bidder).
# (round 11, .32) the rank series a file's earlier tables were stripped of (read_pdf resets it per file):
# Watauga 26-003 prints its eleven firms two to a page, each with its rank ('1 Matcon LLC', '2 Jeske
# ...'), and the last page holds ONE firm, '11 Capko Concrete Structures LLC' -- one number is no series,
# so it stayed in the name.  A lone rank number that continues the series stripped on the file's earlier
# pages (10 seen, this one 11) is stripped too; anywhere else a lone leading number stays ('4 Star ...').
_RANK_SERIES = {}


def _strip_rank_numbers(grid, header_row, pairs, lookback, rank_key=None):
    cols = sorted({c for pc, _ in pairs for c in (pc, pc - 1) if c >= 0})
    out = None
    seen = _RANK_SERIES.get(rank_key) if rank_key is not None else None
    for r in range(max(0, header_row - lookback), header_row):
        row = grid[r]
        lead = {c: _LEAD_RANK_RE.match(txt(row[c])) for c in cols if c < len(row) and txt(row[c])}
        lead = {c: m for c, m in lead.items() if m}
        nums = sorted(int(m.group(1)) for m in lead.values())
        series = len(nums) >= 2 and len(set(nums)) == len(nums) and nums[-1] - nums[0] == len(nums) - 1
        lone = (len(nums) == 1 and seen is not None and nums[0] >= 2 and (nums[0] - 1) in seen)
        if series or lone:
            if out is None:
                out = list(grid)
            new = list(row)
            for c, m in lead.items():
                new[c] = txt(row[c])[m.end():].strip()
            out[r] = new
            if rank_key is not None:
                _RANK_SERIES.setdefault(rank_key, set()).update(nums)
    return out if out is not None else grid


# (round 10, see bidder_names_for) a bidder form's firm label; a rank number in front of a firm
_FORM_FIRM_LABEL_RE = re.compile(
    r"^\W*(?:contractor|bidder|vendor|company|firm)(?:'?s)?(?:\s+name)?"
    r"(?:\W+(?:address|city|state|zip|phone|fax|e-?mail|name))*\W*$", re.I)
_LEAD_RANK_RE = re.compile(r"^\s*(\d{1,2})\s+(?=\S*[A-Za-z])(?=.*[A-Za-z]{2})")


# ---- a council packet's agenda-item STAMP in a name cell (parser round 3) ---
# A council packet stamps every page in a corner with its agenda item ('Item
# 12.'), and a tab printed edge to edge takes the stamp into its top-right cell,
# above the last firm: Grand Prairie's 2025-09-03 committee packet read Day
# Miar Road's 'Ed Bell Construction' as 'Item 12. Ed Bell Construction', and
# its Fish Creek award packet 'A T Construction, LLC' as 'Item 20. A T
# Construction, LLC' -- the same firm as two bidders downstream.  An opening
# 'Item <number>.' (with its period, in front of more text) is the stamp.
_AGENDA_STAMP_RE = re.compile(r"^\s*item\s*#?\s*\d{1,3}[a-z]?\.\s+(?=\S*[A-Za-z])", re.I)


# ---- 'Contractor | firm', 'Address | ...': a bidder block's own LABELS -------
# Forney's tabs head every bidder's block with a small form, labels in the left
# column of the pair and values in the right: 'Contractor | Estrada Concrete
# Company, LLC', 'Address | 6150 Skyline Drive', 'City, State | ...', 'Phone |
# ...'.  The pair's name cell then reads 'Contractor Jeske Construction
# Company Address' (CIP 252, all 49 sheets' names, the same firm twice
# downstream).  A leading 'Contractor' / 'Bidder' / 'Vendor' (+ 'Name') label
# in front of more words, and a trailing 'Address' / 'Phone' / 'City, State'
# label, are no part of the firm.  ('... General Contractor' at the END of a
# name is the firm's own word and stays.)
_BLOCK_LABEL_HEAD_RE = re.compile(
    r"^\s*(?:(?:contractor|bidder|vendor|respondent|company|firm)(?:\s+name)?|"
    # (round 10) one city's 'Bidders Name & Address' over every firm (the names
    # went out as 'Bidders Name & Address Texas Standard Construction Ltd'); 'Name of Bidder'.  The
    # plural / possessive only before 'Name': 'Contractors Plus Roofing & Construction' is a firm.
    r"(?:contractor|bidder|vendor|respondent|company|firm)(?:'?s'?)?\s+name(?:\s*(?:&|and|/)\s*address)?|"
    r"name\s+of\s+(?:bidder|contractor|vendor|firm|company))"
    r"\s*[:\-]?\s+(?=\S)",
    re.I)
_BLOCK_LABEL_TAIL_RE = re.compile(
    r"\s+(?:address|phone|fax|e-?mail|city\s*,?\s*state(?:\s*,?\s*zip)?)\s*:?\s*$", re.I)


_CONTACT_LABEL_RE = re.compile(
    r"^\s*(?:address|phone|fax|e-?mail|city\s*,?\s*state(?:\s*,?\s*zip)?|contractor|bidder|"
    r"vendor)\b", re.I)


def _block_label_strip(cell):
    s = txt(cell)
    t = _BLOCK_LABEL_TAIL_RE.sub("", _BLOCK_LABEL_HEAD_RE.sub("", s)).strip()
    if not re.search(r"[A-Za-z]{2}", t) or _CONTACT_LABEL_RE.fullmatch(t):
        return s
    return t


# ---- a name printed across its pair's two columns --------------------------
# A firm's name is centred over its 'Unit Price | Amount' pair; where the
# table rules the names row through the middle of the pair, the name is cut
# at the rule mid-word: Cedar Hill PW23-0009 page 2 reads 'EAR
# Telecommunicat | ions, LLC DBA EARTC', 'Texas Standard C | onstruction,
# Ltd.', 'Durable Spe | cialties, Inc.' -- three firms page 1 names in full.
# The right half is joined back only when it CONTINUES a word (it opens in
# lower case after a letter); a second cell that starts a word of its own is
# something else and is left alone.  And the walk's look one column to the
# left never takes a CODE for a name ('CDH24307', the project number cut at
# the same rule, sat left of the first pair): one token, letters and three or
# more digits, alone in the bidder columns' part of its row (a row of codes,
# one per bidder -- Collin County 2025-259's 'Quote No.' row -- is left to
# the caption-row logic).
_CODE_TOKEN_RE = re.compile(r"^(?=\S*[A-Za-z])(?=(?:\S*\d){3})\S+$")


def _name_split_at_rule(left, right):
    a, b = txt(left), txt(right)
    if a and b and a[-1].isalpha() and b[0].islower():
        return a + b
    return left


def _name_rest_at_rule(right):
    """The right half of a name cut between words, in a row cut mid-word
    elsewhere: words, no money or number."""
    b = txt(right)
    return (bool(b) and b[0].isalpha() and num(b) is None and not ADDRESS_RE.search(b)
            and not _ADDR_ANY_RE.search(b))


# ---- an ESTIMATE caption over the engineer's firm name ---------------------
# (Where the estimate's own name cell is blank and the walk took the name of
# the column to its left -- Dallas County 2026-006-7091 prints 'ENGINEER's
# ESTIMATE' over a pair whose name cell is empty, beside non-responsive
# 'Vendor No. 9 / Dredge Heavy Construction' -- the column is the caption
# alone: it was read as a bidder named for the vendor.)
# A caption row can label each column above the firm row: NRH RFB 24-021
# (Amundson Drive) prints 'ENGINEER'S ESTIMATE | BIDDER 1 | BIDDER 2 | ...'
# over 'WESTRA CONSULTANTS, LLC | TEX-PRO CONSTRUCTION, LLC | ...' (and 'BID
# BOND NA' under the estimate only).  The walk stops at the firm, so the
# column went out as a bidder named for the consultant -- the second-lowest
# 'bid'.  Where the nearest text above a column's name is an estimate caption
# and the same row labels another pair's column with something else ('BIDDER
# 1'), the caption is kept in front of the name, as the corpus already prints
# it in one cell ("ENGINEER'S ESTIMATE Kimley-Horn and Associates, Inc"), so
# ENGINEER_RE flags the column.
def _estimate_caption_above(grid, r, pc, pairs, lookback=8):
    if r is None:
        return ""
    for rr in range(r - 1, max(-1, r - 1 - lookback), -1):
        row = grid[rr]
        here = [txt(row[c]) for c in (pc, pc - 1) if 0 <= c < len(row) and txt(row[c])]
        if not here:
            continue
        cap = here[0]
        if not (ENGINEER_RE.search(cap) and len(cap) <= 60):
            return ""
        others = [txt(row[p]) for p, _ in pairs if p != pc and p < len(row) and txt(row[p])]
        return cap if any(not ENGINEER_RE.search(o) for o in others) else ""
    return ""


_EST_CAPTION_RE = re.compile(r"estimat|\be?opcc?\b|opinion\s+of\s+probable", re.I)


# ---- the row of names printed UNDER the caption row ------------------------
# bidder_names_for only walks UP.  Some templates print the captions first and
# the firms on the next row: Frisco 2203-047 Meadow Hill Drive heads its five
# bidders 'Unit Price | Extended Amount' and names them one row lower (605
# priced cells), Coppell 2021-5552 Cambria/Wise Way prints 'Unit Price |
# Extended Amount' at the very top of the table with QUALITY EXCAVATION, JESKE,
# TISEO and AXIS on the row beneath (228 cells) -- every one dropped as
# no_bidder_name.  Read only for a pair that found no name above, only from the
# one or two rows directly under the header, and only while those rows carry
# no number in ANY money column (the first priced row is data, and the search
# stops there).  The names must be a ROW of them -- two or more columns named,
# and not all alike ('Yes | Yes' is a caption row) -- unless the tab has a
# single bidder.  The row itself has no prices, so it never yields a record.
# A firm says what it is: a legal suffix or a trade word.  Asked of a name
# that has no second column to vouch for it (_name_candidate, lone=True).
_FIRM_WORD_RE = re.compile(
    r"\b(?:inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|companies|"
    r"lp|l\.p|llp|pllc|dba|construction|constructors?|contracting|contractors?|services?|"
    r"group|enterprises?|industries|paving|utilit(?:y|ies)|concrete|excavation|excavating|"
    r"builders?|solutions|supply|systems|partners|associates|engineering|engineers|"
    r"landscap\w*|equipment|materials|electric\w*|plumbing|infrastructure|development|works|"
    r"sitework|civil|underground|pipeline|trucking|erosion|environmental|structures|"
    r"holdings|technolog\w*|consult\w*|mechanical|irrigation|fenc\w*|roofing|asphalt|"
    r"striping|traffic|demolition|dredg\w*|marine|restoration|grading|earthworks?|sawing|"
    r"coatings?)\b", re.I)


def _name_candidate(v, lone=False):
    """A cell the NEW name paths (names_below_header, names_above_table) may
    read as a firm: bidder-shaped, not a caption, two letters running (a blank
    bid form's '$ _________' price blanks are no names -- NRH 21-011), and no
    amount in it (Grand Prairie's Headwall Creek '25% Contingency $3,318.75';
    Arlington's Lakewood Dr tab, whose interleaved text gave 'e$m b e d m e n
    2 t,7 &0. 0b0ac').  A LONE name -- the only column named -- must also say
    what it is (_FIRM_WORD_RE): read from one column, the row under a header is
    as often another table's caption row -- 'Predecessors' (a Gantt chart in
    Grand Prairie's Briar Hill packet), 'Numeric' (Lewisville's LLELA bid
    form), 'Coded Values' -- or a person ('Claire Yancey')."""
    t = txt(v)
    if not (t and looks_like_bidder(t) and not _caption_only(t)
            and re.search(r"[A-Za-z]{2}", t) and not re.search(r"\$|\d[\d,]*\.\d\d\b", t)):
        return False
    # nor a contact line ('Phone 972-907-1133' over Forney CIP 252's
    # Boardwalk column, the line nearest the table that 'named' two pairs)
    if _PHONE_RE.search(t) or re.match(
            r"^\s*(?:address|phone|fax|e-?mail|city\s*,?\s*state)\b", t, re.I):
        return False
    return not lone or bool(_FIRM_WORD_RE.search(t))


def names_below_header(grid, header_row, pairs, max_rows=2):
    """{price col: name} from a names row directly under the header, or {}."""
    money = [c for p in pairs for c in p]
    for r in range(header_row + 1, min(len(grid), header_row + 1 + max_rows)):
        row = grid[r]
        if any(num(row[c]) is not None for c in money if c < len(row)):
            return {}
        got = {pc: row[pc] for pc, _ in pairs
               if pc < len(row) and row[pc] and _name_candidate(row[pc])}
        if len(got) == 1 and not _name_candidate(next(iter(got.values())), lone=True):
            got = {}
        if len(got) >= min(2, len(pairs)):
            if len(got) >= 2 and len({txt(v).lower() for v in got.values()}) == 1:
                continue                     # a caption repeated over every column
            return {pc: (strip_address(v) or v) for pc, v in got.items()}
    return {}


KNOWN_UNITS = set(UNIT_MAP.values())


def infer_headerless_layout(grid):
    """Some bid tabs carry NO header row at all -- the first row holds the bidder
    names and every row after it is data. Infer the columns from content instead:

        item_no | quantity | unit | description | price | total | price | total ...

    Note the column ORDER varies (quantity before description here, after it
    elsewhere), so each role is identified by what its cells look like, not by
    position. Returns a synthetic header row, or None if the shape is unclear.
    """
    body = [r for r in grid[1:] if any(r)]
    if len(body) < 4:
        return None
    width = max(len(r) for r in body)
    if width < 6:
        return None

    def col(i):
        return [(r[i] if i < len(r) else "") for r in body]

    numeric_frac, unit_frac, textlen = [], [], []
    for i in range(width):
        vals = col(i)
        nonempty = [v for v in vals if v] or [""]
        numeric_frac.append(sum(num(v) is not None for v in nonempty) / len(nonempty))
        unit_frac.append(sum(norm_unit(v) in KNOWN_UNITS and v != "" for v in nonempty)
                         / len(nonempty))
        textlen.append(sum(len(v) for v in nonempty) / len(nonempty))

    # The money block is the run of numeric columns at the right edge.  An
    # EMPTY spacer column between two bidders' blocks -- Dallas County prints
    # one after every 'Total Unit Price | Extension' pair -- used to end the
    # run, so only the right-most bidder was read.  A spacer (no number in any
    # row, at most one filled cell) is now passed over; a pair may not straddle
    # one, and when the run had any, EVERY pair must prove itself below
    # (quantity x price == extension), not only the first.
    def spacer(i):
        vals = [v for v in col(i) if v]
        return len(vals) <= 1 and not any(num(v) is not None for v in vals)

    # (Only BETWEEN money columns: an empty column at the right edge still ends
    # the run, as before -- Arlington WU Oak St's non-responsive fourth bidder
    # leaves two such columns, and passing them made the inferred table one
    # bidder narrower than the header the next table inherits.)
    money = []
    i = width - 1
    while i >= 0 and (numeric_frac[i] >= 0.5 or (money and spacer(i))):
        if numeric_frac[i] >= 0.5:
            money.append(i)
        i -= 1
    money.reverse()
    # An ODD run: the quantity column sits flush against the money block and
    # is just as numeric, so the run ends one column too far left.  Mansfield
    # 21-4436 (US 287 utility relocation, dry riprap, hydromulch: ITEM | SPEC |
    # DESCRIPTION | UNIT | QUANTITY | 7 x (UNIT PRICE | AMOUNT)) has a 15-column
    # run and was refused outright.  The leftmost column of an odd run is taken
    # for the quantity only when it PROVES to be one -- quantity x the first
    # unit price == the first extension, the same test as below -- and the
    # table is refused, as before, when it does not.
    odd_qty = None
    if len(money) >= 3 and len(money) % 2:
        odd_qty, money = money[0], money[1:]
    n_money = len(money)
    if n_money < 2 or n_money % 2:
        return None
    money_pairs = [(money[k], money[k + 1]) for k in range(0, n_money, 2)]
    if any(t != p + 1 for p, t in money_pairs):
        return None                       # a spacer inside a pair: not price | total
    spaced = n_money != money[-1] - money[0] + 1   # a spacer between the pairs
    first_money = money[0]
    if first_money < 3:
        return None

    unit_col = max(range(first_money), key=lambda j: unit_frac[j])
    if unit_frac[unit_col] < 0.5:
        return None
    cand = [j for j in range(first_money) if j != unit_col]
    desc_col = max(cand, key=lambda j: textlen[j])
    qty_cands = [j for j in cand if j != desc_col]

    # The item-number column and the quantity column are BOTH ~100% numeric, so
    # max(numeric_frac) is a tie and Python's max() returns the FIRST maximum --
    # the leftmost, which is the item number.  The quantity then read as an item
    # number and vice versa (mesquite 23-6622 item 39 "Concrete Sidewalk" 6,200
    # SY became item_no='6,200' / quantity=39), producing 2,381 arithmetically
    # impossible rows: 87.9% of every ext_mismatch in the library.
    #
    # Break the tie on evidence instead of column order: the real quantity is
    # the column that satisfies quantity x unit_price == extended against the
    # first bidder's money pair.  39 x 65 = 2,535 fails; 6,200 x 65 = 403,000
    # matches the printed total.
    def qty_consistency(j):
        ok = tot = 0
        for r in body:
            q = num(r[j]) if j < len(r) else None
            p = num(r[first_money]) if first_money < len(r) else None
            e = num(r[first_money + 1]) if first_money + 1 < len(r) else None
            if q is None or p is None or e is None:
                continue
            tot += 1
            if abs(q * p - e) / max(abs(e), 1.0) <= 0.005:
                ok += 1
        return (ok / tot) if tot else 0.0

    qty_col = None
    if qty_cands:
        scored = sorted(((qty_consistency(j), j) for j in qty_cands), reverse=True)
        if scored and scored[0][0] >= 0.5:
            qty_col = scored[0][1]
        elif odd_qty is None:
            # No column reproduces the printed totals; fall back to the old
            # numeric-density rule rather than refuse the file outright.
            qty_col = max(qty_cands, key=lambda j: numeric_frac[j])
    if odd_qty is not None and qty_col != odd_qty:
        return None           # the odd column is no proven quantity: refuse, as before
    if qty_col is None or numeric_frac[qty_col] < 0.5:
        return None
    if spaced:
        # every pair across a spacer must extend on the quantity column
        for p, t in money_pairs:
            ok = tot = 0
            for r in body:
                q = num(r[qty_col]) if qty_col < len(r) else None
                pv = num(r[p]) if p < len(r) else None
                e = num(r[t]) if t < len(r) else None
                if q is None or pv is None or e is None:
                    continue
                tot += 1
                ok += abs(q * pv - e) / max(abs(e), 1.0) <= 0.005
            if not tot or ok / tot < 0.5:
                return None
    item_col = next((j for j in cand if j not in (desc_col, qty_col)), None)

    synth = [""] * width
    if item_col is not None:
        synth[item_col] = "Item"
    synth[desc_col] = "Description"
    synth[unit_col] = "Unit"
    synth[qty_col] = "Quantity"
    for p, t in money_pairs:
        synth[p] = "Unit Price"
        synth[t] = "Total"
    return synth


def _synth_header_at(grid, synth):
    """Index at which rows_from_grid inserts the inferred header row.

    It used to go after grid[0] unconditionally, on the assumption that the
    first row holds the bidder names.  Two shapes break that assumption:
      * a CONTINUATION table -- every row is an item and the names are
        inherited -- had its first item read as the names row and silently
        lost (Frisco 2510-007 Dallas Parkway: P1 Mobilization, all six columns);
      * a title row above the row that names the bidders (Frisco 2109-116
        Upper Reuse: 'Bid Tab - Upper Reuse ...' then 'Item Description | Spec
        Item | ... | R Construction | | Belt Construction | ...'): the names
        row became data and the walk up found only the title.
    So the header goes directly above the first PRICED row (a number in some
    unit-price column): at 0 when that is grid[0]; above row k when every row
    between grid[0] and it is a multi-cell row and none is a section banner;
    otherwise after grid[0] as before -- a banner ('ALTERNATE #1') or a
    one-cell sub-project label must stay on the data side of the header, where
    it opens its section."""
    price_cols = [k for k, h in enumerate(synth) if h == "Unit Price"]

    def priced(row):
        return any(num(row[k]) is not None for k in price_cols if k < len(row))

    first = next((i for i, row in enumerate(grid) if priced(row)), None)
    if first is None or first == 1:
        return 1
    if first == 0:
        return 0
    for row in grid[1:first]:
        filled = [c for c in row if c]
        # An EMPTY spacer row is neither a banner nor a one-cell label.  It
        # used to stop the move: Rowlett 2024-02 (pump-station tank, 16
        # bidders on 6 pages) prints a firm title on grid[0], the names on
        # grid[1] and a blank ruled row above the first item, so on pages 1,
        # 3 and 6 the names row became data, those 7 bidders went unnamed,
        # and page 3 took page 2's three names instead.
        if not filled:
            continue
        if len(filled) < 2 or any(section_banner(c) for c in filled):
            return 1
    # Moved down, the header lets the walk see every row above it, and the walk
    # takes the NEAREST name-like cell: Collin County 2025-020 prints the firms
    # on grid[0] and the purchasing co-op ('Choice Partners', 'BuyBoard') on
    # the row under them, and 2025-03-31's goods sheet has the firm on grid[0]
    # and a 'Package' caption on the row under it -- both read the wrong row.
    # So the header moves down only when grid[0], the old names row, names
    # nobody: then (Upper Reuse) the names are on a lower row.
    pairs = detect_price_pairs(synth)
    if any(bidder_names_for([grid[0], synth], 1, pairs, skip_captions=True).values()):
        return 1
    return first


# ---- captions over the wrong cells: QUANTITY | UNIT above 'LS' | '1' -------
# Mansfield 21-4092 (paving + drainage: RCP, headwalls) heads its columns
# 'QUANTITY | UNIT' and prints 'LS | 1', 'CY | 400', 'LF | 54' beneath them;
# Frisco 2205-061 does the same under 'Quantity | Units'.  Every row then read
# a number as its unit, read_pdf_best's unit gate (rightly) refused the whole
# parse, and both lettings yielded nothing.  The cells prove which is which:
# when at least 80% of the priced rows show a NUMBER under the unit caption and
# a known UNIT under the quantity caption (and at most 20% the other way), the
# two columns are swapped.  A tab whose captions fit its cells never meets it.
def _swap_unit_qty_by_content(grid, header_row, pairs, meta, stats=None):
    u, q = meta.get("unit"), meta.get("qty")
    if u is None or q is None or u == q:
        return meta
    tot = num_u = unit_q = unit_u = num_q = 0
    for row in grid[header_row + 1:]:
        if not any(pc < len(row) and num(row[pc]) is not None for pc, _ in pairs):
            continue                                 # item rows only
        a = row[u] if u < len(row) else ""
        b = row[q] if q < len(row) else ""
        if not a and not b:
            continue
        tot += 1
        num_u += num(a) is not None
        unit_u += bool(a) and norm_unit(a) in KNOWN_UNITS
        unit_q += bool(b) and norm_unit(b) in KNOWN_UNITS
        num_q += num(b) is not None
    if (tot >= 3 and num_u >= 0.8 * tot and unit_q >= 0.8 * tot
            and unit_u <= 0.2 * tot and num_q <= 0.2 * tot):
        if stats is not None:
            stats["unit_qty_columns_swapped"] = stats.get("unit_qty_columns_swapped", 0) + 1
        return dict(meta, unit=q, qty=u)
    return meta


# ---- the DESCRIPTION column under a caption that does not say so -----------
# North Richland Hills heads its item text 'Spec. Item' (RFB 24-033, Tributary
# CB-1: 'Item No. | Spec. Item | Est. Quantity | Unit'), 'Spec.' (Bid 6347) or
# 'NAME OF PAY ITEM WITH UNIT PRICE IN WORDS' (Bid 6443), and no caption is
# 'DESCRIPTION': every row of those lettings went out with an EMPTY
# description, although the words sit in their own column on every row.  A
# header with no description column at all takes it from the cells: among the
# columns left of the money block that are not the item, unit or quantity
# column, the one whose cells are WORDS (two or more letters running, not a
# unit code, not a number) on at least 60% of the priced rows, the wordiest
# (most letters per cell) where several are.  'Spec Item' columns holding
# 'NCTCOG 203.1' next to a 'Name of Pay Item' column (Bid 6123) lose to the
# names.  A header that names its description column is never touched, and
# only a header that names its item, unit and quantity columns is completed:
# without them the columns are not understood -- Collin County's goods quotes
# ('| | Qty | Price | Extended |' under a block of quote numbers) and NRH
# 3321's second street (a caption row of prices only) would have gone out
# with quote numbers for bidders and no quantities.
def _split_merged_item_caption(grid, header_row, hdr, pairs, meta, stats=None):
    """Round 7 (.28): ONE caption cell 'ITEM NO. ITEM DESCRIPTION' (or 'Item No.
    Item Description Quantity Unit') printed over two or more columns binds the
    item AND the description to its first column, and every row's description
    is then its item number ("P01", "A-4": Frisco 2603-054, Trophy Club Bobcat
    Blvd and Forest Hill Dr, Highland Park Hackberry Creek, Kaufman Crestview).
    When that column holds codes in the priced rows (80%) and a column to its
    right with an EMPTY caption holds words (60%), that column is the
    description.  ONLY the description: a quantity or unit the merged caption
    also names ('Item No. Item Description Quantity Unit', Hackberry Creek) is
    left to the rules that find them now -- remapping those changes the
    arithmetic and unit checks read_pdf_best chooses a strategy on, and in
    the corpus it flipped 11 files between the table and coordinate readings
    (measured in handoff/scratchpad/parser_r7: mostly better, not all), which is a
    separate change to verify on its own."""
    c0 = meta.get("item")
    if c0 is None or meta.get("desc") != c0 or not pairs:
        return meta
    cap = txt(hdr[c0]) if c0 < len(hdr) else ""
    caps = cap + " " + (_squeeze_letters(cap) or "")
    if not DESC_HDR_STRONG.search(caps):
        return meta
    rows = [row for row in grid[header_row + 1:]
            if any(pc < len(row) and num(row[pc]) is not None for pc, _ in pairs)]
    if len(rows) < 3:
        return meta
    filled = [txt(row[c0]) for row in rows if c0 < len(row) and txt(row[c0])]
    if not filled or sum(1 for v in filled if _ITEM_CODE_RE.match(v)) < 0.8 * len(filled):
        return meta
    taken = {meta.get("unit"), meta.get("qty")}
    free = [c for c in range(c0 + 1, pairs[0][0])
            if not txt(hdr[c] if c < len(hdr) else "") and c not in taken]

    def share(c, test):
        cells = [txt(row[c]) if c < len(row) else "" for row in rows]
        return sum(1 for v in cells if v and test(v)) / float(len(rows))
    dc = next((c for c in free if share(c, lambda v: not desc_is_code_only(v) and num(v) is None
                                         and norm_unit(v) not in KNOWN_UNITS) >= 0.6), None)
    if dc is None:
        return meta
    out = dict(meta, desc=dc)
    if stats is not None:
        stats["merged_item_caption_split"] = stats.get("merged_item_caption_split", 0) + 1
    return out


def _desc_column_by_content(grid, header_row, pairs, meta):
    """The column index holding the item descriptions, or None."""
    if meta.get("desc") is not None or not pairs:
        return None
    if any(meta.get(k) is None for k in ("item", "unit", "qty")):
        return None
    taken = {meta.get(k) for k in ("item", "unit", "qty")}
    cand = [c for c in range(pairs[0][0]) if c not in taken]
    if not cand:
        return None
    rows = [row for row in grid[header_row + 1:]
            if any(pc < len(row) and num(row[pc]) is not None for pc, _ in pairs)]
    if len(rows) < 3:
        return None
    best, best_letters = None, 0.0
    for c in cand:
        cells = [txt(row[c]) if c < len(row) else "" for row in rows]
        wordy = [s for s in cells if s and re.search(r"[A-Za-z]{2}", s) and num(s) is None
                 and norm_unit(s) not in KNOWN_UNITS]
        if len(wordy) < 0.6 * len(rows):
            continue
        letters = sum(sum(ch.isalpha() for ch in s) for s in wordy) / len(rows)
        if letters > best_letters:
            best, best_letters = c, letters
    return best


# ---- (round 11, .32) the UNIT column under a caption that does not say so ---------------------------
# A unit column the header does not name was never read: Highland Park's Hackberry Creek tab prints ONE
# merged caption 'Item No. Item Description Quantity Unit' over four columns, Keller's and Mansfield's
# 'PAY ITEM QTY UNIT ITEM DESCRIPTION' template stacks it over the first column, Bedford's 'Unit of
# Measure' sits on the row above the price captions, Justin's and Mansfield's 2025 drainage tab leave the
# unit column's caption blank, Frisco's bid-system export garbles it ('eUnitof') -- every row of those
# lettings went out with no unit, so none could be priced or trained on.  The units are printed, one per
# row, in their own column.  Where the header names no unit column, a column left of the money block that
# is not the item, description or quantity column is the unit column when its cells on the priced rows
# are units (UNIT_MAP) -- at least three, at least 80% of the column's non-empty cells and at least half
# of the priced rows; the column with the most such cells where several qualify.  Only cells that ARE a
# unit are read from it (rows_from_grid): a word or a number in it is no unit and the row stays without
# one, so nothing is guessed.
def _unit_column_by_content(grid, header_row, pairs, meta):
    """The column index holding the units of measure, or None (see above)."""
    if meta.get("unit") is not None or not pairs:
        return None
    rows = [row for row in grid[header_row + 1:]
            if any(pc < len(row) and num(row[pc]) is not None for pc, _ in pairs)]
    if len(rows) < 3:
        return None
    taken = {meta.get(k) for k in ("item", "desc", "qty")}
    best, best_n = None, 0
    for c in range(pairs[0][0]):
        if c in taken:
            continue
        cells = [txt(row[c]) if c < len(row) else "" for row in rows]
        filled = [v for v in cells if v]
        units = [v for v in filled if norm_unit(v) in KNOWN_UNITS and not NUMERIC_UNIT_RE.match(v)]
        if len(units) >= 3 and len(units) >= 0.8 * len(filled) and len(units) >= 0.5 * len(rows) \
                and len(units) > best_n:
            best, best_n = c, len(units)
    return best


# ---- (round 11, .32) a QUANTITY cell that carries its unit -------------------------------------------
# Some tabs print the unit in the quantity cell -- '154.83 AC', '1 LS', '124,600 CY' (the Village
# Estates development proposal tab, Denton County) -- and num() reads no number from it: the row lost
# its quantity and its unit.  A cell that is exactly a number and a unit of measure (UNIT_MAP), in that
# order, is both.  Only where the row has no unit cell of its own.
_QTY_UNIT_CELL_RE = re.compile(r"^\s*(\d[\d,]*(?:\.\d+)?)\s*([A-Za-z][A-Za-z.]{0,7})\s*$")


def split_quantity_unit(cell):
    """(quantity, unit as printed) of a quantity cell '154.83 AC', or None."""
    m = _QTY_UNIT_CELL_RE.match(txt(cell))
    if not m:
        return None
    u = m.group(2)
    if norm_unit(u) not in KNOWN_UNITS or norm_unit(u) in ("LOT", "CASE", "BOX", "PAIR", "REAM", "DOZ", "MIL",
                                                          "BTL", "PKG", "HD", "CYC"):
        return None
    q = num(m.group(1))
    return (q, u) if q is not None else None


# ---- two QUANTITY columns: the one the extensions are computed on -----------
# detect_meta_cols takes the first quantity caption, and a tab may print two:
# Frisco Bid 2402-066 (Hillcrest Road) heads 'Unit | Plan Quantity | Bid
# Quantity | Unit' and every bidder's total is the BID quantity x unit price
# (P05 message signs: plan 2, bid 4; P06 temporary asphalt: plan 0, bid 400).
# Read on the plan quantity, 28 rows a bidder failed quantity x price =
# extension and left the panel ($1.86M of KG Traffic's $5,504,378.39 low bid).
# Where the header holds two or more quantity captions left of the money, the
# column whose numbers reproduce MORE of the printed extensions is the
# quantity; a tie keeps the first, as before.
def _qty_column_by_arithmetic(grid, header_row, hdr, pairs, meta, stats=None):
    q0 = meta.get("qty")

    def agree(c, checked=False):
        n = m = 0
        for row in grid[header_row + 1:]:
            q = num(row[c]) if c < len(row) else None
            if q is None:
                continue
            for pc, tc in pairs:
                up = num(row[pc]) if pc < len(row) else None
                ext = num(row[tc]) if tc < len(row) else None
                if up and ext:
                    m += 1
                    if abs(q * up - ext) <= _QTY_TOL * max(abs(ext), 1.0):
                        n += 1
        return (n, m) if checked else n
    if q0 is not None and q0 in (meta.get("item"), meta.get("desc")):
        # ONE header cell naming the item (or description) and the quantity
        # -- 'Line # Description MfgQTY UOM' over Lancaster RFP 2022-12's whole
        # meta block -- gives that column as both, and its numbers (the item
        # numbers) contradict most printed extensions: no quantity column
        # (recover_quantity_from_extensions finds them where columns agree).
        # Where nothing can be checked (no extensions) it is left alone.
        n, m = agree(q0, checked=True)
        if m and 2 * n < m:
            return dict(meta, qty=None)
        return meta
    cands = [i for i, h in enumerate(hdr[:pairs[0][0]]) if h and QTY_HDR.search(h)
             and (i == q0 or i not in (meta.get("item"), meta.get("desc"), meta.get("unit")))]
    if q0 is None or q0 not in cands or len(cands) < 2:
        return meta
    score = {c: agree(c) for c in cands}
    best = max(cands, key=lambda c: (score[c], -cands.index(c)))
    if score[best] > score[q0]:
        if stats is not None:
            stats["qty_column_by_arithmetic"] = stats.get("qty_column_by_arithmetic", 0) + 1
        return dict(meta, qty=best)
    return meta


# ---- a stacked bidder block: a caption row repeated under NEW names ---------
# Keller 25-346 (Bear Creek Parkway bridge erosion protection) prints ten
# bidders as three blocks of four 'UNIT COST | TOTAL' pairs, each block under
# its own row of names and its own copy of the caption row, and pdfplumber
# returned the first two blocks as ONE table.  The names were read once, above
# the first caption row, so Cole, FNH, Mann Robinson and Precision Road's 15
# items each were filed under AMS, Bernal, Black Fox and C. Green Scaping:
# AMS 'bid' $1,043,513 (its $513,213 plus Cole's $530,300) and lost the
# letting it won.  A row that repeats the header's price pairs exactly is a
# caption row; the names above it -- read the same way as the first block's,
# from the rows after the last row that carried an amount -- name every pair
# below it.  Only a names row that names a pair differently starts a new
# block, and it names every pair (a pair it leaves unnamed has no bidder in
# that block: Keller's third block prints '-' over its two empty pairs).  A
# caption row repeated under the same names, or under no names, changes
# nothing -- and neither does one under the SAME firms again: a new block
# names new bidders, each once.  Cedar Hill's US 67 Green Ribbon tab repeats
# its caption row on page 5 under 'A&B | C. GREEN | CENTRAL NORTH | JB & CO
# | JB & CO' -- a stale copy of the names in another order, Pacheco Koch's
# estimate left out -- while every column total it prints follows the names
# above the first caption row.
def _block_names(grid, start, r, pairs, current=None):
    """{price col: name} for a caption row grid[r] repeated inside a table,
    read from grid[start:r] only; {} when those rows name no new firm."""
    sub = grid[start:r + 1]
    fresh = bidder_names_for(sub, len(sub) - 1, pairs)
    if not any(fresh.get(pc) and _name_candidate(fresh[pc]) and not PLACEHOLDER_RE.match(fresh[pc])
               for pc, _ in pairs):
        return {}

    def key(v):
        return re.sub(r"[^a-z0-9]", "", txt(v).lower())
    got = [key(fresh[pc]) for pc, _ in pairs if fresh.get(pc) and key(fresh[pc])]
    old = {key(v) for v in (current or {}).values() if v and key(v)}
    if len(set(got)) != len(got) or old & set(got):
        return {}
    # ... and they are firms: a caption over the price columns ('Numeric' in
    # Lewisville's e-bid export of its kayak-launch letting) names nobody.
    if not all(_FIRM_WORD_RE.search(fresh[pc]) for pc, _ in pairs if fresh.get(pc)):
        return {}
    return {pc: (fresh.get(pc) or "") for pc, _ in pairs}


# ---- an item's PRICES ruled into a row of their own, above it --------------
# A tall item row whose numbers are set higher than its words can come out of
# pdfplumber as two rows: the prices alone, then item number, description,
# quantity and unit with empty price cells.  Mesquite 21-5712 (Bid 2022-009)
# prints item 11 'REMOVE AND REPLACE CONCRETE STEPS ...  10 CY' that way on
# every bidder page after the first; its prices row carried only hidden
# text ('MOBILIZATION', clipped by the page) and item 11 was read as a
# 'MOBILIZATION' row with no number, quantity or unit -- or, once hidden text
# is not read, lost.  The two rows are one item when the first holds money in
# the bidders' columns and nothing else, the second holds the item and no
# money there, and the second's quantity times each price is the extension
# beside it, in every column (two or more).
def merge_price_row_above_item(grid, header_row, pairs, meta, stats=None):
    money = {c for p in pairs for c in p}
    keys = [meta.get(k) for k in ("item", "desc", "unit", "qty")]
    if meta.get("qty") is None or meta.get("unit") is None:
        return grid
    out = [list(r) for r in grid]
    for r in range(header_row + 1, len(out) - 1):
        a, b = out[r], out[r + 1]
        if any(txt(a[c]) for c in range(len(a)) if c not in money):
            continue
        if any(i is not None and i < len(b) and txt(b[i]) == "" for i in keys[2:]):
            continue
        if not any(i is not None and i < len(b) and txt(b[i]) for i in keys[:2]):
            continue
        if any(c < len(b) and txt(b[c]) for c in money):
            continue
        if meta["qty"] >= len(b) or meta["unit"] >= len(b):
            continue
        q = num(b[meta["qty"]])
        if not q or norm_unit(txt(b[meta["unit"]])) not in KNOWN_UNITS:
            continue
        ok = 0
        for pc, tc in pairs:
            up = num(a[pc]) if pc < len(a) else None
            ext = num(a[tc]) if tc < len(a) else None
            if up is None and ext is None:
                continue
            if up is None or ext is None or abs(q * up - ext) > _QTY_TOL * max(abs(ext), 1.0):
                ok = -1
                break
            ok += 1
        if ok < min(2, len(pairs)):
            continue
        for c in money:
            if c < len(a) and c < len(b):
                b[c] = a[c]
        out[r] = [""] * len(a)
        if stats is not None:
            stats["price_rows_merged_down"] = stats.get("price_rows_merged_down", 0) + 1
    return out


# ---- a unit price and its extension in ONE cell ------------------------------
# A rule missing between a bidder's UNIT PRICE and TOTAL columns hands
# pdfplumber both amounts in the unit-price cell and an empty total cell:
# Arlington PWDR22005 prints Alternate A (199A Green Cement, 1 LS) for its
# second bidder as '$ 1.10 | $ 1.10', read '$ 1.10 $ 1.10' | '' -- num() makes
# nothing of the pair and that bidder's alternate line was lost.  A cell of
# exactly two '$' amounts beside an EMPTY total cell is split into the two,
# only when the quantity proves it (quantity -- 1 when none is printed --
# times the first is the second, to the cent), and only when another bidder's
# pair on the same row reads whole -- a unit price and a total in their own
# cells -- so the row's columns are right and the glue is one missing rule.
# Without that proof it stays: Collin County's supplier tabs glue EVERY
# bidder's pair on some rows, and there the glued row is as often the
# document's 'Bid Grand Total' line (2021-173) as an item.
_TWO_MONEY_RE = re.compile(r"^\$\s*(\d[\d, ]*\.\d{2})\s*\$\s*(\d[\d, ]*\.\d{2})$")


def split_glued_price_total(row, pairs, qty):
    """The row with each 'unit $ total' cell beside an empty total cell split
    into its two columns where the quantity proves it; the row itself if none."""
    if not any(pc < len(row) and tc < len(row) and num(row[pc]) is not None
               and num(row[tc]) is not None for pc, tc in pairs):
        return row
    out = None
    for pc, tc in pairs:
        if pc >= len(row) or tc >= len(row) or txt(row[tc]):
            continue
        m = _TWO_MONEY_RE.match(txt(row[pc]))
        if not m:
            continue
        a, b = num(m.group(1)), num(m.group(2))
        if a is None or b is None or abs((1.0 if qty is None else qty) * a - b) > 0.011:
            continue
        out = out or list(row)
        out[pc], out[tc] = m.group(1), m.group(2)
    return out or row


def lump_sum_amount_prices(item_no, desc, unit_raw, qty, row, pairs, prices):
    """The prices of a lump-sum row printed as its amounts only (see
    rows_from_grid), or None when the row is not one.

    An ALLOWANCE is one lump amount too: Mesquite 25-7575 (Bid 2025-013)
    prints item 12 'Irrigation system repair allowance  -  AL' with an empty
    unit-price cell and $2,500.00 in every bidder's extension, so the row read
    as a banner and every bidder's total came out $2,500 short of the printed
    TOTAL BASE.  (Its quantity '-' reads as none; recover_quantity_from_
    extensions then gives it 1, which every column's amount / price agrees on.)"""
    if not ((item_no or desc) and norm_unit(unit_raw) in ("LS", "ALLOW")
            and (qty is None or qty == 1)):
        return None
    if all(v is None for _, v in prices):
        if all(tc < len(row) and (num(row[tc]) or 0) > 0 for _, tc in pairs):
            return [(pc, num(row[tc])) for (pc, tc) in pairs]
        return None
    # ... and a lump sum that SOME bidders print as the amount only (parser
    # round 3): Farmers Branch Creek Erosion Repair Reach 3 (Bid 2021-12) prints
    # the owner's $80,000 'UNFORSEEN ITEMS' allowance with Stoic's unit price
    # and amount, and only the amount for the five others, so their row was
    # read without a price and lost: JB&Co parsed $671,799 against a printed
    # grand total of $751,799 and 'beat' the printed low bid ($750,000).  For
    # one lump sum a column with no unit price and a positive amount bid that
    # amount; a column with neither, or with no amount, stays unpriced.
    # Not a deduction: 'Minus Base Bid Item# 13' prints its amounts in
    # parentheses, which num() does not always see behind a '$' (Richardson
    # 05-22), and a credit is no amount bid.
    if re.match(r"^\W*(?:minus|less|deduct|credit)\b", desc or "", re.I):
        return None
    out, filled = [], False
    for (pc, tc), (_pc, v) in zip(pairs, prices):
        a = num(row[tc]) if tc < len(row) else None
        if tc < len(row) and "(" in txt(row[tc]):
            a = None
        if v is None and a is not None and a > 0:
            out.append((pc, a))
            filled = True
        else:
            out.append((pc, v))
    return out if filled else None


# ---- the banner text of a row, without the column captions beside it -------
# A banner is read from the cells LEFT of the money block, and some templates
# print a column caption in those cells on the same row: Cedar Hill's
# Parkerville EST Overflow tab heads each block 'No. | Base Bid' and 'No. |
# Alternate Bid' (the item column's caption beside the banner), so the row
# read 'No. Alternate Bid', was no banner, and the alternate's items stayed in
# the section before it ('BASE BID TOTAL', role base: +$6,216 on a $229,260
# bid).  Grand Prairie's Fish Creek tab repeats 'BASE BID (Section 2-
# Wastewater) | QUANTITY | UNIT' as a caption row.  Cells that are column
# captions only (_caption_only) are left out of the banner text; a row of
# nothing but captions is judged whole, as before.
def _banner_left(row, first):
    cells = [x for x in row[:first] if x]
    kept = [x for x in cells if not _caption_only(x)]
    return " ".join(kept or cells)


# ---- a banner printed ABOVE the table's own header -------------------------
# The rows above the header were read for bidder names only, so a section title
# the table prints over its header was never seen and the table opened in
# 'BASE BID': Cedar Hill PW23-0004 heads its alternate tables 'FIRST ADD
# ALTERNATE' / 'SECOND ADD ALTERNATE' (20 items read as base, +$390,947 on the
# low bidder), Arlington PWDR22005 its last table 'ALTERNATE A'.  The nearest
# banner above the header (section_banner, judged on the cells left of the
# money block) opens the table's section.  Only for a header the table found
# itself: rows lent from another table (+inherited_hdr) are that table's.
def banner_above_header(grid, header_row, pairs):
    first = pairs[0][0] if pairs else 0
    for r in range(header_row - 1, -1, -1):
        lab = section_banner(_banner_left(grid[r], first))
        if lab:
            return lab
    return ""


# ---- (round 10, .31) a price caption stacked over TWO header rows ------------------------------
# Mansfield's 2023 Brinsap bridge repair tab (riprap, gabions) captions each bidder's price 'UNIT'
# over 'COST' beside 'AMOUNT', and the item column 'ITEM' over 'NO.'.  No single row is a header
# ('COST | AMOUNT' is no price pair), so the table was read by inference, whose synthetic header
# went in under the title, and the firms named right over the captions -- 'GROD CONSTRUCTION',
# 'KLUTZ CONSTRUTION' -- were never reached: 24 priced rows, both bids, dropped unnamed.  Two
# adjacent rows read cell by cell as one caption ('UNIT COST', 'ITEM NO.') make the header when
# the joined row is one (a price pair and a description caption, or two pairs), the lower row is
# none on its own, and the upper row holds no number (it is a caption row, not data or names over
# money).
def stacked_caption_header(grid, limit=40):
    """(row index, joined caption row, pairs) or None."""
    for r in range(1, min(len(grid), limit)):
        up, low = grid[r - 1], grid[r]
        if not any(up) or not any(low) or detect_price_pairs(low):
            continue
        if any(re.search(r"\d", txt(c)) for c in up if c):
            continue
        width = max(len(up), len(low))
        joined = []
        for k in range(width):
            a = txt(up[k]) if k < len(up) else ""
            b = txt(low[k]) if k < len(low) else ""
            joined.append((a + " " + b) if (a and b) else (a or b))
        p = detect_price_pairs(joined)
        if not p:
            continue
        # every price caption of the pairs must be STACKED (a word above and a word below): a
        # caption whole in one row would have made that row a header of its own
        if not all(txt(up[pc]) if pc < len(up) else "" for pc, _ in p):
            continue
        if any(DESC_HDR.search(c) for c in joined if c) or len(p) >= 2:
            return r, joined, p
    return None


# ---- (round 10, .31) a price column proved by its arithmetic, in per-bidder blocks -------------
# Josephine's roadside-ditch tab gives EVERY bidder its own 'Unit | Qty | Estimated Quanity | Total'
# block -- the price column mislabelled 'Estimated Quanity' -- two bidders a page, one on the last.
# No pair caption exists, inference took only the right-most block (the quantity column next to it
# is numeric too), named nobody, and all 15 rows read were dropped.  Where a header row puts a
# TOTAL caption at the end of each block, the block also captions its quantity, and the column
# just left of the total is no unit / quantity column, that column is the unit price when the
# rows prove it: quantity x it == total on 80% or more of 3+ checkable rows, in every block.
# Several blocks must print the same quantities and units (90%), so one quantity serves the row.
# The header is rewritten with 'Unit Price | Total' captions (later blocks' unit and quantity
# captions blanked) and each block's firm, printed over the block's first column, is moved over
# its price column, where bidder_names_for looks.
def proved_price_blocks(grid, limit=40):
    """A rewritten grid (see above) or None."""
    def tol_ok(q, p, t):
        return abs(q * p - t) / max(abs(t), 1.0) <= 0.005

    for h in range(min(len(grid), limit)):
        row = [txt(c) for c in grid[h]]
        tots = [k for k, c in enumerate(row) if c and TOTAL_HDR.match(c)]
        if not tots:
            continue
        blocks, start = [], None
        for t in tots:
            lo = (blocks[-1]["t"] + 1) if blocks else 0
            qc = [k for k in range(lo, t - 1) if row[k] and QTY_HDR.search(row[k])
                  and not PRICE_HDR.match(row[k])]
            uc = [k for k in range(lo, t - 1) if row[k] and UOM_HDR.match(row[k])]
            pc = t - 1
            if (not qc or not row[pc] or pc in qc or pc in uc or PRICE_HDR.match(row[pc])
                    or TOTAL_HDR.match(row[pc])):
                blocks = None
                break
            first_col = min([qc[-1]] + ([uc[-1]] if uc else []))
            blocks.append({"q": qc[-1], "u": uc[-1] if uc else None, "p": pc, "t": t,
                           "s": first_col})
        if not blocks:
            continue
        body = [grid[r] for r in range(h + 1, len(grid))]

        def val(r, k):
            return num(r[k]) if k < len(r) else None
        ok_all = True
        for b in blocks:
            n = good = 0
            for r in body:
                q, p, t = val(r, b["q"]), val(r, b["p"]), val(r, b["t"])
                if q is None or p is None or t is None:
                    continue
                n += 1
                good += tol_ok(q, p, t)
            if n < 3 or good < 0.8 * n:
                ok_all = False
                break
        if not ok_all:
            continue
        b0 = blocks[0]
        for b in blocks[1:]:
            n = same = 0
            for r in body:
                q0, qk = val(r, b0["q"]), val(r, b["q"])
                if q0 is None and qk is None:
                    continue
                n += 1
                u0 = txt(r[b0["u"]]) if b0["u"] is not None and b0["u"] < len(r) else ""
                uk = txt(r[b["u"]]) if b["u"] is not None and b["u"] < len(r) else ""
                same += (q0 == qk and norm_unit(u0) == norm_unit(uk))
            if not n or same < 0.9 * n:
                ok_all = False
                break
        if not ok_all:
            continue
        hdr = list(row)
        above = [txt(c) for c in grid[h - 1]] if h > 0 else []
        for k in range(b0["s"]):
            if not hdr[k] and k < len(above) and (DESC_HDR.search(above[k]) or ITEM_HDR.search(above[k])):
                hdr[k] = above[k]
        for i, b in enumerate(blocks):
            if i == 0:
                hdr[b["q"]] = "Quantity"
                if b["u"] is not None:
                    hdr[b["u"]] = "Unit"
            else:
                hdr[b["q"]] = ""
                if b["u"] is not None:
                    hdr[b["u"]] = ""
            hdr[b["p"]], hdr[b["t"]] = "Unit Price", "Total"
        out = [list(r) for r in grid]
        out[h] = hdr
        # each block's firm over its price column: the nearest row above (3 at most) with text in
        # the block's span and none at the price column itself
        for b in blocks:
            for r in range(h - 1, max(-1, h - 4), -1):
                cells = [(k, txt(out[r][k])) for k in range(b["s"], b["t"] + 1)
                         if k < len(out[r]) and txt(out[r][k])]
                if not cells:
                    continue
                if len(cells) == 1 and cells[0][0] != b["p"] and looks_like_bidder(cells[0][1]):
                    k = cells[0][0]
                    while len(out[r]) <= b["p"]:
                        out[r].append("")
                    out[r][b["p"]], out[r][k] = out[r][k], ""
                break
        return out
    return None


def rows_from_grid(grid, src_file, src_sheet, stats, allow_headerless=True,
                   fallback_names=None, section0="BASE BID"):
    recs = []
    header_row, pairs = None, []
    for r, row in enumerate(grid[:40]):
        p = detect_price_pairs(row)
        if p and any(DESC_HDR.search(c) for c in row if c):
            header_row, pairs = r, p
            break
    if header_row is None:
        for r, row in enumerate(grid[:40]):
            p = detect_price_pairs(row)
            if len(p) >= 2:
                header_row, pairs = r, p
                break
    if header_row is None:
        # (round 10) a price caption stacked over two header rows ('UNIT' over 'COST')
        st = stacked_caption_header(grid)
        if st is not None:
            at, joined, p = st
            grid = list(grid[:at]) + [joined] + list(grid[at + 1:])
            header_row, pairs = at, p
            stats["stacked_caption_headers"] = stats.get("stacked_caption_headers", 0) + 1
    if header_row is None:
        # (round 10) a price column under a caption that is no price caption, proved by
        # quantity x price == total, in one or several per-bidder Unit / Qty / Price / Total blocks
        pv = proved_price_blocks(grid)
        if pv is not None:
            stats["price_columns_by_arithmetic"] = stats.get("price_columns_by_arithmetic", 0) + 1
            return rows_from_grid(pv, src_file, src_sheet, stats,
                                  allow_headerless=False, fallback_names=fallback_names,
                                  section0=section0)
    if header_row is None and allow_headerless:
        synth = infer_headerless_layout(grid)
        if synth:
            stats["headerless_tables_inferred"] = \
                stats.get("headerless_tables_inferred", 0) + 1
            at = _synth_header_at(grid, synth)
            r2, a2 = rows_from_grid(list(grid[:at]) + [synth] + list(grid[at:]),
                                    src_file, src_sheet + "+inferred_cols", stats,
                                    allow_headerless=False,
                                    fallback_names=fallback_names, section0=section0)
            if a2 is not None:
                a2["inferred"] = True     # its header_row indexes a grid with the synth row
                # what a short continuation may borrow (read_pdf): the row
                # above the inferred header and the header itself
                a2["inferred_prefix"] = [list(grid[at - 1]) if at > 0 else [""] * len(synth),
                                         list(synth)]
            return r2, a2
    if header_row is None:
        # setdefault, not stats[...]: these helpers are called directly by the
        # UI layer with a fresh dict, and a bare subscript made them raise
        # KeyError('sheets_no_header') mid-parse -- an API that demands the
        # caller pre-seed counter keys it never documented.
        stats.setdefault("sheets_no_header", []).append(src_file + "::" + src_sheet)
        return recs, None

    hdr = list(grid[header_row])
    meta = detect_meta_cols(hdr, pairs[0][0])

    # Some owners split the header across TWO rows: the upper row carries
    # Item / Description / Units / Bid Quantity (and the bidder names), the lower
    # row only the repeated "Unit Price | Total" pairs. Detection locks onto the
    # lower row because that is where the price pairs are, so the meta columns
    # come back empty and every item would parse as blank. Merge the upper row in.
    if header_row > 0 and meta["desc"] is None and meta["qty"] is None:
        up = grid[header_row - 1]
        merged = list(hdr)
        for i in range(min(len(up), pairs[0][0])):
            if not merged[i] and up[i]:
                merged[i] = up[i]
        m2 = detect_meta_cols(merged, pairs[0][0])
        if m2["desc"] is not None or m2["qty"] is not None:
            hdr, meta = merged, m2
            stats["two_row_headers_merged"] = stats.get("two_row_headers_merged", 0) + 1

    meta = _split_merged_item_caption(grid, header_row, hdr, pairs, meta, stats)
    meta = _swap_unit_qty_by_content(grid, header_row, pairs, meta, stats)
    meta = _qty_column_by_arithmetic(grid, header_row, hdr, pairs, meta, stats)
    dc = _desc_column_by_content(grid, header_row, pairs, meta)
    if dc is not None:
        meta = dict(meta, desc=dc)
        stats["desc_column_by_content"] = stats.get("desc_column_by_content", 0) + 1
    grid = merge_price_row_above_item(grid, header_row, pairs, meta, stats)
    # (round 11) a unit column the header does not name, read by its cells (_unit_column_by_content);
    # after the passes above, so none of them sees a column it did not see before
    unit_by_content = False
    uc = _unit_column_by_content(grid, header_row, pairs, meta)
    if uc is not None:
        meta = dict(meta, unit=uc)
        unit_by_content = True
        stats["unit_column_by_content"] = stats.get("unit_column_by_content", 0) + 1

    names = bidder_names_for(grid, header_row, pairs,
                             skip_captions=src_sheet.endswith("+inferred_cols"), rank_key=src_file)
    if any(not names.get(pc) for pc, _ in pairs):
        below = names_below_header(grid, header_row, pairs)
        for pc, nm in below.items():
            if not names.get(pc):
                names[pc] = nm
                stats["bidder_names_below_header"] = \
                    stats.get("bidder_names_below_header", 0) + 1

    # A multi-page bid tab repeats the "Unit Price | Total" header on every page
    # but prints the contractor names only on page 1, so later pages parse with
    # no bidder and every price on them is lost. Carry the names forward -- but
    # ONLY when the column layout is identical, because inheriting a shifted
    # layout would silently file prices under the wrong contractor.
    if fallback_names and len(fallback_names) == len(pairs):
        filled = 0
        for idx, (pc, _) in enumerate(pairs):
            if not names.get(pc) and fallback_names[idx]:
                names[pc] = fallback_names[idx]
                filled += 1
        if filled:
            stats["bidder_names_inherited"] = stats.get("bidder_names_inherited", 0) + filled

    # An alternate caption in a name cell makes its whole column that
    # alternate (split_alternate_caption).  Split for the RECORDS only and keep
    # `names` raw: the "bidders" returned below are what the next page's table
    # inherits, and an inherited caption must split there as well.
    col_name, col_alt = {}, {}
    for pc, _ in pairs:
        col_name[pc], col_alt[pc] = split_alternate_caption(names.get(pc, ""))
        if col_alt[pc]:
            stats["alternate_columns_by_name"] = \
                stats.get("alternate_columns_by_name", 0) + 1

    section = section0           # 'BASE BID' unless the caller read a page title
    if section0 == "BASE BID" and "+inherited_hdr" not in src_sheet:
        section = banner_above_header(grid, header_row, pairs) or section0
        if section != section0:
            stats["banner_above_header"] = stats.get("banner_above_header", 0) + 1
    money_cols = [c for p in pairs for c in p]
    last_money = header_row      # the last row that carried an amount (a block's end)
    for r in range(header_row + 1, len(grid)):
        row = grid[r]
        if not any(row):
            continue
        # A caption row repeated under a new names row opens a new bidder
        # block (_block_names); the caption row itself is no item.
        if detect_price_pairs(row) == pairs:
            fresh = _block_names(grid, last_money + 1, r, pairs, names)
            if fresh and any(fresh[pc] != names.get(pc, "") for pc, _ in pairs):
                names = dict(fresh)
                for pc, _ in pairs:
                    col_name[pc], col_alt[pc] = split_alternate_caption(names[pc])
                stats["bidder_blocks_renamed"] = stats.get("bidder_blocks_renamed", 0) + 1
                continue
        if any(c < len(row) and num(row[c]) is not None for c in money_cols):
            last_money = r

        def cell(key):
            i = meta[key]
            return row[i] if (i is not None and i < len(row)) else ""

        item_no = txt(cell("item"))
        desc = txt(cell("desc"))
        unit_raw = txt(cell("unit"))
        if unit_by_content and (norm_unit(unit_raw) not in KNOWN_UNITS or NUMERIC_UNIT_RE.match(unit_raw)):
            unit_raw = ""                 # (round 11) only a unit is read from a column found by its cells
        qty = num(cell("qty"))
        if qty is None and not unit_raw and meta["qty"] is not None:
            qu = split_quantity_unit(cell("qty"))      # (round 11) '154.83 AC' in the quantity cell
            if qu is not None:
                qty, unit_raw = qu
                stats["quantity_cell_with_unit"] = stats.get("quantity_cell_with_unit", 0) + 1
        row = split_glued_price_total(row, pairs, qty)
        # An item cell that holds the number AND the words, beside an empty
        # description cell, is both: '1 Mobilization' (Bedford SWIFT 21-09,
        # once spread_stacked_cells has given each row its own line).
        if item_no and not desc and meta["desc"] is not None:
            mt = _ITEM_TEXT_RE.match(item_no)
            if mt:
                item_no, desc = mt.group(1), mt.group(2)

        prices = [(pc, num(row[pc]) if pc < len(row) else None) for pc, _ in pairs]
        # A LUMP SUM printed as its amount only.  Addison's Surveyor Chloramine
        # tab prints items 2, 3, 5, 6 and 7 (1 LS each: $370,000-$661,000
        # buildings and equipment, mobilization, bonds, the $90,000 allowance)
        # with the bid amount and an empty unit-price cell for every bidder, so
        # each row read as price-less (a banner), the letting kept items 1 and
        # 4 ($16,950 of a $1,053,400 low bid) and the wrong firm 'won'.  For one
        # lump sum the unit price IS the amount, so where EVERY priced column
        # of a row leaves the unit price blank and prints a positive amount,
        # and the row is one lump sum (unit LS, quantity 1 or none) with an
        # item number or words, the amount is taken as the price.
        lp = lump_sum_amount_prices(item_no, desc, unit_raw, qty, row, pairs, prices)
        if lp is not None:
            prices = lp
            stats["lump_sum_amount_only"] = stats.get("lump_sum_amount_only", 0) + len(pairs)
        if all(v is None for _, v in prices):
            # A price-less row is either a section banner (BASE BID, ALT #1, Site 3A)
            # or a sub-project banner (a bare street/park name in the first column).
            filled = [x for x in row if x]
            joined = " ".join(filled)
            # The banner is what sits LEFT of the money block.  Farmers Branch
            # prints 'Bid Alternate' in the first cell of a row that repeats
            # every bidder's NAME over the price columns.  Judged whole, that
            # row is the label plus the names: with six bidders it runs past
            # the 120-character guard and is never examined, and with three it
            # becomes a section called 'BID ALTERNATE AXIS CONTRACTING, INC.
            # REBCON, ...'.  (SECTION_RE also lacked the 'Bid Alternate' word
            # order.)  Bid 25-17 folded its 19 alternate items -- $670,793 for
            # the low bidder -- into the base bid, and Bid 26-20 its
            # maintenance-bond alternate.
            # Either way it must be banner-SHAPED (section_banner): a note
            # that opens with a section word is not a banner, and neither is
            # it a sub-project name -- 'Alternates not awarded' would make
            # every later base item an alternate by its word alone.
            left = _banner_left(row, pairs[0][0])
            lab = section_banner(left) if left else ""
            if not lab and left and qty is None and not unit_raw:
                # (round 11) a NUMBERED group heading that is a banner ('11 ALTERNATES', Alvarado's '27
                # ADDITIVE ALTERNATE', Celina's '2 Alternate'; parse_coords reads the same heading of Frisco's
                # bid-system export): the words after the number must be a banner by parse_coords' stricter
                # test (_NUMBERED_BANNER_RE) -- never an item line with a quantity or unit, nor a product
                # line that only opens with 'ALT 1' ('17 ALT 1 Navi-Guard Premium Fleet 15W40 660 quart')
                mg = re.match(r"^\s*\d{1,2}\s+(\S.*)$", left)
                lab = section_banner(mg.group(1)) if mg and _NUMBERED_BANNER_RE.match(mg.group(1)) else ""
            if lab:
                section = lab
            elif joined and len(joined) < 120:
                lab = section_banner(joined)
                if lab:
                    section = lab
                elif (len(filled) == 1 and len(joined) < 45 and not any(ch.isdigit() for ch in joined)
                        and not NONBIDDER_RE.match(joined) and row and row[0] == filled[0]
                        and not SECTION_RE.match(_fix_alternate_typo(joined))):
                    section = txt(joined).upper()[:60]
            continue
        # An alternate banner glued onto this item's description (GLUED_ALT_RE)
        # opens its section.  The description is left as printed: what follows
        # the caption can itself read as an aggregate ('Alternate No. 1 -
        # Total Cost for additional piping ...', Collin 2025-02-10) and would
        # then be dropped by build_line_items' description filter.
        gm = GLUED_ALT_RE.match(_fix_alternate_typo(desc))
        if gm:
            section = txt(gm.group("banner")).upper()[:60]
            stats["glued_alternate_banners"] = stats.get("glued_alternate_banners", 0) + 1
        # A BASE BID banner glued onto item 1 (GLUED_BASE_RE): the words are
        # the item, the banner opens the base section.
        gb = None if gm else GLUED_BASE_RE.match(desc)
        if gb and (unit_raw or qty is not None):
            desc = txt(gb.group("rest"))
            section = "BASE BID"
            stats["glued_base_banners"] = stats.get("glued_base_banners", 0) + 1
        # Carrollton marks alternates with an in-list MARKER row: the description
        # is literally "Alternative 1", quantity 1 EA, every price 0. It carries
        # no price of its own but everything after it belongs to that alternate.
        mk = re.match(r"^\s*alternat(?:e|ive)\s*(?:bid)?\s*#?\s*([0-9ivx]+)\s*$", desc, re.I)
        if mk and len(desc) < 30 and all((v is None or v == 0) for _, v in prices):
            section = "ALT " + mk.group(1).upper()
            continue

        if not desc and not item_no:
            continue
        if AGG_ITEM_RE.match(item_no):
            stats["agg_rows_skipped"] = stats.get("agg_rows_skipped", 0) + len(pairs)
            continue
        if is_total_label_row(item_no, desc, unit_raw, qty):
            stats["agg_label_rows_skipped"] = \
                stats.get("agg_label_rows_skipped", 0) + len(pairs)
            continue

        row_section = section
        alt = ALT_ITEM_RE.match(item_no)
        if alt:
            row_section = "ALT " + alt.group(1).upper()
        elif ROW_ALT_RE.match(desc):
            row_section = "ALT " + (item_no.upper() or "1")

        dn = norm_desc(desc)
        for (pc, tc), (_, up) in zip(pairs, prices):
            if up is None:
                stats["cells_blank_price"] = stats.get("cells_blank_price", 0) + 1
                continue
            ext = num(row[tc]) if tc < len(row) else None
            bidder_raw = col_name[pc]
            recs.append({
                "src_file": src_file,
                "src_sheet": src_sheet,
                "bid_section": col_alt[pc] or row_section,
                "item_no": item_no,
                "description": desc,
                "desc_norm": dn,
                "unit_raw": unit_raw,
                "unit": norm_unit(unit_raw),
                "quantity": qty,
                "bidder_raw": bidder_raw,
                "bidder": canon_bidder(bidder_raw),
                "is_engineer_estimate": ENGINEER_RE.search(bidder_raw) is not None,
                "unit_price": up,
                "extended_reported": ext,
            })
    return recs, {"header_row": header_row + 1, "n_price_cols": len(pairs),
                  "bidders": [names.get(pc, "") for pc, _ in pairs],
                  "pairs": list(pairs)}


def read_xlsx(path, stats):
    recs, audit, strings = [], [], []
    base = os.path.basename(path)
    # Through a handle, not the path: openpyxl refuses a path whose extension
    # is not .xlsx, and a workbook can arrive named .pdf (sniff_office).  The
    # handle stays open for the whole read -- read_only reads lazily from it.
    with open(path, "rb") as fh:
        wb = openpyxl.load_workbook(fh, data_only=True, read_only=True)
        try:
            for ws in wb.worksheets:
                grid = []
                for row in ws.iter_rows(values_only=True):
                    grid.append([txt(c) for c in row])
                    joined = " | ".join(x for x in grid[-1] if x)
                    if joined:
                        strings.append(joined)
                r, a = rows_from_grid(grid, base, ws.title, stats)
                recs.extend(r)
                if a:
                    a.update({"src_file": base, "src_sheet": ws.title, "n_rows": len(r)})
                    audit.append(a)
        finally:
            wb.close()
    return recs, audit, strings


NUMERIC_UNIT_RE = re.compile(r"^[\d.,]+$")


def _unit_valid_rate(recs):
    """Share of rows whose unit field actually looks like a unit of measure.

    This is a SECOND, independent quality signal, and it exists because the
    arithmetic check has a blind spot: when a column mapping slips so far that
    the quantity column ends up empty, there is nothing to verify and the bad
    parse passes silently. One Dallas County template produced 354 rows with
    item_no="100-6002 PREPARING ROW" and unit="STA 109.80" -- every field
    shifted, no arithmetic to contradict it. A unit that parses as a number is
    the tell.
    """
    tot = ok = 0
    for r in recs:
        u = (r.get("unit") or "").strip()
        raw = (r.get("unit_raw") or "").strip()
        if not u and not raw:
            continue
        tot += 1
        if u in KNOWN_UNITS and not NUMERIC_UNIT_RE.match(raw):
            ok += 1
    return ((ok / tot) if tot else None), tot


def _arith_ok_rate(recs):
    """Share of rows whose own quantity x unit price reproduces the printed
    extended amount. This is the objective score used to choose between the two
    PDF strategies -- it needs no ground truth beyond the page itself."""
    ok = bad = missing_e = have_e = 0
    for r in recs:
        q, u, e = r.get("quantity"), r.get("unit_price"), r.get("extended_reported")
        if e is not None:
            have_e += 1
        if q is None or u is None:
            continue
        if e is None:
            missing_e += 1
            continue
        if abs(q * u - e) / max(abs(e), 1.0) <= 0.005:
            ok += 1
        else:
            bad += 1
    # None, not 0.0, when there is nothing to check: a source with no extended
    # column yields no evidence either way, and scoring that as 0% made such a
    # parse always lose to one that merely had a total column to agree with.
    if have_e == 0:
        return None, 0
    # PERVERSE INCENTIVE, now closed: a total cell we could not read used to be
    # dropped from the denominator, so the more cells a broken parse mangled the
    # FEWER rows were checked and the closer the score crept to 1.00.  Arlington
    # PWSW22001 scored 1.0 on 40 checkable rows out of 62 while an entire
    # bidder's $150,000 LS row was missing; mckinney 2021-03-24 scored 1.0 with
    # most of 6 of 10 bidders' prices absent.  An unreadable extended cell in a
    # template that plainly HAS an extended column is evidence of damage.
    #
    # Counted UNCONDITIONALLY once the column is known to exist, so the score
    # falls monotonically as damage rises and cannot be gamed by mangling more
    # cells.  A share threshold here would reinstate the same perversity in
    # milder form: with 6 of 10 totals unreadable the populated share drops
    # below the threshold and the penalty switches itself off exactly when the
    # damage is worst.
    #
    # Over-penalising a genuinely sparse template is not a hazard, because this
    # score is only ever used to compare the TWO strategies on the SAME file.
    # Both meet the same template, so a sparse total column lowers both scores
    # equally and the comparison is unaffected.
    bad += missing_e
    return ((ok / (ok + bad)) if (ok + bad) else None), ok + bad


def _pages_of(recs):
    """Page numbers a parse actually produced rows for.

    Both strategies encode the page in src_sheet -- tables as "p3t0", coords as
    "coords_p3" -- so one pattern reads either.
    """
    out = set()
    for r in recs:
        m = re.search(r"p(\d+)", str(r.get("src_sheet") or ""))
        if m:
            out.add(int(m.group(1)))
    return out


def _bidders_of(recs):
    """Distinct non-empty bidder names in a parse.

    This is the coverage signal the chooser was missing.  Arithmetic
    self-consistency is a property of the rows that SURVIVED, so a parse that
    kept one bidder column out of four and computed it perfectly scores 1.00 --
    which is how the chooser came to prefer a parse missing 80% of the bids and
    stamp it objectively best.

    Counted through looks_like_bidder, not raw.  A strategy that read a BID
    STATUS where the company name goes -- Arlington's Lower Johnson Creek pond
    dredging prints NONRESPONSIVE in four columns -- otherwise scores four
    bidders and wins, while the coordinate strategy that recovered the two
    RESPONSIVE firms and 83 rows loses.  Counting a string the downstream
    accept test would reject is not coverage; it is the same mistake this
    function was written to fix, one level further in.
    """
    out = set()
    for r in recs:
        s = str(r.get("bidder_raw") or "").strip()
        if s and looks_like_bidder(s):
            out.add(s)
    return out


# ---- a quantity printed ROUNDED --------------------------------------------
# A tab can hold a fractional quantity and DISPLAY it rounded.  Lewisville RFB
# 25-98-C prints item #0-13 RIPRAP (MOW STRIP)(5 IN) as 9 CY, but every
# column's extension is 9.24 x its own unit price (600 -> 5,544.00, 1,650 ->
# 15,246.00, 1,785 -> 16,493.40, the OPCC's 750 -> 6,930.00).  Every cell then
# failed quantity x unit_price == extended, was flagged ext_mismatch and left
# the panel for every bidder at once: $5,544 off the low bid.  North Richland
# Hills prints 23.5 LF of 27" RCP as 24 (Bid Tab 4180) and 0.5 AC of clearing
# and grubbing as 1 (Bid Tab 5428) the same way.
#
# The quantity cell is SHARED by every column of its grid row, so the row can
# prove the display itself: when EVERY priced column's own extension agrees on
# one quantity q*, and q* shows as the printed number at the printed precision
# (within half a unit of its last printed digit), the printed number is q*
# rounded for display.  A column that disagrees with the others says something
# about that column -- a bidder's arithmetic, or an estimate built on its own
# quantity (Lewisville's OPCC extends item #0-10 on 49.7 CY where the form and
# all three bidders say 50) -- not about the shared cell, so such a row is left
# alone and stays flagged.  The test is the identity ext_mismatch audits with,
# used as proof.  It must also exclude every OTHER story a common factor can
# tell (see the guard in the function): a lump sum or a quantity of 1 is
# never "rounded", q* needs at most two decimals and must match every column
# to the cent, and it must sit strictly inside half a unit of the last
# printed digit -- or exactly half a unit BELOW it, which is how a spreadsheet
# displays a half (3.5 as 4; parser round 3, 2026-11-19).  Measured by
# replaying every external file: the guard leaves Lewisville's #0-13 (4 rows)
# as the one recovery; NRH 5428's and Farmers Branch R2022-074's 0.5 printed 1
# (a quantity of 1) stay flagged.  NRH 4180's 23.5 LF printed 24 (exactly on
# the half) was refused too until the half-up display was admitted.
_QTY_TOL = 0.005          # the ext_mismatch tolerance, relative to the extension
# Bump whenever parsing behaviour changes, or a re-run silently serves results
# produced by the OLD parser -- the cache is keyed on file content, which does
# not change when the code does.
#
# Do NOT bump it for a change to the item classes (data_intake/item_classes.py).
# They are worked out after the reading and are no part of what is cached, so a
# change there can never serve a stale class -- the condition above is not met.
# Bumping anyway invalidates every cache entry and buys a full re-parse of the
# PDF corpus for an output that is byte-identical.
# 2026-11-19.18: one bump for the overnight parse fixes, which change parsing
# logic, not just family rules -- bidder ordinal captions, alternate banners
# and captions, total-caption rows, MG/TGL units, display-rounded quantities,
# merged price/total captions (NRH 7122), newline-packed rows (Coppell 5639),
# and consulting-engineer estimate columns (ENGINEER_RE).
PARSER_VERSION = "2026-11-21.34b-r20b-families"  # .34b: p50fix round 20 addendum (reports/p50_fix_round20.md): lines priced from a mixture cell for want of a family -- flashing beacons, flashers, crosswalk lights, signal poles and mast arms are traffic_signal, markings named by their line (stop bar, solid / broken / double yellow, raised markers, a marked crosswalk) are pavement_marking, a sign named by its MUTCD code or panel size is signing; .33: parser round 12 (reports/parser_round12.md): the place does not decide the family -- a trail / sidewalk named beside earthwork or planting words with no surfacing material named yields to grading / excavation / embankment_fill / seeding_sod ("Excavation (Trail)", "Trail Grading (Excavation and finish grading)", "Sidewalk Construction and Repair: Bermuda grass - price to include 4 inch Topsoil"), bare "earthwork" is excavation, a sidewalk / trail WALL is a retaining wall, a trail boardwalk or fishing pier is a structure (`other`, like a pedestrian bridge), TRAIL MNT / RAD TRAIL is a trailer; abandonment of an existing pipe, sewer, water line or service (abandonment plug, cut / cap / plug / grout existing, flowable fill in existing, "water service abandonment") is demo_utility, not new pipe; .32: parser round 11 (reports/parser_round11.md): units the documents print but the parse did not read -- a unit column under no unit caption read by its cells (_unit_column_by_content), the captions U/M, Measure and Units of Measure, a unit column stacked into one cell, a quantity cell that carries its unit ("154.83 AC"), the unit (and quantity) read into the end of the description (units_at_end_of_description), the unit and quantity the item-cell words dropped; a location word before "culvert" (driveway culverts are pipe, box, removal or reset), a drainage conveyance's cleanout is cleaning_desilting; a turned page's upright stamp words dropped (parse_coords), a quantity glued to the number printed after it (recover_glued_quantity_prefix), a lone rank number that continues the file's series; .31: parser round 10 (reports/parser_round10.md): held tabs that read nothing and names that are not bidders -- the engineer's column under a misspelt caption ("ENGINEER OPION OF COST") or named for the firm whose letterhead heads the tab (mark_preparer_columns); a form answer, award remark, rank caption ("2nd LOWEST"), legend, contact line, "Bidders Name & Address" caption or template "Address Line 1" never a name, and such form rows not counted against the names walk; a firm named with a leading number ("308 Construction") and a spaced "P . O . Box" read right; a price caption stacked over two header rows ("UNIT" over "COST": stacked_caption_header); a price column under a wrong caption proved by quantity x price = total, in per-bidder Unit / Qty / Price / Total blocks (proved_price_blocks); coordinate strategy (parse_coords): a section banner anywhere on its line and in any case, an item number printed under its prices, a description column right of the quantity and unit columns; .30: parser round 9 (reports/parser_round9.md): letting labels and the generic small-job line defects -- month names in any case / abbreviated ("BID OPENING: JULY 8, 2026" was no date), a weekday / clock time / "certified on" line as a weak bid date, a lone uncued document date before the bid-number year or the agenda date, a January opening printed with last year (reconcile_bid_date), annual / as-needed / work-order contracts as on-call (not a project total), apparel never a pipe fitting, mill-and-remove as pavement_milling, microcracking as subgrade_stab, "burst 6\" CI to 8\" HDPE" as pipe_bursting, RRFB as traffic_signal, SSMH / SDMH as manhole, painted curb address numbers as pavement_marking, no size from a thickness on an EA / LS line; .29: parser round 8 (reports/parser_round8.md): municipal lines ranked by dollars mispriced -- new families geotextile / landscape_planting / bypass_pumping / adjust_to_grade / concrete_repair / bridge_concrete / fire_hydrant / valve_assembly (valve vs assembly; a hydrant carries no size), FDR / pulverizing / reworking base / cement treatment as subgrade_stab, crushed concrete or stone as flex_base, hydromulch spellings / revegetation / parkway restoration as seeding_sod, concrete roadway / RC / panel-replacement pavement, TxDOT abbreviations (RMV, PLAN ASPH, EMBANK, JCTBOX, TRF SIG, SP MIXES, SOIL RET BLKT, ACP, R.O.W.) read as words, push buttons / backplates as traffic_signal, the item number and quantity read into the end of a description; .28: parser round 7 (reports/harvest_city_2026-11-20.md and harvest_city2_2026-11-20.md section 4): linear EA items -- tracer / locator wire, warning / detection tape, bedding / embedment -- lose an EA unit read by the hundred (ea_quantity_suspect, money kept); descriptions that are only a code: a merged ITEM NO. / DESCRIPTION caption split by content (_split_merged_item_caption), words read into the item cell and wrapped tails restored from the same item elsewhere in the file (recover_code_only_descriptions), the rest unit-less with unit_note desc_code_only; the width in feet as the size of an LF sidewalk / trail (width_ft); "TxDOT item 500" / 500-6001 / "mobiliization" as mobilization; .27: fixes from the erosion / drainage line diagnosis (handoff/scratchpad/diag_ed/, 2026-11-20): the families cleaning_desilting / irrigation / railing, joint cleaning / resealing as conc_joints, trenchless crossings (HDD, directional drill, bored, jack and bore, trenchless) as encasement, force mains as sanitary_pipe, stream-restoration shaping out of grading and grading verbs on ditches / swales in, bed preparation as seeding_sod, right-of-way preparation spelt out as site_prep_clearing, tie backs as rock_anchor, hydrostatic tests as testing_inspection, conduit / cable EA x 500+ unit_suspect (ea_quantity_suspect), a lump sum printed with a measure unit as LS (measure_qty1_lump_sums); .26: fixes from the worst-lettings diagnosis and the statewide integration test (reports/diag_worst_municipal_2026-11-20.md, reports/statewide_integration_test.md): item numbers printed into descriptions (strip_leading_item_numbers), sizes above 144 in or read from a dropped decimal point, box culverts sized by opening area (box_culvert_size), a quantity stated in an LS description (apply_ls_quantity_in_description), EA x 500+ on a pipe line unit_suspect (ea_quantity_suspect), and the families flowable_backfill / grading / pipe_bursting / sawcut / painting / pavers / manhole_extra_depth plus misspelt mobilization and contingency, TV inspection, borrow as embankment, "pipe and fittings", "water maintain", R.C.P.; .25: fixes from the 2026-11-20 tail audit (reports/tail_audit_2026-11-20.md): a BASE BID banner glued to item 1 (GLUED_BASE_RE), a rank caption in a bidder name (strip_rank_caption), a unit cell that repeats the quantity (unit_cell_repeats_quantity), alternate-titled schedules (section_banner), an item every bidder's printed total leaves out (items_outside_printed_total), on-call hints in doc_facts (contract_hint); .24c: pavement_milling (TxDOT planing, cold milling) and surface_treatment (tack / prime coat, seal coats, microsurfacing, crack sealing) out of asphalt_pavement, whose per-SY cells they were pulling to $2-4/SY; .24b: material supply (delivered / picked-up material, TxDOT (DEL)/(RDWY DEL), city plant pickup) stays `other`, so supply-only lettings stay out of the construction pool; .24: item-family round 3b (the main noun phrase decides, remove-and-replace is what it builds, box_culvert / lighting_assembly and missing vocabulary; _family_rules_selftest) -- family-only, but bumped on request so the whole corpus is re-parsed and every artefact re-derived in one consistent pass; .23: parser round 3 (reports/parser_round3.md): multi-line / split / merged headers, hidden text, names, packets (per-page dates, agenda stamps), quantity columns, alternates, lump sums; .20: fixes from the Mac verification of the zero-row rules (reports/parser_fix_verification.md); .21: image-only scans read from their OCR sidecars (shared/parse_ocr_sidecars.py); .22: quantity from extensions, LS rows kept in totals, document facts for the completeness gate, lump sums printed as amounts, P.E./BID OF/section totals, locked public test set (reports/parser_fix_verification.md section 14)


def read_pdf_coords(path, stats):
    """Column-geometry strategy (see parse_coords). Produces the same records as
    the table strategy so the two are directly comparable."""
    from parse_coords import parse_pdf_by_coords
    base = os.path.basename(path)
    recs = []
    found = list(parse_pdf_by_coords(path))
    # An ordinal caption is honoured only as one of a series over the file's
    # bidder columns (ordinal_series_ok), as in bidder_names_for.
    captions = ordinal_series_ok(caption_ordinal(txt(b)) for b in
                                 set(r["bidder_raw"] or "" for r in found))
    for r in found:
        up = num(r["unit_price_raw"])
        if up is None:
            continue
        desc = txt(r["description"])
        item_no = txt(r["item_no"])
        section = r["bid_section"]
        alt = ALT_ITEM_RE.match(item_no)
        if alt:
            section = "ALT " + alt.group(1).upper()
        elif ROW_ALT_RE.match(desc):
            section = "ALT " + (item_no.upper() or "1")
        unit_raw = txt(r["unit_raw"])
        qty = num(r["quantity_raw"])
        if qty is None and not unit_raw:
            qu = split_quantity_unit(r["quantity_raw"])   # (round 11) '154.83 AC' in the quantity column
            if qu is not None:
                qty, unit_raw = qu
                stats["quantity_cell_with_unit"] = stats.get("quantity_cell_with_unit", 0) + 1
        # The same three rules rows_from_grid applies: an unmeasured total
        # caption is not an item, an ordinal caption is not part of the name,
        # and an alternate caption in the name makes the column an alternate.
        if is_total_label_row(item_no, desc, unit_raw, qty):
            stats["agg_label_rows_skipped"] = \
                stats.get("agg_label_rows_skipped", 0) + 1
            continue
        b = txt(r["bidder_raw"])
        bidder_raw, alt_sec = split_alternate_caption(
            strip_bidder_caption(b) if captions else b)
        recs.append({
            "src_file": base,
            "src_sheet": r["src_sheet"],
            "bid_section": alt_sec or section,
            "item_no": item_no,
            "description": desc,
            "desc_norm": norm_desc(desc),
            "unit_raw": unit_raw,
            "unit": norm_unit(unit_raw),
            "quantity": qty,
            "bidder_raw": bidder_raw,
            "bidder": canon_bidder(bidder_raw),
            "is_engineer_estimate": ENGINEER_RE.search(bidder_raw) is not None,
            "unit_price": up,
            "extended_reported": num(r["extended_raw"]),
        })
    split_glued_item_numbers(recs, stats)
    return recs


# ---- an item number glued to the description -------------------------------
# The coordinate strategy finds no item column on some templates and reads
# '101 Mobilization & Bonds', '201 8-inch High Early Strength Reinforced
# Concrete Paving' as the description with item_no empty (Arlington PWSM26007,
# PWDR12001C Matthews Ct; Mansfield 22-4816).  The number then sits in
# desc_norm, where the token matcher's size rule treats it as a dimension that
# must agree -- the 2026-11-19 out-of-fold run priced PWSM26007 at 0.405 of its
# low bid, 1.045 before the coordinate parse won.  The number is split back out
# only where a PAGE proves the column: at least three distinct descriptions
# with no item number, 80% or more of them opening with a number token, those
# numbers distinct (an item number is unique) and rising down the page.  A
# number followed by a unit word ('8 in. PVC', '2 Year Maintenance Bond',
# '12 LF ...') is a size or a count, never split.
_GLUED_ITEM_RE = re.compile(
    r"^\s*(#?\d{1,4}(?:[.\-]\d{1,3}){0,2}[A-Za-z]?)[.)]?\s+"
    r"(?!(?:in|in\.|inch|inches|ft|feet|foot|lf|l\.f\.|sy|sf|cy|ea|each|mm|yr|yrs|year|years|"
    r"month|months|day|days|week|weeks|lb|lbs|ton|tons|gal|psi|ksi|mil|sack|x|%|ac|acre|acres|"
    r"hr|hrs|hour|hours|mo|cf|ls|mg|kva|kw|amp|amps|v|volt)\b)(?=\S)", re.I)


def set_description(r, desc):
    """Give a row another description, and the normalised one that goes with it."""
    r["description"] = desc
    r["desc_norm"] = norm_desc(desc)


def split_glued_item_numbers(recs, stats=None):
    """Move a leading item number out of the description into item_no, page by
    page, where the page proves it (see above).  Returns rows changed."""
    by_page = defaultdict(list)
    for r in recs:
        by_page[r.get("src_sheet")].append(r)
    moved = 0
    for _pg, rows in by_page.items():
        cand = [r for r in rows if not txt(r.get("item_no"))]
        descs = list(dict.fromkeys(txt(r.get("description")) for r in cand))
        if len(descs) < 3:
            continue
        hits = {}
        for d in descs:
            m = _GLUED_ITEM_RE.match(d)
            if m and d[m.end():].strip():
                hits[d] = (m.group(1).lstrip("#"), d[m.end():].strip())
        if len(hits) < 0.8 * len(descs):
            continue
        toks = [hits[d][0] for d in descs if d in hits]
        if len(set(toks)) < 0.8 * len(toks):
            continue

        def key(t):
            return tuple(int(x) for x in re.findall(r"\d+", t))
        rising = sum(1 for p, q in zip(toks, toks[1:]) if key(q) > key(p))
        if rising < 0.8 * (len(toks) - 1):
            continue
        for r in cand:
            h = hits.get(txt(r.get("description")))
            if not h:
                continue
            r["item_no"] = h[0]
            set_description(r, h[1])
            moved += 1
    if stats is not None and moved:
        stats["item_numbers_split_from_description"] = \
            stats.get("item_numbers_split_from_description", 0) + moved
    return moved


# ---- the document's own totals as a tie-break -------------------------------
# Where the two strategies are equally clean and close in coverage, the table
# the document PRINTS settles it: a parse whose bidder totals (base bid, or
# all sections) appear among the amounts printed in the file has read that
# file's columns.  Arlington PWST19007 Center Street, PWST Entertainment
# District Sidewalks Ph3 and McKinney 22-0343 each tie on arithmetic; the
# coordinate parse totals to the printed TOTAL BASE BID AMOUNT for every
# bidder, the table parse to nothing (it reads the alternates or a borrowed
# header's rows into the base bid) -- and the tie went to the tables.
_PRINTED_AMOUNT_RE = re.compile(
    r"\(?-?\$?\s*-?\d[\d ,]*\.\d{1,10}(?!\d)\)?|\$\s*\d{1,3}(?:\s?,\s?\d{3})+(?![\d.])")


def printed_amounts(strings):
    """Every amount in the text lines, in cents ('$ 1 6,966,028.50' -> 1696602850)."""
    got = set()
    for ln in strings or []:
        for t in _PRINTED_AMOUNT_RE.findall(ln or ""):
            s = t.replace("$", "").replace("(", "").replace(")", "").replace("-", "").strip()
            for v in {s.replace(" ", "").replace(",", "")} | {
                    q.replace(",", "") for q in s.split() if "." in q}:
                try:
                    got.add(int(round(float(v) * 100)))
                except ValueError:
                    pass
    return got


def printed_total_hits(recs, cents):
    """How many bidders' base-bid (or all-sections) totals are printed.

    Only a column of TWO OR MORE rows counts.  A one-row column's total is its
    own extension, which the page prints on that row, so it 'matches' without
    proving anything: Mesquite 2022-062's coordinate parse split two bidders
    into one-row columns per page, every split column 'matched', and the tie
    went to the parse that named five firms seven ways (2026-11-19 Mac
    verification)."""
    base, allsec = defaultdict(float), defaultdict(float)
    n = Counter()
    for r in recs:
        b = r.get("bidder_raw")
        if not b or r.get("unit_price") is None:
            continue
        n[b] += 1
        e = r.get("extended_reported")
        if e is None:
            e = r["unit_price"] * (r["quantity"] if r.get("quantity") is not None else 1.0)
        allsec[b] += e
        if not ALT_ITEM_RE.match(r.get("item_no") or "") and not re.search(
                r"\balt", r.get("bid_section") or "", re.I):
            base[b] += e

    def seen(v):
        c = int(round(v * 100))
        return c > 0 and any(c + d in cents for d in (-1, 0, 1))
    return sum(1 for b in allsec
               if n[b] >= 2 and (seen(base.get(b, 0.0)) or seen(allsec[b])))


# ... and only a GRAND total line may decide it.  A section subtotal is a total
# of part of a column, so a parse that read only that part matches it:
# Arlington's Green Oaks pond dredging prints 'SUBTOTAL MOBILIZATION, BONDS &
# SWPPP : $205,000.00' for both bidders, the table parse read Dredgit's three
# mobilization rows and nothing else, its $205,000 'matched', and that tie-break
# threw away the coordinate parse that held both bidders' 17 rows.  The amounts
# rule 15 compares against come from lines that say TOTAL and are not a
# SUBTOTAL ('TOTAL BASE BID AMOUNT', 'Total Bid:', 'GRAND TOTAL').
_TOTAL_LINE_RE = re.compile(r"total", re.I)
_SUBTOTAL_LINE_RE = re.compile(r"sub[\s.\-]*totals?", re.I)
# A section's total is a total of part of a column too, however it is spelt:
# 'SECTION A - PAVING - TOTAL', 'TOTAL SECTION II', 'Total for Section C:',
# 'Total Group 5' (the 2026-11-19 corpus prints all four).  A line that NAMES
# one section, schedule, part, phase, division or group is that section's
# total -- unless it says it is the base bid, a grand total, a sum ('+') or a
# range of sections ('SECTION I-II', 'Sections 1 and 2').
_SECTION_TOTAL_RE = re.compile(
    r"^\W*(?:total\s+(?:for\s+)?)?(?:section|schedule|part|phase|division|group)\s+"
    r"(?:no\.?\s*)?[A-Z0-9]{1,4}\b(?!\s*(?:-|\u2013|through|thru|to|and|&)\s*[A-Z0-9]{1,4}\b)",
    re.I)
_COMBINED_TOTAL_RE = re.compile(r"base\s+bid|grand|\+|\ball\b|sections|schedules", re.I)


def section_total_line(s):
    """True for a line that prints ONE section's total (see above)."""
    return bool(_SECTION_TOTAL_RE.search(s or "")) and not _COMBINED_TOTAL_RE.search(s or "")


def total_line_amounts(strings):
    """printed_amounts of the lines that print a grand total, in cents."""
    return printed_amounts([s for s in (strings or [])
                            if s and _TOTAL_LINE_RE.search(s) and not _SUBTOTAL_LINE_RE.search(s)
                            and not section_total_line(s)])


def firm_names(recs):
    """Distinct bidder names of a parse that say they are firms (_FIRM_WORD_RE)."""
    return sum(1 for b in {r.get("bidder_raw") for r in recs if r.get("bidder_raw")}
               if _FIRM_WORD_RE.search(b))


# ---- the opening date a TABLE'S OWN PAGE prints (parser round 3) ----------
# find_dates dates a whole file, and for a council packet that bundles several
# lettings it can only flag the spread ('_ambiguous_span') -- the comment there
# names the real fix: date each table from the bid-opening line printed with
# it.  Grand Prairie's 2025-09-03 committee packet holds the Kirby Creek tab
# (opened Monday August 4, 2025) and, as an exhibit to another agenda item,
# Mansfield's Day Miar Road tab, whose seven pages each print 'Bid Opening
# Date: June 14, 2023'; every Day Miar row was dated 2025-08-04, two years and
# an inflation step late.  read_pdf keeps, per page, the latest opening-type
# date (BID_DATE_T1, not in the future) that page prints; read_pdf_best hands it
# to the page's rows; _parse_one_file uses it only in a file whose dates span
# more than the ambiguity window, labelled 'bid_open_table' (as precise as
# 'bid_open_or_due': it is that line, read on the table's own page).
_PAGE_DATES = {}


# BID_DATE_T1 without its 'tabulat': a tab's page FOOTER prints the date the
# sheet was printed beside the workbook's name ('6/19/2023 Page 7 of 14
# Day-Miar-Bid-Bid-Tabulation-20230619.xlsx'), five days after the opening.
_PAGE_OPENING_RE = re.compile(
    r"bids?\s*open|opened|bid\s*opening|bid\s*due|due\s*date|close\s*date|closing|"
    r"solicitation\s*due|bids?\s*received", re.I)


def page_opening_date(lines):
    """The latest bid-opening date printed on one page's lines, or ''."""
    import datetime as _dt
    today = _dt.date.today().isoformat()
    ds = [d for ln in lines or () if ln and _PAGE_OPENING_RE.search(ln) for d in _dates_in(ln)
          if d[:10] <= today]
    return max(ds) if ds else ""


_SHEET_PAGE_RE = re.compile(r"^(?:coords_)?p(\d+)")


def read_pdf_best(path, stats):
    """_read_pdf_best, with each row's page opening date (page_opening_date)
    attached as page_bid_date ('' when the page prints none)."""
    recs, audit, strings = _read_pdf_best(path, stats)
    dates = _PAGE_DATES.pop(path, {}) or {}
    for r in recs:
        m = _SHEET_PAGE_RE.match(r.get("src_sheet") or "")
        r["page_bid_date"] = dates.get(int(m.group(1)), "") if m else ""
    return recs, audit, strings


def _read_pdf_best(path, stats):
    """Run both PDF strategies and keep the one the page itself vouches for.

    pdfplumber's table detection wins on some templates and collapses several
    data rows into one cell on others (Arlington), where column geometry wins.
    Rather than hard-coding which owner gets which parser, score both by
    arithmetic self-consistency and take the better one.
    """
    tbl, audit, strings = read_pdf(path, stats)
    try:
        crd = read_pdf_coords(path, stats)
    except Exception as e:
        stats.setdefault("coord_parser_errors", []).append(
            "%s: %s" % (os.path.basename(path), type(e).__name__))
        crd = []

    t_rate, t_n = _arith_ok_rate(tbl)
    c_rate, c_n = _arith_ok_rate(crd)
    t_unit, _tu = _unit_valid_rate(tbl)
    c_unit, _cu = _unit_valid_rate(crd)

    # A parse whose unit column is not units is structurally broken, whatever
    # its arithmetic says, so that gate is applied before the comparison.
    had_rows = bool(crd) or bool(tbl)
    gated = False
    if c_unit is not None and c_unit < 0.5:
        crd = []
        gated = True
    if t_unit is not None and t_unit < 0.5:
        tbl = []
        gated = True
    # The two cases are counted apart, because the old single counter asserted
    # a cause it had not established.  It incremented whenever BOTH strategies
    # ended empty, which includes every PDF that was never a bid tabulation and
    # produced nothing to begin with -- so its 515 read as "515 files rejected
    # for bad units" when most of them had no rows for the gate to reject.
    # A counter whose name names a cause has to be scoped to that cause.
    if not crd and not tbl:
        if had_rows and gated:
            stats["parses_rejected_bad_units"] = (
                stats.get("parses_rejected_bad_units", 0) + 1)
            stats.setdefault("rejected_bad_units_files", []).append(
                "%s (table_unit=%s coord_unit=%s)"
                % (os.path.basename(path),
                   None if t_unit is None else round(t_unit, 3),
                   None if c_unit is None else round(c_unit, 3)))
        else:
            stats["parses_empty_both_strategies"] = (
                stats.get("parses_empty_both_strategies", 0) + 1)

    # ---- coverage, judged before cleanliness -----------------------------
    # Arithmetic self-consistency only describes the rows that survived, so it
    # cannot see a parse that threw rows away.  Bidder coverage can.
    t_bid, c_bid = _bidders_of(tbl), _bidders_of(crd)
    t_pages, c_pages = _pages_of(tbl), _pages_of(crd)

    # When the two strategies covered DISJOINT pages, neither is "better" and
    # both score well on what they did read -- collin 58471 had coords on page 1
    # and tables on pages 2-3, each scoring 1.00, so any choice threw away half
    # the file.  Merging is the only correct action, and it cannot duplicate a
    # row because a row belongs to exactly one page.
    if tbl and crd and t_pages and c_pages and not (t_pages & c_pages):
        merged = list(tbl) + list(crd)
        stats["pdf_strategy_merged"] = stats.get("pdf_strategy_merged", 0) + 1
        stats.setdefault("pdf_strategy", {})[os.path.basename(path)] = {
            "chosen": "merged_disjoint_pages",
            "table_rows": len(tbl), "coord_rows": len(crd),
            "table_pages": sorted(t_pages), "coord_pages": sorted(c_pages),
            "table_arith_ok": (round(t_rate, 4) if t_rate is not None else None),
            "coord_arith_ok": (round(c_rate, 4) if c_rate is not None else None),
        }
        aud = list(audit) + [{
            "src_file": os.path.basename(path), "src_sheet": "coords",
            "header_row": 0, "n_price_cols": 0, "n_rows": len(crd),
            "bidders": sorted(c_bid)}]
        return merged, aud, strings

    # Prefer coordinates when they are materially cleaner, or when they recover
    # rows the table strategy missed entirely.
    pick_coords = False
    if crd:
        if not tbl:
            pick_coords = True
        elif t_rate is None and c_rate is not None:
            pick_coords = True                      # only coords has evidence
        elif c_rate is None and t_rate is not None:
            pick_coords = False
        elif t_rate is None and c_rate is None:
            pick_coords = len(crd) > len(tbl) * 1.1  # no evidence: take fuller
        elif c_rate >= t_rate + 0.02:
            pick_coords = True
        elif abs(c_rate - t_rate) < 0.02 and len(crd) > len(tbl) * 1.1:
            pick_coords = True

    # Coverage override: a parse that found materially fewer bidders has lost
    # whole price columns, and no arithmetic score redeems that.  The threshold
    # is deliberately coarse (strictly more than half again as many bidders) so
    # it fires only on real column loss, not on a name that failed to read.
    #
    # ZERO bidders is handled first and separately.  A parse with no bidder name
    # at all is not merely worse -- every one of its rows is discarded later by
    # the no_bidder_name filter, so choosing it means choosing nothing.  The
    # earlier version of this guard required `len(t_bid) and len(c_bid)`, i.e.
    # BOTH sides to have bidders, which excluded precisely the clearest case.
    # Observed on arlington/PWDR19010C (Kee Branch Trib 1): tables scored 25
    # rows / 0 bidders / arith 1.00, coords 10 rows / 2 bidders / arith 1.00,
    # the chooser took tables, and all 25 rows were then dropped -- a file that
    # looked parsed and contributed nothing.  It is the only confirmed
    # permanent-anchored-TRM observation in capital channel work.
    if tbl and crd:
        if len(c_bid) and not len(t_bid):
            pick_coords = True
        elif len(t_bid) and not len(c_bid):
            pick_coords = False
        elif len(t_bid) and len(c_bid):
            if len(c_bid) > len(t_bid) * 1.5:
                pick_coords = True
            elif len(t_bid) > len(c_bid) * 1.5:
                pick_coords = False
            elif (t_rate is None and c_rate is None) or (
                    t_rate is not None and c_rate is not None and abs(c_rate - t_rate) < 0.02):
                # Equally clean and close in coverage: take the parse with
                # more NAMED rows -- the rows that survive build_line_items' no-name
                # filter.  The 2026-11-19 repairs made the table strategy name
                # more of its columns, and on Arlington PWSM24005 it then tied
                # with the coordinate parse and won while still missing one
                # bidder's name ('Ken-Do Construction Waxahachie, Texas' reads
                # as a city line): 50 named rows became 40.
                # Only where the other parse leaves rows UNNAMED, though: when
                # every table row has its name, a few more coordinate rows are
                # not coverage.  Mesquite 2020-095 / 2021-001 / 23-6666 and
                # Collin 58112 name every row in both parses; the coordinate
                # parse had 2-9 more rows (total lines read as items) and
                # wrapped name words filed under the wrong column ('JB & Co,
                # LLC Ark', 'TREG Iron T Construction, Inc'), and taking it
                # cost every one of their printed-total matches (7/7 -> 0/7).
                n_t = sum(1 for r in tbl if looks_like_bidder(str(r.get("bidder_raw") or "")))
                n_c = sum(1 for r in crd if looks_like_bidder(str(r.get("bidder_raw") or "")))
                cents = total_line_amounts(strings)          # grand totals only
                h_t, h_c = printed_total_hits(tbl, cents), printed_total_hits(crd, cents)
                f_t, f_c = firm_names(tbl), firm_names(crd)
                # the document's own totals decide -- unless the parse they
                # favour names fewer firms: Grand Prairie's Trinity Blvd packet
                # coordinate parse hit four page subtotals under 'Item 11',
                # 'Item 15', 'LUMIN8' while the table parse had the bidders
                if h_c != h_t and (f_c >= f_t if h_c > h_t else f_t >= f_c):
                    pick_coords = h_c > h_t
                    stats["pdf_strategy_by_printed_totals"] = \
                        stats.get("pdf_strategy_by_printed_totals", 0) + 1
                elif n_c > n_t and n_t < len(tbl):
                    pick_coords = True
                elif n_t > n_c and n_c < len(crd):
                    pick_coords = False

    stats.setdefault("pdf_strategy", {})[os.path.basename(path)] = {
        "chosen": "coords" if pick_coords else "tables",
        "table_rows": len(tbl),
        "table_arith_ok": (round(t_rate, 4) if t_rate is not None else None),
        "table_checkable": t_n,
        "coord_rows": len(crd),
        "coord_arith_ok": (round(c_rate, 4) if c_rate is not None else None),
        "coord_checkable": c_n,
        "table_unit_valid": (round(t_unit, 3) if t_unit is not None else None),
        "coord_unit_valid": (round(c_unit, 3) if c_unit is not None else None),
        "table_bidders": len(t_bid),
        "coord_bidders": len(c_bid),
        "table_pages": sorted(t_pages),
        "coord_pages": sorted(c_pages),
    }
    if pick_coords:
        aud = [{"src_file": os.path.basename(path), "src_sheet": "coords",
                "header_row": 0, "n_price_cols": 0, "n_rows": len(crd),
                "bidders": sorted(set(r["bidder_raw"] for r in crd if r["bidder_raw"]))}]
        return crd, aud, strings
    return tbl, audit, strings


# ---- many data rows packed into ONE table row ------------------------------
# Where a tab draws no rules between its items, pdfplumber returns the whole
# item list as ONE row whose every cell holds one line per item: Coppell's
# 2021-04-19 tab (Bid Tab - Ranked) came back as a single row of 22
# newline-joined cells -- 86 items x 9 bidders -- and txt() glued each column
# into one cell, so the letting yielded nothing but its TOTALS line.  The row
# is split back into its lines only where the cells PROVE the alignment: four
# or more cells hold nothing but numbers/amounts on three or more lines, and
# EVERY non-empty cell of the row has exactly that many lines (a trailing
# blank or '$ -' line aside).  Text that merely wraps never meets this -- a
# wrapped description has more lines than the amounts beside it -- and such a
# row is left as it was.  Only rows UNDER a header row of the same table are
# split, so the split rows are read against columns the header names; a
# header-less continuation table is left to the paths that already handle it
# (on Collin 2025-01-13's uniform tab, splitting those made the header-less
# inference read an item's description as a bidder's name).
_PACK_MONEY_LINE_RE = re.compile(r"^\s*\(?-?\s*\$?\s*-?\s*[\d,]*\.?\d*\s*\)?\s*$")
_PACK_BLANK_LINE_RE = re.compile(r"^\s*\$?\s*-*\s*$")


# ---- the TEXT of several rows stacked in the first row's cell -------------
# The mirror image of a packed row: every number sits on its own row, but the
# words of several items landed in ONE cell of the first, and the cells below
# it are empty.  Bedford SWIFT 21-09 / 21-13 (Joiner Acres, Bell Manor) prints
# items 23-27 that way: the description cell of item 23 holds five lines --
# 'Transfer existing water meter ...', 'Tie into existing water line',
# 'Furnish and install 20" x 8" tapping sleeve ...', 'Cut and plug existing
# water main', 'Furnish and install Ductile Iron Fittings ...' -- while items
# 24-27 carry their quantities and prices and no words.  txt() then glued the
# five lines into one description priced at item 23's $100 per meter, and the
# four rows below kept prices with no description (also items 29-30, 37-38,
# 51-53; and items 1-2, where the ITEM cell holds '1 Mobilization' over '2
# Furnish and install 20-inch PVC water pipe ...' and item 2's row, with no
# number or words left, was dropped).  The lines are given back one entry per
# row, only where the count proves it: the cell's row holds numbers, the k
# rows right below it hold numbers AND a unit of measure (a total line has no
# unit: given the tail of a wrapped description it became an item priced at
# the column total -- Frisco 2610-001, Farmers Branch R2021-074 in the first
# replay), those k rows have nothing in that column, and the cell splits into
# exactly k + 1 entries.  A cell in capitals only is one entry.  An
# entry starts at a line that opens with an item number when two or more lines
# do; otherwise at a line that opens with a capital, unless the line before
# ends in a comma, a hyphen or a joining word (a description wrapped onto a
# second line stays one entry).  Anything else is left as printed.
_ITEM_LINE_RE = re.compile(r"^\s*\d{1,4}[A-Za-z]?[.)]?\s+[A-Za-z(\"'#]")
_ITEM_TEXT_RE = re.compile(r"^(\d{1,4}[A-Za-z]?)[.)]?\s+([A-Za-z(\"'#].*)$")
_WRAP_END_RE = re.compile(r"(?:[,\-/&(]|\b(?:and|or|of|with|for|to|the|in|on|at|by|per|a|an))\s*$",
                          re.I)


def _cell_entries(s):
    lines = [ln.strip() for ln in str(s).split("\n") if ln.strip()]
    if len(lines) < 2:
        return [" ".join(lines)] if lines else []
    groups = []
    numbered = sum(1 for ln in lines if _ITEM_LINE_RE.match(ln)) >= 2
    if not numbered and not re.search(r"[a-z]", " ".join(lines)):
        return [" ".join(lines)]          # all capitals: a capital opens nothing
    for ln in lines:
        if not groups:
            groups.append([ln])
        elif numbered:
            if _ITEM_LINE_RE.match(ln):
                groups.append([ln])
            else:
                groups[-1].append(ln)
        elif (ln[0].isupper() or ln[0].isdigit()) and not _WRAP_END_RE.search(groups[-1][-1]):
            groups.append([ln])
        else:
            groups[-1].append(ln)
    return [" ".join(g) for g in groups]


# ... and the NUMBERS of several rows stacked the same way: Arlington PWDR22005
# prints the quantities of items 301-317 as seventeen lines of item 301's QTY
# cell, the sixteen cells below it empty.  Glued into one number (1.83e41) the
# quantity failed item 301's arithmetic and the row left the panel ($27,720 of
# the low bid).  A cell of plain numbers only, one per line and no '$', is
# split by the same count proof, one line per row -- from three lines up.  Two
# lines are weaker evidence (one number broken across lines reads the same),
# and in the 2026-11-19 replay a two-line stack (Richardson 01-22 Jupiter
# Road, '7 / 3') sat in a table parse that loses a bidder's whole column:
# cleaned up, that parse tied the coordinate one and won the strategy choice.
_STACKED_NUMBER_LINE_RE = re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")


def _stacked_numbers(s):
    lines = [ln.strip() for ln in str(s).split("\n") if ln.strip()]
    if len(lines) >= 3 and all(_STACKED_NUMBER_LINE_RE.match(ln) for ln in lines):
        return lines
    return []


# (round 11, .32) a UNIT column stacked into one cell.  Coppell's dog-park tab (2025-7987) hands
# pdfplumber its whole unit column as ONE cell on the first item row -- 'LS\nLS\nLS\nLS\nLF ...', 46
# units for 46 items -- beside 45 item rows with an empty unit cell, so the first item read the 46 units
# as its unit and the others none.  The rows below hold no unit (they are all in the stack), so the
# item_row test the stacked numbers rely on cannot pass; a stack of nothing but units (UNIT_MAP, three
# or more) is spread over the data rows below it with an empty cell in its column -- counted up to the
# first total line -- under the same count proof: exactly one unit per row.
def _stacked_units(s):
    lines = [ln.strip() for ln in str(s).split("\n") if ln.strip()]
    if len(lines) >= 3 and all(norm_unit(ln) in KNOWN_UNITS and not NUMERIC_UNIT_RE.match(ln) for ln in lines):
        return lines
    return []


def spread_stacked_cells(table, stats=None):
    """Rows of a raw pdfplumber table with stacked text cells handed back one
    entry per row (see above)."""
    rows = [list(r) for r in (table or [])]

    def data_row(r):
        return sum(1 for c in r if c and num(txt(c)) is not None) >= 2

    def item_row(r):
        # a priced ITEM: numbers and a unit of measure.  A total line has
        # money and no unit -- given the last line of a wrapped description
        # it would turn into an item priced at the column total.
        return data_row(r) and any(c and norm_unit(txt(c)) in KNOWN_UNITS
                                   and not NUMERIC_UNIT_RE.match(txt(c)) for c in r)

    width = max((len(r) for r in rows), default=0)
    moved = 0
    for c in range(width):
        i = 0
        while i < len(rows):
            s = rows[i][c] if c < len(rows[i]) else None
            s = str(s) if s else ""
            flat = re.sub(r"\s", "", s)
            stacked = _stacked_numbers(s) if "\n" in s else []
            units = _stacked_units(s) if "\n" in s and not stacked else []
            if "\n" in s and flat and (stacked or sum(ch.isalpha() for ch in flat) > 0.5 * len(flat)) \
                    and data_row(rows[i]):
                j = i + 1
                while (j < len(rows) and not (rows[j][c] if c < len(rows[j]) else None)
                       and (item_row(rows[j]) or
                            (units and data_row(rows[j])
                             and not any(x and TOTAL_WORD_RE.search(txt(x)) for x in rows[j])))):
                    j += 1
                k = j - i - 1
                ents = (stacked or units or _cell_entries(s)) if k else []
                if k and len(ents) == k + 1:
                    for n, e in enumerate(ents):
                        row = rows[i + n]
                        while len(row) <= c:
                            row.append(None)
                        row[c] = e
                    moved += k
                    i = j
                    continue
            i += 1
    if stats is not None and moved:
        stats["stacked_cells_spread"] = stats.get("stacked_cells_spread", 0) + moved
    return rows


def split_packed_rows(table, stats=None):
    out, header_seen = [], False
    for row in table:
        if not header_seen:
            header_seen = bool(detect_price_pairs([txt(c) for c in row]))
            out.append(row)
            continue
        cells = ["" if c is None else str(c) for c in row]
        lines = []
        for c in cells:
            ls = c.split("\n") if c else []
            while len(ls) > 1 and _PACK_BLANK_LINE_RE.match(ls[-1]):
                ls.pop()
            lines.append(ls)
        money = [i for i, c in enumerate(cells)
                 if len(lines[i]) >= 3 and any(ch.isdigit() for ch in c)
                 and all(_PACK_MONEY_LINE_RE.match(x) for x in lines[i])]
        n = len(lines[money[0]]) if money else 0
        if len(money) < 4 or any(c and len(lines[i]) != n for i, c in enumerate(cells)):
            out.append(row)
            continue
        for k in range(n):
            out.append([lines[i][k] if cells[i] else row[i] for i in range(len(row))])
        if stats is not None:
            stats["packed_rows_split"] = stats.get("packed_rows_split", 0) + 1
    return out


# ---- bidder names printed ABOVE the ruled table ----------------------------
# pdfplumber's table is the ruled area; a template can print the firm names
# (and the captions) above the rules, outside every cell.  Mansfield 21-4436
# (US 287 utility relocation: dry riprap, hydromulch, sewer) prints ENGINEER'S
# ESTIMATE, Blackrock Construction, FM Utilities, ... over its seven column
# pairs above a table that holds only item rows: 546 priced cells, every one
# dropped as no_bidder_name.  The page's words know where they sit, so the
# names are read from the nearest text line above the table whose fragments,
# cut to each pair's x-range (the pair's two columns as the table ruled them),
# look like firms -- caption lines ('UNIT', 'PRICE AMOUNT') are passed over.
# It must be a ROW of names: two or more pairs named from the same line (a
# one-column table is never named this way -- any line above it would do),
# not one word repeated over every pair, no amount in a name, and no word may
# run across a pair boundary -- a title centred over the money block is text
# that crosses columns, and is refused.  Only within 72 pt of the table, and
# only for pairs the table itself left unnamed.
def names_above_table(page, table, pairs, band=72.0):
    """[name or '' per pair] from the text line just above a pdfplumber Table,
    or None when no such line names the pairs."""
    cols = getattr(table, "columns", None)
    if not cols or not pairs:
        return None
    rng, tops = [], []
    for pc, tc in pairs:
        if max(pc, tc) >= len(cols):
            return None
        a = [b for b in cols[pc].cells if b]
        z = [b for b in cols[tc].cells if b]
        if not a or not z:
            return None
        rng.append((min(b[0] for b in a), max(b[2] for b in z)))
        tops.append(min(b[1] for b in a + z))
    bounds = sorted({x for r in rng for x in r})
    # Above the pairs' OWN first cells, not the table's top edge: a table whose
    # right-hand columns are ruled higher than the rest (a title cell over the
    # last firms) has its top there, and the names over the lower columns sit
    # inside the table's box but in no cell.  Grand Prairie's 2025-09-03 packet
    # (Day Miar Road, pages 77-83) rules 'Texas Sterling' and 'Ed Bell
    # Construction' into cells and prints 'McMahon Contracting' (the low
    # bidder, $13,293,899.33) and 'Reliable Paving, Inc.' over cells that
    # start 90 pt lower; both columns were dropped as nameless.  Where every
    # pair starts at the table's top this is the table's top, as before.
    top = max(tops) if tops else table.bbox[1]
    words = [w for w in page.extract_words()
             if w["bottom"] <= top + 1 and w["top"] >= top - band]
    lines = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        for ln in lines:
            if abs(ln[0] - w["top"]) <= 2.0:
                ln[1].append(w)
                break
        else:
            lines.append([w["top"], [w]])
    for _t, ws in sorted(lines, key=lambda l: -l[0]):        # nearest the table first
        ws.sort(key=lambda w: w["x0"])
        if _caption_only(" ".join(w["text"] for w in ws)):
            continue                                    # 'UNIT' / 'PRICE AMOUNT'
        crosses = any(w["x0"] + 1 < b < w["x1"] - 1 for w in ws for b in bounds) or any(
            w1["x1"] <= b <= w2["x0"] and w2["x0"] - w1["x1"] < 3.5
            for w1, w2 in zip(ws, ws[1:]) for b in bounds)
        if crosses:
            continue
        texts = [" ".join(w["text"] for w in ws if x0 <= (w["x0"] + w["x1"]) / 2 < x1)
                 for x0, x1 in rng]

        firm = _name_candidate
        named = [t for t in texts if firm(t)]
        if len(named) < 2 or len({txt(t).lower() for t in named}) == 1:
            continue
        return [_block_label_strip(strip_address(t) or t) if firm(t) else "" for t in texts]
    return None


# ---- an item row printed UNDER the ruled table, cut at the page foot ------
# pdfplumber's table is the area the rules close; a row whose bottom rule is
# not drawn -- the last row of a page, cut by the page break -- is in no cell.
# Cedar Hill Complete Streets 2A ends page 1 with 'B-1 MOBILIZATION (5% OF
# CONTRACT PRICE) 1 LS' and every column's price under the ruled area (only
# the shaded estimate cell closes, as a one-row table of its own), so B-1 was
# lost for every bidder: Axis Contracting's base read $3,493,710.17 against a
# printed $3,613,710.17.  The page's words know where they sit: the text lines
# directly under the table (each within two row heights of the one above), cut
# to the table's columns, are read as rows when each is an ITEM -- two or more
# numbers, a unit of measure, words -- and no word crosses a column rule or
# lies in another table of the page (a fragment of a few columns, like the
# estimate cell, excepted).  A total line (no unit), a footer or a note ends
# the search.
def rows_below_table(page, tables, ti, max_rows=3):
    """Grid rows (one text per column) for the item lines printed right under
    pdfplumber Table tables[ti] outside its rules, or []."""
    t = tables[ti]
    # (a table stitch_side_tables put together has no rows of its own)
    if getattr(t, "rows", None) is None or len(t.rows) < 3:
        return []
    best = max(t.rows, key=lambda r: sum(c is not None for c in r.cells))
    if any(c is None for c in best.cells):
        return []
    bounds = [(c[0], c[2]) for c in best.cells]
    hs = sorted(r.bbox[3] - r.bbox[1] for r in t.rows)
    rh = hs[len(hs) // 2]
    walls = [o.bbox for j, o in enumerate(tables)
             if j != ti and (getattr(o, "columns", None) is None
                             or 2 * len(o.columns) >= len(bounds))]
    floor = t.bbox[3]
    if floor + 1 >= page.bbox[3]:
        return []
    band = page.within_bbox((page.bbox[0], max(page.bbox[1], floor - 1), page.bbox[2],
                             min(page.bbox[3], floor + (3 * max_rows + 1) * rh)))
    lines = []
    for w in sorted((w for w in band.extract_words() if w["top"] >= floor - 1),
                    key=lambda w: (w["top"], w["x0"])):
        if lines and abs(lines[-1][0] - w["top"]) <= 2.0:
            lines[-1][1].append(w)
        else:
            lines.append([w["top"], [w]])
    out = []
    for top, ws in lines:
        if top - floor > 2 * rh or len(out) >= max_rows:
            break
        cells = [""] * len(bounds)
        for w in sorted(ws, key=lambda w: w["x0"]):
            cx = (w["x0"] + w["x1"]) / 2
            k = next((i for i, (a, b) in enumerate(bounds) if a <= cx < b), None)
            if (k is None or w["x0"] < bounds[k][0] - 2 or w["x1"] > bounds[k][1] + 2
                    or any(o[0] <= cx <= o[2] and o[1] <= w["top"] < o[3] for o in walls)):
                return out
            cells[k] = (cells[k] + " " + w["text"]).strip()
        nums = sum(1 for c in cells if c and num(c) is not None)
        unit = any(c and norm_unit(c) in KNOWN_UNITS and not NUMERIC_UNIT_RE.match(c)
                   for c in cells)
        words = any(c and num(c) is None and norm_unit(c) not in KNOWN_UNITS
                    and re.search(r"[A-Za-z]{3}", c) for c in cells)
        if nums < 2 or not unit or not words:
            break
        out.append(cells)
        floor = max(w["bottom"] for w in ws)
    return out


# ---- text the page DRAWS but does not SHOW ---------------------------------
# pdfplumber reads every glyph in the content stream; a viewer shows only those
# inside the clip path and not painted over later.  Two layouts put hidden
# text on top of what is printed, letter by letter:
#   * painted over -- Cedar Hill PW23-0009 (N Joe Wilson Rd signalization)
#     draws its page-2 rows twice, the first copy shifted six rows down and
#     then covered by a white rectangle.  Interleaved with the visible copy,
#     every cell of the page read 'ICLOSNN F(ILREMD)A' / '$$ 6 , 280205..0000',
#     and the page's 32 items ($159,051.84 of Texas Standard's printed
#     $522,726.54) were lost.  Balch Springs Elam Rd's 'two tabs overprinted'
#     (failed_arithmetic_files) is the same: 4,189 covered characters.
#   * clipped away -- Excel clips the text of a cell at its border: Cedar Hill
#     Complete Streets 2A repeats 'EDC PARKING LOT' under page 2's first row
#     (B-2 read 'EDC BP NTGRA FLFOIC TCONTROL'), and McKinney 21-0275's
#     descriptions run on under the unit column ('sidewalk or R.O.W.' woven
#     into 'SY' gave unit 'eSwYalk or R.O': 27 rows unit_suspect).
# MuPDF knows both: its TEXT_CLIP extraction drops the clipped glyphs, and its
# text trace and drawing list share one paint order, so a glyph is covered when
# an OPAQUE filled rectangle painted after it contains its box (invisible OCR
# text -- render mode 3 -- is never taken out).  Those glyphs are matched to
# pdfplumber's characters (same letter, centre within a point) and the page is
# read without them.  If the two readers do not agree where the glyphs are
# (fewer than 80% matched), the page is read as before.
def hidden_text_chars(fz_page):
    """[(char, x-centre, y-centre)] in pdfplumber's page coordinates of the
    glyphs a PyMuPDF page draws but does not show."""
    import fitz

    def spans(flags):
        for b in fz_page.get_text("rawdict", flags=flags)["blocks"]:
            for ln in b.get("lines", ()):
                for sp in ln["spans"]:
                    yield [(ch["c"], tuple(round(v, 1) for v in ch["bbox"])) for ch in sp["chars"]]
    shown = Counter(k for sp in spans(fitz.TEXT_CLIP) for k in sp)
    hid = Counter()
    for sp in spans(0):
        vis = []
        for k in sp:
            vis.append(shown[k] > 0)
            if shown[k] > 0:
                shown[k] -= 1
        letters = [i for i, k in enumerate(sp) if k[0].strip()]
        word = [0] * len(sp)            # the word (run of non-spaces) of each glyph
        w = 0
        for i, k in enumerate(sp):
            if not k[0].strip():
                w += 1
            word[i] = w
        numeric_shown = {word[i] for i, k in enumerate(sp) if vis[i] and k[0].strip()} - {
            word[i] for i, k in enumerate(sp) if k[0].isalpha()}
        for i, k in enumerate(sp):
            if vis[i]:
                continue
            # a NUMBER the page shows in part keeps its clipped glyphs: dropped,
            # they would make another number of what the page prints (Glenn
            # Heights FY24's overprinted '$$05,,000000..0000' turned into
            # $50,000,000,000).  A number clipped whole goes, as words do ('0-50
            # square yards' run on under McKinney 21-0275's unit column).
            if word[i] in numeric_shown:
                continue
            # a clipped SPACE between two shown letters of its span still
            # separates them ('Traffic Control[ ]Implementation', a wrap
            # point in Mesquite 24-7401): dropped, the words would merge
            if not k[0].strip():
                left = [j for j in letters if j < i]
                right = [j for j in letters if j > i]
                if left and right and vis[left[-1]] and vis[right[0]]:
                    continue
            hid[k] += 1
    hid = {k: n for k, n in hid.items() if n > 0}
    fills = []
    for g in fz_page.get_drawings():
        if g.get("fill") is None or g.get("type") not in ("f", "fs"):
            continue
        if g.get("fill_opacity") is not None and g["fill_opacity"] < 1.0:
            continue
        for it in g["items"]:
            if it[0] == "re" and it[1].width >= 3 and it[1].height >= 3:
                fills.append((g["seqno"], fitz.Rect(it[1])))
    if fills:
        last = max(s for s, _ in fills)
        for t in fz_page.get_texttrace():
            if t.get("type") == 3 or t["seqno"] >= last:
                continue
            later = [r for s, r in fills if s > t["seqno"]]
            for ch in t["chars"]:
                c, bb = chr(ch[0]), fitz.Rect(ch[3])
                if (not bb.is_empty and any(
                        r.x0 - .5 <= bb.x0 and bb.x1 <= r.x1 + .5
                        and r.y0 - .5 <= bb.y0 and bb.y1 <= r.y1 + .5 for r in later)):
                    k = (c, tuple(round(v, 1) for v in ch[3]))
                    hid[k] = max(hid.get(k, 0), 1)
    rot = fz_page.rotation_matrix
    out = []
    for (c, bb), n in hid.items():
        r = fitz.Rect(bb) * rot
        out.extend([(c, (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)] * n)
    return out


def visible_text_page(page, fz_page, stats=None):
    """The pdfplumber page without the characters it does not show (see
    hidden_text_chars), or the page itself."""
    if fz_page is None:
        return page
    try:
        hid = hidden_text_chars(fz_page)
    except Exception:                                         # noqa: BLE001
        return page
    if not hid:
        return page
    cells = defaultdict(list)
    for c, x, y in hid:
        cells[(c, int(x // 2), int(y // 2))].append([x, y, False])
    drop, dropped = set(), []
    for ch in page.chars:
        x, y = (ch["x0"] + ch["x1"]) / 2, (ch["top"] + ch["bottom"]) / 2
        gx, gy = int(x // 2), int(y // 2)
        hit = next((e for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                    for e in cells.get((ch["text"], gx + dx, gy + dy), ())
                    if not e[2] and abs(e[0] - x) <= 1.0 and abs(e[1] - y) <= 1.0), None)
        if hit is not None:
            hit[2] = True
            drop.add(id(ch))
            dropped.append(ch["text"])
    # spaces need not be glyphs in both readers: the agreement is counted on letters
    if sum(1 for e in dropped if e.strip()) < 0.8 * sum(1 for c, _x, _y in hid if c.strip()):
        if stats is not None:
            stats["hidden_text_unmatched_pages"] = stats.get("hidden_text_unmatched_pages", 0) + 1
        return page
    if stats is not None:
        stats["hidden_text_chars_dropped"] = stats.get("hidden_text_chars_dropped", 0) + len(drop)
    return page.filter(lambda o: id(o) not in drop)


def _open_fitz(path):
    """The PDF opened with PyMuPDF for visible_text_page, or None."""
    try:
        import fitz
        return fitz.open(path)
    except Exception:                                         # noqa: BLE001
        return None


# ... and the page TITLE above such a table can say which bid it is.  Mansfield
# 21-4436 prints two full tabulations of the same 39 items: page 1 'BASE BID
# TABULATION', page 2 'ALTERNATIVE BID TABULATION' (another pipe scheme, priced
# in full).  Read as BASE BID, the alternative doubled every bidder's base
# total (Blackrock 4,681,171 against a printed 2,262,003).  Where the names
# came from above the ruled area, the title over it is read too: a line that
# names an alternate/alternative bid, tabulation or schedule and does not say
# 'base' opens the table in that section.
_ALT_TITLE_RE = re.compile(
    r"\balternat(?:e|es|ive|ives)\b.*\b(?:bids?|tabulation|schedule|proposal)\b|"
    r"\b(?:bid|schedule)\s+alternat(?:e|es|ive|ives)\b", re.I)


def _misfit_row(r):
    """A row read under a borrowed header whose cells sit in the wrong columns:
    an amount or a count where the description goes (unless it is just the
    item number again -- Collin 54857 prints 'Line # Description' in ONE cell,
    so item and description share a column on every page, its own included),
    a unit code there ('HR', 'LS': Grand Prairie's ditch-maintenance packet
    lent a bid header to a contractor's labour/equipment cost breakdown), or
    a dollar amount where the item number goes ('$374,852.00' -- the same
    packet's project-budget box)."""
    d, it = txt(r.get("description")), txt(r.get("item_no"))
    if num(d) is not None and d != it:
        return True
    # the whole cell a unit ('HR', 'LS', '1 day'), not norm_unit's reading of
    # a trailing '(LF)' -- 'Furnish 8-inch PVC pipe (LF)' is a description
    s = d.lower().rstrip(".")
    s2 = re.sub(r"[^a-z/ ]", "", s).strip()
    if (s and s in UNIT_MAP) or (s2 and s2 in UNIT_MAP):
        return True
    return bool(re.match(r"^\(?\$", it))


def inherited_parse_fits(recs):
    """False when a table read under a BORROWED header shows the columns do not
    line up (see read_pdf): most rows are misfits (_misfit_row: '$30,600.00'
    as a description), or most checkable rows fail quantity x price ==
    extension (three or more)."""
    if recs and sum(_misfit_row(r) for r in recs) * 2 > len(recs):
        return False
    rate, n_chk = _arith_ok_rate(recs)
    return rate is None or n_chk < 3 or rate >= 0.5


def header_prefix(grid, a, inherited):
    """The header rows (names row + caption row) a later headerless table may
    borrow from this one, or None to keep lending the previous ones.

    An INFERRED header lends nothing: its header_row indexes the grid with the
    synthetic row inserted, so the slice of the real grid is two DATA rows.
    Dallas County 2024-038-7025 (Riverfront Blvd) lent its page-3 item rows
    that way -- the real page-1 header was overwritten and page 8 (57 priced
    rows) had nothing left to inherit -- and Mansfield 21-4017 lent its first
    item row, which the next page then read again, once per bidder."""
    if not a or inherited or a.get("inferred"):
        return None
    h = a["header_row"] - 1
    return [row[:] for row in grid[max(0, h - 1):h + 1]]


def alternate_title_above(page, table, band=90.0):
    """'ALTERNATIVE BID TABULATION' from the text just above a table, or ''."""
    top = table.bbox[1]
    lines = {}
    for w in page.extract_words():
        if w["bottom"] <= top + 1 and w["top"] >= top - band:
            lines.setdefault(round(w["top"]), []).append(w)
    for _t, ws in sorted(lines.items(), key=lambda kv: -kv[0]):
        s = " ".join(w["text"] for w in sorted(ws, key=lambda w: w["x0"]))
        # a line with an amount is the previous table's TOTAL line, not this
        # one's title: NRH 4180 prints 'TOTAL BID ALTERNATE #1 - SIDEWALK AND
        # CURB RAMPS $24,000.00' right above its Alternate #2 table
        if re.search(r"\$|\d[\d,]*\.\d\d\b", s):
            continue
        if _ALT_TITLE_RE.search(s) and not re.search(r"\bbase\b", s, re.I):
            return txt(s).upper()[:60]
    return ""


def may_borrow_header(r, a, prefix_cols, prefix_n, page, prefix_page, width):
    """Whether a table is read again under the previous table's header (see
    read_pdf): always when it found no header of its own; when inference read
    it but named no column, only if that header comes from a table just as
    wide (the same template continued -- Grand Prairie's Dry Branch packet
    follows its 10-column bid tab with 8-column materials-testing pay
    estimates, whose rows must not take the bid tab's names) and has two or
    more pairs or was vouched for within a page (a one-bidder header is lent
    no further, as lend_names)."""
    if not prefix_cols:
        return False
    if a is None:
        return True
    nameless = bool(r and a.get("inferred") and not any(a["bidders"]))
    return (nameless and prefix_cols == width
            and (prefix_n >= 2 or page - prefix_page <= 1))


def borrows_inferred_header(r, a, inherited, grid, inf_prefix, inf_page, page):
    """Whether a table that read nothing is read again under the INFERRED
    header of a table above it (see read_pdf): it found no header of its own,
    has fewer than four rows below its first (too few to infer from), is as
    wide as that header, sits on its page or the next, and its first row
    REPEATS the row printed over that header -- two or more of its cells, in
    the same columns (Fish Creek: 'QUANTITY | UNIT | UNIT PRICE (NUMBER
    ONLY) | ...'), so it is the same template continued.  A short table
    without that proof is left alone: Colleyville's generator tab follows its
    base items with a two-row 'Deduct Alternate Bid #1' table whose title is
    printed outside the rules, and read under the base header the deduct went
    into the base bid."""
    if not (not r and (a is None or inherited) and inf_prefix is not None
            and page - inf_page <= 1
            and max((len(row) for row in grid), default=0) == len(inf_prefix[-1])
            and sum(1 for row in grid[1:] if any(row)) < 4):
        return False
    first = next((row for row in grid if any(row)), [])
    return sum(1 for x, y in zip(first, inf_prefix[0])
               if x and y and txt(x).lower() == txt(y).lower()) >= 2


def lend_names(last_names, page, names_page):
    """The bidder names a table on `page` may inherit (see read_pdf): only
    within a page of the table that vouched for them, however many there are
    (rows_from_grid still requires the list's length to match the table's
    pairs).

    A list of two or more used to be lent at any distance, on the argument that
    an equal column count is evidence of its own.  It is not, in a council
    packet: Grand Prairie's Kirby Creek packet lent the three bidders of its
    page-84 tab (whose own rows never parsed) across 14 pages to a contractor's
    labour/equipment/material cost sheet on page 98, and its Pollock Place /
    Trinity Blvd packet lent page 66's three bidders to pages 80-81, another
    letting with three columns of its own (75 rows under the wrong firms).  A
    multi-page tab keeps its names, because every page that yields rows
    vouches for them again (names_pg in read_pdf)."""
    if last_names and page - names_page <= 1:
        return last_names
    return None


# ---- one tab drawn as SEPARATE boxes: the items, then one box per bidder ---
# Halff's tabs (Seagoville PW2501, East Malloy Bridge Road sewer relocation)
# draw the item list (ITEM NO. | DESCRIPTION | UNIT | PLAN QTY. | BID QTY.) as
# one ruled box and every bidder as a box of its own to the right of it (the
# firm over 'UNIT PRICE | BID ESTIMATE'), with gaps between the boxes.
# pdfplumber returns one table per box: the item table has no price caption
# and the bidder tables have no items, so neither was read and the letting --
# eight bidders, 18 items -- produced no row at all.  The boxes are one table
# split by its gutters, and the rows prove it: where a page has exactly one
# box with an item header and no price caption, and to its right one or more
# boxes that carry a price-pair caption row and no item header, whose spans
# overlap the item box's, and whose every row lines up with a row of the
# item box or of each other (half the shorter row's height in common), the
# boxes are put back side by side, row by row, into one table.  A row only one
# box has (the names above the item header) is kept with empty cells for the
# others.  Anything less regular -- two rows of one box on one line, a bidder
# box overlapping another -- is left as pdfplumber read it.
class _StitchedTable(object):
    """What read_pdf asks of a pdfplumber Table for a stitched one: its bbox.
    (No columns: names_above_table reads ruled columns, which a stitched
    table does not have.)"""
    columns = None

    def __init__(self, bbox):
        self.bbox = bbox


def _box_role(rows):
    """'items' for a box headed ITEM/DESCRIPTION/QTY with no price caption,
    'money' for one with a price-pair caption row and no description caption,
    '' for anything else."""
    head = [[txt(c) for c in row] for row in rows[:6]]
    if any(detect_price_pairs(row) for row in head):
        if any(DESC_HDR_STRONG.search(c) for row in head for c in row if c):
            return ""
        return "money" if max((len(r) for r in rows), default=0) <= 4 else ""
    for row in head:
        m = detect_meta_cols(row, 0)
        if m["desc"] is not None and (m["qty"] is not None or m["unit"] is not None):
            return "items"
    return ""


def stitch_side_tables(page, tables, stats=None):
    """(tables, table objects) with the boxes of one split tab joined, or
    None when the page holds no such tab (see above)."""
    if len(tables) < 2:
        return None
    roles = [_box_role(t or []) for t in tables]
    items = [i for i, r in enumerate(roles) if r == "items"]
    money = [i for i, r in enumerate(roles) if r == "money"]
    if len(items) != 1 or not money:
        return None
    objs = page.find_tables()
    if len(objs) != len(tables):
        return None
    it = objs[items[0]]
    ix0, itop, ix1, ibot = it.bbox
    side = []
    for i in money:
        x0, top, x1, bot = objs[i].bbox
        if min(bot, ibot) - max(top, itop) < 0.5 * (ibot - itop):
            continue                            # another table on the page
        if x0 < ix1 - 2:
            return None                         # a bidder box over the items: no split tab
        side.append(i)
    side.sort(key=lambda i: objs[i].bbox[0])
    if not side or any(objs[a].bbox[2] > objs[b].bbox[0] + 2 for a, b in zip(side, side[1:])):
        return None
    parts = [items[0]] + side
    bands = []                                  # [top, bottom, {part: row index}]
    for p in parts:
        rows = objs[p].rows
        if len(rows) != len(tables[p]):
            return None
        for k, row in enumerate(rows):
            top, bot = row.bbox[1], row.bbox[3]
            best, best_ov = None, 0.0
            for b in bands:
                ov = min(bot, b[1]) - max(top, b[0])
                if ov > best_ov:
                    best, best_ov = b, ov
            if best is not None and best_ov >= 0.5 * min(bot - top, best[1] - best[0]):
                if p in best[2]:
                    return None                 # two rows of one box on one line
                best[2][p] = k
            else:
                bands.append([top, bot, {p: k}])
    bands.sort(key=lambda b: b[0])
    width = {p: max((len(r) for r in tables[p]), default=0) for p in parts}
    grid = []
    for _top, _bot, got in bands:
        row = []
        for p in parts:
            cells = list(tables[p][got[p]]) if p in got else []
            row.extend((cells + [None] * width[p])[:width[p]])
        grid.append(row)
    box = (min(objs[p].bbox[0] for p in parts), min(objs[p].bbox[1] for p in parts),
           max(objs[p].bbox[2] for p in parts), max(objs[p].bbox[3] for p in parts))
    out_t, out_o = [], []
    for i, t in enumerate(tables):
        if i == items[0]:
            out_t.append(grid)
            out_o.append(_StitchedTable(box))
        elif i not in side:
            out_t.append(t)
            out_o.append(objs[i])
    if stats is not None:
        stats["side_tables_stitched"] = stats.get("side_tables_stitched", 0) + len(side)
    return out_t, out_o


def read_pdf(path, stats):
    """PDFs split one bid tab into several tables; the continuation tables
    (the additive-alternate blocks) carry no header of their own. Those inherit
    the previous table's bidder-name + header rows, otherwise their items -- and
    therefore the alternates -- would be silently lost."""
    recs, audit, strings = [], [], []
    base = os.path.basename(path)
    _RANK_SERIES.pop(base, None)          # (round 11) a file's rank series starts afresh
    prefix, last_names = None, None
    # The page that last vouched for last_names: a table that read its own
    # header, or one that yielded rows.  A SINGLE name is lent only to the same
    # page or the next one.  One column is no evidence that a table continues
    # another: Grand Prairie's Briar Hill packet carried 'Macia Specialty
    # Contracting' from its page-132 bid tab through 30 empty borrowed headers
    # to a page-170 materials-testing pay estimate and filed its 51 lab-test
    # prices under that bidder.  A list of two or more names must still match
    # the table's pair count (rows_from_grid), which is evidence of its own.
    names_pg = -9
    prefix_n, prefix_pg = 0, -9       # pairs of the lendable header, page that vouched for it
    fz = _open_fitz(path)             # to read only the text the page shows
    inf_prefix, inf_pg = None, -9     # the last INFERRED header and its page (see below)
    page_dates = {}                   # page number -> the opening date that page prints
    _PAGE_DATES[path] = page_dates
    with pdfplumber.open(path) as pdf:
        for pi, page in enumerate(pdf.pages):
            page = visible_text_page(page, fz[pi] if fz is not None and pi < len(fz) else None,
                                     stats)
            page_lines = (page.extract_text() or "").split("\n")
            strings.extend(page_lines)
            pdt = page_opening_date(page_lines)
            if pdt:
                page_dates[pi + 1] = pdt
            # page.find_tables(): what extract_tables() extracts, kept so a
            # table's rules can be read too (rows_below_table, names_above_table)
            ruled = page.find_tables()
            tset = pdfplumber.table.TableSettings.resolve(None).text_settings or {}
            tables = [t.extract(**tset) for t in ruled]
            stitched = stitch_side_tables(page, tables, stats)
            if stitched is not None:
                tables, ruled = stitched
            for ti, table in enumerate(tables):
                grid = [[txt(c) for c in row] for row in
                        spread_stacked_cells(split_packed_rows(table, stats), stats)]
                below = rows_below_table(page, ruled, ti)
                if below:
                    grid += below
                    stats["rows_below_table"] = stats.get("rows_below_table", 0) + len(below)
                sheet = "p%dt%d" % (pi + 1, ti)
                snap = {k: v for k, v in stats.items() if isinstance(v, int)}

                def parse(names, sec="BASE BID"):
                    r, a = rows_from_grid(grid, base, sheet, stats, fallback_names=names,
                                          section0=sec)
                    # A table the old code could not read at all borrowed the
                    # previous header; one that inference now reads WITHOUT a
                    # single name borrows it too, as before.  Farmers Branch
                    # R2025-011 page 2 (4 money pairs, 2 names lent) was read by
                    # inference, named nobody and lost the 44 rows its borrowed
                    # header had always named.  Here only a header of two or more
                    # pairs, or one vouched for within a page, is lent (lend_names).
                    if may_borrow_header(r, a, len(prefix[-1]) if prefix else 0, prefix_n, pi,
                                         prefix_pg, max((len(row) for row in grid), default=0)):
                        r2, a2 = rows_from_grid(prefix + grid, base, sheet + "+inherited_hdr",
                                                stats, fallback_names=names, section0=sec)
                        # An inherited header must FIT the table it is lent to.
                        # North Richland Hills 6473 splits the right-hand money
                        # cells of its lower rows into an 8-column table; read
                        # under the 21-column header above it, quantities and
                        # prices fell in the wrong columns and two bidders
                        # "bid" $229M and $289M.  When most checkable rows fail
                        # quantity x price == extension, the loan is refused.
                        if a2 and not inherited_parse_fits(r2):
                            stats["inherited_header_refused"] = \
                                stats.get("inherited_header_refused", 0) + 1
                            r2, a2 = [], None
                        if a is None or (a2 and any(a2["bidders"])):
                            if a2:
                                stats["tables_with_inherited_header"] = \
                                    stats.get("tables_with_inherited_header", 0) + 1
                            return r2, a2, True
                    return r, a, False

                lend = lend_names(last_names, pi, names_pg)
                r, a, inherited = parse(lend)
                # A continuation too short to infer its own columns (fewer than
                # four rows: infer_headerless_layout) and with no header to
                # borrow, because the tables above it were read by INFERENCE,
                # whose headers header_prefix does not lend.  Grand Prairie's
                # Fish Creek tab (Bid 25087) captions every column 'UNIT PRICE
                # (NUMBER ONLY)', so each table is inferred; page 1 ends in a
                # two-row table -- the Section 2 caption row and item 37, 8"
                # PVC wastewater pipe, $48,000-$170,148 per bidder -- which read
                # nothing, and every bidder's total came out one item short.
                # Such a table is read under the inferred header of the table
                # above it when it repeats that table's caption row
                # (borrows_inferred_header), with an alternate title printed
                # over it honoured, and kept only when the reading fits
                # (inherited_parse_fits).
                if borrows_inferred_header(r, a, inherited, grid, inf_prefix, inf_pg, pi):
                    if ruled is None:
                        ruled = page.find_tables()
                    tobj = ruled[ti] if ti < len(ruled) else None
                    r3, a3 = rows_from_grid(
                        inf_prefix + grid, base, sheet + "+inherited_hdr", stats,
                        fallback_names=lend,
                        section0=(alternate_title_above(page, tobj) if tobj is not None
                                  else "") or "BASE BID")
                    if r3 and a3 and inherited_parse_fits(r3):
                        r, a, inherited, inf_pg = r3, a3, True, pi
                        stats["inferred_header_borrowed"] = \
                            stats.get("inferred_header_borrowed", 0) + 1
                # The ruled area left something to the text above it: pairs it
                # left unnamed (names_above_table), or a header it never had
                # (an inferred one), whose page title may say the table is an
                # alternate (alternate_title_above).  The table is then read
                # again with what was found, from the counters as they stood,
                # so nothing counts twice.
                need_names = bool(a and r and not all(a["bidders"]))
                inferred = bool(a and r and "+inferred_cols" in (r[0].get("src_sheet") or ""))
                if need_names or inferred:
                    if ruled is None:
                        ruled = page.find_tables()
                    tobj = ruled[ti] if ti < len(ruled) else None
                    above = (names_above_table(page, tobj, a["pairs"])
                             if (need_names and tobj is not None) else None)
                    fill = ([b or n for b, n in zip(a["bidders"], above)]
                            if above and any(n and not b for n, b in zip(above, a["bidders"]))
                            else None)
                    sec = (alternate_title_above(page, tobj)
                           if (tobj is not None and (fill or inferred)) else "")
                    if fill or sec:
                        for k, v in list(stats.items()):
                            if isinstance(v, int):
                                stats[k] = snap.get(k, 0)
                        r, a, inherited = parse(fill or lend, sec or "BASE BID")
                        if fill:
                            stats["bidder_names_above_table"] = \
                                stats.get("bidder_names_above_table", 0) + 1
                        if sec:
                            stats["alternate_title_above_table"] = \
                                stats.get("alternate_title_above_table", 0) + 1
                lent = header_prefix(grid, a, inherited)
                if lent is not None:
                    prefix, prefix_n, prefix_pg = lent, len(a["pairs"]), pi
                elif inherited and r:
                    prefix_pg = pi
                if a and r and a.get("inferred_prefix"):
                    inf_prefix, inf_pg = a["inferred_prefix"], pi
                if a and any(a["bidders"]):
                    last_names = list(a["bidders"])
                    if r or not inherited:
                        names_pg = pi
                recs.extend(r)
                if a:
                    a.update({"src_file": base, "src_sheet": sheet, "n_rows": len(r)})
                    audit.append(a)
    if fz is not None:
        fz.close()
    return recs, audit, strings


# ---- a description that is only a code (round 7, .28) -----------------------
# Some tabs reach the parser with no word in the description cell:
#   - the item number again ("P01", "A-4", "A2-1"): ONE caption cell 'ITEM NO.
#     ITEM DESCRIPTION' printed over two columns bound the item AND the
#     description to the first (Frisco 2603-054, Trophy Club Bobcat Blvd,
#     Highland Park Hackberry Creek, Kaufman Crestview) -- see
#     _split_merged_item_caption in the table reader;
#   - the words in the item cell and a spec reference, a quantity or nothing
#     in the description cell ("MOBILIZATION | 17113", Frisco 2203-037;
#     "1. Mobilization | ''", Mansfield MAN25008; "B-1 Reinforced Concrete Pipe
#     (Class III) | (18")", Mansfield 21-4441);
#   - the tail of a wrapped cell whose first line the PDF never printed:
#     "P2)" of '8" REINFORCED CONCRETE PAVEMENT W/ INTERGRAL CURB & GUTTER (CL
#     P1 OR P2)' (Kimley-Horn tabs, Highland Park Beverly Dr and Potomac /
#     Auburndale 2025), filed `other` and priced from other|SY at about $22
#     against $90-107.
# recover_code_only_descriptions restores the words where the page has them
# (the item cell; the same bidder's same item -- item number, unit, quantity
# -- printed in full elsewhere in the file, whose description ENDS with the
# fragment).  Nothing is guessed: a line still without a word keeps its money
# and unit_raw but loses its unit (unit_note 'desc_code_only', build_line_items), so no
# unit-price cell trains on it and the estimator, which refuses a line with no
# unit, treats it as unknown instead of pricing it from a catch-all cell.
_ITEM_CODE_RE = re.compile(r"^[#(\[]*[A-Za-z]{0,5}[-.]?\d{1,6}[A-Za-z]?(?:[-.]\d{1,6}[A-Za-z]?)*[.):\]]*$")
_DESC_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_DESC_STOPWORDS = {"alt", "alts", "add", "item", "items", "bid", "ref", "spec", "specs", "sect",
                   "section", "page", "see"}


def desc_is_code_only(desc):
    """True when a description holds no word: blank, an item number or code
    ("P01", "A2-1", "[02513]", "321723"), a size ('9" X 42"') or a wrapped
    tail ("P2)").  'alt', 'item', 'bid', 'spec' and the like are no words."""
    s = txt(desc)
    if not s:
        return True
    for w in _DESC_WORD_RE.findall(s):
        if w.lower() not in _DESC_STOPWORDS:
            return False
    return True
