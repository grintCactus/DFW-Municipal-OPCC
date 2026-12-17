"""The rules of the parser and of the item classes: every layout, wording and unit that was once read wrong, with look-alikes.

shared/parse_bidtabs.py reads one document, data_intake/build_line_items.py all of them, data_intake/item_classes.py says what an
item is. The groups keep the names of the review rounds that found them.
"""
import contextlib
import io
import os
import re
import sys
import unittest

import openpyxl
import pdfplumber

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import folders  # noqa: E402,F401  (puts web/, shared/ and data_intake/ on the import path)
import dedup  # noqa: E402
import parse_bidtabs  # noqa: E402
from build_line_items import (  # noqa: E402
    _split_item_words, _tail_unit, apply_ls_quantity_in_description, clear_lump_sum_with_quantity, contract_hint,
    DERIVED_COL_RE, document_facts, ea_quantity_suspect, failed_arithmetic_files, find_computed_columns, garbled_files,
    garbled_name, identical_file_groups, input_source_set, items_outside_printed_total, lf_width_size,
    mark_preparer_columns, measure_qty1_lump_sums, nonbase_sections_in_printed_base, preparer_firms, reconcile_bid_date,
    recover_code_only_descriptions, recover_display_rounded_quantities, recover_glued_quantity_prefix,
    recover_quantity_from_extensions, reprinted_estimate_sheets, site_level_inputs, sniff_office,
    strip_leading_item_numbers, strip_trailing_item_quantity, subtotal_parent_lines, TIME_BID_SEC_RE,
    total_label_amounts, unit_cell_repeats_quantity, units_at_end_of_description, width_ft)
from item_classes import add_classes, extract_size_in, family_text, item_family, size_is_thickness  # noqa: E402
from parse_bidtabs import (  # noqa: E402
    _AGENDA_STAMP_RE, _block_label_strip, _caption_only, _CODE_TOKEN_RE, _dates_in, _firm_before_street,
    _fix_alternate_typo, _is_price_pair, _name_candidate, _name_split_at_rule, _qty_column_by_arithmetic, _RANK_SERIES,
    _split_merged_item_caption, alternate_title_above, bidder_names_for, borrows_inferred_header, canon_bidder,
    COMPUTED_COL_RE, desc_is_code_only, detect_meta_cols, detect_price_pairs, ENGINEER_RE, find_dates, GLUED_BASE_RE,
    header_prefix, hidden_text_chars, infer_headerless_layout, inherited_parse_fits, is_total_label_row, KNOWN_UNITS,
    lend_names, looks_like_bidder, lump_sum_amount_prices, may_borrow_header, merged_price_total_caption,
    names_above_table, names_below_header, norm_desc, norm_unit, ordinal_series_ok, page_opening_date, printed_amounts,
    printed_total_hits, proved_price_blocks, read_pdf_best, read_pdf_coords, read_xlsx, rows_below_table,
    rows_from_grid, section_banner, section_total_line, split_alternate_caption, split_glued_item_numbers,
    split_glued_price_total, split_packed_rows, split_quantity_unit, spread_stacked_cells, stacked_caption_header,
    stitch_side_tables, strip_address, strip_bidder_caption, total_line_amounts, txt, unit_from_description,
    visible_text_page)


_STRIP_CASES = [
    # Measured on the Kimley-Horn template (North Richland Hills, Coppell,
    # Keller, Mansfield, Farmers Branch).  The merged header cell glues the
    # company name to its street, city, state and phone with SINGLE spaces, so
    # strip_address could not split it, judged the whole string as an address
    # and returned "" -- which made looks_like_bidder reject the name row and
    # walk up to the 'BIDDER 1' column labels instead.  2,714 rows were then
    # dropped as placeholder bidders.
    ("DDM Construction Corp. 4006 Belt Line Road, Ste. 230 Addison, TX 75001 "
     "972-322-2021", "DDM Construction Corp."),
    ("Jackson Construction, Ltd. 5112 Sun Valley Dr. Fort Worth, TX 76119 "
     "817-572-3303", "Jackson Construction, Ltd."),
    ("McClendon Construction Co., Inc. P.O. Box 999 Burleson, TX 76097 "
     "817-295-0066", "McClendon Construction Co., Inc."),
    ("McMahon Contracting, LP 3019 Roy Orr Blvd. Grand Prairie, TX 75050 "
     "972-263-6907", "McMahon Contracting, LP"),
    ("Quality Excavation, LLC 5580 US Hwy 377 Aubrey, TX 76227 940-365-0800",
     "Quality Excavation, LLC"),
    ("XIT Paving and Construction, Inc. 3934 S. Hwy 287 Waxahachie, TX 75165 "
     "972-351-9906", "XIT Paving and Construction, Inc."),
    # The forms that already worked must keep working: this path only runs when
    # the splittable path yields nothing.
    ("ACME Paving, Inc.\n1234 Main St\nDallas, TX 75201", "ACME Paving, Inc."),
    ("ACME Paving, Inc.  1234 Main St  Dallas, TX 75201", "ACME Paving, Inc."),
    ("ACME Paving, Inc.", "ACME Paving, Inc."),
    # Cells that are ONLY an address, or the letting authority, must still come
    # back empty -- otherwise an address becomes a bidder.
    ("1234 Main St, Dallas, TX 75201", ""),
    ("P.O. Box 999 Burleson, TX 76097", ""),
    ("City of North Richland Hills", ""),
]


def _strip_address_selftest():
    bad = 0
    for raw, want in _STRIP_CASES:
        got = strip_address(raw)
        if got != want:
            bad += 1
            print("FAIL strip_address\n  in   %r\n  got  %r\n  want %r"
                  % (raw, got, want))
    print("strip_address: %d cases, %d failures" % (len(_STRIP_CASES), bad))
    return bad == 0


