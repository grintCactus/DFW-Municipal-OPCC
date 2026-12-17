"""Label every public pay-item description with a local language model (experimental, v2).

Two commands:

  .venv/bin/python -B data_intake/llm_labels.py export
      Writes data/llm_labels/inputs.jsonl: one row per distinct desc_norm of the public city
      lettings in the panel (source_set == external, engineer-estimate rows excluded), most
      frequent first, with the most common original wording, the units seen, line and letting
      counts, and the rule-based family and attributes of today (kept for comparison only; the
      model never sees them). The wordings of TxDOT's lettings, which were read until December
      2026, stay in the list as they were written then (data/same_item/txdot_wordings.jsonl):
      the matching of city lines uses their labels and their TxDOT item numbers.

  tools/llm-venv/bin/python -B data_intake/llm_labels.py run [--sample N] [--limit N] [--batch 20] [--parallel 4]
                                                     [--redo-invalid]
      Sends the descriptions to the local model in numbered batches (several batches generated
      together with --parallel) and appends one JSON object per description to
      data/llm_labels/labels_<tag>.jsonl, where the tag is a hash of the model and the prompt.
      Resumable: descriptions already labelled with the same prompt are skipped. The model sees only the wording, the units and
      the TxDOT spec item: never a price, a quantity, a bidder, a date or an amount.

For every description the model writes: the wording in plain full English, the class (the thing
worked on, one of CLASSES; "NEW: <name>" when real work fits none; NOT_CONSTRUCTION for goods and
services that are not construction; NONE for a heading or note; UNCLEAR when the text does not say
what the work is), the specific item in a few words, the action (install, remove, relocate, ...),
the material, the size, and a flag (ok, unsure, money, heading, garbled). It is told not to guess.
Malformed replies are stored as such and asked again afterwards with --redo-invalid.

Nothing here feeds the estimator. The labels are candidates for the class review.
The model runs on this machine (tools/llm-venv, mlx-vlm); nothing leaves it.
"""
import argparse
import hashlib
import json
import os
import random
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import local_llm  # noqa: E402

PANEL = os.path.join(ROOT, "data", "clean", "master_panel.csv")
OUT_DIR = os.path.join(ROOT, "data", "llm_labels")
INPUTS = os.path.join(OUT_DIR, "inputs.jsonl")
TXDOT_WORDINGS = os.path.join(ROOT, "data", "same_item", "txdot_wordings.jsonl")
MODEL_REPO, MODEL_REV = local_llm.REPO, local_llm.REVISION

