"""The layout rules of the coordinate reader (shared/parse_coords.py), each on a small made-up page shaped like the tabulation that
needed it, with the look-alikes that it must leave alone."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import folders  # noqa: E402,F401  (puts web/, shared/ and data_intake/ on the import path)
from parse_coords import (  # noqa: E402
    AGG_RE, attach_wrapped_lines, build_ranges, caption_only, desc_and_qty, desc_words, extract_bidder_names,
    extract_words_robust, find_header, group_lines, ITEM_LABEL_RE, item_rows, join_touching_words, merge_split_rows,
    money_cells, name_words_by_block, number_from_line_above, number_from_line_below, numbered_banner,
    page_bidder_names, page_headers, refine_description_start, refine_reordered, repeats_price_captions,
    SECTION_BANNER_RE, spaced, stacked_header)


def _sw(text, x0, top, x1=None, h=8.0):
    """A synthetic word, the shape pdfplumber returns."""
    return {"text": text, "x0": float(x0), "x1": float(x1 if x1 is not None else x0 + 4.0 * len(text)),
            "top": float(top), "bottom": float(top) + h, "upright": True}


def layout_rules(check):
    """check(name, got, want) for every rule."""
    # 1. 'UNIT PRICE | AMOUNT' per bidder: every bare AMOUNT is a total
    h1 = find_header(group_lines([_sw(t, x, 60, h=4.4) for t, x in (
        ("ITEM", 19), ("NO.", 30), ("DESCRIPTION", 138), ("UNIT", 271), ("QTY", 297),
        ("UNIT", 327), ("PRICE", 338), ("AMOUNT", 375), ("UNIT", 419), ("PRICE", 429),
        ("AMOUNT", 466), ("UNIT", 510), ("PRICE", 520), ("AMOUNT", 557))])[0])
    check("bare AMOUNT after UNIT PRICE", (h1["price_x"], h1["total_x"], h1["unit_x"], h1["qty_x"]),
          ([327.0, 419.0, 510.0], [375.0, 466.0, 557.0], 271.0, 297.0))
    r1 = build_ranges(h1, 612.0)
    check("UNIT left of QTY: the quantity range follows the unit range",
          (r1["unit"], r1["qty"]), ((259.0, 285.0), (285.0, 315.0)))

    # 2. a header over three lines (Timarron Creek): band completes the anchors,
    #    '(with unit price in words)' under DESCRIPTION is no price caption
    tim = [_sw(t, x, 136.7, x1, h=11.0) for t, x, x1 in (
        ("BID", 81, 96), ("DESCRIPTION", 204, 264), ("UNIT", 462, 485), ("TOTAL", 530, 559),
        ("UNIT", 604, 626), ("TOTAL", 671, 700))]
    tim += [_sw(t, x, 143.3, x1, h=11.0) for t, x, x1 in (("UNIT", 368, 391), ("QTY", 409, 428))]
    tim += [_sw(t, x, 150.5, x1, h=11.0) for t, x, x1 in (
        ("NO.", 81, 98), ("(with", 178, 201), ("unit", 203, 221), ("price", 224, 246),
        ("in", 249, 257), ("words)", 259, 290), ("PRICE", 461, 486), ("PRICE", 531, 557),
        ("PRICE", 602, 628), ("PRICE", 672, 698))]
    tim += [_sw("1.01", 80, 178.1, 100, h=11.0), _sw("Mobilization", 110, 178.1, 166, h=11.0),
            _sw("LS", 375, 178.1, 384, h=11.0), _sw("1", 416, 178.1, 421, h=11.0),
            _sw("35,000.00", 458, 178.1, 503, h=11.0), _sw("35,000.00", 529, 178.1, 574, h=11.0)]
    lines = group_lines(tim)
    hs = page_headers(lines)
    hd = hs[0][1] if hs else {}
    check("three-line header", (len(hs), hd.get("price_x"), hd.get("total_x"), hd.get("qty_x"),
                                hd.get("unit_x"), hd.get("desc_x"), len(hd.get("band", []))),
          (1, [461.0, 602.0], [530.0, 671.0], 409.0, 368.0, 178.0, 3))
    r2 = build_ranges(hd, 792.0)
    l1 = [l for l in lines if abs(l["top"] - 178.1) < 1][0]
    check("three-line header: unit and quantity read",
          (spaced(l1, r2["unit"]), desc_and_qty(l1, r2)[1]), ("LS", "1"))
    # a wide caption over two columns of the next line is no plain band
    wide = group_lines([_sw("TOTAL", 300, 50, 400, h=6.0), _sw("DESCRIPTION", 100, 56, 150, h=6.0),
                        _sw("UNIT", 300, 56, 320, h=6.0), _sw("PRICE", 322, 56, 340, h=6.0),
                        _sw("AMOUNT", 360, 56, 390, h=6.0)])
    check("caption over two columns: no band", stacked_header(wide, 1), None)

    # 3. no single-line header at all (Frisco 2103-057), with a spec-code
    #    column ('Items') between the item number and the description
    fr = [_sw(t, x, 60.9, x1, h=4.8) for t, x, x1 in (
        ("#", 40, 42), ("Items", 61, 72), ("Item", 82, 91), ("Unit", 264, 270))]
    fr += [_sw(t, x, 63.8, x1, h=4.8) for t, x, x1 in (
        ("Quantity", 242, 255), ("of", 264, 266), ("Unit", 300, 306), ("Total", 341, 349),
        ("Unit", 391, 397), ("Total", 422, 429))]
    fr += [_sw(t, x, 68.4, x1, h=4.8) for t, x, x1 in (
        ("Description", 82, 105), ("Required", 242, 255), ("Measure", 264, 276), ("Price", 299, 306),
        ("Cost", 341, 347), ("Price", 390, 397), ("Cost", 421, 427))]
    hs = page_headers(group_lines(fr))
    hd = hs[0][1] if hs else {}
    check("header band with no single-line header",
          (len(hs), hd.get("item_x"), hd.get("item_hi_x"), hd.get("desc_x"), hd.get("qty_x"),
           hd.get("unit_x"), hd.get("price_x"), hd.get("total_x")),
          (1, 40.0, 61.0, 82.0, 242.0, 264.0, [299.0, 390.0], [341.0, 421.0]))
    r3 = build_ranges(hd, 792.0)
    check("spec column: the item range stops before it", r3["item"], (0.0, 49.0))
    b0 = r3["blocks"][0]
    lp = group_lines([_sw("$", 300, 173.6, 302.7, h=4.8), _sw("1.80", 328.7, 173.6, 337.1, h=4.8),
                      _sw("$", 342.1, 173.6, 344.6, h=4.8),
                      _sw("37,827.00", 365.9, 173.6, 385.1, h=4.8)])[0]
    check("a short unit price inside the total's margin is the price", money_cells(lp, b0),
          ("$1.80", "$37,827.00"))
    lt = group_lines([_sw("$", 331, 10, 334), _sw("12.00", 346, 10, 368)])[0]
    check("a total's '$' left of the caption stays the total's", money_cells(lt, b0), ("", "$12.00"))
    l2 = group_lines([_sw("$1,300.00", 290.0, 20, 318.0, h=4.8), _sw("$1,300.00", 312.0, 20, 338.0, h=4.8)])[0]
    check("two amounts in the price cell, none in the total: the second is the total",
          money_cells(l2, b0), ("$1,300.00", "$1,300.00"))
    la = group_lines([_sw("$5.00", 300.0, 20, 318.0, h=4.8), _sw("40.00", 330.0, 20, 340.5, h=4.8)])[0]
    check("a total ending left of its caption with nothing after it stays the total",
          money_cells(la, b0), ("$5.00", "40.00"))

    # 4. a DESCRIPTION caption centred over a wide column (North Park)
    rows = [_sw("DESCRIPTION", 138, 60, 163)]
    for k, (n, t) in enumerate((("0", "Mobilization"), ("1", "Provide"), ("2", "Implement"),
                                ("3", "Remove"))):
        rows += [_sw(n, 27, 66 + 6 * k, 29), _sw(t, 38.4, 66 + 6 * k)]
    rr = {"item": (0.0, 126.0), "desc": (126.0, 285.0)}
    refine_description_start(group_lines(rows), 60.0, rr)
    check("centred DESCRIPTION caption: descriptions start at the text", (rr["item"], rr["desc"]),
          ((0.0, 32.4), (32.4, 285.0)))
    codes = [_sw("DESCRIPTION", 120, 60)]
    for k, ws in enumerate((("101", "Mobilization"), ("102", "Excavation"), ("103", "SP", "Paving"),
                            ("104", "Grading"))):
        codes += [_sw(ws[0], 20, 66 + 6 * k)]
        codes += [_sw(t, 40 if len(ws) == 3 and j == 0 else 60, 66 + 6 * k)
                  for j, t in enumerate(ws[1:])]
    rc = {"item": (0.0, 108.0), "desc": (108.0, 285.0)}
    check("codes of varying width beside the item number: no move",
          (refine_description_start(group_lines(codes), 60.0, rc), rc["item"]), (False, (0.0, 108.0)))
    secs = [_sw("Description", 148, 60)]
    for k, ws in enumerate((("100", "Miscellaneous", "Items"), ("101", "General", "Site"),
                            ("102", "Mobilization"), ("103", "Tree", "Protection"),
                            ("200", "Demolition", "Items"), ("201", "Demolish", "and"))):
        xs = (21, 35, 87) if ws[0].endswith("00") else (30, 54, 87)
        secs += [_sw(t, xs[j], 66 + 6 * k) for j, t in enumerate(ws)]
    rs = {"item": (0.0, 136.8), "desc": (136.8, 280.0)}
    check("section lines starting left of the column do not stop the move",
          (refine_description_start(group_lines(secs), 60.0, rs), rs["item"]), (True, (0.0, 48.0)))

    # 5. a description running into the quantity column's margin
    rq = {"desc": (92.0, 192.6), "qty": (192.6, 224.9)}
    lq = group_lines([_sw("complete", 180, 428, 194.7, h=3.65), _sw("in", 195.7, 428, 198.5, h=3.65),
                      _sw("1", 212.3, 428, 214.3, h=3.65)])[0]
    check("description overflow into the quantity margin", desc_and_qty(lq, rq), ("complete in", "1"))
    lq2 = group_lines([_sw("complete", 180, 428, 194.7, h=3.65),
                       _sw("12", 195.7, 428, 199.5, h=3.65)])[0]
    check("a number in the quantity margin stays the quantity", desc_and_qty(lq2, rq), ("complete", "12"))
    lq3 = group_lines([_sw("furnished", 170, 428, 186.7, h=3.65), _sw("and", 187.5, 428, 192.5, h=3.65),
                       _sw("in1", 193.6, 428, 199.5, h=3.65)])[0]
    check("a word run into the quantity's digits stays where it was", desc_and_qty(lq3, rq),
          ("furnished and", "in1"))

    # 6. names centred over their two columns; a title ending over the first
    blocks = [{"lo": 449.0, "hi": 591.0}, {"lo": 591.0, "hi": 792.0}]
    nl = group_lines([_sw(t, x, 69.6, x1, h=11.0) for t, x, x1 in (
        ("ERS", 475, 492), ("of", 494, 504), ("MS,", 506, 524), ("Inc.", 526, 543),
        ("DAVID-TEHOUNGUE,", 583, 679), ("Ltd.", 682, 699), ("Co.", 702, 716))])[0]
    check("a name is judged by its whole run of words",
          [" ".join(w["text"] for w in ws) for ws in name_words_by_block(nl, blocks)],
          ["ERS of MS, Inc.", "DAVID-TEHOUNGUE, Ltd. Co."])
    tl = group_lines([_sw(t, x, 44.9, x1, h=11.0) for t, x, x1 in (
        ("TIMARRON", 277, 314), ("CREEK", 316, 336), ("AND", 338, 353), ("BB-8", 355, 370),
        ("TRIBUTARY", 372, 408), ("EROSION", 410, 440), ("PROTECTION", 442, 484),
        ("PROJECT", 486, 515))])[0]
    check("a title ending over the first block names nobody",
          name_words_by_block(tl, blocks), [[], []])
    check("caption-only and agenda-stamp fragments",
          [caption_only("Bid Amount"), caption_only("UNIT PRICE (NUMBER ONLY)"),
           caption_only("Iron T Construction, Inc."), bool(ITEM_LABEL_RE.match("Item 12.")),
           bool(ITEM_LABEL_RE.match("Item 12. Ed Bell Construction"))],
          [True, True, False, True, False])

    # 7. a row drawn at two heights (item number 2 pt off its prices)
    rk = {"item": (0.0, 92.0), "desc": (92.0, 192.6), "qty": (192.6, 224.9), "unit": (224.9, 253.0),
          "blocks": [{"lo": 253.0, "hi": 407.5, "price": (253.0, 324.6), "total": (324.6, 407.5),
                      "tx": 336.6}]}
    kl = group_lines([_sw("Erosion", 98, 159.8, 110, h=3.65), _sw("$", 258, 159.8, 262, h=3.65),
                      _sw("13,167.09", 296, 159.8, 323, h=3.65),
                      _sw("13,167.09", 380, 159.8, 407, h=3.65),
                      _sw("102", 82, 161.8, 88, h=3.65), _sw("1", 212, 161.8, 214, h=3.65),
                      _sw("LS", 239, 161.8, 243, h=3.65),
                      _sw("specifications,", 98, 164.1, 121, h=3.65)])
    mk = merge_split_rows(kl, rk, [], None)
    check("an item number drawn off its priced line is merged into it",
          (len(kl), len(mk), spaced(mk[0], rk["item"]), desc_and_qty(mk[0], rk)[1],
           spaced(mk[0], rk["unit"])),
          (3, 2, "102", "1", "LS"))

    # 8. wrapped description lines: centred cells, top-aligned cells, after a
    #    total line, a centred title, a group caption
    def grp(desc):
        return [{"description": desc}, {"description": desc}]

    def ln(top):
        return {"top": float(top), "words": [_sw("x", 0, top, h=11.0)]}

    a, b, c = grp("Remove 13\"-24\" Tree"), grp(""), grp("Seed")
    ev = [("row", ln(238.2), a, 110.0), ("wrap", ln(250.4), "Gravel Fill for Engineered", 110.0),
          ("row", ln(257.6), b, None), ("wrap", ln(264.9), "Pyramattress", 110.0),
          ("row", ln(277.1), c, 110.0)]
    attach_wrapped_lines(ev, [ln(250.4)])
    check("centred cells: the line above an item is its first line",
          [a[1]["description"], b[0]["description"], c[0]["description"]],
          ['Remove 13"-24" Tree', "Gravel Fill for Engineered Pyramattress", "Seed"])
    a, b = grp("Furnish and install"), grp("Grading")
    attach_wrapped_lines([("row", ln(100), a, 40.0), ("wrap", ln(108), "pipe complete", 40.0),
                          ("row", ln(120), b, 40.0)], [ln(100)])
    check("top-aligned cells: a wrapped line stays with the item above",
          [a[0]["description"], b[0]["description"]], ["Furnish and install pipe complete", "Grading"])
    a, b = grp("Furnish"), grp("Grading")
    attach_wrapped_lines([("row", ln(100), a, 40.0), ("wrap", ln(106), "and install", 40.0),
                          ("row", ln(112), b, 40.0)], [ln(100)])
    check("no gap stands out: the item above, as before",
          [a[0]["description"], b[0]["description"]], ["Furnish and install", "Grading"])
    b = grp("Item 20")
    attach_wrapped_lines([("stop", ln(628)),
                          ("wrap", ln(639.4), "Turf Option A: Install Turf in Lieu of", 38.0),
                          ("row", ln(645.3), b, 38.0)], [ln(628)])
    check("after a total line: the item below", b[0]["description"],
          "Turf Option A: Install Turf in Lieu of Item 20")
    b, c = grp("Remove Existing Flood Light"), grp("Mobilization")
    attach_wrapped_lines([("stop", ln(530)), ("wrap", ln(536), "2. Field Lighting Upgrades", 196.0),
                          ("row", ln(542), b, 38.0)], [ln(530)])
    attach_wrapped_lines([("stop", ln(150)), ("wrap", ln(165), "Bid Schedule 1.00:", 110.0),
                          ("row", ln(178), c, 110.0)], [ln(150)])
    check("a centred title or a group caption is nobody's description",
          [b[0]["description"], c[0]["description"]], ["Remove Existing Flood Light", "Mobilization"])

    # 9. rotated text shattered into letters; a page that continues no table
    pieces = [_sw(t, x0, 147.1, x1, h=3.65) for t, x0, x1 in (
        ("C", 98.1, 101.8), ("o", 101.8, 103.8), ("n", 103.8, 106.0), ("d", 106.0, 108.3),
        ("it", 108.3, 110.5), ("ion", 110.5, 115.2), ("S", 116.2, 118.6), ("urvey,", 118.6, 129.4),
        ("1", 212.3, 214.3))]
    check("rotated pieces edge to edge are one word",
          [w["text"] for w in join_touching_words(pieces)], ["Condition", "Survey,", "1"])
    check("a continuation page needs an item number or a quantity",
          [item_rows([{"item_no": "", "quantity_raw": "", "unit_raw": "", "unit_price_raw": "$445,510.00"}]),
           item_rows([{"item_no": "Bernal", "quantity_raw": "$445,510.00", "unit_raw": "",
                       "unit_price_raw": "Sheet"}]),
           item_rows([{"item_no": "plumbing", "quantity_raw": "2022", "unit_raw": "Cost",
                       "unit_price_raw": "forthe"}]),
           item_rows([{"item_no": "#1-1", "quantity_raw": "", "unit_raw": "", "unit_price_raw": "$50,000.00"}]),
           item_rows([{"item_no": "", "quantity_raw": "1,250", "unit_raw": "", "unit_price_raw": "35,000.00$"}]),
           item_rows([{"item_no": "", "quantity_raw": "", "unit_raw": "$ Per SY",
                        "unit_price_raw": "$68.00"}])],
          [False, False, False, True, True, True])
    check("'Sub Total' is a total line", bool(AGG_RE.search("Sub Total")), True)

    # 10. names judged by runs that come out over 60 characters: kept when
    #     short without spaces and the word-by-word set passes; the
    #     word-by-word set when they are long even so (a signature line)
    nb = {"desc": (50.0, 280.0), "blocks": [{"lo": 319.0, "hi": 424.0}, {"lo": 424.0, "hi": 525.0}]}
    vl = group_lines([_sw(t, x0, top, x1) for t, x0, x1, top in (
        ("Vulcan", 316, 339, 60), ("Construction", 341, 383, 60), ("Materials", 385, 417, 60),
        ("Green", 424, 445, 60), ("Dream", 447, 469, 60), ("International", 471, 515, 60),
        ("LLC", 325, 336, 66), ("dba", 338, 350, 66), ("Vulcan", 352, 375, 66),
        ("Materials", 377, 408, 66), ("LLC", 464, 475, 66), ("Company", 351, 382, 72))])
    check("a long name judged by runs is kept",
          (extract_bidder_names(vl, {"top": 100.0}, nb, by_phrase=False)[0],
           page_bidder_names(vl, {"top": 100.0}, nb)),
          ("Construction Materials LLC dba Vulcan Materials Company",
           ["Vulcan Construction Materials LLC dba Vulcan Materials Company",
            "Green Dream International LLC"]))
    sb = {"desc": (50.0, 280.0), "blocks": [{"lo": 319.0, "hi": 424.0}, {"lo": 424.0, "hi": 560.0},
                                           {"lo": 560.0, "hi": 700.0}]}
    sl = group_lines([_sw(t, x0, top, x1) for t, x0, x1, top in (
        ("CHECKED", 500, 530, 54), ("BY:", 532, 542, 54), ("_" * 50, 544, 690, 54),
        ("Acme", 330, 350, 66), ("Paving", 352, 380, 66), ("Beta", 440, 460, 66),
        ("Builders", 462, 500, 66), ("Texas", 580, 600, 66), ("Standard", 602, 640, 66),
        ("Construction", 642, 690, 66))])
    check("names judged by runs too long even without spaces: word by word",
          page_bidder_names(sl, {"top": 100.0}, sb), ["Acme Paving", "Beta Builders",
                                                       "Texas Standard Construction"])

    # 11. a continuation page that reprints the price captions per bidder
    cb = {"blocks": [{"lo": 300.0, "hi": 450.0}, {"lo": 450.0, "hi": 600.0}]}
    cap = group_lines([_sw(t, x, 50) for t, x in (("Qty", 290), ("Unit", 312), ("Price", 332),
                                                    ("Extended", 380), ("Price", 420), ("Qty", 440),
                                                    ("Unit", 462), ("Price", 482), ("Extended", 530))])
    one = group_lines([_sw(t, x, 50) for t, x in (("Unit", 312), ("Price", 332), ("Total", 380))])
    check("price captions reprinted over every block continue the table",
          [repeats_price_captions(cap, cb), repeats_price_captions(one, cb)], [True, False])
    check("a quantity glued to its unit is an item row",
          [item_rows([{"item_no": "", "quantity_raw": "9ACRE", "unit_raw": "",
                       "unit_price_raw": "$50.00"}]),
           item_rows([{"item_no": "", "quantity_raw": "9ACRE", "unit_raw": "",
                       "unit_price_raw": "Hours"}]),
           item_rows([{"item_no": "", "quantity_raw": "", "unit_raw": "150Cubic Yard",
                       "unit_price_raw": "$30.00"}])], [True, False, True])

    # 12. the item number on the line above its prices
    above = ({"top": 300.0}, "9", "CEMENT TREATED (NEW BASE WITH LIQUID")
    check("item number and description from the line above",
          [number_from_line_above(above, {"top": 308.0}, "", "", True, 6.0, 26),
           number_from_line_above(above, {"top": 308.0}, "", "", False, 6.0, 26),
           number_from_line_above(above, {"top": 330.0}, "", "", True, 6.0, 26),
           number_from_line_above(above, {"top": 308.0}, "10", "", True, 6.0, 26),
           number_from_line_above(None, {"top": 308.0}, "", "", True, 6.0, 26),
           number_from_line_above(above, {"top": 308.0}, "", "", True, 6.0, 0)],
          [("9", "CEMENT TREATED (NEW BASE WITH LIQUID"), ("", ""), ("", ""), ("10", ""),
           ("", ""), ("", "")])

    # 13. (round 10) a section banner of any case, standing alone on its line
    check("section banners of any case",
          [bool(SECTION_BANNER_RE.match(t)) for t in (
              "Alternates", "Alternate 1", "Base Bid", "Add Alternate #2", "ALTERNATE NO. 3: LANDSCAPING",
              "Alternate pavement repair at five locations", "Base Bid Total", "1.38 Building",
              "Alternative Energy Services")],
          [True, True, True, True, True, False, False, False, False])

    # 14. (round 10) the item number on the line BELOW its prices (Celina Public Works Renovation 1.38)
    hb = {"price_x": [300.0], "total_x": [360.0], "unit_x": 200.0, "qty_x": 170.0, "desc_x": 40.0,
          "item_x": 6.0}
    rb = build_ranges(hb, 612.0)
    lb = group_lines([_sw("1.37", 6, 100), _sw("Truss", 40, 100), _sw("Building", 64, 100),
                      _sw("1", 172, 100), _sw("LS", 202, 100), _sw("$161,353.21", 300, 100),
                      _sw("$161,353.21", 360, 100),
                      _sw("Reinforced", 40, 110), _sw("Slab", 82, 110),
                      _sw("1", 172, 116), _sw("LS", 202, 116), _sw("$125,000.00", 300, 116),
                      _sw("$125,000.00", 360, 116),
                      _sw("1.38", 6, 122), _sw("Building", 40, 122),
                      _sw("1.39", 6, 132), _sw("Bin", 40, 132), _sw("Blocks", 56, 132),
                      _sw("1", 172, 132), _sw("LS", 202, 132), _sw("$54,928.75", 300, 132),
                      _sw("$54,928.75", 360, 132)])
    ib = [i for i, l in enumerate(lb) if abs(l["top"] - 116) < 1][0]
    check("item number from the line below its prices",
          [number_from_line_below(lb, ib, rb, True, 8.0, 3),
           number_from_line_below(lb, ib, rb, True, 8.0, 0),
           number_from_line_below(lb, ib, rb, False, 8.0, 3)],
          [("1.38", "Building"), None, None])
    # ... never when the line after the number is a priced line wanting it (number_from_line_above)
    lb2 = group_lines([_sw("1", 172, 116), _sw("LS", 202, 116), _sw("$9.00", 300, 116),
                       _sw("$9.00", 360, 116), _sw("7", 6, 122), _sw("Fence", 40, 122),
                       _sw("10", 172, 128), _sw("LF", 202, 128), _sw("$5.00", 300, 128),
                       _sw("$50.00", 360, 128)])
    check("a number line the next priced line wants stays with it",
          number_from_line_below(lb2, 0, rb, True, 8.0, 3), None)

    # 15. (round 10) the description column right of the quantity and unit columns (Celina Ownsby
    #     Parkway): 'Pkg Line Type | Qty | UoM | Description | Note to Bidder | Unit Price | Extended Price'
    ho = find_header(group_lines([_sw(t, x, 76, x1) for t, x, x1 in (
        ("Pkg", 41, 53), ("Line", 55, 69), ("Type", 71, 87), ("Qty", 112, 124), ("UoM", 156, 172),
        ("Description", 242, 280), ("Note", 409, 426), ("to", 428, 435), ("Bidder", 437, 459),
        ("Unit", 546, 560), ("Price", 562, 580), ("Extended", 603, 633), ("Price", 636, 654))])[0])
    ro = build_ranges(ho, 700.0)
    lo = group_lines([_sw(t, x, 117, x1) for t, x, x1 in (
        ("1", 16, 20), ("Con1", 56, 72), ("18", 113, 121), ("MO", 158, 170),
        ("BARRICADES,", 205, 248), ("SIGNS", 250, 271), ("REFER", 345, 366), ("TO", 368, 377),
        ("CITY", 379, 393), ("$10,250.00", 546, 590), ("$184,500.00", 603, 650))])
    refine_reordered(lo, 76.0, ro)
    check("description right of quantity and unit",
          (ro.get("reordered"), spaced(lo[0], ro["item"]), desc_and_qty(lo[0], ro),
           spaced(lo[0], ro["unit"]), [w["text"] for w in desc_words(lo[0], ro)]),
          (True, "1", ("BARRICADES, SIGNS", "18"), "MO", ["BARRICADES,", "SIGNS"]))
    check("the usual order keeps the usual ranges",
          build_ranges(hb, 612.0).get("reordered"), None)

    # 16a. (round 11) a numbered group heading that is a section banner
    check("numbered group headings", [numbered_banner(*a) for a in (
        ("11", "ALTERNATES", "", ""), ("9", "Alternates", "", ""), ("1", "MOBILIZATION", "", ""),
        ("11", "ALTERNATES", "1", "LS"), ("#11-1", "ALTERNATES", "", ""), ("2", "Alternate 1: Bowser Road", "", ""),
        ("12", "Alternate items are priced on sheet 3", "", ""))],
          ["ALTERNATES", "ALTERNATES", None, None, None, "ALTERNATE 1: BOWSER ROAD", None])

    # 16. (round 11) 'U/M' and a bare 'MEASURE' name the unit column; 'UNIT OF MEASURE' still at its UNIT
    def hdr(words):
        return find_header(group_lines([_sw(t, x, 60, x1) for t, x, x1 in words])[0])
    hu = hdr((("ITEM", 10, 30), ("DESCRIPTION", 60, 120), ("U/M", 300, 315), ("QTY", 330, 345),
              ("UNIT", 370, 385), ("PRICE", 387, 410), ("TOTAL", 420, 445), ("PRICE", 447, 470)))
    hm = hdr((("Item", 10, 30), ("Description", 60, 120), ("Quantity", 300, 330), ("Measure", 340, 370),
              ("Unit", 390, 405), ("Cost", 407, 425), ("Total", 450, 470)))
    hn = hdr((("Item", 10, 30), ("Description", 60, 120), ("Quantity", 300, 330), ("Unit", 335, 350),
              ("of", 352, 360), ("Measure", 362, 392), ("Unit", 400, 415), ("Cost", 417, 435),
              ("Total", 450, 470)))
    hx = hdr((("Item", 10, 30), ("Description", 60, 120), ("Quantity", 300, 330),
              ("Unit", 390, 405), ("Cost", 407, 425), ("Total", 450, 470)))
    check("U/M and MEASURE are unit captions",
          [hu["unit_x"], hm["unit_x"], hn["unit_x"], hx["unit_x"]], [300.0, 340.0, 335.0, None])

    # 17. (round 11) a turned page: the few UPRIGHT words (an agenda packet's page stamp) are no part of
    #     its table; a page whose upright words are many keeps them all
    class _Page(object):
        def __init__(self, ws):
            self.ws, self.width, self.height = ws, 792.0, 1224.0

        def extract_words(self, **kw):
            return [dict(w) for w in self.ws]
    turned = [dict(_sw("x%d" % k, 40 + 12 * (k % 10), 30 + 20 * (k // 10), 50 + 12 * (k % 10)), upright=False)
              for k in range(60)]
    stamp = [dict(_sw(t, x, 1209, x + 20), upright=True) for t, x in (("Packet", 713), ("Pg.", 748), ("415", 766))]
    got = [w["text"] for w in extract_words_robust(_Page(turned + stamp))]
    check("upright stamp words on a turned page are dropped",
          (len(got), any(t in got for t in ("tekcaP", ".gP", "514", "Packet", "415"))), (60, False))
    many = [dict(_sw("u%d" % k, 40 + 12 * k, 600, 50 + 12 * k), upright=True) for k in range(20)]
    got2 = extract_words_robust(_Page(turned + many))
    check("a turned page with many upright words keeps them", len(got2), 80)


class LayoutRules(unittest.TestCase):
    def test_layout_rules(self):
        def check(name, got, want):
            with self.subTest(name):
                self.assertEqual(got, want)
        layout_rules(check)


if __name__ == "__main__":
    unittest.main()