def _round20_selftest():
    """Round 20 addendum 1 (.34b; P2-P4 of .34): lines the family rules left `other` (or filed with the wrong product) and so priced from a
    mixture cell -- screening walls, flashing beacons and signal hardware, markings named by their line, signs named
    by their code or panel -- and walls that are not sized by their height (reports/p50_fix_round20.md).  Each rule
    with the look-alikes it must leave alone."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    fam = lambda s: item_family(norm_desc(s))
    size = lambda s: extract_size_in(norm_desc(s))
    # .34b (addendum 1): no screening_wall family and no wall-size rule -- these stay as in .33
    for s, w in (("Install 6 foot tall screening wall (RhinoRock)", "other"),
                 ("6' Masonry Screen Wall", "masonry_fascia"),
                 ("SOUND WALL", "other"),
                 ("Screening wall entry signs", "other")):
        check("screening wall stays: %s" % s, fam(s), w)
    for s, w in (("Furnish & Install Solar Powered Crosswalk Lights", "traffic_signal"),
                 ("Install Solar Powered Beacon Assembly (Install Only)", "traffic_signal"),
                 ("Roadside Flashing Beacon Assembly (Solar) and Foundation", "traffic_signal"),
                 ("Crosswalk Warning Flasher (Single Sided)", "traffic_signal"),
                 ("Remove and replace school zone flasher incl. foundation", "traffic_signal"),
                 ("Install new school zone flasher pole & school zone signs", "traffic_signal"),
                 ("Pedestrian Hybrid Beacons", "traffic_signal"),
                 ("INSTALL OF FLASHER CABINET", "traffic_signal"),
                 ("In-Roadway Crosswalk Lighting System", "traffic_signal"),
                 ("3441-1615 Furnish/Install Type 45 Signal Pole", "traffic_signal"),
                 ("3441-1625 Furnish/Install Mast Arm 52'-60'", "traffic_signal"),
                 ("INSTALL RDSD FLASH BEACON ASSEMBLY", "traffic_signal"),
                 ("Remove/Replace the Beacon Entry Monument", "other"),
                 ("Relocate existing school flasher", "relocate_reset"),
                 ("Remove salvage solar powered flashing beacon", "relocate_reset"),
                 ("REMOVE RDSD FLASH BEACON ASSEMBLY", "demo_other"),
                 ("3441-1705 Ty 5 Signal Foundation", "other"),
                 ("Beacon Hill Rd 8\" water line", "water_pipe"),
                 ("INSTALL OF LUMINAIRE MAST ARMS", "electrical_lighting"),
                 ("Install second luminaire arm fixture on existing signal pole", "electrical_lighting"),
                 ("Mast arm signs (new)", "other"),
                 ("Signal pole mast arm 36 ft (lum, ILSN)", "traffic_signal")):
        check("beacon / signal: %s" % s, fam(s), w)
    for s, w in (("24\" White Stop Bar", "pavement_marking"),
                 ("White Stop Bar", "pavement_marking"),
                 ("9999-0105 6\" Double Yellow", "pavement_marking"),
                 ("9999-0105 6\" Yellow Solid", "pavement_marking"),
                 ("4\" White Broken", "pavement_marking"),
                 ("Red 10\" wide continuous solid fire lane line with 4\" lettering", "pavement_marking"),
                 ("White 6\" wide continuous solid line (parking space paint)", "pavement_marking"),
                 ("4\" Refl Raised Marker Ty II-C-R", "pavement_marking"),
                 ("24\" wide x 6' White Thermo Intersection Crosswalk", "pavement_marking"),
                 ("High Visibility Crosswalk", "pavement_marking"),
                 ("Stamped colored concrete crosswalk", "concrete_misc"),
                 ("Crosswalk signal", "traffic_signal"),
                 ("Solid block sod", "seeding_sod"),
                 ("Double wall HDPE pipe 4\"", "other"),
                 ("Double head lights", "other")):
        check("marking: %s" % s, fam(s), w)
    for s, w in (("Yield Sign R1-2 36\"x36\"", "signing"),
                 ("Keep Right R4-7 30\"x30\"", "signing"),
                 ("Two Way Traffic CW6-3 30\" x 30\"", "signing"),
                 ("Right lane must turn right sign R3-7R 30\" x 30\"", "signing"),
                 ("Traffic Sign", "signing"),
                 ("Street name sign", "signing"),
                 ("Traffic signal", "traffic_signal"),
                 ("Project sign", "project_sign"),
                 ("Remove sign", "demo_structure"),
                 ("Relocate sign", "relocate_reset"),
                 ("Barricades, signs and traffic handling", "traffic_control"),
                 ("Kiosk signage at trailheads", "project_sign"),
                 ("Illuminated street name sign (ILSN)", "electrical_lighting"),
                 ("Solar powered LED warning sign", "other"),
                 ("Trail flood warning sign", "signing")):
        check("sign: %s" % s, fam(s), w)
    for s, w in (("TxDOT Retaining Wall (24\" Average Height)", 24.0),
                 ("24\" RCP", 24.0),
                 ("6\" Concrete Sidewalk", 6.0)):
        check("size as in .33: %s" % s, size(s), w)
    print("round 20 addendum (.34b) self-test: %d checks, %d failures" % (n[0], len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return not fails


def _round12_selftest():
    """Round 12 (.33): the place does not decide the family -- earthwork and planting worded with a trail or
    sidewalk, sidewalk / trail walls, trail boardwalks and fishing piers, TRAIL meaning trailer -- and
    abandonment of an existing pipe, sewer, water line or service is demo_utility, not new pipe
    (reports/parser_round12.md).  Each rule with the look-alikes it must leave alone."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    fam = lambda s: item_family(norm_desc(s))
    # ---- earthwork worded with a trail / sidewalk
    for s, w in (("Excavation (Trail)", "excavation"),
                 ("Unclassified Excavation (Trail)", "excavation"),
                 ("Unclassified Trail Excavation", "excavation"),
                 ("Trail Grading (Excavation and finish grading)", "excavation"),
                 ("Excavate clean soil for 12 foot trail", "excavation"),
                 ("TRAIL EARTHWORK", "excavation"),
                 ("EMBANKMENT (FINAL)(DENS CONT)(TY C) (TRAIL)", "embankment_fill"),
                 ("EMBANK (FNL)(DC)(TY C) TRAIL", "embankment_fill"),
                 ("Borrow for trail", "embankment_fill"),
                 ("Sidewalk Excavation", "excavation"),
                 ("Fine grading for trail", "grading"),
                 ("EARTHWORK (NET CUT)", "excavation"),
                 ("Earthwork", "excavation"),
                 ("Cut and fill earthwork", "embankment_fill"),
                 ("Earthwork - Site Grading", "grading")):
        check("earthwork: %s" % s, fam(s), w)
    # ---- a sidewalk / trail that names earthwork or planting AND a surface is still the sidewalk
    for s in ("Excavate soil and install new Class A concrete sidewalk, width 6 ft at minimum depth of four inches",
              "4\" Reinforced Concrete Sidewalk, including excavation and backfill",
              "Reinforced concrete sidewalk all thickness including necessary unclassified excavation",
              "12' Concrete Trail", "Construct 12' trail", "Sidewalk w/ retaining wall fill",
              "Concrete sidewalk remove and replace 8' wide to include up to 2\" of fill complete in place",
              "SIDEWALK CONSTRUCTION AND REPAIR: 0 to 500 Square feet, 4 inch thick",
              "Trail Stone Seat Wall, Lueders Limestone Block", "CONCRETE SIDEWALK WITH WALL",
              "Concrete Sidewalk with Retaining Wall"):
        check("still a sidewalk: %s" % s, fam(s), "sidewalk")
    # ---- planting worded with a trail / sidewalk
    for s, w in (("Planting Bed Prep 2\" Compost (Non Trail Areas)", "seeding_sod"),
                 ("SIDEWALK CONSTRUCTION AND REPAIR: Bermuda grass - price to include 4 inch Topsoil", "seeding_sod"),
                 ("SIDEWALK CONSTRUCTION AND REPAIR - Zoysia Grass - price to include 4 inch Topsoil", "seeding_sod"),
                 ("Trail Sod", "seeding_sod"),
                 ("Furnish and install irrigation along trail", "irrigation")):
        check("planting: %s" % s, fam(s), w)
    # ---- a sidewalk / trail WALL
    for s, w in (("CONCRETE SIDEWALK WALL", "retaining_wall"),
                 ("Construct 6\" Thick Sidewalk Wall (Height Varies) (w/ 2\" form liner)", "retaining_wall"),
                 ("TxDOT TY C2 Sidewalk Wall w/ Form Liner (MCPSWMD-23)", "retaining_wall"),
                 ("Concrete Trail Wall (Class F) (4,000 PSI), furnish and install complete in place.", "retaining_wall"),
                 ("Construct sidewalk retaining (variable height) up to 36 inches", "retaining_wall"),
                 ("Remove & Replace Exist Sidewalk Wall (Approx. 3' tall)", "retaining_wall"),
                 ("Decorative Stone Veneer Sidewalk Wall 2\"", "masonry_fascia"),
                 ("6\" Sidewalk Curb Wall", "curb_gutter"),
                 ("Remove existing sidewalk wall", "demo_sidewalk")):
        check("wall: %s" % s, fam(s), w)
    # ---- structures and trailers
    for s, w in (("Trail Boardwalk Metal Grating 8 ft width", "other"),
                 ("Trail Fishing Pier Metal Grating 15' Fishing Area", "other"),
                 ("Prefabricated Pedestrian Bridge", "other"),
                 ("TRAIL MNT SOL PRD RAD SPEED CNT MONITOR", "other"),
                 ("ST235/80R16 LRE CAR RAD TRAIL HD", "other")):
        check("structure / trailer: %s" % s, fam(s), w)
    # ---- abandonment of an existing utility
    for s in ("8\" Sanitary Sewer Abandonment Plug",
              "Cut, Plug & Abandon Existing Sanitary Sewer (Size Varies)",
              "Cut & Plug Ex. Sanitary Sewer", "Plug Existing 6\" Sanitary Sewer (Site 2)",
              "Grout Existing 8\" PVC Sanitary Sewer Main", "PLUG AND ABANDON SAN SEWER 6IN",
              "Plug Existing Storm Drain", "Cut and Plug Existing 24\" RCP", "Cut & Plug Ex. 12\" W.L.",
              "Cut & Plug Ex. 6\" S.S.", "16\" WATER ABANDONMENT PLUG", "2\"-12\" Abandonment Plug",
              "Water Service Abandonment", "Cut and Plug Existing PVC Sanitary Sewer Service",
              "Cap and plug existing 6\" sewer service, fully grout",
              "Plug existing water service at saddle on 36\" water main", "Cut and plug existing 8\"",
              "F&I Flowable Fill in Existing 6\" Force Main", "ABONDON/REMOVE EXISTING 8\" WASTEWATER",
              "Grout existing junction box", "Abandon existing 8\" water line in place"):
        check("abandonment: %s" % s, fam(s), "demo_utility")
    # ---- plugs and pipe lines that are not abandonment
    for s, w in (("Furnish and Install 42\" RCP Plug", "storm_pipe"),
                 ("36\" RCP Plug for Future Connection", "storm_pipe"),
                 ("Plug RCP for future connection (all sizes)", "storm_pipe"),
                 ("12\" Plug", "other"), ("48\" PRESSURE PLUG", "other"),
                 ("8\" Plug Valve", "valve_hydrant"),
                 ("Install 1\" Domestic Water Service (Poly) by Open Cut, Abandon Ex.", "water_service"),
                 ("Temporary 2\" PVC water service including abandonment/removal", "water_service"),
                 ("Install 60\" Plug in Existing Junction Box Complete in Place", "inlet_structure"),
                 ("Coreopsis tinctoria (Dwarf Red Plains Coreopsis) plug", "other"),
                 ("8\" PVC SDR-26 Sanitary Sewer", "sanitary_pipe"),
                 ("12\" PVC sewer open cut with modified flowable fill as backfill", "sanitary_pipe"),
                 ("18\" dia PVC carrier sanitary sewer pipe with annular grout", "sanitary_pipe"),
                 ("8\" Cleanout with Plug", "sewer_service")):
        check("not abandonment: %s" % s, fam(s), w)
    check("grouting the joints of an existing pipe is no abandonment",
          fam("Grout existing pipe joints") != "demo_utility", True)

    for f in fails:
        print("FAIL round-12 rule: " + f)
    print("round-12 rules (.33): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _round11_selftest():
    """Round 11 (.32): units the documents print but the parse did not read, location words before
    'culvert', a drainage conveyance's cleanout, and three small letting defects (reports/
    parser_round11.md).  Synthetic grids and rows shaped like the tabs that needed each rule, with the
    look-alikes each rule must leave alone."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    E = ""
    # ---- the unit caption spellings
    check("U/M, Measure, Units of Measure are unit captions",
          [detect_meta_cols(h, 4)["unit"] for h in (
              ["ITEM #", "DESCRIPTION", "U/M", "QTY", "UNIT $", "TOTAL $"],
              ["Item", "Description", "Quantity", "Measure", "Unit Cost", "Total"],
              ["Item", "Description", "Units of Measure", "Qty", "Unit Price", "Total"],
              ["Item", "Description", "UOM", "Qty", "Unit Price", "Total"])],
          [2, 3, 2, 2])
    check("a header without one names no unit column",
          detect_meta_cols(["Item", "Description", "Quantity", "Spec", "Unit Price", "Total"], 4)["unit"], None)

    # ---- a unit column the header does not name, read by its cells
    g = [[E, E, E, E, "Acme Paving", E, "Beta Builders", E],
         ["Item No. Item Description Quantity Unit", E, E, E, "Unit Price", "Item Cost", "Unit Price", "Item Cost"],
         ["P01", "MOBILIZATION", "1", "LS", "$10,000.00", "$10,000.00", "$12,000.00", "$12,000.00"],
         ["P02", "SEDIMENT CONTROL FENCE", "4,400", "LF", "$4.79", "$21,076.00", "$5.00", "$22,000.00"],
         ["P03", "TOPSOIL (4\")", "1,584", "SY", "$9.15", "$14,493.60", "$5.00", "$7,920.00"],
         ["P04", "BLOCK SOD", "1,584", "SY", "$17.96", "$28,448.64", "$8.00", "$12,672.00"],
         ["P05", "INLET PROTECTION", "12", "EA", "$150.00", "$1,800.00", "$100.00", "$1,200.00"],
         ["P06", "TREE PROTECTION", "1", "SEE NOTE", "$900.00", "$900.00", "$800.00", "$800.00"]]
    r, _a = rows_from_grid(g, "t.pdf", "p1t0", {})
    check("merged caption: the units read from their column, a non-unit cell left blank",
          [(x["description"], x["unit_raw"]) for x in r if x["bidder_raw"] == "Acme Paving"],
          [("MOBILIZATION", "LS"), ("SEDIMENT CONTROL FENCE", "LF"), ('TOPSOIL (4")', "SY"), ("BLOCK SOD", "SY"),
           ("INLET PROTECTION", "EA"), ("TREE PROTECTION", "")])
    words = [list(row) for row in g]
    for row in words[2:]:
        row[3] = "see plan"
    r, _a = rows_from_grid(words, "t.pdf", "p1t0", {})
    check("a column of words is no unit column", sorted({x["unit_raw"] for x in r}), [""])
    two = [list(row) for row in g[:4]]
    r, _a = rows_from_grid(two, "t.pdf", "p1t0", {})
    check("two rows prove no column", sorted({x["unit_raw"] for x in r}), [""])

    # ---- a quantity cell that carries its unit
    check("quantity cells with their unit",
          [split_quantity_unit(s) for s in ("154.83 AC", "1 LS", "124,600 CY", "12 BOX", "3 lot", "LS", "1,000")],
          [(154.83, "AC"), (1.0, "LS"), (124600.0, "CY"), None, None, None, None])

    # ---- the unit (and quantity) at the end of the description
    check("description tails", [_tail_unit(s) for s in (
        "MOBILIZATION (5% MAX) 017113 1 LS", "Mobilization LS 1", "Construction Staking LS",
        "TEMP FENCE (6' TALL) FURNISH/INSTALL/REMOVE)1 LS", "Helmet Hut, Black equal 12 each",
        "Total Labor Cost Incorporated in Project 1 lump sum", "Asphalt pavement per SY",
        "Chain link fence 6 FT", "Lumber 2 x 4 LF", "Remove junction box", "Paving for parking lot",
        "1 LS", "Sprinkler head", '24" STORM DRAIN x 262 LF')],
          [("MOBILIZATION (5% MAX) 017113", 1.0, "LS"), ("Mobilization", 1.0, "LS"),
           ("Construction Staking", None, "LS"), ("TEMP FENCE (6' TALL) FURNISH/INSTALL/REMOVE)", 1.0, "LS"),
           ("Helmet Hut, Black equal", 12.0, "each"), ("Total Labor Cost Incorporated in Project", 1.0, "lump sum"),
           None, None, None, None, None, None, None, ('24" STORM DRAIN x', 262.0, "LF")])

    def row(desc, q, up, ext, bidder="A", sheet="coords_p1", item="1"):
        return {"src_file": "t.pdf", "src_sheet": sheet, "item_no": item, "description": desc,
                "desc_norm": norm_desc(desc), "unit_raw": "", "unit": "", "quantity": q, "unit_price": up,
                "extended_reported": ext, "bidder_raw": bidder}
    recs = [row("MOBILIZATION (5% MAX) 017113 1 LS", 1.0, 105655.45, 105655.45, item="1-1"),
            row("SILT FENCE 312500 2450 LF", None, 8.0, 19600.0, item="1-5"),
            row("SILT FENCE 312500 2450 LF", None, 7.5, 18375.0, bidder="B", item="1-5"),
            row("SILT FENCE 312500 2450 LF", None, 9.0, 99.0, bidder="C", item="1-5"),
            row("INLET PROTECTION 312500 12 EA", 12.0, 550.0, 6600.0, item="1-6"),
            row("PROJECT SIGN 015813 1 EA", 2.0, 1600.0, 3200.0, item="1-8"),
            row("CONCRETE PAVING", 100.0, 10.0, 1000.0, item="2-1")]
    got = units_at_end_of_description(recs)
    check("description tails on a sheet",
          (got, [(x["description"], x["unit"], x["quantity"], x.get("unit_note", "")) for x in recs]),
          (5, [("MOBILIZATION (5% MAX) 017113", "LS", 1.0, "unit_in_description"),
               ("SILT FENCE 312500", "LF", 2450.0, "unit_in_description"),
               ("SILT FENCE 312500", "LF", 2450.0, "unit_in_description"),
               ("SILT FENCE 312500", "LF", 2450.0, "unit_in_description"),
               ("INLET PROTECTION 312500", "EA", 12.0, "unit_in_description"),
               ("PROJECT SIGN 015813 1 EA", "", 2.0, ""),           # the number is not its quantity
               ("CONCRETE PAVING", "", 100.0, "")]))
    few = [row("MOBILIZATION 1 LS", 1.0, 5.0, 5.0, item="1"), row("SIGN 2 EA", 2.0, 5.0, 10.0, item="2"),
           row("PAVING", 9.0, 5.0, 45.0, item="3"), row("CURB", 9.0, 5.0, 45.0, item="4")]
    check("two tails on a sheet are no column", units_at_end_of_description(few), 0)

    # ---- a unit column stacked into one cell
    t = [["Bid Quantity", "Unit", "Description", "Acme", E],
         [None, None, None, "Unit Price", "Total Price"],
         [None, "LS\nLF\nEA", "Mobilization", "$1,000.00", "$1,000.00"],
         [None, None, "Storm pipe 18\"", "$50.00", "$5,000.00"],
         [None, None, "Headwall", "$2,000.00", "$4,000.00"],
         [None, None, None, "Tabulation Total", "$10,000.00"]]
    sp = spread_stacked_cells(t)
    check("a stacked unit column spread one unit a row", [sp[k][1] for k in (2, 3, 4, 5)], ["LS", "LF", "EA", None])
    t2 = [list(x) for x in t]
    t2[2][1] = "LS\nLF"
    check("a stack that does not count out stays", spread_stacked_cells(t2)[2][1], "LS\nLF")

    # ---- families: a location word before 'culvert'; a drainage conveyance's cleanout
    check("location words before culvert", [item_family(norm_desc(s)) for s in (
        '15" RCP for driveway culvert', 'CONSTRUCT 12" CMP DRIVEWAY CULVERT', 'Remove Driveway Culvert 18"',
        "REMOV STR (DRIVEWAY CULVERT)", 'Remove and replace 12" CMP driveway culvert with appurtenances',
        "Reset Existing Driveway Culvert")],
          ["storm_pipe", "storm_pipe", "demo_utility", "demo_utility", "storm_pipe", "relocate_reset"])
    check("a driveway is still a driveway", [item_family(norm_desc(s)) for s in (
        '6" Reinforced Concrete Driveway', "Remove concrete driveway", "Drive approach",
        "Driveway culvert headwall")], ["driveway", "demo_pavement", "driveway", "headwall"])
    check("cleanouts", [item_family(norm_desc(s)) for s in (
        "Roadside drainage ditch improvements and culvert cleanouts", "Channel clean-out",
        '4" Sanitary Sewer Service with Cleanout', "Sanitary sewer main cleanout", "sub drain cleanout",
        "Relocate existing sanitary sewer cleanout")],
          ["cleaning_desilting", "cleaning_desilting", "sewer_service", "sewer_service", "sewer_service",
           "relocate_reset"])

    # ---- a quantity glued to the number printed after it
    def grow(q, ups, exts, item="3"):
        return [{"src_file": "t.pdf", "src_sheet": "p1t0", "bid_section": "BASE BID", "item_no": item,
                 "description": "Place Block Sod", "unit_raw": "SY", "quantity": q, "unit_price": u,
                 "extended_reported": e, "bidder_raw": b} for b, u, e in zip("AB", ups, exts)]
    g1 = grow(177837.0, [15.0, 8.51], [26670.0, 15130.78])
    g2 = grow(115000.0, [50000.0, 70155.0], [50000.0, 70155.0], item="1")
    g3 = grow(12.0, [100.0, 90.0], [100.0, 90.0], item="2")             # 1 under a printed 12: left
    g4 = grow(500.0, [10.0, 12.0], [600.0, 600.0], item="4")             # columns disagree: left
    g5 = grow(6088391029136088.0, [140.0, 135.0], [852320.0, 821880.0], item="5")   # a packed column: left
    got = recover_glued_quantity_prefix(g1 + g2 + g3 + g4 + g5)
    check("a quantity glued to the next number",
          (got, [x["quantity"] for x in g1 + g2 + g3 + g4 + g5]),
          ((2, 4), [1778.0, 1778.0, 1.0, 1.0, 12.0, 12.0, 500.0, 500.0, 6088391029136088.0, 6088391029136088.0]))

    # ---- a numbered group heading that is a banner opens its section
    ng = [[E, E, E, E, "Acme Paving", E],
          ["Item No.", "Description", "Unit", "Qty", "Unit Price", "Total Cost"],
          ["10", "SIGNAGE", E, E, E, E],
          ["#10-1", "PARK SIGN", "EA", "2", "$500.00", "$1,000.00"],
          ["12", "ALT 1 Mobil Special 10W30", "QUART", "60", "No Bid", "No Bid"],
          ["17 ALT 1 Navi-Guard Premium Fleet 15W40 660 quart", E, E, E, "No Bid", "No Bid"],
          ["#10-2", "BENCH", "EA", "4", "$800.00", "$3,200.00"],
          ["11", "ALTERNATES", E, E, E, E],
          ["#11-1", "SHADE STRUCTURE", "EA", "1", "$9,000.00", "$9,000.00"]]
    r, _a = rows_from_grid(ng, "t.pdf", "p1t0", {})
    check("a numbered group heading opens its section, a numbered row with a quantity does not",
          [(x["item_no"], x["bid_section"]) for x in r],
          [("#10-1", "BASE BID"), ("#10-2", "BASE BID"), ("#11-1", "ALTERNATES")])

    # ---- a lone rank number continuing the file's series
    _RANK_SERIES.pop("rk.pdf", None)
    rg = [[E, E, E, E, "1 Matcon LLC", E, "2 Jeske Construction", E],
          ["ITEM", "DESCRIPTION", "UNIT", "QTY", "UNIT PRICE", "TOTAL", "UNIT PRICE", "TOTAL"]]
    one = [[E, E, E, E, "3 Capko Concrete Structures LLC", E],
           ["ITEM", "DESCRIPTION", "UNIT", "QTY", "UNIT PRICE", "TOTAL"]]
    star = [[E, E, E, E, "4 Star Electric", E], ["ITEM", "DESCRIPTION", "UNIT", "QTY", "UNIT PRICE", "TOTAL"]]
    a1 = bidder_names_for(rg, 1, [(4, 5), (6, 7)], rank_key="rk.pdf")
    a2 = bidder_names_for(one, 1, [(4, 5)], rank_key="rk.pdf")
    a3 = bidder_names_for(one, 1, [(4, 5)], rank_key="rk.pdf")          # read again: same answer
    a4 = bidder_names_for(star, 1, [(4, 5)], rank_key="other.pdf")      # no series in its file
    check("a lone rank number continues the file's series",
          [a1[4], a1[6], a2[4], a3[4], a4[4]],
          ["Matcon LLC", "Jeske Construction", "Capko Concrete Structures LLC", "Capko Concrete Structures LLC",
           "4 Star Electric"])
    _RANK_SERIES.pop("rk.pdf", None)

    for f in fails:
        print("FAIL round-11 rule: " + f)
    print("round-11 rules (.32): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _round9_selftest():
    """Round 9 (.30): letting labels (dates, on-call contracts, apparel) and the generic small-job line
    defects (reports/parser_round9.md)."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    def fam(d):
        return item_family(norm_desc(d))

    # ---- dates: month names in any case, abbreviated; weak cues; reconciliation with the file name
    check("capital month", _dates_in("BID OPENING: JULY 8, 2026"), ["2026-07-08"])
    check("capital month with weekday and time",
          _dates_in("BID OPENING 2:00 PM, THUSDAY, SEPTEMBER 2, 2021"), ["2021-09-02"])
    check("abbreviated month", _dates_in("Bids due Sept. 2, 2021"), ["2021-09-02"])
    check("three-letter month", _dates_in("OPENED: DEC 14, 2023"), ["2023-12-14"])
    check("ordinal day", _dates_in("Bid Opening June 6th, 2024"), ["2024-06-06"])
    check("no space after the comma", _dates_in("Thursday, May 19,2022 @ 11:00A.M."), ["2022-05-19"])
    check("title-case month unchanged", _dates_in("Meeting Date - September 1, 2026"), ["2026-09-01"])
    check("an item is no month", _dates_in("Item 12, 2024 Pay Items"), [])
    check("a word is no month", _dates_in("Section 3, 2025 Specs"), [])
    check("opening in capitals beats a later meeting date",
          find_dates(["Meeting Date - September 1, 2026", "BID OPENING: JULY 8, 2026"])[:2],
          ("2026-07-08", "bid_open_or_due"))
    check("certified on is a weak date", find_dates(["Certified on:   June 6, 2024"])[:2],
          ("2024-06-06", "weak_issue_or_received"))
    check("weekday line is a weak date", find_dates(["Thursday, May 19,2022 @ 11:00A.M. (CST)"])[:2],
          ("2022-05-19", "weak_issue_or_received"))
    check("clock time line is a weak date", find_dates(["2:00 PM on Monday, August 11, 2025"])[:2],
          ("2025-08-11", "weak_issue_or_received"))
    check("a print stamp is no date", find_dates(["Printed 6/19/2023 3:45 PM"])[:2], ("", "MISSING"))
    check("a page footer stamp is no date", find_dates(["Page 1 of 12 6/27/2025 4:59 PM"])[:2], ("", "MISSING"))
    check("a CAD plot stamp is no date",
          find_dates(["5/19/2022 12:05:04 PM ah3581 I:\\47000s\\47512\\CADD\\EXH-PLAN-47512.dgn"])[:2], ("", "MISSING"))
    check("a time with seconds is no opening time", find_dates(["5/19/2022 12:05:04 PM"])[:2], ("", "MISSING"))
    check("an odd-minute clock time is a print stamp", find_dates(["2/20/2020 11:18 AM"])[:2], ("", "MISSING"))
    check("a report-generated stamp is no date",
          find_dates(["Report Generated: Thursday, February 27, 2025"])[:2], ("", "MISSING"))
    check("a quarter-hour opening time is", find_dates(["Wednesday, August 13, 2025 1:30 p.m."])[:2],
          ("2025-08-13", "weak_issue_or_received"))
    check("a typo'd weekday still has its opening time",
          find_dates(["2:00PM (CST) THRURSDAY, OCTOBER 31, 2024"])[:2], ("2024-10-31", "weak_issue_or_received"))
    check("start date is still no bid date", find_dates(["Earliest Possible Start Date 11/2/2025"])[:2],
          ("", "MISSING"))
    rb = reconcile_bid_date
    check("January opening printed with last year",
          rb("2024-01-22", "weak_issue_or_received", ["2024-01-22"], "2025-02-17_25-7575_Bid_Tabulation.pdf"),
          ("2025-01-22", "weak_issue_or_received_yearfix"))
    check("year fix: a later date in the document keeps it",
          rb("2024-01-22", "weak_issue_or_received", ["2024-01-22", "2025-01-30"],
             "2025-02-17_25-7575_Bid_Tabulation.pdf"), ("2024-01-22", "weak_issue_or_received"))
    check("year fix: not a March opening",
          rb("2024-03-22", "bid_open_or_due", ["2024-03-22"], "2025-04-17_x.pdf"),
          ("2024-03-22", "bid_open_or_due"))
    check("year fix: one year later must land before the agenda",
          rb("2024-01-22", "bid_open_or_due", ["2024-01-22"], "2025-01-10_x.pdf"),
          ("2024-01-22", "bid_open_or_due"))
    check("year fix: never on a packet's ambiguous span",
          rb("2024-01-22", "bid_open_or_due_ambiguous_span", ["2024-01-22"], "2025-02-17_x.pdf"),
          ("2024-01-22", "bid_open_or_due_ambiguous_span"))
    check("year fix: an opening weeks before the agenda is untouched",
          rb("2025-01-22", "bid_open_or_due", ["2025-01-22"], "2025-02-17_x.pdf"),
          ("2025-01-22", "bid_open_or_due"))
    check("lone uncued date before a bid number's year",
          rb("", "MISSING", ["2024-06-06"], "2024-09_Street_Resurfacing.pdf"),
          ("2024-06-06", "doc_date_uncued_approx"))
    check("lone uncued date weeks before the agenda date",
          rb("", "MISSING", ["2022-05-19"], "2022-06-14_4324_Bid_Tab.pdf"),
          ("2022-05-19", "doc_date_uncued_approx"))
    check("uncued dates that disagree are not used",
          rb("", "MISSING", ["2022-01-03", "2022-05-19"], "2022-06-14_x.pdf"), ("", "MISSING"))
    check("an uncued date after the agenda date is not used",
          rb("", "MISSING", ["2022-07-19"], "2022-06-14_x.pdf"), ("", "MISSING"))
    check("an uncued date far from the bid number's year is not used",
          rb("", "MISSING", ["2025-05-01"], "2021-13_x.pdf"), ("", "MISSING"))
    check("no file-name date: a lone uncued date",
          rb("", "MISSING", ["2023-03-01"], "Bid_Tab.pdf"), ("2023-03-01", "doc_date_uncued_approx"))
    check("a weak date months after the file's date gives way to it",
          rb("2026-09-01", "weak_issue_or_received", ["2026-09-01"], "2026-07-08_x.pdf"), ("", "MISSING"))
    check("a weak date days after the file's date stays",
          rb("2025-05-23", "weak_issue_or_received", ["2025-05-23"], "2025-05-21_x.pdf"),
          ("2025-05-23", "weak_issue_or_received"))
    check("a cued opening after the file's date stays (addendum)",
          rb("2025-05-23", "bid_open_or_due", ["2025-05-23"], "2025-05-21_x.pdf"),
          ("2025-05-23", "bid_open_or_due"))
    check("uncued: a plot stamp is not the document's date",
          rb("", "MISSING", ["2022-06-01"], "2024_Engineering_SOQ.pdf",
             ["6/1/2022 5:55 PM 1 of 2 I:\\47000s\\47512\\EXH-PLAN.dgn"]), ("", "MISSING"))
    check("uncued: a lone plain date still is",
          rb("", "MISSING", ["2023-03-01"], "Bid_Tab.pdf", ["3/1/2023"]), ("2023-03-01", "doc_date_uncued_approx"))
    check("a cued date is never replaced by uncued ones",
          rb("2024-06-01", "bid_open_or_due", ["2024-06-01"], "2024-09_x.pdf"), ("2024-06-01", "bid_open_or_due"))

    # ---- annual / as-needed / work-order contracts are no project total
    for lines, want in (
            (["CITY OF MESQUITE", "BID TABULATION",
              "Bid Name: Annual as Needed Street and Alley Maintenance Contract"], "on_call"),
            (["#25-80-A Work Order Generated Concrete Repairs"], "on_call"),
            (["ITB 26-014 Annual Concrete Contract - Repair of Sidewalk and Streets"], "on_call"),
            (["As-Needed Storm Sewer Repair Services"], "on_call"),
            (["2024 Annual Street Maintenance (ASM), Project ASM2024R"], ""),
            (["2020-21 Annual Asphalt Rehabilitation Program"], ""),
            (["BID TABULATION", "1 Sod replacement, as needed 2 EA"], ""),
            (["3RD STREET AND MAPLE STREET PAVING"], ""),
            (["Contract 2024-352: Purchase of Uniform and Clothing Items"], "")):
        check("contract hint %r" % lines[-1][:40], contract_hint(lines), want)

    # ---- families
    for d, want in (
            ('3" Mill and Remove', "demo_pavement"),      # removal words: priced from removal history (F2)
            ("Mill & Remove Existing Asphalt", "demo_pavement"),
            ("Mill and Haul Off Existing Asphalt", "pavement_milling"),
            ('2" Asphalt Milling', "pavement_milling"),
            ("Microcracking Pavement Base", "subgrade_stab"),
            ("Micro-Cracking of Cement Treated Base", "subgrade_stab"),
            ('Burst 15" CI to 16" HDPE (0\'-8\' Deep)', "pipe_bursting"),
            ('Burst Ex. 6" CI to 8" Fusible PVC (0\'-8\' Deep)', "pipe_bursting"),
            ('Burst 6" CI to 8" Fusible 8" PVC', "pipe_bursting"),
            ("Single Sided RRFB Assembly and Foundation", "traffic_signal"),
            ("Rectangular Rapid Flashing Beacon", "traffic_signal"),
            ("4' Dia. SSMH, Furnish & Install 5' Dia. SSMH", "manhole"),
            ("Install 4' SDMH", "manhole"),
            ('Constr. 4\'x4\' 4" Thick Reinf. Conc. Pad @ SSMH', "concrete_misc"),
            ("Curb Address Painting", "pavement_marking"),
            ("PAINT HOUSE NUMBER ON CURB (MATCH EXISTING)", "pavement_marking"),
            ("Address Number Replacement", "pavement_marking"),
            ("Furnish and Install Address Numbers on Curb", "pavement_marking"),
            ("Minor miscellaneous work, price per hour: fence maintenance, address numbers, graffiti removal",
             "fence"),
            ("Remove and Salvage RRFB", "relocate_reset"),
            ("Sizes XS-XL, District DM130 Perfect Tri Tee (or County approved equivalent)", "other"),
            ("Men's Harriton Short Sleeve Polo M211 in Black - Must Include Embroidery", "other"),
            ("Size 2XL, Port & Company PC90H Essential Fleece Pullover Hooded Sweatshirt", "other"),
            ("TxDOT FW-S (2-8'x5') (4:1) (HW=10') (30 SKEW) W/ FORM LINER", "wingwall"),
            ("WINGWALL (PW - 1) (HW=8 FT)", "wingwall"),
            ("HEADWALL (CH - PW - 0) (DIA= 36 IN)", "headwall"),
            ('6" PVC Under Drain', "storm_pipe"),
            ('PIPE UNDERDRAINS (TY 6)(6")', "storm_pipe"),
            ("5'x5' Area Drain", "inlet_structure"),
            ("Stone Veneer (ST-1/1A)", "masonry_fascia"),
            ('Stone Veneer Type B 3" Cast Stone Veneer', "masonry_fascia"),
            ("Stone Veneer Retaining Wall", "retaining_wall"),
            ("Abrasive Blast Clean Exterior (SSPC-SP6), Surface Preparation, and Recoat Exterior of Tank", "painting"),
            ("Full Blast Surface Preparation and Recoat Interior of Tank", "painting"),
            ("Graffiti Removal (Blast Cleaning)", "other"),
            ("Import and Place at Grade", "embankment_fill"),
            ("Import and Place Sod", "seeding_sod"),
            ('8" x 6" MJ Tee', "pipe_fittings"),
            ('12" Solid Sleeve', "pipe_fittings")):
        check("family %r" % d[:44], fam(d), want)
    for d in ("2\" Mill and Overlay", "Mill Creek Drive Paving", "Cold Mill 2\" and Overlay 2\" HMAC"):
        check("milling unchanged %r" % d, fam(d) == "pavement_milling", False)
    check("milling unchanged: plain milling of asphalt", fam("Milling Asphalt Pavement (2\")"), "pavement_milling")
    check("a street named SW 15th is no wingwall", fam("SW 15th Street Paving") == "wingwall", False)
    check("SW 0 without a headwall height is no wingwall", fam("SW 0 Sign Post") == "wingwall", False)

    # ---- a thickness is no size on an EA / LS line (the main() pass reads size_is_thickness)
    check("pad thickness", size_is_thickness(norm_desc('Constr. 4\'x4\' 4" Thick Reinf. Conc. Pad @ SSMH')), True)
    check("valve size", size_is_thickness(norm_desc('8" Gate Valve and Box')), False)
    check("pavement thickness (kept per SY)", size_is_thickness(norm_desc('6" Thick Concrete Pavement')), True)
    check("no size", size_is_thickness(norm_desc("Concrete Pad")), False)

    for f in fails:
        print("FAIL round-9 rule: " + f)
    print("round-9 rules (.30): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _round10_selftest():
    """Round 10 (.31): held tabs that read nothing and names that are not bidders (reports/
    parser_round10.md).  Synthetic grids shaped like the tabs that needed each rule, with the
    look-alikes each rule must leave alone."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    # ---- the engineer's column: a misspelt caption ...
    check("misspelt engineer captions", [bool(ENGINEER_RE.search(s)) for s in (
        "ENGINEER OPION OF COST", "Engineer's Opinion of Cost", "Enginer Opinon of Probable Cost",
        "Opinion of Probable Construction Cost", "Engineer's Probable Cost",
        "Engineers Estimated Construction Cost")], [True] * 6)
    check("firms that bid stay bidders", [bool(ENGINEER_RE.search(s)) for s in (
        "WG Engineering & Construction, LLC", "Knight Engineering & Construction", "Opinion Construction",
        "Cost Plus Construction", "JABG Construction & Engineer (Thomas 11 Development LLC)",
        "Hanna Survey and Engineering LLC")], [False] * 6)
    # ... and a column named for the firm whose letterhead heads the tab
    head = ["Hanna Survey and Engineering LLC", "Consulting Engineers Bid Tabulation Report",
            "Bid Opening Date: 08/12/2025 Intersection Design and Improvements",
            "Project Item Information Hanna Survey and Engineering LLC Palmer Hall Construction LLC XIT"]
    recs = [{"bidder_raw": b, "is_engineer_estimate": False} for b in (
        "Hanna Survey and Engineering LLC", "Palmer Hall Construction LLC", "Farier Consulting LLC")]
    check("letterhead firm's column is the estimate",
          (mark_preparer_columns(recs, head), [r["is_engineer_estimate"] for r in recs]), (1, [True, False, False]))
    check("letterhead over a profession line",
          preparer_firms(["BIRKHOFF, HENDRICKS & CARTER, L.L.P.", "PROFESSIONAL ENGINEERS", "Dallas, Texas"]),
          {"birkhoff hendricks & carter"})
    check("a names line is no letterhead",
          preparer_firms(["Harry McKillop Illumination City of McKinney", "CIP PROJECT TR2021",
                          "BEAN ELECTRICAL DURABLE SPECIALTIES GROVES ELECTRICAL MELS ELECTRIC WG ENGINEERING"]),
          set())
    check("a contractor's own name line is no letterhead",
          preparer_firms(["ACME Paving, Inc.", "Bid Tabulation", "Engineering Department"]), set())
    check("no letterhead beyond the first lines",
          preparer_firms(["CITY OF X", "BID TABULATION", "Project 12", "Bid date", "Notes", "Page 1",
                          "Halff Engineering LLC", "Consulting Engineers"]), set())

    # ---- names: form answers, award remarks, legends, contact lines, captions, placeholders
    check("not names", [looks_like_bidder(s) for s in (
        "Recommended for Award", "light gray shading - line item error", "Yes", "No", "N/A",
        "Contact: Mike Atkins, Pres.", "Apparent Low Bidder", "Lowest Responsive Bidder",
        "* denotes a mathematical error", "2nd LOWEST", "LOWEST BIDDER", "Bid Bond: 5% G.A.B",
        "Addendum #1: Acknowledged (5/28/2021)")], [False] * 13)
    check("names", [looks_like_bidder(s) for s in (
        "Aushill Construction, LLC", "Legend Construction", "Highland Paving Co.", "Contact Construction LLC",
        "Low Water Crossing Builders, Inc.", "308 Construction", "Bond Construction Co.",
        "Highest Quality Paving", "Second Street Builders")], [True] * 9)
    check("contact lines and template placeholders leave the name", [strip_address(s) for s in (
        "Aushill Construction, LLC\nContact: Chuka Anumele, Pres.",
        "Contractor 7 Address Line 1 Address Line 2",
        "Saber Development Corp. P . O . Box 540186 Dallas,",
        "Address City, State",
        "308 Construction",
        "1704 Keller Pkwy",
        "4999 Keller Haslet Rd.",
        "100 Industrial Services Hwy")],
          ["Aushill Construction, LLC", "Contractor 7", "Saber Development Corp.", "Address", "308 Construction",
           "", "", ""])        # (a bare 'Address' label stays: caption rows are found by such labels)
    check("a bidder block's caption", [_block_label_strip(s) for s in (
        "Bidders Name & Address Texas Standard Construction Ltd", "Bidder's Name and Address ACME Paving",
        "Name of Bidder: Bravo Construction", "Contractor Jeske Construction Company Address",
        "Bidders Name & Address", "Contractors Plus Roofing & Construction, LLC")],
          ["Texas Standard Construction Ltd", "ACME Paving", "Bravo Construction",
           "Jeske Construction Company", "Bidders Name & Address", "Contractors Plus Roofing & Construction, LLC"])
    # a bidder form: labels in the price column, values in the total column (Forney)
    E = ""
    fg = [["OWNER:", "CITY OF X", E, E, "Contractor", "S-Co Incorporated", "Contractor", "ALLTEX SITE SERVICES, LLC"],
          ["PROJECT:", "WATER CONNECTION", E, E, "Address", "2329 COUNTY ROAD 348", "Address", "10553 FM 1390"],
          [E, E, E, E, "City", "JEWETT", "City", "SCURRY"],
          ["ENGINEER:", "Some Engineers, Inc.", E, E, "State", "TEXAS, 75846", "State", "TEXAS, 75158"],
          ["BID DATE:", "8-Aug-23", E, E, "Phone", "903-390-6733", "Phone", "214-803-7988"],
          ["ITEM NO.", "DESCRIPTION", "QUANTITY", "UNIT", "UNIT PRICE", "TOTAL AMOUNT", "UNIT PRICE", "TOTAL AMOUNT"],
          ["P.1", "Mobilization", "1", "LS", "20,800.00", "$20,800.00", "$23,250.00", "$23,250.00"]]
    check("a bidder form's firms", bidder_names_for(fg, 5, [(4, 5), (6, 7)]),
          {4: "S-Co Incorporated", 6: "ALLTEX SITE SERVICES, LLC"})
    # a rank number over each firm, read into the name cell (Watauga)
    rg = [[E, E, E, E, "Engineer's Estimate", E, "7 2L Construction LLC", E, E, "8 AT Construction LLC", E, E],
          ["ITEM NO.", "DESCRIPTION OF ITEM", "UNIT", "BID QUANTITY", "UNIT PRICE", "AMOUNT", "UNIT PRICE", "AMOUNT",
           "Ratio to Engineer", "UNIT PRICE", "AMOUNT", "Ratio to Engineer"],
          ["1", "Remove Existing Asphalt Pavement", "SY", "7,922", "$ 1.50", "$ 11,883.00", "$ 14.00", "$ 110,908.00",
           "9.33", "$ 20.00", "$ 158,440.00", "13.33"]]
    check("rank numbers over the firms", bidder_names_for(rg, 1, [(4, 5), (6, 7), (9, 10)]),
          {4: "Engineer's Estimate", 6: "2L Construction LLC", 9: "AT Construction LLC"})
    one = [list(r) for r in rg]
    one[0][6], one[0][9] = "308 Construction", "Beta Paving LLC"
    check("a lone number is the firm's", bidder_names_for(one, 1, [(4, 5), (6, 7), (9, 10)]),
          {4: "Engineer's Estimate", 6: "308 Construction", 9: "Beta Paving LLC"})
    # the firms above a block of form rows (Dallas County's Cockrell Hill tab)
    E = ""
    g = [[E, E, E, E, "Vendor No. 1 - Lowest Bidder #1", E, "Vendor No. 2 - #2 Bidder", E],
         [E, "PROJECT: X", E, E, "Aushill Construction, LLC 2919 Commerce Street, Suite 700", E,
          "Atkins Brothers Equipment Co.", E],
         [E] * 8,
         [E, E, E, E, "Contact: Chuka Anumele, Pres.", E, "Contact: Mike Atkins, Pres.", E],
         [E, "Bid Bond Received", E, E, "Yes", E, "Yes", E],
         [E, "Addendums 1 - 3 Acknowledged", E, E, "Yes", E, "Yes", E],
         [E, "MWBE / SBE Firm", E, E, "Yes", E, "No", E],
         [E, "Dallas County TaxPayer", E, E, "Yes", E, "No", E],
         [E, E, E, E, E, E, "light gray shading - line item error", E],
         [E, E, E, E, "Recommended for Award", E, E, E],
         ["ITEM", "DESCRIPTION", "UNIT", "QUANTITY", "UNIT PRICE", "EXTENSION", "UNIT PRICE", "EXTENSION"],
         ["100", "Preparing Right-Of-Way", "STA", "24.0", "$ 250.00", "$ 6,000.00", "$ 10.00", "$ 240.00"],
         ["104", "Removing Concrete", "SY", "2,700", "$ 10.00", "$ 27,000.00", "$ 2.00", "$ 5,400.00"]]
    r, _a = rows_from_grid(g, "t.pdf", "p1t0", {})
    check("firms above a block of form rows",
          sorted({x["bidder_raw"] for x in r}), ["Atkins Brothers Equipment Co.", "Aushill Construction, LLC"])
    # ... the window widens only by form rows: eight empty rows still end it
    g2 = [g[1]] + [[E] * 8 for _ in range(8)] + g[10:]
    r2, _a = rows_from_grid(g2, "t.pdf", "p1t0", {}, allow_headerless=False)
    check("empty rows still count against the walk", sorted({x["bidder_raw"] for x in r2}), [""])

    # ---- a price caption stacked over two header rows (Mansfield's Brinsap bridge repair tab)
    g = [["BID TABULATION", E, E, E, E, E, E, E],
         ["2023 BRIDGE REPAIRS", E, E, E, E, E, E, E],
         ["DATE:", "FEBRUARY 28, 2025", E, E, E, E, E, E],
         [E, E, E, E, "GROD CONSTRUCTION", E, "KLUTZ CONSTRUTION", E],
         ["ITEM", E, E, E, "UNIT", E, "UNIT", E],
         ["NO.", "DESCRIPTION", "UNITS", "QUANTITY", "COST", "AMOUNT", "COST", "AMOUNT"],
         ["101", "MOBILIZATION", "LS", "1", "$20,000.00", "$20,000.00", "$46,985.00", "$46,985.00"],
         ["104", "INSTALL TYPE R STONE RIPRAP", "CY", "35", "$300.00", "$10,500.00", "$195.00", "$6,825.00"],
         ["109", "INSTALL 12\" GABION MATTRESS", "SY", "270", "$175.00", "$47,250.00", "$215.00", "$58,050.00"]]
    r, _a = rows_from_grid(g, "t.pdf", "p1t0", {})
    check("stacked price captions", (len(r), sorted({x["bidder_raw"] for x in r}),
                                     sorted({(x["item_no"], x["quantity"], x["unit"]) for x in r})[:1]),
          (6, ["GROD CONSTRUCTION", "KLUTZ CONSTRUTION"], [("101", 1.0, "LS")]))
    check("a caption whole on one row is no stack",
          stacked_caption_header([["ITEM", "DESCRIPTION", "UNIT", "QTY", "UNIT PRICE", "TOTAL"],
                                  ["1", "Mobilization", "LS", "1", "$5.00", "$5.00"]]), None)
    check("a data row is never stacked onto",
          stacked_caption_header([["1", "Mobilization", "LS", "1", "UNIT", "5"],
                                  ["NO.", "DESCRIPTION", "UNITS", "QTY", "COST", "AMOUNT"]]), None)

    # ---- a price column proved by its arithmetic, in per-bidder blocks (Josephine's ditch tab)
    g = [["ITEM #", "ITEM DESCRIPTION", "Anchor Contracting, LLC Sulphur Springs, TX", E, E, E,
          "Akin Excavation, LLC Terrell, TX", E, E, E],
         [E, E, "Unit", "Qty", "Estimated Quanity", "Total", "Unit", "Qty", "Estimated Quanity", "Total"],
         ["1", "Roadside drainage ditch", "LF", "11,720", "$6.00", "$70,320.00", "LF", "11,720", "$18.77",
          "$219,984.40"],
         ["2", "Remove and replace 12\" CMP", "EA", "34", "$1,900.00", "$64,600.00", "EA", "34", "$693.60",
          "$23,582.40"],
         ["3", "Remove and replace 15\" CMP", "EA", "3", "$2,500.00", "$7,500.00", "EA", "3", "$830.10",
          "$2,490.30"],
         ["5", "Mobilization", "LS", "1", "$16,000.00", "$16,000.00", "LS", "1", "$28,000.00", "$28,000.00"],
         [E, "TOTAL OF ALL BID ITEMS", E, E, E, "$169,220.00", E, E, E, "$277,546.54"]]
    st = {}
    r, _a = rows_from_grid(g, "t.pdf", "p1t0", st)
    tot = {}
    for x in r:
        tot[x["bidder_raw"]] = round(tot.get(x["bidder_raw"], 0) + x["quantity"] * x["unit_price"], 2)
    check("per-bidder blocks, price proved by arithmetic", (len(r), tot),
          (8, {"Anchor Contracting, LLC": 158420.0, "Akin Excavation, LLC": 274057.1}))
    one = [[E, E, "HD Cooks Rock Solid, INC. Roanoke, TX", E, E, E]] + [row[:6] for row in g[1:]]
    one[0][0], one[0][1] = "ITEM #", "ITEM DESCRIPTION"
    r, _a = rows_from_grid(one, "t.pdf", "p3t0", {})
    check("one block", (len(r), sorted({x["bidder_raw"] for x in r})), (4, ["HD Cooks Rock Solid, INC."]))
    bad = [list(row) for row in g]
    for row in bad[2:6]:
        row[4] = "$1.00"
    check("no proof, no price column", proved_price_blocks(bad), None)
    own = [list(row) for row in g]
    own[2][7] = "9,999"
    own[3][7] = "99"
    check("bidder-specific quantities are not one row", proved_price_blocks(own), None)

    for f in fails:
        print("FAIL round-10 rule: " + f)
    print("round-10 rules (.31): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _round8_selftest():
    """Round 8 (.29): families and sizes from the dollar-ranked municipal diagnosis
    (reports/parser_round8.md), and the item number + quantity read into the end of a description."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    def fam(d):
        return item_family(norm_desc(d))

    for d, want in (
            # geotextile -- and what stays where it was
            ("Paving Fabric (Petromat)", "geotextile"),
            ("HEAVY DUTY WEED BARRIER FILTER FABRIC", "geotextile"),
            ("POLYSHEETING MOISTURE BARRIER", "geotextile"),
            ("Moisture Barrier (10 mil poly sheeting)", "geotextile"),
            ("10 mil Poly Moisture Barrier", "geotextile"),
            ("Geotextile", "geotextile"),
            ("TYPE 2 FILTER FABRIC", "geotextile"),
            ("Installation of Paving Fabric (Petromat) to include tack coat, materials", "geotextile"),
            ('12" Grouted Rock Riprap on Filter Fabric and Gravel Bedding', "riprap_stone"),
            ('Colorado River Rock 5" Deep 2-4" Avg Dia incl Filter Fabric', "landscape_material"),   # the rock, fabric included
            ('1" Limestone Gravel and 5 oz Geotextile Weed Barrier', "other"),
            ("Install 6 foot chain link construction fencing with filter fabric", "fence"),
            ("Geogrid", "subgrade_stab"),
            ("Silt Fence", "erosion_control"),
            # seeding / sod
            ("HYDRAMULCH (TCE, SE) (PKWY)", "seeding_sod"),
            ("Hydro-Mulch", "seeding_sod"),
            ("Revegetation", "seeding_sod"),
            ("Restoration of Parkways and Yards (No Irrigation)", "seeding_sod"),
            ("RESTORE PARKWAYS, MEDIANS, AND DISTURBED AREAS", "seeding_sod"),
            ("Furnish, Install, Water & Establish Vegetation for Disturbed Area", "seeding_sod"),
            ("Turfgrass Planting", "seeding_sod"),
            ("Restore Irrigation System in Parkway", "irrigation"),
            ("Restoration of Parkway/Yards Landscape/Irrigation", "irrigation"),
            # subgrade / base / pavement layers
            ('Full-Depth Reclamation - 8" depth, 22\' width', "subgrade_stab"),
            ("FULL DEPTH RECLAMATION", "subgrade_stab"),
            ('Pulvermix 14" Depth', "subgrade_stab"),
            ("Rework and Scarify Existing Base", "subgrade_stab"),
            ('REWORK BS MATL (TY C)(8")(ORD COMP)', "subgrade_stab"),
            ('CEMENT TRT (EXISTING MATL)(NEW BASE)(6")', "subgrade_stab"),
            ('CEMENT SLURRY STABILIZATION (RATE OF 40LBS @ 8")', "subgrade_stab"),
            ("Furnish Cement For Mixing (36 lb./S.Y.)", "subgrade_stab"),
            ("CEMENT", "subgrade_stab"),
            ("Scarify & Remix Existing Asphalt & Base Material to a depth of 6-inches of Cement Treated "
             "Material", "subgrade_stab"),
            ('8" CRUSHED CONCRETE', "flex_base"),
            ('INSTALL UNIFORMLY 6" CRUSHED STONE', "flex_base"),
            ("CRUSHED ROCK FOR PAVING REPAIR", "flex_base"),
            ("Hydromulch disturbed areas outside of crushed stone", "seeding_sod"),
            ("Crushed Stone Bedding for Pipe", "other"),
            ('12" REINFORCED CONCRETE ROADWAY PAVEMENT (4,000 PSI)', "conc_pavement"),
            ("RC Pavement Class C 3,600 PSI 8 in Roadway", "conc_pavement"),
            ('6" Concrete Panel Replacement (Full Depth Repair)(Sawcut Included)', "conc_pavement"),
            ('PLAN ASPH CONC PAV(0" TO 2-1/4")', "pavement_milling"),
            ("Cold Milling 6 Feet Width and 2 Inches deep.", "pavement_milling"),
            ("Cold milling and overlay", "asphalt_pavement"),
            ('RMV (0"-12") TRT/UNTRT BASE & ASPH PAV', "demo_pavement"),
            ("RMV/REPL VIA SAND FILL PLASTIC BARRELS", "embankment_fill"),
            ("SP MIXES (SP-C)(SAC-B)(PG64-22)", "asphalt_pavement"),
            ('FLEXIBLE PAVEMENT STRUCTURE REPAIR (12")', "asphalt_pavement"),
            ("INTERSECTIONS (ACP)", "asphalt_pavement"),
            ("DRIVEWAYS (ACP)", "driveway"),
            ("POTHOLE REPAIR (STANDARD)", "asphalt_pavement"),
            ("Pothole Existing Utilities", "other"),
            ("OBLITERATING ABANDONED ROAD", "demo_pavement"),
            ('SALV, HAUL & STKPL RCL ASPH PV (2")', "demo_pavement"),
            ("Rout and Seal Concrete Cracks", "surface_treatment"),
            ("Penetrating Concrete Surface Treatement", "surface_treatment"),
            ("DRIVEWAYS (SURF TREAT)", "driveway"),
            # valve vs assembly, hydrants, adjustments
            ("3-inch Combination Air Valve Assembly", "valve_assembly"),
            ('Combination Air Release Valve (6")', "valve_assembly"),
            ("8-INCH BLOW OFF VALVE", "valve_assembly"),
            ('Furnish & Install 2" Manual Flush Point', "valve_assembly"),
            ("Demolition Blow Off Assembly", "other"),   # no removal rule reads "demolition"; not an assembly
            ("18-inch Gate Valve", "valve_hydrant"),
            ('Butterfly Valve (36") & Vault', "valve_hydrant"),
            ("Fire Hydrant Assembly", "fire_hydrant"),
            ('Fire Hydrant with 6" Gate Valve', "fire_hydrant"),
            ('Remove and replace fire hydrant assembly, including 6" valve, tee and lead', "fire_hydrant"),
            ("Install Fire Hydrant Extension", "valve_hydrant"),
            ('Furnish & Install 6" C-900 PVC Fire Hydrant Lead Including Connections', "valve_hydrant"),
            ("Relocate Existing Fire Hydrant", "relocate_reset"),
            ("Remove Existing Fire Hydrant", "demo_utility"),
            ("Adjust Water Valve Stack, Complete in Place", "adjust_to_grade"),
            ("Adjust Existing Valve Box to Final Grade", "adjust_to_grade"),
            ("Valve Box Adjustment", "adjust_to_grade"),
            ("ADJUSTING MANHOLES", "adjust_to_grade"),
            ("Adjust Manhole to Grade", "adjust_to_grade"),
            ("Adjust Existing Water Meter Box to Finished Grade", "adjust_to_grade"),
            ('Existing Water Main Vertical Adjustment 4" to 8"', "water_pipe"),
            ("Adjust Existing Irrigation", "irrigation"),
            ("Remove and Reset Mailbox", "relocate_reset"),
            # traffic signal, markings
            ("INS TRF SIG PL AM (S) 1 ARM (48) LUM", "traffic_signal"),
            ("INSTALL HWY TRF SIG (ISOLATED)", "traffic_signal"),
            ("DRILL SHAFT (TRF SIG POLE) (36 IN)", "drill_shaft"),
            ("TRF SIG CBL (TY A)(14 AWG)(7 CONDR)", "electrical_lighting"),
            ("PED DETECT PUSH BUTTON (APS)", "traffic_signal"),
            ("REMOVAL OF PEDESTRIAN PUSH BUTTONS", "demo_other"),
            ("BACKPLATE W/REF BRDR(3 SEC)(VENT)ALUM", "traffic_signal"),
            ("INSTALL RDSD FLSH BCN ASSM (SOLAR PWRD)", "traffic_signal"),
            ('4" RPM TY II C-R', "pavement_marking"),
            ('REFL PAV MRK TY I (W)24"(SLD)(100MIL)', "pavement_marking"),
            ("Traffic Button / RPM", "pavement_marking"),
            # landscape, trees
            ("FLAME ACANTHUS, 1 GAL (ORNAMENTAL GRASS)", "landscape_planting"),
            ("PLANT MATERIAL (5 GAL)", "landscape_planting"),
            ('Furnish & Install Annual Color - 4"pot', "landscape_planting"),
            ("SEASONAL COLOR (IN POTS)", "landscape_planting"),
            ("Pink Muhly Grass", "landscape_planting"),
            ("PLANT MATERIAL (45 GAL TREE)", "tree_install"),
            ("4-INCH MINIMUM CALIPER TREES", "tree_install"),
            ('LARGE CANOPY TREE (4" CALIPER)', "tree_install"),
            ('Hardwood Mulch Shade Tree Rings, Planting Area 2" Deep', "seeding_sod"),
            ("Prime Coat (MC-30) 0.20 Gal/SY", "surface_treatment"),
            ("Bed Prep Shrubs/Grasses Complete and in Place", "seeding_sod"),
            ("LOOSE AGGR FOR GROUNDCOVER (TYPE I)", "landscape_material"),
            # bypass pumping
            ("Bypass Pumping", "bypass_pumping"),
            ("Temporary Sewage Bypass Pumping for Gravity Outfall Sewer Improvements", "bypass_pumping"),
            ("WASTEWATER FLOW CONTROL", "bypass_pumping"),
            ("Sanitary Sewer Bypass Pumping", "bypass_pumping"),
            ('16" Vertical Gate Valve w/o By-Pass', "valve_hydrant"),
            ('Line Stop w/Bypass at 24" RCCP', "other"),
            ("Furnish & Install 5' Diameter Cast in Place Manhole, Including All Bypass Pumping", "manhole"),
            ("R&R Wooden Fence for Bypass Pumping Access", "fence"),
            # concrete splits
            ("CONCRETE STRUCTURE REPAIR (VERTICAL & OVERHEAD)", "concrete_repair"),
            ("BRIDGE JOINT REPAIR (ARMOR)", "concrete_repair"),
            ("Concrete Pavement Repair", "conc_pavement"),
            ('Install 2" HMAC compacted along concrete repairs', "asphalt_pavement"),
            ("PRESTR CONC GIRDER (TX46)", "bridge_concrete"),
            ("PRESTR CONC BOX BEAM (5B20)", "bridge_concrete"),
            ("Prestressed Concrete Beams (TX46)", "bridge_concrete"),
            ("CL C CONC (CAP)(HPC)", "bridge_concrete"),
            ("REINF CONC SLAB (HPC) (BRIDGE)", "bridge_concrete"),
            ("APPROACH SLAB (HPC)", "bridge_concrete"),
            ("CL C CONC (MISC)", "concrete_misc"),
            ("CONCRETE FOOTING", "concrete_misc"),
            ("Concrete Beam (Grade Control)", "conc_beam"),
            ("8'x5' Reinforced Concrete Box Culvert", "box_culvert"),
            ("Concrete pier (Augger Cast Pile) & Cap", "drill_shaft"),
            ("24-inch concrete pier foundation", "drill_shaft"),
            ("Concrete Pier Cap Class A", "concrete_misc"),
            ("Remove Ex. Concrete Pier", "demo_other"),
            ("Low Profile Concrete Barrier Installation & Moving (TYPE 1)", "conc_barrier"),
            ("Barrier Free Ramp", "barrier_free_ramp"),
            ("INSTALL CONCRETE WASHOUT PIT", "erosion_control"),
            ("Repair Washout Area for Existing Headwall", "headwall"),
            # abbreviations
            ("EMBANK (FNL)(DC)(TY C)", "embankment_fill"),
            ("JCTBOX (COMPL)(PJB)(4FTX4FT)", "inlet_structure"),
            ('16" WATER BOTOC (DWU)', "encasement"),
            ('36" Reinforced Concreate Pipe Class III', "storm_pipe"),
            ("24-Inch HP Storm", "storm_pipe"),
            ("TxDOT 169 7001 SOIL RET BLKT (SL_MOD_CLAY_SHORT)", "erosion_control"),
            ("PREPARING R.O.W.", "site_prep_clearing"),
            ("Prepare and Restore Right-of-Way", "site_prep_clearing"),
            ("ROCK NAIL ANCHORS", "rock_anchor"),
            # a pipe that includes its own test; PVC sewer; concrete-pavement grinding; sodding for a trail
            ('8" PVC DR-14 WATER PIPE, FITTINGS, BLOCKING, TESTING, EMBEDMENT', "water_pipe"),
            ("12 in PVC sewer open cut w/CCTV", "sanitary_pipe"),
            ("DUCTILE IRON PIPE FITTINGS", "pipe_fittings"),
            ("Storm Sewer Television Inspection", "testing_inspection"),
            ("CCTV Inspection Storm Sewer (42 in - 72 in)", "testing_inspection"),
            ("Manhole Vacuum Testing", "testing_inspection"),
            ("Water Line Testing", "testing_inspection"),
            ('8" SDR 26 PVC Sanitary Sewer', "sanitary_pipe"),
            ("CONTINUOUS DIAMOND GRINDING CONCRETE PAVEMENT", "pavement_milling"),
            ("TEXTURING CONCRETE PAVEMENT", "pavement_milling"),
            ('8" Reinforced Concrete Pavement', "conc_pavement"),
            ("SOLID BLOCK SODDING FOR TRAIL REPLACEMENT", "seeding_sod"),
            # landscape material, compost, temporary asphalt
            ('2" EAGLE BLACK GRAVEL (4" DEPTH)', "landscape_material"),
            ('Colorado River Rock 5" Deep 2-4" Avg Dia', "landscape_material"),
            ("TEJAS BLACK GRAVEL (1.5\" DIAMETER)", "landscape_material"),
            ("Decomposed Granite", "landscape_material"),
            ("LOOSE AGGR FOR GROUNDCOVER (TYPE II)", "landscape_material"),
            ("Landscaping Boulder (1.5 Ton Min)", "landscape_material"),
            ("Remove River Rock", "demo_other"),
            ("Limestone Boulder Retaining Walls", "retaining_wall"),
            ('12" MIX COMPOST AT A PLANTING AREA', "seeding_sod"),
            ("General Use Compost", "seeding_sod"),
            ("Compost Filter Sock", "other"),
            ("ASPHALT MATERIAL FOR TRAFFIC MAINTENANCE", "asphalt_pavement"),
            ('ASPHALT TRANSITION (3") TY B', "asphalt_pavement"),
            # from the 60-case audit
            ("APS PUSH BUTTONS AND SIGN ASSEMBLIES (FURNISH & INSTALL)", "traffic_signal"),
            ("Furnish and Install Traffic Sign", "signing"),
            ('3"-5" Crushed Limestone Rock', "other"),
            ('6" Crushed Limestone Base', "flex_base"),
            ("FURNISH AND INSTALL IRRIGATION ALONG TRAIL", "irrigation"),
            ('10\' Concrete Trail (6" Thick)', "sidewalk")):
        check("family %r" % d, fam(d), want)
    # a fire hydrant has no size; a gate valve keeps its diameter; a box culvert its opening area
    check("hydrant unsized", extract_size_in(norm_desc('Fire Hydrant with 6" Gate Valve')), None)
    check("gate valve sized", extract_size_in(norm_desc('8" Gate Valve and Valve Box')), 8.0)
    check("air valve sized", extract_size_in(norm_desc('3" Combination Air Release Valve')), 3.0)
    check("box culvert area", extract_size_in(norm_desc("8'x5' Reinforced Concrete Box Culvert")), 40.0)
    # family_text reads abbreviations; desc_norm is unchanged
    check("rmv alias", family_text("rmv 2 in 6 in trt/untrt base asphalt pav"),
          "remove 2 in 6 in trt/untrt base asphalt pav")
    check("rmv/repl kept", family_text("rmv/repl via sand fill plastic barrels"),
          "rmv/repl via sand fill plastic barrels")
    check("desc_norm unchanged", norm_desc("RMV STAB BS & ASPH PAV"), "rmv stab bs asphalt pav")

    # the item number and quantity read into the end of a description
    def row(item, d, q, sheet="p1"):
        return {"src_file": "f.pdf", "src_sheet": sheet, "item_no": item, "description": d,
                "quantity": q, "desc_norm": norm_desc(d)}
    rs = [row("#0-1", "MOBILIZATION (5% MAX) 1 1", 1.0),
          row("#0-7", "SILT FENCE 7 9856", 9856.0),
          row("#0-14", "INSTALL 48-INCH DIP CLASS 200 WATER PIPE BY OPEN CUT 14 4105", 4105.0),
          row("#0-14", "INSTALL 48-INCH DIP CLASS 200 WATER PIPE BY OPEN CUT 14 4105", 4105.0),
          row("#0-20", "18 in RCP Class III 20 20", 20.0),
          row("#0-21", "Concrete Collar 21 3", 4.0),
          row("#0-22", "12 in Gate Valve 2", 2.0)]
    check("trailing item / qty: rows changed", strip_trailing_item_quantity(rs), 5)
    add_classes(rs)
    check("trailing item / qty: text", [r["description"] for r in rs],
          ["MOBILIZATION (5% MAX)", "SILT FENCE", "INSTALL 48-INCH DIP CLASS 200 WATER PIPE BY OPEN CUT",
           "INSTALL 48-INCH DIP CLASS 200 WATER PIPE BY OPEN CUT", "18 in RCP Class III",
           "Concrete Collar 21 3", "12 in Gate Valve 2"])
    check("trailing item / qty: the class of the repaired wording", rs[0]["item_family"], "mobilization")
    two = [row("#0-1", "MOBILIZATION 1 1", 1.0, "q"), row("#0-2", "BONDS 2 1", 1.0, "q")]
    check("trailing item / qty: two on a sheet is no layout", strip_trailing_item_quantity(two), 0)
    # trench safety (per LF) printed EA by the hundred loses its unit; a trench-safety plan (EA x 1) does not
    check("trench safety EA x 1514 suspect", ea_quantity_suspect({"unit": "EA", "quantity": 1514.0,
          "item_family": "trench_safety", "desc_norm": "trench safety for storm drain systems"}), True)
    check("trench safety plan EA x 1 kept", ea_quantity_suspect({"unit": "EA", "quantity": 1.0,
          "item_family": "trench_safety", "desc_norm": "trench safety plan"}), False)

    for f in fails:
        print("FAIL round-8 rule: " + f)
    print("round-8 rules (.29): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _units_codes_selftest():
    """Round 7 (.28): linear EA items, code-only descriptions, LF sidewalk
    widths, TxDOT item 500 (reports/harvest_city_2026-11-20.md and
    harvest_city2_2026-11-20.md section 4)."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    def fam(d):
        return item_family(norm_desc(d))

    # 1. linear EA: tracer wire, tape, bedding (and what stays EA)
    for d, f, q, want in (
            ("Tracer Wire", None, 4530.0, True),
            ("Furnish and Install #12 Tracer Wire", None, 150.0, True),
            ("Locator Wire for PVC Water Line", None, 2400.0, True),
            ("Detectable Warning Tape", None, 1200.0, True),
            ("Tracer Wire", None, 60.0, False),
            ("Tracer Wire Test Station", None, 120.0, False),
            ("Tracer Wire Access Box", None, 150.0, False),
            ("Electrical Tape", None, 300.0, False),
            ("Teflon Tape", None, 200.0, False),
            ("Cement Stabilized Sand Embedment", None, 40.0, True),
            ("Cement Stabilized Sand Bedding", None, 350.0, True),
            ("Cement Stabilized Sand Embedment", None, 12.0, False),
            ("BEDDING AND TOWELS: BLANKET: BED 62'' x 80'' WHITE OR GRAY", None, 400.0, False),
            ('1" SDR-9 Class 250 Poly Water Service & Water Meter, Including Fittings & Embedment', None, 38.0, False),
            ("FURNISH & INSTALL NEW FIRE HYDRANT. INCLUDING 6\" FH LEADS, CONNECTIONS, FITTINGS, EMBEDMENT, BACKFILL",
             None, 120.0, False),
            ('CONDT (PVC) (SCHD 40) (6")', None, 1240.0, True),
            ('24" DIP Water Line', None, 943.0, True),
            ("Flowable Fill Collar", None, 40.0, False)):
        dn = norm_desc(d)
        r = {"unit": "EA", "quantity": q, "desc_norm": dn, "item_family": f or item_family(dn)}
        check("EA x %g %r suspect" % (q, d), ea_quantity_suspect(r), want)
    check("linear EA in LF stays", ea_quantity_suspect({"unit": "LF", "quantity": 4530.0,
          "desc_norm": "tracer wire", "item_family": "other"}), False)

    # 4. mobilization: TxDOT item 500, its bid code, a doubled i
    for d, want in (
            ("TxDOT Item 500", "mobilization"),
            ("TXDOT ITEM 500 (5% MAX)", "mobilization"),
            ("Item 500 Mobilization", "mobilization"),
            ("ITEM NO. 500", fam("ITEM NO. 500")),
            ("MOBILIZATION MOBILIZATION (TXDOT ITEM 500)", "mobilization"),
            ("500-6001 6001 EQUIPMENT ETC)", "mobilization"),
            ("Mobiliization (MAX 5% OF BID TOTAL)", "mobilization"),
            ("SW3P IMPLEMENTATION (TXDOT ITEM 506)", fam("SW3P IMPLEMENTATION (TXDOT ITEM 506)")),
            ("Item 500.1 Sidewalk", fam("Item 500.1 Sidewalk")),
            ("Mobile Odor Control Units", "other"),
            ("Automobile allowance", "contingency"),
            ("500 LF of 8\" PVC", fam("500 LF of 8\" PVC"))):
        check("family %r" % d, fam(d), want)
    check("item 500.1 is not mobilization", fam("Item 500.1 Sidewalk") != "mobilization", True)
    check("a bare item 500 is not mobilization", fam("ITEM NO. 500") != "mobilization", True)
    check("SW3P item 506 is not mobilization", fam("SW3P IMPLEMENTATION (TXDOT ITEM 506)") != "mobilization", True)

    # 3. LF sidewalk / trail width in feet
    for d, want in (
            ("6' Concrete Sidewalk", 6.0),
            ("6\u2019 Concrete Sidewalk", 6.0),
            ("5-foot-wide Concrete Sidewalk", 5.0),
            ("4-foot-Wide Concrete Sidewalk", 4.0),
            ("5 ft Sidewalk", 5.0),
            ("12' wide Concrete Hike and Bike Trail / Pedestrian paving, 6\" thick concrete", 12.0),
            ("Construct 4-inch concrete sidewalk, 5-ft in width", 5.0),
            ("Excavate soil and install New class \"A\" Concrete sidewalkwidth6ft.atminimumdepth", 6.0),
            ("10' Concrete Trail", 10.0),
            ('60" wide concrete sidewalk', 5.0),
            ("Trail - Boardwalk - Metal Grating 8 ft Width", 8.0),
            ("Sidewalk Lug", None),
            ("4\" Thick Reinforced Concrete Sidewalk with Curb", None),
            ("6' tall retaining wall integral with sidewalk", None),
            ("Trail - Fishing Pier - Metal Grating 15' Fishing Area", None),
            ("4' x 6' Concrete Pad", None),
            ("matchexisting widthupto5 ft", None),
            ("2' Concrete Sidewalk", None),
            ("Sidewalk 6' W/ curb", None)):
        check("width_ft %r" % d, width_ft(d), want)
    check("LF sidewalk row: width", lf_width_size({"unit": "LF", "item_family": "sidewalk",
          "description": "6' Concrete Sidewalk", "size_in": None}), 6.0)
    check("LF sidewalk row without width: unsized", lf_width_size({"unit": "LF", "item_family": "sidewalk",
          "description": "4\" Thick Reinforced Concrete Sidewalk", "size_in": 4.0}), None)
    check("SY sidewalk row keeps its thickness", lf_width_size({"unit": "SY", "item_family": "sidewalk",
          "description": "6' wide 4\" sidewalk", "size_in": 4.0}), 4.0)
    check("LF boardwalk on a trail: unsized", lf_width_size({"unit": "LF", "item_family": "sidewalk",
          "description": "Trail - Boardwalk - Metal Grating 8 ft Width", "size_in": None}), None)
    check("LF curb keeps its size", lf_width_size({"unit": "LF", "item_family": "curb_gutter",
          "description": "6' wide 6\" curb", "size_in": 6.0}), 6.0)

    # 2. code-only descriptions
    for d, want in (("P2)", True), ("P01", True), ("A2-1", True), ("[02513]", True), ("321723", True),
                    ('9" X 42"', True), ("", True), ("ALT-A-1", True), ("(6)\" 321650", True),
                    ("SOD", False), ("Mobilization", False), ('18" RCP', False), ("BLOCK SOD", False)):
        check("desc_is_code_only %r" % d, desc_is_code_only(d), want)
    for it, d, want in (
            ("1. Mobilization", "", ("1", "Mobilization")),
            ("#1-2 Mobilization TX DOT LS 1", "", ("1-2", "Mobilization")),
            ("#1-1 Project Sign 15813 EA 1", "", ("1-1", "Project Sign")),
            ("MOBILIZATION", "17113", ("", "MOBILIZATION")),
            ("329223 SODDING", "1642", ("", "329223 SODDING")),
            ("REMOVE TREES", "P05", ("P05", "REMOVE TREES")),
            ("B-1 Reinforced Concrete Pipe (Class III)", '(18")', ("B-1", 'Reinforced Concrete Pipe (Class III) (18")')),
            ("1-1 024100 GENERAL SITE PREPARATION", "1", ("1-1", "GENERAL SITE PREPARATION")),
            ("Mobilization, Bonds, Insurance and all Permitting", "", ("", "Mobilization, Bonds, Insurance and all Permitting")),
            ("P10", "P2)", None),
            ("ALT-A-1 JOHNSTON PRODUCTS CUSTOM FENCE PANEL 120 LF ALT-A-2 AMERISTAR ORNAMENTAL FENCE", "", None)):
        check("_split_item_words %r | %r" % (it, d), _split_item_words(it, d), want)

    def row(item, desc, unit, q, bidder="A", f="f.pdf", sheet="p1t0"):
        return {"src_file": f, "src_sheet": sheet, "item_no": item, "description": desc, "desc_norm": norm_desc(desc),
                "unit_raw": unit, "unit": norm_unit(unit), "quantity": q, "bidder_raw": bidder}
    full = '8" REINFORCED CONCRETE PAVEMENT W/ INTERGRAL CURB & GUTTER (CL P1 OR P2)'
    recs = [row("P10", "P2)", "SY", 3460.0), row("P10", "P2)", "SY", 3460.0, bidder="B"),
            row("P10", full, "SY", -3460.0, sheet="p1t1"), row("P10", full, "SY", -3460.0, bidder="B", sheet="p1t1"),
            row("ALT03", "P2)", "SY", 3460.0),
            row("P11", "P2)", "SY", 3665.0), row("P11", "8\" PAVEMENT (CL P1 OR P3)", "SY", -3665.0, sheet="p1t1"),
            row("1. Mobilization", "", "LS", 1.0), row("P05", "P05", "LS", 1.0),
            row("P05", "GENERAL SITE PREPARATION", "LS", 1.0, f="g.pdf"),
            row("S01", "S01", "SY", 10.0, f="h.pdf"), row("S01", "RETAINING WALL", "SF", 10.0, f="h.pdf", sheet="c1")]
    got = recover_code_only_descriptions(recs)
    add_classes(recs)
    check("recovered (item cell, same item)", got, (1, 2))
    check("Beverly P10 base row restored", (recs[0]["description"], recs[0]["item_family"]), (full, "conc_pavement"))
    check("Beverly P10 second bidder restored", recs[1]["description"], full)
    check("ALT03 P2) stays a code (no same item)", recs[4]["description"], "P2)")
    check("P11 tail does not match: stays", recs[5]["description"], "P2)")
    check("item cell split", (recs[7]["item_no"], recs[7]["description"], recs[7]["item_family"]),
          ("1", "Mobilization", "mobilization"))
    check("same item number in ANOTHER file is not used", recs[8]["description"], "P05")
    check("another unit is not the same item", recs[10]["description"], "S01")

    # merged 'ITEM NO. ITEM DESCRIPTION' caption over two columns
    hdr = ["ITEM NO. ITEM DESCRIPTION", "", "UNIT", "QUANTITY", "UNIT PRICE", "TOTAL AMOUNT"]
    grid = [hdr,
            ["P01", "MOBILIZATION (5% MAX)", "LS", "1", "$750,000.00", "$750,000.00"],
            ["P02", "BARRICADES, SIGNS, AND TRAFFIC HANDLING", "LS", "1", "$150,000.00", "$150,000.00"],
            ["P03", "PROJECT SIGN", "EA", "2", "$1,000.00", "$2,000.00"],
            ["P06", "REMOVE ASPHALT PAVEMENT AND BASE", "SY", "333", "$20.00", "$6,660.00"]]
    pairs = [(4, 5)]
    meta = detect_meta_cols(hdr, 4)
    check("merged caption binds item and desc to one column", (meta["item"], meta["desc"]), (0, 0))
    m2 = _split_merged_item_caption(grid, 0, hdr, pairs, meta)
    check("merged caption split: description column", (m2["item"], m2["desc"], m2["unit"], m2["qty"]), (0, 1, 2, 3))
    hdr2 = ["Item No. Item Description Quantity Unit", "", "", "", "Unit Price", "Item Cost"]
    grid2 = [hdr2,
             ["P01", "MOBILIZATION", "1", "LS", "$10,909.41", "$10,909.41"],
             ["P04", "REMOVAL (EXISTING PIPE)", "5", "LF", "$230.31", "$1,151.55"],
             ["P06", "REMOVAL (RETAINING WALL)", "1,295", "LF", "$293.34", "$379,875.30"],
             ["P07", "TOPSOIL (4\")", "1,584", "SY", "$9.15", "$14,493.60"]]
    m3 = _split_merged_item_caption(grid2, 0, hdr2, pairs, detect_meta_cols(hdr2, 4))
    check("merged caption naming quantity and unit: only the description moves",
          (m3["item"], m3["desc"], m3["qty"], m3["unit"]), (0, 1, None, None))
    hdr3 = ["BID ITEMS", "UNIT", "QTY", "", "UNIT PRICE", "TOTAL"]
    grid3 = [hdr3, ["Mobilization", "LS", "1", "", "$5.00", "$5.00"], ["Sod", "SY", "10", "", "$5.00", "$50.00"],
             ["Seeding", "SY", "10", "", "$1.00", "$10.00"]]
    m4 = detect_meta_cols(hdr3, 4)
    check("words in the item column: left alone", _split_merged_item_caption(grid3, 0, hdr3, pairs, m4), m4)
    rs, _a = rows_from_grid(grid, "f.pdf", "p1t0", {})
    check("rows_from_grid reads the descriptions", sorted({(r["item_no"], r["description"]) for r in rs})[:2],
          [("P01", "MOBILIZATION (5% MAX)"), ("P02", "BARRICADES, SIGNS, AND TRAFFIC HANDLING")])

    for f_ in fails:
        print("FAIL units-codes", f_)
    print("units-codes (round 7): %d cases, %d failures" % (n[0], len(fails)))
    return not fails


def _ed_fixes_selftest():
    """Round 6 (.27): the erosion / drainage line diagnosis
    (handoff/scratchpad/diag_ed/, 2026-11-20) -- cleaning / desilting, trenchless
    crossings, force mains, grading, bed preparation, irrigation, railing,
    right-of-way preparation, tie backs, conduit EA x 500+, measure-unit lump
    sums."""
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    def fam(d):
        return item_family(norm_desc(d))
    cases = (
        # 1. cleaning / desilting (and what must NOT become it)
        ("REMOVE SEDIMENT FROM BOX CULVERT", "cleaning_desilting"),
        ("REMOVE SEDIMENT FROM BOX CULVERTS (ASSUMED 1 FOOT DEEP) IN ACCORDANCE WITH THE PLANS", "cleaning_desilting"),
        ("REMOVE DEBRIS FROM CULVERT & CHANNEL", "cleaning_desilting"),
        ("CLEAN EXISTING CULVERTS", "cleaning_desilting"),
        ("STORM SEWER CLEANING (PIPE) (12\" - 18\" DIA)", "cleaning_desilting"),
        ("STORM SEWER CLEAN (BOX CULV) (24 - 48 SF)", "cleaning_desilting"),
        ("CLEANING DRAINAGE FLUMES", "cleaning_desilting"),
        ("Clean & Desilt Existing Culverts (Various Sizes)", "cleaning_desilting"),
        ("Light Cleaning 72\" RCP Storm Conduit", "cleaning_desilting"),
        ("MISD Detention Pond Pilot Channel Silt/Sediment Removal", "cleaning_desilting"),
        ("Clear Debris from Aerial Wastewater Line", "cleaning_desilting"),
        ("Remove and dispose of all sediment in bottom of existing tank", "cleaning_desilting"),
        ("Channel Debris Removal", "cleaning_desilting"),
        ("Hydraulic Dredging, Mechanical Dewatering and Removal", "cleaning_desilting"),
        ("Clean Inside Culvert", "cleaning_desilting"),
        ("FENCE LINE CLEANING - SITE 1", "fence"),
        ("CLEANING STRUCTURE (BENT)", "other"),
        ("Seagate 16TB HDD Seagate ST16000NM001G", "other"),
        ("CLEAN / SWEEP-OUTSIDE MAIN LANE-AREA(1)", "other"),
        ("Clean Out Existing 10' x 5' Box Culvert", "cleaning_desilting"),
        ("DITCH CLEANING AND RESHAPING (FOOT)", "cleaning_desilting"),
        ("Remove Sanitary Sewer Clean Out", "demo_other"),
        ("SPOT CLEAN & PNT EXT STRUCTURE (SPL PROT SYS)", "other"),
        ("Remove Temporary Sediment Control Fence", "erosion_control"),
        ("Remove Temporary Sediment Control Inlet Protection", "erosion_control"),
        ("DEBRIS REMOVAL (SPOT DEBRIS)", "other"),
        ("Pre-Construction Clean & CCTV Sanitary Sewer", "testing_inspection"),
        ("Clean and Paint Existing Structure (System II)", "painting"),
        ("Reset and Clean Existing Grate Inlet", "inlet_structure"),
        ('4" Sanitary Sewer Service with Cleanout to HDPE Sewer Main', "sewer_service"),
        ("Clearing and Grubbing including removal of debris within channel", "site_prep_clearing"),
        ("Remove Existing 24\" RCP", "demo_other"),
        ("Pre-Dredging Bathymetric Survey", "surveying"),
        ("Hydrostatic Test Existing 20\" Force Main", "testing_inspection"),
        # 2. trenchless crossings
        ('Furnish & Install 18-Inch PVC Force Main Pipe by Horizontal Directional Drilling with Restrained Joints',
         "encasement"),
        ('24" Fusible PVC (AWWA C900, DR-18, Purple) Pipe by Directional Drill', "encasement"),
        ('16" DR 18 PVC Water Line via Trenchless Method', "encasement"),
        ('42" Steel Casing by Trenchless Construction (0.25" Min Thick)', "encasement"),
        ('24" Class III RCP Installed by Boring', "encasement"),
        ("Jack and Bore 30 in Steel Casing", "encasement"),
        ("JACK BOR OR TUN PIPE (24 IN RC CLASS III)", "encasement"),
        ("JACK BOR TUN BOX CULV (6 FT X 4 FT)", "box_culvert"),
        ('4" PVC Conduit Bored', "encasement"),
        ('54" X 0.50" STEEL CASING AND BORING UNDER EXISTING IRRIGATION LINE. TO INCLUDE ALL EXCAVATION, BORING '
         'PITS, DEWATERING', "encasement"),
        ("OUTLET STRUCTURE #1 - 5'X4' RCB BY TRENCHLESS", "box_culvert"),
        ("1\" Bored Water Service", "water_service"),
        ("Soil Borings and Geotechnical Report", "testing_inspection"),
        ('8" PVC Water Line (Open Cut)', "water_pipe"),
        # 3. force mains
        ('8" HDPE Force Main', "sanitary_pipe"),
        ('Furnish & Install 18-Inch PVC Force Main Pipe by Open Cut with Class "B" Embedment', "sanitary_pipe"),
        ('24" C-905 DR 18 PVC Force Main', "sanitary_pipe"),
        ('Cut, Plug and Abandon Existing 12" Force Main', "demo_utility"),
        ("Connect 12\" Force Main to Existing Sanitary Sewer Manhole", "manhole"),
        # 4. grading
        ("Riffle Micro-Grading", "other"),
        ("Site Grading", "grading"), ("ROW Grading", "grading"), ("Fine Grading (berm)", "grading"),
        ("Grade Drainage Swale and Construct Berm", "grading"), ("Grade Ditch along Reagan Road", "grading"),
        ("Grade Ex. Ditch to Drain", "grading"), ("Type A Grade 1 Flex Base", "flex_base"),
        ("Adjust Manhole to Grade", "adjust_to_grade"),   # round 8: adjust_to_grade (was relocate_reset)
        ("Unclassified Excavation and Grading", "excavation"),
        # 5. bed preparation, 6. irrigation
        ("Turf Bed Preparation (Labor)", "seeding_sod"), ("Plant Bed Preparation", "seeding_sod"),
        ("Temporary Irrigation", "irrigation"), ("Irrigation System", "irrigation"),
        ("Drip Irrigation", "irrigation"), ('2" Irrigation Service', "irrigation"),
        ("Sod and Temporary Irrigation", "seeding_sod"), ("Irrigation Repair Allowance", "contingency"),
        ("Irrigation Valves and associated connection to the irrigation controller", "valve_hydrant"),
        ("Restoration of Parkways and Yards (No Irrigation)", "seeding_sod"),   # round 8 (was other)
        ("Option 1: Grand total for replacing the existing dry pipe sprinkler system", "other"),
        ("Repair/Adjustment of Sprinkler Systems", "irrigation"),
        ("Tree Relocation, complete in place including irrigation.", "other"),
        # 7. railing
        ("Furnish & Install Pedestrian Handrail", "railing"), ("Railing (Type C411-Mod)", "railing"),
        ("Pedestrian Rail (Trail)", "railing"), ("Pedestrian Handrail Type B", "railing"),
        ("RAIL (TY T223)(HPC)", "railing"), ("Pedestrian Rail (Bridge) Including Seven Stone Columns", "railing"),
        ("Temporary 5-Strand Wire Fence W/Metal Posts", "fence"),
        ("6' Tall Classic Point 2-Rail Ornamental Aluminum Fence", "fence"),
        ("Repaint Pedestrian Rail", "painting"),
        ("Existing Bridge Pedestrian Rail Cleaning and Painting (System 1-A), Two Bridges", "painting"),
        ("Water Blast Existing Bridge Rail Paint (TXDOT Item 446)", "painting"),
        ("Pedestrian Rail Repair (Including Paint)", "railing"),
        ("LANDSCAPE MAINTENANCE FOR SCH 9 LANDSCAPE AND IRRIGATION (BASE BID)", "other"),
        ("Irrigation System Maintenance, work fully performed and in place", "irrigation"), ("Remove Existing Steel Ped Railing", "demo_other"),
        ("Pedestrian Guardrail Safety Railing 42 in", "guardrail"), ("In Grade Rail Track", "fence"),
        ("Concrete Foundation for Pedestrian Handrail Ty E", "concrete_misc"),
        ("Concrete Sidewalk Thickened Edge For Ped. Rail", "sidewalk"),
        ("Trail - Boardwalk - Metal Grating and Handrails 8 ft Width", "other"),   # round 12: a structure (was sidewalk)
        # 8. right-of-way preparation
        ("Preparing Right-Of-Way", "site_prep_clearing"), ("Right of Way Preparation", "site_prep_clearing"),
        ("Preparing Right of Way (Tree Removal 0\" to 12\" Dia)", "tree_removal"),
        # 9. tie backs
        ("CLEAN AND RESEAL JOINTS IN CONCRETE SLOPE PROTECTION", "conc_joints"),
        ("CLEAN VEGETATION FROM JOINTS IN CONCRETE SLOPE PROTECTION", "conc_joints"),
        ("Crack Sealing", "surface_treatment"),
        ("STEEL TIE BACKS", "rock_anchor"), ("Tiebacks (Bonded) including steel plates with anchor nuts", "rock_anchor"),
        ("Reinforced Concrete Gabion Tie Back Beam", "gabion_wall"),
    )
    for d, want in cases:
        check("family(%r)" % d, fam(d), want)
    # 10. conduit EA x 500+
    for d, q, want in (('CONDT PVC SCHD 40 (6")', 1240.0, True), ('CONDT (PVC) (SCHD 40) (3")', 355.0, True),
                       ('CONDT PVC SCHD 40 (6")', 12.0, False), ("Cable Splice Kit", 150.0, False),
                       ("Ground Box Type A", 900.0, False), ("Remove tree", 900.0, False),
                       ('24" DIP Water Line', 300.0, False)):
        dn = norm_desc(d)
        check("EA x %g %r suspect" % (q, d), ea_quantity_suspect(
            {"unit": "EA", "quantity": q, "desc_norm": dn, "item_family": item_family(dn)}), want)
    # 11. a lump sum printed with a measure unit
    def row(fam_, unit, q, up, ee=False, item="46"):
        return {"src_file": "f", "src_sheet": "s", "bid_section": "", "item_no": item, "desc_norm": "d",
                "unit": unit, "quantity": q, "unit_price": up, "item_family": fam_, "is_engineer_estimate": ee}
    rs = [row("grading", "SY", 1.0, p) for p in (3000.0, 9000.0, 17000.0)] + [row("grading", "SY", 1.0, 50.0, True)]
    check("grading SY x 1 at $3k-17k is a lump sum", len(measure_qty1_lump_sums(rs)), 1)
    check("grading SY x 770 is not", len(measure_qty1_lump_sums([row("grading", "SY", 770.0, 25.0)])), 0)
    check("grading SY x 1 at $40 is not", len(measure_qty1_lump_sums([row("grading", "SY", 1.0, 40.0)])), 0)
    check("box_culvert LF x 1 at $13,750 is not (family)",
          len(measure_qty1_lump_sums([row("box_culvert", "LF", 1.0, 13750.0)])), 0)
    check("mixed quantities are not", len(measure_qty1_lump_sums(
        [row("grading", "SY", 1.0, 9000.0), row("grading", "SY", 2.0, 4500.0)])), 0)
    for f in fails:
        print("FAIL ed-fix", f)
    print("ed-fix (round 6): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _audit_fixes_selftest():
    """The generic rules from the 2026-11-20 tail audit (PARSER_VERSION .25)."""
    ok = True
    n = 0

    def check(name, got, want):
        nonlocal ok, n
        n += 1
        if got != want:
            ok = False
            print("FAIL audit-fix %s\n  got  %r\n  want %r" % (name, got, want))

    # a. a BASE BID banner glued onto item 1 keeps item 1 (Frisco / Quiddity)
    grid = [["", "", "", "", "BID NO. 1 KING GEORGE TRAFFIC SOLUTIONS", "", "BID NO. 2 GROD CONSTRUCTION, LLC", ""],
            ["ITEM NO.", "DESCRIPTION", "UNIT", "PLAN QUANTITY", "UNIT PRICE", "TOTAL AMOUNT",
             "UNIT PRICE", "TOTAL AMOUNT"],
            ["1.", "BASE BID Mobilization (5% Max of Base)", "L.S.", "1", "$30,000.00", "$30,000.00",
             "$48,000.00", "$48,000.00"],
            ["2.", "General Site Preparation", "L.S.", "1", "$5,371.71", "$5,371.71",
             "$27,000.00", "$27,000.00"],
            ["", "TOTAL BASE BID", "", "", "", "$35,371.71", "", "$75,000.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "glued-base", {})
    got = sorted((r["bidder_raw"], r["description"], r["bid_section"]) for r in recs
                 if r["description"].startswith("Mobil"))
    check("glued BASE BID keeps item 1", got,
          [("GROD CONSTRUCTION, LLC", "Mobilization (5% Max of Base)", "BASE BID"),
           ("KING GEORGE TRAFFIC SOLUTIONS", "Mobilization (5% Max of Base)", "BASE BID")])
    check("glued BASE BID: 2 items per bidder", len(recs), 4)
    for s, want in (("BASE BID Mobilization", "Mobilization"), ("Base Bid: Clearing and Grubbing", "Clearing and Grubbing"),
                    ("BASE BID TOTAL", None), ("Base Bid Amount", None), ("Base Bid + Alt 1", None),
                    ("BASE BID ITEMS", None), ("Base bid with alternates", None)):
        m = GLUED_BASE_RE.match(s)
        check("GLUED_BASE_RE %r" % s, m.group("rest") if m else None, want)
    # b. a rank caption in front of the firm goes; alone it stays
    for s, want in (("BID NO. 1 - LOWEST BASE BID FLOW-LINE CONSTRUCTION, INC.", "FLOW-LINE CONSTRUCTION, INC."),
                    ("Apparent Low Bidder: Texas Civil Construction", "Texas Civil Construction"),
                    ("BID NO. 2 WILSON CONTRACTOR SERVICES, LLC", "WILSON CONTRACTOR SERVICES, LLC"),
                    ("Low Bidder", "Low Bidder"), ("Lowest Bid", "Lowest Bid"),
                    ("Low Bid Construction LLC", "Construction LLC")):
        check("strip_bidder_caption %r" % s, strip_bidder_caption(s), want)
    # c. a unit cell that repeats the quantity, proved by the extension
    def row(u, q, p, e, **k):
        return dict({"unit_raw": u, "quantity": q, "unit_price": p, "extended_reported": e}, **k)
    check("unit cell 58 = qty 58, 58 x 3700 = 214600", unit_cell_repeats_quantity(row("58", 58.0, 3700.0, 214600.0)), True)
    check("unit cell 17,250 = qty", unit_cell_repeats_quantity(row("17,250", 17250.0, 3.0, 51750.0)), True)
    check("unit cell not the quantity (shifted column)", unit_cell_repeats_quantity(row("12", 58.0, 3700.0, 214600.0)), False)
    check("no extension to prove it", unit_cell_repeats_quantity(row("58", 58.0, 3700.0, None)), False)
    check("arithmetic disagrees", unit_cell_repeats_quantity(row("58", 58.0, 3700.0, 21460.0)), False)
    check("a word unit is not this rule", unit_cell_repeats_quantity(row("EA", 58.0, 3700.0, 214600.0)), False)
    # d. a numbered schedule titled as an alternate opens an alternate
    for s, alt in (("SCHEDULE 13 -- LANDSCAPE AND IRRIGATION ADD ALTERNATE L1", True),
                   ("SCHEDULE 20 -- DRAINAGE ALTERNATE 1", True),
                   ("SCHEDULE 19 -- ONCOR UG NETWORK LINE DUCT BANK PROTECTION ADD ALTERNATE", True),
                   ("SCHEDULE 9 - LANDSCAPE AND IRRIGATION - BASE BID", False),
                   ("SECTION II - PAVING", False),
                   ("SCHEDULE 2 - BASE BID WITH ALTERNATE POLES", False)):
        lab = section_banner(s)
        check("alternate-titled schedule %r" % s, bool(lab) and bool(re.search(r"\balt", lab, re.I)), alt)
    # e. the one item every bidder's printed total leaves out (Southlake B-02)
    def it(b, ino, e, sh="p4t0"):
        return {"src_file": "f", "src_sheet": sh, "section_role": "base", "bidder_raw": b,
                "item_no": ino, "desc_norm": ino, "extended_reported": e, "unit_price": e,
                "quantity": 1.0}
    rs = ([it("T", "A", 6695240.0), it("T", "B-01", 1776704.0), it("T", "B-02", 1029301.0),
           it("I", "A", 7401058.0), it("I", "B-01", 1861186.0), it("I", "B-02", 1517530.0)])
    facts = {"f": {"total_lines": sorted({847194400, 926224400, 669524000, 740105800})}}
    check("item outside every printed total", items_outside_printed_total(rs, facts),
          {("f", "B-02", "B-02")})
    # ... per FILE: a page holding an alternate block and one base line must
    # not match the alternate's printed total less that line (Jupiter Rd)
    jr = ([it("M", "1", 289548.28, "p1"), it("M", "129", 25000.0, "p2"), it("M", "A1", 123027.02, "p2"),
           it("I", "1", 341918.0, "p1"), it("I", "129", 25000.0, "p2"), it("I", "A1", 118600.0, "p2")])
    facts_j = {"f": {"total_lines": sorted({31454828, 36691800, 12302702, 11860000, 43757530, 48551800})}}
    check("a sheet's part-sum is not the file's total", items_outside_printed_total(jr, facts_j), set())
    facts2 = {"f": {"total_lines": sorted({950124500, 1077977400})}}      # totals printed as read
    check("totals already printed: nothing moves", items_outside_printed_total(rs, facts2), set())
    facts3 = {"f": {"total_lines": sorted({847194400, 123})}}              # only one bidder fits
    check("one bidder fitting is not proof", items_outside_printed_total(rs, facts3), set())
    # f. the on-call hint
    check("on-call title", contract_hint(["City of Frisco", "On-Call Concrete Repair", "Bid 2506-096"]), "on_call")
    check("annual contract title", contract_hint(["ANNUAL CONTRACT FOR STREET REPAIRS"]), "on_call")
    check("'as needed' in an item is not a title",
          contract_hint(["BID TABULATION", "1 Sod replacement, as needed 2 EA"]), "")
    check("a packet's later agenda item is not this tab's title",
          contract_hint(["AGENDA"] + ["item %d" % i for i in range(10)]
                        + ["5. Annual contract for the purchase of irrigation"]), "")
    check("a project title", contract_hint(["3RD STREET AND MAPLE STREET PAVING"]), "")
    # f2. a bare TOTAL label takes the amounts printed above it (Riverfront)
    check("bare TOTAL label, amounts above",
          sorted(total_label_amounts(["$99,196,865.85 $103,984,035.18 $114,401,072.10", "TOTAL BID:",
                                      "SCHEDULE 13 -- LANDSCAPE ADD ALTERNATE L1"])),
          [9919686585, 10398403518, 11440107210])
    check("a TOTAL label with its own amounts is total_line_amounts' job",
          sorted(total_label_amounts(["$5.00 $6.00", "TOTAL BID $1,000.00 $2,000.00"])), [])
    check("an item line above a bare label is not its amounts",
          sorted(total_label_amounts(["12 Sod LF 100 $5.00 $500.00", "TOTAL"])), [])
    print("audit-fix rules (2026-11-20): %d checks, %d failure(s)" % (n, 0 if ok else 1))
    return ok


# (description as printed, family it must get).  Round 3b (reports: parser
# round 3b): the MAIN noun phrase decides, a remove-and-replace item is what
# it builds, and the vocabulary each rule was missing -- with the look-alikes
# each rule must leave alone.
_FAMILY_CASES = (
    # 1. a subordinate clause does not decide the family
    ('8" water main w/ fittings, trenching, trench safety protection, embedment, '
     'backfilling, and surface restoration', "water_pipe"),
    ('12" water main including fittings, trenching, trench safety protection, embedment, '
     'backfilling, and surface restoration', "water_pipe"),
    ("Concrete Under-Crossing Trail System (including slab, walls, structural excavation "
     "and backfill, and any required saw joints and expansion joints)", "other"),
    ("Unclassified Excavation (including existing HMAC)", "excavation"),
    ('FURNISH & INSTALL NEW FIRE HYDRANT INCLUDING 6" FIRE HYDRANT LEADS, CONNECTIONS, '
     "FITTINGS, EMBEDMENT, BACKFILL", "fire_hydrant"),   # round 8: fire_hydrant (was valve_hydrant)
    ('18" Class III RCP Storm Drain including CCTV Inspection', "storm_pipe"),
    ('Riprap (Concrete)(6")(Including Toe Wall)', "riprap_conc"),
    ("Inlet (Complete)(Wye)(3' X 3') With Rip-Rap Apron", "inlet_structure"),
    ('4" Concrete Sidewalk with Integral Curb', "sidewalk"),
    ("8-inch Reinforced Concrete Access Ramp over 8-inch Flexbase", "barrier_free_ramp"),
    #    ... but a qualifier that changes WHAT the item is still counts
    ("Turf Reinforcement Mat with Sod", "trm_bundled"),
    ("Placement of Turf Reinforcing Mat, including percussion driven anchors", "trm_permanent"),
    ("Construction Entrance including installation, maintenance and removal",
     "construction_exit"),
    ('FURNISH & INSTALL 8" SDR-14 CLASS 200 PVC WATER BY JACK & BORE WITH STEEL CASING '
     "INCLUDING FITTINGS & TESTING", "encasement"),
    ("Sloping Headwall with Safety End Treatment for 24in (RCP)", "safety_end_treatment"),
    ("Sod Restoration Including Topsoil (Allowance)", "contingency"),
    #    ... and a head naming nothing the rules know keeps the old reading
    ("INSTALL (COMPLETE IN PLACE) 6' SIDEWALK", "sidewalk"),
    ("Right of Way Preparation (including Clearing and Grubbing)", "site_prep_clearing"),
    # 2. remove-and-replace is the thing built; a pure removal stays demolition
    ('Remove and Replace 8" Thick, 4,000 PSI Reinforced Concrete Pavement, Street, '
     'Includes 6" Integral Curb, Complete in Place', "conc_pavement"),
    ('Remove & Replace 7" Thick Concrete Pavement', "conc_pavement"),
    ("Reinforced Concrete Pavement (8\"-10\") (Remove and Replace)", "conc_pavement"),
    ("Remove and replace 4' sidewalk", "sidewalk"),
    ("Remove & Replace Reinforced Concrete Curb & Gutter", "curb_gutter"),
    ("Remove and Replace Inlet top", "inlet_structure"),
    ("Remove & Replace ADA Compliant Barrier Free Ramp (TxDOT PED-18)", "barrier_free_ramp"),
    ("Remove and Replace Existing Trees", "tree_install"),
    ("REMOVE AND RECONSTRUCT HEADWALL", "headwall"),
    ("Remove Existing Sidewalk Replace With 4-Inch Thick Reinforced Concrete Sidewalk "
     "(Including 2-Inch Thick Compacted Cushion Sand)", "sidewalk"),
    ("Replace Existing Cleanout with 4' Dia Manhole", "manhole"),
    ('Remove and replace 8" thick concrete pavement, street with 6" monolithic curb, '
     "complete in place", "conc_pavement"),
    ("Remove and replace 4-inch concrete sidewalk associated with the retaining wall "
     "(optional)", "sidewalk"),
    ('Remove and Replace Curb and Gutter with 6" thick 30" wide 4,000 psi reinforced '
     "concrete, complete in place", "curb_gutter"),
    ("REMOVE AND REPLACE (TRACC)", "crash_cushion"),
    ("REPAIR (SMTC) (N)", "crash_cushion"),
    ("REMOVE & REPLACE BLOCKOUT", "guardrail"),
    ("CAT 8A-R ROAD SALT (DEL)(SITE 1)", "other"),
    # material supply (.24b): delivered / picked-up material is not built work
    ("FL BS(TY A GR 4)(DEL)(ST1)", "other"),
    ("FL BS (SITE DEL) (TY A GR 4)", "other"),
    ("FL BS (RDWY DEL)(TY D GR 1-2)(FNAL POS)", "other"),
    ("ASPH PATCH MAT (DEL)(SITE 1)", "other"),
    ("RIPRAP (DEL)(STONE PROT)(18 IN)(SITE 1)", "other"),
    ('RIPRAP(STN CMN DRY)(3"-5")(DEL)(ST 2)', "other"),
    ("DELIVERED Zone 1 - Flexible Base (Grade 1, Type A)", "other"),
    ("PICKUP AT PLANT SITE - Flexible Base (Grade 1, Type A)", "other"),
    ("4000 PSI CONCRETE, CITY TO PICKUP, ALL ORDER SIZES", "other"),
    ("3000 P.S.I. Ready Mix Concrete (Plant Pickup by the City)", "other"),
    ("Cement Treated Base (CTB)- Price Per Ton - Pick up from vendor site", "other"),
    # pavement milling / surface treatment (.24c)
    ('PLANE ASPH CONC PAV(0" TO 2")', "pavement_milling"),
    ("PLAN & TEXT ASPH CONC PAV (0-2\")", "pavement_milling"),
    ('PLANE CONC PAV(2")', "pavement_milling"),
    ("Milling of 2 in thick asphaltic concrete overlay", "pavement_milling"),
    ("2 in asphalt surface milling", "pavement_milling"),
    ("Mill Asphalt Concrete Pavement 0 in to 2 in", "pavement_milling"),
    ('Milling and Disposing of Existing Asphalt Overlay (2")', "pavement_milling"),
    ("Mill and Overlay 2 in HMAC Type D", "asphalt_pavement"),
    ("Mill & Overlay Asphalt Pavement", "asphalt_pavement"),
    ("Asphalt Pavement Milling and Overlay", "asphalt_pavement"),
    ('Wedge Mill Edges of Pavement and 4" Overlay', "asphalt_pavement"),
    ('8" Cement Treated Milled Asphalt (Conc Pavement)', "subgrade_stab"),
    ("MILL RUMBLE STRIPS (ASPH SHOULDER)", "guardrail"),
    ("Furnish and install new 2 in HMAC surface, Type D", "asphalt_pavement"),
    ("Concrete Pavement Repair on Mill Creek Dr", "conc_pavement"),
    ("TACK COAT", "surface_treatment"),
    ("FOG SEAL (CSS-1H)", "surface_treatment"),
    ("SRM 12 Asphalt Prime Coat AEP or MC 30 for Chip Seal", "surface_treatment"),
    ("Microsurfacing Type III 24-26 Pounds per Square Yard", "surface_treatment"),
    ("Crack Sealing", "surface_treatment"),
    ("SEAL COAT (ONE COURSE SURFACE TREATMENT)", "surface_treatment"),
    ('Hot Mix Asphalt Type D, 2" including tack coat', "asphalt_pavement"),
    ('6" flex base (compact in place) (type D) (grade 1-2) and prime coat', "flex_base"),
    ("D-GR HMA TY D PG 64-22 (PICKUP)", "other"),
    ("D-GR HMA(SQ) TY C SAC A PG70-28(DEL)", "other"),
    ("D-GR HMA(SQ) TY D PG 64-22 (DELIVERY)", "other"),
    ("MOBILIZATION (INCLUDING DELIVERY)", "mobilization"),
    ('FL BS (CMP IN PLC)(TY D GR 1-2) (12")', "flex_base"),
    ("INSTL DEL ASSM (D-SW)SZ 1(FLX)GND(BI)", "other"),
    ('For four inch (4") top soil delivered, placed and compacted', "seeding_sod"),
    ("REMOVE (NARROW TRACC)", "demo_other"),
    ("REM & RESET SGT IMPACT HEAD", "relocate_reset"),
    ("Remove & Reset Existing Sign", "relocate_reset"),
    ("Ex Sign Remove & Replace (Various Material)", "signing"),
    ('FULL DEPTH SAWCUT, REMOVE & DISPOSE EXIST. FULL DEPTH ASPHALT PAVEMENT & REPLACE WITH '
     '8" THICK REINFORCED CONCRETE, FOR SERVICE LINES, IF USED', "conc_pavement"),
    ("REMOVE AND REPLACE ASPHALT PAVEMENT", "asphalt_pavement"),
    ("Remove, Salvage and Replace Rock Rip Rap Bank Protection", "relocate_reset"),
    ("Remove and Reinstall Fire Hydrant", "relocate_reset"),
    ("Remove Existing Concrete Pavement", "demo_pavement"),
    ('Remove existing 18" RCP', "demo_other"),
    ('Remove Existing Concrete, Subgrade or Subbase (To be replaced with Asphalt) (8")',
     "demo_other"),
    ("Remove Concrete Drainage Flume with Curb Wall", "demo_other"),
    ("Sawcut, Remove and Dispose of Concrete (Alley)", "demo_other"),
    ("Concrete Alley Removal (Including Ex. Curb)", "demo_other"),
    ("REMOVE LUMINAIRE POLE", "demo_other"),
    ("REMOV STR (BOX CULVERT)", "demo_utility"),
    # 3. vocabulary: box culverts, lighting, waterline, end structures
    ("462 - 6'x1.5' RCB (CIP WITH CLASS S TOP SLAB)", "box_culvert"),
    ("CONC BOX CULV (5 FT X 3 FT)", "box_culvert"),
    ("5'x3' Reinforced Concrete Box Culvert", "box_culvert"),
    ("6' X 4' SBC", "box_culvert"),
    # (round 6, .27) cleaning a box culvert is cleaning, not the pipe it names
    ("STORM SEWER CLEAN (BOX CULV)(24-<48 SF)", "cleaning_desilting"),
    ("Headwall and Wingwall at 3-10' x 5' CBC", "headwall"),
    ("HAPCO YORK LIGHT POLE (14 FT) W/ HAGERSTOWN TX03-C POST TOP", "lighting_assembly"),
    ("ROADWAY LIGHTING ASSEMBLY (TY 1)", "lighting_assembly"),
    ("IN RD IL (TY SA) 40T-8 (250W EQ) LED", "lighting_assembly"),
    ("Luminaire Pole (Dual Arm) (30' with 4' Arms)", "lighting_assembly"),
    ("Install street light pole", "lighting_assembly"),
    ("Roadway Lighting Assembly (Led Rectangular) Foundation", "electrical_lighting"),
    ("REPLACE LUMINAIRE W/LED (250W EQ)", "electrical_lighting"),
    ("90W LED FIXTURE FOR LIGHT POLES", "electrical_lighting"),
    ("ILLUM FND TY A", "electrical_lighting"),
    ("DRILL SHAFT (RDWY ILL POLE) (30 IN)", "drill_shaft"),
    ("RELOCATE RD IL ASM (TRANS-BASE)", "relocate_reset"),
    ("PED POLE ASSEMBLY", "traffic_signal"),   # round 8: a pedestrian signal pole (was other)
    ('Replace Existing Waterline with 8" Waterline by Open Cut', "water_pipe"),
    ('8" C-900 PVC Waterline', "water_pipe"),
    ('3/4" Waterline Service Including New Meter Can and Adjustment (Short Side)',
     "water_service"),
    ('8" SDR-14 CLASS 200 PVC WATER BY OPEN CUT INCLUDING FITTINGS & TESTING', "water_pipe"),
    ('8" SDR 26 Sanitary Sewer', "sanitary_pipe"),
    ("Remove and replace storm water pipe 36 in", "storm_pipe"),
    ('Stormwater Pipeline - 12" Dia. HDPE, Complete In Place', "storm_pipe"),
    ("466 - HEADWALLS, WINGWALLS AND RIPRAP APRON", "headwall"),
    ("Rock Riprap Apron at Headwall", "riprap_stone"),
    ("Drive Approach Parallel Hdwl (4-6'x4' Box Culvert)", "headwall"),
    ('4" ARV AND LEAD LINE (INCLUDING TO EX. MH)', "valve_assembly"),   # round 8 (was valve_hydrant)
    # 4. old patterns that fired inside other words
    ("REMOVE INLET", "demo_utility"),
    ("Remove Existing Concrete Street Pavement", "demo_pavement"),
    ("Furnish and install New Street Sign", "signing"),
    ("Furnish and Install Project Sign", "project_sign"),
    ("Mobilization", "mobilization"),
    ('FL BS (CMP IN PLC)(TY D GR 1-2) (6")', "flex_base"),
    ('24" CMP', "storm_pipe"),
    ("18-inch Class III Reinforced Concrete Pipe", "storm_pipe"),
    ("CURB RAMPS (TY 7)", "barrier_free_ramp"),
    ("DEBRIS REMOVAL (ENTRANCE/EXIT RAMPS)", "other"),
    ("Construct ADA Ramp, Type D", "barrier_free_ramp"),
    ('2" HMAC Surface Course (Type D)', "asphalt_pavement"),
    ("GATE (TY 1)", "fence"),
    ("Gate Valve (8 In)", "valve_hydrant"),
    ("Silt Fencing", "erosion_control"),
    ('Temporary Asphalt Paving Repair (2" HMAC on 6" Flexible Base Course)',
     "asphalt_pavement"),
    ('6" Flexible Base under Concrete Pavement', "flex_base"),
    ('Hot Mix Asphaltic Concrete Pavement (Type "D") (2" Thick)', "asphalt_pavement"),
    ("Furnish & Install 6\" Concrete Drive Approach", "driveway"),
)


def _diag_fixes_selftest():
    """The generic rules of parser round 5 (PARSER_VERSION .26), from
    reports/diag_worst_municipal_2026-11-20.md (2, 4) and
    reports/statewide_integration_test.md (4, 6-7)."""
    fails = []
    n = [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    fam = lambda s: item_family(norm_desc(s))
    size = lambda s: extract_size_in(norm_desc(s))
    # 1. item numbers in descriptions; sizes that cannot be sizes
    rows = []
    for i, d in enumerate(["1Mobilization/Bonds/Insurance", "2Traffic Control", "3Manhole",
                           "4Inlet Type A", "5Inlet Type CC", "6Type A Inlet w/ Extension",
                           '724" R.C.P. Class III Rubber Gasket', '818" R.C.P. Class III Rubber Gasket',
                           '918" R.C.P. Safety End Treatment', "10SW3P Plan & Implementation",
                           "13Stabilized Backfill", "1Cut & Restore", "2Remove Curb & Gutter"]):
        for b in ("A", "B"):
            rows.append({"src_file": "t", "src_sheet": "s", "item_no": "", "description": d,
                         "desc_norm": norm_desc(d), "bidder_raw": b})
    strip_leading_item_numbers(rows)
    add_classes(rows)
    got = {r["item_no"]: (r["description"], r["item_family"], r["size_in"]) for r in rows if r["bidder_raw"] == "A"}
    check("glued item 7: 24 in storm pipe", got.get("7"),
          ('24" R.C.P. Class III Rubber Gasket', "storm_pipe", 24.0))
    check("glued item 9: 18 in safety end", got.get("9"),
          ('18" R.C.P. Safety End Treatment', "safety_end_treatment", 18.0))
    check("glued item 13: stabilized backfill", got.get("13"),
          ("Stabilized Backfill", "flowable_backfill", None))
    check("glued item 1: mobilization", got.get("1")[0] if got.get("1") else None, "Cut & Restore")
    codes = [{"src_file": "t", "src_sheet": "c", "item_no": d, "description": d, "desc_norm": norm_desc(d), "bidder_raw": "A"}
             for d in ["101S-B", "102S-C", "103S-A", "104S-G", "110S-B"]]
    check("spec codes are no glued numbers", strip_leading_item_numbers(codes), 0)
    lew = [{"src_file": "t", "src_sheet": "l", "item_no": "", "description": d, "desc_norm": norm_desc(d), "bidder_raw": "A"}
           for d in ['#0-12Remove 6" curb', '#0-13Remove sidewalk', '#0-146" (3750 p.s.i.) concrete for pavement',
                     '#0-15Saw cut full depth concrete', '#0-16Barrier free ramp']]
    strip_leading_item_numbers(lew)
    add_classes(lew)
    check("hash code glued to a size", [(r["item_no"], r["size_in"], r["item_family"]) for r in lew][2:4],
          [("#0-14", 6.0, "concrete_misc"), ("#0-15", None, "sawcut")])
    sizes = [{"src_file": "t", "src_sheet": "p", "item_no": str(i + 1), "description": d,
              "desc_norm": norm_desc(d), "bidder_raw": "A"} for i, d in enumerate(['12" RCP', '24" RCP', '36" RCP', '48" RCP', "4 Each Inlet"])]
    strip_leading_item_numbers(sizes)
    check("a sheet of sizes keeps its sizes", [r["description"] for r in sizes],
          ['12" RCP', '24" RCP', '36" RCP', '48" RCP', "4 Each Inlet"])
    check("size > 144 in is no size", size('EXTEND 184" RCP W/45 DEGREE BEND'), None)
    check("decimal read as integer skipped", size('Bore for 12-in PVC Pipe (T=0.281")'), 12.0)
    check("ordinary size kept", size('8" PVC Water Line'), 8.0)
    check("0-6 in range kept", size('REMOVING STAB BASE & ASPH PAV (0-6")'), 6.0)
    check("three-place decimal skipped", size('Steel Casing (T=0.125") for 12" Pipe'), 12.0)
    gap = [{"src_file": "t", "src_sheet": "g", "item_no": "", "description": d, "desc_norm": norm_desc(d), "bidder_raw": "A"}
           for d in ["#0-1 Remove curb", "#0-2 Remove sidewalk", "#0-3 Remove drive", '#0-46" curb',
                     "#0-12Barrier free ramp", '#0-1324 inch curb and gutter', "#0-14Sidewalk curb"]]
    strip_leading_item_numbers(gap)
    add_classes(gap)
    check("numbering resynchronised after a gap", [(r["item_no"], r["size_in"]) for r in gap][4:6],
          [("#0-12", None), ("#0-13", 24.0)])
    # 2. backfill split
    for d, want in (("BORROW SITE EXCAVATION", "embankment_fill"), ("Borrow (Minimum Bid $12/CY)", "embankment_fill"),
                    ("Flowable Backfill", "flowable_backfill"), ("Flowable Fill", "flowable_backfill"),
                    ("CLSM", "flowable_backfill"), ("CEM STABIL BKFL", "flowable_backfill"),
                    ("Cement Stabilized Sand", "flowable_backfill"), ("Trench Backfill", "borrow_backfill"),
                    ("Select Fill", "borrow_backfill"), ("Flowable fill for storm drain abandonment", "demo_utility"),
                    ("6 in Cement Stabilized Subgrade", "subgrade_stab")):
        check("family(%r)" % d, fam(d), want)
    # 3. grading
    for d, want in (("FINE GRADING (POND AND SITE)", "grading"), ("Final Grading", "grading"),
                    ("Unclassified Excavation and Grading", "excavation"), ("Grade Control Structure", "conc_beam")):
        check("family(%r)" % d, fam(d), want)
    # 4. box culverts by opening area (sq ft)
    for d, want in (("Reinforced Concrete Box Culvert (6'-0\" x 4'-0\")", 24.0), ("6'x4' RCB", 24.0),
                    ("RCB 6X4", 24.0), ("CONC BOX CULV (5 FT X 3 FT)", 15.0),
                    ("Reinforced Concrete Box (5' Span x 4' Rise), All Depths", 20.0),
                    ("4-6'x4' Box Culvert", 24.0), ("Precast 12X12 Box Culvert", 144.0),
                    ("(10'-6\" x 5'-0\") RCB", 52.5),
                    ("Precast Reinforced Concrete Box Culvert (111-120 SF Effective Opening)", 115.5), ('8" X 4" RCBC PLUG', None), ("Box Culvert Extension", None)):
        check("box size(%r)" % d, size(d), want)
    # 5. TV inspection
    for d, want in (("STORM SEWER (TV) INSPECTION", "testing_inspection"),
                    ("WASTEWATER (TV) INSPECTION", "testing_inspection"),
                    ("Pre- Construction TV Inspection", "testing_inspection"),
                    ('18" Class III RCP Storm Drain including CCTV Inspection', "storm_pipe"),
                    ("Video Recording Construction", "video_survey")):
        check("family(%r)" % d, fam(d), want)
    # 6. trenchless replacement
    for d, want in (("PIPE BURSTING", "pipe_bursting"), ('INSTALL 8" HDPE WATER LINE BY PIPE BURSTING', "pipe_bursting"),
                    ("8-inch HDPE DR17 Sewer Pipe (Trenchless Method by Pipe Bursting)", "pipe_bursting"),
                    ('Replace 6" sanitary sewer with 8" by pipe bursting', "pipe_bursting"),
                    ("Sanitary Sewer Service Installation (Pipe Bursting)", "sewer_service"),
                    ("Sliplining 24 in sewer", "pipe_bursting"), ('8" PVC Sanitary Sewer (Open Cut)', "sanitary_pipe")):
        check("family(%r)" % d, fam(d), want)
    # 7. quantity stated in an LS description
    r = {"unit": "LS", "quantity": 1.0, "unit_price": 1160000.0, "description": "Excavation (Roadway) (28,731 Cy)",
         "extended_reported": 1160000.0}
    check("LS (28,731 CY) converted", (apply_ls_quantity_in_description(r), r["unit"], r["quantity"],
                                       round(r["unit_price"] * r["quantity"], 2), r.get("unit_note")),
          (True, "CY", 28731.0, 1160000.0, "ls_quantity_in_description"))
    for d in ("Mobilization (5% max)", "Traffic Control (2 phases)", "Clearing (max 200 SY) (100 SY)",
              "Storm Water Pollution Prevention"):
        check("LS %r left alone" % d, apply_ls_quantity_in_description(
            {"unit": "LS", "quantity": 1.0, "unit_price": 5000.0, "description": d}), False)
    check("LS q > 1 left to clear_lump_sum_with_quantity", apply_ls_quantity_in_description(
        {"unit": "LS", "quantity": 3.0, "unit_price": 5.0, "description": "Fill (300 CY)"}), False)
    # 8. EA by the hundred on a pipe line
    for d, q, want in (('Grout and abandon existing 6" water line', 1145.0, True),
                       ('24" DIP Water Line', 943.0, True), ('24" DIP Water Line', 12.0, False),
                       ("Remove tree", 900.0, False)):
        dn = norm_desc(d)
        check("EA x %g %r suspect" % (q, d), ea_quantity_suspect(
            {"unit": "EA", "quantity": q, "desc_norm": dn, "item_family": item_family(dn)}), want)
    # 9. family misclassifications
    for d, want in (("PAVER FIELDS (RUNNING BOND)", "pavers"),
                    ("For Furnishing and Installation of Pavestone Concrete Paver, Running Bond Pattern", "pavers"),
                    ("Payment and Performance Bonds", "bonds_insurance"),
                    ("Furnish, Install, Fertilize, Water & Maintain Solid Sod", "seeding_sod"),
                    ('8" Water Main', "water_pipe"), ("12 in Waterline", "water_pipe"),
                    ("Saw cut full depth concrete", "sawcut"), ("For Sawcutting of Existing Pavement", "sawcut"),
                    ("Sawcut, Remove and Dispose Existing Asphalt", "demo_pavement"),
                    ("Repaint Pedestrian Rail", "painting"), ("Salvage & Repaint Light Pole and Fixtures", "relocate_reset"),
                    ("Extra Depth for 4' Dia Sanitary Sewer Manhole (Over 8 ft Deep)", "manhole_extra_depth"),
                    ("5' Extra Depth Manhole", "manhole_extra_depth"),
                    ("4' Sanitary Sewer Manhole Extra Depth", "manhole_extra_depth"),
                    ('30" AWWA C900, PVC Pipe (WH DI Fittings)', "water_pipe"),
                    ('30" AWWA C150, DI Pipe (WH DI Fittings)', "water_pipe"),
                    ("Roadway Subgrade (Varies 1-6 Inch) Cement Stabilized Sand", "subgrade_stab"),
                    ("PREDL 4' Dia Sanitary Sewer Drop Manhole (8 ft Deep or less) Extra Depth for 4' Dia", "manhole"),
                    ('Furnish & Install 12" Pipe C900 DR-18 PVC Pipe and Fittings', "water_pipe"),
                    ("Furnish and Install Ductile Iron Fittings", "pipe_fittings"),
                    ("MOBILIZAITON (INCLUDING PAYMENT AND PERFORMANCE BONDS)", "mobilization"),
                    ("Demobilization", "mobilization"), ("Automobile allowance", "contingency"),
                    ('24" R.C.P. Class III Rubber Gasket', "storm_pipe")):
        check("family(%r)" % d, fam(d), want)
    # 10. owner-set money, misspelt
    for d in ("Contignency", "Contingency", "UNFORSEEN ITEMS, AS APPROVED BY THE CITY ENGINEER",
              "Unforeseen items", "Construction Allowance", "Cash Allowances"):
        check("family(%r)" % d, fam(d), "contingency")
    for f in fails:
        print("FAIL diag-fix", f)
    print("diag-fix (round 5): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _family_rules_selftest():
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    for raw, want in _FAMILY_CASES:
        check("item_family(%r)" % raw, item_family(norm_desc(raw)), want)
    for f in fails:
        print("FAIL", f)
    print("family rules: %d checks, %d failure(s)" % (len(_FAMILY_CASES), len(fails)))
    return not fails


def _computed_column_selftest():
    """find_computed_columns on two synthetic tabs.  Tab A has Coppell's
    layout: the mean of four bidders printed BEFORE them, under a real
    contractor's name -- it must be found.  Tab B has no computed column, but
    one real bidder lands exactly on the mean of the other three in 3 of 14
    rows, and every column prices an owner-set allowance identically -- no
    column may be flagged.  (In tab A those 3 rows are not evidence either:
    there the mean of the others IS a real bidder's price, a tie.)"""
    a = [120.0, 18.25, 3500.0, 7.75, 640.0, 52.0, 1500.0, 33.0, 210.0, 88.0,
         4.5, 975.0, 61.0, 15000.0]
    b = [95.5, 22.0, 4100.0, 9.0, 585.0, 61.0, 1250.0, 29.5, 260.0, 74.0,
         6.25, 1100.0, 48.0, 12500.0]
    c = [140.0, 19.5, 2800.0, 12.0, 700.0, 47.5, 1800.0, 41.0, 199.0, 93.0,
         5.0, 890.0, 72.5, 18250.0]
    recs = []
    for tab in ("A", "B"):
        for i in range(len(a)):
            m3 = round((a[i] + b[i] + c[i]) / 3, 2)
            d = m3 if i in (1, 4, 8) else round(m3 * 1.13, 2)
            cells = [("Ed Bell", a[i]), ("Estrada", b[i]), ("McMahon", c[i]),
                     ("Tiseo", d)]
            if tab == "A":
                cells.insert(0, ("Axis Contracting",
                                 round((a[i] + b[i] + c[i] + d) / 4, 2)))
            for name, p in cells:
                recs.append({"src_file": "selftest", "src_sheet": tab,
                             "bid_section": "BASE BID", "item_no": str(i + 1),
                             "description": "item %d" % (i + 1), "unit_raw": "EA",
                             "quantity": 1.0, "bidder_raw": name, "unit_price": p})
        for name in ["Axis Contracting"] * (tab == "A") + ["Ed Bell", "Estrada",
                                                           "McMahon", "Tiseo"]:
            recs.append({"src_file": "selftest", "src_sheet": tab,
                         "bid_section": "BASE BID", "item_no": "11",
                         "description": "allowance", "unit_raw": "LS",
                         "quantity": 1.0, "bidder_raw": name,
                         "unit_price": 25000.0})
    got = sorted((f["src_sheet"], f["column"]) for f in find_computed_columns(recs))
    ok = got == [("A", "Axis Contracting")]
    print("find_computed_columns: %s  flagged %r" % ("ok" if ok else "FAIL", got))
    return ok



def _r3c_selftest():
    """Parser round 3 (agent C): rows that left the totals for want of a unit,
    a quantity column, a name, a section -- each rule on a small tab shaped
    like the public letting that broke, with the look-alikes it must leave."""
    fails = []
    E = ""

    def check(name, got, want):
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    # 1. unit spellings the corpus prints, and the ambiguous ones left as printed
    for raw, want in (("PER LINEAR", "LF"), ("PER LINEAR FOOT", "LF"), ("SQ FT", "SF"),
                      ("Sq. Ft.", "SF"), ("Sq. Feet", "SF"), ("SQ Yard", "SY"),
                      ("Squard Yard", "SY"), ("Week", "WK"), ("WEEK", "WK"), ("Wkly", "WK"),
                      ("weekly", "WK"), ("Hourly", "HR"), ("Hrs.", "HR"), ("VLF", "VF"),
                      ("MI", "MI"), ("pound", "LB"), ("LSUM", "LS"), ("SFF", "SF"),
                      ("ALL", "ALLOW"), ("monthly", "MO"), ("daily", "DAY"),
                      ("SQ", "SQ"), ("YD", "YD"), ("Yard", "YARD"), ("E", "E"), ("LT", "LT"),
                      ("TOTAL", "TOTAL"), ("Per truck", "PER TRUCK")):
        check("norm_unit(%r)" % raw, norm_unit(raw), want)
    for (raw, desc), want in ((("Yard", "#0-7 Remove 4 inch to 5 inch concrete sidewalk "
                                        "0-50 s.y."), "SY"),
                              (("YD", "Topsoil, 4 inch, c.y."), "CY"),
                              (("SQ", "Metal deck renovation per sq. ft."), "SF"),
                              (("YD", "Remove and replace existing driveway"), ""),
                              (("SQ", "Sod per square yard or per square foot"), ""),
                              (("SQ", "Excavation per cu yd"), ""),
                              (("YD", "Membrane, 10 sq ft laps"), ""),
                              (("LF", "Sidewalk 0-50 s.y."), "")):
        check("unit_from_description(%r, %r)" % (raw, desc), unit_from_description(raw, desc), want)

    # 2. Frisco 2402-066: 'Plan Quantity | Bid Quantity', the totals on the BID
    #    quantity; a tab whose two quantity columns agree keeps the first
    def tab(plan, bid):
        return [["Item", "Description", "Unit", "Plan Quantity", "Bid Quantity",
                 "Unit Price", "Total", "Unit Price", "Total"],
                [E, E, E, E, E, "KG Traffic", E, "McMahon", E],
                ["P05", "Portable Changeable Message Sign", "EA", plan[0], bid[0],
                 "$21,048.64", "$84,194.56", "$16,813.00", "$67,252.00"],
                ["P06", "Temporary 4\" Asphalt (Allowance)", "SY", plan[1], bid[1],
                 "$78.37", "$31,348.00", "$122.10", "$48,840.00"],
                ["P08", "Low Profile Concrete Barrier", "LF", plan[2], bid[2],
                 "$113.12", "$13,574.40", "$99.80", "$11,976.00"]]
    grid = [[E, E, E, E, E, "KG Traffic", E, "McMahon", E]] + tab(("2", "0", "120"),
                                                                  ("4", "400", "120"))[:1] \
        + tab(("2", "0", "120"), ("4", "400", "120"))[2:]
    recs, _a = rows_from_grid(grid, "selftest", "plan-bid", {})
    check("two quantity columns: the one the extensions use",
          sorted({(r["item_no"], r["quantity"]) for r in recs}),
          [("P05", 4.0), ("P06", 400.0), ("P08", 120.0)])
    check("the item column is never the quantity column",
          _qty_column_by_arithmetic([["Line # Description MfgQTY UOM", "", "Unit", "Extended"],
                                     ["1", "Tree Removal", "$500.00", "$4,000.00"]], 0,
                                    ["Line # Description MfgQTY UOM", "", "Unit", "Extended"],
                                    [(2, 3)], {"item": 0, "desc": 0, "unit": None, "qty": 0}),
          {"item": 0, "desc": 0, "unit": None, "qty": None})
    mh = ["Line # Description MfgQTY UOM", "", "", "Unit", "Extended"]
    mm_ = {"item": 0, "desc": 0, "unit": None, "qty": 0}
    check("merged header: item numbers that contradict the extensions are no quantity; "
          "with nothing to check the header is left alone",
          [_qty_column_by_arithmetic([mh, ["1", "Tree Removal", "8", "$500.00", "$4,000.00"],
                                      ["2", "Mobilization", "1", "$105,000.00", "$105,000.00"]],
                                     0, mh, [(3, 4)], mm_)["qty"],
           _qty_column_by_arithmetic([mh, ["1.1", "4\" Broken, White", "1", "$0.65", ""]],
                                     0, mh, [(3, 4)], mm_)["qty"]],
          [None, 0])
    check("quantity column choice leaves equal columns alone",
          _qty_column_by_arithmetic([["Qty", "Quantity", "Unit Price", "Total"],
                                     ["5", "5", "$2.00", "$10.00"]], 0,
                                    ["Qty", "Quantity", "Unit Price", "Total"], [(2, 3)],
                                    {"qty": 0}), {"qty": 0})

    # 2b. Mesquite 21-5712: an item's prices ruled into a row of their own
    #     above it; a price row whose arithmetic fails is left alone
    hdr = ["Item Number", "Description", "Qty", "Unit", "Unit Price", "Extended", "Unit Price",
           "Extended"]
    names = [E, E, E, E, "HQS Construction, LLC", E, "Jeske Construction Company", E]
    for q, want in (("10", [("11", 10.0, 500.0), ("11", 10.0, 550.0), ("12", 200.0, 22.0),
                            ("12", 200.0, 26.0)]),
                    ("12", [("12", 200.0, 22.0), ("12", 200.0, 26.0)])):
        grid = [names, hdr, [E, E, E, E, "500.00", "5,000.00", "550.00", "5,500.00"],
                ["11", "REMOVE AND REPLACE CONCRETE STEPS", q, "CY", E, E, E, E],
                ["12", "FURNISH AND INSTALL FLEXIBLE BASE", "200", "TON", "22.00", "4,400.00",
                 "26.00", "5,200.00"]]
        recs, _a = rows_from_grid(grid, "selftest", "price-row-above", {})
        check("price row above its item (qty %s)" % q,
              sorted((r["item_no"], r["quantity"], r["unit_price"]) for r in recs
                     if r.get("item_no")), sorted(want))

    # 3. Mesquite 25-7575: an allowance printed as its amount only ('-  AL')
    grid = [[E, E, E, E, "Niyam Construction", E, "Estrada Concrete", E],
            ["ITEM", "DESCRIPTION", "QTY", "UNIT", "UNIT", "EXTENDED", "UNIT", "EXTENDED"],
            ["7", "Construct 4-inch concrete sidewalk", "340", "LF", "$37.50", "$12,750.00",
             "$40.00", "$13,600.00"],
            ["12", "Irrigation system repair allowance", "-", "AL", E, "$2,500.00", E,
             "$2,500.00"],
            ["", "Sod note", "-", "SY", E, "$2,500.00", E, "$2,500.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "allowance", {})
    recover_quantity_from_extensions(recs)
    check("allowance amount-only row priced, quantity 1 by its columns",
          sorted((r["item_no"], r["bidder_raw"], r["unit_price"], r["quantity"]) for r in recs),
          [("12", "Estrada Concrete", 2500.0, 1.0), ("12", "Niyam Construction", 2500.0, 1.0),
           ("7", "Estrada Concrete", 40.0, 340.0), ("7", "Niyam Construction", 37.5, 340.0)])

    # 4. NRH RFB 24-021: 'Unit Price | Cost' is a pair (a bare 'PRICE | COST'
    #    or 'UNIT | COST' is not: the tank test in _parse_rules_selftest), and
    #    an estimate caption over the engineer's firm flags its column
    check("price pairs with a bare 'Cost'",
          [detect_price_pairs(["Unit", "Unit Price", "Item Cost", "Unit Price", "Cost"]),
           detect_price_pairs(["Unit", "Unit Price", "Cost"]),
           detect_price_pairs(["Qty", "Unit", "Cost"]),
           detect_price_pairs(["Qty", "PRICE", "COST"])], [[(1, 2), (3, 4)], [], [], []])
    grid = [[E, E, E, E, "ENGINEER'S ESTIMATE", E, "BIDDER 1", E, "BIDDER 2", E],
            [E, E, E, E, "WESTRA CONSULTANTS, LLC", E, "TEX-PRO CONSTRUCTION, LLC", E,
             "HUMPRHEY & MORTON CONSTRUCTION", E],
            [E, E, E, E, "BID BOND", "NA", "BID BOND", "Yes", "BID BOND", "Yes"],
            ["Item No.", "Item Description", "Quantity", "Unit", "Unit Price", "Item Cost",
             "Unit Price", "Item Cost", "Unit Price", "Cost"],
            ["1", "GENERAL SITE PREPERATION", "1", "LS", "$15,000.00", "$15,000.00",
             "$3,000.00", "$3,000.00", "$3,167.00", "$3,167.00"]]
    recs, a = rows_from_grid(grid, "selftest", "nrh-24-021", {})
    check("estimate caption over the consultant's name",
          [(r["bidder_raw"], r["is_engineer_estimate"]) for r in recs],
          [("ENGINEER'S ESTIMATE WESTRA CONSULTANTS, LLC", True),
           ("TEX-PRO CONSTRUCTION, LLC", False), ("HUMPRHEY & MORTON CONSTRUCTION", False)])
    check("an estimate caption over a blank name cell: not the neighbour's firm",
          bidder_names_for([[E, E, "Vendor No. 1", E, "Vendor No. 9", "ENGINEER's ESTIMATE", E],
                            [E, E, "Acme Paving", E, "Dredge Heavy Construction", E, E],
                            ["ITEM", "DESCRIPTION", "UNIT PRICE", "EXTENSION", "Non-Responsive",
                             "UNIT PRICE", "EXTENSION"]], 2, [(2, 3), (5, 6)]),
          {2: "Acme Paving", 5: "ENGINEER's ESTIMATE"})
    grid2 = [[E, E, E, E, "ENGINEER'S ESTIMATE", E, E, E, E, E]] + grid[1:]
    recs, a = rows_from_grid(grid2, "selftest", "title-row", {})
    check("a lone estimate title over one column flags nothing",
          [r["is_engineer_estimate"] for r in recs], [False, False, False])

    # 5. a firm's name cut at the rule between its pair's columns
    check("name split mid-word at the pair's rule",
          [_name_split_at_rule("EAR Telecommunicat", "ions, LLC DBA EARTC"),
           _name_split_at_rule("Texas Standard C", "onstruction, Ltd."),
           _name_split_at_rule("Engineer's", "Estimate"),
           _name_split_at_rule("Acme Paving", "Dallas, TX")],
          ["EAR Telecommunications, LLC DBA EARTC", "Texas Standard Construction, Ltd.",
           "Engineer's", "Acme Paving"])
    hdr = ["Item", "Description", "Unit Price", "Extended Amount", "Unit Price",
           "Extended Amount", "Unit Price", "Extended Amount"]
    cut = [E, E, "EAR Telecommunicat", "ions, LLC DBA EARTC", "Texas Standard C",
           "onstruction, Ltd.", "Engineer's", "Estimate"]
    whole = [E, E, "Acme Paving", "Dallas Office", "Beta Builders", "Fort Worth", "Engineer's",
             "Estimate"]
    check("a names row cut at the rules: every name joined, between words too",
          [bidder_names_for([cut, hdr], 1, [(2, 3), (4, 5), (6, 7)]),
           bidder_names_for([whole, hdr], 1, [(2, 3), (4, 5), (6, 7)])],
          [{2: "EAR Telecommunications, LLC DBA EARTC", 4: "Texas Standard Construction, Ltd.",
            6: "Engineer's Estimate"},
           {2: "Acme Paving", 4: "Beta Builders", 6: "Engineer's"}])
    check("a lone project code left of the first pair is no name",
          bidder_names_for([[E, E, E, "Acme Paving", E, "Beta Builders", E],
                            ["Design Professional:", "Freese and Nichols", "CDH24307", E, E, E, E],
                            ["Item", "Description", "Qty", "Unit Price", "Total", "Unit Price",
                             "Total"]], 2, [(3, 4), (5, 6)]),
          {3: "Acme Paving", 5: "Beta Builders"})
    check("a cell with no letter is no name", [looks_like_bidder(x) for x in
                                               ("1~ 1 0.00", "J5 Construction", "3D Paving")],
          [False, True, True])
    check("a label left of the bidder's value is no name",
          bidder_names_for([[E, E, E, "HQS Construction LLC", E, "Onyx Paving & Utility, LLC", E],
                            [E, E, "Selected #", "- - 1 0.00", E, "1~ 1 0.00", E],
                            [E, E, "Selected ($)", "$ 0", E, "$ 0", E],
                            ["#", "Items", "Unit of Measure", "Unit Price", "Total Cost",
                             "Unit Price", "Total Cost"]], 3, [(3, 4), (5, 6)]),
          {3: "HQS Construction LLC", 5: "Onyx Paving & Utility, LLC"})
    check("a code is no name", [bool(_CODE_TOKEN_RE.match(x)) for x in
                                ("H24307", "CDH24307", "PW23-0009", "A1", "Acme Paving",
                                 "J5 Construction")],
          [True, True, True, False, False, False])

    check("a comma before the ZIP: 'Dallas, TX, 75204' is the city line",
          [strip_address("Palmer Hall Construction\nDallas, TX, 75204"),
           strip_address("Fain Group\nFort Worth, TX, 76161")],
          ["Palmer Hall Construction", "Fain Group"])

    # 6. section banners: a numbered section whose title is a banner, two
    #    banners in one cell, a lettered alternate
    for txt_, want in (("SECTION VI - ALTERNATE BID #1", "SECTION VI - ALTERNATE BID #1"),
                       ("SECTION I - GENERAL AND REMOVALS", ""),
                       ("SECTION V - CONTINGENCY", ""),
                       ("ALTERNATE ITEMS ALT-A: EDC PARKING LOT",
                        "ALTERNATE ITEMS ALT-A: EDC PARKING LOT"),
                       ("ALT B: BROAD ST (PARKING LOT)", "ALT B: BROAD ST (PARKING LOT)"),
                       ("BASE BID Alternates are priced separately", ""),
                       ("Altamira Paving", ""), ("EDC PARKING LOT", "")):
        check("section_banner(%r)" % txt_, section_banner(txt_), want)

    # 7. a contingency section inside the printed base total (NRH 24-021: the
    #    TOTAL BASE BID line includes it) -- not one printed after the base
    #    (Colleyville: 'Grand Total Including Contingency'), nor where neither
    #    sum is printed
    def recs_of(f, base_amt, cont_amt):
        return [{"src_file": f, "bid_section": "SECTION I", "section_role": "base",
                 "bidder_raw": "Tex-Pro", "unit_price": base_amt, "quantity": 1.0,
                 "extended_reported": base_amt},
                {"src_file": f, "bid_section": "SECTION V - CONTINGENCY",
                 "section_role": "other", "bidder_raw": "Tex-Pro", "unit_price": cont_amt,
                 "quantity": 1.0, "extended_reported": cont_amt}]
    rs = recs_of("in.pdf", 90815.0, 10000.0) + recs_of("out.pdf", 832016.10, 180000.0) \
        + recs_of("none.pdf", 500.0, 10.0)
    facts = {"in.pdf": {"total_lines": [10081500]}, "out.pdf": {"total_lines": [83201610]},
             "none.pdf": {"total_lines": [99999]}}
    check("contingency section inside the printed base total",
          nonbase_sections_in_printed_base(rs, facts), {("in.pdf", "SECTION V - CONTINGENCY")})

    # 8. an item row under the ruled table's last rule (Cedar Hill 2A B-1)
    class _Row:
        def __init__(self, cells, bbox):
            self.cells, self.bbox = cells, bbox

    class _Tab:
        def __init__(self, xs, top, n, h):
            self.rows = [_Row([(a, top + i * h, b, top + (i + 1) * h) for a, b in xs],
                              (xs[0][0], top + i * h, xs[-1][1], top + (i + 1) * h))
                         for i in range(n)]
            self.columns = xs
            self.bbox = (xs[0][0], top, xs[-1][1], top + n * h)

    class _Page:
        bbox = (0, 0, 612, 792)

        def __init__(self, words):
            self.words = words

        def within_bbox(self, bb):
            sub = _Page([w for w in self.words if bb[1] <= w["top"] and w["bottom"] <= bb[3]])
            return sub

        def extract_words(self):
            return list(self.words)

    def w(x0, x1, top, t):
        return {"x0": x0, "x1": x1, "top": top, "bottom": top + 7, "text": t}
    xs = [(18, 54), (54, 243), (243, 266), (266, 329), (329, 404), (404, 446), (446, 494)]
    t0 = _Tab(xs, 100, 10, 9)
    foot = [w(33, 40, 192, "B-1"), w(55, 85, 192, "MOBILIZATION"), w(262, 265, 192, "1"),
            w(296, 300, 192, "LS"), w(336, 359, 192, "$92,000.00"), w(418, 444, 192, "$120,000.00"),
            w(467, 492, 192, "$120,000.00"), w(560, 600, 230, "Page 1 of 3")]
    check("item row under the ruled table",
          rows_below_table(_Page(foot), [t0], 0),
          [["B-1", "MOBILIZATION", "1", "LS", "$92,000.00", "$120,000.00", "$120,000.00"]])
    total = [w(55, 120, 192, "TOTAL"), w(336, 359, 192, "$92,000.00"),
             w(418, 444, 192, "$120,000.00")]
    check("a total line under the table is no item", rows_below_table(_Page(total), [t0], 0), [])

    # 9. text a page draws but does not show: a word painted over by a later
    #    white rectangle is not read, the word printed beside it is
    try:
        import fitz
        import io
        doc = fitz.open()
        pg = doc.new_page(width=300, height=200)
        pg.insert_text((40, 60), "HIDDEN", fontsize=12)
        pg.draw_rect(fitz.Rect(30, 40, 120, 70), color=None, fill=(1, 1, 1))
        pg.insert_text((40, 120), "SHOWN", fontsize=12)
        data = doc.tobytes()
        fzd = fitz.open("pdf", data)
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            vis = visible_text_page(pdf.pages[0], fzd[0])
            check("painted-over text is not read", "".join(c["text"] for c in vis.chars), "SHOWN")
        # clipped text: words run on past the clip go; a space between two
        # shown words stays; a number shown in part keeps every digit
        doc = fitz.open()
        pg = doc.new_page(width=300, height=200)
        pg.insert_text((10, 50), "x", fontsize=10)
        font = pg.get_fonts()[0][4]
        doc.update_stream(pg.get_contents()[0], (
            "q 0 0 300 200 re W n BT /%s 10 Tf 1 0 0 1 20 150 Tm (Traffic Control "
            "Implementation) Tj ET Q\nq 20 0 60 200 re W n BT /%s 10 Tf 1 0 0 1 20 100 Tm "
            "(Total $5,000.00) Tj ET Q\nq 0 0 60 200 re W n BT /%s 10 Tf 1 0 0 1 20 60 Tm "
            "(Sidewalk 0-50 sq yd) Tj ET Q\n" % (font, font, font)).encode())
        check("clipped glyphs dropped", "".join(c for c, _x, _y in
                                                hidden_text_chars(fitz.open("pdf", doc.tobytes())[0])),
              " 0-50 sq yd")
    except ImportError:
        print("  note: PyMuPDF is not installed; the hidden-text case was not exercised")

    for f in fails:
        print("FAIL round-3 rule: " + f)
    print("round-3 rules (agent C): %d failure(s)" % len(fails))
    return not fails


def _r3_packet_selftest():
    """Parser round 3 (coordinator): council packets that bundle lettings --
    the agenda stamp in a name cell, names over a pair's own first cell, the
    opening date of a table's own page, a work start date that is no bid date
    -- and amounts printed for SOME bidders of a lump sum, and a group line
    that is the subtotal of its N.k lines."""
    fails, n = [], [0]
    E = ""

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    # 1. an agenda-item stamp in front of a firm is no part of its name
    check("agenda stamp", [_AGENDA_STAMP_RE.sub("", x) for x in (
        "Item 12. Ed Bell Construction", "Item 20. A T Construction, LLC", "Item 12.",
        "Item Construction LLC", "Itemized Paving Co", "Item 5 Paving Co")],
        ["Ed Bell Construction", "A T Construction, LLC", "Item 12.",
         "Item Construction LLC", "Itemized Paving Co", "Item 5 Paving Co"])

    check("block labels", [_block_label_strip(x) for x in (
        "Contractor Jeske Construction Company Address", "Contractor La Banda, LLC Address",
        "Rose & Two Thorns Landscaping & General Contractor", "Contractor",
        "Bidder Name: Acme Paving LLC", "Company Address")],
        ["Jeske Construction Company", "La Banda, LLC",
         "Rose & Two Thorns Landscaping & General Contractor", "Contractor",
         "Acme Paving LLC", "Company Address"])
    check("a stray letter before a unit", [norm_unit(x) for x in ("A ALW", "N LF", "e EA", "A B", "LF")],
          ["ALLOW", "LF", "EA", "A B", "LF"])
    check("a contact line is no name", [_name_candidate(x) for x in (
        "Phone 972-907-1133", "City, State Garland, TX", "Boardwalk Paving & Construction")],
          [False, False, True])

    # 2. names over the pair's OWN first cell (a table ruled higher on the right)
    class _Col(object):
        def __init__(self, cells):
            self.cells = cells

    class _Tab(object):
        def __init__(self, bbox, columns):
            self.bbox, self.columns = bbox, columns

    class _Page(object):
        def __init__(self, words):
            self.words = words

        def extract_words(self):
            return self.words

    def wd(t, x0, top):
        return {"text": t, "x0": float(x0), "x1": float(x0) + 6.0 * len(t), "top": float(top),
                "bottom": float(top) + 9.0}
    low, high = 119.0, 30.0
    cols = [_Col([None, (0, low, 60, low + 20)]), _Col([None, (60, low, 300, low + 20)]),
            _Col([None, (400, low, 470, low + 20)]), _Col([None, (470, low, 540, low + 20)]),
            _Col([None, (540, low, 610, low + 20)]), _Col([None, (610, low, 680, low + 20)]),
            _Col([(680, high, 830, low), (680, low, 750, low + 20)]),
            _Col([None, (750, low, 830, low + 20)])]
    tab = _Tab((0, high, 830, 400), cols)
    words = [wd("McMahon", 405, 64), wd("Contracting", 455, 64), wd("Reliable", 545, 64),
             wd("Paving,", 600, 64), wd("Ed", 690, 64), wd("Bell", 705, 64),
             wd("3019", 405, 86), wd("Roy", 435, 86), wd("1903", 545, 86), wd("Peyco", 575, 86)]
    check("names over the pairs' own first cells",
          names_above_table(_Page(words), tab, [(2, 3), (4, 5), (6, 7)]),
          ["McMahon Contracting", "Reliable Paving", "Ed Bell"])
    flat = [_Col([(c.cells[1][0], high, c.cells[1][2], low)] + c.cells[1:]) for c in cols]
    check("a table ruled level on top reads above its top, as before",
          names_above_table(_Page(words), _Tab((0, high, 830, 400), flat), [(2, 3), (4, 5), (6, 7)]),
          None)

    # 3. the opening date of a table's own page; a printed-on footer is none
    check("page opening date", [page_opening_date(x) for x in (
        ["Bid Opening Date: June 14, 2023; 2:00pm",
         "6/19/2023 Page 7 of 14 Day-Miar-Bid-Bid-Tabulation-20230619.xlsx"],
        ["6/19/2023 Page 7 of 14 Day-Miar-Bid-Bid-Tabulation-20230619.xlsx"],
        ["BIDS OPENED: 1/5/2099"], [])], ["2023-06-14", "", "", ""])

    # 4. a work start date is no bid date; an opening line beside it still is
    check("start date is no bid date", find_dates(
        ["Earliest Possible Start Date 11/2/2025 12/1/2025 11/3/2025"])[:2], ("", "MISSING"))
    check("opening line kept", find_dates(
        ["Bids Opened: 6/3/2021", "Earliest Possible Start Date 7/1/2021"])[:2],
        ("2021-06-03", "bid_open_or_due"))
    check("issue date still weak", find_dates(["Issue Date: 3/1/2024"])[:2],
          ("2024-03-01", "weak_issue_or_received"))
    check("a tab's print date loses to its opening line", find_dates(
        ["Bid Opening Date: June 14, 2023; 2:00pm",
         "6/19/2023 Page 7 of 14 Day-Miar-Bid-Bid-Tabulation-20230619.xlsx"])[:2],
          ("2023-06-14", "bid_open_or_due"))
    check("a tabulation line alone still dates the tab", find_dates(
        ["BID TABULATION 6/19/2023"])[:2], ("2023-06-19", "bid_open_or_due"))

    # 5. a lump sum some bidders print as its amount only
    pr = [(4, 5), (6, 7), (8, 9)]
    row = ["1", "UNFORSEEN ITEMS", "LS", "1", "$80,000.00", "$80,000.00", E, "$80,000.00", E, E]
    check("lump sum: amount-only columns take the amount",
          lump_sum_amount_prices("1", "UNFORSEEN ITEMS", "LS", 1.0, row, pr,
                                 [(4, 80000.0), (6, None), (8, None)]),
          [(4, 80000.0), (6, 80000.0), (8, None)])
    check("lump sum: not for a measured item",
          lump_sum_amount_prices("1", "PIPE", "LF", 10.0, row, pr,
                                 [(4, 80000.0), (6, None), (8, None)]), None)
    check("lump sum: a deduction is no amount bid",
          lump_sum_amount_prices("", "Minus Base Bid Item# 13", "LS", 1.0,
                                 ["", "Minus Base Bid Item# 13", "LS", "1", "$ (18,000.00)",
                                  "$ (18,000.00)", E, "$ (13,500.00)", E, E], pr,
                                 [(4, 18000.0), (6, None), (8, None)]), None)
    check("lump sum: every column priced, nothing to do",
          lump_sum_amount_prices("1", "X", "LS", 1.0, row, pr,
                                 [(4, 80000.0), (6, 7.0), (8, 9.0)]), None)
    check("lump sum: all amount-only, as before",
          lump_sum_amount_prices("12", "allowance", "AL", None,
                                 ["12", "allowance", "AL", "-", E, "$2,500.00", E, "$2,500.00",
                                  E, "$2,500.00"], pr, [(4, None), (6, None), (8, None)]),
          [(4, 2500.0), (6, 2500.0), (8, 2500.0)])

    # 6. a group line that is the subtotal of its N.k lines
    def rec(no, desc, q, u, e=None, sh="Lines", b="2L"):
        return {"src_file": "f", "src_sheet": sh, "bidder_raw": b, "item_no": no,
                "description": desc, "quantity": q, "unit_price": u, "extended_reported": e,
                "bid_section": "BASE BID"}
    recs = [rec("1.1", "Mobilization", 1.0, 80000.0), rec("1.2", "Testing", 1.0, 10000.0),
            rec("2", "Add-Alternative #1", 1.0, 210000.0, 210000.0),
            rec("2.1", "ADD: abutments", 2.0, 20000.0), rec("2.2", "ADD: bridge", 1.0, 170000.0),
            rec("3", "Retaining wall", 1.0, 50000.0), rec("3.1", "Wall A", 1.0, 20000.0),
            rec("3.2", "Wall B", 1.0, 20000.0), rec("4", "Sidewalk", 350.0, 40.0, 14000.0)]
    out = subtotal_parent_lines([dict(r) for r in recs])
    check("group subtotal dropped, sub-lines alternate",
          [(r["item_no"], r["bid_section"]) for r in out],
          [("1.1", "BASE BID"), ("1.2", "BASE BID"), ("2.1", "ADD-ALTERNATIVE #1"),
           ("2.2", "ADD-ALTERNATIVE #1"), ("3", "BASE BID"), ("3.1", "BASE BID"),
           ("3.2", "BASE BID"), ("4", "BASE BID")])
    check("another bidder's lines are not a group",
          len(subtotal_parent_lines([dict(r, bidder_raw=("X" if r["item_no"] != "2" else "2L"))
                                     for r in recs])), len(recs))

    for f in fails:
        print("FAIL packet rule: " + f)
    print("round-3 packet rules (coordinator): %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _scope_rules_selftest():
    """Parser round 3 (scope: extra rows, alternates, time bids, missing rows),
    each rule on a small tab shaped like the public original that broke it --
    Coppell Airline Drive (A+B time bid), Cedar Hill PW23-0004 (alternate
    titles over the header), Arlington PWDR22005 (stacked quantities), Cedar
    Hill Parkerville (a banner beside the item caption, a reprinted estimate),
    Grand Prairie Fish Creek (a short continuation under an inferred header)
    and Phase 3 Water Line (a firm and its street) -- with the look-alikes
    each rule must leave alone."""
    fails, n = [], [0]
    E = ""

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    # 1. the time half of an A+B bid is not base scope
    check("TIME_BID_SEC_RE",
          [bool(TIME_BID_SEC_RE.search(s)) for s in (
              "BASE BID B - SECTION XI - TOTAL TIME TO COMPLETE PROJECT", "TIME BID (B)",
              "BID B - TIME", "CONTRACT TIME", "BASE BID A - SECTION VI - PAVING",
              "OVERTIME LABOR", "TIME AND MATERIALS", "PART-TIME INSPECTION")],
          [True, True, True, True, False, False, False, False])
    # 2. an alternate named by its ordinal word is a banner; other ordinals,
    #    and a sentence, are not
    check("section_banner: ordinal alternates",
          [section_banner(s) for s in ("FIRST ADD ALTERNATE", "Second Additive Alternate",
                                        "3rd Alternate", "FIRST PHASE",
                                        "First alternates are priced on page 3")],
          ["FIRST ADD ALTERNATE", "SECOND ADDITIVE ALTERNATE", "3RD ALTERNATE", "", ""])

    def read(grid, sheet="t", names=("Klutz", "Humphrey")):
        recs, _a = rows_from_grid(grid, "selftest", sheet, {}, fallback_names=list(names))
        return [(r["item_no"], r["bidder_raw"], r["unit_price"], r["extended_reported"],
                 r["bid_section"]) for r in recs]

    # 3. Arlington PWDR22005: 'ALTERNATE A' over the table's own header; a
    #    title is no banner, and a banner in rows borrowed from another table
    #    (+inherited_hdr) is that table's, not this one's
    hdr = ["ITEM", "DESCRIPTION", "QTY", "UNITS", "UNIT PRICE", "TOTAL COST", "UNIT PRICE",
           "TOTAL COST"]
    alt = ["199A", "Green Cement", "1", "LS", "$ 1 .00", "$ 1 .00", "$ 1.10", "$ 1.10"]
    check("a banner over the header opens the section",
          read([["ALTERNATE A"] + [E] * 7, hdr, alt]),
          [("199A", "Klutz", 1.0, 1.0, "ALTERNATE A"), ("199A", "Humphrey", 1.1, 1.1, "ALTERNATE A")])
    check("look-alikes: a title above the header, a borrowed banner",
          [read([["BID TABULATION - PROJ. PW23-0004"] + [E] * 7, hdr, alt]),
           read([["ALTERNATE A"] + [E] * 7, hdr, alt], "t+inherited_hdr")],
          [[("199A", "Klutz", 1.0, 1.0, "BASE BID"), ("199A", "Humphrey", 1.1, 1.1, "BASE BID")]] * 2)
    # 4. Cedar Hill PW23-0004: the ordinal title over a two-row header whose
    #    upper row names the firms
    nr = [["FIRST ADD ALTERNATE"] + [E] * 7,
          ["ITEM NO.", "ITEM DESCRIPTION", "UNIT", "TOTAL QUANTITY", "J&L CONSTRUCTION, LLC", E,
           "JESKE CONSTRUCTION COMPANY", E],
          [E, E, E, E, "UNIT COST", "TOTAL COST", "UNIT COST", "TOTAL COST"],
          ["4", "UNCLASSIFIED ALLEY EXCAVATION", "CY", "200", "$ 69.34", "$ 13,868.00", "$ 40.00",
           "$ 8,000.00"]]
    check("an ordinal alternate title over a two-row header",
          read(nr), [("4", "J&L CONSTRUCTION, LLC", 69.34, 13868.0, "FIRST ADD ALTERNATE"),
                     ("4", "JESKE CONSTRUCTION COMPANY", 40.0, 8000.0, "FIRST ADD ALTERNATE")])
    # 5. Cedar Hill Parkerville: 'No. | Alternate Bid' -- the item column's
    #    caption beside the banner -- after a 'Base Bid Total' line
    pk = [[E, E, E, E, "Engineer's Estimate", E, "Quality Contractors", E],
          [E, "Description", "Unit of Measure", "Bid Quantity", "Unit Price", "Bid Value",
           "Unit Price", "Bid Value"],
          ["No.", "Base Bid", E, E, E, E, E, E],
          [E, "Temporary Pavement Repair", "SY", "46", E, "$ -", "$ 249.00", "$ 11,454.00"],
          ["Base Bid Total", E, E, E, E, "$ 145,043.80", E, E],
          ["No.", "Alternate Bid", E, E, E, E, E, E],
          [E, "6' Masonry Screen Wall", "LF", "42", "$ 150.00", "$ 6,300.00", "$ 148.00",
           "$ 6,216.00"]]
    check("a banner beside the item column's caption",
          read(pk), [(E, "Quality Contractors", 249.0, 11454.0, "BASE BID"),
                     (E, "Engineer's Estimate", 150.0, 6300.0, "ALTERNATE BID"),
                     (E, "Quality Contractors", 148.0, 6216.0, "ALTERNATE BID")])
    # 6. Arlington PWDR22005: the quantities of three items stacked in the
    #    first item's cell; a count that does not match, and money lines, stay
    st = [["ITEM", "DESCRIPTION", "QTY", "UNITS", "UNIT PRICE", "TOTAL COST"],
          ["301", "Site Preparation", "1\n830\n25", "LS", "$ 27,720.00", "$ 27,720.00"],
          ["302", "Unclassified Channel Excavation", None, "CY", "$ 93.00", "$ 77,190.00"],
          ["303", "Reinforced Concrete Flume", None, "LF", "$ 265.00", "$ 6,625.00"],
          [None, "SUBTOTAL", None, None, None, "$ 111,535.00"]]
    bad = [list(r) for r in st]
    bad[1][2] = "1\n830"
    mon = [list(r) for r in st]
    mon[1][2], mon[1][4] = "1", "$ 1.00\n$ 2.00\n$ 3.00"
    mon[2][4] = mon[3][4] = None
    two = [list(r) for r in st[:3]]                 # two lines, one empty row: too weak
    two[1][2] = "7\n3"
    check("stacked numbers spread one per row",
          [[r[2] for r in spread_stacked_cells(st)], [r[2] for r in spread_stacked_cells(bad)],
           [r[4] for r in spread_stacked_cells(mon)], [r[2] for r in spread_stacked_cells(two)]],
          [["QTY", "1", "830", "25", None], ["QTY", "1\n830", None, None, None],
           ["UNIT PRICE", "$ 1.00\n$ 2.00\n$ 3.00", None, None, None], ["QTY", "7\n3", None]])
    # 7. Grand Prairie Phase 3: a firm, its street and its contact in one cell
    check("a firm running into a street address with no city",
          [strip_address(s) for s in (
              "Freese and Nichols, Inc. 801 Cherry Street, Suite 2800 Jane Doe, P.E. "
              "(555)555-0100 jane.doe@example.com",
              "Excel 4 Construction, LLC", "Route 66 Paving Co.")]
          + [_firm_before_street("ACME Paving 12 Main Street")],
          ["Freese and Nichols, Inc.", "Excel 4 Construction, LLC", "Route 66 Paving Co.", ""])
    # 8. Cedar Hill Parkerville: the estimate column reprinted on page 2 under
    #    a garbled caption; not a changed price, another file's, or a pair of
    #    estimate-only sheets with no bidder beside either
    its = [("Mobilization (10%)", "LS", 1.0, 15900.0), ('24" HDPE (H20 Loading)', "LF", 129.0, 85.0),
           ("Trench Safety", "LF", 129.0, 2.0)]

    def est(f, sheet, bidder, ee, k=1.0, last=None):
        rows = [{"src_file": f, "src_sheet": sheet, "bidder_raw": bidder,
                 "is_engineer_estimate": ee, "description": d, "unit": u, "quantity": q,
                 "unit_price": p * k} for d, u, q, p in its]
        if last is not None:
            rows[-1]["unit_price"] = last
        return rows
    sheets = {("x.pdf", "p1t0"): est("x.pdf", "p1t0", "Engineer's Estimate", True)
              + est("x.pdf", "p1t0", "Texas Standard", False, 1.1),
              ("x.pdf", "p2t1"): est("x.pdf", "p2t1", "Engineer's EstimRaotaed way", True),
              ("x.pdf", "p3t0"): est("x.pdf", "p3t0", "Engineer's Estimate", True, last=2.5),
              ("y.pdf", "p2t1"): est("y.pdf", "p2t1", "Engineer's Estimate", True),
              ("z.pdf", "p1t0"): est("z.pdf", "p1t0", "Engineer's Estimate", True),
              ("z.pdf", "p2t0"): est("z.pdf", "p2t0", "Engineer's Estimate", True)}
    check("reprinted_estimate_sheets", reprinted_estimate_sheets(sheets),
          {("x.pdf", "p2t1"): ("x.pdf", "p1t0")})
    # 9. Grand Prairie Fish Creek: a two-row continuation (the Section 2
    #    caption row and item 37) under the INFERRED header of the table above
    cap = ["NO.", "DESCRIPTION", "QUANTITY", "UNIT"] + ["UNIT PRICE (NUMBER ONLY)",
                                                        "EXTENDED PRICE (NUMBER ONLY)"] * 2
    fc = [cap, [E, "BASE BID (SECTION 1 )"] + [E] * 6,
          ["1", "Mobilization", "1", "LS", "$ 123,310.00", "$ 123,310.00", "$ 23,000.00",
           "$ 23,000.00"],
          ["5", "Silt Fence", "1250", "LF", "$ 5.13", "$ 6,412.50", "$ 3.50", "$ 4,375.00"],
          ["15", "Unclassified Channel Excavation", "1150", "CY", "$ 95.52", "$ 109,848.00",
           "$ 32.50", "$ 37,375.00"],
          ["17", "Free-Draining Borrow Material", "750", "CY", "$ 148.68", "$ 111,510.00",
           "$ 65.00", "$ 48,750.00"]]
    cont = [[E, "BASE BID (Section 2- Wastewater)"] + cap[2:],
            ["37", '8" PVC Wastewater Pipe', "240", "LF", "$ 708.95", "$ 170,148.00", "$ 260.00",
             "$ 62,400.00"]]
    names = ["MCMAHON CONTRACTING, L.P.", "Klutz Construction LLC"]
    r1, a1 = rows_from_grid(fc, "selftest", "p1t0", {}, fallback_names=names)
    r0, a0 = rows_from_grid(cont, "selftest", "p1t1", {}, fallback_names=names)
    pre = (a1 or {}).get("inferred_prefix")
    deduct = [["1", "Deduct cost for furnishing and installing gas service", "1", "LS",
               "$ 6,500.00", "$ 6,500.00", "$ 3,500.00", "$ 3,500.00"],
              [E, "Sub Total Deduct Alternate Bid #1", E, E, E, "$ 6,500.00", E, "$ 3,500.00"]]
    lend = [borrows_inferred_header(r0, a0, False, cont, pre, 0, 0),
            borrows_inferred_header(r0, a0, False, cont, pre, 0, 2),        # two pages on
            borrows_inferred_header(r0, a0, False, cont + [fc[2]] * 3, pre, 0, 0),  # 4 rows
            borrows_inferred_header([], None, False, deduct, pre, 0, 0)]    # no caption row
    r2 = read((pre or []) + cont, "p1t1+inherited_hdr", names) if pre else []
    check("a short continuation under the inferred header above it",
          (len(r1), r0, lend, r2),
          (8, [], [True, False, False, False],
           [("37", "MCMAHON CONTRACTING, L.P.", 708.95, 170148.0, "BASE BID (SECTION 2- WASTEWATER)"),
            ("37", "Klutz Construction LLC", 260.0, 62400.0, "BASE BID (SECTION 2- WASTEWATER)")]))

    # 10. Arlington PWDR22005 Alternate A: the second bidder's unit price and
    #     total in one cell, its total cell empty; not split when the quantity
    #     disproves it, when the total cell holds something, without '$', or
    #     when no other pair of the row reads whole (Collin County 2021-173's
    #     'Bid Grand Total' row, every bidder's pair glued)
    gl = [hdr, ["199A", "Green Cement", "1", "LS", "$ 1 .00", "$ 1 .00", "$ 1.10 $ 1.10", E]]
    pr = [(4, 5), (6, 7)]
    okr = ["7", "Pipe", "3", "LF", "$ 2.00", "$ 6.00"]
    gt = ["1", "Bid Grand Total", "1", "job", "$43,426.72 $43,426.72", E, "$54,000.00 $54,000.00", E]
    check("a unit price and its total glued into one cell",
          [read(gl),
           split_glued_price_total(okr + ["$ 2.00 $ 5.00", E], pr, 3.0),
           split_glued_price_total(okr + ["$ 2.00 $ 6.00", "x"], pr, 3.0),
           split_glued_price_total(okr + ["2.00 6.00", E], pr, 3.0),
           split_glued_price_total(gt, pr, 1.0),
           split_glued_price_total(okr + ["$ 2 .00 $ 6.00", E], pr, 3.0)],
          [[("199A", "Klutz", 1.0, 1.0, "BASE BID"), ("199A", "Humphrey", 1.1, 1.1, "BASE BID")],
           okr + ["$ 2.00 $ 5.00", E], okr + ["$ 2.00 $ 6.00", "x"], okr + ["2.00 6.00", E], gt,
           okr + ["2 .00", "6.00"]])

    for f in fails:
        print("FAIL scope rule: " + f)
    print("scope rules: %d checks, %d failure(s)" % (n[0], len(fails)))
    return not fails


def _parse_rules_selftest():
    """The rules that repaired public lettings checked against their printed
    originals -- Rowlett 2021-09, Farmers Branch 25-17 / 26-20, Collin County
    2023-303, Lewisville 25-98-C, Mesquite 2022-062, North Richland Hills
    26-001, Coppell 2021-04-19, Dallas County 2022-014 -- each on a small tab
    shaped like the original that broke it and run through the REAL code path
    (rows_from_grid, read_pdf_coords, recover_display_rounded_quantities,
    split_packed_rows), with the look-alikes each rule must leave alone."""
    fails = []
    E = ""

    def check(name, got, want):
        if got != want:
            fails.append("%s\n  got  %r\n  want %r" % (name, got, want))

    # 1. thousand gallons, bare or spelled out with its code in parentheses --
    #    and a CONVERSION in parentheses never beats the unit outside them
    for raw, want in (("MG", "MG"), ("TGL", "MG"), ("THOUSAND GALLONS (TGL)", "MG"),
                      ("CUBIC YARD (CY)", "CY"), ("LS (SEE NOTE 3)", "LS"),
                      ("GAL", "GAL"), ("EACH", "EA"), ("PIPE (LF)", "LF"),
                      ("MG (1000 GAL)", "MG"), ("TON (2000 LB)", "TON"), ("CY (27 CF)", "CY"),
                      ("AC (43,560 SF)", "AC"), ("SY (9 SF)", "SY"), ("MO (30 DAYS)", "MO"),
                      ("DAY (8 HR)", "DAY")):
        check("norm_unit(%r)" % raw, norm_unit(raw), want)
    check("'MG' is a known unit", "MG" in KNOWN_UNITS, True)

    # 2. an UNMEASURED caption that IS a total caption is a sum, not a pay
    #    item; 'total' elsewhere in a pay item's text is not, and neither is a
    #    row numbered '#0-44', 'COFB 01', '(12)' or 'Item 5'
    for args, want in ((("BASE BID TOTAL", E, E, None), True),
                       ((E, "ALTERNATE BID TOTAL", E, None), True),
                       ((E, "PAVING SUBTOTAL", E, None), True),
                       ((E, "TOTAL BASE BID", E, None), True),
                       ((E, "STREET REPAIRS: Totals", E, None), True),
                       ((E, "Contractor's Submitted Bid Totals: April 14, 2023", E, None), True),
                       (("NOT TO EXCEED TOTAL BASE BID AMOUNT:", E, E, None), True),
                       (("FARMERS BRANCH CREEK EROSION CONTROL GRAND-TOTAL AMOUNT BASE BID "
                         "(E21, E20 & E8):", E, E, None), True),
                       (("UNIT 1 TOTAL", E, E, None), True),
                       (("ALT 1 TOTAL", E, E, None), True),
                       (("1.2", "Total Labor Cost Incorporated in Project", E, None), False),
                       ((E, "1.2 Total Labor Cost Incorporated in Project", E, None), False),
                       ((E, "Mobilization (not to exceed 5% of the Grand Total Bid Amount)",
                         "LS", 1.0), False),
                       ((E, "Mobilization (not to exceed 5% of the Grand Total Bid Amount)",
                         E, None), False),
                       (("7", "Concrete Sidewalk", E, None), False),
                       ((E, "Erosion control (total for all phases)", E, None), False),
                       ((E, "Price Per Acre -- Mowing soil conservation structures, "
                            "approximately (212) total acres 1 acre", E, None), False),
                       ((E, "State total Cost for Project Management", E, None), False),
                       (("#0-44", "Total station survey and staking", E, None), False),
                       (("COFB 01", "Subtotal of traffic control", E, None), False),
                       (("(12)", "Total station survey and staking", E, None), False),
                       (("Item 5", "Total station survey and staking", E, None), False)):
        check("is_total_label_row%r" % (args,), is_total_label_row(*args), want)

    # 3. a bidder ORDINAL caption glued to the name; a solicitation number is
    #    not one, and what follows the caption must be a firm
    check("strip_bidder_caption",
          strip_bidder_caption("BID NO. 1 Texas Civil Construction 121 Alexander Lane"),
          "Texas Civil Construction 121 Alexander Lane")
    for s in ("Bid No. 2021-09", "Bid No. 25-17 Westside Art Trail", "BIDDER 3",
              "Contractor 1 (low bid)", "Contractor 2 apparent low bidder", "Bidder 3 Base Bid"):
        check("strip_bidder_caption(%r)" % s, strip_bidder_caption(s), s)
    check("looks_like_bidder('Bid No. 2021-09')", looks_like_bidder("Bid No. 2021-09"), False)
    for ords, want in (([1, 2, 3], True), ([None, 1], True), ([12, None], False), ([2], False),
                       ([], False)):
        check("ordinal_series_ok(%r)" % ords, ordinal_series_ok(ords), want)

    # 4. an ALTERNATE caption ending a name cell; a firm merely named so is not
    #    one -- never 'Alternative', never a bare 'Alt' that may be the name's
    #    own, never a parenthetical that merely starts with the word
    for s, want in (("HomeRun Construction, LLC Alternate# 1",
                     ("HomeRun Construction, LLC", "ALT 1")),
                    ("Valvoline (Alternate)", ("Valvoline", "ALT")),
                    ("Estrada Concrete Company LLC Alternate (Item 8-12)",
                     ("Estrada Concrete Company LLC", "ALT")),
                    ("North Rock Contractors, Inc Alternate 1", ("North Rock Contractors, Inc",
                                                                 "ALT 1")),
                    ("Centerline Supply, Inc. ALT", ("Centerline Supply, Inc.", "ALT")),
                    ("Acme Paving LLC (Alt. 3)", ("Acme Paving LLC", "ALT 3")),
                    ("Alternative Energy Services LLC", ("Alternative Energy Services LLC", "")),
                    ("Texas Alternate Paving Co.", ("Texas Alternate Paving Co.", "")),
                    ("Alternate", ("Alternate", "")),
                    ("Green Alternative", ("Green Alternative", "")),
                    ("The Paving Alternative", ("The Paving Alternative", "")),
                    ("Smith & Alt", ("Smith & Alt", "")),
                    ("Smith & Alt 2", ("Smith & Alt 2", "")),
                    ("Acme Paving (Alternate bid included)",
                     ("Acme Paving (Alternate bid included)", "")),
                    ("Pollock Paper Distributors (ALTERNATIVE)",
                     ("Pollock Paper Distributors (ALTERNATIVE)", ""))):
        check("split_alternate_caption(%r)" % s, split_alternate_caption(s), want)

    # 4b. a section banner is a LABEL; a note that opens with a section word
    #     is not one.  A one-letter slip in 'alternate' is still the word.
    for s, want in (("BASE BID", "BASE BID"), ("Bid Alternate", "BID ALTERNATE"),
                    ("ALTERNATE #1 PAVING ITEMS", "ALTERNATE #1 PAVING ITEMS"),
                    ("Add Alternate # 1", "ADD ALTERNATE # 1"),
                    ("Alternate 1: Bowser Road & Windsong Trail",
                     "ALTERNATE 1: BOWSER ROAD & WINDSONG TRAIL"),
                    ("ALTERNAE BID #1", "ALTERNATE BID #1"),
                    ("Bid alternates are priced on sheet 3 and are not part of this tab", ""),
                    ("BID ALTERNATES ON SHEET 3", ""), ("Alternates not awarded", ""),
                    ("Alternate bid items are listed below", ""),
                    ("participating as a signage partner", ""), ("Alternative 1", "")):
        check("section_banner(%r)" % s, section_banner(s), want)
    for w, want in (("ALTERNAE", "ALTERNATE"), ("Altenate", "Alternate"),
                    ("ALTERANTE", "ALTERNATE"), ("Alternative", "Alternative"),
                    ("Alternates", "Alternates"), ("Altamesa", "Altamesa")):
        check("_fix_alternate_typo(%r)" % w, _fix_alternate_typo(w), want)
    for s, want in (("UNIT TOTAL PRICE AMOUNT", True), ("Unit Total Price Cost", True),
                    ("UNIT PRICE TOTAL COST", True), ("Unit Price", False),
                    ("Total Unit Price", False), ("DESCRIPTION", False)):
        check("merged_price_total_caption(%r)" % s, merged_price_total_caption(s), want)
    check("strip_address(FM road)", strip_address(
        "SYB CONSTRUCTION CO., INC 1017 S. FM 157 VENUS, TX 76084"), "SYB CONSTRUCTION CO., INC")

    def totals(recs):
        t = {}
        for r in recs:
            k = (r["bidder_raw"], r["bid_section"])
            amt = r["extended_reported"]
            t[k] = round(t.get(k, 0.0) + (r["unit_price"] if amt is None else amt), 2)
        return sorted(t.items())

    # 5. Rowlett 2021-09's template: 'BID NO. n' glued to each name and
    #    address, and BASE BID TOTAL / ALTERNATE BID TOTAL rows whose sums sit
    #    in the unit-price column.  Every bid used to drop as no_bidder_name
    #    and the estimate's base read double.
    grid = [
        ["OWNER: City of Rowlett Bid No. 2021-09", E, E, E, "Engineers Estimate", E,
         "BID NO. 1 Texas Civil Construction 121 Alexander Lane Royse City, TX 75189", E,
         "BID NO. 2 Estrada Concrete Company, LLC 309 Nichols Dr. Hutchins, TX 75141", E],
        ["ITEM NO.", "DESCRIPTION", "UNIT", "APPROX. QUANTITY", "UNIT PRICE",
         "TOTAL AMOUNT", "UNIT PRICE", "TOTAL AMOUNT", "UNIT PRICE", "TOTAL AMOUNT"],
        ["BASE BID"] + [E] * 9,
        ["1", "Mobilization (5% Maximum)", "LS", "1", "$40,000.00", "$40,000.00",
         "$25,000.00", "$25,000.00", "$22,000.00", "$22,000.00"],
        ["4", "Remove Alley Pavement", "SY", "2,900", "$24.00", "$69,600.00",
         "$10.00", "$29,000.00", "$15.00", "$43,500.00"],
        ["BASE BID TOTAL", E, E, E, "$109,600.00", E, "$54,000.00", E, "$65,500.00", E],
        ["ALTERNATE BID"] + [E] * 9,
        ["1", "Geogrid for Base", "SY", "3,686", "$3.50", "$12,901.00", "$2.00",
         "$7,372.00", "$5.00", "$18,430.00"],
        ["ALTERNATE BID TOTAL", E, E, E, "$12,901.00", E, "$7,372.00", E, "$18,430.00", E],
        ["TOTAL (BASE BID + ALTERNATE BID)", E, E, E, "$122,501.00", E, "$61,372.00", E,
         "$83,930.00", E]]
    recs, _a = rows_from_grid(grid, "selftest", "rowlett", {})
    check("rowlett-shaped tab", totals(recs), sorted({
        ("Engineers Estimate", "BASE BID"): 109600.0,
        ("Texas Civil Construction", "BASE BID"): 54000.0,
        ("Estrada Concrete Company, LLC", "BASE BID"): 65500.0,
        ("Engineers Estimate", "ALTERNATE BID"): 12901.0,
        ("Texas Civil Construction", "ALTERNATE BID"): 7372.0,
        ("Estrada Concrete Company, LLC", "ALTERNATE BID"): 18430.0}.items()))

    # 6. Farmers Branch's alternate banner: 'Bid Alternate' in the first cell
    #    of a row that repeats all seven names (past the 120-character guard),
    #    after a 'Notes:' line that opens a section of its own.
    names7 = ["American Traffic Construction LLC", "Meca Construction",
              "A&D Paving LLC", "Texas Standard Construction", "JR West Texas Concrete",
              "Axis Contracting Inc.", "Engineer OPCC"]

    def fb_row(lead, cells):
        return list(lead) + [x for c in cells for x in (c, E)]
    grid = [fb_row(["Valley View Lane at Mercer Parkway Intersection Improvements",
                    E, E, E, E], names7),
            ["Item", "Spec Item", "Description", "Unit", "Bid Qty"]
            + ["Unit Price", "Total"] * 7,
            ["71", "NCTCOG 107.21", "PROJECT SIGN", "EA", "2"]
            + ["$ 300.00", "$ 600.00"] * 7,
            fb_row(["Total Base Bid for Valley View Lane at Mercer Parkway:",
                    E, E, E, E], ["$600.00"] * 7),
            ["Notes:"] + [E] * 18,
            fb_row(["Bid Alternate", E, E, E, E], names7),
            ["72", "COFB 6000", "MAINTENANCE BOND", "LS", "1"]
            + ["$ 15,000.00", "$ 15,000.00"] * 7]
    recs, _a = rows_from_grid(grid, "selftest", "farmers", {})
    check("farmers-branch-shaped tab",
          sorted(set((r["item_no"], r["bid_section"]) for r in recs)),
          [("71", "BASE BID"), ("72", "BID ALTERNATE")])
    check("farmers-branch bidders", len(set(r["bidder_raw"] for r in recs)), 7)

    # 7. Mesquite 2022-062's alternate page names each column '<firm>
    #    Alternate# 1'; read as names they were five new BASE bidders.
    grid = [[E, E, E, E, "HomeRun Construction, LLC Alternate# 1", E,
             "A & C Construction, Inc. Alternate# 1", E],
            ["ITEM", "DESCRIPTION", "QTY", "UNIT", "UNIT", "EXTENDED", "UNIT", "EXTENDED"],
            ["1.", "Change hydro-mulched areas to sod", "1", "LS", "$750.00", "$750.00",
             "$5,000.00", "$5,000.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "mesquite", {})
    check("mesquite-shaped tab", totals(recs),
          [(("A & C Construction, Inc.", "ALT 1"), 5000.0),
           (("HomeRun Construction, LLC", "ALT 1"), 750.0)])

    # 8. the coordinate strategy applies rules 2-4 to its own records -- the
    #    ordinal caption only as one of a series over the file's columns
    import parse_coords

    def coords(bidders):
        fake = [dict(src_sheet="coords_p1", bid_section="BASE BID", item_no="1",
                     description="Mobilization", unit_raw="LS", quantity_raw="1",
                     bidder_raw=b, unit_price_raw=p, extended_raw=p) for b, p in bidders]
        fake.append(dict(src_sheet="coords_p1", bid_section="BASE BID", item_no=E,
                         description="BASE BID TOTAL", unit_raw=E, quantity_raw=E,
                         bidder_raw="Engineers Estimate", unit_price_raw="109,600.00",
                         extended_raw=E))
        saved = parse_coords.parse_pdf_by_coords
        try:
            parse_coords.parse_pdf_by_coords = lambda path: [dict(x) for x in fake]
            return read_pdf_coords("selftest.pdf", {})
        finally:
            parse_coords.parse_pdf_by_coords = saved
    recs = coords((("BID NO. 1 Texas Civil Construction", "25,000.00"),
                   ("BID NO. 2 Estrada Concrete Company, LLC", "22,000.00"),
                   ("HomeRun Construction, LLC Alternate# 1", "750.00")))
    check("coordinate records", [(r["bidder_raw"], r["bid_section"]) for r in recs],
          [("Texas Civil Construction", "BASE BID"),
           ("Estrada Concrete Company, LLC", "BASE BID"),
           ("HomeRun Construction, LLC", "ALT 1")])
    recs = coords((("BID NO. 12 Main Street Paving", "25,000.00"),
                   ("Bravo Construction", "22,000.00")))
    check("coordinate records, lone 'BID NO. 12' is no ordinal",
          [r["bidder_raw"] for r in recs], ["BID NO. 12 Main Street Paving", "Bravo Construction"])

    # 9. Lewisville 25-98-C #0-13: 9.24 CY printed as 9, every column agreeing
    def cells(sheet, q, priced):
        return [{"src_file": "selftest", "src_sheet": sheet, "bid_section": "BASE BID",
                 "item_no": "#0-13", "description": "RIPRAP (MOW STRIP)(5 IN)",
                 "unit_raw": "CUBIC YARD", "quantity": q, "bidder_raw": b,
                 "unit_price": up, "extended_reported": e} for b, up, e in priced]
    rounded = cells("lew", 9.0, [("Garret Shields Infrastructure", 600.0, 5544.0),
                                 ("Axis Contracting", 1650.0, 15246.0),
                                 ("Ed Bell Construction Company", 1785.0, 16493.4),
                                 ("OPCC", 750.0, 6930.0)])
    # ... and the look-alikes that must NOT move: one column off on its own
    # (the OPCC's 49.7 CY of #0-10 against the form's 50), a bidder writing
    # 25,500 against a 25,000 lump sum, a row with one priced column.
    alike = (cells("one-col-off", 50.0, [("Garret Shields Infrastructure", 1000.0, 50000.0),
                                         ("Axis Contracting", 616.0, 30800.0),
                                         ("OPCC", 2000.0, 99400.0)])
             + cells("lump-sum", 1.0, [("Accell Construction", 25000.0, 25500.0),
                                       ("Engineer OPCC", 30000.0, 30000.0)])
             + cells("single", 9.0, [("Garret Shields Infrastructure", 600.0, 5544.0)]))
    got = recover_display_rounded_quantities(rounded + alike)
    check("display-rounded quantity recovered", (got, sorted(set(
        (r["quantity"], r.get("qty_source")) for r in rounded))),
        ((1, 4), [(9.24, "display_rounded_verified")]))
    check("display-rounding look-alikes untouched", [r["quantity"] for r in alike],
          [50.0] * 3 + [1.0] * 2 + [9.0])
    # ... nor any OTHER explanation of a common factor: every extension at
    # 1.1 x q x price (5 -> 5.5), a lump sum at 1.4 x price, 0.5 AC printed 1,
    # 23.5 LF printed 23 (the half ABOVE the printed number: a spreadsheet
    # would show 24), a q* that needs three decimals.
    other = (cells("factor", 5.0, [("A", 100.0, 550.0), ("B", 120.0, 660.0), ("C", 90.0, 495.0)])
             + [dict(r, unit_raw="LS") for r in
                cells("ls-factor", 1.0, [("A", 10000.0, 14000.0), ("B", 12000.0, 16800.0)])]
             + [dict(r, unit_raw="AC") for r in
                cells("half-acre", 1.0, [("A", 4000.0, 2000.0), ("B", 3000.0, 1500.0)])]
             + cells("half-above", 23.0, [("A", 100.0, 2350.0), ("B", 90.0, 2115.0)])
             + cells("3-decimals", 12.3, [("A", 200.0, 2469.0), ("B", 100.0, 1234.5)]))
    check("display rounding refuses other explanations",
          (recover_display_rounded_quantities(other), [r["quantity"] for r in other]),
          ((0, 0), [5.0] * 3 + [1.0] * 4 + [23.0] * 2 + [12.3] * 2))
    # ... but the exact half BELOW the printed number is a spreadsheet's display
    # of it: Cedar Hill PW22-0010 item 5, 3.5 TON printed 4 (all columns agree)
    half = [dict(r, unit_raw="TON") for r in
            cells("half-up", 4.0, [("Engineer's Estimate", 4000.0, 14000.0),
                                   ("FM Utilities, LLC", 19653.3, 68786.55),
                                   ("Gra-Tex Utilities", 14600.0, 51100.0)])]
    check("display rounding: the exact half shown half-up",
          (recover_display_rounded_quantities(half), sorted({r["quantity"] for r in half})),
          ((1, 3), [3.5]))

    # 10. rule 2 in a tab with no unit or quantity column: a pay item whose
    #     text mentions a total stays, the total line goes
    grid = [[E, "Acme Paving LLC", E, "Bravo Construction", E],
            ["Description", "Unit Price", "Total", "Unit Price", "Total"],
            ["Mobilization", "$5,000.00", "$5,000.00", "$7,000.00", "$7,000.00"],
            ["Erosion control (total for all phases)", "$1,200.00", "$1,200.00",
             "$900.00", "$900.00"],
            ["Total", "$6,200.00", "$6,200.00", "$7,900.00", "$7,900.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "no-unit", {})
    check("total word inside a pay item", totals(recs),
          [(("Acme Paving LLC", "BASE BID"), 6200.0), (("Bravo Construction", "BASE BID"), 7900.0)])

    # 11. a price-less NOTE opening with a section word is not a banner: the
    #     base items under it stay base; a real banner still opens its section
    hdr = ["Item", "Description", "Unit", "Qty", "Unit Price", "Total", "Unit Price", "Total"]
    base_rows = [["1", "Mobilization", "LS", "1", "$5,000.00", "$5,000.00", "$7,000.00",
                  "$7,000.00"],
                 ["2", "Concrete pavement 8 in", "SY", "100", "$80.00", "$8,000.00", "$75.00",
                  "$7,500.00"]]
    for note in ("Bid alternates are priced on sheet 3 and are not part of this tab",
                 "Alternates not awarded"):
        grid = ([[E, E, E, E, "Acme Paving LLC", E, "Bravo Construction", E], hdr,
                 [note] + [E] * 7] + base_rows
                + [["Bid Alternate", E, E, E, E, E, E, E],
                   ["3", "Geogrid", "SY", "100", "$3.00", "$300.00", "$2.00", "$200.00"]])
        recs, _a = rows_from_grid(grid, "selftest", "note", {})
        check("note %r is no banner" % note,
              sorted(set((r["item_no"], r["bid_section"]) for r in recs)),
              [("1", "BASE BID"), ("2", "BASE BID"), ("3", "BID ALTERNATE")])

    # 12. a lone 'BID NO. 12 <project title>' over an unnamed column is no
    #     bidder; a SERIES of ordinals still is
    grid = [[E, E, E, E, "BID NO. 12 Main Street Paving", E, "Bravo Construction", E],
            hdr] + base_rows
    recs, a = rows_from_grid(grid, "selftest", "lone-ordinal", {})
    check("lone ordinal caption", a["bidders"], ["", "Bravo Construction"])
    grid = [[E, E, E, E, "BID NO. 1 Acme Paving LLC 100 Main St Dallas, TX 75201", E,
             "BID NO. 2 Bravo Construction", E], hdr] + base_rows
    recs, a = rows_from_grid(grid, "selftest", "ordinal-series", {})
    check("ordinal caption series", a["bidders"], ["Acme Paving LLC", "Bravo Construction"])

    # 13. an acknowledgement row repeated over every column ('Yes | Yes',
    #     'Addendum 1 | Addendum 1') is not the names row
    grid = [[E, E, E, E, "Harper Brothers Construction", E, "Ragel, Inc.", E],
            ["Addendums Returned", E, E, E, "Yes", E, "Yes", E],
            ["Addendum 1", E, E, E, "Addendum 1", E, "Addendum 1", E], hdr] + base_rows
    recs, a = rows_from_grid(grid, "selftest", "ack-rows", {})
    check("acknowledgement rows are not names", a["bidders"],
          ["Harper Brothers Construction", "Ragel, Inc."])

    # 14. North Richland Hills Bid 26-001 (Harmonson Road): the low bidder's
    #     captions merged into one cell 'UNIT TOTAL PRICE AMOUNT' beside an
    #     empty one, an FM-road address, and the misspelt 'ALTERNAE BID #1'
    #     glued onto the first alternate item.  Printed: TOTAL BASE BID DDM
    #     2,503,707.00 / SYB 2,535,798.50; Alt #1 subtotal DDM 74,799.00.
    grid = [["OWNER: THE CITY OF NORTH RICHLAND HILLS BID NO. 26-001", E, E, E,
             "BID NO. 1 DDM CONSTRUCTION CORPORATION 306 W. OVELY DRIVE LAKE DALLAS, TX 75065",
             E, "BID NO. 2 SYB CONSTRUCTION CO., INC 1017 S. FM 157 VENUS, TX 76084", E],
            ["ITEM NO.", "DESCRIPTION", "UNIT", "PLAN QUANTITY", "UNIT TOTAL PRICE AMOUNT", E,
             "UNIT PRICE", "TOTAL AMOUNT"],
            [E, "UNIT 1", E, E, E, E, E, E],
            ["1. 2.", "General Items & Removals General Site Preparation", "L.S.", "1",
             "$2,428,707.00", "$2,428,707.00", "$2,457,798.50", "$2,457,798.50"],
            [E, "Excavation", "CY", "1,004", "$70.00", "$70,280.00", "$35.00", "$35,140.00"],
            [E, "Irrigation Restoration Allowance", "EA.", "1", "$4,720.00", "$4,720.00",
             "$42,860.00", "$42,860.00"],
            [E, "TOTAL BASE BID", E, E, E, "$2,503,707.00", E, "$2,535,798.50"],
            [E, "UNIT 2", E, E, E, E, E, E],
            ["1. 2.", "ALTERNAE BID #1 6 Inch Thick Flex Base", "L.S.", "7,987", "$19.00",
             "$151,753.00", "$31.00", "$247,597.00"],
            [E, "6 Inch Lime Stabilized Subgrade", "L.F.", "7,987", "$12.00", "-$95,844.00",
             "$8.50", "-$67,889.50"],
            [E, "Lime", "L.S.", "129", "$400.00", "-$51,600.00", "$425.00", "-$54,825.00"],
            ["SUBTOTAL BID UNIT 2 ITEMS 1 THRU 4", E, E, E, E, "$4,309.00", E,
             "$124,882.50"]]
    recs, a = rows_from_grid(grid, "selftest", "nrh-26-001", {})
    check("nrh 26-001 bidders", a["bidders"],
          ["DDM CONSTRUCTION CORPORATION", "SYB CONSTRUCTION CO., INC"])
    check("nrh 26-001 totals", totals(recs),
          [(("DDM CONSTRUCTION CORPORATION", "ALTERNATE BID #1"), 4309.0),
           (("DDM CONSTRUCTION CORPORATION", "BASE BID"), 2503707.0),
           (("SYB CONSTRUCTION CO., INC", "ALTERNATE BID #1"), 124882.5),
           (("SYB CONSTRUCTION CO., INC", "BASE BID"), 2535798.5)])

    # 15. Coppell 2021-04-19: every item packed into ONE table row of
    #     newline-joined cells (a trailing '$ -' line in one of them) is split
    #     back into its rows; a row whose text merely wraps is left whole
    table = [[None, None, None, None, "DDM Construction Corp.", None, "Ragel, Inc.", None],
             ["ITEM NO.", "DESCRIPTION OF ITEMS", "QUANTITY", "UNIT", "UNIT COST", "TOTAL",
              "UNIT COST", "TOTAL"],
             ["1\n2\n3", "Mobilization\nProject Signage\nUnclassified Excavation", "1\n2\n100",
              "LS\nEA\nCY", "$260,000.00\n$1,000.00\n$30.00",
              "$ 260,000.00\n$ 2,000.00\n$ 3,000.00", "$274,000.00\n$5,000.00\n$25.00",
              "$ 274,000.00\n$ 10,000.00\n$ 2,500.00\n$ -"],
             ["4", "Remove and Dispose Reinforced Concrete Pavement,\nConcrete Curb, Concrete\n"
              "Sidewalk", "10,750", "SY", "$12.00", "$129,000.00", "$14.00", "$150,500.00"]]
    split = split_packed_rows(table)
    check("packed row split", [r[0] for r in split[2:]], ["1", "2", "3", "4"])
    recs, _a = rows_from_grid([[txt(c) for c in r] for r in split], "selftest", "coppell", {})
    check("coppell-shaped tab", totals(recs),
          [(("DDM Construction Corp.", "BASE BID"), 394000.0),
           (("Ragel, Inc.", "BASE BID"), 437000.0)])

    # ---- the 2026-11-19 zero-row repairs (reports/zero_row_files.md) -------
    # 16. total captions the pair vocabulary lacked -- Mesquite 'Subtotal',
    #     Frisco 'SUBTOTAL COST', Rowlett 'BID TOTAL', the 'Bid Value'
    #     template, Coppell 'Unit Price Bid | Amount Bid' and 'UNIT $ | TOTAL $'
    #     -- and the look-alikes that must still pair with nothing
    for cells, want in ((["Unit Price", "Subtotal"], [(0, 1)]),
                        (["UNIT COST", "SUBTOTAL COST"], [(0, 1)]),
                        (["UNIT PRICE", "BID TOTAL"], [(0, 1)]),
                        (["Unit Price", "Bid Value"], [(0, 1)]),
                        (["Unit Price Bid", "Amount Bid"], [(0, 1)]),
                        (["UNIT $", "TOTAL $"], [(0, 1)]),
                        (["Unit Price", "Total Unit Price", "", "Total"], []),
                        (["Total Unit Price", "Extension"], []),
                        (["Subtotal", "$1,000.00"], []),
                        (["Avg. Unit Price Bid", "Unit Price Bid", "Amount Bid"], [(1, 2)]),
                        (["UNIT PRICE", "TOTAL ITEM COST"], [(0, 1)]),
                        # NRH 6222: 'Unit Bid Price | (blank) | Amount Bid' x N
                        (["Unit", "Unit Bid Price", E, "Amount Bid", "Unit Bid Price", E,
                          "Amount Bid"], [(1, 3), (4, 6)]),
                        # ... but one gapped block, a bare 'Unit', or a row that
                        # already has an adjacent pair, is not that template
                        (["Unit Bid Price", E, "Amount Bid"], []),
                        (["Unit", E, "Total", "Unit", E, "Total"], []),
                        (["Unit Price", "Total", "Unit Bid Price", E, "Amount Bid",
                          "Unit Bid Price", E, "Amount Bid"], [(0, 1)])):
        check("detect_price_pairs(%r)" % cells, detect_price_pairs(cells), want)
    grid = [[E, E, E, E, "GRod Construction LLC", E, E, "Infra Construction", E, E],
            ["BASE BID"] + [E] * 9,
            ["Item No.", "Spec. Item", "Est. Quantity", "Unit", "Unit Bid Price", E,
             "Amount Bid", "Unit Bid Price", E, "Amount Bid"],
            ["101", "GENERAL SITE PREPARATION", "1", "LS", "$ 60,000.00", E, "$ 60,000.00",
             "$ 12,396.00", E, "$ 12,396.00"],
            ["104", "TREE PROTECTION FENCING", "3", "EA", "$ 600.00", E, "$ 1,800.00",
             "$ 300.00", E, "$ 900.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "nrh-6222", {})
    check("price caption over two columns", totals(recs),
          [(("GRod Construction LLC", "BASE BID"), 61800.0),
           (("Infra Construction", "BASE BID"), 13296.0)])
    grid = [[E, E, E, E, "Donny P Brown, Inc dba B & B Concrete Sawing", E,
             "Ken-Do Contracting LP", E],
            ["Item No", "Item Description", "Units", "Bid Qty", "Unit Price", "Subtotal",
             "Unit Price", "Subtotal"],
            ["1", "Remove and Replace Concrete Curb and Gutter", "LF", "1000", "$ 40.00",
             "$ 40,000.00", "$ 54.00", "$ 54,000.00"],
            ["2", "Remove and Replace 4\" Concrete Sidewalk", "SF", "2000", "$ 9.00",
             "$ 18,000.00", "$ 8.50", "$ 17,000.00"]]
    recs, _a = rows_from_grid(grid, "selftest", "mesquite-subtotal", {})
    check("mesquite 'Subtotal' tab", totals(recs),
          [(("Donny P Brown, Inc dba B & B Concrete Sawing", "BASE BID"), 58000.0),
           (("Ken-Do Contracting LP", "BASE BID"), 71000.0)])

    # 17. Coppell 2021-5552 / Frisco 2203-047: the firms named on the row
    #     UNDER the captions; a caption row ('Yes | Yes'), a priced first row
    #     and names already found above are all left as they were
    hdr8 = ["ITEM NO.", "DESCRIPTION", "UNIT", "BID QTY", "Unit Price", "Extended Amount",
            "Unit Price", "Extended Amount"]
    items8 = [["101", "Mobilization (Not to Exceed 5%)", "LS", "1", "$52,000.00", "$52,000.00",
               "$25,600.00", "$25,600.00"],
              ["102", "Furnish, Install & Maintain Project Signs", "EA", "2", "$700.00",
               "$1,400.00", "$800.00", "$1,600.00"]]
    recs, a = rows_from_grid([hdr8, ["PAVING IMPROVEMENTS", E, E, E, "QUALITY EXCAVATION, LLC",
                                     E, "JESKE CONSTRUCTION COMPANY", E]] + items8,
                             "selftest", "names-below", {})
    check("names under the header", totals(recs),
          [(("JESKE CONSTRUCTION COMPANY", "BASE BID"), 27200.0),
           (("QUALITY EXCAVATION, LLC", "BASE BID"), 53400.0)])
    recs, a = rows_from_grid([hdr8, [E, E, E, E, "Yes", E, "Yes", E]] + items8,
                             "selftest", "caption-below", {})
    check("a caption row under the header names nobody", a["bidders"], ["", ""])
    recs, a = rows_from_grid([hdr8, ["11", "Remove and replace concrete", "SF", "0",
                                     "$ _________", "$ _____________", "$ _________",
                                     "$ _____________"]] + items8,
                             "selftest", "blank-form", {})
    check("a blank bid form's price blanks name nobody", a["bidders"], ["", ""])
    recs, a = rows_from_grid([hdr8] + items8 + [[E, E, E, E, "Delta Paving LLC", E,
                                                 "Echo Construction", E]],
                             "selftest", "priced-first", {})
    check("names are not read past the first priced row", a["bidders"], ["", ""])
    recs, a = rows_from_grid([[E, E, E, E, "Acme Paving LLC", E, "Bravo Construction", E], hdr8,
                              ["PAVING", E, E, E, "Delta Paving LLC", E, "Echo Construction", E]]
                             + items8, "selftest", "names-above", {})
    check("names above win over a row below", a["bidders"],
          ["Acme Paving LLC", "Bravo Construction"])

    # 18. a header-less table whose QUANTITY column abuts the money block
    #     (Mansfield 21-4436: an odd 15-column numeric run), and the first
    #     row of a continuation table, which used to be read as the names row
    def m_row(i, d, u, q, prices):
        return [str(i), "SS 9%d0" % i, d, u, q] + [x for p in prices
                                                  for x in ("$%.2f" % p, "$%.2f" % (p * float(q)))]
    cont = [m_row(1, "Mobilization/Demobilization", "LS", "1", (251900.0, 226000.25)),
            m_row(2, "Right-Of-Way Preparation", "LS", "1", (126000.0, 35000.0)),
            m_row(3, "Dry Riprap (Type A)", "SY", "520", (105.0, 145.0)),
            m_row(4, "Hydromulching", "SY", "1151", (2.5, 3.0)),
            m_row(5, "12\" PVC Sewer - Open Cut w/CCTV", "LF", "795", (160.0, 130.0))]
    synth = infer_headerless_layout(cont)
    check("odd money run: quantity found by arithmetic", synth,
          ["Item", E, "Description", "Unit", "Quantity", "Unit Price", "Total", "Unit Price",
           "Total"])
    recs, a = rows_from_grid(cont, "selftest", "mansfield-odd", {},
                             fallback_names=["Engineer's Estimate", "Blackrock Construction"])
    check("continuation table keeps its first row",
          sorted(set(r["item_no"] for r in recs)), ["1", "2", "3", "4", "5"])
    bad_q = [r[:4] + [str(7 * (k + 3))] + r[5:] for k, r in enumerate(cont)]
    check("odd money run whose extra column is no quantity is refused",
          infer_headerless_layout(bad_q), None)
    title = ["Bid Tab - Upper Reuse 24-Inch Pipeline Phase 2"] + [E] * 8
    names_row = ["Item Description", "Spec Item", "Quantity Required", "Unit of Measure", E,
                 "R Construction", E, "Belt Construction", E]
    upper = [title, names_row] + [[r[2], r[1], r[4], r[3], E] + r[5:] for r in cont]
    recs, a = rows_from_grid(upper, "selftest", "upper-reuse", {})
    check("names in the row the inferred header replaces", a and a["bidders"],
          ["R Construction", "Belt Construction"])
    banner = [names_row, ["ALTERNATE #1", E, E, E, E, E, E, E, E]] + upper[2:]
    recs, a = rows_from_grid(banner, "selftest", "banner-kept", {})
    check("a banner above the first priced row still opens its section",
          sorted(set(r["bid_section"] for r in recs)), ["ALTERNATE #1"])
    # Collin County 2025-020: firms on grid[0], the purchasing co-op under them
    coop = [[E, E, E, E, E, "United Rentals, Inc.", E, "Clifford Power Systems", E],
            [E, E, E, E, E, "Choice Partners", "22/052SG-03", "BuyBoard", "740-24"]] + upper[2:]
    recs, a = rows_from_grid(coop, "selftest", "coop-row", {})
    check("names on grid[0] beat a co-op row under them", a and a["bidders"],
          ["United Rentals, Inc.", "Clifford Power Systems"])
    # Frisco 2102-050 page 2: 'Low Bidder', then 'BIDDER 1 | BIDDER 2', then
    # the firms, then items -- labels are not names, the firms are
    labels = [[E, E, E, E, E, "Low Bidder", E, E, E],
              [E, E, E, E, E, "BIDDER 1", E, "BIDDER 2", E],
              [E, E, E, E, E, "McMahon Contracting, LP", E, "Mario Sinacola & Sons", E]]
    recs, a = rows_from_grid(labels + upper[2:], "selftest", "rank-labels", {})
    check("rank and ordinal labels are not names", a and a["bidders"],
          ["McMahon Contracting, LP", "Mario Sinacola & Sons"])
    check("label cells", [_caption_only(s) for s in (
        "Low Bidder", "BIDDER 2", "Apparent Low Bidder", "ENGINEER'S ESTIMATE",
        "Engineers Estimate", "Lowe Construction LLC")],
        [True, True, True, False, False, False])

    # 19. Mansfield 21-4092: 'QUANTITY | UNIT' printed over 'LS | 1'; a tab
    #     whose captions fit, and one with a single odd row, are left alone
    hdr_q = ["ITEM NO.", "DESCRIPTION OF ITEMS", "QUANTITY", "UNIT", "UNIT COST", "TOTAL",
             "UNIT COST", "TOTAL"]
    swapped = [["A1", "Right of Way Preparation", "LS", "1", "$12,500.00", "$12,500.00",
                "$32,000.00", "$32,000.00"],
               ["A2", "Unclassified Street Excavation", "CY", "400", "$40.00", "$16,000.00",
                "$40.00", "$16,000.00"],
               ["A3", "7\" Reinforced Concrete Pavement", "SY", "611", "$76.00", "$46,436.00",
                "$78.00", "$47,658.00"],
               ["B1", "18\" Class III Reinforced Concrete Pipe", "LF", "54", "$130.00",
                "$7,020.00", "$155.00", "$8,370.00"]]
    names_q = [E, E, E, E, "GROD Construction, LLC", E, "McClendon Construction Co., Inc.", E]
    recs, a = rows_from_grid([names_q, hdr_q] + swapped, "selftest", "swapped", {})
    check("unit and quantity swapped by content",
          sorted(set((r["item_no"], r["unit"], r["quantity"]) for r in recs)),
          [("A1", "LS", 1.0), ("A2", "CY", 400.0), ("A3", "SY", 611.0), ("B1", "LF", 54.0)])
    fit = [r[:2] + [r[3], r[2]] + r[4:] for r in swapped]
    recs, a = rows_from_grid([names_q, hdr_q] + fit, "selftest", "fit", {})
    check("captions that fit their cells are not swapped",
          sorted(set((r["unit_raw"], r["quantity"]) for r in recs))[:2],
          [("CY", 400.0), ("LF", 54.0)])
    mixed = fit[:3] + swapped[3:]
    recs, a = rows_from_grid([names_q, hdr_q] + mixed, "selftest", "mixed", {})
    check("one odd row does not swap a tab", sorted(set(r["unit_raw"] for r in recs)),
          ["54", "CY", "LS", "SY"])

    # 20. a firm running straight into its city (Arlington Lower Johnson Creek)
    for raw, want in (("Dredgit Corporation Houston, Texas", "Dredgit Corporation"),
                      ("Dredgit Corporation Houston, TX 77001", "Dredgit Corporation"),
                      ("Renda Co Inc Roanoke, Texas", "Renda Co Inc"),
                      ("SYB Construction Company, Inc. Irving, Texas",
                       "SYB Construction Company, Inc."),
                      ("Grod Construction, LLC Boyd, TX", "Grod Construction, LLC"),
                      ("McMahon Contracting, LP Grand Prairie, Texas", "McMahon Contracting, LP"),
                      ("Houston, Texas", ""), ("Fort Worth, TX 76106", ""),
                      ("Colleyville, TX", "")):
        check("strip_address(%r)" % raw, strip_address(raw), want)
    check("looks_like_bidder(firm + city)",
          looks_like_bidder("Dredgit Corporation Houston, Texas"), True)

    # 21. a unit written as a rate (Richardson 35-25, Mansfield 22-4816)
    for raw, want in (("PER LUMP SUM", "LS"), ("PER SQUARE YARD", "SY"), ("PER TON", "TON"),
                      ("$ Per SY", "SY"), ("Per truck", "PER TRUCK")):
        check("norm_unit(%r)" % raw, norm_unit(raw), want)

    # 23. Mansfield 21-4436: the firm names printed above the ruled table, over
    #     each column pair, with the 'UNIT' / 'PRICE AMOUNT' captions between;
    #     a title running across the pairs is not a names row
    class _Col:
        def __init__(self, x0, x1):
            self.cells = [(x0, 130.0, x1, 140.0), (x0, 140.0, x1, 150.0)]

    class _Table:
        bbox = (36.0, 124.0, 765.0, 555.0)
        columns = [_Col(36, 56), _Col(56, 240), _Col(240, 523), _Col(523, 546),
                   _Col(546, 583), _Col(583, 634), _Col(634, 682), _Col(682, 721),
                   _Col(721, 766)]

    class _Page:
        def __init__(self, lines):
            self.lines = lines

        def extract_words(self):
            return [{"text": t, "x0": x0, "x1": x1, "top": top, "bottom": top + 6}
                    for top, ws in self.lines for t, x0, x1 in ws]
    m_pairs = [(5, 6), (7, 8)]           # x-ranges 583-682 and 682-766
    captions = [(109.0, [("UNIT", 602, 616), ("UNIT", 695, 709)]),
                (116.0, [("PRICE", 600, 619), ("AMOUNT", 655, 680), ("PRICE", 693, 712),
                         ("AMOUNT", 740, 765)])]
    page = _Page([(102.0, [("ENGINEER'S", 600, 634), ("ESTIMATE", 636, 670),
                           ("Blackrock", 692, 719), ("Construction", 721, 760)])] + captions)
    check("names above the ruled table", names_above_table(page, _Table(), m_pairs),
          ["ENGINEER'S ESTIMATE", "Blackrock Construction"])
    page = _Page([(100.0, [("City", 600, 614), ("of", 617, 624), ("Mansfield", 627, 660),
                           ("Utility", 672, 690), ("Relocation", 693, 730)])] + captions)
    check("a title across the pairs names nobody",
          names_above_table(page, _Table(), m_pairs), None)
    check("caption lines alone name nobody",
          names_above_table(_Page(captions), _Table(), m_pairs), None)
    #     ... nor an amount line, nor anything over a one-column table
    page = _Page([(102.0, [("25%", 600, 612), ("Contingency", 614, 660),
                           ("$3,318.75", 692, 730), ("Blackrock", 735, 760)])] + captions)
    check("a line of amounts names nobody", names_above_table(page, _Table(), m_pairs), None)
    page = _Page([(102.0, [("ENGINEER'S", 600, 634), ("ESTIMATE", 636, 670)])] + captions)
    check("a one-column table is not named from above",
          names_above_table(page, _Table(), [(5, 6)]), None)
    #     ... and the page title over the table says which bid it is
    for title, want in ((["ALTERNATIVE", "BID", "TABULATION"], "ALTERNATIVE BID TABULATION"),
                        (["BASE", "BID", "TABULATION"], ""),
                        (["BASE", "BID", "AND", "ALTERNATE", "BID", "TABULATION"], ""),
                        (["TOTAL", "BID", "ALTERNATE", "#1", "-", "SIDEWALK", "$24,000.00"], ""),
                        (["US", "HWY", "287", "Utility", "Relocation"], "")):
        words = [(t, 300 + 60 * k, 350 + 60 * k) for k, t in enumerate(title)]
        check("alternate_title_above(%r)" % " ".join(title),
              alternate_title_above(_Page([(88.0, words)] + captions), _Table()), want)
    recs, a = rows_from_grid([hdr8] + items8, "selftest", "alt-page", {},
                             fallback_names=["Acme Paving LLC", "Bravo Construction"],
                             section0="ALTERNATIVE BID TABULATION")
    check("a table opened in the page title's section",
          sorted(set(r["bid_section"] for r in recs)), ["ALTERNATIVE BID TABULATION"])

    # 24. Dallas County 2026-030 (Simonds Rd bridge): title, names, then a
    #     caption row 'Total Unit Price | Extension' above the items.  The
    #     header is inferred, the walk passes the captions and reaches the
    #     firms; Collin County 2025-101's 'NET PRICE PER UNIT' names nobody.
    dc = [["Final SCHEDULE 1 -- PAVING & DRAINAGE", E, E, E, E, E, E, E, E, E],
          [E, E, E, E, E, "Grey Sky Construction LLC", E, E, "Ragle Inc", E],
          [E, "Item No.", "Cost Category Description", "Unit", "Quantity", "Total Unit Price",
           "Extension", E, "Total Unit Price", "Extension"]]
    dc_items = [["1", "100-7001", "PREPARING ROW", "AC", "0.50", "$100,000.00", "$50,000.00", E,
                 "$94,000.00", "$47,000.00"],
                ["2", "110-7003", "EXCAVATION (SPECIAL)", "CY", "29.00", "$100.00", "$2,900.00",
                 E, "$204.00", "$5,916.00"],
                ["3", "164-7019", "HYDRO MULCH (PERM_RURAL_SAND)", "SY", "2430.00", "$4.00",
                 "$9,720.00", E, "$1.25", "$3,037.50"],
                ["4", "420-7060", "CL C CONC (PILE ENCASEMENT)", "CY", "41.80", "$2,000.00",
                 "$83,600.00", E, "$1,240.00", "$51,832.00"]]
    recs, a = rows_from_grid(dc + dc_items, "selftest", "dallas-county", {})
    check("a caption row above an inferred header is walked past", totals(recs),
          [(("Grey Sky Construction LLC", "BASE BID"), 146220.0),
           (("Ragle Inc", "BASE BID"), 107785.5)])
    check("caption-only cells", [_caption_only(s) for s in (
        "Total Unit Price", "NET PRICE PER UNIT", "PERCENT DISCOUNT (ENTER NEGATIVE VALUE)",
        "Bid Amount", "Grey Sky Construction LLC", "Unit Construction Co", "")],
        [True, True, True, True, False, False, False])

    # 25. NRH 6473: a borrowed 21-column header over an 8-column money table
    #     reads garbage that fails its own arithmetic and is refused; a
    #     continuation that extends is kept, as is one with nothing to check
    def rq(q, p, e, d="Remove and replace curb"):
        return {"quantity": q, "unit_price": p, "extended_reported": e, "description": d}
    check("inherited_parse_fits", [
        inherited_parse_fits([rq(45.0, 27000.0, None, "$30,600.00"),
                              rq(55.0, 6050.0, None, "$3,740.00"),
                              rq(23.0, 18975.0, None, "$3,300.00")]),
        inherited_parse_fits([rq(45.0, 27000.0, 9.0), rq(55.0, 6050.0, 8.0),
                              rq(23.0, 18975.0, 7.0), rq(13.0, 18200.0, 3.0)]),
        inherited_parse_fits([rq(600.0, 51.0, 30600.0), rq(110.0, 34.0, 3740.0),
                              rq(825.0, 4.0, 3300.0)]),
        inherited_parse_fits([rq(None, 51.0, None), rq(None, 34.0, None)])],
        [False, False, True, True])

    # 26. read_pdf_best: equally clean, close in coverage -> more NAMED rows
    #     wins (Arlington PWSM24005: tables named 4 of 5 bidders, coords 5)
    def fake(bidders, n=10):
        return [{"src_sheet": "p1t0", "bidder_raw": b, "quantity": 2.0, "unit_price": 5.0,
                 "extended_reported": 10.0, "unit": "LS", "unit_raw": "LS"}
                for b in bidders for _ in range(n)]
    five = ["Meca Construction LLC", "Ken-Do Construction", "Thomas II Development LLC",
            "Albros Sheet Metal LLC", "Don Smith Concrete LLC"]
    g = vars(parse_bidtabs)
    saved = (g["read_pdf"], g["read_pdf_coords"])
    try:
        g["read_pdf"] = lambda path, st: (fake(five[:1] + [""] + five[2:]), [], [])
        g["read_pdf_coords"] = lambda path, st: fake(five)
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked = st["pdf_strategy"]["selftest.pdf"]["chosen"]
        g["read_pdf"] = lambda path, st: (fake(five), [], [])
        g["read_pdf_coords"] = lambda path, st: fake(five[:1] + [""] + five[2:])
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked2 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
        # Mesquite 2020-095: every table row named, a few more coordinate
        # rows -- no named-row tie-break; the table parse stays
        g["read_pdf"] = lambda path, st: (fake(five), [], [])
        g["read_pdf_coords"] = lambda path, st: fake(five, n=11)
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked3 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
        # ... and before either, the totals the document prints (Arlington
        # PWST19007): every bidder's coordinate total is printed -> coords;
        # the table totals are -> tables
        g["read_pdf"] = lambda path, st: (fake(five), [], ["TOTAL BASE BID AMOUNT $ 1 10.00"])
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked4 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
        g["read_pdf"] = lambda path, st: (fake(five), [], ["TOTAL BASE BID AMOUNT $100.00"])
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked5 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
        # ... but not for a parse that names fewer firms (Grand Prairie Trinity
        # Blvd: page subtotals under 'Item 11', 'Item 15', 'LUMIN8')
        junk = ["Item 11", "Item 15", "LUMIN8", "Item 16", "Item 17"]
        g["read_pdf"] = lambda path, st: (fake(five), [], ["TOTAL BASE BID AMOUNT $ 1 10.00"])
        g["read_pdf_coords"] = lambda path, st: fake(junk, n=11)
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked6 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
    finally:
        g["read_pdf"], g["read_pdf_coords"] = saved
    check("tie broken by named rows", (picked, picked2, picked3), ("coords", "tables", "tables"))
    check("tie broken by printed totals", (picked4, picked5, picked6), ("coords", "tables", "tables"))
    check("printed_amounts", sorted(printed_amounts(["TOTAL $ 1 6,966,028.50 and $1,200",
                                                     "(3.25)"])), [325, 120000, 696602850, 1696602850])

    # 27. corrections found by re-measuring the corpus with rules 16-26
    #  a. Richardson 86-23: 'UNIT | BID TOTAL' on the names row is no pair
    #     (a quantity column); 'Unit Cost | Total' under it is the header
    rich = [["ITEM NO.", "DESCRIPTION", "UNIT", "BID TOTAL", "Dean Construction", E,
             "Homerun LLC", E],
            [E, E, E, E, "Unit Cost", "Total", "Unit Cost", "Total"],
            ["1", "Mobilization, Bonds, Insurance and all Permitting", "L.S.", "1",
             "$17,866.00", "$17,866.00", "$20,750.00", "$20,750.00"],
            ["4", "Temporary Orange Fencing for Tree Protection", "EA.", "9", "$134.00",
             "$1,206.00", "$200.00", "$1,800.00"]]
    check("detect_price_pairs(UNIT | BID TOTAL)", detect_price_pairs(rich[0]), [])
    check("detect_price_pairs(UNIT | TOTAL) as before",
          detect_price_pairs(["UNIT", "TOTAL"]), [(0, 1)])
    recs, a = rows_from_grid(rich, "selftest", "richardson-86-23", {})
    check("a quantity column captioned BID TOTAL", totals(recs),
          [(("Dean Construction", "BASE BID"), 19072.0), (("Homerun LLC", "BASE BID"), 22550.0)])
    #  b. a LONE name under a header must say it is a firm; interleaved text
    #     with amounts in it names nobody
    one = [["ITEM", "DESCRIPTION", "UNIT", "QTY", "Unit Price", "Total"]]
    it1 = [["1", "Kayak launch", "LS", "1", "$5,000.00", "$5,000.00"]]
    check("a lone caption under the header names nobody",
          names_below_header(one + [[E, E, E, E, "Predecessors", E]] + it1, 0, [(4, 5)]), {})
    check("a lone firm under the header is read",
          names_below_header(one + [[E, E, E, E, "North Rock Construction, LLC", E]] + it1, 0,
                             [(4, 5)]), {4: "North Rock Construction, LLC"})
    check("interleaved text names nobody", names_below_header(
        [hdr8, [E, E, E, E, "e$m b e d m e n 2 t,7 &0. 0b0ac", E,
                "th$ic c u r b , i n c1 l7u0d.in0g0", E]] + items8, 0, [(4, 5), (6, 7)]), {})
    #  c. above an inferred header, the table's own caption row is no names
    #     row (Grand Prairie's materials-testing pay estimates)
    pay = [["ITEM NO.", "DESCRIPTION OF ITEM", "Unit of Measure", "Approved Quantity",
            "Unit Price", "Value of Completed Work"],
           [E, "Concrete", E, E, E, E],
           ["1", "Compression Test Cylinders", "EACH", "240", "$17.00", "$4,080.00"],
           ["2", "Air Content, Slump, Temperature", "HOUR", "200", "$55.00", "$11,000.00"],
           ["3", "Next Day Cylinder pickup", "HOUR", "60", "$55.00", "$3,300.00"],
           ["4", "Vehicle charge", "TRIP", "120", "$35.00", "$4,200.00"]]
    recs, a = rows_from_grid(pay, "selftest", "pay-estimate", {})
    check("a pay estimate's captions name nobody", (a or {}).get("bidders"), [""])
    #  d. a borrowed header over rows that do not fit it is refused; one whose
    #     description column repeats the item number (Collin 54857) is kept
    def ri(it, d, p):
        return {"item_no": it, "description": d, "quantity": None, "unit_price": p,
                "extended_reported": None}
    check("inherited_parse_fits (misfit rows)", [
        inherited_parse_fits([ri("38", "38", 139.3), ri("39", "39", 1264.71),
                              ri("40", "40", 1592.0)]),
        inherited_parse_fits([ri("FOREMAN / SUPT", "HR", 6487.2), ri("FUEL TRUCK", "HR", 1563.68),
                              ri("HAUL TRUCK W/ LOW BOY", "HR", 1540.68)]),
        inherited_parse_fits([ri("$374,852.00", "Proposed New Funding:", 89146.0)]),
        inherited_parse_fits([ri("7", "Furnish 8-inch PVC pipe (LF)", 51.0),
                              ri("8", "Pipe bedding", 4.0)])],
        [True, False, False, True])
    #  e. an inferred table lends no header to the next one; a read one does
    g3 = [["names"], ["captions"], ["data"]]
    check("header_prefix", [header_prefix(g3, {"header_row": 2, "inferred": True}, False),
                            header_prefix(g3, {"header_row": 2}, True),
                            header_prefix(g3, {"header_row": 2}, False)],
          [None, None, [["names"], ["captions"]]])
    #     ... and a single name is lent no further than the next page
    x1 = [{"item_no": "47"}]
    nl = {"inferred": True, "bidders": ["", ""]}
    check("may_borrow_header", [
        may_borrow_header([], None, 12, 1, 5, 1, 9),               # no header: as before
        may_borrow_header(x1, nl, 12, 2, 2, 1, 12),                # Farmers Branch R2025-011
        may_borrow_header(x1, nl, 6, 1, 170, 133, 6),              # one bidder, 37 pages on
        may_borrow_header(x1, dict(nl, bidders=["Acme Paving LLC", ""]), 12, 2, 2, 1, 12),
        may_borrow_header(x1, {"bidders": ["", ""]}, 12, 2, 2, 1, 12),
        may_borrow_header(x1, nl, 12, 4, 61, 59, 8),               # Dry Branch pay estimate
        may_borrow_header([], None, 0, 0, 2, -9, 9)],
        [True, True, False, False, False, False, False])
    # (2026-11-19 Mac verification: a LIST of names now obeys the same one-page
    # reach as a single name -- the third case used to expect the list back.)
    check("lend_names", [lend_names(["Macia Specialty Contracting"], 169, 132),
                         lend_names(["Macia Specialty Contracting"], 133, 132),
                         lend_names(["Acme Paving LLC", "Bravo Construction"], 169, 132),
                         lend_names(None, 1, 0)],
          [None, ["Macia Specialty Contracting"], None, None])
    #  f. a firm glued to its street address on one line (Mansfield 21-4017)
    for raw, want in (("Ed Bell Constructin Co. 10605 Harry Hines Dallas, Texas 75220 "
                       "214-358-6581", "Ed Bell Constructin Co."),
                      ("McMahon Contracting L.P. 3019 Roy Orr Blvd. Grand Prairie, Texas 75050",
                       "McMahon Contracting L.P."),
                      ("BID OF Excel 4 Construction, LLC 5733 Hart Street Fort Worth, Texas 76112",
                       "BID OF Excel 4 Construction, LLC"),
                      ("Gra-Tex Utilities Inc. PO Box 1038 Kennedale, TX", "Gra-Tex Utilities Inc."),
                      ("Item 12. Ed Bell Construction 10605 Harry Hines Blvd. Dallas, Texas 75220",
                       "Item 12. Ed Bell Construction"),
                      ("Rebcon, LLC 400 109th", "Rebcon, LLC 400 109th")):
        check("strip_address(%r)" % raw, strip_address(raw), want)

    # 22. a workbook / a Word document published under a .pdf name
    import tempfile
    import zipfile
    with tempfile.TemporaryDirectory() as td:
        wbp = os.path.join(td, "Exhibit_A_-_Bid_Tabulation.pdf")
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in ([None, None, None, "H&H Concrete", None, "Custom Crete", None],
                    ["Item", "Quantity", "Unit", "Unit Price", "Total", "Unit Price", "Total"],
                    ['Class "A" 3,000 psi - 5 sack', 250, "Cubic Yard", 173, 43250, 180.9, 45225],
                    ['Class "C" 3,600 psi - 6 sack', 50, "Cubic Yard", 183, 9150, 187.9, 9395]):
            ws.append(row)
        wb.save(wbp)
        docp = os.path.join(td, "Bid_Tab.pdf")
        with zipfile.ZipFile(docp, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("word/document.xml", "<document/>")
        pdfp = os.path.join(td, "real.pdf")
        with open(pdfp, "wb") as fh:
            fh.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        check("sniff_office", [sniff_office(p) for p in (wbp, docp, pdfp)], ["xlsx", "docx", ""])
        recs, _aud, _s = read_xlsx(wbp, {})
        check("a workbook named .pdf is read", totals(recs),
              [(("Custom Crete", "BASE BID"), 54620.0), (("H&H Concrete", "BASE BID"), 52400.0)])

    # 28. fixes from the Mac verification of rules 16-27 (2026-11-19;
    #     reports/parser_fix_verification.md)
    #  a. estimate columns and columns derived from the bids are no bidders
    check("ENGINEER_RE, estimates", [ENGINEER_RE.search(s) is not None for s in (
        "Engineer", "ENGINEER'S", "Engineer's EOPC", "Engineer's EstimRaotaed way", "OPC",
        "Westwood Professional Services", "ENGINEERING ESTIMATE", "City Estimate",
        "Garver OPCC", "Neel-Schaffer, Inc.")], [True] * 10)
    check("ENGINEER_RE, firms that bid", [ENGINEER_RE.search(s) is not None for s in (
        "WG Engineering & Construction, LLC", "Knight Engineering & Construction",
        "Engineered Solutions LLC", "Rebcon, Inc. (estimating@example.com)",
        "Tellus Consulting", "WESTRA CONSULTANTS, LLC", "Roy-Comark Consulting Services",
        "JABG Construction & Engineer (Thomas 11 Development LLC)",
        "Jim Bowman Construction", "Value Paving LLC")], [False] * 10)
    check("COMPUTED_COL_RE, bidders named first", [COMPUTED_COL_RE.match(s) is not None for s in (
        "BIDDER AVERAGE", "Bid Average", "All Bidders' Average", "Average Bid",
        "Low Bid Construction", "Bidder 1")], [True, True, True, True, False, False])
    check("DERIVED_COL_RE", [DERIVED_COL_RE.match(s) is not None for s in (
        "BID Opening", "Value Engineered", "Value Paving LLC", "Opening Day Builders")],
        [True, True, False, False])
    eng = [["ITEM", "DESCRIPTION", "UNIT", "QTY", "Engineer", E, "Tiseo Paving", E],
           [E, E, E, E, "Unit Price", "Total", "Unit Price", "Total"],
           ["P1", "Mobilization (5% Max)", "LS", "1", "$800,000.00", "$800,000.00",
            "$790,500.00", "$790,500.00"],
           ["P2", "General Site Preparation", "LS", "1", "$300,000.00", "$300,000.00",
            "$895,000.00", "$895,000.00"]]
    recs, a = rows_from_grid(eng, "selftest", "frisco-2510-007", {})
    check("a column headed 'Engineer' is the estimate",
          sorted({(r["bidder_raw"], r["is_engineer_estimate"]) for r in recs}),
          [("Engineer", True), ("Tiseo Paving", False)])
    #  b. rule 15 counts columns of two or more rows, on grand-total lines only
    one_row = [{"bidder_raw": "Acme Paving LLC", "unit_price": 5000.0, "quantity": 1.0,
                "extended_reported": 5000.0, "item_no": "1", "bid_section": "BASE BID"}]
    check("a one-row column proves nothing", printed_total_hits(one_row, {500000}), 0)
    check("total_line_amounts", sorted(total_line_amounts([
        "SUBTOTAL MOBILIZATION, BONDS & SWPPP : $ 205,000.00 $ 205,000.00",
        "Sub-Total $ 1,000.00", "201 Site Preparation 1 LS $ 28,500.00 $ 28,500.00",
        "TOTAL BASE BID AMOUNT $ 2,598,011.95 $ 4,384,356.00"])),
        [259801195, 438435600])

    def fake2(spec):
        return [{"src_sheet": "p1t0", "bidder_raw": b, "quantity": 1.0, "unit_price": amt,
                 "extended_reported": amt, "unit": "LS", "unit_raw": "LS",
                 "item_no": str(i + 1), "bid_section": "BASE BID"}
                for b, n, amt in spec for i in range(n)]
    g = vars(parse_bidtabs)
    saved = (g["read_pdf"], g["read_pdf_coords"])
    try:
        # Green Oaks: the table parse holds 3 rows of one bidder (= a printed
        # SUBTOTAL) and 15 of the other; the coordinate parse 17 of each
        g["read_pdf"] = lambda path, st: (
            fake2([("Dredgit Corporation", 3, 68333.33), ("Paragon Integrated LLC", 15, 1000.0)]),
            [], ["SUBTOTAL MOBILIZATION, BONDS & SWPPP : $ 204,999.99 $ 205,000.00",
                 "TOTAL BASE BID AMOUNT $ 2,598,011.95 $ 4,384,356.00"])
        g["read_pdf_coords"] = lambda path, st: fake2(
            [("Dredgit Corporation", 17, 1000.0), ("Paragon Integrated LLC", 17, 1000.0)])
        st = {}
        read_pdf_best("selftest.pdf", st)
        picked7 = st["pdf_strategy"]["selftest.pdf"]["chosen"]
    finally:
        g["read_pdf"], g["read_pdf_coords"] = saved
    check("a section subtotal does not beat a fuller parse", picked7, "coords")
    #  c. a list of names reaches the next page, no further
    check("lend_names, a list on the next page",
          lend_names(["Acme Paving LLC", "Bravo Construction"], 133, 132),
          ["Acme Paving LLC", "Bravo Construction"])
    #  d. a caption broken by a stray space is still a caption
    check("QUANTIT Y is no name", [looks_like_bidder("QUANTIT Y"), _caption_only("QUANTIT Y"),
                                   looks_like_bidder("A T Construction, LLC"),
                                   _caption_only("C Green Scaping LP")],
          [False, True, True, False])
    check("UNI T is the unit column (the quantity caption is not squeezed)",
          [detect_meta_cols(["ITEM NO.", "DESCRIPTION OF ITEMS", "UNI T", "QTY"], 4),
           detect_meta_cols(["ITEM NO.", "DESCRIPTION OF ITEMS", "UNIT", "QUANTIT Y"], 4)],
          [{"item": 0, "desc": 1, "unit": 2, "qty": 3}, {"item": 0, "desc": 1, "unit": 2, "qty": None}])
    pond = [[E, E, E, E, "McClendon ConstructionCo., Inc.", E, "Urban Infraconstruction LLC", E],
            ["ITEM NO.", "DESCRIPTION OF ITEMS", "UNIT", "QUANTIT Y", E, E, E, E],
            ["PAVING IMPROVEMENTS", E, E, E, "UNIT COST", "TOTAL", "UNIT COST", "TOTAL"],
            ["A1", "Right of Way Preparation", "LS", "1", "$52,000.00", "$52,000.00",
             "$90,000.00", "$90,000.00"],
            ["A2", "Unclassified Street Excavation", "CY", "870", "$40.00", "$34,800.00",
             "$50.00", "$43,500.00"]]
    recs, a = rows_from_grid(pond, "selftest", "mansfield-22-5047", {})
    check("Pond Street: the firm, not 'QUANTIT Y'",
          (a["bidders"], len(recs)),
          (["McClendon ConstructionCo., Inc.", "Urban Infraconstruction LLC"], 4))
    #  e. an empty spacer row does not pin the inferred header under a title
    tank = [["NEEL-SCHAFFER - BID TABULATION", E, E, E, E, E, "Low Bidder", E],
            ["OWNER: CITY OF ROWLETT", E, E, E,
             "I&S Tank Services LLC\n8041 Telegraph Rd\nQuinlan, TX 75474", E,
             "O&J Coatings, Inc.\n1720 Cynthia Ln\nHurst, TX 76054", E],
            ["ITEM", E, E, "PLAN", "UNIT", E, "UNIT", E],
            ["NO.", "ITEM DESCRIPTION", "UNIT", "QTY.", "PRICE", "COST", "PRICE", "COST"],
            [E, E, E, E, E, E, E, E],
            ["1", "Mobilization / Demobilization", "LS", "1", "$57,180.00", "$57,180.00",
             "$15,000.00", "$15,000.00"],
            ["2", "Paint interior coating system", "LS", "1", "$230,150.00", "$230,150.00",
             "$330,000.00", "$330,000.00"],
            ["3", "Paint exterior coating system", "LS", "1", "$225,170.00", "$225,170.00",
             "$300,000.00", "$300,000.00"]]
    recs, a = rows_from_grid(tank, "selftest", "rowlett-2024-02", {})
    check("names under a title row and over a blank row are read",
          [b for b in (a or {}).get("bidders", [])],
          ["I&S Tank Services LLC", "O&J Coatings, Inc."])
    #  f. a leading item number is split out where the page proves the column
    def crec(d, b="Meca Construction LLC"):
        return {"src_sheet": "coords_p1", "item_no": "", "description": d, "bidder_raw": b}
    pg = [crec(d, b) for b in ("Meca Construction LLC", "Ken-Do Contracting LP") for d in (
        "101 Mobilization & Bonds", "102 Construction Contingency for Public Works Items",
        "201 8-inch High Early Strength Reinforced Concrete Paving",
        "202 Remove & Replace Reinforced Concrete Pavement")]
    split_glued_item_numbers(pg)
    check("item numbers split from coordinate descriptions",
          [(r["item_no"], r["description"]) for r in pg[:3]],
          [("101", "Mobilization & Bonds"),
           ("102", "Construction Contingency for Public Works Items"),
           ("201", "8-inch High Early Strength Reinforced Concrete Paving")])
    sizes = [crec(d) for d in ("8 in. PVC Water Pipe", "12 in. PVC Water Pipe",
                               "15 in. RCP Storm Pipe", "2 Year Maintenance Bond")]
    few = [crec(d) for d in ("101 Mobilization", "102 Traffic Control")]
    split_glued_item_numbers(sizes)
    split_glued_item_numbers(few)
    check("sizes, counts and short pages are left alone",
          [r["item_no"] for r in sizes + few], [""] * 6)
    #  g. dedup: the leftover pages of a file already proven to repeat another
    rowsA1 = [{"bidder": "B&B Concrete", "unit": "LS", "quantity": 1, "unit_price": float(p)}
              for p in range(100, 110)]
    rowsA2 = [{"bidder": "B&B Concrete", "unit": "EA", "quantity": 25, "unit_price": float(p)}
              for p in (150, 151, 152, 153)]
    data = {("a.pdf", "p1"): rowsA1, ("a.pdf", "p2"): rowsA2,
            ("b.pdf", "p1"): [dict(x) for x in rowsA1], ("b.pdf", "p2"): [dict(x) for x in rowsA2]}
    sg = {k: set(dedup.sig_of(x) for x in v) for k, v in data.items()}
    dr, _ov = dedup.find_duplicate_sheets(sg, {k: set(s[1:] for s in v) for k, v in sg.items()},
                                          lambda k: data[k], lambda k: "mesquite")
    check("a short page of a proven copy goes too", sorted(dr), [("b.pdf", "p1"), ("b.pdf", "p2")])
    # two files that each won one page keep both survivors
    rowsB1 = [{"bidder": "Ed Bell", "unit": "SY", "quantity": 40, "unit_price": float(p)}
              for p in range(200, 210)]
    data2 = {("a.pdf", "p1"): rowsA1, ("a.pdf", "p2"): rowsB1,
             ("b.pdf", "p1"): [dict(x) for x in rowsA1],
             ("b.pdf", "p2"): [dict(x) for x in rowsB1] + [
                 {"bidder": "Ed Bell", "unit": "SY", "quantity": 40, "unit_price": 999.0}]}
    sg2 = {k: set(dedup.sig_of(x) for x in v) for k, v in data2.items()}
    dr2, _ov2 = dedup.find_duplicate_sheets(sg2, {k: set(s[1:] for s in v) for k, v in sg2.items()},
                                            lambda k: data2[k], lambda k: "mesquite")
    check("mixed winners keep one copy of each page", len(dr2), 2)
    with tempfile.TemporaryDirectory() as td:
        pth = {}
        for nm, body in (("x.pdf", b"%PDF-1.4 same"), ("y.pdf", b"%PDF-1.4 same"),
                         ("z.pdf", b"%PDF-1.4 other")):
            pth[nm] = os.path.join(td, nm)
            with open(pth[nm], "wb") as fh:
                fh.write(body)
        check("identical_file_groups", identical_file_groups(sorted(pth), pth), [["x.pdf", "y.pdf"]])
    #  h. the site-level reader runs on its exact file only
    check("site_level_inputs", site_level_inputs([
        "Example Creek Bid Tabulation.pdf",
        "external/cedar_hill/2025-04-25_PW22-0011_Bear_Creek_Rd_and_S_Example_Rd_"
        "Intersection_Improvements_Bid_Tabulation.pdf",
        "external/example/Example Creek Bid Tabulation.pdf"],
        frozenset({"Example Creek Bid Tabulation.pdf"})),
        ["Example Creek Bid Tabulation.pdf"])
    #  i. a file whose bidder names are mostly noise
    check("garbled_name", [garbled_name(s) for s in (
        "AXIS (Qml\\ACTJNG l~C", "DOM Ccmn'RUCT10fll COftPOAATIO!ol",
        "MiUltOSW.tU;'(ltA r..SONS DC", "McMahon Contracting, L.P.",
        "Orteg;; Land Clearing, LLC", "3D CONTRACTORS, LLC", "R e y e s G r o u p, Ltd.")],
        [True, True, True, False, False, False, False])
    gr = [{"src_file": f, "bidder_raw": b, "is_engineer_estimate": False}
          for f, b in (("bad.pdf", "AXIS (Qml\\ACTJNG l~C"),
                       ("bad.pdf", "DOM Ccmn'RUCT10fll COftPOAATIO!ol"),
                       ("bad.pdf", "MiUltOSW.tU;'(ltA r..SONS DC"),
                       ("bad.pdf", "TIH'O ,A'UING\" CO"), ("bad.pdf", "AVERAGES"),
                       ("ok.pdf", "Au,nm C4notructTon, LLC"), ("ok.pdf", "Jeske Construction"),
                       ("ok.pdf", "Tiseo Paving Company"))]
    check("garbled_files", garbled_files(gr), {"bad.pdf": (3, 4)})
    #  j. a lump sum is one unit: LS with a quantity above one that extends per
    #     unit loses the LS (Mansfield 22-4735 pipe bursting, 1,596 'LS') -- and
    #     only the LS: it is not unit_suspect, so its money stays in the totals
    lsr = [{"unit": "LS", "quantity": 1596.0, "ext_mismatch": ""},
           {"unit": "LS", "quantity": 1.0, "ext_mismatch": ""},
           {"unit": "LS", "quantity": 12.0, "ext_mismatch": "Y"},
           {"unit": "LF", "quantity": 1596.0, "ext_mismatch": ""}]
    check("clear_lump_sum_with_quantity",
          ([clear_lump_sum_with_quantity(r) for r in lsr],
           [(r["unit"], r.get("unit_suspect"), r.get("unit_note")) for r in lsr]),
          ([True, False, False, False],
           [("", None, "lump_sum_with_quantity"), ("LS", None, None), ("LS", None, None),
            ("LF", None, None)]))
    #  k. the words of several items stacked in the first item's cell
    stacked = [["23", "Transfer existing water meter to relocated box\nTie into existing water line\n"
                      "Furnish and install 20\" x 8\" tapping sleeve and tapping gate valve",
                "274", "EA", "$100", "$ 27,400.00"],
               ["24", None, "30", "EA", "$3,650", "$ 109,500.00"],
               ["25", "", "1", "EA", "$19,250", "$ 19,250.00"],
               ["26", "Cut and plug existing water main", "16", "EA", "$750", "$ 12,000.00"]]
    sp = spread_stacked_cells(stacked)
    check("stacked descriptions spread one per row", [r[1] for r in sp],
          ["Transfer existing water meter to relocated box", "Tie into existing water line",
           "Furnish and install 20\" x 8\" tapping sleeve and tapping gate valve",
           "Cut and plug existing water main"])
    items12 = [["1 Mobilization\n2 Furnish and install 20-inch PVC water pipe AWWA C905\n"
                "(DR-18) by open cut, including testing", "", "1", "LS", "$104,441", "$ 104,441.00"],
               ["", "", "10", "LF", "$384", "$ 3,840.00"]]
    check("stacked item cells spread by their numbers", [r[0] for r in spread_stacked_cells(items12)],
          ["1 Mobilization", "2 Furnish and install 20-inch PVC water pipe AWWA C905 (DR-18) by "
                             "open cut, including testing"])
    wrapped = [["5", "Furnish and install 8-inch PVC water pipe by open cut,\nincluding embedment",
                "866", "LF", "$67", "$ 58,022.00"],
               ["6", "", "11", "LF", "$73", "$ 803.00"]]
    check("a wrapped description is one entry, so nothing moves",
          [r[1] for r in spread_stacked_cells(wrapped)],
          ["Furnish and install 8-inch PVC water pipe by open cut,\nincluding embedment", ""])
    # the row below is the TOTAL line (money, no unit): it never takes the
    # last line of a wrapped description (Collin 59077 'Stand' / 'MFS22, ...')
    over_total = [["7", "Dell Pro Micro All-In-One Stand\nMFS22, 452-BDUB", "1", "EA", "$600", "$600.00"],
                  ["", None, "", "", "", "$135,470.00"],
                  ["", "", "", "", "$1,200", "$135,470.00"]]
    check("a wrapped description above a total line stays whole",
          [r[1] for r in spread_stacked_cells(over_total)],
          ["Dell Pro Micro All-In-One Stand\nMFS22, 452-BDUB", None, ""])
    caps = [["409", "12\" STONE ROCK RIPRAP, 24\" TOTAL LAYER THICKNESS\nCONCRETE TOE WALLS",
             "500", "SY", "$95", "$47,500.00"],
            ["410", "", "20", "SY", "$40", "$800.00"]]
    check("a description in capitals only is one entry",
          [r[1] for r in spread_stacked_cells(caps)],
          ["12\" STONE ROCK RIPRAP, 24\" TOTAL LAYER THICKNESS\nCONCRETE TOE WALLS", ""])
    hdr_b =[["ITEM", "DESCRIPTION", "BID QTY", "UNIT", "UNIT PRICE", "TOTAL AMOUNT"]]
    recs, a = rows_from_grid([hdr_b[0]] + [[txt(c) for c in r] for r in spread_stacked_cells(items12)],
                             "selftest", "bedford", {}, fallback_names=["SYB Construction Co., INC"])
    check("'1 Mobilization' in the item cell is item 1, 'Mobilization'",
          [(r["item_no"], r["description"][:22], r["quantity"]) for r in recs],
          [("1", "Mobilization", 1.0), ("2", "Furnish and install 20", 10.0)])

    # 29. second round (reports/parser_fix_verification.md section 14)
    #  a. a quantity never read, given back by extension / price when every
    #     priced column of the grid row agrees (Mansfield 22-5047 page 1)
    def qrow(item, cells, q=None, sh="p1t0", unit="SY"):
        return [{"src_file": "f.pdf", "src_sheet": sh, "bid_section": "BASE BID",
                 "item_no": item, "description": "item " + item, "unit_raw": unit,
                 "quantity": q, "bidder_raw": b, "unit_price": u, "extended_reported": e}
                for b, u, e in cells]
    qr = (qrow("1", [("Acme", 7528.07, 22584.21), ("Bravo", 7211.0, 21633.0),
                     ("Engineer's Estimate", 7000.0, 21000.0)])          # 3, prices rounded
          + qrow("2", [("Acme", 0.19, 29108.0), ("Bravo", 0.28, 42896.0)])   # 153,200
          + qrow("3", [("Acme", 10.0, 210.0), ("Bravo", 10.0, 250.0)])       # 21 vs 25
          + qrow("4", [("Acme", 50.0, 1000.0)])                              # one column
          + qrow("5", [("Acme", 50.0, 1000.0), ("Bravo", 40.0, None)])       # one unextended
          + qrow("6", [("Acme", 50.0, 1000.0), ("Bravo", 40.0, 800.0)], q=20.0)
          + qrow("7", [("Acme", 204955.9, 204955.9), ("Bravo", 250000.0, 250000.0)],
                 unit="LS"))
    check("recover_quantity_from_extensions",
          (recover_quantity_from_extensions(qr),
           [(r["item_no"], r["quantity"], r.get("qty_source")) for r in qr[::2]]),
          ((3, 7), [("1", 3.0, "implied_by_columns"), ("1", 3.0, "implied_by_columns"),
                    ("2", 153200.0, "implied_by_columns"), ("3", None, None),
                    ("5", None, None), ("6", 20.0, None), ("7", 1.0, "implied_by_columns")]))
    #  b. a P.E. seal marks the engineer, but not in a cell labelled a bidder's
    check("P.E. in a bidder's caption is not an estimate",
          [bool(ENGINEER_RE.search(s)) for s in (
              "n, P.E. 4/1/2025 BIDDER 1", "Jane Doe, P.E.",
              "Freese and Nichols, Inc. Jane Doe, P.E. (555)555-0100",
              "C.P.E. Construction LLC", "Contractor: Smith Paving (P.E. on staff)")],
          [False, True, True, False, False])
    #  c. 'BID OF' is a caption, not part of the firm; 'LOW BID' stays (rank_of)
    check("canon_bidder drops 'BID OF'",
          [canon_bidder(s) for s in ("BID OF Atkins Bros. Equip. Co., Inc.",
                                     "Bid of: Kitching & Co., LLC", "LOW BID Atkins Bros.",
                                     "Bidwell Construction", "BID OF")],
          ["Atkins Bros. Equip. Co., Inc.", "Kitching & Co., LLC", "LOW BID Atkins Bros.",
           "Bidwell Construction", "BID OF"])
    #  d. a section's own total is not a grand total (rule 15 and the gate)
    check("section_total_line",
          [section_total_line(s) for s in (
              "SECTION A - PAVING - TOTAL $ 1,234.00", "TOTAL SECTION II $ 5.00",
              "Total for Section C: $ 9.00", "Total Group 5 $ 3.00",
              "TOTAL SECTION I-II $ 6.00", "Total Bid Amount BASE BID (SECTION 1) $ 7.00",
              "TOTAL AMOUNT OF BASE BID + SECTION I $ 8.00", "GRAND TOTAL $ 9.00",
              "Total Sections 1 and 2 $ 10.00")],
          [True, True, True, True, False, False, False, False, False])
    check("total_line_amounts skips section totals",
          sorted(total_line_amounts(["SECTION A - PAVING - TOTAL $ 1,234.00",
                                     "TOTAL BASE BID $ 4,346,532.63", "SUBTOTAL $ 99.00"])),
          [434653263])
    #  e. what the document holds: distinct item lines, once per (number, word)
    dl = ["BID TABULATION 2026", "101 Mobilization & Bonds 1 LS $ 21,000.00 $ 21,000.00",
          "102 Storm Water Pollution Prevention Plan 1 LS $ 7,000.00 $ 7,000.00",
          "101 Mobilization & Bonds 1 LS $ 20,000.00 $ 20,000.00",    # next bidder's page
          "1 Clearing 1 LS 500.00 500.00", "1 Excavation 10 CY 5.00 50.00",   # section B restarts
          "2. Approve the contract in the amount of $1,234.56",       # one number: not an item
          "TOTAL BASE BID $ 28,000.00 $ 27,000.00"]
    check("document_facts", document_facts(dl),
          {"items": 4, "totals": [123456, 2700000, 2800000],   # the approval line's amount counts
           "total_lines": [2700000, 2800000], "contract_hint": ""})
    check("document_facts: amounts off the item lines, bare workbook numbers",
          document_facts(["Klutz Construction, LLC 672,774.00",
                          "1.01 Mobilization, Insurance, and Bonding 1 LS $14,256.00 $14,256.00",
                          "Schedule 1 - General Conditions $14,256.00 $20,000.00",
                          "SUBTOTAL PAVING $ 5,000.00",
                          "Total Amount Base Bid | 4218650.75 | 2954810 | 2026"])["totals"],
          [202600, 67277400, 295481000, 421865075])           # a bare '2026' in a row counts too
    #  g. a lump sum printed as its amount only (Addison Surveyor), and an item
    #     whose words say it is an alternate
    gl = [["ITEM", "DESCRIPTION", "QUANTITY", "UNIT", "UNIT PRICE", "BID AMOUNT",
           "UNIT PRICE", "BID AMOUNT"],
          ["1", "Paving repair", "250", "SY", "63", "$ 15,750.00", "$ 100.00", "$ 25,000.00"],
          ["2", "Sitework and dosing building", "1", "LS", "", "$ 645,000.00", "",
           "$ 661,000.00"],
          ["5", "Mobilization", "1", "LS", "", "$ 42,000.00", "$ 2,800.00", "$ 2,800.00"],
          ["A", "Additive Alternative: Porous pavers", "1", "LS", "", "$ 33,000.00", "",
           "$ 24,600.00"],
          ["", "BASE BID", "", "", "", "", "", ""],
          ["6", "Trench safety", "40", "LF", "", "", "", ""]]
    recs, a = rows_from_grid(gl, "selftest", "addison", {},
                             fallback_names=["Austin Bridge", "Dake Construction"])
    check("a lump sum's amount is its price; an 'Additive Alternative' row is an alternate",
          [(r["item_no"], r["bidder_raw"], r["unit_price"], r["bid_section"]) for r in recs],
          [("1", "Austin Bridge", 63.0, "BASE BID"), ("1", "Dake Construction", 100.0, "BASE BID"),
           ("2", "Austin Bridge", 645000.0, "BASE BID"),
           ("2", "Dake Construction", 661000.0, "BASE BID"),
           # round 3: a column that prints a lump sum's amount only bid that
           # amount even where another column prints its unit price too
           # (Farmers Branch Reach 3's $80,000 allowance; lump_sum_amount_prices)
           ("5", "Austin Bridge", 42000.0, "BASE BID"),
           ("5", "Dake Construction", 2800.0, "BASE BID"),
           ("A", "Austin Bridge", 33000.0, "ALT A"), ("A", "Dake Construction", 24600.0, "ALT A")])
    #  h. a reading whose checkable rows nearly all fail arithmetic
    fa = ([{"src_file": "bad.pdf", "extended_calc": 1.0, "extended_reported": 9.0,
            "ext_mismatch": "Y"}] * 10
          + [{"src_file": "ok.pdf", "extended_calc": 1.0, "extended_reported": 9.0,
              "ext_mismatch": "Y"}] * 8
          + [{"src_file": "ok.pdf", "extended_calc": 9.0, "extended_reported": 9.0,
              "ext_mismatch": ""}] * 4
          + [{"src_file": "few.pdf", "extended_calc": 1.0, "extended_reported": 9.0,
              "ext_mismatch": "Y"}] * 5)
    check("failed_arithmetic_files", failed_arithmetic_files(fa), {"bad.pdf"})
    #  i. a bid allowance's unit
    check("norm_unit reads 'B.A.' as an allowance", [norm_unit(x) for x in ("B.A.", "b.a", "BA", "Bid Allowance")],
          ["ALLOW", "ALLOW", "BA", "ALLOW"])            # a bare 'BA' is left as printed
    #  f. the locked public test set: held-out public files are 'public_test',
    #     other public files 'external', top-level company files 'internal'
    import public_holdout
    held = sorted(public_holdout.holdout_files())
    check("input_source_set",
          [input_source_set(x) for x in (held[:1] or ["external/x/not_listed.pdf"])
           + ["external/arlington/not_in_the_test_set.pdf",
              "Example Creek Bid Tabulation.pdf"]],
          (["public_test"] if held else ["external"]) + ["external", "internal"])
    if not held:
        print("  note: data/test_holdout/public_holdout.csv lists no file; the held-out "
              "case was not exercised")
    _split_layout_selftest(check, totals)

    for f in fails:
        print("FAIL parse rule: " + f)
    print("parse rules: %d failure(s)" % len(fails))
    return not fails


def _split_layout_selftest(check, totals):
    """Parser round 3 (helper B): tabs whose table is split, stacked or
    captioned unusually -- Seagoville PW2501, Keller 25-346, Dallas County
    2026-006-7091, North Richland Hills RFB 24-033, Bedford Parkwood Drive --
    each on a small tab shaped like the original, with its look-alikes."""
    E = ""
    #  a. a caption row repeated under NEW names starts a new bidder block
    #     (Keller 25-346); under the same names it changes nothing
    hdr = ["ITEM NO.", "DESCRIPTION OF ITEMS", "QUANTITY", "UNIT", "UNIT COST", "TOTAL",
           "UNIT COST", "TOTAL"]
    blk1 = [[E, E, E, E, "AMS Land Company LLC", E, "Black Fox Services LLC", E], hdr,
            ["1", "Mobilization", "1", "LS", "$68,820.00", "$68,820.00", "$56,690.84",
             "$56,690.84"],
            ["2", "Channel Excavation", "641", "CY", "$35.00", "$22,435.00", "$12.60",
             "$8,076.60"],
            [E, "PROTECTION TOTAL", E, E, E, "$91,255.00", E, "$64,767.44"]]
    blk2 = [[E, E, E, E, "BIDDERS", E, E, E],
            [E, E, E, E, "Cole Construction Inc.", E, "FNH Construction LLC", E], hdr,
            ["1", "Mobilization", "1", "LS", "$35,080.16", "$35,080.16", "$80,000.00",
             "$80,000.00"],
            ["2", "Channel Excavation", "641", "CY", "$59.88", "$38,383.08", "$110.00",
             "$70,510.00"]]
    recs, a = rows_from_grid(blk1 + blk2, "selftest", "keller", {})
    check("stacked bidder blocks", totals(recs), sorted({
        ("AMS Land Company LLC", "BASE BID"): 91255.0,
        ("Black Fox Services LLC", "BASE BID"): 64767.44,
        ("Cole Construction Inc.", "BASE BID"): 73463.24,
        ("FNH Construction LLC", "BASE BID"): 150510.0}.items()))
    check("stacked blocks lend the last block's names", a["bidders"],
          ["Cole Construction Inc.", "FNH Construction LLC"])
    same = blk1[:4] + [hdr] + blk1[3:4]
    recs, _a = rows_from_grid(same, "selftest", "repeat", {})
    check("a caption row repeated under no names", sorted({r["bidder_raw"] for r in recs}),
          ["AMS Land Company LLC", "Black Fox Services LLC"])
    stale = blk1[:4] + [[E, E, E, E, "Black Fox Services LLC", E, "AMS Land Company LLC", E],
                        hdr] + blk1[3:4]          # the same firms again (Cedar Hill US 67)
    recs, _a = rows_from_grid(stale, "selftest", "stale", {})
    check("a caption row repeated under the same firms", totals(recs), sorted({
        ("AMS Land Company LLC", "BASE BID"): 113690.0,
        ("Black Fox Services LLC", "BASE BID"): 72844.04}.items()))
    cap = blk1[:4] + [[E, E, E, E, "Numeric", E, "Numeric Value", E], hdr] + blk1[3:4]
    recs, _a = rows_from_grid(cap, "selftest", "caption", {})
    check("a caption row repeated under captions, not firms",
          sorted({r["bidder_raw"] for r in recs}),
          ["AMS Land Company LLC", "Black Fox Services LLC"])

    #  b. no DESCRIPTION caption: the column of words is the description (NRH
    #     RFB 24-033 'Spec. Item'); the wordier column wins ('Spec Item'
    #     codes beside 'Name of Pay Item'); a named one is never moved
    g = [[E, E, E, E, "GRod Construction LLC", E, E, "Klutz Construction", E, E],
         ["Item No.", "Spec. Item", "Est. Quantity", "Unit", "Unit Bid Price", E, "Amount Bid",
          "Unit Bid Price", E, "Amount Bid"],
         ["101", "GENERAL SITE PREPARATION", "1", "LS", "$ 60,000.00", E, "$ 60,000.00",
          "$ 9,925.00", E, "$ 9,925.00"],
         ["102", "PROJECT SIGN", "1", "EA", "$ 675.00", E, "$ 675.00", "$ 550.00", E,
          "$ 550.00"],
         ["104", "TREE PROTECTION FENCING", "3", "EA", "$ 600.00", E, "$ 1,800.00",
          "$ 720.00", E, "$ 2,160.00"]]
    recs, _a = rows_from_grid(g, "selftest", "nrh", {})
    check("description column by content", sorted({(r["item_no"], r["description"])
                                                   for r in recs}),
          [("101", "GENERAL SITE PREPARATION"), ("102", "PROJECT SIGN"),
           ("104", "TREE PROTECTION FENCING")])
    g2 = [[E, E, E, E, E, "C. GREEN SCAPING, LP", E, "PATCON SERVICES, LLC", E],
          ["Item No.", "Spec Item", "Name of Pay Item", "Est Quantity", "Unit",
           "Unit Bid Price", "Amount Bid", "Unit Bid Price", "Amount Bid"],
          ["1", "NCTCOG 203.1", "GENERAL SITE PREPERATION", "1", "LS", "$ 2,850.00",
           "$ 2,850.00", "$ 11,538.39", "$ 11,538.39"],
          ["2", "TXDOT 500", "MOBILIZATION", "1", "LS", "$ 7,000.00", "$ 7,000.00",
           "$ 18,988.32", "$ 18,988.32"],
          ["3", "CITY DETAIL", "PROJECT SIGN", "2", "EA", "$ 800.00", "$ 1,600.00",
           "$ 1,691.53", "$ 3,383.06"]]
    recs, _a = rows_from_grid(g2, "selftest", "nrh2", {})
    check("the wordier column is the description", sorted({r["description"] for r in recs}),
          ["GENERAL SITE PREPERATION", "MOBILIZATION", "PROJECT SIGN"])
    g3 = [list(g2[0]), ["Item No.", "Spec Item", "Description", "Est Quantity", "Unit",
                        "Unit Bid Price", "Amount Bid", "Unit Bid Price", "Amount Bid"]] + \
        [[r[0], r[2], r[1]] + r[3:] for r in g2[2:]]
    recs, _a = rows_from_grid(g3, "selftest", "named", {})
    check("a captioned description column is kept", sorted({r["description"] for r in recs}),
          ["CITY DETAIL", "NCTCOG 203.1", "TXDOT 500"])

    #  c. two quantity columns: the one the extensions are computed on
    #     (Seagoville PW2501 'PLAN QTY. | BID QTY.'); a tie keeps the first
    g = [[E, E, E, E, E, "Atkins Bros. Equipment Co., Inc.", E, "RT&E Rural Water, LLC", E],
         ["ITEM NO.", "DESCRIPTION", "UNIT", "PLAN QTY.", "BID QTY.", "UNIT PRICE",
          "BID ESTIMATE", "UNIT PRICE", "BID ESTIMATE"],
         ["1", "Mobilization", "LS", "1", "1", "$ 12,000.00", "$ 12,000.00", "$ 6,500.00",
          "$ 6,500.00"],
         ["9", "Trench Safety System", "LF", "242", "250", "$ 1.00", "$ 2 50.00", "$ 6.40",
          "$ 1,600.00"],
         ["17", "Sodding to Match Existing", "SY", "552", "560", "$ 30.00", "$ 16,800.00",
          "$ 3.95", "$ 2,212.00"]]
    recs, _a = rows_from_grid(g, "selftest", "seagoville", {})
    check("quantity column by extensions", sorted({(r["item_no"], r["quantity"]) for r in recs}),
          [("1", 1.0), ("17", 560.0), ("9", 250.0)])
    g[3][4], g[4][4] = "242", "552"           # every printed extension on PLAN QTY.
    g[3][6], g[3][8], g[4][6], g[4][8] = "$ 242.00", "$ 1,548.80", "$ 16,560.00", "$ 2,180.40"
    recs, _a = rows_from_grid(g, "selftest", "plan", {})
    check("the first quantity caption keeps a tie", sorted({r["quantity"] for r in recs}),
          [1.0, 242.0, 552.0])
    check("a merged caption cell naming the item is no quantity column",
          [detect_meta_cols(["Line # Description Mfg QTY", "", "", "", "Unit"], 5)["qty"],
           detect_meta_cols(["Line #", "Description", "QTY", "Unit"], 4)["qty"]],
          [None, 2])
    check("'BID ESTIMATE' closes a price pair only after a price caption",
          [_is_price_pair("UNIT PRICE", "BID ESTIMATE"), _is_price_pair("UNIT", "BID ESTIMATE")],
          [True, False])

    #  d. a tab drawn as separate boxes (Seagoville PW2501): the item box and
    #     one box per bidder, rows lined up, are read as one table
    class _R(object):
        def __init__(self, top, bot):
            self.bbox = (0, top, 0, bot)

    class _T(object):
        def __init__(self, x0, x1, bands):
            self.rows = [_R(t, b) for t, b in bands]
            self.bbox = (x0, bands[0][0], x1, bands[-1][1])

    class _P(object):
        def __init__(self, objs):
            self.objs = objs

        def find_tables(self):
            return self.objs
    bands = [(150, 165), (165, 183), (183, 199)]
    items = [["ITEM NO.", "DESCRIPTION", "UNIT", "PLAN QTY.", "BID QTY."],
             ["1", "Mobilization and Demobilization", "LS", "1", "1"],
             ["9", "Trench Safety System", "LF", "242", "250"]]
    box1 = [["Atkins Bros. Equipment Co., Inc.", None], ["UNIT PRICE", "BID ESTIMATE"],
            ["$ 12,000.00", "$ 12,000.00"], ["$ 1.00", "$ 2 50.00"]]
    box2 = [["GRod Construction, LLC", None], ["UNIT PRICE", "BID ESTIMATE"],
            ["$ 25,000.00", "$ 25,000.00"], ["$ 16.00", "$ 4,000.00"]]
    page = _P([_T(327, 420, [(132, 150)] + bands), _T(424, 517, [(132, 150)] + bands),
               _T(72, 321, bands)])
    st = stitch_side_tables(page, [box1, box2, items])
    check("split boxes stitched", st and [[txt(c) for c in r] for r in st[0][0]],
          [[E, E, E, E, E, "Atkins Bros. Equipment Co., Inc.", E, "GRod Construction, LLC", E],
           ["ITEM NO.", "DESCRIPTION", "UNIT", "PLAN QTY.", "BID QTY.", "UNIT PRICE",
            "BID ESTIMATE", "UNIT PRICE", "BID ESTIMATE"],
           ["1", "Mobilization and Demobilization", "LS", "1", "1", "$ 12,000.00",
            "$ 12,000.00", "$ 25,000.00", "$ 25,000.00"],
           ["9", "Trench Safety System", "LF", "242", "250", "$ 1.00", "$ 2 50.00", "$ 16.00",
            "$ 4,000.00"]])
    recs, _a = rows_from_grid([[txt(c) for c in r] for r in st[0][0]], "selftest", "boxes", {})
    check("stitched boxes read", totals(recs), sorted({
        ("Atkins Bros. Equipment Co., Inc.", "BASE BID"): 12250.0,
        ("GRod Construction, LLC", "BASE BID"): 29000.0}.items()))
    page = _P([_T(300, 420, [(132, 150)] + bands), _T(424, 517, [(132, 150)] + bands),
               _T(72, 321, bands)])                          # a box overlapping the items
    check("overlapping boxes are not stitched", stitch_side_tables(page, [box1, box2, items]),
          None)
    page = _P([_T(327, 420, [(132, 150), (150, 158), (158, 165), (165, 183)]),
               _T(424, 517, [(132, 150)] + bands), _T(72, 321, bands)])
    check("two rows of one box on one item row are not stitched",
          stitch_side_tables(page, [box1, box2, items]), None)

    #  e. an ESTIMATE caption over a pair whose own name cell is empty
    #     (Dallas County 2026-006-7091); a pair named in its own column keeps it
    g = [[E, E, E, E, "Vendor No. 1", E, "Vendor No. 2", E, "Vendor No. 8", "Vendor No. 9",
          "ENGINEER's ESTIMATE", E],
         [E, E, E, E, "Macias Specialty Contracting 2418 Cales Dr Arlington, TX 76013", E,
          "C Green Scaping LP 2401 Handley Edervilled Ft Worth, TX 76118", E,
          "GeoTex Engineering, LLC 14805 Trinity Blvd Fort Worth, Texas, 76155",
          "Dredge Heavy Construction 5676 N Bayou Black Drive Gibson, Louisiana, 70356", E, E],
         ["Bid Bond Received", E, E, E, "Yes", E, "Yes", E, "Non-Responsive", E, E, E]] + \
        [[E] * 12 for _ in range(6)] + \
        [["ITEM", "DESCRIPTION", "UNIT", "QUANTITY"] + ["UNIT PRICE", "EXTENSION"] * 4,
         ["100-7002", "PREPARING ROW", "STA", "46.50", "$132.50", "$6,161.25", "$624.00",
          "$29,016.00", "Non-Responsive", "Non-Responsive", "$11,527.68", "$536,037.12"]]
    recs, _a = rows_from_grid(g, "selftest", "dallas", {})
    check("estimate caption above an unnamed pair",
          sorted((r["bidder_raw"], r["is_engineer_estimate"]) for r in recs),
          [("C Green Scaping LP", False), ("ENGINEER's ESTIMATE", True),
           ("Macias Specialty Contracting", False)])
    g[1][10] = "Kimley-Horn and Associates"
    recs, _a = rows_from_grid(g, "selftest", "dallas2", {})
    check("a pair named in its own column keeps its name",
          sorted(r["bidder_raw"] for r in recs),
          ["C Green Scaping LP", "Kimley-Horn and Associates", "Macias Specialty Contracting"])

    #  f. a firm ending in ', Co.' is no Colorado city line, and a street
    #     address with no comma before its state is cut off
    for raw, want in (("Bernal Commercial Construction, Co.", "Bernal Commercial Construction, Co."),
                      ("Denver, CO 80202", ""),
                      ("CGC General Contractors, 3212 Friendly Lane Haltom City TX 76117 "
                       "PH: 682-730-6933", "CGC General Contractors"),
                      ("Excel 4 Construction, LLC 5733 Hart Street Fort Worth, Texas",
                       "Excel 4 Construction, LLC"),
                      ("Palmer Hall Construction Dallas, TX, 75204", "Palmer Hall Construction"),
                      ("Fain Group Fort Worth, TX, 76161", "Fain Group"),
                      ("Dallas, TX, 75204", ""),
                      ("CCGMG LLC Series B\nBalch Springs, TX, 75180", "CCGMG LLC Series B"),
                      ("Smith Group of Companies", "Smith Group of Companies")):
        check("strip_address(%r)" % raw, strip_address(raw), want)

    #  h. the coordinate reader: a centred description caption over a
    #     left-aligned column, a description printed around its price line,
    #     a title block over the names (Bedford Parkwood); a single caption
    #     line is no title block
    import parse_coords as pcm

    def W(t, x0, top, h=7.0):
        return {"text": t, "x0": float(x0), "x1": float(x0) + 5.0 * len(t), "top": float(top),
                "bottom": float(top) + h, "upright": True}
    words = [W("BID", 400, 10), W("TABULATION", 420, 10), W("REPORT", 475, 10),
             W("CLIENT:", 390, 22), W("CITY", 430, 22), W("OF", 455, 22), W("BEDFORD", 468, 22),
             W("BID", 40, 40), W("TIME:", 60, 40), W("GROD", 360, 40), W("CONSTRUCTION,", 382, 40),
             W("LLC", 452, 40), W("JR", 490, 40), W("WEST", 503, 40), W("TEXAS", 528, 40),
             W("BIDDERS", 640, 33),
             W("ITEM", 10, 60), W("DESCRIPTION", 100, 60), W("QUANTITY", 220, 60),
             W("UNIT", 270, 60), W("UNIT", 350, 60), W("COST", 375, 60), W("TOTAL", 420, 60),
             W("UNIT", 480, 60), W("COST", 505, 60), W("TOTAL", 550, 60),
             W("100", 12, 80), W("CONSTRUCTION", 40, 80), W("CONTINGENCY", 108, 80),
             W("1", 232, 80), W("LS", 272, 80), W("$100.00", 352, 80), W("$100.00", 422, 80),
             W("$90.00", 482, 80), W("$90.00", 552, 80),
             W("101", 12, 90), W("R.O.W.", 40, 90), W("PREPARATION", 72, 90), W("1", 232, 90),
             W("LS", 272, 90), W("$20.00", 352, 90), W("$20.00", 422, 90), W("$30.00", 482, 90),
             W("$30.00", 552, 90),
             W("8\"", 40, 96), W("4000", 52, 96), W("PSI", 75, 96), W("PAVEMENT", 92, 96),
             W("110", 12, 100), W("2", 232, 100), W("SY", 272, 100), W("$5.00", 352, 100),
             W("$10.00", 422, 100), W("$6.00", 482, 100), W("$12.00", 552, 100),
             W("MONOLITHIC", 40, 104), W("CURB", 95, 104),
             W("109", 12, 110), W("CEMENT", 40, 110), W("SLURRY", 75, 110), W("3", 232, 110),
             W("TON", 270, 110), W("$1.00", 352, 110), W("$3.00", 422, 110), W("$2.00", 482, 110),
             W("$6.00", 552, 110),
             W("PARKWOOD", 5, 120), W("DRIVE", 50, 120), W("SCHEDULE", 80, 120), W("B:", 125, 120),
             W("DRAINAGE", 140, 120), W("IMPROVEMENTS", 190, 120)]
    lines = pcm.group_lines(words)
    hdr = next(h for h in (pcm.find_header(l) for l in lines) if h)
    ranges = pcm.build_ranges(hdr, 700.0)
    pcm.refine_description_start(lines, hdr["top"], ranges)
    check("coords: names under a title block",
          pcm.extract_bidder_names(lines, hdr, ranges),
          ["GROD CONSTRUCTION, LLC", "JR WEST TEXAS"])
    banner = [W("TANK" if k == 9 else "STRETCH", 5 + 38 * k, 50) for k in range(10)]
    check("coords: the short tail of a banner run from the margin is no name",
          pcm.extract_bidder_names(pcm.group_lines(words + banner), hdr, ranges),
          ["GROD CONSTRUCTION, LLC", "JR WEST TEXAS"])
    one = pcm.group_lines(words[3:])                  # 'CLIENT: CITY OF BEDFORD' alone
    check("coords: a single caption line is no title block",
          pcm.extract_bidder_names(one, hdr, ranges),
          ["CLIENT: CITY OF GROD CONSTRUCTION, LLC", "BEDFORD JR WEST TEXAS"])
    # (the merged reader moves the item / description boundary with
    # refine_description_start; descriptions printed around their price line
    # are given to their item by attach_wrapped_lines --
    # test_coordinate_reader.py covers both)
    check("coords: item column ends where the words start",
          [pcm.spaced(l, ranges["item"]) for l in lines if 79 < l["top"] < 81]
          + [pcm.spaced(l, ranges["desc"]) for l in lines if 79 < l["top"] < 81],
          ["100", "CONSTRUCTION CONTINGENCY"])


class ParserRules(unittest.TestCase):
    """One test for each group of rules above."""

    def passes(self, group):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            good = group()
        self.assertTrue(good, "\n" + said.getvalue())

    def test_company_names(self):
        self.passes(_strip_address_selftest)

    def test_computed_columns(self):
        self.passes(_computed_column_selftest)

    def test_layouts(self):
        self.passes(_parse_rules_selftest)

    def test_round_3c(self):
        self.passes(_r3c_selftest)

    def test_scope(self):
        self.passes(_scope_rules_selftest)

    def test_packets(self):
        self.passes(_r3_packet_selftest)

    def test_item_classes(self):
        self.passes(_family_rules_selftest)

    def test_audit_fixes(self):
        self.passes(_audit_fixes_selftest)

    def test_round_5(self):
        self.passes(_diag_fixes_selftest)

    def test_round_6(self):
        self.passes(_ed_fixes_selftest)

    def test_units_and_codes(self):
        self.passes(_units_codes_selftest)

    def test_round_8(self):
        self.passes(_round8_selftest)

    def test_round_9(self):
        self.passes(_round9_selftest)

    def test_round_10(self):
        self.passes(_round10_selftest)

    def test_round_11(self):
        self.passes(_round11_selftest)

    def test_round_12(self):
        self.passes(_round12_selftest)

    def test_round_20(self):
        self.passes(_round20_selftest)


if __name__ == "__main__":
    unittest.main()
