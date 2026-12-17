"""
The class of a pay item (item_family), its size and its material, read from its normalised description.

Only the data work uses them: build_line_items.py fills them in for every line, its unit repairs ask for the class, and
build_master.py tells a construction letting from the rest by it. No price and nothing on the page depends on a class.
"""
import functools
import re


# .24c: what pavement milling is NOT -- "mill and overlay" / "mill & inlay"
# build an overlay; milled rumble strips are their own item; "Mill Creek" is a
# street.  Used inside the pavement_milling rule below, at the match position.
_MILL_NOT = (r"(?!.*\brumble\b)"
             r"(?!.*\bmill\w*\b.{0,40}(?:\band\b|\bwith\b|\bw/)\s?.{0,20}\b(?:overlay|inlay|repave|resurfac\w*|hmac|hot\s+mix)\b)"
             r"(?!.*\bmill\w*[\s/]+(?:overlay|inlay|pave|repave|replace|resurfac\w*)\b)")
_MILL_STREET = (r"(?!\s+(?:creek|st|street|rd|road|pond|run|lane|ln|dr|drive|branch|valley|ave|avenue|"
                r"park|ridge|trail|race|dam|crossing|place|pl)\b)")
# What a cleaning / desilting line cleans (round 6): a drainage conveyance or
# structure.  Used by the cleaning_desilting rule in FAMILY_RULES.
_CLEAN_NOUN = (r"(?:culverts?|culv|pipes?|piping|box(?:es)?|rcbc?s?|channels?|ditch\w*|inlets?|outfalls?|"
               r"flumes?|drains?|drainage|storm|sewers?|mains?|lines?|conduits?|swales?|ponds?|basins?|"
               r"detention|retention|creeks?|streams?|structures?|manholes?|junction|catch\s+basins?|"
               r"tanks?|wet\s?wells?|siphons?|crossings?)\b")

# (round 12, .33) A TRAIL / SIDEWALK named beside earthwork or planting words, with no surfacing material
# named, is WHERE the work is, not what it is.  The sidewalk rule matched "trail" and "sidewalk" anywhere
# and sits ahead of grading / excavation / embankment_fill / seeding_sod, so Keller's "Excavation (Trail)"
# (400 CY), Mesquite's "Unclassified Excavation (Trail)", Irving's "Unclassified Trail Excavation",
# Lewisville's "Trail Grading (Excavation and finish grading)", Farmers Branch's "Excavate clean soil for 12
# foot trail" and Frisco's "TRAIL EARTHWORK" were sidewalk -- the sidewalk|CY cell mixed earthwork with
# concrete sidewalk per CY -- and McKinney's
# "SIDEWALK CONSTRUCTION AND REPAIR: Bermuda grass - price to include 4 inch Topsoil" (16,625 SF) and Frisco's
# "Planting Bed Prep 2" Compost (Non Trail Areas)" were sidewalk too.  The sidewalk rule now yields when the
# text names earthwork or planting and no surfacing material: "Excavate soil and install new Class A concrete
# sidewalk" and "4" sidewalk including excavation" are still sidewalks (concrete is named; the head decides).
_PEDWAY_EARTH = (r"\b(?:excavat\w*|excav|embankment\w*|embank|borrow|earth\s?works?|(?:re)?grading|"
                 r"(?:fine|finish(?:ed)?|final|rough)\s+grade|fill|backfill\w*)\b")
_PEDWAY_PLANT = (r"\b(?:sod\w*|seed\w*|hydr[ao]\s?-?\s?mulch\w*|mulch\w*|turf\w*|grass\w*|top\s?soil|compost\w*|"
                 r"(?:bed|soil)\s+prep\w*|fertiliz\w*|irrigat\w*|planting)\b")
# (the material stems are read inside glued words too: "...Class A concretesidewalkmatchexisting...")
_PEDWAY_SURFACE = (r"(?:(?:concret|asphalt|hmac|pavement|paving|paver|reinforc|brick)|"
                   r"\b(?:conc|pav\w*|psi|flex\w*|base|gravel|granite|crushed|aggregate|boardwalks?|decks?|steps|"
                   r"ramps?)\b)")
_PEDWAY_YIELD = r"^(?!(?=.*" + _PEDWAY_EARTH + r"|.*" + _PEDWAY_PLANT + r")(?!.*" + _PEDWAY_SURFACE + r"))"
# (round 12, .33) What an ABANDONMENT plugs, caps, grouts or fills: a pipe, sewer, water line, service or
# utility structure, with the tabs' abbreviations ("Ex. 12" W.L.", "Ex 6" S.S.", "SAN SEWER").
_UTIL_NOUN = (r"(?:pipes?|piping|lines?|mains?|sewers?|water|wastewater|ww|ss|s\s+s|wl|w\s+l|san|sanitary|storm|"
              r"drains?|force\s+mains?|services?|laterals?|rcp|cmp|dip|pvc|hdpe|vcp|culverts?|manholes?|inlets?|"
              r"junction\s+box(?:es)?|structures?|\d+(?:\.\d+)?\s*in)")