# Classes the model chooses from: the THING the work is done to or builds, with a plain name and definition,
# each mapped to a family of item_classes.py (FAMILY_RULES). What is done to the thing (remove,
# relocate, adjust, abandon) goes in the action field, so today's action families (demo_*, relocate_reset,
# adjust_to_grade, construction_exit_remove) are not offered; FAMILY_OF and old_family() map back for comparison.
CLASSES = [
    ("mobilization", "mobilization", "mobilization, move-in (also when capped at a percent of the bid: still a bidder price)"),
    ("bonds_insurance", "bonds_insurance", "bonds and insurance"),
    ("contingency", "contingency", "contingency, allowance, force account: an amount fixed by the owner that every bidder carries"),
    ("project_sign", "project_sign", "project signs"),
    ("surveying", "surveying", "construction staking and surveying"),
    ("video_survey", "site_video", "pre- or post-construction video of the site"),
    ("testing_inspection", "testing_inspection", "material testing, CCTV inspection of pipes, manhole vacuum testing, pipe pressure tests"),
    ("traffic_control", "traffic_control", "temporary traffic control during construction: traffic handling, barricades, temporary signs, "
                                           "lane closures, portable message signs, truck-mounted attenuators, flaggers"),
    ("trench_safety", "trench_safety", "trench safety systems, trench excavation protection"),
    ("shoring", "shoring", "temporary shoring, sheet piling"),
    ("dewatering", "dewatering", "dewatering, control of water"),
    ("bypass_pumping", "bypass_pumping", "bypass pumping, wastewater flow control"),
    ("erosion_control", "erosion_control", "storm water pollution prevention: SWPPP, silt fence, erosion logs, inlet protection, rock filter dams"),
    ("construction_exit", "construction_exit", "stabilized construction entrance or exit"),
    ("site_prep_clearing", "site_preparation", "site or right-of-way preparation, clearing and grubbing"),
    ("tree_removal", "tree_removal", "tree removal"),
    ("tree_install", "tree_planting_protection", "planting trees, tree protection"),
    ("mowing_vegetation", "mowing_vegetation", "mowing, trimming, vegetation management"),
    ("excavation", "excavation", "excavation: roadway, channel, unclassified; hauling off spoils"),
    ("embankment_fill", "embankment", "embankment, compacted fill"),
    ("borrow_backfill", "backfill", "backfill and borrow: sand, select fill, topsoil"),
    ("flowable_backfill", "flowable_fill", "flowable fill, flowable backfill"),
    ("grading", "grading", "grading, final grading"),
    ("subgrade_stab", "subgrade_stabilization", "lime or cement stabilization of subgrade or base, cement-treated base, hydrated lime, cement"),
    ("flex_base", "flexible_base", "flexible base: crushed stone, crushed concrete or gravel base and cushion, never asphalt"),
    ("geotextile", "geotextile", "geotextile or filter fabric, paving fabric"),
    ("asphalt_pavement", "asphalt_pavement", "hot-mix asphalt pavement and hot-mix asphalt base (HMAC, HMA, ACP; Type A, B, C, D mixes; "
                                             "binder grades such as PG 64-22), temporary asphalt paving, asphalt binder"),
    ("surface_treatment", "surface_treatment", "tack coat, prime coat, seal coat, chip seal, crack seal, fog seal"),
    ("pavement_milling", "milling", "milling or planing asphalt or concrete pavement (cold milling), diamond grinding; full-depth "
                                    "removal of pavement is the pavement's class with the action remove"),
    ("conc_pavement", "concrete_pavement", "concrete pavement and concrete streets: new, remove and replace, or repair"),
    ("conc_joints", "concrete_joints", "joints in concrete: expansion joints, dowels, joint sealing"),
    ("sawcut", "saw_cutting", "saw cutting as its own pay item"),
    ("curb_gutter", "curb_gutter", "curb, curb and gutter"),
    ("sidewalk", "sidewalk", "concrete sidewalk"),
    ("barrier_free_ramp", "curb_ramp", "curb ramps, barrier-free ramps"),
    ("driveway", "driveway", "driveways, drive approaches"),
    ("concrete_misc", "concrete_misc", "other concrete: valley gutter, median, median nose, collars, blocking, miscellaneous class C concrete"),
    ("conc_mow_strip", "mow_strip", "concrete mow strip"),
    ("concrete_repair", "concrete_repair", "repair of concrete structures; concrete repair of trench or utility cuts"),
    ("pavers", "pavers", "brick, stone or concrete pavers"),
    ("demo_other", "demolition", "general demolition when no single item is named: site demolition, removing buildings or whole structures"),
    ("storm_pipe", "storm_pipe", "storm drain pipe: reinforced concrete, HDPE, corrugated metal"),
    ("box_culvert", "box_culvert", "concrete box culverts"),
    ("inlet_structure", "storm_inlet_junction_box", "storm inlets (curb, grate, drop) and storm junction boxes"),
    ("manhole", "manhole", "manholes and manhole coatings"),
    ("manhole_extra_depth", "manhole_extra_depth", "extra depth for manholes"),
    ("headwall", "headwall", "headwalls"),
    ("wingwall", "wingwall", "wingwalls"),
    ("safety_end_treatment", "safety_end_treatment", "safety end treatments at culvert ends, including lines that name a TxDOT "
                                                     "SETP or SETB standard even when they call the item a headwall"),
    ("encasement", "casing_encasement", "steel casing pipe and concrete encasement of pipe"),
    ("conc_beam", "flume_channel_lining", "concrete flumes, concrete-lined channels, concrete beams, toe walls"),
    ("cleaning_desilting", "cleaning_desilting", "cleaning culverts, pipes and channels; removing sediment or debris"),
    ("riprap_stone", "rock_riprap", "rock riprap, stone protection (never concrete)"),
    ("riprap_conc", "concrete_riprap", "concrete riprap: RIPRAP (CONC), concrete slope paving and slope protection"),
    ("gabion_wall", "gabion_wall", "gabion baskets and walls"),
    ("gabion_mattress", "gabion_mattress", "gabion mattresses"),
    ("acb_mat", "articulated_concrete_block", "articulated concrete block mat"),
    ("arv_system", "earth_armoring_system", "engineered earth armoring system"),
    ("trm", "turf_mat_unspecified", "turf reinforcement mat, type not stated"),
    ("trm_temporary", "erosion_blanket_temporary", "biodegradable or temporary erosion control blanket or turf mat"),
    ("trm_permanent", "turf_mat_permanent", "permanent turf reinforcement mat"),
    ("trm_bundled", "turf_mat_with_seeding", "turf reinforcement mat sold together with seeding or irrigation"),
    ("grout_additive", "riprap_grout", "grout for riprap or rock"),
    ("rock_anchor", "anchors_soil_nails", "rock anchors, soil nails"),
    ("retaining_wall", "retaining_wall", "retaining walls: cast-in-place, MSE, block"),
    ("masonry_fascia", "masonry_veneer", "masonry and stone veneer, brick or stone mailboxes"),
    ("water_pipe", "water_pipe", "water main pipe; connecting new pipe to an existing water main"),
    ("water_service", "water_service", "water service line from the main to the meter, service taps, meter boxes and meter vaults"),
    ("valve_hydrant", "water_valve", "gate valves, butterfly valves, tapping sleeve and valve on water lines"),
    ("valve_assembly", "air_blowoff_valve", "air release valves and blow-off valves only"),
    ("fire_hydrant", "fire_hydrant", "fire hydrant assemblies"),
    ("pipe_fittings", "pipe_fittings", "pipe fittings: bends, tees, crosses, reducers, sleeves"),
    ("sanitary_pipe", "sanitary_pipe", "sanitary sewer main pipe (PVC SDR 26 or SDR 35, often priced by depth ranges such as 8'-10'); "
                                       "connecting to an existing sewer main or manhole"),
    ("sewer_service", "sewer_service", "sanitary sewer service line from the main to the property, cleanouts"),
    ("pipe_bursting", "pipe_bursting_lining", "pipe bursting, slip lining and other trenchless replacement of existing pipe"),
    ("electrical_lighting", "electrical", "electrical conduit (trenched or bored), conductors, cable, ground boxes, electrical services "
                                          "(not fiber optic or communication cable)"),
    ("fiber_optic", "fiber_optic", "fiber optic and communication cable for traffic and city networks: cable, fusion splices, "
                                  "splice enclosures, patch panels (a class not in today's families)"),
    ("lighting_assembly", "light_pole_luminaire", "light poles, luminaires, roadway illumination assemblies"),
    ("traffic_signal", "traffic_signal", "traffic signal heads, signal poles and mast arms (also when the pole carries a luminaire "
                                         "or an ILSN sign), pedestal poles, vehicle detection, controllers, pedestrian push buttons"),
    ("drill_shaft", "drilled_shaft", "drilled shaft foundations"),
    ("signing", "signs", "permanent signs, sign panels and plaques (such as STOP, MERGE, street names), internally illuminated "
                         "street name signs on their own, sign supports, delineator and object marker assemblies"),
    ("pavement_marking", "pavement_marking", "pavement markings, words and symbols (paint, thermoplastic, prefabricated, tape), "
                                             "raised pavement markers, jiggle bars and traffic buttons, surface preparation for markings"),
    ("guardrail", "guardrail", "metal beam guard fence, guardrail, guardrail end treatments"),
    ("conc_barrier", "concrete_barrier", "concrete traffic barrier, portable concrete barrier"),
    ("crash_cushion", "crash_cushion", "crash cushion attenuators"),
    ("fence", "fence", "fences and gates"),
    ("railing", "railing", "railings and handrails, including bridge railing (TxDOT item 450: RAIL (TY T223), (TY SSTR), "
                           "(TY C221) and similar)"),
    ("bridge_concrete", "bridge_concrete", "bridge concrete: slabs, decks, approach slabs, abutments, bents (TxDOT items 420-428)"),
    ("painting", "painting", "painting and coating, abrasive blasting"),
    ("seeding_sod", "seeding_sod", "seeding, sodding, hydromulch, vegetative watering"),
    ("landscape_planting", "plants", "shrubs and plants"),
    ("landscape_material", "landscape_material", "decomposed granite, landscape boulders, landscape rock, mulch"),
    ("irrigation", "irrigation", "irrigation systems"),
]
FAMILY_OF = {m: f for f, m, _ in CLASSES}
CLASS_NAMES = set(FAMILY_OF)
SPECIAL = ("NONE", "UNCLEAR", "NOT_CONSTRUCTION")
_DEMO_GROUPS = (
    ("demo_pavement", {"asphalt_pavement", "concrete_pavement", "driveway", "flexible_base"}),
    ("demo_sidewalk", {"sidewalk", "curb_gutter", "curb_ramp", "mow_strip"}),
    ("demo_utility", {"water_pipe", "sanitary_pipe", "storm_pipe", "manhole", "storm_inlet_junction_box", "box_culvert",
                      "water_valve", "air_blowoff_valve", "fire_hydrant", "pipe_fittings", "water_service",
                      "sewer_service", "headwall", "wingwall", "safety_end_treatment", "casing_encasement"}),
    ("demo_structure", {"fence", "signs", "retaining_wall", "railing", "light_pole_luminaire", "traffic_signal"}),
)