FAMILY_RULES = [
    # ---- order matters -------------------------------------------------
    # Removal items must be classified BEFORE the thing being removed, or
    # "sawing, removal and disposal of existing concrete sidewalk" lands in
    # `sidewalk` (construction) instead of demolition. Likewise "curb inlet"
    # must reach `inlet_structure` before `curb_gutter` claims the word curb.
    # `move in` needs its word boundaries: unanchored it matched inside
    # "reMOVE INlet" and "remove including", and because this is the FIRST
    # rule, 17 descriptions (166 city rows, "REMOVE INLET" alone 77) were
    # filed as mobilization (round 3b).
    # Misspelt (round 5, reports/diag_worst_municipal_2026-11-20.md): seven
    # Frisco tabs print "MOBILIZAITON (INCLUDING PAYMENT AND PERFORMANCE
    # BONDS)", which missed this rule and was filed bonds_insurance by its
    # `bonds`.  mobili?[sz] keeps "mobilization", "demobilization" and
    # "mobilisation" and adds "mobilizaiton" / "mobilzation"; "mobile" and
    # "mobility" do not match (no s/z after "mobil(i)").
    # (round 7, .28) TxDOT's item 500 IS mobilization: "TxDOT item 500" or
    # its bid code 500-6001 ("500-6001 6001 EQUIPMENT ETC)", statewide) without
    # the word were `other`; so was "Mobiliization (MAX 5% OF BID TOTAL)"
    # (7 city rows), a doubled i.  Roanoke Bowie St's "MOBILIZATION
    # MOBILIZATION (TXDOT ITEM 500)" was already mobilization -- its $1.04M
    # was the price level of a small job's lump sum, not the family.  A bare
    # "item 500" (no TxDOT, no word) is some other numbering and stays.
    ("mobilization",        r"mobili{0,2}[sz]\w*|\bmoblization\b|\b(?:de)?mob\b|\bmove[- ]in\b|"
                            r"\btx\s?dot\s+(?:std\s+|standard\s+|spec\w*\s+)?item\s+(?:no\s+)?500\b|"
                            r"\b500\s6\d{3}\b"),
    # A masonry or paver BOND PATTERN is not a surety bond: "PAVER FIELDS
    # (RUNNING BOND)" (Frisco Main Street, 31,454 SF) and "Pavestone Concrete
    # Paver, Running Bond Pattern" were bonds_insurance, unpriced (round 5).
    ("bonds_insurance",     r"(?<!running )(?<!stack )(?<!basket )(?<!herringbone )(?<!flemish )"
                            r"(?<!english )\bbonds?\b(?!\s+(?:pattern|beam|breaker|course)s?\b)|"
                            r"insurance|general provisions"),
    # Owner-set money (estimate_low_bid.allowance_like reads this family).
    # Misspellings (round 5): Farmers Branch prints "UNFORSEEN ITEMS, AS
    # APPROVED BY THE CITY ENGINEER" (other) and Richardson "Contignency"
    # (other), so neither was recognised as an owner-set amount; "allowances"
    # is the plural the old \ballowance\b missed.
    ("contingency",         r"unfore?seen|\bconti(?:n?g|gn)\w{0,3}n[cs][iy]\w*|contingenc|"
                            r"additional quantit|\ballowances?\b"),
    # TxDOT writes highway work in its own abbreviations, which none of the
    # municipal phrasings reach: TMA, REFL PAV MRK, SEDMT CONT, PREPARING ROW.
    # Without these, two thirds of 160k TxDOT rows land in `other`.
    ("traffic_control",     r"traffic control|barricad|\btma\b|changeable message|"
                            r"traffic handling|arrow panel|arrow board|\bflagger|"
                            r"portable message|\bpcms\b"),
    # NOT "work zone": "WORK ZONE PAVEMENT MARKINGS" is a per-LF striping item,
    # and because traffic_control is matched first that token would pull $0.50/LF
    # stripes into the same family as $5,000/MO barricades.
    # "RE PM" is how the TxDOT archive abbreviates REFLECTORIZED PAVEMENT
    # MARKING: 11,267 archive rows at a $0.55 median were sitting in `other`
    # because the rules only knew "refl pav" and "pav mrk".
    ("pavement_marking",    r"refl\s*pav|pav\s*mrk|\bre pm\b|\bmrkr?s?\b|marking|"
                            r"striping|(?<!push )button|\brpms?\b|"   # (round 8) not push buttons; RPM
                            # (round 9) "Curb Address Painting" (LS, bids $600) / "PAINT HOUSE NUMBER ON
                            # CURB" (EA, $100) were `painting` at $157k / $31k -- tank and bridge coating
                            r"\bcurb\s+address\w*|\b(?:house|address)\s+(?:numbers?|numerals?)\b(?=.{0,30}\bcurbs?\b)|"
                            r"^(?:\S+\s+){0,2}?(?:house|address)\s+numbers?\s+replac\w*|"
                            r"thermoplastic|\bprefab pav mrk\b|raised pav|"
                            r"pavement sealer|\bsealer\b"),
    # (round 20, .34) Markings named by the LINE they paint, not by "marking" / "striping": "24" White Stop Bar"
    # (bids $18/LF) was `other`, priced from the `other` 19-25 in LF cell at $310/LF; "9999-0105 6" Double Yellow" at
    # $25/LF (bids $3); "4" Refl Raised Marker Ty II-C-R" at $67/EA (bids $9.50); "24" wide x 6' White Thermo
    # Intersection Crosswalk" at $6,032/EA (bids $264).  A crosswalk counts only beside a marking word (colour,
    # thermo, paint, stripe, bar, line, high-visibility, ladder / continental / zebra): a crosswalk ramp, signal,
    # light or stamped-concrete crosswalk is no marking.  White / yellow need a line word (solid, broken, dashed,
    # dotted, skip, stop / lane / edge / centre line) within 40 characters.
    ("pavement_marking",    r"\bstop\s*-?\s*bars?\b|"
                            r"\b(?:white|yellow|wht|ylw)\b.{0,40}\b(?:solid|broken|dashed|dotted|skip|"
                            r"stop\s+lines?|lane\s+lines?|edge\s+lines?|cent(?:er|re)\s?lines?)\b|"
                            r"\b(?:solid|broken|dashed|dotted|skip|double)\s+(?:\w+\s+){0,2}?(?:white|yellow|lines?|stripes?)\b|"
                            r"\bdouble\s+yellow\b|"
                            r"\braised\s+(?:pavement\s+|reflective\s+|refl\s+)?markers?\b|\brefl\w*\s+(?:raised\s+)?markers?\b|"
                            r"\bcrosswalks?\b(?=.*\b(?:white|yellow|thermo\w*|paint\w*|stripe\w*|bars?|lines?|"
                            r"high\s+visibility|ladder|continental|zebra)\b)|"
                            r"\b(?:white|yellow|thermo\w*|high\s+visibility|ladder|continental|zebra)\b.{0,40}\bcrosswalks?\b"),
    ("signing",             r"^(?!.*\bpush\s?-?\s?buttons?\b).*?(?:"   # (round 8) not APS push buttons with their signs
                            r"\bsn sup\b|roadside sign|sign support|aluminum sign|sign blank|"
                            r"\bsigns?\b.{0,20}\b(install|furnish|relocat|replac)|"
                            # verb first, "install traffic sign" (round 3b): the
                            # pattern above only knew "sign ... install"
                            r"\b(?:install\w*|furnish\w*|replac\w*|erect\w*)\b.{0,30}(?<!project )\bsigns?\b|"
                            r"\bin sm rd sn\b|\bd-?20\b|\bsigns?\b\s*\(|\bsigns?\s*ty\b)"),
    # (round 20, .34) A sign named by its MUTCD code or its panel size and no install verb: "Yield Sign R1-2 36"x36""
    # (bids $740) and "Keep Right R4-7 30"x30"" were `other`, priced from the `other` 25-37 in EA cell at $9,391 (a
    # 30" pipe's price); "Traffic Sign" (bids $2,961) at $285.  Not a signal, a project / monument / kiosk sign,
    # signage, a push-button sign, a removal, reset, relocation or covering (their own families or rules), nor an
    # illuminated, LED, solar, flashing or message sign (electrical work, several times a sign panel's price).
    ("signing",             r"^(?!.*\b(?:signals?|project|monument|kiosk|signage|push\s?-?\s?buttons?|remov\w*|"
                            r"relocat\w*|reset\w*|salvag\w*|demolish\w*|cover\w*|bag\w*|illum\w*|lighted|lit|led|"
                            r"solar|flash\w*|electronic|dynamic|blank\s?-?\s?out|message|ilsn)\b)(?:"
                            r".*\b(?:r|w|cw|s|d|m|om)\d{1,2}\s+\d{1,2}[a-z]{0,2}\b(?=.*\b(?:signs?|\d+\s*in\s*x\s*\d+\s*in)\b)|"
                            r".*\bsigns?\b.{0,40}\b\d+\s*in\s*x\s*\d+\s*in\b|.*\b\d+\s*in\s*x\s*\d+\s*in\b.{0,40}\bsigns?\b|"
                            r".*\b(?:yield|stop|street\s+name|traffic|regulatory|warning|guide|speed\s+limit|"
                            r"no\s+parking|one\s+way|do\s+not\s+enter)\s+signs?\b)"),
    # A mow strip is the narrow concrete/riprap edging beside a guardrail, sign
    # or structure so a mower can pass.  It is NOT channel work, whatever it is
    # made of, and it is numerous: 2,381 archive rows at $550/CY.
    #
    # It must be caught BEFORE mowing_vegetation (whose \bmow\b swallows it) and
    # before the riprap rules.  Left alone it damages two families at once -- it
    # would inflate a channel-repair riprap median, and sitting in
    # mowing_vegetation it puts $550/CY concrete into a family otherwise priced
    # per acre of mowing.  It was landing in mowing_vegetation only by accident
    # of rule order, which is fragile: reorder the families and 2,381 rows of
    # edging flood into the channel basket.
    #
    # REMOVING a mow strip is demolition, and it has to be caught here, ahead
    # of conc_mow_strip: the removal rules all sit further down, so
    # conc_mow_strip intercepted "removing concrete mow strip" (TxDOT 104) and
    # "remove concrete mowstrip" before any of them could look.  Measured on
    # all 706,841 panel rows: 507 removal rows (460 reaching price_reference)
    # were filed as conc_mow_strip, and they WERE its LF and SY references --
    # conc_mow_strip|LF, usable=yes at $10.50/LF over 63 projects, is a
    # removal price ($10.00 and $10.97 at the two removals' medians) against
    # $23.50-165/LF for the 16 gated rows that build one; |SY's $18.20 is the
    # same ($20.00 removal against $350 placed).  Both multi-band DFW items
    # of conc_mow_strip|LF were removals too, so its "one item short of a
    # quantity shape" was a shape of demolition.  They go to demo_other, the
    # generic removal family (the ^remov rule's own target) -- including the
    # 14 city rows that also name a screening wall or sidewalk, which a
    # removal family prices far better than a placement one.  Exactly those
    # 507 rows move (by source of the 460 gated: txdot 185, txdot_archive
    # 264, city_bidtab 11; 0 statewide); no other row in the corpus changes
    # family.
    ("demo_other",          r"\b(remov\w*|dispos\w*|demolish\w*)\b.{0,60}mow ?strip|"
                            r"mow ?strip.{0,30}\b(remov\w*|dispos\w*|demolish\w*)\b"),
    ("conc_mow_strip",      r"mow ?strip|mow\s+strip"),
    ("mowing_vegetation",   r"\bmowing\b|\bmow\b|litter removal|sweeping|vegetation management|"
                            r"\bherbicide\b|\btrimming\b"),
    # Four trades that were landing in `other` wholesale.  All are highway work
    # rather than the client's channel repair, but leaving ~22,000 rows
    # unclassified made `other` useless as a measure of real classifier failure
    # -- and these are exactly the families that dilute a pooled price index.
    # Counts and medians are from the archive, which is what identified them:
    #   crash cush  4,117 rows  $2,500      drill shaft  6,237 rows  $300
    #   port ctb    6,990 rows  $17.00      veh sig      4,450 rows  $315
    # Painting an existing element is a coating trade, not the element:
    # "Repaint Pedestrian Rail" (Frisco Bayberry, 864 LF at about $10) was
    # fence and priced at $243/LF; "Repaint piping and fittings in Lift
    # Station No. 7 valve vault" was valve_hydrant (round 5).  (Re)paint must
    # be one of the first three words; salvage / reset / removal stay with
    # their rules, and striping / marking is pavement_marking, matched above.
    ("painting",            r"^(?!.*\b(?:salvag\w*|reset\w*|relocat\w*|re\s?install\w*|remov\w*|"
                            r"construct\w*|install\w*|furnish\w*|replac\w*|new|"
                            r"strip\w*|marking\w*|traffic|legend\w*|arrows?)\b)"
                            r"(?:\S+\s+){0,2}?(?:re\s?)?paint(?:ing|ed)?\b"),
    ("crash_cushion",       r"crash cush|attenuat"),
    ("traffic_signal",      r"veh sig|signal head|\bped sig\b|signal cable|"
                            r"traffic signal|detector loop|\bvivds\b|"
                            # (round 9) rectangular rapid flashing beacons ("Single Sided RRFB Assembly
                            # and Foundation", bids $10,000) were `other` at $250
                            r"^(?!.*\b(?:remov\w*|relocat\w*|salvag\w*|demolish\w*|reset\w*)\b).*"
                            r"(?:\brrfbs?\b|\brectangular\s+rapid\s+flash\w*)"),
    # (round 8, .29) TxDOT writes signal work in abbreviations no rule knew: "INS TRF SIG PL AM (S) 1
    # ARM (48) LUM" (signal pole assemblies, $10k-38k), "INSTALL HWY TRF SIG (ISOLATED)" ($36k), "TEMP
    # TRAF SIGNALS", "PED POLE ASSEMBLY", "BBU SYSTEM", "RVDS", "INSTALL RDSD FLSH BCN ASSM" -- about
    # 18,000 TxDOT rows sat in `other`, where they set the other|EA cells a municipal bench, bollard
    # or planter is priced from.  Pedestrian push buttons (1,500 rows) were pavement_marking by
    # their word "button", and signal backplates (~2,000 rows) `other`.  A drilled shaft or pole
    # foundation stays where it was, signal cable stays with the cables, and a removal, relocation or
    # salvage goes to its own rule.
    ("traffic_signal",      r"^(?!.*\b(?:drill\w*|dril\w*|fnd|foundations?|cbl|cables?|condr|conductors?)\b)"
                            r"(?!.*\b(?:remov\w*|relocat\w*|salvag\w*|demolish\w*|reset\w*)\b)"
                            r"(?:.*\b(?:ins(?:t|tl|tall)?|install\w*)\s+(?:hwy\s+|hy\s+)?tra?f\s+sig\w*|"
                            r".*\btra?f\s+sig\w*\s+(?:pl|poles?|assm\w*|assembl\w*|isolated|dpt|cnt|cab\w*)\b|"
                            r".*\btemp\w*\s+traf\w*\s+signals?\b|.*\bped\w*\s+(?:pole\s+assembl\w*|detect\w*\s+"
                            r"(?:push|controller))|.*\bpush\s?-?\s?buttons?\b|.*\bback\s?-?\s?plates?\b|"
                            r".*\bbbu\s+system|.*\brvds\b|.*\b(?:radar|video|rpd)\s+(?:\w+\s+){0,2}?detect\w*|"
                            r".*\bfl(?:a)?sh(?:ing)?\s+(?:bcn|beacon)s?\b)"),
    # (round 20, .34) Beacons and signal hardware the two rules above miss.  "Furnish & Install Solar Powered
    # Crosswalk Lights" (Aubrey 2024, 27 EA, bids $6,850 each), "Install Solar Powered Beacon Assembly", "Roadside
    # Flashing Beacon Assembly (Solar) and Foundation" (its foundation word kept the rule above off), "Crosswalk
    # Warning Flasher", "School Zone Flasher", "Flasher Cabinet", "Pedestrian Hybrid Beacons" were `other`, priced
    # from the `other` EA cells at $280-1,160; so were "3441-1615 Furnish/Install Type 45 Signal Pole" and
    # "Mast Arm 52'-60'".  A beacon needs a beacon word beside it (flashing, solar, RRFB, rapid, hybrid, school,
    # warning, assembly), so "Beacon Hill" or a "beacon entry monument" stays out; a signal pole or mast arm with a
    # drilled shaft or foundation word stays with the foundations, a sign on a mast arm with the signs, a luminaire mast
    # arm with the lighting; removal, relocation, reset and salvage keep their own rules.
    ("traffic_signal",      r"^(?!.*\b(?:remov\w*|relocat\w*|salvag\w*|demolish\w*|reset\w*|re\s?erect\w*|"
                            r"monuments?|lum\w*\s+(?:mast\s+)?arms?)\b)(?:"
                            r".*\b(?:flash\w*|flsh|solar|rrfbs?|rapid|hybrid|school|warning|hawk)\s+(?:\w+\s+){0,2}?beacons?\b|"
                            r".*\bbeacons?\s+(?:assembl\w*|assm\w*|system|solar|poles?)\b|"
                            r".*\bflashers?\b|"
                            r".*\bcrosswalks?\s+(?:warning\s+)?(?:lights?|lighting\s+system|beacons?|signals?|flashers?)\b|"
                            r"(?!.*\b(?:drill\w*|dril\w*|shafts?|fnd|foundations?|footings?|signs?)\b)"
                            r".*\b(?:signal\s+poles?|mast\s+arms?)\b)"),
    ("drill_shaft",         r"drill(ed)? shaft"),
    # (round 8, .29) "Concrete pier (Auger Cast Pile) & Cap", "Placement of Concrete Piers, including
    # drilling", "24-inch concrete pier foundation", "3000 PSI rein. concrete piers 24" dia" (VF) were
    # concrete_misc.  Not a pier cap, a precast / driven pile, a pile encasement, a wall or fence
    # built on piers, a repair or a removal.
    ("drill_shaft",         r"^(?!.*\b(?:remov\w*|demolish\w*|dispos\w*|abandon\w*|repair\w*|jacket\w*|walls?|"
                            r"fenc\w*|screen\w*|precast|prestress\w*|driven|encase\w*)\b)(?!.*\bpier\s+caps?\b)"
                            r".*(?:\bdrilled\s+piers?\b|\b(?:concrete|drilled|auger\w*\s+cast)\s+(?:piers?|piles?)\b|"
                            r"\bpier\s+foundations?\b|\bauger\w*\s*-?\s*cast\b)"),
    ("conc_barrier",        r"port(able)? ctb|\bctb\b|concrete traffic barrier|"
                            r"portable concrete barrier"),
    # (round 8, .29) "Low Profile Concrete Barrier Installation & Moving" (900 LF, bids $63/LF) was
    # concrete_misc at $273/LF.
    ("conc_barrier",        r"^(?!.*\b(?:remov\w*|demolish\w*|dispos\w*)\b)"
                            r".*(?:\blow\s+profile\s+(?:concrete\s+)?barriers?\b|\bconcrete\s+(?:traffic\s+)?barriers?\b(?!\s+free)|"
                            r"\b(?:precast|single\s+slope|safety\s+shape)\s+(?:concrete\s+)?barriers?\b)"),
    ("guardrail",           r"\bmbgf\b|guard\s*rail|guardrail|guard fence|metal beam guard|"
                            r"\bw.?beam\b|thrie.?beam|\bterminal anchor\b|anchor terminal|"
                            r"terminal section|rumble strip|"
                            r"\bcable barrier\b|concrete traffic barrier|\bcrash cushion\b"),
    ("shoring",             r"\bshoring\b|sheet pil|\bcofferdam\b|temporary support"),
    ("surveying",           r"\bsurvey|\bstaking\b|construction stakes?"),
    # TV inspection of a pipe is inspection, whatever pipe it names (round 5):
    # McKinney 26-0958 "STORM SEWER (TV) INSPECTION" (4,061 LF, $4.64/LF) was
    # storm_pipe and "WASTEWATER (TV) INSPECTION" other; "Pre- Construction
    # TV Inspection" other; "Video Inspection of Newly Installed Box Culverts
    # and Storm Drain Pipe" video_survey (a pre-construction site video).
    ("testing_inspection",  r"^(?!.*\b\d+\s*in\s+(?:\w+\s+){0,3}?(?:pvc|dip|hdpe|c900|c\s900|ductile|rcp|cpvc)\b"
                            r".*\b(?:testing|tested|cctv|television|tv)\b)"   # (round 8) not a pipe that includes its test
                            r".*?(?:\bvacuum test\b|\btesting\b|geotechnical|\binvestigation\b|"
                            r"\bcctv\b|televis|\bcoring\b|density test|"
                            r"\b(?:tv|cctv)\s+inspect\w*|\b(?:pre|post)\s?-?\s?tv\b|"
                            r"\binspect\w*\s+(?:by|with|via|using)\s+(?:cctv|tv|video|camera)\b|"
                            r"\bvideo\s+inspect\w*\b(?=.*\b(?:pipes?|sewers?|storm|culverts?|lines?|mains?|drains?)\b)|"
                            r"\bhydrostatic\s+test\w*)"),
    # CLEANING / DESILTING (round 6, .27; handoff/scratchpad/diag_ed/, 2026-11-20):
    # sediment, silt or debris taken OUT of a culvert, pipe, channel, inlet,
    # pond or other drainage structure is maintenance, priced per CY / LF / EA
    # / LS of what comes out -- it is neither the removal of the structure nor
    # the structure.  Mansfield Brinsap Channel (2026) "REMOVE SEDIMENT FROM BOX
    # CULVERT", 370 + 150 + 80 CY bid at $45-180/CY, was demo_utility (by
    # "remove ... culvert") and priced at $2,084/CY; TxDOT's "CLEAN EXISTING
    # CULVERTS" (961 rows) was `other`, "STORM SEWER CLEANING PIPE" and
    # "... CLEAN (BOX CULV)" storm_pipe ($10/LF in a pipe family), "CLEANING
    # DRAINAGE FLUMES" conc_beam and "CLEAR DEBRIS FROM AERIAL WASTEWATER LINE"
    # sanitary_pipe ($161k against $5k).  It needs a drainage noun (or desilt /
    # dredge), so roadside "DEBRIS REMOVAL (SPOT DEBRIS)" per mile stays where
    # it was.  Not: CCTV with cleaning (testing_inspection, above), erosion
    # control devices ("remove sediment control fence", inlet protection),
    # clearing and grubbing, painting, a cleanout, and a line that also
    # builds, resets, adjusts or repairs something.
    ("cleaning_desilting",  r"^(?!.*\b(?:install\w*|construct\w*|furnish\w*|replac\w*|reset\w*|adjust\w*|"
                            r"repair\w*|paint\w*|pnt|reseal\w*|seal\w*|cctv|televis\w*|video|inspect\w*|"
                            r"clearing|grubbing|grub|demolish\w*|demolition|survey\w*|fenc\w*|sweep\w*|main\s?lanes?|"
                            r"girders?|bents?|abutments?|bearings?|decks?|"
                            r"erosion|swppp|silt\s+fenc\w*|sediment\s+(?:control|barrier|log|fenc|trap)\w*|"
                            r"inlet\s+protect\w*|rock\s+filter)\b)"
                            r"(?:.*\b(?:de\s?-?\s?silt\w*|dredg\w*)\b|"
                            r".*\b(?:remov\w*|clean(?:ing|ed|s)?|clear(?:ing|ed|s)?|excavat\w*|haul\w*)\s+"
                            r"(?:and\s+dispos\w*\s+(?:of\s+)?)?(?:[\w/]+\s+){0,3}?"
                            r"(?:sediment\w*|silt\w*|debris|accumulat\w*|deposits?|drift)\b"
                            r"(?=.{0,60}\b" + _CLEAN_NOUN + r")|"
                            r".*\b" + _CLEAN_NOUN + r"\s+(?:[\w/]+\s+){0,2}?(?:clean(?:ing|ed|s)?\b(?!\s*outs?\b)|desilt\w*|"
                            r"(?:silt|sediment|debris)\w*(?:/\w+)?\s+(?:and\s+\w+\s+)?remov\w*)|"
                            r".*\bclean(?:ing|ed|s)?\s+(?:out\s+)?(?:and\s+de\s?-?\s?silt\w*\s+)?(?:of\s+)?(?:the\s+)?"
                            r"(?:[\w/]+\s+){0,5}?" + _CLEAN_NOUN + r"|"
                            # (round 11, .32) a drainage conveyance's CLEANOUT is its cleaning out, not a
                            # sewer cleanout fitting: "Roadside drainage ditch improvements and culvert
                            # cleanouts" (Josephine, 11,720 LF) was sewer_service by its "cleanout".  A
                            # pipe, line, drain or sewer cleanout stays the fitting (sewer_service).
                            r".*\b(?:culverts?|culv|ditch\w*|channels?|swales?|ponds?|basins?|creeks?|streams?|"
                            r"inlets?|flumes?|outfalls?|rcbc?s?|detention|retention)\s+clean\s?-?\s?outs?\b)"),
    # TRENCHLESS REPLACEMENT -- pipe bursting, pipe reaming / splitting,
    # sliplining -- is a method, not open-cut pipe (round 5).  Priced as open
    # cut, "6" to 8" bursting" came out at $34 against $130/LF, and Frisco
    # Holly Hawthorne's 8" HDPE by bursting at $110 against $273.  Nine of the
    # corpus' bursting lines were `other` ("PIPE BURSTING", "8-inch HDPE DR17
    # Sewer Pipe (Trenchless Method by Pipe Bursting)") and the rest water_pipe
    # or sanitary_pipe.  A service reconnection for a bursting job stays a
    # service (sewer_service, below).
    ("pipe_bursting",       r"^(?!.*\bservices?\b)(?!(?:\S+\s+){0,2}?(?:connect\w*|reconnect\w*|tie\s+in)\b)"
                            r"(?!.*\bslip\s?-?\s?lin\w*\s+(?:the\s+)?(?:existing\s+)?(?:\w+\s+){0,2}?manholes?\b)"
                            r".*\b(?:pipe\s?-?\s?burst\w*|burst(?:ing)?\s+(?:method|existing|of|the)\b|"
                            # (round 9) the verb before the pipe's size: "Burst 15 in CI to 16 in HDPE"
                            # (bids $182/LF) was `other` at $6
                            r"burst(?:ing)?\s+(?:ex\s+|existing\s+)?\d+(?:\.\d+)?\s*in\b|"
                            r"(?:by|via|using)\s+(?:static\s+|pneumatic\s+|hydraulic\s+)?burst\w*|"
                            r"slip\s?-?\s?lin\w*|pipe\s+ream\w*|pipe\s+split\w*)"),
    # A rolled erosion-control product that NAMES itself is filed by the name,
    # even when the tab calls it an "erosion control blanket".  erosion_control
    # below claims any "erosion control" text, so these never reached the trm
    # block that already lists the very same brands.  Measured over every
    # master_panel and line_items description: 13 rows move, all from
    # erosion_control SY, and nothing else does --
    #   "Erosion Control Blanket (Pyramat 75 or equivalent)"  8 -> trm_permanent
    #   "Erosion Control Blanket (Curlex [II] ...)" 4, and "Temporary Erosion
    #   Control Blanket ... North American Green C125BN" 1    5 -> trm_temporary
    # Only one of them (a Curlex letting, 3 rows) is inside the price_reference
    # gate.  An UNBRANDED "erosion control blanket / matting" stays in
    # erosion_control: its words name no product, and the note on
    # construction_exit below says why its price cannot decide it either.
    ("trm_permanent",       r"\berosion\s+control\s+(?:blankets?|mat\w*)\b.{0,80}"
                            r"\b(?:pyramat|landlok|p550|hp.?trm)\b"),
    ("trm_temporary",       r"\berosion\s+control\s+(?:blankets?|mat\w*)\b.{0,80}"
                            r"\b(?:c125\w*|s150\w*|curlex)\b"),
    ("erosion_control",     r"erosion control|swppp|silt fence|inlet protection|\bnoi\b|"
                            r"storm water pollution|pollution prevention|"
                            r"erosn cont|sedmt cont|rock filter dam|sediment control|silt fenc\w*|"
                            r"\bsedimentation\b|\bsoil retention\b|\bsoil\s+ret\w*\s+bl\w*|"
                            # (round 8, .29) "TxDOT 169 SOIL RET BLKT (SL_MOD_CLAY_SHORT)" (bids $0.77/SY)
                            # was `other` at $64.55/SY; "INSTALL CONCRETE WASHOUT PIT" (bids $10) was
                            # concrete_misc at $266.
                            r"\bconcrete\s+(?:truck\s+)?wash\s?-?\s?outs?\b|"
                            # Added from a MEASURED scan of the `other` family,
                            # not from guesswork.  The scan is worth recording
                            # because it mostly said NO: of the erosion-shaped
                            # vocabulary I suspected was being missed, `slope`
                            # matched 2 rows that are both "3:1 Slope" in pipe
                            # end-treatment descriptions, and `turf.*mat`
                            # matched 14 rows that are all "Artificial Turf
                            # (Playground Grass)" -- both correctly `other`.
                            # `gabion` and `riprap` missed nothing at all.
                            # Only these two shapes were real, 21 rows between
                            # them out of 21,214 in `other`.
                            #
                            # And one near miss worth keeping in view: a loose
                            # `armor` rule, which looked obviously right for
                            # revetment, would have swept up 6 rows of Collin
                            # County BALLISTIC VESTS and armor inserts. The
                            # acb_mat rule names the product (armor-flex) for
                            # that reason.
                            r"check\s*dam|rock\s*berm|"
                            r"(erosion|sediment).{0,20}\blogs?\b"),
    # Construction exits -- TxDOT Item 506, the municipal "stabilized
    # construction entrance" -- are one temporary BMP sold as TWO pay items,
    # and the two must not share a family.  Measured on master_panel.csv
    # (2026-11-18 20:24 build): erosion_control SY held 5,885 rows, 5,547
    # (94%) of them construction exits -- 2,781 install, 2,766 remove -- so
    # its published median, $16.50/SY over 424 projects, was the midpoint of
    # two prices and the price of neither.  Gated project medians:
    #     install   407 projects   $27.50   (p25-p75 $22.00-35.54)
    #     remove    406 projects   $10.00   (p25-p75  $8.47-12.46)
    # Within a letting (405 lettings carry both) install/remove is 2.70x at
    # the median and 2.00x at p10; install <= remove in 1 of 405.  The words
    # separate them and the quantity band does not: both run from 10 to
    # 25,000 SY.  That blend is also the family's whole expensive tail -- of
    # the 1,056 gated rows above $30/SY, 1,009 are installs, 46 removals,
    # 1 compost and 0 mats -- so the tail is NOT turf reinforcement mat.
    #
    # Removal is the pay item only when nothing is installed or maintained:
    # "construction entrance/exit including installation maintenance and
    # removal" (EA) is the whole life cycle and files as construction_exit.
    # Both rules sit AFTER erosion_control, so an SWPPP lump sum that lists an
    # exit among silt fence and rock filter dams ("joint swppp and erosion
    # control ... construction exit silt fence") stays erosion_control.
    # `entrance` is the municipal word for the same BMP: 34 rows of it were
    # going to subgrade_stab (by `stabilized`) and `other`.  Measured over
    # every panel and line_items description, the two rules move 5,607 panel
    # rows and each one is a construction exit or entrance; 0 company rows.
    #
    # What erosion_control SY keeps is soil retention blankets, compost and
    # UNBRANDED erosion control blankets / matting: 29 gated projects at
    # $2.00/SY (p25-p75 $1.58-2.65).  The unbranded mats are not split
    # further because nothing measurable decides them.  Of the 32 mat/blanket
    # rows in erosion_control SY, 13 name a product (routed above) and 19 do
    # not; those 19 come from 5 lettings, one of them gated (3 rows, $3-4/SY
    # at 2,000 SY).  Price cannot decide it: the dearest, Arlington PWDR22005
    # at $44-134/SY, are 48-282 SY lots, and that same letting prices
    # TEMPORARY SEEDING at $33.90-37.70/SY on its 48 SY site against
    # $3.35-4.40 on its 473-575 SY sites -- quantity, not product.  So such a
    # line now prices as a temporary blanket, which is an order of magnitude
    # low if it is really a permanent mat; the tab does not say which.
    ("construction_exit_remove",
                            r"^(?!.*\b(?:install\w*|furnish\w*|maint\w*|place\w*)\b)"
                            r"(?=.*\b(?:remov\w*|dispos\w*)\b)"
                            r".*\bconstruction\s+(?:exit|entrance)s?\b"),
    ("construction_exit",   r"\bconstruction\s+(?:exit|entrance)s?\b"),
    ("trench_safety",       r"trench safety"),
    ("dewatering",          r"control of water|dewater"),
    # BYPASS PUMPING (round 8, .29), a new family.  Temporary sewage / sewer bypass pumping, a bypass
    # system or plan, wastewater flow control: 56 lettings, LS $10k-1.5M, filed `other` (and
    # sanitary_pipe when it named the sewer), so it was priced from the catch-all LS cell.  Not: a
    # bypass VALVE or by-pass piping assembly, a line stop, a water-service bypass, a fence or access
    # for it, and a line that only includes the pumping in a pipe / manhole price (the head of the
    # description decides).
    ("bypass_pumping",      r"^(?!.*\b(?:valves?|assembl\w*|line\s+stops?|services?|encasement|embedment|fenc\w*|"
                            r"access)\b)"
                            r"(?:.*\bby\s?-?\s?pass(?:ing)?\s+(?:pump\w*|system|plans?|operations?)\b|"
                            r".*\b(?:sewer|sewage|wastewater|sanitary|temporary|temp)\s+(?:sewer\s+)?by\s?-?\s?pass\b|"
                            r".*\b(?:wastewater|sewer|sewage|sanitary)\s+flow\s+control\b|"
                            r".*\bflow\s+control\b(?=.*\b(?:wastewater|sewer|sewage|sanitary)\b))"),
    ("video_survey",        r"videotape|video"),
    ("project_sign",        r"project sign|signage"),
    # (round 6, .27) "Preparing Right-Of-Way" / "Right of Way Preparation"
    # spelt out (norm_desc: "right of way") was `other` -- 95 STA, 137 LS and
    # 17 AC city rows -- while TxDOT's "PREPARING ROW" was already here.  A
    # right-of-way line about trees stays with the tree rules.
    ("site_prep_clearing",  r"clearing|grubbing|row preparation|site preparation|stump removal|"
                            r"preparing row|\bprep row\b|"
                            r"^(?!.*\btrees?\b).*(?:\bprep\w*\s+(?:of\s+)?(?:and\s+\w+\s+)?(?:the\s+)?right\s+of\s+way\b|"
                            r"\bright\s+of\s+way\s+prep\w*|"
                            # (round 8, .29) "PREPARING R.O.W." reaches norm_desc as "preparing r o w"
                            r"\bprep\w*\s+(?:of\s+)?(?:the\s+)?r\s?o\s?w\b|\br\s?o\s?w\s+prep\w*)"),
    # `tree` needs its word boundary: unanchored it matched inside "sTREEt",
    # so "Remove Existing Concrete Street Pavement" was tree_removal and
    # "Furnish and install New Street Sign" tree_install -- 46 descriptions,
    # 351 rows (round 3b).  A replaced tree is a planted one.
    ("tree_removal",        r"\btree removal|(remov\w*).{0,20}\btrees?\b"),
    ("tree_install",        r"(install|plant|transplant|replac\w*).{0,20}\btrees?\b|\btree (well|planter|protection|replacement)"),
    # (round 8, .29) a tree named by its caliper or as a canopy / shade / ornamental tree is a planted
    # tree: "4-INCH MINIMUM CALIPER TREES", "LARGE CANOPY TREE (4" CALIPER)", "Canopy Trees" were
    # `other`; TxDOT's "PLANT MATERIAL (MIN 3" CAL)(B&B)" too.  Not mulch rings, protection, pruning.
    ("tree_install",        r"^(?!.*\b(?:remov\w*|dispos\w*|protect\w*|prun\w*|trim\w*|relocat\w*|mulch\w*|rings?)\b)"
                            r".*(?:\b(?:cal|caliper)\b.{0,25}\btrees?\b|\btrees?\b.{0,30}\b(?:cal|caliper)\b|"
                            r"\b(?:canopy|shade|ornamental|street)\s+trees?\b|\bplant\s+material\b.{0,20}\b(?:cal|caliper)\b)"),
    # LANDSCAPE PLANTING (round 8, .29), a new family: container plants, shrubs, groundcover plants,
    # ornamental grasses, perennials, annual / seasonal colour.  TxDOT's "PLANT MATERIAL (1 GAL)"
    # ($9), "(5 GAL)" ($29) and the streetscape plant lists ("FLAME ACANTHUS, 1 GAL", "Annual Color
    # - 4" pot", bids $4-15) were `other`, priced from catch-all EA cells at $33-377 each.  A gallon
    # that measures a liquid is no plant; trees keep tree_install (above); soil, bed preparation,
    # sod, seed, mulch and landscape rock stay where they were.
    ("landscape_material",  r"^(?!.*\b(?:remov\w*|demolish\w*|dispos\w*|salvag\w*|relocat\w*|re\s?install\w*|rip\s?rap|"
                            r"riprap|gabions?|bedding|embedment|backfill\w*|driveways?|drives?|roads?|streets?|parking|"
                            r"pavement|weep|drain\w*|filter|channel|walls?|veneer|fabric)\b)"
                            r".*(?:\briver\s+(?:rock|stone|cobble\w*|boulders?)\b|"
                            r"\b(?:black|eagle|tejas|pea|decorative|landscape|landscaping|colored)\s+(?:\w+\s+)?(?:gravel|rock|stone|"
                            r"cobbles?)\b|\btejas\b|\b(?:decomposed|crushed)\s+granite\b|\bboulders?\b|"
                            r"\bloose\s+aggr\w*\s+(?:for\s+)?groundcover\b|\brock\s+(?:bed|mulch)\b|\bcobbles?\b)"),
    ("landscape_planting",  r"^(?!.*\b(?:remov\w*|demolish\w*|dispos\w*|relocat\w*|transplant\w*|trees?|"
                            r"water\w*|irrigat\w*|fuel|diesel|oil|drums?|buckets?|tanks?|paint\w*|seal\w*|coat\w*|"
                            r"asphalt\w*|emuls\w*|chemical\w*|herbicide\w*|price|aggr\w*|granite|rock|stone|gravel|"
                            r"mulch\w*|sod\w*|seed\w*|fertiliz\w*|topsoil|soil|compost|prep\w*)\b)"
                            r"(?:.*\b(?:shrubs?|ground\s?covers?|ornamental\s+grass\w*|perennials?|annual\s+colou?r|"
                            r"seasonal\s+colou?r|bedding\s+plants?|liriope|lily\s?turf|muhly|sedges?|"
                            r"wintercreeper|germander|bluestem|feather\s?grass|lantana|salvia)\b|"
                            r".*\b\d+\s*(?:gal|gallons?)\b(?!\s*/)|.*\b\d+\s*in\s+(?:pots?|cntr|containers?)\b|"
                            r".*\bplant\s+material\b)"),
    # "remove and reinstall" puts the same item back: a reset, like "remove
    # and reset" (fire hydrants, signs, mailboxes, fences).
    # "Remove & Reset": norm_desc has already turned the & into a space, so
    # `remove (and|&) reset` never saw it (round 3b).
    # ADJUST TO GRADE (round 8, .29), a new family.  Adjusting an existing valve box, valve stack,
    # hydrant, manhole, meter box, cleanout, ground / pull box, lid or inlet top: "adjust water valve
    # stack" ($500), "adjust existing valve box to final grade" ($800), "valve box adjustment" ($880),
    # TxDOT "ADJUSTING MANHOLES" ($1,800) / "ADJUSTING INLETS" ($2,500) -- about 3,300 rows.  They were
    # split between relocate_reset (when the words "to grade" followed within 30 characters) and the
    # families of the things adjusted (valve_hydrant, manhole, inlet_structure, water_service,
    # sewer_service, electrical_lighting), where they sat in the same unsized EA cells as $5,000-12,000
    # fire hydrants and new manholes.  A vertical adjustment of a MAIN or line (a lowering) is pipe
    # work and stays; irrigation / sprinkler adjustments stay irrigation.
    ("adjust_to_grade",     r"^(?!.*\b(?:mains?|lines?|pipes?|services?|irrigat\w*|sprinkler\w*)\b)"
                            r"(?:.*\badjust\w*\b(?=.{0,50}\b(?:valves?|box(?:es)?|stacks?|hydrants?|manholes?|mhs?|"
                            r"cleanouts?|meters?|lids?|covers?|frames?|risers?|vaults?|inlets?|castings?)\b)|"
                            r".*\b(?:valves?|box(?:es)?|stacks?|hydrants?|manholes?|mh|cleanouts?|meters?|lids?|covers?|"
                            r"frames?|castings?)\s+(?:box\s+)?adjust\w*)"),
    ("relocate_reset",      r"remove\s+(?:and\s+|&\s*)?reset|relocate|adjust.{0,30}to grade|salvage|\bre\s?install\w*|"
                            # (round 11) "Reset Existing Driveway Culvert": a culvert or pipe reset
                            r"\breset\w*\s+(?:(?:the|existing|ex)\s+)?(?:\w+\s+){0,3}?(?:culverts?|culv|pipes?)\b"),
    # CONCRETE REPAIR (round 8, .29), a new family split out of concrete_misc: TxDOT "CONCRETE
    # STRUCTURE REPAIR (VERTICAL & OVERHEAD)" / "(DECK REP PART DEPTH)" ($150-275/SF, 2,000 rows),
    # concrete crack repair, bridge joint repair, epoxy mortar, foundation repairs.  They made the
    # concrete_misc|SF cell a $200+/SF repair price, at which a city's valley gutter (bids $24.50/SF)
    # or a washout pit ($10/SF) was priced.  A pavement, sidewalk, curb, gutter or driveway repair is
    # not this (its own family decides).
    ("concrete_repair",     r"^(?!.*\b(?:remov\w*|demolish\w*|pav\w*|sidewalks?|curbs?|gutters?|driveways?|streets?|"
                            r"alleys?|ramps?|flatwork|valley|hmac|asphalt\w*|overlay)\b)"
                            r"(?:.*\bconcrete\s+(?:structure\s+|struct\s+|bridge\s+|deck\s+)?(?:repair\w*|repr|rep)\b|"
                            r".*\b(?:structure|deck|spall\w*|surface)\s+(?:repair\w*|repr|rep)\b(?=.*\bconcrete\b)|"
                            r".*\b(?:crck|crack\w*)\s+(?:repair\w*|repr|injection)\b(?=.*\bconcrete\b)|"
                            r".*\bconcrete\s+(?:crck|crack\w*)\s+(?:repair\w*|repr)\b|"
                            r".*\bbridge\s+joint\s+(?:repair\w*|replacement)|.*\bepoxy\s+(?:mortar|injection)\b|"
                            r".*\brepair\s+concrete\s+(?:foundation|structure|column|cap|abut\w*|deck|surface)s?\b)"),
    # ---- pavement milling and thin surface applications (.24c) ------------
    # TxDOT's "PLANE ASPH CONC PAV (0" TO 2")" is planing, i.e. milling, at
    # about $2.50/SY.  It matched asphalt_pavement's `asphalt ... pav`, so
    # about half of TxDOT's per-SY asphalt rows (2,143 planing rows) shared
    # cells with HMA paving (municipal median $45/SY).  The estimator then
    # priced "Furnish and install new 2 in HMAC surface, Type D" (95,000 SY)
    # at $2.92/SY against a $13.34 low bid, and "Asphalt repair 4 in Type D
    # HMAC on 12 in flexible base" at $4.11 against $123.  Milling and the
    # thin applications (tack / prime coat, seal coats, microsurfacing, crack
    # sealing, surface treatments) get families of their own.  Each match
    # starts at the operative word, so the pavement-layer tie-break ("the
    # layer named first is the item", _PAVEMENT_LAYERS) still works: "6 in
    # flex base ... and prime coat" is flex base.  "Milled asphalt" is a
    # material (cement-treated milled asphalt base), not milling.
    # (round 9) milling that says it REMOVES the surface: "3" Mill and Remove" (see p_r9.py d2)
    ("demo_pavement",       _MILL_NOT + r"\bmill(?:ing)?\s+(?:(?:and|&)\s+)?remov\w*"),
    ("pavement_milling",    r"\b(?:planed?|planing|plan\s+text|plane\s+text|cold\s+plan\w*)\b"
                            r"(?=.{0,12}\b(?:asphalt\w*|asph|conc|concrete|pav\w*)\b)"
                            r"|^plan\s+(?=(?:asphalt\w*|asph|conc|concrete)\b)"   # (round 8) TxDOT PLAN ASPH CONC PAV
                            r"|^(?!.*\b(?:overlay|inlay|repave|resurfac\w*)\b)(?:\S+\s+){0,2}?cold\s+milling\b"
                            r"|" + _MILL_NOT + r"\b(?:cold\s+)?mill(?:ing)?\b" + _MILL_STREET +
                            r"(?=.{0,40}\b(?:asphalt\w*|asph|pav\w*|overlay|surface|hmac|concrete)\b)"
                            r"|" + _MILL_NOT + r"\b(?:asphalt\w*|asph|pav\w*|surface|hmac|concrete)\b"
                            r"(?=.{0,30}\bmill(?:ing)?\b" + _MILL_STREET + r")"
                            # (round 9) milling named with its haul-off, or after its depth ("2" Asphalt
                            # Milling"); "mill and REMOVE" is demo_pavement (the rule above this one)
                            r"|" + _MILL_NOT + r"\bmill(?:ing)?\s+(?:and|&)\s+(?:haul\w*|dispos\w*)\b"
                            r"|" + _MILL_NOT + r"(?<![\w.])\d+(?:\.\d+)?\s*in\s+(?:asphalt\s+|hmac\s+|surface\s+)?"
                            r"mill(?:ing)?\b" + _MILL_STREET),
    ("pavement_milling",    r"^(?!.*\b(?:remov\w*|replac\w*|new|construct\w*)\b)"
                            r".*(?:\b(?:diamond\s+)?grind\w*|\bgroov\w*|\btextur\w*|\brubbl?i[sz]\w*)\b"
                            r"(?=.{0,40}\bconcrete\s+pav\w*)"),   # (round 8) surface operations on concrete pavement
    ("surface_treatment",   r"\b(?:seal\s*coat\w*|chip\s*seal\w*|fog\s*seal\w*|slurry\s*seal\w*|scrub\s*seal\w*|"
                            r"cape\s*seal\w*|micro\s*surfac\w*|crack\s*(?:seal\w*|fill\w*|pour\w*)|rejuvenat\w*|"
                            r"tack\s*coat\w*|prime\s*coat\w*|surf\s+treat\w*|surface\s+treatment\w*|"
                            # (round 8, .29) "Rout and Seal Concrete Cracks" (bids $4/LF) was
                            # concrete_misc at $266/LF
                            r"rout\w*\s+(?:and\s+)?seal\w*|seal\w*\s+(?:\w+\s+){0,2}?cracks?|"
                            r"(?:surface|pavement)\s+preserv\w*|preserv\w*\s+tr\w*t\w*)\b"),
    # A SAWCUT that removes nothing is its own LF pay item (round 5):
    # Lewisville 25-4369 "#0-71Saw cut full depth concrete" (3,500 LF at about
    # $4) was concrete_misc and priced at $199/LF, "Saw cut full depth
    # concrete sidewalk" sidewalk, "For Sawcutting of Existing Pavement"
    # other.  The item must OPEN with the sawcut ("full / partial depth" may
    # come first) -- "VEH LP DETECT (SAWCUT)" and "POTHOLE REPAIR (SAW-CUT)"
    # are a detector and a patch; a line that also removes, disposes of,
    # replaces or builds is left to the rules below.
    ("sawcut",              r"^(?!.*\b(?:remov\w*|demolish\w*|demolition|dispos\w*|replac\w*|"
                            r"reconstruct\w*|install\w*|construct\w*|recycl\w*|furnish\w*|demo|rmve?)\b)"
                            r"(?:for\s+(?:the\s+)?)?(?:(?:full|partial)(?:\s+t\s?/?\s?4)?\s+depth\s+)?"
                            r"(?:saw\s?-?\s?cut\w*|sawing)\b"),
    ("demo_pavement",       r"(remov\w*|sawing|saw cut|demolish\w*|dispos\w*).{0,40}(pavement|paving|asphalt|drive|median)"),
    ("demo_sidewalk",       r"(remov\w*|sawing|dispos\w*).{0,40}(sidewalk|curb|walk)"),
    # (round 12, .33) a plug VALVE is new work: "plug" here is the verb of plugging an existing pipe or valve
    ("demo_utility",        r"(remov\w*|abandon\w*|plug\w*(?!\s+valves?\b)).{0,40}(pipe|line|main|manhole|inlet|valve|hydrant|culvert|cleanout|structure|encasement)"),
    ("demo_structure",      r"(remov\w*|demolish\w*).{0,40}(wall|fence|gate|abutment|foundation|steps|bollard|sign|mailbox|meter)"),
    # also "Sawcut, remove and dispose of ..." and "For removal and disposal
    # of ...": the verb is still the head of the item (round 3b).
    ("demo_other",          r"^(?:for\s+(?:the\s+)?)?(?:(?:full\s+depth\s+)?(?:saw\s?cut\w*|sawing)\s+(?:and\s+)?)?"
                            r"(remov\w*|abandon\w*|demolish\w*|dispos\w*)\b"),
    # Noun-first phrasing: Garland writes "TREES 6 IN AND LARGER REMOVE & DISPOSE"
    # and "ASPHALTIC PAVING REMOVE & DISPOSE", with the verb trailing the subject.
    # Without these, such items skip the demolition families and get classified
    # as new construction, so a removal item would be priced as new work.
    ("tree_removal",        r"\b(trees?|shrubs?|bushes)\b.{0,60}\b(remov\w*|dispos\w*)\b"),
    ("tree_install",        r"\btrees?\b.{0,30}\b(protect|protection|trim|trimming|prune|plant|install)\b"),
    ("demo_pavement",       r"(pavement|paving|asphalt|asphaltic|driveway|median)\b.{0,30}\b(remov\w*|dispos\w*|grinding)\b"),
    # (round 8, .29) TxDOT "OBLITERATING ABANDONED ROAD" and "SALV, HAUL & STKPL RCL ASPH PV" (bids
    # $2-35/SY) were `other`.
    ("demo_pavement",       r"\bobliterat\w*\b|\bsalv\w*\s+haul\w*\b"),
    ("demo_sidewalk",       r"(sidewalk|curb|walk)\b.{0,30}\b(remov\w*|dispos\w*)\b"),
    ("demo_utility",        r"(pipe|line|main|manhole|inlet|valve|hydrant|culvert|cleanout|structure)\b.{0,30}\b(remov\w*|abandon\w*|plug\w*|dispos\w*)\b"),
    # `walls?`, not `wall`: the \b after the noun rejected a plural, so
    # Garland's "HEADWALLS & WING WALLS REMOVE & DISPOSE" (3 rows) skipped
    # demolition and was filed as headwall PLACEMENT.  Measured over every
    # panel and line_items description, the plural moves exactly those 3
    # rows and nothing else.
    ("demo_structure",      r"(walls?|fence|fencing|gates?|abutment|foundation|steps|bollard|sign|mailbox|meter|building)\b.{0,30}\b(remov\w*|demolish\w*|dispos\w*)\b"),
    # Removal of a channel-repair structure, caught BEFORE the families that
    # place one.  Removal is priced nothing like placement -- riprap removal runs
    # $27/SY against $118-202/SY placed -- so a removal row must never sit in the
    # family of the thing being removed.  This has to precede conc_beam, whose
    # \bflumes?\b otherwise claims "removing concrete flume".
    # "remov\w*" because the source says removing / removal / removed, none of
    # which \bremove\b matches.
    ("demo_other",          r"(rip ?rap|gabion|mattress|turf reinforc|concrete beam|"
                            r"toe wall|flume)\b.{0,30}"
                            r"\b(remov\w*|dispos\w*|demolish\w*)\b|"
                            r"\b(remov\w*|dispos\w*|demolish\w*)\b.{0,30}"
                            r"(rip ?rap|gabion|mattress|turf reinforc|concrete beam|"
                            r"toe wall|flume)\b"),
    ("site_prep_clearing",  r"\b(clear|clearing)\b.{0,20}\bgrub"),
    # ---- structures and lighting (round 3b) -------------------------------
    # A grade-separation structure has no family of its own, so it is
    # declared `other` -- unpriced -- rather than filed by a word inside it:
    # "Concrete Under-Crossing Trail System (including slab, walls, structural
    # excavation and backfill ...)" (Lewisville 25-4310, $600-915/LF) was
    # borrow_backfill by its `backfill`, and its head word `trail` would make
    # it a sidewalk.  Only when the structure is the item itself: not a
    # removal, and not "... near / at / for the pedestrian bridge".
    # (round 12, .33) A trail's BOARDWALK or FISHING PIER is the same kind of structure: Frisco Cottonwood
    # Branch's "Trail Boardwalk Metal Grating 8 ft width" and "Trail Fishing Pier Metal Grating ..." (LF)
    # were sidewalk by their head word `trail` (lf_width_size already leaves them unsized).
    ("other",               r"^(?!.*\b(?:remov\w*|demolish\w*|demolition)\b)"
                            r"(?:(?!\b(?:at|near|to|from|along|beside|for|on)\b).)*?"
                            r"\b(?:under\s?crossings?|pedestrian\s+bridges?|truss\s+bridges?|bridge\s+spans?|"
                            r"boardwalks?|fishing\s+piers?)\b"),
    # A lighting ASSEMBLY -- pole, arm and luminaire, TxDOT 610 "IN RD IL",
    # a decorative post-top pole -- is its own pay item at about $5,000-8,000
    # per EA, against about $1,200 for the ground boxes, conduit and
    # conductors in electrical_lighting EA, so it gets its own family.  137
    # descriptions (2,667 rows, 222 lettings) were `other`, e.g. ROADWAY
    # LIGHTING ASSEMBLY (TY 1) and IN RD IL (TY SA) 40T-8 (250W EQ) LED.
    # Kept out on purpose: the FOUNDATION of a light pole (electrical, the
    # first rule), a pedestrian SIGNAL pole ("PED POLE ASSEMBLY" names no
    # light), a fixture FOR light poles, and inspection or maintenance of
    # one.  Removal and relocation stay with the rules above.
    ("electrical_lighting", r"\b(?:(?:street\s?)?light\w*|lum(?:inaires?|s)?|illum\w*)\b"
                            r"(?:\s+(?!and\b|with\b|w/|incl\w*|plus\b)\S+){0,3}?\s+"
                            r"(?:foundation|fdn|footing)s?\b"),
    ("lighting_assembly",   r"^(?!.*\b(?:inspect\w*|maint\w*|repair\w*|clean\w*|test\w*)\b)"
                            r"(?:(?!\bfor\b).)*?"
                            r"(?:\b(?:\w*light(?:s|ing)?|lum(?:inaires?|s)?|illum\w*)\b"
                            r"(?:\s+(?!for\b)[a-z0-9/]+){0,2}?\s+(?:poles?|standards?|assembl\w*|assy|assm|asm)\b|"
                            r"\bpole\s+lights?\b|\bin\s+rd\s+il\b|"
                            r"\b(?:rd|rdwy|roadway)\s+(?:il|ill|illum\w*)\s+(?:assm?|asm|assy|assembl\w*)\b|"
                            r"\bhi(?:gh)?\s?m(?:a)?st\b.{0,20}\b(?:poles?|assembl\w*|assm|asm)\b)"),
    # Crash cushions and guardrail end treatments named only by their SYSTEM
    # (round 3b): TxDOT maintenance contracts write "REPAIR (TRACC) (BAY)",
    # "REMOVE AND REPLACE (SMTC) (N)", "REPAIR REACT (N) (CYLINDERS)",
    # QUADGUARD, TAU-II, BEAT-SSCC, CATGR, and "REPLACE SGT STRUT", "REMOVE &
    # REPLACE BLOCKOUT", X-LITE, DAT -- never "crash cushion" or "guardrail",
    # so about 120 descriptions (5,400 rows) were `other`, or demolition when
    # replaced.  Placed AFTER the removal rules: "REMOVE (NARROW TRACC)" and
    # "Removing SGT" are still demolition.
    ("crash_cushion",       r"\b(?:(?:wide\s+|short|fast)?tracc|shortracc|fastracc|quad\s?guard\w*|"
                            r"quad\s*-?\s*elite|narrow\s+quad|react(?:\s?350)?|tau(?:\s?ii)?|smtc|"
                            r"sci\s?100\w*|beat\s*-?\s*sscc|sscc|catgr)\b"),
    ("guardrail",           r"\bsgt\b|\bdat\b|\bx\s?-?\s?lite\b|(?<!concrete )\bblockouts?\b"),
    # ---- erosion / structural specialty (your highest-dollar work) ------
    # Permanent and temporary turf reinforcement mats are ~3x apart in price and
    # are different products: an anchored synthetic mat is permanent armouring,
    # a biodegradable mat is a temporary cover that rots away once vegetation
    # establishes.  Measured in ONE bid tab -- same project, same bidders, same
    # day, so nothing else varies (arlington/PWDR19010C Kee Branch Trib 1):
    #   318  Biodegradable TRM (C125BN)   350 SY   $12.00 / $18.60
    #   319  Anchored TRM (Pyramat 75-PDS) 250 SY  $40.00 / $43.20
    # Pooling them puts a 3x spread inside one median, the same defect the
    # riprap split fixed.  Product names are included because the spec sheet
    # often names the product instead of saying "permanent".
    # A TRM bundled with the seeding or sod it covers is a different pay item
    # from the mat alone, and this is checked FIRST because bundling destroys
    # comparability outright -- more decisively than the permanent/temporary
    # distinction does.  Two bundled items at nearly the same quantity:
    #   Hickory Creek  TRM + hydromulch  1,208 SY  median $9.54
    #   PWDR17011B     TRM + sod         1,040 SY         $29.00
    # 3x apart with quantity held almost constant, so the variable is WHAT IS
    # IN THE BUNDLE, not the mat.  Bundled prices cannot be compared with each
    # other, let alone with a bare mat at $40-60/SY.
    # An anchored reinforced vegetation system (ArmorMax and the like) is a mat
    # PLUS an engineered anchor array, and owners price it as its own pay item:
    # in 2022-014-6929 Wildlife Pkwy it is $35.00/$35.32 per SY against $24.00/
    # $24.09 for HIGH PERFORMANCE TRM on the same tab, same bidders, same day.
    # Checked before the trm rules so it cannot be absorbed by them, and it was
    # previously falling through to `other`.
    ("arv_system",          r"anchor\w*\s+reinforc\w*\s+vegetation|armormax|"
                            r"\barv\s*system\b"),
    ("trm_bundled",         r"turf reinforc.{0,30}(with|w/|and)\s*(sod|seed|hydromulch)|"
                            r"(sod|seed\w*|hydromulch).{0,30}(with|w/|and)?\s*"
                            r".{0,10}turf reinforc"),
    # "HIGH PERFORMANCE" is an industry category, not a vague adjective: HP-TRM
    # means a permanent anchored synthetic mat by definition.  It was being
    # missed because the keyword sits BEFORE "turf reinforc" while the first
    # alternative only looks after it.
    ("trm_permanent",       r"turf reinforc.{0,40}(anchor|permanent|\bhp\b|high.?perf)|"
                            r"(anchor|permanent|high.?perf\w*).{0,40}turf reinforc|"
                            r"\bhp.?trm\b|pyramat|landlok|\bp550\b|\bpds\b"),
    ("trm_temporary",       r"turf reinforc.{0,40}(biodegrad|temporary|coir|straw|jute)|"
                            r"(biodegrad|temporary).{0,40}turf reinforc|"
                            r"\bc125\w*|\bs150\w*|curlex"),
    # Unqualified "turf reinforcement mat" -- the tab did not say which.  Kept
    # separate rather than folded into either, because guessing would put a
    # $12 product and a $40 product in whichever bucket happened to be chosen.
    ("trm",                 r"turf reinforc"),
    # ---- "X for Y" is a pay item for X, not for Y ------------------------
    # This MUST precede every material family below it.  "GROUT FOR GABION
    # MATTRESS" is the grout alone -- no basket, no stone -- and it was being
    # claimed by `gabion_mattress` simply because that rule came first, which
    # put a grout price inside a gabion mattress distribution.  It sat four
    # positions too late: acb_mat/gabion_mattress/gabion_wall/conc_beam all
    # matched ahead of it, while riprap_conc/riprap_stone happened to come
    # after, so "grout for riprap" was already landing here correctly and the
    # gabion spelling of the same item was not.  Order, not vocabulary, was
    # the whole defect.
    #
    # Measured on all 706,841 panel rows, this placement moves exactly 10 of
    # them, all one description (grout for a gabion mattress), gabion_mattress
    # -> grout_additive.  Nothing else in the corpus changes family.  All 10
    # come from one company file (source_set internal), so build_master's train
    # gate had already kept every one of them out of price_reference: no
    # published gabion_mattress cell moves.  The damage was on the TEST side --
    # that line was looked up, and scored, as a gabion mattress.
    #
    # Anchored on "grout FOR", never on `grout`, and this is the point of the
    # rule.  A bare \bgrout\w* would also claim the 5 gated rows reading
    # "12 in grouted gabion mattress" -- which ARE gabion mattresses, grouted,
    # and are one of only 2 projects in gabion_mattress CY/9-13 in -- and the
    # 498 riprap_stone rows (460 gated) of TxDOT's "RIPRAP (STONE COMMON)
    # (GROUT)(12 IN)", which are grouted stone riprap, i.e. the riprap itself.
    # 86 panel rows say "grouted"; 46 of them are grouted rock riprap, a
    # documented riprap sub-type, and they must stay in riprap_stone.
    # `grout seal` / `seal grout` name the grout as the pay item the same way
    # "grout for" does: "grout seal bottom slab of special inlet to box
    # culvert" (6 rows, all gated) was an inlet_structure EA price and "wipe
    # seal grout existing 66/78 in rcp pipe joints" (4 rows) a storm_pipe one.
    #
    # Grout that FILLS AN ABANDONED PIPE is the same trap one level down: the
    # pay item is the grout, the pipe is only what it is for.  The
    # demo_utility rule below claims it, because that is where the corpus
    # already files the identical item ("grout water main to be abandoned",
    # "grout abandon existing sanitary sewer line", "grout for pipeline
    # abandonment"); these escaped because demo_utility's noun list has no
    # `sewer`/`drain` (or the tab abbreviates or misspells: "s s", "box
    # culv", "abondoned"), and "grouting" is not a removal verb.  Measured on
    # the panel (gated = rows that reach price_reference):
    #   "water line grouting"                water_pipe     40 rows, 35 gated
    #   "grout abandonment of 6/15 in
    #    sanitary sewer"                     sanitary_pipe  12 rows, 12 gated
    #   "(plug) grout and abandon .. storm
    #    drain", "flowable fill for storm
    #    drain abandonment"                  storm_pipe      8 rows,  0 gated
    #   the same item, unrecognised          other          44 rows, 44 gated
    # The first line was ALL 35 bid obs of the published water_pipe CY cell
    # ($596.46 over 4 TxDOT lettings, `thin`) -- that cell priced grout, not
    # pipe, and it disappears.  3 of those 4 lettings carry a WATER
    # ABANDONMENT PLUG or ABANDON WATER LINE item beside the grouting and the
    # 4th a 48 in PRESSURE PLUG, so it is abandonment fill.  sanitary_pipe LF
    # 13-19 in moves $202.50 -> $226.25 without its $27/LF abandonment
    # project; demo_utility CY moves $455 -> $470 (7 -> 11 projects), i.e.
    # the grout lands among its own prices.
    # It stays AFTER the demo rules so nothing they already claim can move.
    # (An earlier note here said demo_utility already claimed "plug grout and
    # abandon 36 in existing storm drain".  It did not: no `drain` in its noun
    # list, so those rows were storm_pipe.)
    ("demo_utility",        r"\bgrout\w*\b.{0,40}\bab[ao]nd[ao]n\w*|"
                            r"\bab[ao]nd[ao]n\w*\b.{0,60}\bgrout\w*|"
                            r"\bflowable\s+fill\b.{0,40}\bab[ao]nd[ao]n\w*|"
                            r"\b(water|sewer|sanitary|wastewater|storm)\s+"
                            r"(line|main|sewer|drain)\s+grouting\b"),
    # (round 12, .33) ABANDONMENT of an existing pipe, sewer, water line or service -- a plug or cap left in
    # it, grout or flowable fill in it -- is demo_utility, where the corpus files the rest of it.  The noun
    # lists above stop at pipe / line / main / manhole, so "8" Sanitary Sewer Abandonment Plug" and "Cut, Plug
    # & Abandon Existing Sanitary Sewer (Size Varies)" were sanitary_pipe (priced as new sewer), "Plug Existing
    # Storm Drain" / "Cut & Plug Ex. Storm Sewer" storm_pipe, "Water Service Abandonment" and "Cut and Plug
    # Existing PVC Sanitary Sewer Service" water_service / sewer_service, "Grout Existing 8" PVC Sanitary Sewer
    # Main" sanitary_pipe, and "Cut & Plug Ex. 12" W.L.", "16" WATER ABANDONMENT PLUG", "PLUG AND ABANDON SAN
    # SEWER 6IN" `other`.  Not abandonment, so left where they were: a plug VALVE; a plug "for future
    # connection" and a new pipe's own end plug ("Furnish & Install 42" RCP Plug", "12" Plug" -- nothing
    # existing is named); a plug set IN an existing structure; a plant plug; grout in a joint, crack or void
    # (a repair); and a line that installs
    # something new and abandons the old one on the side ("Install 1" Domestic Water Service ... Abandon Ex.").
    ("demo_utility",        r"^(?!.*\bplug\s+valves?\b)(?!.*\bfuture\b)"
                            r"(?!.*\b(?:joints?|repair\w*|seal\w*|voids?|cracks?)\b)(?:"
                            r".*\babandonment\s+(?:plugs?|caps?)\b|"
                            r".*\bab[ao]nd[ao]n\w*\b(?=.{0,60}\b" + _UTIL_NOUN + r"\b)|"
                            r"(?!.*\b(?:install\w*|furnish\w*|construct\w*|new)\b)"
                            r".*\b" + _UTIL_NOUN + r"\b.{0,40}\bab[ao]nd[ao]n\w*|"
                            r".*\b(?:cut\s+(?:and\s+|&\s*)?)?(?:cap(?:s|ped|ping)?|plug(?:s|ged|ging)?|"
                            r"grout(?:s|ed|ing)?)(?:\s+(?:and\s+|&\s*)?(?:cap(?:s|ped|ping)?|plug(?:s|ged|ging)?|"
                            r"ab[ao]nd[ao]n\w*|grout(?:s|ed|ing)?))*\s+(?:the\s+)?(?:existing|exist|ex)\b"
                            r"(?=.{0,40}\b" + _UTIL_NOUN + r"\b)|"
                            r".*\bflowable\s+fill\s+(?:in|into)\s+(?:the\s+)?(?:existing|exist|ex)\b"
                            r"(?=.{0,40}\b" + _UTIL_NOUN + r"\b))"),
    ("grout_additive",      r"\bgrout(ing)?\s+for\b|\bmortar\s+for\b|"
                            r"\bgrout\s+seal\w*\b|\bseal\s+grout\b"),
    # Bedding and filler carry the same "X for Y" shape but are NOT grout, so
    # they no longer ride the grout rule (which an earlier version did): a
    # granular bedding layer pooled into grout_additive CY would be the same
    # defect this block exists to remove.  There is no bedding family -- the
    # corpus files "bedding material 6/9 in" (37 rows, 33 gated) as `other`
    # -- so they are declared `other` on purpose: unpriced, rather than priced
    # as the material they sit under.  Measured: `bedding for` 0 rows,
    # `filler for` 0, and "riprap bedding" 5 rows (3 gated) that were inside
    # riprap_stone CY at a $195/CY project median; riprap_stone CY with no
    # size moves $462.50 -> $481.25 (13 -> 12 projects) without them.
    # "rock riprap with filter fabric gravel bedding" is riprap WITH its
    # bedding, and stays riprap_stone -- the pattern needs "riprap bedding".
    # Pipe bedding has no such case: every one of the 81 pipe/utility-family
    # rows naming embedment is a pipe or valve priced "including embedment".
    ("other",               r"\bbedding\s+for\b|\bfiller?\s+for\b|"
                            r"\brip\s?rap\s+bedding\b"),
    # Select fill FOR a structure is fill.  "install compacted earth slope
    # fill, select fill to be used as necessary for slope repair for
    # sidewalks, flumes, concrete walls and channel work" (Grand Prairie Dry
    # Branch, 4 rows, all gated) was conc_beam CY -- a client core family --
    # because conc_beam's \bflumes?\b is tested before borrow_backfill's
    # `select fill`.  conc_beam CY moves $672.60 -> $675.00 (112 -> 111
    # projects).  Guarded so the fill must come BEFORE any "including"/"with":
    # a bare `select fill` here would pull "construct gabion wall and all
    # subsidiary items including excavation select fill crushed stone" (12
    # rows) out of gabion_wall, where it belongs.  0 other rows move.
    ("borrow_backfill",     r"^(?:(?!\bincl\w*|\bwith\b|\bw/).)*?"
                            r"\bselect\s+fill\b.{0,60}\bfor\b"),
    # These two MUST precede `gabion`. "Gabion Basket Concrete Beams" is a
    # concrete beam inside a gabion wall system, priced per CY of CONCRETE
    # (~$848/CY) against ~$349/CY for the basket wall itself -- filed as gabion
    # it would inflate that distribution about 2.4x. Same for tieback anchors,
    # which are priced per LF of anchor, not per CY of basket.
    ("conc_beam",           r"(?<!prestr )(?<!prestressed )concrete beams?\b"),   # (round 8) not a bridge beam
    # `ground anchor` is the term the Denton County tabulation uses
    # (PERMANENT GROUND ANCHORS, 45 EA, four bidders) and it is standard
    # geotechnical usage for the same element as a rock anchor or soil nail.
    # It is the only PUBLIC source of rock_anchor prices outside TxDOT in the
    # corpus, and it was landing in `other`.  Anchored on the pair of words:
    # a bare `anchor` would sweep in anchor bolts and pipe anchors.
    # (round 6, .27) plural / spaced tie backs: Farmers Branch R2025-070's
    # "STEEL TIE BACKS" (245 EA at $600-2,500) was `other` at $63.
    ("rock_anchor",         r"rock anchor|soil nail|\brock\s+nails?\b|\btieback\b|tie.?back anchor|"
                            r"\btie\s?-?\s?backs?\b(?!\s+(?:beams?|walls?))|"
                            r"(ground|rock|soil|earth)\s+anchors?\b|"
                            r"anchors?\s+\(?(rock|soil|ground)"),
    # Mattress and basket wall are DIFFERENT STRUCTURES, not two ways of
    # measuring one item -- a mattress is a thin revetment laid on a bed or
    # slope, a basket wall is a stacked vertical retaining structure -- so they
    # must not share a family, and a SY series must never be converted into a
    # CY one by assuming a thickness.
    #
    # The product is told by the DESCRIPTION ONLY.  The unit carries no product
    # information, which is counter-intuitive and was wrong in an earlier
    # version of this comment.  Counter-example inside ONE tab
    # (arlington/PWDR23012_2023_Misc_Stormwater_Construction.pdf):
    #   PVC Coated Gabion Blocks      20 SY     <- "wall-ish" product, by AREA
    #   PVC Coated Gabion Mattress    40 CY     <- mattress, by VOLUME
    #   PVC Coated Gabion Structure    9 CY
    #   18"-24" Rock RipRap           90 SY  }  the SAME item name, both units,
    #   18"-24" Rock RipRap           27 CY  }  in the same document
    # So units are each owner's/designer's convention.  (family, unit) is still
    # the right GROUPING key -- $/SY cannot be pooled with $/CY -- but the unit
    # must never be read as evidence of which product or thickness it is.
    #
    # Mattress is tested first because "Gabion Mattresses" contains no
    # basket/wall keyword and would otherwise fall through to the rule below.
    # Articulated concrete block revetment -- a distinct erosion product, not a
    # kind of gabion and not "miscellaneous concrete".  Tested before gabion
    # because some tabs write "ACB mattress".  Brand names are in the pattern on
    # purpose: in this corpus the product is more often named by brand than by
    # description, and `ARMOR-FLEX-MAT` landed in `other` -- invisible -- while
    # `Articulated Concrete Block Mat` landed in `concrete_misc`, pooled with
    # sidewalk and flatwork.  Measured instance: 8 SY at a median $290/SY over
    # a $90.46-440 range, which is small-quantity territory and must not be
    # read as a general ACB price.
    ("acb_mat",             r"armor[\s-]?flex|armorflex|a[\s-]?jacks|petraflex|"
                            r"articulated\s+conc\w*\s+block|\bacb\b.{0,20}"
                            r"(mat|block|revet)|cable.?(tied|concrete).{0,20}"
                            r"(mat|block)"),
    ("gabion_mattress",     r"gabion.{0,30}mattress|mattress.{0,30}gabion|"
                            r"gabion.{0,20}revetment"),
    # Catch-all for every other gabion product: basket wall, blocks, structure,
    # baskets.  The name says "wall" for continuity with existing outputs, but
    # it is NOT all walls -- do not report this series as a wall price without
    # first checking the descriptions behind it.
    ("gabion_wall",         r"gabion"),
    # Municipal bid tabs do not say "beam" for a channel grade-control element.
    # The local names are toe wall, cut-off wall, grade control structure,
    # flume and riprap chute -- which is why searching for "concrete beam"
    # found nothing outside our own projects.
    ("conc_beam",           r"(?<!prestr )(?<!prestressed )concrete beams?\b|\btoe walls?\b|cut.?off walls?\b|"
                            r"grade control|\bflumes?\b|riprap chutes?|"
                            r"\bchannel (lining|liner|invert|bottom)\b"),
    # "Riprap" is three different pay items sharing one word, plus two
    # contaminants.  Measured on the 364 riprap rows actually in hand:
    #
    #   concrete riprap        CY  n=62  $624.00      <- 2.4x the stone prices
    #   grouted stone riprap   CY  n=35  $230.00
    #   dry / ungrouted stone  CY  n=14  $252.00
    #   stone, grouting unsaid CY  n=33  $267.44
    #   -- contaminants --
    #   riprap REMOVAL         SY  n=16  $ 30.50      <- demolition, not placement
    #   "grout for riprap"     CY  n=20  $443.50      <- the grout alone, no stone
    #
    # Pooled, the family returns $336/CY, which is wrong by about 46% in both
    # directions.  So concrete and stone must split.  Grouted vs dry stone
    # deliberately do NOT split: they sit within 16% of each other while
    # concrete sits 2.4x away, and three families of n=14-35 would make every
    # median noisier for no gain.  (Grouted reading cheaper than dry is not a
    # paradox -- where "grout for riprap" is its own pay item, the riprap line
    # covers only the stone.)  Thickness stays a feature in size_in, not a
    # family: it is a weaker axis than material.
    # `grout_additive` used to be declared HERE, which is why "grout for
    # riprap" worked and "grout for gabion mattress" did not -- this position
    # is ahead of the two riprap rules but behind gabion.  The rule now lives
    # above the whole material block; see the comment on it there.  The
    # "grout for riprap" contaminant measured in the table above is still
    # taken out of riprap_stone, by that rule.
    ("riprap_conc",         r"(rip ?rap|rock rip).{0,40}(concrete|conc\b)|"
                            r"(concrete|conc)\b.{0,40}(rip ?rap|rock rip)"),
    ("riprap_stone",        r"rip ?rap|rock rip"),
    ("retaining_wall",      r"retaining wall|modular block|cantilever"),
    # ---- paving ---------------------------------------------------------
    # Unit pavers (brick, concrete, stone) are hardscape paving, priced per
    # SF of paver field -- not masonry fascia, not miscellaneous concrete,
    # and never a surety bond (round 5; see bonds_insurance above).
    ("pavers",              r"\bpavers?\b|\bpavestones?\b|\bpaving\s+(?:stones?|bricks?|units?)\b|"
                            r"\bbrick\s+pav(?:ers?|ing)\b|\bunit\s+pav(?:ers?|ing)\b"),
    # BACKFILL SPLIT (round 5).  borrow_backfill held three different things:
    # cementitious backfill (flowable fill, CLSM, cement-stabilized backfill /
    # sand, TxDOT Item 401 FLOWABLE BACKFILL) at roughly $100-300/CY, soil
    # backfill / select fill at tens of dollars, and BORROW, earthwork at a
    # few dollars a CY.  Its CY cell came out at the flowable price: McAllen
    # Boeye's 663,848 CY "BORROW SITE EXCAVATION" (low bid $2.10/CY) was priced
    # at $314/CY, and Frisco Bayberry's wall backfill at $189 against $30.
    # Cementitious backfill now has its own family, borrow is embankment
    # earthwork (embankment_fill), and borrow_backfill keeps soil backfill and
    # select fill.  "Stabilized backfill" was subgrade_stab by its
    # `stabilized`; it is cement-stabilized backfill, not a stabilized subgrade.
    ("flowable_backfill",   r"^(?!.*\b(?:encase\w*|subgrade)\b)(?:.*?)(?:\bflowable\b|\bclsm\b|\bcontrolled\s+low\s+strength\b|"
                            r"\bcement\w*\s+(?:stabili[sz]ed|treated)\s+(?:sand|backfill|bkfl|fill|select\s+fill)\b|"
                            r"\bstabili[sz]ed\s+(?:sand\s+)?backfill\b|\bcement\s+sand\s+(?:backfill|slurry)\b|"
                            r"\bslurry\s+(?:back)?fill\b)"),
    # GEOTEXTILE (round 8, .29), a new family: filter / paving / weed-barrier fabric, geotextile,
    # poly moisture or vapour barrier sheeting -- a sheet laid under something, $1-5/SY.  "Paving
    # Fabric (Petromat)" (76,000 SY, bids $5), "HEAVY DUTY WEED BARRIER FILTER FABRIC" ($2.87),
    # "POLYSHEETING MOISTURE BARRIER" ($2) were `other` and priced from the catch-all SY cells at
    # $65-94/SY.  The fabric must be what the line is: not a riprap / gabion / rock / gravel / fence
    # line laid on or with fabric, nor fabric named after with / including / and.  Geogrid stays
    # subgrade_stab.
    ("geotextile",          r"^(?!.*\b(?:rip\s?rap|riprap|gabions?|mattress\w*|rock|stone|gravel|boulders?|granite|"
                            r"fence|fencing)\b)"
                            r"(?:(?!\b(?:with|w/|incl\w*|and|on|over|plus|under)\b).)*?"
                            r"\b(?:(?:filter|paving|geotextile|geo\s?textile|landscape|weed|stabiliz\w*|separation|"
                            r"drainage|woven|non\s?-?\s?woven)\s+fabric|geo\s?-?\s?text\w*|geo\s?fabric|petromat|"
                            r"weed\s+(?:barrier|block\w*)|(?:moisture|vapou?r)\s+(?:barrier|retarder)|"
                            r"poly\s?-?\s?sheet\w*|polyethylene\s+sheet\w*|visqueen|\d+\s+mil\s+(?:poly\w*|plastic))\b"),
    ("subgrade_stab",       r"\bsubgrade\b|stabilized|\blime\b|cement.{0,20}treat|geogrid|"
                            # (round 9) "Microcracking Pavement Base" (bids $0.85-1.03/SY, a roller pass
                            # over a cement-treated base) was `other` at $72/SY
                            r"\bmicro\s?-?\s?crack\w*|"
                            # (round 8, .29) full-depth reclamation, pulverizing / pulvermix, scarifying
                            # and remixing or reworking the existing base, cement treatment ("CEMENT TRT"),
                            # cement slurry stabilization and cement bought for the mixing: $3-30/SY
                            # (cement $200-340/TON), all `other` or asphalt_pavement, priced at $78-190/SY.
                            r"\bfull\s+depth\s+(?:asphalt\s+)?reclam\w*|\b(?:asphalt|pavement|roadway|road|street|base|"
                            r"treated)\s+reclam\w*|\breclam\w*\s+(?:of\s+)?(?:the\s+)?(?:existing\s+)?(?:asphalt|"
                            r"pavement|roadway|road|street|base)\b|\bfdr\b|\bpulver\w*|\bpulvi\w*|"
                            r"\bscarif\w*\b(?=.{0,60}\b(?:base|remix\w*|asphalt|subgrade|cement)\b)|"
                            r"\bremix\w*\b(?=.{0,40}\b(?:asphalt|base)\b)|\brework\w*\s+(?:and\s+scarif\w*\s+)?"
                            r"(?:the\s+)?(?:existing\s+)?(?:bs|base)\b|\bcement\s+trt\b|\bcement\s+slurry\s+stabil\w*|"
                            r"\bcement\s+for\s+(?:the\s+)?(?:mixing|stabil\w*)|^cement$"),
    ("embankment_fill",     r"\bborrow\b"),
    ("borrow_backfill",     r"\bbackfill\b|cement\s*stabilized\s*sand|select fill"),
    # TxDOT abbreviates flexible base "FL BS": "FL BS (CMP IN PLC)(TY D GR
    # 1-2)" -- compacted in place -- was storm_pipe by its `cmp` (60
    # descriptions, 2,402 rows) and "FL BS (RDWY DEL)" `other`; municipal
    # tabs write "Flexbase" as one word (round 3b).
    ("flex_base",           r"flex(ible)? base|\bflexbase\b|\bfl\s?bs\b|crushed stone base|"
                            # (round 8, .29) "8" CRUSHED CONCRETE" (bids $24.50/SY), "3" CRUSHED CONC."
                            # ($99/CY), "INSTALL UNIFORMLY 6" CRUSHED STONE" ($22/SY), "CRUSHED ROCK FOR
                            # PAVING REPAIR" were concrete_misc / `other` at $116-1,004.  The crushed
                            # material must be what the line places (not "... outside of crushed stone"),
                            # and not bedding, embedment, backfill, drains, filters, riprap, gabions or
                            # landscape rock.
                            r"^(?!.*\b(?:bedding|embedment|backfill\w*|bkfl|drain\w*|filter|gabions?|rip\s?rap|riprap|"
                            r"landscap\w*|decorative|river|boulders?|mulch|planting|beds?|pond|basket\w*)\b)"
                            r"(?!.*\b\d+(?:\s+\d+)?\s*in\s+(?:to\s+)?\d+(?:\s+\d+)?\s*in\s+crushed)"   # a gradation range
                            r"(?:\S+\s+){0,8}?(?<!\bof\s)(?<!\bwith\s)(?<!\band\s)"
                            r"crushed\s+(?:concrete|conc|limestone|stone|rock|aggregate)\b"),
    ("conc_pavement",       r"concrete (street )?pav(ement|ing)|reinforced concrete pav|alley pavement|street pav|class .{0,6}p1|"
                            # (round 8, .29) "12" REINFORCED CONCRETE ROADWAY PAVEMENT (4,000 PSI)" (72,779
                            # SY), "RC PAVEMENT CLASS C 3,600 PSI 8 IN ROADWAY", "6" Concrete Panel
                            # Replacement (Full Depth Repair)" were concrete_misc / `other`.
                            r"\bconcrete\s+(?:roadway|road|street|alley|parking|drive\s+lane)\s+pav\w*|"
                            r"\b(?:rc|r\s+c|pcc|p\s+c\s+c)\s+pav(?:ement|ing)\b|"
                            r"\b(?:concrete|pavement|pvmt)\s+(?:pavement\s+)?panels?\b(?:\s+\w+){0,2}?\s+replac\w*|"
                            r"\bpanel\s+replac\w*(?=.{0,60}\b(?:concrete|pavement|full\s+depth)\b)"),
    # ---- pipe end structures -------------------------------------------
    # A safety end treatment, a headwall and a wingwall are THREE different
    # pay items, and not one of them is a pipe or an inlet.  All three were
    # invisible in the price reference, each for a different reason:
    #   * there was no `headwall` family at all -- `headwall` was only a token
    #     inside the inlet_structure pattern, so 3,469 placement rows were
    #     filed as inlets;
    #   * storm_pipe's \brcp\b claimed 8,099 "SET (TY II)(24 IN)(RCP)(6:1)(P)"
    #     rows, i.e. the family was being decided by the MATERIAL token rather
    #     than by the product;
    #   * bare "WINGWALL (PW-1)(HW= 8 FT)" and the TY I box SETs name neither
    #     a pipe nor an inlet, so 4,924 + 1,632 rows fell through to `other`
    #     and were discarded unpriced.
    #
    # MEASURED on master_panel.csv under the price_reference gate (external,
    # competitive, construction; letting medians, then their median, as
    # build_master builds price_reference), holding unit AND size bucket fixed
    # so the only variable is the product:
    #       size       headwall           SET              ratio
    #       13-19 in   $ 4,050 (np  30)   $1,050 (np 229)  3.9x
    #       19-25 in   $ 5,625 (np  90)   $1,500 (np 251)  3.8x
    #       25-37 in   $ 7,906 (np 113)   $3,294 (np 192)  2.4x
    #       37+  in    $12,850 (np 107)   $6,100 (np  74)  2.1x
    # 2.1-3.9x apart with 30-251 projects behind every cell, so these must NOT
    # share a family: folding them together would repeat exactly the error the
    # riprap split fixed.  A headwall is cast in place; a SET is a precast
    # sloped end with safety pipe runners.  Wingwall sits 1.34x off headwall
    # at EA ($23,000 over 238 projects vs $17,209 over 11) and its price is
    # cleanly monotone in the HW= height the description carries -- $8,100 at
    # 3 ft rising to $92,500 at 14 ft, 12+ projects at every height -- which
    # is what says it is a real pay item and not a ragbag.  That same 11x span
    # is INSIDE one `wingwall EA` cell, because extract_size_in reads a pipe
    # diameter in inches and these items give a structure height in feet, so
    # the cell is not yet a flat unit price.  Do NOT fix that by mapping HW=
    # feet into size_in: size_in means pipe diameter, and an 8 ft tall
    # wingwall is not a 96 in pipe.  The same caveat applies to the unsized
    # `safety_end_treatment EA` cell (TY I box SETs, $5,500 at S=3/HW=2 to
    # $25,400 at S=10/HW=10, 4.6x).
    #
    # ORDER.  The block sits AFTER every demolition rule, so "REMOV STR
    # (HEADWALL)" (1,128 panel rows) and "REMOV STR (SET)" (1,328) keep
    # landing in demo_utility -- removal is priced nothing like placement --
    # and BEFORE inlet_structure, which used to own the word `headwall`, and
    # storm_pipe.  It also sits BEFORE asphalt_pavement, whose `type [bd]\b`
    # (TxDOT HMA types B and D) claimed every "TYPE B HEADWALL" -- 17 panel
    # rows, 23 in line_items -- while this block sat down below `manhole`.
    # Moving it up past driveway, barrier_free_ramp, pavement_marking,
    # encasement and manhole changes nothing else: none of them matched a
    # single end-structure description.  Rules ABOVE the block still win,
    # and the 16 rows that mention a headwall but are claimed by one of them
    # (riprap_conc 3, riprap_stone 3, conc_beam 3, gabion_wall 5,
    # site_prep_clearing 2) are composite lines -- riprap or an apron AT a
    # headwall, a toe wall, a fused junction-box line, clearing -- left where
    # they are rather than lifting the block above the erosion rules.
    #
    # Measured over every description in master_panel.csv, the block moves
    # 18,330 panel rows out of the families they had at the 2026-11-18 20:24
    # build: storm_pipe 8,103, other 4,930 + 1,676, inlet_structure 3,475,
    # concrete_misc 129, asphalt_pavement 17.  None is a removal.  14 are not
    # strictly the structure itself -- a pipe connection to an existing
    # headwall (5, EA), a channel slab at one (4, SY), a washout repair at
    # one (3, LS), a fence on one (2, LF) -- and only the first sits in an
    # EA cell.  The one removal description the block used to catch,
    # Garland's "HEADWALLS & WING WALLS REMOVE & DISPOSE" (3 rows), now goes
    # to demo_structure; see the `walls?` there.
    #
    # safety_end_treatment is tested BEFORE headwall because "SLOPING HEADWALL
    # (SET)(TY II)(42 IN)" names both and the SET designation is the specific
    # one.  The same holds when the TxDOT standard is named in place of the
    # word: "TYPE SETP-CD HEADWALL" and "SLOPING HEADWALL (PSET-SP)" are safety
    # end treatments by standard (35 rows in all reach SET this way rather
    # than headwall).  headwall precedes wingwall so a combined "Reinforced
    # Concrete Headwall/Wingwall" lands on the primary element.
    #
    # The SET pattern anchors on `set ty`, the SETP/SETB/PSET standard codes
    # and a size-then-SET ending ("18" SET", "30" 4:1 SET", "4'X3' 4:1 SET")
    # rather than a bare \bset\b ON PURPOSE: norm_desc strips parentheses, so
    # "SET (TY II) (24 IN)" arrives as "set ty ii 24 in", and a loose rule
    # would also swallow "VIDEO IMAGING AND RADAR SET-UP SYS" (14 rows),
    # "VIVDS SET-UP SYSTEM" (7), quick/rapid-set concrete (13) and "SET REMOVE
    # REINSTALL" (8).  `ty(pe)?(i{1,2})?` takes the unspaced "SET (TYI)";
    # `\bsafety end` with no tail takes "SAFETY ENDWALL" and the misspelt
    # "SAFETY END TYREATMENT".  wingwall takes the plural: "CL C CONC
    # (WINGWALLS)" is CY concrete for that element, exactly as "CLASS C
    # CONCRETE HEADWALL" already was under headwall.  Together these widenings
    # bring 109 more panel rows into the block -- SET 48 out of other and
    # storm_pipe, wingwall 61 out of concrete_misc and other -- and send the
    # 24 SETP-CD / PSET-SP rows from headwall to SET.  Checked over every panel
    # and line_items description: 0 false positives.
    ("safety_end_treatment", r"\bsafety end|sloped? end treat|"
                             r"\bsets?\s+ty(pe)?(i{1,2})?\b|\bset[pb]\s*[cp]d\b|"
                             r"\bpset\s*s[cp]\b|\bsets?\s*pd\b|"
                             r"\b(\d+ in|\d+ 1|x\d+)\s+sets?$"),
    ("headwall",            r"head\s*wall|\bhdwl\b"),     # HDWL: "Parallel Hdwl" (round 3b)
    ("wingwall",            r"\bwing\s*walls?\b|"
                            # (round 9) TxDOT box-culvert end treatments named only by their standard:
                            # "TxDOT FW-S (2-8'x5') (4:1) (HW=10')" (bids $72,000 each) was `other` at $870
                            r"\b(?:ch\s+)?(?:fw|pw|sw)\s+(?:0|s|1|15|30|45)\b(?=.{0,40}\bhw\b)"),
    # RAILING (round 6, .27): a pedestrian / bridge rail or handrail is
    # metalwork priced at $100-400/LF.  It had no family: "Pedestrian
    # Handrail" and "Railing (Type C411-Mod)" were `other` (priced $14-17/LF
    # against $156-260), "Pedestrian Rail (Trail)" sidewalk, "Pedestrian Handrail
    # Type B" asphalt_pavement (by "type b"), and TxDOT's "RAIL (TY T223)" and
    # the like fence (4,326 rows, $120/LF), where they also lifted farm fence:
    # Mesquite's "Temporary 5-Strand Wire Fence" ($5.35-25/LF) was priced at
    # $60.  Placed after guardrail, the removals, painting and retaining_wall;
    # not a railroad, a rail track or kit, a fence that names its rails, a
    # rail's foundation, or work done FOR a rail ("thickened edge for ped.
    # rail").
    # cleaning / water-blasting and painting an EXISTING rail is a coating
    # item ("Existing Bridge Pedestrian Rail Cleaning and Painting (System
    # 1-A)", "Water Blast Existing Bridge Rail Paint (TxDOT Item 446)"),
    # like the "(re)paint" lines above.
    ("painting",            r"^(?!.*\b(?:install\w*|furnish\w*|new|construct\w*|replac\w*|repair\w*)\b)"
                            r".*\b(?:rails?|railings?|handrails?)\b.{0,40}\b(?:paint\w*|coatings?)\b"),
    ("railing",             r"^(?!.*\b(?:rail\s?roads?|railways?|light\s+rail|foundations?|footings?|fenc\w*)\b)"
                            r"(?!.*\brails?\s+(?:track\w*|crossings?|spurs?|kits?)\b)"
                            r"(?!.*\bfor\s+(?:the\s+)?(?:\w+\s+){0,2}?(?:hand\s?)?rail\w*)(?!.*\bboardwalks?\b)"
                            r".*(?:\bhand\s?-?\s?rail\w*|\brailings?\b|"
                            r"\b(?:ped\w*|bridge|brdg|metal|steel|aluminum|alum|pipe|safety|trail|bicycle|bike|"
                            r"combination|comb)\s+rails?\b|^rails?\b|\brails?\s+(?:ty|type)\b)"),
    # (round 3b) "asphalt repair / patch / street" are asphalt work; HMA
    # "type B / D" is not a ramp's type ("Construct ADA Ramp, Type D").
    # (round 9) stone veneer is masonry ("Stone Veneer (ST-1/1A)", bids $33-77/SF, was `other` at $16, and
    # "Stone Veneer Type B 3" Cast Stone Veneer" asphalt_pavement by its "Type B"); a veneered retaining
    # wall or headwall keeps its structure's family (matched above)
    ("masonry_fascia",      r"\bstone\s+veneer\b|\bveneer\s+stone\b"),
    # (round 9) blasting and recoating a tank or steel is the coating trade: "Abrasive Blast Clean Exterior
    # (SSPC-SP6) ... Recoat Exterior of Tank" (LS, bids $296k) was `other` at $20k; not graffiti removal
    ("painting",            r"^(?!.*\bgraffiti\b).*(?:\babrasive\s+blast\w*|\bblast\w*\s+(?:clean\w*|surface)|"
                            r"\brecoat\w*\b)"),
    ("asphalt_pavement",    r"asphalt(ic)?\b.{0,25}\b(pav|overlay|surface|base|course|repair|patch\w*|street)|hmac|hot mix|"
                            r"\bmill\w*\b.{0,40}overlay|(?<!ramp )type [bd]\b|"
                            r"\bachm\b|\bhma\b|\bsmas?\b|"   # thin applications: surface_treatment (.24c)
                            # (round 8, .29) TxDOT "SP MIXES SP-C PG64-22" / "SUPERPAVE MIXTURES" (TON),
                            # "INTERSECTIONS (ACP)", "TURNOUTS (ACP)", "FLEXIBLE PAVEMENT STRUCTURE REPAIR
                            # (12")" and "POTHOLE REPAIR" were `other` (6,900 rows in the other|SY and
                            # other|TON cells); a driveway keeps driveway, a pothole to locate a utility
                            # is no repair.
                            r"\basphalt(?:ic)?\s+(?:transition|material\s+for|leveling|level\s+up)\b|"   # round 8
                            r"\bsp\s+mix\w*|\bsuperpave\b|^(?!.*\bdriveways?\b).*\b(?:intersections?|turnouts?)\s+acp\b|"
                            r"\bflex\w*\s+pav\w*\s+(?:str\w*\s+)?repair\w*|"
                            r"\bpot\s?holes?\s+(?:repair\w*|patch\w*)|\b(?:repair\w*|patch\w*)\s+(?:of\s+)?pot\s?holes?\b"),
    ("driveway",            r"driveway|\bdrive\s?approach"),       # round 3b: drive approach
    # Plural ramps (round 3b): TxDOT's "CURB RAMPS (TY 7)" was curb_gutter by
    # its `curb` (31 descriptions, 6,482 rows).  A bare plural is not taken:
    # "DEBRIS REMOVAL (ENTRANCE/EXIT RAMPS)" is a highway ramp.
    ("barrier_free_ramp",   r"barrier free ramp|\bada ramps?\b|truncated dome|detectable warning|\bramp\b|"
                            r"\b(?:curb|ada|accessible|pedestrian|wheelchair|handicap\w*|type\s+\w+)\s+ramps\b|^ramps\b"),
    ("pavement_marking",    r"marking|striping|button|reflective"),
    # ---- utilities ------------------------------------------------------
    # TRENCHLESS (round 6, .27): a carrier pipe or conduit put in by
    # horizontal directional drilling, boring, jack-and-bore, auger boring,
    # microtunnelling or "trenchless method" is a crossing priced per LF by
    # diameter, like the "other than open cut" and "bore" lines this family
    # already holds -- not open-cut pipe and not `other`.  Aubrey FM 428's
    # "Furnish & Install 18-Inch PVC Force Main Pipe by Horizontal Directional
    # Drilling" (8,133 LF, bid $185/LF) was `other` and priced at $6.50/LF;
    # Frisco's "24" Fusible PVC (AWWA C900, DR-18) Pipe by Directional Drill"
    # (1,105 LF, $800-1,030) water_pipe at $372; "42" Steel Casing by
    # Trenchless Construction" `other`.  A service line by bore stays a
    # service, and a soil / test boring is not a crossing.
    ("encasement",          r"encasement|\bbore\b|other than open cut|tunnel|"
                            r"^(?!.*\bservices?\b)(?!.*\b(?:box(?:es)?|rcbc?s?|cbc|sbc|mbc)\b)"
                            r"(?!.*\b(?:\d+\s?tb|tb|gb|seagate|ssd|nas|server|storage|raid)\b)(?!.*\b(?:soil|geotech\w*|test)\s+bor\w*)"
                            r".*(?:\bdirection(?:al|ally)?\s+(?:drill\w*|bor\w*)|\bhdd\b|\btrenchless\b|"
                            r"\bjack(?:ed|ing)?\s+(?:and\s+)?bor\w*|\bauger\s+bor\w*|\bmicro\s?-?\s?tunnel\w*|"
                            r"\bpipe\s+jack\w*|\b(?:by|via|using)\s+(?:the\s+)?(?:bor(?:e|ing|ed)|jack\w*)\b|\bbored\b|"
                            r"\bcasing\s+(?:and\s+)?bor\w*|\bboring\s+(?:under|beneath|across)\b)"),
    # EXTRA DEPTH of a manhole is priced per vertical foot (or per EA of one
    # foot) at a few hundred dollars, not as a manhole: Midlothian's "Extra
    # Depth" EA was priced at $16.6k against $450 (round 5).  The extra-depth
    # words must open the item (within the first six words), so a merged row whose text
    # runs "... Manhole (8 ft Deep or less) Extra Depth for ..." stays a
    # manhole (it has six words before them).
    ("manhole_extra_depth", r"^(?=.*\b(?:manholes?|mh|mhs|diameter|dia)\b)"
                            r"(?:\S+\s+){0,5}?(?:extra|additional|addl|add l|excess)\s+"
                            r"(?:vertical\s+)?(?:depth|f(?:oo|ee)t|v\s?f)\b"),
    ("manhole",             r"manhole|\bmh\b|"          # MH (round 3b)
                            # (round 9) "4' Dia. SSMH, Furnish & Install 5' Dia. SSMH" (bids $12,000) was
                            # `other` at $965; a pad / collar / apron AT a manhole is not one
                            r"^(?!.*\b(?:pads?|slabs?|collars?|aprons?|rings?)\b).*\bs[sd]?mh\b"),
    # The pipe end structures (safety_end_treatment, headwall, wingwall) are
    # NOT here any more: they sit above asphalt_pavement -- see the block there.
    # `headwall` removed from this pattern -- it now has its own family above.
    # `flume` is dead here: conc_beam's \bflumes?\b is matched many rules
    # earlier, so no row has ever reached inlet_structure on that word.
    ("inlet_structure",     r"inlet|junction box|grate|catch basin|flume|"
                            r"\barea\s+drains?\b"),   # (round 9) "5'x5' Area Drain" (bids $4,650) was `other`
    # VALVE vs ASSEMBLY (round 8, .29): valve_hydrant held three different things in one cell set --
    # an in-line valve priced by its diameter ($2,700 at 8", $20,000 at 16"), an air-release / air-
    # vacuum or blow-off ASSEMBLY ($10,000-60,000 at 1-8", with its vault or manhole), and a FIRE
    # HYDRANT assembly ($5,000-12,000, whose 6" lead / gate valve is no size of the item).  So a 3"
    # combination air valve assembly was priced from small gate valves ($1,574 against $18,390), a 6"
    # one from 8" gate valves ($2,917 against $60,320), and a hydrant "with 6" gate valve" at $2,227
    # against $9,000.  The two assemblies get families of their own; a hydrant carries no size
    # (extract_size_in).  Not: removal, relocation or adjustment of them (matched above), a hydrant
    # meter, marker, extension or lead pipe, bollards around one, a valve box alone.
    ("valve_assembly",      r"^(?!.*\b(?:remov\w*|abandon\w*|relocat\w*|adjust\w*|salvag\w*|demolition|demo|"
                            r"bollards?|markers?)\b)"
                            r".*(?:\b(?:combination\s+)?air\s+(?:release|relief|vac\w*|valves?)\b|\barvs?\b|\bcarv\b|"
                            r"\bblow\s?-?\s?off\b|\bflush(?:ing)?\s+(?:valve|hydrant|assembl\w*|point|station)s?\b)"),
    ("fire_hydrant",        r"^(?!.*\b(?:remov\w*|abandon\w*|relocat\w*|adjust\w*|salvag\w*|meters?|markers?|"
                            r"flushing|flush|paint\w*|extensions?)\b)"
                            r"(?!.*\b(?:pvc|c\s?900|dip|ductile)\b.*\bhydrant\s+leads?\b)"
                            r".*\b(?:fire\s+)?hydrants?\b"),
    ("valve_hydrant",       r"valve|hydrant|\barvs?\b"),     # ARV = air release valve (round 3b)
    ("water_service",       r"water service|water meter|water\s?line\s+service"),   # round 3b
    ("sewer_service",       r"sewer service|service conn|clean\s*out"),
    # "... Pipe and Fittings" is the PIPE, priced per LF with its fittings
    # (round 5): "Furnish & Install 12" Pipe C900 DR-18 PVC Pipe and Fittings"
    # (2,626 LF) and Frisco Research Rd's "30" AWWA C900, PVC Pipe (WH DI
    # Fittings)" (1,505 LF, $400/LF) were pipe_fittings.
    ("pipe_fittings",       r"^(?!.*\b(?:pipe|piping|main|line|waterline|sewer)s?\s+(?:and|with|wh|w|w/|incl\w*|including)\s+"
                            r"(?:all\s+|associated\s+|related\s+|necessary\s+|required\s+)?(?:\w+\s+){0,2}?fittings?\b)"
                            r"(?!.*\b\d+\s*in\s+(?:\w+\s+){0,5}?(?:pipe|piping|main|line|waterline)s?\s+fittings?\b)"   # round 8
                            r".*?(?:\btee\b|\bbend\b|\bfitting|\bcoupling\b|\bsleeve\b|\bcap\b.{0,12}\bpipe\b)"),
    # A box culvert is not a pipe: it is priced by span x rise in feet, not
    # by a diameter (item_specs.py reads both).  The abbreviations RCB /
    # RCBC / CBC / SBC / MBC were `other` -- "462 - 6'x1.5' RCB (CIP WITH
    # CLASS S TOP SLAB)" (Tarrant F2026123, about $600/LF) among them --
    # TxDOT's "CONC BOX CULV (5 FT X 3 FT)" was concrete_misc (6,399 rows),
    # and only the spelled-out "box culvert" reached storm_pipe.  One family
    # now holds all 331 descriptions (7,433 rows, 389 lettings).  A box
    # connection, end cap or extension is box work too; when a pipe is named
    # FIRST ("Connect 24" RCP to box culvert", "STORM SEWER CLEAN (BOX
    # CULV)") the item stays storm_pipe -- see _family_of.  (round 3b)
    ("box_culvert",         r"\b(?:rcbc?s?|cbc|sbc|mbc)\b|\bbox(?:es)?\s+culv\w*|"
                            r"\b(?:reinforced\s+)?concrete\s+box(?:es)?\b(?!\s+(?:inlet|junction|vault|meter|valve|beams?))|"
                            r"\bprecast\s+box(?:es)?\b(?!\s+(?:inlet|junction|vault|meter|valve))|"
                            r"\bbox\s+section\b"),
    # (round 3b) "18-inch Class III Reinforced Concrete Pipe" spelled out was
    # concrete_misc (115 descriptions, 1,291 rows); "storm water pipe" was
    # water_pipe; "CMP IN PLC" is compacted in place, not corrugated pipe.
    # "R.C.P." reaches norm_desc as "r c p" (round 5: Edinburg Brennaleen's
    # 24" and 18" R.C.P. were `other`).
    ("storm_pipe",          r"\bpipe\s+under\s?drains?\b|\bunder\s?drains?\s+pipe\b|"   # (round 9) TxDOT
                            r"\b\d+\s*in\s+(?:\w+\s+){0,2}?under\s?drains?\b|^under\s?drains?\b|"     # "PIPE UNDERDRAINS"
                            r"\brcp\b|\br c p\b|\br c pipe\b|storm (sewer|drain|pipe)|\bstorm\s?water\s+(?:pipe\w*|lines?|drains?|sewers?|conduits?)\b|"
                            r"polypropylene|\bcmp\b(?!\s+in\s+pl)|\bhp\s+storm\b|"   # (round 8) "24-Inch HP Storm"
                            r"\b(?:reinforced\s+)?concrete\s+(?:storm\s+(?:drain\s+|sewer\s+)?)?(?:culvert\s+)?pipes?\b"),
    # Garland writes "WASTEWATER 8 IN PVC OPEN CUT" and "WATER 12 IN PVC", i.e.
    # the service plus a size plus a material, with no word "pipe" at all.
    # `sdr` is a pipe class, not a service: "8" SDR-14 CLASS 200 PVC WATER"
    # is a water line (round 3b).
    # (round 6, .27) a FORCE MAIN is pressure sewer: "Furnish & Install 18-Inch
    # PVC Force Main Pipe by Open Cut" and "8" HDPE Force Main" were `other`,
    # TxDOT's "24" C-905 DR 18 PVC Force Main" and "... WW FM ..." water_pipe.
    ("sanitary_pipe",       r"sanitary sewer|san swr|san sewer|\bsdr\b(?!.*(?<!waste )(?<!storm )\bwater\b)|"
                            r"\bwastewater\b.{0,28}(pvc|dip|pipe|line|main|\d+\s*in)|"
                            r"\bforce\s?mains?\b|\bww\s+fm\b|"
                            r"(?<!storm )\b(?:pvc|hdpe|dip|vcp|pp)\s+(?:gravity\s+)?sewer\b(?!\s+(?:laterals?|services?))"),   # (round 8) "12 in PVC sewer"
    # (round 3b) "waterline" / "watermain" as one word (34 descriptions were
    # `other`, e.g. Mesquite 24-7401's 11,150 LF "Replace Existing Waterline
    # with 8" Waterline"), "16" DIP WATER", and never "storm water pipe".
    # (round 5) the noun must end there: "Furnish, Install, Fertilize, Water &
    # Maintain Solid Sod" (Rockwall, 11,788 SY) was water_pipe by "water
    # main(tain)" and priced at $117/SY against $15.70.
    ("water_pipe",          r"(?<!storm )(?<!storm)water\s?(?:pipe(?:lines?|s)?|piping|lines?|mains?)\b|\bdi\s+pipe\b|\b(?:pvc|dip|hdpe|c900|ductile iron)\s+water\b|\bdr.?18\b|\bc900\b|ductile iron|"
                            r"\bwater\b.{0,28}(pvc|dip|\d+\s*in)"),
    # (round 6, .27) cleaning or resealing the joints of a slab is joint work:
    # Grand Prairie Pollock Place's "CLEAN AND RESEAL JOINTS IN CONCRETE SLOPE
    # PROTECTION" (1,101 LF, bid $4-25) and "CLEAN VEGETATION FROM JOINTS ..."
    # were concrete_misc, priced at $237 and $273/LF.
    ("conc_joints",         r"butt joint|street header|joint seal|expansion joint|"
                            r"\b(?:re)?seal\w*\s+(?:\w+\s+){0,2}?joints?\b|"
                            r"\bclean\w*\s+(?:and\s+(?:re)?seal\w*\s+)?(?:\w+\s+){0,2}?joints?\b"),
    # ---- site / other ---------------------------------------------------
    # illuminat\w* plus the archive's own abbreviations: 5,791 rows of
    # "ILLUM FND TY A" / "RDWY ILL ASS TY 10" were in `other`.
    # (round 3b) plus the luminaire / fixture on its own ("REPLACE LUMINAIRE
    # W/LED (250W EQ)", 115 descriptions were `other`), high-mast work,
    # "streetlight" and "pullbox" as one word.  Assemblies: lighting_assembly.
    ("electrical_lighting", r"illuminat\w*|\billum\b|rdwy ill|street\s?lights?|\bcondt\b|conduit|condr|conductor|\belec\b|electrical|ground box|pull\s?box|elc srv|"
                            r"\bluminaires?\b|\blight(?:ing)?\s+fixtures?\b|\bled\s+(?:light(?:ing)?\s+)?fixtures?\b|"
                            r"\bhi(?:gh)?\s?m(?:a)?st\b"),
    ("curb_gutter",         r"curb (and|&) gutter|integral.{0,20}curb|\bcurb\b"),
    # (round 12, .33) a WALL named after the sidewalk or trail it stands beside is a retaining wall: "CONCRETE
    # SIDEWALK WALL" (McKinney, CY; Frisco Dominion Creek Trail Repair, 40 CY), "Construct 6" Thick Sidewalk
    # Wall (Height Varies) (w/ 2" form liner)" (Frisco Legacy Dr, 2,339 SF), "TxDOT TY C2 Sidewalk Wall w/
    # Form Liner", "Concrete Trail Wall (Class F)", "Construct sidewalk retaining (variable height) up to 36
    # inches" were sidewalk.  "Concrete sidewalk WITH wall" (TxDOT item 531) names the sidewalk first and stays
    # sidewalk, as "retaining wall with integral sidewalk" stays retaining_wall; a seat wall, a veneer, a
    # screen or parapet wall and a curb wall are not retaining walls.
    ("retaining_wall",      r"^(?!.*\b(?:seat|veneer|screen\w*|parapet\w*|curb\w*)\b)"
                            r".*\b(?:sidewalks?|trails?)\s+(?:retaining\b|walls?\b)"),
    ("sidewalk",            _PEDWAY_YIELD + r".*?(?:sidewalk|lead walk|concrete steps|"   # (round 12) yield
                            r"^(?!.*\b(?:sod\w*|seed\w*|hydromulch\w*|mulch\w*|turf\w*|irrigat\w*)\b).*\btrail\b)"),   # (round 8)
    ("fence",               r"fence|fencing|\brail\b|\bgates?\b"),     # fencing, gates (round 3b)
    ("masonry_fascia",      r"cultured stone|fascia|masonry|brick"),
    # (round 6, .27) bed / soil preparation for turf or planting is
    # landscape soil work: Mesquite 22-6351's "Turf Bed Preparation (Labor)",
    # 280,000 SF bid at $0.05-0.25, was `other` and priced at $28.34/SF.
    ("seeding_sod",         r"\bsod\b|sodding|hydromulch|seeding|turf establish|topsoil|top soil|"
                            r"vegetative watering|broadcast seed|cellulose fiber mulch|\bseed\b|"
                            r"\bmulch\b|\bfertiliz|\bbed\s+prep\w*|\bsoil\s+prep\w*|"
                            # (round 8, .29) "HYDRAMULCH (TCE, SE) (PKWY)" (107,057 SY, bids $1.19) and
                            # "Revegetation" were `other` at $73-90/SY; so were "Restoration of Parkways and
                            # Yards (No Irrigation)", "Restore parkways, medians and disturbed areas",
                            # "Furnish, Install, Water & Establish Vegetation", "Turfgrass Planting".
                            r"\bhydr[ao]\s?-?\s?mulch\w*|\breveg\w*|\bturf\s?grass\b|"
                            r"\bcompost\b(?!.*\b(?:socks?|logs?|berms?|filter\w*|blankets?)\b)|\bplant(?:ing)?\s+(?:bed\s+)?(?:soil|mix)\b|"
                            r"\b(?:soil|bed)\s+(?:mix|amend\w*)\b|"
                            r"\bestablish\w*\s+(?:of\s+)?(?:\w+\s+){0,2}?(?:vegetation|turf|grass\w*)\b|"
                            r"\bvegetat\w*\s+establish\w*|"
                            r"^(?!.*\b(?:sprinkler\w*|pavement|paving|sidewalks?|curbs?|driveways?|fenc\w*|walls?|"
                            r"pipes?|mains?|lines?|services?)\b)(?!.*(?<!\bno\s)\birrigat\w*)(?:.*\brestor\w*\s+(?:of\s+)?"
                            r"(?:the\s+)?(?:\w+\s+){0,3}?(?:parkways?|yards?|lawns?|disturbed|grass\w*|turf)\b|"
                            r".*\b(?:parkways?|yards?|lawns?)\s+(?:and\s+\w+\s+)?restor\w*)"),
    # IRRIGATION (round 6, .27): an irrigation system, temporary irrigation,
    # drip / spray irrigation or an irrigation service had no family and was
    # `other` (about 1,600 rows: 92 city lettings at LS, 30 at EA, 13 at SF;
    # TxDOT "IRRIGATION SYSTEM" LS and "... OPER AND MAINT" MO), where it set
    # the catch-all cells: Mesquite 22-6351's "Temporary Irrigation", 280,000
    # SF bid at $0.17-0.75, was priced from other|SF at $28.34.  Placed after
    # the utility and electrical families, so an irrigation valve, meter,
    # conduit, sleeve, bore or allowance stays where it was; "no irrigation"
    # is not one.
    ("irrigation",          r"^(?!.*\bno\s+irrigat\w*)"
                            r"(?!.*\b(?:under|beneath|across|cross\w*|protect\w*|around)\s+(?:the\s+)?(?:existing\s+|ex\s+)?irrigat\w*)"
                            r"(?!.*\b(?:fire|dry\s+pipe|wet\s+pipe|buildings?|risers?|trees?|conflict|"
                            r"demolition|demolish\w*|demo)\b)(?!.*\blandscap\w*\s+maint\w*)"
                            r"(?=.*\b(?:irrigat\w*|sprinkler\s+systems?)\b)"),
    # GRADING (fine / finish / final / rough / site grading, regrading) is
    # earth shaping priced in cents per SY, or per AC / STA (round 5): Corpus
    # Christi La Volla Creek's "FINE GRADING (POND AND SITE)", 373,000 SY at a
    # $0.17 low bid, was `other` and priced from the other|SY cell at $80.91.
    # Not when the line also excavates, fills or backfills (those rules,
    # below, keep it).
    # (round 6, .27) Stream-restoration shaping -- "Riffle Micro-Grading"
    # (Celina Ousley Park, $35-450/SY), pools, vanes, J-hooks, weirs -- is a
    # specialty structure, not cents-per-SY grading: it was one of the two
    # DFW lettings in grading|SY and set the $163/SY Azle's 770 SY of "Site
    # grading" (bid $11-25) was priced at.  A grading VERB on a ditch, swale,
    # channel, slope or berm ("Grade drainage swale and construct berm",
    # "Grade Ditch along Reagan Road", 19 LF rows in `other`) is grading.
    ("grading",             r"^(?!.*\b(?:excavat\w*|embankment|borrow|backfill\w*|fill|adjust\w*)\b)"
                            r"(?!.*\bto\s+(?:the\s+)?(?:finish\w*|final|existing)\s+grade\b)"
                            r"(?!.*\b(?:riffles?|micro\s?-?\s?grad\w*|pools?|thalweg|j\s?-?\s?hooks?|"
                            r"(?:rock|cross)\s+vanes?|weirs?)\b)"
                            r"(?:.*\bgrading\b|(?:\S+\s+){0,2}?(?:fine|finish(?:ed)?|final|rough|precision)\s+grade\b|"
                            r".*\bre\s?grad(?:e|ed|ing)\b|"
                            r"^(?:\S+\s+)?grade\s+(?:and\s+\w+\s+)?(?:the\s+)?(?:existing\s+|ex\s+|new\s+|proposed\s+)?"
                            r"(?:\w+\s+)?(?:ditch\w*|swales?|channels?|slopes?|berms?|site|areas?|shoulders?|"
                            r"parkways?|lots?|pads?|banks?)\b)"),
    ("excavation",          r"excavation|excavate"),
    ("embankment_fill",     r"\bfill\b|embankment|"
                            r"^import\s+and\s+place\b(?!.*\b(?:sod|topsoil|hmac|asphalt|concrete)\b)"),   # (round 9)
    # (round 12, .33) EARTHWORK said in one word is excavation: "EARTHWORK (NET CUT)" (32 rows, CY), "Earthwork"
    # (LS), "General Site Earthwork - Cut", "TRAIL EARTHWORK" were `other` (or sidewalk); a line that names
    # fill or embankment has already been taken by embankment_fill above.
    ("excavation",          r"\bearth\s?works?\b"),
    # Removing concrete is demolition even when the noun comes first
    # ("Concrete Alley Removal", "#0-5 Remove 6" to 8" thick reinforced
    # concrete alley"); without this it fell to concrete_misc below and was
    # priced as placement -- 41 descriptions (round 3b).  Not when anything
    # is also built or maintained.
    ("demo_other",          r"^(?!.*\b(?:install\w*|construct\w*|furnish\w*|maint\w*|plac\w*|pour\w*|"
                            r"build\w*|replac\w*|set\s?up|reinstall\w*)\b)(?=.*\bconcrete\b)"
                            r".*\b(?:remov\w*|demolish\w*|demolition|dispos\w*)\b"),
    # BRIDGE CONCRETE (round 8, .29), a new family split out of concrete_misc (and `other`):
    # prestressed girders / slab beams ($150-300/LF), class-C concrete for abutments, caps, columns,
    # bents and footings ($900-2,500/CY), HPC bridge deck slabs ($23-38/SF), approach slabs.  They
    # made concrete_misc's LF cell a girder price ($150-220/LF), at which a city's "CONCRETE FOOTING"
    # (bids $100/LF) or "Reinforced Concrete Header" ($25/LF) was priced.  A repair or removal of
    # them is not this.
    ("bridge_concrete",     r"^(?!.*\b(?:remov\w*|demolish\w*|demolition|demo|dispos\w*|repair\w*|repr|rep)\b)"
                            r"(?:.*\bprestr\w*\s+(?:concrete\s+)?(?:i\s?-?\s?)?(?:girders?|slab\s+beams?|box\s+beams?|"
                            r"x\s?-?\s?beams?|u\s?-?\s?beams?|beams?)\b|"
                            r".*\bgirders?\b.{0,12}\btx\s?\d{2}\b|.*\btx\s?\d{2}\b.{0,12}\bgirders?\b|"
                            r".*\bclass\s+[a-z]{1,2}\s+concrete\s+(?:abut\w*|caps?|columns?|bents?|piers?|footings?|decks?|"
                            r"slabs?)\b|"
                            r".*\breinforced\s+concrete\s+slab\b.{0,25}\b(?:hpc|bridge|slab\s+beam|box\s+beam|extend\w*)\b|"
                            r".*\bconcrete\s+slab\b.{0,10}\bhpc\b|.*\bapproach\s+slabs?\b)"),
    ("concrete_misc",       r"concrete"),
]
FAMILY_RULES = [(n, re.compile(p, re.I)) for n, p in FAMILY_RULES]

MATERIAL_RE = re.compile(r"\b(rcp|pvc|dip|hdpe|ductile iron|c900|sdr\s*\d+|cmp|frp)\b", re.I)


def _first_rule(text):
    """(family, match) of the first FAMILY_RULES pattern found in `text`, or
    (None, None) when none is."""
    for name, rx in FAMILY_RULES:
        m = rx.search(text)
        if m:
            return name, m
    return None, None


# ---- the MAIN noun phrase decides (round 3b) ---------------------------------
# FAMILY_RULES is first-match-wins over the whole text, so a word in a clause
# that only lists what the price INCLUDES could decide the family: '8" water
# main w/ fittings, trenching, trench safety protection, ...' (Glenn Heights
# RFB 2024-03, 5,000 LF at $105-166/LF) was trench_safety by rule order, a
# fire hydrant "INCLUDING ... BACKFILL" borrow_backfill, a curb "with 8-inch
# CTB" conc_barrier.  Now the rules are read on the HEAD -- the text before
# the first with / w/ / including / includes / incl / complete in place /
# over -- and the head's family wins when it names one.  The full text still
# decides when
#   * the head names nothing the rules know ("INSTALL (COMPLETE IN PLACE) 6'
#     SIDEWALK", "Right of Way Preparation (including Clearing and
#     Grubbing)"): the old reading stands rather than becoming `other`;
#   * the qualifier changes WHAT the item is (_QUALIFIER_FAMILIES): a TRM
#     "with sod" or "including anchors", an exit "including installation,
#     maintenance and removal", a line "by bore with steel casing", a sloping
#     headwall "with safety end treatment", an "(Allowance)".
# norm_desc has already dropped the parentheses, so a parenthetical counts
# only through its first word ("(including ...)", "(w/ ...)").
_QUALIFIER_RE = re.compile(
    r"\s(?:w/o\b|w/|with\b|without\b|including\b|includes?\b|incl\b|inclusive\s+of\b|"
    r"to\s+include\b|complete(?:d)?\s+(?:and\s+)?in\s*place\b|complete\s+inplace\b|over\b)")