def old_family(cls, act):
    """Today's family codes a label is consistent with (for comparison only)."""
    if cls not in FAMILY_OF:
        return set()
    out = {FAMILY_OF[cls]}
    if act in ("remove", "abandon"):
        out |= {next((d for d, g in _DEMO_GROUPS if cls in g), "demo_other")}
        if cls == "construction_exit":
            out.add("construction_exit_remove")
    elif act == "relocate":
        out.add("relocate_reset")
    elif act == "adjust":
        out.add("adjust_to_grade")
    return out


ACTIONS = ["install", "remove", "remove and replace", "relocate", "adjust", "abandon", "repair", "clean",
           "test", "maintain", "provide", "other"]
FLAGS = ["ok", "unsure", "money", "heading", "garbled"]
ACTION_SYNONYMS = {"furnish and install": "install", "furnish": "install", "construct": "install",
                   "place": "install", "replace": "remove and replace", "remove and reinstall": "relocate",
                   "reset": "relocate", "salvage": "remove", "demolish": "remove", "plug": "abandon",
                   "inspect": "test", "extend": "install", "furnish and place": "install",
                   "remove and dispose": "remove", "remove and salvage": "remove", "dispose": "remove",
                   "haul": "remove", "haul off": "remove", "excavate": "provide", "rehabilitate": "repair",
                   "restore": "repair", "connect": "install", "tie in": "install", "tap": "install",
                   "mill": "remove", "plane": "remove", "unclear": "", "none": "", "n/a": ""}