_QUALIFIER_FAMILIES = {"trm_bundled", "trm_permanent", "trm_temporary", "construction_exit",
                       "construction_exit_remove", "encasement", "contingency",
                       "safety_end_treatment", "pipe_bursting"}   # round 5: "... with 8" by pipe bursting"
_REBUILD_RE = re.compile(r"\b(?:replac\w*|reconstruct\w*|rebuil\w*)\b")
_NOT_REBUILD_RE = re.compile(r"\b(?:to|will|shall)\s+be\s+(?:replac|reconstruct|rebuil)\w*")
_RESET_RE = re.compile(r"\b(?:salvag\w*|reset\w*|re\s?install\w*|relocat\w*|reuse\w*)\b")
_REMOVAL_WORD_RE = re.compile(r"\b(?:remov\w*|dispos\w*|demolish\w*|demolition|"
                              r"saw\s?cut\w*|sawing)\b")
_REPLACE_WITH_RE = re.compile(
    r"\breplac\w*\s+(?:(?:the\s+)?(?:existing|ex|old|damaged|deteriorated)\b(?:\s+\S+){0,8}?\s+)?"
    r"(?:with(?!out)|w/(?!o\b))\s*(\S.*)$|\bwith\s+new\s+(\S.*)$")
# MATERIAL SUPPLY is not construction (round 3b follow-up, .24b).  TxDOT
# maintenance supply contracts buy material delivered to a stockpile or
# dumped on the road -- "FL BS(TY A GR 4)(DEL)(ST1)", "ASPH PATCH MAT
# (DEL)(SITE 1)", "RIPRAP (DEL)(STONE PROT)(18 IN)(SITE 1)", "FL BS (RDWY
# DEL)(TY D GR 1-2)" (Item 247 roadway delivery: spread by TxDOT's own
# forces) -- and cities buy ready-mix or base at the plant ("4000 PSI
# CONCRETE, CITY TO PICKUP", "DELIVERED Zone 1 - Flexible Base").  Those are
# material prices, a fraction of the in-place price of the same family, so
# they stay `other`; that also keeps a supply-only letting out of the
# construction pool (round 3b's new vocabulary, "fl bs" and "asphalt patch",
# had moved 24 of them in).  "del" alone is also TxDOT's delineator ("INSTL
# DEL ASSM") and a Spanish place name, so the delivery marker needs a
# stockpile / site / roadway word beside it.  An item that also places,
# installs or removes something is work, not supply.
_SUPPLY_DEL_RE = re.compile(
    r"\bdel\b(?!\s+(?:ass\w*|rio|mar|valle|norte|sol|oro|prado|monte|lago|rey|paso|"
    r"webb|ray|carmen|ridge|park)\b)")
_SUPPLY_DEL_CTX_RE = re.compile(r"\b(?:st\s?\d+|site\s?\d*|rdwy|supersack|stockpile)\b|"
                                r"\bdel\s+st\b|\bdel$")
_SUPPLY_OTHER_RE = re.compile(
    r"\bdelivered\b|\bdeliver\b|"
    r"\b(?:pick\s?up|pickup)\b(?=.*\b(?:plant|vendor|yard|your)\b)|"
    r"\b(?:city|county)\s+(?:to\s+)?(?:pick\s?up|pickup)\b|"
    r"\b(?:plant|vendor)\s+(?:pick\s?up|pickup)\b|"
    r"\b(?:pick\s?up|pickup)\s+(?:at|from)\s+(?:the\s+)?(?:plant|vendor)\b|"
    r"\b(?:pick\s?up|pickup|delivery)(?:\s+(?:st\s?\d+|site\s?\d*))?$|"
    r"\b(?:material|materials|furnish|supply)\s+only\b")
_SUPPLY_WORK_RE = re.compile(r"\b(?:plac\w*|install\w*|spread\w*|compact\w*|appl\w*|"
                             r"construct\w*|mobiliz\w*|remov\w*|demoli\w*|salvag\w*|"
                             r"haul\w*\s+and\s+plac\w*|in\s+place)\b")