FLAG_SYNONYMS = {"clear": "ok", "uncertain": "unsure", "?": "unsure", "unclear": "unsure", "uncsure": "unsure"}

SYSTEM = """You label pay items from Texas public construction bid tabulations: city drainage, creek erosion, street and utility jobs, and TxDOT highway lettings.

For each numbered item write exactly one line with eight fields separated by |, keeping empty fields empty:
number|english|item|class|action|material|size|flag
Examples of the format (not items of this request):
3|36 in class III reinforced concrete pipe|storm drain pipe|storm_pipe|install|reinforced concrete|36 in|ok
5|remove and dispose of existing 12 in water line|water line|water_pipe|remove||12 in|ok
6|cut, plug and abandon existing 8 in sanitary sewer line in place|sanitary sewer line|sanitary_pipe|abandon||8 in|ok
7|mobilization, not to exceed 5 percent of the total bid|mobilization|mobilization|provide|||ok

english: the whole description rewritten in plain full words, keeping every detail it gives: sizes, types, classes, grades, materials, methods (bored, open cut, by other than open cut) and words such as non-reflective or temporary. Drop only quantities, stations, street names and other locations. Expand an abbreviation only when you are sure what it means here (the glossary below lists common ones); keep any other abbreviation exactly as written and never invent a meaning. Write ? if the text does not say what the work is.
item: the specific item in one to five plain words without abbreviations, the name an estimator would use, without size, thickness, depth, quantity or location (for example: gate valve, curb inlet, raised pavement marker, mailbox, silt fence). Name the thing, not its material: sanitary sewer manhole, not cast-in-place concrete; sewer pipe, not PVC. Leave it empty for NONE and UNCLEAR.
class: the class from the list below whose definition fits the item you wrote: the thing the work is done to or builds; the action field says what is done to it. If it is real construction work that no class fits, write NEW: and a short class name of two to four words. Write NOT_CONSTRUCTION for goods or services that are not construction work (clothing, cleaning supplies, vehicle fluids, road salt or brine, office supplies). Write NONE if the line is not a pay item (a heading, a note, a subtotal) and UNCLEAR if you cannot tell what the work is.
action: one of %s. install: furnish and install, construct, place. remove: remove, remove and dispose, salvage, demolish. remove and replace: new work built in place of the old. relocate: relocate, reset, remove and reinstall. adjust: adjust to grade, raise, lower. abandon: cut and plug, fill and abandon in place. provide: services and lump-sum provisions such as mobilization or traffic control. Leave it empty for NONE and UNCLEAR.
material: the main material only if the text names it (for example: reinforced concrete, PVC, HDPE, ductile iron, asphalt, rock); never infer it from a pipe class, a size or a usual practice; else leave it empty.
size: the main size with its unit if the text gives it (for example: 24 in, 6 in thick, 10 ft x 6 ft), else leave it empty.
flag: ok if the text is clear; unsure if you had to interpret unclear text, met an abbreviation you could not expand that matters, or had to choose between classes; money only if the owner fixes the amount (allowance, contingency, force account, a dollar amount printed in the bid form), and never for a cap such as not to exceed 5 percent of the bid; heading if it is not a pay item; garbled if the text is unreadable.

Rules:
- Use only what the text says. Do not guess a class from one vague word such as repair, removal, base, box, foundation or prep: use UNCLEAR, or the class the text points to with the flag unsure. When in doubt, flag unsure: an unsure label is checked by a person, a wrong label marked ok is not.
- A line whose text runs several pay items together (a misread table) gets class UNCLEAR and flag garbled.
- Removing, relocating, adjusting or abandoning an existing item takes the class of that item and the matching action (remove existing fire hydrant: fire_hydrant, remove; adjust manhole to grade: manhole, adjust). Use demolition only when no single item is named. Remove and replace takes the class of what is built.
- A base course of hot-mix asphalt (Type A or B mix, HMAC or HMA base, black base) is asphalt_pavement, not flexible_base.
- For TxDOT lines the TxDOT item number is the standard specification item and tells what the work is: 100-199 earthwork, site work and vegetation (104 removing concrete, 105 removing stabilized base and asphalt pavement, 110 excavation, 132 embankment, 160 topsoil, 162 sodding, 164 seeding, 168 vegetative watering, 169 soil retention blankets, 192 landscape planting); 200-299 base and subgrade treatment (247 flexible base, 260 lime treatment, 275 cement treatment, 276 cement-treated base); 300-399 surface courses and pavement (310 prime coat, 316 seal coat, 340-346 hot-mix asphalt, 354 planing asphalt pavement, 360 concrete pavement); 400-499 structures and drainage (400 excavation and backfill for structures, 402 trench excavation protection, 416 drilled shafts, 420-428 bridge concrete, 432 riprap, 449 anchor bolts, 450 railing, 462 box culverts, 464 reinforced concrete pipe, 465 inlets, manholes and junction boxes, 466 headwalls and wingwalls, 467 safety end treatments, 496 removing structures); 500-599 miscellaneous (500 mobilization, 502 traffic handling, 506 erosion control, 508 detours, 512 portable concrete barrier, 529 curb and gutter, 530 driveways, 531 sidewalks and curb ramps, 540 metal beam guard fence, 542 removing guard fence, 544 guardrail end treatments, 545 crash cushion attenuators); 600-699 lighting, signals, signs and markings (610 roadway illumination, 618 conduit, 620 electrical conductors, 624 ground boxes, 628 electrical services, 636 aluminum signs, 644 small roadside sign assemblies, 658 delineator and object marker assemblies, 662 work zone pavement markings, 666 reflectorized pavement markings, 668 prefabricated pavement markings, 672 raised pavement markers, 677 eliminating existing pavement markings, 678 surface preparation for markings, 680-688 traffic signals); 700-799 maintenance (730 mowing, 752 tree and brush removal, 774 crash cushion attenuator repair). Four-digit numbers are special specifications.
- class, action and flag take only the words listed for them.
- Never put the character | inside a field.
- Answer with the lines only, one line per item, in the same order, nothing else.

Glossary of common abbreviations:
BOTOC = by other than open cut (bored or tunneled); BWCC = bar-wrapped concrete cylinder pipe; CIP = cast-in-place; HMAC, HMA = hot mix asphalt; ACP = asphalt concrete pavement; PG 64-22, PG 70-22 and similar = asphalt binder grades (the item is asphalt); Type A, B, C, D with a binder grade = hot-mix asphalt mixtures; PCC = portland cement concrete; CRCP = continuously reinforced concrete pavement; RCP = reinforced concrete pipe; RCB = reinforced concrete box; CMP = corrugated metal pipe; DIP = ductile iron pipe; DI = ductile iron for pipe and fittings, drop inlet for a drainage structure; SDR, DR = dimension ratio of plastic pipe; SDR 26 and SDR 35 PVC = sanitary sewer pipe unless the text says storm; C900, C905 and DR 14, DR 18, DR 25 PVC = pressure pipe (a water line unless the text says force main or sewer); MH = manhole; SSMH = sanitary sewer manhole; FH = fire hydrant; WL = water line; WW = wastewater; SS = sanitary sewer; SD, STM = storm drain; CTB = concrete traffic barrier (cement treated base when the text says base); MBGF = metal beam guard fence; SGT = single guardrail terminal; SET = safety end treatment; SETP-CD, SETP-PD = TxDOT safety end treatment for pipe culverts (cross or parallel drainage); SETB-CD, SETB-PD = the same for box culverts; TMA = truck-mounted attenuator; CMS, PCMS = portable changeable message sign; QUAD, QUADGUARD, QUAD ELITE, SMTC, TRACC, REACT = crash cushion attenuator models; RPM, PAV MRKR = raised pavement marker; REFL PAV MRK = reflectorized pavement marking; PM, PREFAB PM = pavement marking, prefabricated pavement marking; MMA = methyl methacrylate marking material; SLD = solid; BRK = broken; W, Y after a marking = white, yellow; ELIM EXT = eliminate (remove) existing; OM = object marker; DEL = delineator; ASSM = assembly; INSTL = install; REMOV, RMV = remove; SW3P, SWPPP = storm water pollution prevention plan; BFR = barrier free ramp; TY = type; CL = class; CONDR = conductor; CBL = cable; CONDT = conduit; ILLUM = illumination; TRF SIG = traffic signal; LUM = luminaire; ILSN = internally illuminated street name sign; WWD = wrong-way driving; FO = fiber optic; rail weights such as 136# or 115# with TRACK, RAIL or TURNOUT = railroad track work; CWR = continuous welded rail; VIVDS = video imaging vehicle detection system; VEH = vehicle; PED = pedestrian; EXIST, EXST, EX = existing; CONC = concrete; REINF = reinforced; F&I = furnish and install; R&R = remove and replace; R&D = remove and dispose.

Classes:
%s""" % (", ".join(ACTIONS), "\n".join("%s: %s" % (m, d) for _, m, d in CLASSES))