# (round 9, .30) Apparel.  A county uniform purchase ("Sizes XS-XL, District DM130 Perfect Tri Tee",
# "Men's Harriton Short Sleeve Polo") read as pipe fittings by "tee" and "sleeve": 40 of its 155 rows
# were a construction family, so the purchase passed the project_kind gate as `mixed`.
_APPAREL_RE = re.compile(
    r"\b(?:polos?|t\s?shirts?|tee\s+shirts?|sweat\s?shirts?|hoodies?|hooded\s+sweat\w*|embroider\w*|"
    r"apparel|garments?)\b|\b(?:short|long)\s+sleeves?\b|"
    r"\bsizes?\s+(?:xs|xxs|lt|[2-6]?x{1,3}l[t]?)\b")


def is_apparel(desc_norm):
    """True for clothing (see _APPAREL_RE)."""
    return bool(_APPAREL_RE.search(desc_norm or ""))


def is_material_supply(desc_norm):
    """True for a material-supply line (see _SUPPLY_DEL_RE above)."""
    dn = desc_norm or ""
    if _SUPPLY_WORK_RE.search(dn):
        return False
    if _SUPPLY_DEL_RE.search(dn) and _SUPPLY_DEL_CTX_RE.search(dn):
        return True
    return bool(_SUPPLY_OTHER_RE.search(dn))