TAG = hashlib.sha1((MODEL_REPO + MODEL_REV + SYSTEM).encode()).hexdigest()[:8]


def _top(series, k):
    vc = series[series.ne("")].value_counts()
    return [[str(a), int(b)] for a, b in vc.head(k).items()]


def export():
    import pandas as pd
    cols = ["source", "source_set", "project_key", "description", "desc_norm", "item_family",
            "size_in", "material", "work_type", "unit", "is_engineer_estimate"]
    d = pd.read_csv(PANEL, usecols=cols, dtype=str, low_memory=False, encoding="utf-8-sig")
    d = d[d.source.isin(["city_bidtab", "garland_avg"]) & d.source_set.eq("external")
          & ~d.is_engineer_estimate.fillna("").str.lower().isin(["true", "1"])]
    d = d[d.desc_norm.fillna("").str.strip().ne("")].copy()
    d["u"] = d.unit.fillna("").str.upper().str.strip()
    d["fam"] = d.item_family.fillna("").str.split("#").str[0]
    d["raw"] = d.description.fillna("").str.replace(r"\s+", " ", regex=True).str.strip().str[:240]
    for c in ("size_in", "material", "work_type"):
        d[c] = d[c].fillna("").str.strip()
    rows = []
    if os.path.exists(TXDOT_WORDINGS):
        with open(TXDOT_WORDINGS, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f]
    kept = {r["key"] for r in rows}
    for key, g in d.groupby("desc_norm", sort=False):
        if key in kept:
            continue
        raw = _top(g.raw, 1)
        rows.append({
            "key": key,
            "text": raw[0][0] if raw else key,
            "units": _top(g.u, 3),
            "lines": int(len(g)),
            "lettings": int(g.project_key.nunique()),
            "city": int(len(g)),
            "txdot": 0,
            "spec": [],
            "fam_now": (_top(g.fam, 1) or [[""]])[0][0],
            "size_now": (_top(g.size_in, 1) or [[""]])[0][0],
            "mat_now": (_top(g.material, 1) or [[""]])[0][0],
            "work_now": (_top(g.work_type, 1) or [[""]])[0][0],
        })
    rows.sort(key=lambda r: (-r["lines"], r["key"]))
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = INPUTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, INPUTS)
    print("wrote %s: %d descriptions, %d of them in city lettings"
          % (os.path.relpath(INPUTS, ROOT), len(rows), d.desc_norm.nunique()))