_END_STRUCT_RE = re.compile(r"\bsafety\s+end|\bsets?\s+ty|\bset[pb]\b|\bpset\b|"
                            r"head\s*walls?|\bhdwl\b|\bwing\s*walls?\b")
_END_STRUCT = ("safety_end_treatment", "headwall", "wingwall")
_EROSION_PEERS = {"riprap_conc", "riprap_stone", "gabion_wall", "gabion_mattress",
                  "conc_beam", "acb_mat"}
_PAVEMENT_LAYERS = ("asphalt_pavement", "conc_pavement", "flex_base", "subgrade_stab",
                    "pavement_milling", "surface_treatment")   # .24c


def _earliest(text, names):
    """(family, start) of the earliest match in `text` among the rules of
    `names`, or (None, None)."""
    best = (None, None)
    for name, rx in FAMILY_RULES:
        if name in names:
            m = rx.search(text)
            if m and (best[1] is None or m.start() < best[1]):
                best = (name, m.start())
    return best


def _family_of(text):
    """FAMILY_RULES on the head of `text` (see above), then the first-named
    tie-breaks between peers:
      * an end structure named before an erosion product is the item --
        "466 - HEADWALLS, WINGWALLS AND RIPRAP APRON" (Tarrant F2026123) was
        riprap_stone only because the riprap rules come first;
      * a storm pipe named before a box culvert keeps storm_pipe;
      * among pavement layers (asphalt, concrete, flexible base, subgrade)
        the first named is the item: "2" HMAC on 6" Flexible Base Course",
        "Hot Mix Asphaltic Concrete Pavement" (which `concrete pav` took)."""
    full, m = _first_rule(text)
    fam, scope = full, text
    q = _QUALIFIER_RE.search(text)
    if q and full not in _QUALIFIER_FAMILIES:
        head = text[:q.start()]
        hf, hm = _first_rule(head)
        if hf is not None:
            fam, m, scope = hf, hm, head
    if fam is None:
        return "other"
    # peers: the one NAMED FIRST is the item
    if fam in _EROSION_PEERS:
        e = _END_STRUCT_RE.search(scope[:m.start()])
        if e:
            for name, rx in FAMILY_RULES:
                if name in _END_STRUCT and rx.search(scope[e.start():]):
                    return name
    elif fam == "box_culvert":
        sp, pos = _earliest(scope, ("storm_pipe",))
        if sp and pos < m.start():
            return sp
    elif fam in _PAVEMENT_LAYERS:
        lay, pos = _earliest(scope, _PAVEMENT_LAYERS)
        if lay and pos < m.start():
            return lay
    return fam