def item_line(n, r):
    units = ", ".join(u for u, _ in r["units"]) or "none"
    extra = "units: %s" % units
    if r["spec"]:
        extra += "; TxDOT item %s" % r["spec"][0][0]
    return "%d. %s [%s]" % (n, r["text"], extra)


def parse_reply(text, batch):
    """Map the reply's lines to the batch. Returns {index: fields} for well-formed lines only."""
    out = {}
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    for line in text.splitlines():
        line = line.strip().strip("`")
        if "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 8:
            continue
        m = re.match(r"^\D*(\d+)", parts[0])
        if not m:
            continue
        i = int(m.group(1)) - 1
        if not 0 <= i < len(batch) or i in out:
            continue
        tail = parts[-6:]   # item, class, action, material, size, flag
        cls = re.sub(r"\s+", " ", tail[1]).strip()
        if cls.upper().startswith("NEW"):
            cls = "NEW: " + re.sub(r"^new\s*:?\s*", "", cls, flags=re.I).strip().lower()
        elif cls.upper().replace(" ", "_") in SPECIAL:
            cls = cls.upper().replace(" ", "_")
        else:
            cls = cls.lower()
        act = re.sub(r"\s+", " ", tail[2].lower().replace("&", "and").replace("/", " and ")).strip()
        act = ACTION_SYNONYMS.get(act, act)
        flag = tail[5].lower().strip()
        flag = FLAG_SYNONYMS.get(flag, flag)
        if cls in SPECIAL and not flag:
            flag = "heading" if cls == "NONE" else "unsure"
        rec = {"en": "|".join(parts[1:-6]).strip(), "cls": cls, "fam": FAMILY_OF.get(cls, cls),
               "item": tail[0].lower(), "act": act, "mat": tail[3], "size": tail[4], "flag": flag}
        rec["valid"] = bool((cls in CLASS_NAMES or cls in SPECIAL or (cls.startswith("NEW: ") and len(cls) > 5))
                            and (act in ACTIONS or ((cls in SPECIAL or cls.startswith("NEW: ")) and act == ""))
                            and flag in FLAGS)
        out[i] = rec
    return out