# (round 8, .29) Abbreviations and misspellings the family rules should read as words.  Applied
# to the text the rules see, never to desc_norm (tokens, keys and dedup are unchanged):
#   rmv -> remove      TxDOT "RMV (0"-12") TRT/UNTRT BASE & ASPH PAV" (1,033 rows) was
#                      asphalt_pavement at $10-20/SY and, with the planing above, set the price of
#                      2" HMAC at large quantities to $3-8/SY; "RMV/REPL" (remove AND replace) stays
#   embank -> embankment          "EMBANK (FNL)(DC)(TY C)" (1,210 TxDOT rows) was `other`
#   jct box / jctbox -> junction box   "JCTBOX (COMPL)(PJB)(4FTX4FT)" (1,043 rows) was `other`
#   botoc -> by other than open cut    DWU's "16" WATER BOTOC" (trenchless; .27 put trenchless
#                                      crossings in encasement)
#   concreate -> concrete, treatement -> treatment, hydra mulch -> hydromulch
_FAMILY_ALIASES = [(re.compile(p), r) for p, r in (
    (r"\brmv\b(?!\s*/?\s*(?:and\s+)?repl)", "remove"),
    (r"\bembank\b", "embankment"),
    (r"\bjct\s?box\b|\bjctbox\b", "junction box"),
    (r"\bbotoc\b", "by other than open cut"),
    (r"\bconcreate\b", "concrete"),
    (r"\btreatement\b", "treatment"),
    (r"\bhydra\s?-?\s?mulch", "hydromulch"),
    # (round 11, .32) a LOCATION word before "culvert" says where the culvert is, not what it is:
    # "15" RCP for driveway culvert" and "CONSTRUCT 12" CMP DRIVEWAY CULVERT" were driveway, "Remove
    # Driveway Culvert 18"" and TxDOT's "REMOV STR (DRIVEWAY CULVERT)" (173 TxDOT rows) demo_pavement by
    # their "drive" -- 68 municipal rows in all.  Read without the location word they are the pipe
    # (storm_pipe), a box (box_culvert), its removal (demo_utility), its cleaning or its reset.
    (r"\b(?:driveways?|drive|roads?|roadways?|streets?|alleys?|alleyways?|side\s?roads?|cross|field|farm|"
     r"private|residential|entrance|access|median)\s+(?=culv)", ""),
    # (round 12, .33) TRAIL that abbreviates TRAILER: TxDOT's "TRAIL MNT SOL PRD RAD SPEED CNT MONITOR"
    # (trailer-mounted solar radar speed monitor, 11 rows) and a county's tyre list "ST235/80R16 LRE CAR RAD
    # TRAIL HD" (radial trailer tyre) were sidewalk by the word `trail`.
    (r"\btrail\s+(?=(?:mnt|mntd|mtd|mounted)\b)", "trailer "),
    (r"\brad\s+trail\b", "radial trailer"),
)]


def family_text(desc_norm):
    """desc_norm with _FAMILY_ALIASES applied: what the family rules read (round 8)."""
    t = desc_norm or ""
    for rx, r in _FAMILY_ALIASES:
        t = rx.sub(r, t)
    return t


@functools.lru_cache(maxsize=1 << 17)
def item_family(desc_norm):
    """Family of a normalised description.

    REMOVE-AND-REPLACE (round 3b).  An item that removes something and
    replaces / reconstructs / rebuilds it is the thing BUILT, not
    demolition: "Remove and Replace 8" Thick, 4,000 PSI Reinforced Concrete
    Pavement, Street ..." (Mesquite 24-7401, 43,000 SY at $90-120/SY) was
    demo_other, priced from a removal cell at about $9/SY.  The checker that
    found it counted 787 such items in 213 lettings, 97% filed as
    demolition.  So the removal verbs are dropped and the rest classified;
    "replace [existing X] with Y" is Y unless Y is only a material ("... with
    6" reinforced concrete" keeps X).  A pure removal is untouched, and so is
    a reset (salvage / reinstall / relocate), which relocate_reset owns.
    "To be replaced" says what happens next, not what this item builds.

    MATERIAL SUPPLY (.24b) -- delivered / picked-up material with no placing
    -- is `other`; see is_material_supply."""
    dn = desc_norm or ""
    if is_material_supply(dn) or is_apparel(dn):      # round 9: apparel
        return "other"
    dn = family_text(dn)                 # round 8: abbreviations read as words
    q = _QUALIFIER_RE.search(dn)
    head = dn[:q.start()] if q else dn
    probe = _NOT_REBUILD_RE.sub(" ", head)
    if not _REBUILD_RE.search(probe) or _RESET_RE.search(probe):
        return _family_of(dn)
    built = _REMOVAL_WORD_RE.sub(" ", dn) if _REMOVAL_WORD_RE.search(probe) else dn
    w = _REPLACE_WITH_RE.search(built)
    if w:
        f = _family_of(w.group(1) or w.group(2))
        if f not in ("other", "concrete_misc"):
            return f
        if f == "concrete_misc" and _family_of(built[:w.start()]) == "asphalt_pavement":
            # "remove asphalt pavement and replace with 8" reinforced
            # concrete": the pavement rebuilt in concrete
            return "conc_pavement"
    return _family_of(built)


_SIZE_IN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*in\b")
_DECIMAL_LEAD_RE = re.compile(r"(?:^|\s)0\s+$")
SIZE_IN_MAX = 144.0      # no pipe, shaft or casing in the corpus is larger
# A box culvert is sized by span x rise in feet (item_specs.py reads the same
# pair).  norm_desc has dropped the foot marks, so "6'x4'" arrives as "6 x4",
# "(6'-0" x 4'-0")" as "6 0 in x 4 0 in", TxDOT's "(5 FT X 3 FT)" as "5 ft x 3
# ft" and "(5' Span x 3' Rise)" as "5 span x 3 rise".
_BOX_FTIN_RE = re.compile(r"(?<!\d)(\d{1,2})\s+(\d{1,2})\s*in\s*x\s*(\d{1,2})\s+(\d{1,2})\s*in\b")
_BOX_DIM_RE = re.compile(r"(?<![\d/])(\d{1,3}(?:\.\d+)?)\s*(?:ft|foot|feet)?\s*(?:span\s*)?x\s*"
                         r"(\d{1,3}(?:\.\d+)?)(?![\d/])(\s*(?:in\b|inch))?")
_BOX_AREA_RE = re.compile(r"(?<!\d)(\d{1,3})(?:\s+(?:to\s+)?(\d{1,3}))?\s*(?:sf|sq\s*ft|square\s+f\w+)\s+(?:effective\s+)?opening")


def box_culvert_size(desc_norm):
    """Opening area, span x rise in SQUARE FEET, of a box culvert line, or None.

    This is what size_in carries for the box_culvert family (round 5), so that
    build_master.size_bucket separates box sizes on its existing edges -- 4x3
    = 12 sf (9-13), 5x4 = 20 (19-25), 6x4 = 24 (19-25), 8x5 = 40 (37+) --
    instead of one unsized cell holding every size (Frisco 4x3 RCB at $421
    and $473 was priced from a cell at $843-851).  It is NOT a diameter: a
    box cell is only ever compared with other box cells.  Dimensions in
    inches on both sides ("72 x 48") are converted; an explicit inch mark
    ("8 in x 4 in RCBC plug") is no box size."""
    dn = desc_norm or ""
    m = _BOX_FTIN_RE.search(dn)
    if m:
        a = int(m.group(1)) + int(m.group(2)) / 12.0
        b = int(m.group(3)) + int(m.group(4)) / 12.0
    else:
        a = b = None
        for m in _BOX_DIM_RE.finditer(dn):
            if m.group(3) or re.search(r"\bin\s*$", dn[:m.start()]):
                continue
            a, b = float(m.group(1)), float(m.group(2))
            break
        if a is None:
            # the opening stated as an area: "(111-120 SF Effective Opening)"
            m = _BOX_AREA_RE.search(dn)
            if not m:
                return None
            lo = float(m.group(1))
            hi = float(m.group(2)) if m.group(2) else lo
            return round((lo + hi) / 2.0, 2) if 1 <= lo <= hi <= 400 else None
    if 1 <= a <= 20 and 1 <= b <= 20:
        return round(a * b, 2)
    if 24 <= a <= 240 and 24 <= b <= 240:          # both written in inches
        return round(a * b / 144.0, 2)
    return None


_THICK_AFTER_RE = re.compile(r"\s*(?:thick\w*|thk)\b")


def size_is_thickness(desc_norm):
    """True when the size extract_size_in reads is a THICKNESS ("4'x4' 4" Thick Reinf. Conc. Pad")."""
    dn = desc_norm or ""
    for m in _SIZE_IN_RE.finditer(dn):
        if len(m.group(1)) >= 3 and _DECIMAL_LEAD_RE.search(dn[:m.start()]):
            continue
        if float(m.group(1)) <= SIZE_IN_MAX:
            return bool(_THICK_AFTER_RE.match(dn, m.end()))
    return False


def extract_size_in(desc_norm):
    """The first "N in" of the normalised description that can be a size.

    Round 5: a value above SIZE_IN_MAX is no size -- an item number glued to
    one ("724 in" is item 7's 24" R.C.P., Edinburg Brennaleen, priced at
    $1,184/LF), or a decimal whose point norm_desc dropped ("T=0.281"" reads
    "0 281 in"); so is a three-digit "0 NNN in" ("0.125"").  "0 6 in" stays a
    size: it is TxDOT's range "(0-6")".  The next candidate is taken instead.
    A box culvert's size is its opening area in square feet
    (box_culvert_size)."""
    dn = desc_norm or ""
    if "x" in dn and item_family(dn) == "box_culvert":
        return box_culvert_size(dn)
    if "hydrant" in dn and item_family(dn) == "fire_hydrant":
        return None                      # round 8: a hydrant assembly is not sized by its lead
    for m in _SIZE_IN_RE.finditer(dn):
        if len(m.group(1)) >= 3 and _DECIMAL_LEAD_RE.search(dn[:m.start()]):
            continue
        v = float(m.group(1))
        if v <= SIZE_IN_MAX:
            return v
    return None


def add_classes(rows):
    """Fill in item_family, size_in and material of every row from its desc_norm."""
    for r in rows:
        dn = r.get("desc_norm") or ""
        m = MATERIAL_RE.search(dn)
        r["item_family"] = item_family(dn)
        r["size_in"] = extract_size_in(dn)
        r["material"] = m.group(1).upper() if m else ""