class Backend(local_llm.Model):
    """The local model with this job's system prompt. It gives the model up while a person is waiting for it."""

    def generate(self, users, max_tokens, effort="off"):
        """Replies for several prompts at once. Returns (texts, prompt tokens, reply tokens)."""
        return super().generate(SYSTEM, users, max_tokens, effort)


def _latest(out_path):
    """The last record written for each key (a redo appends a newer one)."""
    last = {}
    if os.path.exists(out_path):
        for l in open(out_path, encoding="utf-8"):
            try:
                r = json.loads(l)
                last[r["key"]] = r
            except (ValueError, KeyError):
                pass
    return last


def run(args):
    rows = [json.loads(l) for l in open(INPUTS, encoding="utf-8")]
    out_path = os.path.join(OUT_DIR, "labels_%s.jsonl" % TAG)
    last = _latest(out_path)
    if args.redo_invalid:
        todo = [r for r in rows if r["key"] in last and not last[r["key"]].get("valid")]
    else:
        todo = [r for r in rows if r["key"] not in last]
        if not args.frequency:
            # Random order: whatever part is done at any moment is a fair sample of the whole.
            random.Random(args.seed).shuffle(todo)
        if args.sample:
            todo = random.Random(args.seed).sample(todo, min(args.sample, len(todo)))
    if args.limit:
        todo = todo[:args.limit]
    print("prompt tag %s | output %s | labelled %d (valid %d) | to %s now %d"
          % (TAG, os.path.relpath(out_path, ROOT), len(last), sum(bool(r.get("valid")) for r in last.values()),
             "ask again" if args.redo_invalid else "label", len(todo)), flush=True)
    if not todo:
        return
    t_load = time.time()
    be = Backend()
    print("model loaded in %.0f s" % (time.time() - t_load), flush=True)
    t0, n_done, g_tok, n_bad = time.time(), 0, 0, 0
    step = args.batch * args.parallel
    attempt = 2 if args.redo_invalid else 1
    with open(out_path, "a", encoding="utf-8") as f:
        for g0 in range(0, len(todo), step):
            group = todo[g0:g0 + step]
            batches = [group[b:b + args.batch] for b in range(0, len(group), args.batch)]
            users = ["\n".join(item_line(n + 1, r) for n, r in enumerate(b)) for b in batches]
            tb = time.time()
            texts, ptok, gtok = be.generate(users, max_tokens=90 * args.batch + 100)
            g_tok += gtok
            if args.show:
                for u, t in zip(users, texts):
                    print("----- items\n%s\n----- reply\n%s" % (u, t), flush=True)
            bad = 0
            for b, t in zip(batches, texts):
                got = parse_reply(t, b)
                for i, r in enumerate(b):
                    rec = got.get(i) or {"en": "", "cls": "", "fam": "", "item": "", "act": "", "mat": "",
                                         "size": "", "flag": "", "valid": False}
                    bad += not rec["valid"]
                    rec.update({"key": r["key"], "attempt": attempt, "tag": TAG, "model": MODEL_REPO})
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            n_done += len(group)
            n_bad += bad
            el = time.time() - t0
            print("%s  %d/%d  step %.1f s (prompt %d tok, reply %d tok, %d malformed)  overall %.2f s/item, "
                  "%.0f reply tok/s, %d malformed so far, about %.1f h left"
                  % (time.strftime("%H:%M:%S"), n_done, len(todo), time.time() - tb, ptok, gtok, bad,
                     el / n_done, g_tok / max(el, 1e-9), n_bad, el / n_done * (len(todo) - n_done) / 3600),
                  flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("export")
    r = sub.add_parser("run")
    r.add_argument("--sample", type=int, default=0, help="label a random sample of this many descriptions")
    r.add_argument("--seed", type=int, default=1)
    r.add_argument("--limit", type=int, default=0, help="stop after this many descriptions")
    r.add_argument("--batch", type=int, default=20, help="descriptions per request")
    r.add_argument("--parallel", type=int, default=1, help="requests generated together")
    r.add_argument("--show", action="store_true", help="print each request and reply")
    r.add_argument("--frequency", action="store_true", help="most frequent descriptions first (default: random order)")
    r.add_argument("--redo-invalid", action="store_true",
                   help="ask again, in batches, for the descriptions whose latest label is malformed")
    a = ap.parse_args()
    if a.cmd == "export":
        export()
    else:
        run(a)


if __name__ == "__main__":
    sys.exit(main())
