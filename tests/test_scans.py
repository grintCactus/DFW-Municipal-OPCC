"""Scanned tabulations: which pages are read by OCR and how they are laid out (data_intake/ocr_scans.py, shared/ocr_engines.py), and
what is taken over from such a reading (data_intake/parse_ocr_sidecars.py). Made-up pages; nothing under data/ is read or written."""
import os
import sys
import unittest

import fitz

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import folders  # noqa: E402,F401  (puts web/, shared/ and data_intake/ on the import path)
from ocr_engines import rows_to_layout, RULE_LINE  # noqa: E402
from ocr_scans import find_rules, _glyph_paths, pages_to_ocr, _sidecar_text, table_pages  # noqa: E402
from parse_ocr_sidecars import (  # noqa: E402
    deoh, finalize_like_main, invoice_page, parse_text, _reconcile_descriptions, RowParse, scan, seg_values, _units,
    valid_name, yield_detail, yield_score)


def pages_and_sidecars(check):
    """Which pages are read, the triage of price tables, table rules and the layout of a sidecar."""
    # which pages: an image page, an overprinted page, a text page, a
    # scanned page under its scanner's text layer (kept)
    survey = [{"page": 1, "chars": 3, "img_cover": 0.95, "overprint": 0.0},
              {"page": 2, "chars": 900, "img_cover": 0.0, "overprint": 0.4},
              {"page": 3, "chars": 900, "img_cover": 0.0, "overprint": 0.0},
              {"page": 4, "chars": 1200, "img_cover": 0.98, "overprint": 0.0},
              {"page": 5, "chars": 0, "img_cover": 0.1, "overprint": 0.0},
              {"page": 6, "chars": 69, "img_cover": 0.01, "overprint": 0.0, "glyphs": 1346},
              {"page": 7, "chars": 20, "img_cover": 0.0, "overprint": 0.0, "glyphs": 168},
              {"page": 8, "chars": 900, "img_cover": 0.0, "overprint": 0.0, "glyphs": 5000}]
    check("pages_to_ocr", pages_to_ocr(survey) == {1: "image", 2: "overprinted text layer",
                                                   6: "vector glyphs"},
          repr(pages_to_ocr(survey)))
    # outlined words (filled curves) are counted; straight table rules and
    # stroked curves are not
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    for k in range(40):
        x, y = 40 + (k % 10) * 50, 60 + (k // 10) * 30
        sh = pg.new_shape()
        sh.draw_bezier((x, y), (x + 5, y - 8), (x + 10, y - 8), (x + 12, y))
        sh.finish(fill=(0, 0, 0), color=None, closePath=True)
        sh.commit()
    for y in (300, 320, 340):
        pg.draw_line((40, y), (560, y), width=1.0)
    pg.draw_bezier((40, 500), (100, 450), (200, 550), (300, 500), color=(0, 0, 0))
    check("glyph paths", _glyph_paths(pg) == 40, repr(_glyph_paths(pg)))
    doc.close()
    # triage: a tabulation page, its continuation, an invoice, a letter
    tab = "BID TABULATION\n1 Sod 100 SY 5.00 500.00 6.00 600.00 7.00 700.00\n" \
          "2 Seed 10 SY 1.00 10.00 2.00 20.00 3.00 30.00"
    cont = "3 Mulch 10 SY 3.00 30.00 4.00 40.00 5.00 50.00\n4 Rock 2 CY 9.00 18.00 8.00 16.00"
    inv = "INVOICE  Bill To: City\n1 Saw 200 LF 1.44 288.00\n2 Cut 2 EA 5.00 10.00\n" \
          "Amount Due 298.00 1.00 2.00 3.00 4.00"
    letter = "Dear Council, the low bid of $1,234.56 is recommended."
    got = table_pages({3: tab, 4: cont, 6: inv, 7: letter, 9: cont})
    check("table_pages", got == {3, 4}, repr(got))
    # rules on a rendered page; rows_to_layout writes them between rows
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    for y in (100, 160, 220):
        pg.draw_line((50, y), (560, y), width=1.2)
    pg.insert_text((60, 130), "1 Excavation   100 CY   10.00   1,000.00", fontsize=10)
    pg.insert_text((60, 145), "  unsuitable material", fontsize=10)
    pg.insert_text((60, 190), "2 Sod          300 SY    2.00     600.00", fontsize=10)
    ys = find_rules(pg, 150)
    check("find_rules", len(ys) == 3 and all(abs(a - b * 150 / 72) < 4 for a, b in
                                              zip(ys, (100, 160, 220))), repr(ys))
    words = [(w[4], w[0] * 150 / 72, w[1] * 150 / 72) for w in pg.get_text("words")]
    lay = rows_to_layout(words, 5.0 * 150 / 72, 12.0 * 150 / 300, rules=ys).splitlines()
    check("rules between rows", [ln == RULE_LINE for ln in lay] == [False, False, True, False, True],
          repr(lay))
    doc.close()
    # a table scanned sideways: its rules are vertical as the page stands,
    # horizontal once the page is turned
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    for x in (100, 160, 220):
        pg.draw_line((x, 50), (x, 740), width=1.2)
    check("sideways rules found only when turned",
          find_rules(pg, 100) == [] and len(find_rules(pg, 100, rot=90)) == 3
          and len(find_rules(pg, 100, rot=270)) == 3,
          repr((find_rules(pg, 100), find_rules(pg, 100, rot=90))))
    doc.close()
    # a sidecar of a file read in part marks every page's source
    sc = _sidecar_text("x/y.pdf", 300, "Tesseract", 3, {2: "OCR TWO"}, {1: "ONE", 3: "THREE"},
                       {2: "image"})
    check("partial sidecar", "### PAGE 1 (text layer)\nONE" in sc and "### PAGE 2 (OCR)\nOCR TWO" in sc
          and "### OCR pages: 2 (image)" in sc, sc)
    whole = _sidecar_text("x/y.pdf", 300, "Tesseract", 2, {1: "A", 2: "B"}, {}, None)
    check("whole-file sidecar unchanged", "### PAGE 1\nA" in whole and "PAGE 1 (OCR)" not in whole,
          whole)


def _sidecar(*pages, engine="Windows.Media.Ocr (en-US)", src="test/x.pdf"):
    head = ("### MACHINE-READ (OCR) -- not a text layer from the PDF.\n"
            "### Source: %s\n### Engine: %s, page rendered at 300 dpi.\n"
            "### Digits here are NOT reliable enough to bid from directly.\n"
            "### Verify any unit price against the PDF by eye before use.\n\n" % (src, engine))
    return head + "\n\n".join("### PAGE %d\n%s" % (i + 1, p) for i, p in enumerate(pages))


def rows_of_a_sidecar(check):
    """The misreadings of OCR, the columns, the names, the units and the wrapped descriptions."""
    # -- the confusions, one cell at a time
    def readings_of(t):
        """Each unit's alternative readings: [[cell values, ...], ...]."""
        units = _units(scan(deoh(t)))
        return [[[sorted(c.vals) for c in alt] for alt in u] for u in units]
    cases = [
        ("$41 ,500.oo", [[[[41500.0]]]]),          # oo, space before the comma
        ("s 43,500.00", [[[[43500.0]]]]),          # s for $
        ("$1 ,650.oo", [[[[1650.0]]]]),            # both
        ("S14.40", [[[[14.4]]]]),                  # S for $
        ("$11,ooo.oo", [[[[11000.0]]]]),
        ("so.oo", [[[[0.0]]]]),                    # $0.00
        ("1*000.00", [[[[1000.0]]]]),              # * for ,
        ("201 t600.oo", [[[[201600.0]]]]),         # ' t' for ,
        ("5, 170.00", [[[[5170.0]]]]),             # space after the comma
        ("11 .40", [[[[11.4]]]]),                  # space before the point
        # ',' read as '.': one number -- or two glued cells; both offered
        ("148.050.00", [[[[148050.0]], [[148.05], [0.0]]]]),
        # ',' read as '1': both values offered, the arithmetic picks
        ("11200.00", [[[[1200.0, 11200.0]]]]),
        # two cells glued: '$2.00' + '1,750.00' (no one-number reading parses)
        ("$2.001,750.oo", [[[[2.0], [1750.0]]]]),
        # two columns a space apart stay two cells
        ("12.00 17,100.00", [[[[12.0]]], [[[17100.0]]]]),
    ]
    for t, want in cases:
        got = readings_of(t)
        check("confusion %r" % t, got == want, "got %r" % got)
    j = readings_of("$130.00 1 18,430.00")         # lost leading digit group
    check("leading group join", j[-1] == [[[18430.0, 118430.0]]], "got %r" % j)
    check("handwritten garbage stays unread",
          seg_values("coo o") is None and seg_values("3Oo") is None
          and not readings_of("coo o      3Oo"))

    # -- a Rowlett-shaped page: names packed on one line, address lines, a
    #    blank-marked no-bid, a misread total, a handwritten-looking row
    page = "\n".join([
        "              TABULATION OF BIDS                               BID OF            BIDOF              BIDOF",
        "                       Date: March 26, 2021        Acme Paving, LLC    Texas Civil Construction AXIS Contracting, Inc.",
        "                                                   106 Hillside Drive  121 Alexander Lane   P.O. Box 360715",
        "                                                   Lewisville, Texas 75057 Royse City, Texas Dallas, Texas 75336",
        "     tem   Quantities Unit           Descri tion",
        "     1          1 L.S.Mobilization Including Bonds   $32,150.00   32,150.00 $43,500.00 s 43,500.00 $41 ,500.oo s 41,500.00",
        "     2      3,536S.Y.Remove & Dis ose of Concrete    $14.00 49,504.00 $12.00 s 42,432.00$16.00s   56,576.00",
        "                Furnish & Install Reinforced Concrete Curb",
        "     3        875 L.F.and Gutter                     $2.001,750.oo   $5.00s     4,375.00     $8.00     7,000.00",
        "     4         50 L.F.Remove & Reset Existing Fence   $15.00      750.00   $40.00   2,0O0.00    $10.00 1 ,500.oo",
        "     5        911 L.F.Furnish 21-Inch RCP            $130.00 1 18,430.00 $90.00 81,990.00  $75.00    68,325.00",
        "     6          1 L.S.Furnish & Implement SW3P        $1,200.00 s ,200.oo $1 ,650.oo   1,650.00  $4,808.00   4,808.00",
        "     7          coo o  Handwritten row                 coo o      3Oo",
        "                                          SUBTOTAL     203,784.00         s 175,947.00            s 178,709.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(page))
    names = info["page_info"][0]["names"]
    check("packed names split at firm words",
          names == ["Acme Paving, LLC", "Texas Civil Construction", "AXIS Contracting, Inc."],
          "got %r" % names)
    byk = {(r["item_no"], r["bidder_raw"]): r for r in recs}
    check("row 1 three bidders", all(("1", n) in byk for n in names or []))
    check("oo + space repaired", byk.get(("1", "AXIS Contracting, Inc."), {}).get("unit_price") == 41500.0)
    check("glued cells split", byk.get(("3", "Acme Paving, LLC"), {}).get("extended_reported") == 1750.0)
    check("wrapped description joined",
          byk.get(("3", "Acme Paving, LLC"), {}).get("description", "").startswith("Furnish & Install"))
    check("unit read beside qty", byk.get(("2", "Acme Paving, LLC"), {}).get("unit") == "SY")
    check("'1 18,430.00' read as 118,430.00",
          byk.get(("5", "Acme Paving, LLC"), {}).get("extended_reported") == 118430.0)
    check("lost '1' in ',200.oo' dropped, not repaired", ("6", "Acme Paving, LLC") not in byk)
    check("'2,0O0.00' repaired", byk.get(("4", "Texas Civil Construction"), {}).get("unit_price") == 40.0)
    check("handwritten row emits nothing", not any(r["item_no"] == "7" for r in recs))
    check("provenance marked", all(r["text_source"] == "ocr" and r["ocr_engine"].startswith("Windows")
                                   for r in recs))
    check("ocr_check split", byk.get(("1", "Acme Paving, LLC"), {}).get("ocr_check") == "unit_equals_total"
          and byk.get(("2", "Acme Paving, LLC"), {}).get("ocr_check") == "qty_x_price")
    check("drop reasons counted", info["dropped"].get("unreadable_amount", 0) >= 1, repr(info["dropped"]))
    tot = {t["bidder"]: t for t in info["totals"]}
    check("printed total checked", tot.get("Texas Civil Construction", {}).get("status") == "match",
          repr(tot.get("Texas Civil Construction")))

    # -- a lost empty cell must not shift prices onto the wrong bidder
    page2 = "\n".join([
        "                                    ALPHA CONSTRUCTION LLC   BETA PAVING INC   GAMMA CONCRETE LLC",
        "   DESCRIPTION            QTY UNIT    UNIT PRICE  TOTAL   UNIT PRICE  TOTAL   UNIT PRICE  TOTAL",
        "   1 Remove curb          100 LF      s           s        12.00 s  1,200.00   15.00 s  1,500.00",
        "   2 Remove walk          200 SF                           10.00    2,000.00   11.00    2,200.00",
        "   3 Sod                  300 SY       2.00      600.00     3.00      900.00    4.00    1,200.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(page2))
    byk = {(r["item_no"], r["bidder_raw"]): r for r in recs}
    check("blank markers hold the column",
          byk.get(("1", "BETA PAVING INC"), {}).get("unit_price") == 12.0
          and ("1", "ALPHA CONSTRUCTION LLC") not in byk)
    check("unmarked lost cells -> ambiguous, not shifted",
          not any(k[0] == "2" for k in byk) and info["dropped"].get("ambiguous_column", 0) == 2,
          repr(info["dropped"]))
    check("row 3 all bidders", sum(1 for k in byk if k[0] == "3") == 3)

    # -- names that cannot be split uniquely leave the file out
    page3 = "\n".join([
        "      DESCRIPTION              Atlas Utility Supply Co Consolidated Pipe and Supply North Texas Winwater",
        "      SECTION A     EST. QTY UOM UNIT BID PRICE AMOUNT BID UNIT BID PRICE AMOUNT BID UNIT BID PRICE AMOUNT BID",
        "        1 Water Pipe            40 LF    10.00   400.00   11.00   440.00   12.00   480.00",
        "        2 Sewer Pipe            20 LF    20.00   400.00   21.00   420.00   22.00   440.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(page3))
    check("unrecoverable names -> no rows", not recs and info["kept_if_named"] == 6
          and info["status"].startswith("left out"), repr(info["status"]))

    # -- glued item numbers resolved by the sequence; lump sum in words
    page4 = "\n".join([
        "                                   ONE CONSTRUCTION LLC        TWO PAVING INC",
        "   Item No. Item Description Quantity Unit  Unit Price Total Price Unit Price Total Price",
        "     1   Mobilization   Lump Sum LS        4,000.00   4,000.00   5,000.00   5,000.00",
        "    224\" RCP Storm Drain          40 LF     100.00   4,000.00   110.00   4,400.00",
        "    310\" Gate Valve                2 EA      500.00   1,000.00   550.00   1,100.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(page4))
    byk = {(r["item_no"], r["bidder_raw"]): r for r in recs}
    check("lump sum words -> qty 1", byk.get(("1", "ONE CONSTRUCTION LLC"), {}).get("quantity") == 1.0
          and byk.get(("1", "ONE CONSTRUCTION LLC"), {}).get("qty_source") == "lump_sum_words")
    check("glued item '224\"' = item 2, 24\"",
          byk.get(("2", "TWO PAVING INC"), {}).get("description", "").startswith('24"'),
          repr([(k, v["description"]) for k, v in byk.items()]))
    check("glued item '310\"' = item 3", ("3", "ONE CONSTRUCTION LLC") in byk)

    # -- a prices-only continuation page maps row for row, or not at all
    p1 = "\n".join([
        "                               AAA CONSTRUCTION LLC      BBB PAVING INC",
        "  Item No. Item Description Quantity Unit Unit Price Total Price Unit Bid Price Amount Bid",
        "    1    Excavation    1425 LF          12.00   17,100.00     6.45   9,191.25",
        "    2    Concrete Trail 1425 LF         77.00  109,725.00    95.30 135,802.50",
        "    3    Mobilization  1 LS          9,000.00    9,000.00  4,000.00   4,000.00",
        "  TOTAL-BASE BID                               135,825.00          148,993.75",
    ])
    p2 = "\n".join([
        "      CCC CONSTRUCTION, INC.        DDD CONCRETE LLC",
        "     Unit Bid PriceAmount Bid    Unit Bid PriceAmount Bid",
        "            4.78        6,811.50        10.52      14,991.00",
        "           86.72      123,576.00        79.70     113,572.50",
        "        5,000.00        5,000.00     3,000.00       3,000.00",
        "                      135,387.50                  131,563.50",
    ])
    recs, audit, strings, info = parse_text(_sidecar(p1, p2))
    byk = {(r["item_no"], r["bidder_raw"]): r for r in recs}
    check("continuation page mapped", byk.get(("2", "DDD CONCRETE LLC"), {}).get("unit_price") == 79.7
          and byk.get(("2", "DDD CONCRETE LLC"), {}).get("description") == "Concrete Trail",
          repr(sorted(byk)))
    tot = [t for t in info["totals"] if t["bidder"] == "CCC CONSTRUCTION, INC."]
    check("continuation totals checked", tot and tot[0]["status"] == "match", repr(tot))
    p2bad = p2.replace("           86.72      123,576.00        79.70     113,572.50\n", "")
    recs, audit, strings, info = parse_text(_sidecar(p1, p2bad))
    check("continuation with a row missing is refused",
          not any(r["src_sheet"] == "ocr_p2" for r in recs)
          and info["dropped"].get("continuation_unmatched", 0) > 0, repr(info["dropped"]))

    # -- Tesseract reads table rules as characters; its '1.0' can lose the
    #    point; a '$' can carry debris; a decimal point can read as a comma
    check("comma for decimal point", readings_of("$ 78,000,00") == [[[[78000.0]]]],
          repr(readings_of("$ 78,000,00")))
    check("'$ =1,171,929.00'", readings_of("$ =1,171,929.00") == [[[[1171929.0]]]],
          repr(readings_of("$ =1,171,929.00")))
    tess = "\n".join([
        "                                                 ALPHA PAVING LLC        BETA CONSTRUCTION INC",
        "   ITEM  DESCRIPTION                  QTY  UNIT  UNIT COST   TOTAL       UNIT COST   TOTAL",
        "    201|Remove & Dispose Pavement   11,844 sy   $12.50 | $ 148,050.00 $12.00] $ 142,128.00",
        "    202|Remove Sidewalk              3,224 sy    $7.50}$24,180.00 $8.00 | $ 25,792.00",
        "    203 [Unclassified Excavation     3,525 cy   $38.00 | $ 133,950.00 $30.00 | $ 105,750.00",
        "    204|Mobilization                    4  Ls   $5,000.00 | $ 5,000.00 $6,000.00 | $ 6,000.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(tess))
    byk = {(r["item_no"], r["bidder_raw"]): r for r in recs}
    check("item glued to a rule '201|Remove'", ("201", "ALPHA PAVING LLC") in byk
          and byk[("201", "ALPHA PAVING LLC")]["extended_reported"] == 148050.0, repr(sorted(byk)))
    check("'4 Ls' (1.0 LS misread) read as a lump sum of 1",
          byk.get(("204", "BETA CONSTRUCTION INC"), {}).get("quantity") == 1.0
          and byk.get(("204", "BETA CONSTRUCTION INC"), {}).get("description") == "Mobilization",
          repr(byk.get(("204", "BETA CONSTRUCTION INC"))))

    # -- names matched to price columns by position: the engineer's column
    #    has no name on the names line and is dropped, not shifted
    pos = "\n".join([
        "                                       ENGINEER EST        BID 1                BID 2",
        "   No  Work            Qty  Unit   Unit Price  Total   Unit Price  Total    Unit Price  Total",
        "                                                 Beavers Contracting           ERS",
        "    1 Clearing         1.0 LS   10,000.00 $ 10,000.00 82,000.00 $ 82,000.00 64,660.00 $ 64,660.00",
        "    2 Riprap       1,520.0 TON     200.00 $304,000.00    108.00 $164,160.00    160.00 $243,200.00",
        "    3 Earthfill    7,397.0 CY       15.00 $110,955.00     10.00 $ 73,970.00     27.00 $199,719.00",
        "    4 Seeding         12.2 AC    5,000.00 $ 61,000.00  4,000.00 $ 48,800.00  4,500.00 $ 54,900.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(pos))
    names = info["page_info"][0]["names"]
    check("positional names, unnamed first column",
          names == [None, "Beavers Contracting", "ERS"], repr(names))
    check("unnamed column's cells counted, not emitted",
          info["dropped"].get("no_bidder_names", 0) == 4 and len(recs) == 8,
          repr((info["dropped"], len(recs))))

    # -- an alternate block under a SUBTOTAL: glued banner, '5A' items
    alt = "\n".join([
        "                                              ONE PAVING LLC            TWO CONSTRUCTION INC",
        "   ITEM QTY UNIT DESCRIPTION                  UNIT PRICE  BID VALUE    UNIT PRICE  BID VALUE",
        "     1   1   LS  MOBILIZATION                 $5,000.00   $5,000.00    $6,000.00   $6,000.00",
        "     5   3   EA  RELOCATE IRRIGATION            $920.00   $2,760.00    $2,480.00   $7,440.00",
        "         SUBTOTAL AMOUNT-Base Bid:                         $7,760.00               $13,440.00",
        "   AddAlternateEast parkway of S.Waterford OaksDrive",
        "    5A   5   EA  RELOCATE IRRIGATION            $920.00   $4,600.00    $2,310.00  $11,550.00",
        "         SUBTOTAL AMOUNT-Add Alternate:                    $4,600.00               $11,550.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(alt))
    fin = {(r["item_no"], r["bidder_raw"]): r for r in finalize_like_main(recs)}
    check("alternate after a subtotal", fin.get(("5A", "ONE PAVING LLC"), {}).get("section_role")
          == "alternate" and fin.get(("5", "ONE PAVING LLC"), {}).get("section_role") == "base",
          repr([(k, v["bid_section"]) for k, v in fin.items()]))
    check("both subtotals reconcile", sum(1 for t in info["totals"] if t["status"] == "match") == 4,
          repr([(t["caption"], t["bidder"], t["status"]) for t in info["totals"]]))

    # -- a quantity OCR lost: dropped by default; implied only on request
    noq = "\n".join([
        "                                     AAA CONCRETE LLC     BBB PAVING INC     CCC CONSTRUCTION LLC",
        "   ITEM  DESCRIPTION          UNIT   UNIT   TOTAL        UNIT   TOTAL        UNIT    TOTAL",
        "    11   24IN RCP              LF    125.00  13,750.00   129.00  14,190.00   237.00  26,070.00",
        "    12   INLET                 EA  4,000.00   8,000.00 3,900.00   7,800.00 4,100.00   8,200.00",
        "    13   SOD                   SY      5.00     500.00     6.00     600.00     7.00     700.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(noq))
    check("no printed quantity -> nothing kept by default", not recs, repr(len(recs)))
    recs, audit, strings, info = parse_text(_sidecar(noq), implied_qty=True)
    r1 = [r for r in recs if r["item_no"] == "11"]
    check("--implied-qty: q* from agreeing columns, marked",
          len(r1) == 3 and all(r["quantity"] == 110.0 and r["qty_source"] == "implied_by_columns"
                               and r["ocr_check"] == "columns_agree" for r in r1), repr(r1[:1]))

    # -- debris that looks like names is refused, not emitted
    junk = "\n".join([
        "                              eBid                    a*DUNAWAY       company",
        "                              Serle eee",
        "   ITEM  DESCRIPTION   QTY UNIT   UNIT   TOTAL     UNIT    TOTAL",
        "     1   SOD            10  SY    5.00    50.00     6.00    60.00",
        "     2   SEED           10  SY    1.00    10.00     2.00    20.00",
        "     3   MULCH          10  SY    3.00    30.00     4.00    40.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(junk))
    check("OCR debris is no set of bidder names", not recs, repr(info["page_info"][0]["names"]))
    check("form labels are no names", not valid_name("Co-Op:") and not valid_name("CO-OP - Yes")
          and not valid_name("Primary Award") and valid_name("ERS") and valid_name("Ratliff Hardscape"))

    # -- descriptions by vertical position (assign_wrapped_lines)
    #    centred cells (Tarrant F2025096): two lines over the price row and
    #    two under it; a package total keeps its own lines; a line ending
    #    'for' runs on under its row
    centred = "\n".join([
        "                                                    ALPHA CONCRETE LLC     BETA BUILDERS INC",
        "   Line#  Description                       QTY UOM  UnitPrice  Extended  UnitPrice  Extended",
        "          Package 2",
        "          HEADWALLS FOR NEW CULVERTS",
        "     2                                                          $40,000.00            $50,000.00",
        "          Concrete installed under this item shall be",
        "          measured by the cubic yard in place.",
        "          Headwalls for Culvert #4 Crossing.",
        "          Unit price for concrete material and supplies",
        "   2.1                                        119 C.Y.  $100.00  $11,900.00  $150.00  $17,850.00",
        "          Examples are: walls, headwalls, junction boxes,",
        "          etc. that are not in other line items.",
        "          Labor Rate for Concrete Services",
        "   2.2                                        480 Hour   $50.00  $24,000.00   $60.00  $28,800.00",
        "          Regular Hourly Rate",
        "          Cost of: Payment Bond and Performance Bond for",
        "   2.3                                          1 LS  $3,700.00   $3,700.00 $4,000.00  $4,000.00",
        "          New Culverts at Tinsley Lane",
        "   2.4    Cost of: Maintenance Bond             1 LS  $1,900.00   $1,900.00 $2,000.00  $2,000.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(centred))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("centred cell: lines above and below", dd.get("2.1") ==
          "Headwalls for Culvert #4 Crossing. Unit price for concrete material and supplies "
          "Examples are: walls, headwalls, junction boxes, etc. that are not in other line items.",
          repr(dd.get("2.1")))
    check("centred cell: next item keeps its lines",
          dd.get("2.2") == "Labor Rate for Concrete Services Regular Hourly Rate", repr(dd.get("2.2")))
    check("a line ending 'for' runs on under its row",
          dd.get("2.3") == "Cost of: Payment Bond and Performance Bond for New Culverts at Tinsley Lane"
          and dd.get("2.4") == "Cost of: Maintenance Bond", repr((dd.get("2.3"), dd.get("2.4"))))
    #    an open parenthesis runs on to the line that closes it (Murphy 2023:
    #    '(DR 9, 250 PSI' / own text / '... PVC C900)' is one item)
    paren = "\n".join([
        "                                                      ALPHA LLC              BETA INC",
        "   ITEM  DESCRIPTION                       UNIT QTY  UNIT PRICE   TOTAL   UNIT PRICE   TOTAL",
        "    7    Block Sodding                      SY  900     $20.00 $18,000.00   $12.20 $10,980.00",
        "         8 inch Water Pipe by Pipe Bursting (DR 9, 250 PSI",
        "    8    HDPE C906; DR 14 Fusible PVC or DR 14 LF 4800 $120.00 $576,000.00  $87.00 $417,600.00",
        "         Certa-Lok Restrained Joint PVC C900)",
        "    9    Trench Safety                      LF  500      $4.00  $2,000.00   $10.00  $5,000.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(paren))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("an open parenthesis runs on to its close",
          dd.get("8", "").endswith("Certa-Lok Restrained Joint PVC C900)")
          and dd.get("9") == "Trench Safety", repr(dd))
    #    the same item on two bidders' pages: the copy whose wrapped lines the
    #    text decided beats a longer one that was a tie (F2025096 3.8: '5
    #    workers x 4 days x 8 hrs' closes 3.7 where OCR kept its period)
    def _copy(page, desc, conf):
        rp = RowParse()
        rp.item_no, rp.qty, rp.unit_raw, rp.section, rp.page = "3.8", 1.0, "LS", "BASE BID", page
        rp.desc, rp.desc_conf = desc, conf
        return rp
    decided = _copy(3, "Project Cost of: Payment Bond for Headwalls", 0.4)
    tie = _copy(4, "5 workers x 4 days x 8 hrs Project Cost of: Payment Bond for Headwalls", 0.0)
    _reconcile_descriptions([{"rows": [decided]}, {"rows": [tie]}], {"notes": []})
    check("a decided copy beats a tie", tie.desc == decided.desc
          and decided.desc.startswith("Project Cost of:"), repr(tie.desc))
    #    Markum 1.5/1.6: a price row with no text of its own sits between its
    #    two lines; the next row's own one-line text stays alone
    markum = "\n".join([
        "                                                 ALPHA PAVING LLC      BETA CIVIL INC",
        "     Line # Description                          QTY  UOM    Unit   Extended   Unit  Extended",
        "      1.4   Irrigation Allowance (NCTCOG 502.1)   1   LS  $10,000.00 $10,000.00 $9,000.00 $9,000.00",
        "            Temporary Erosion, Sedimentation and Storm Water Pollution Prevention",
        "      1.5                                         1   LS  $14,000.00 $14,000.00 $12,000.00 $12,000.00",
        "            Plan (SWPPP) (TxDOT 506)",
        "      1.6   Project Sign (NCTCOG 107.21)          2   EA     $600.00  $1,200.00   $700.00  $1,400.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(markum))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("own-less row takes the line under it",
          dd.get("1.5", "").endswith("Prevention Plan (SWPPP) (TxDOT 506)")
          and dd.get("1.6") == "Project Sign (NCTCOG 107.21)", repr(dd))
    #    bottom-aligned cells (Rowlett): the numbers sit on a cell's LAST
    #    line, so every wrapped line belongs to the row below it
    bottom = "\n".join([
        "                                                         ALPHA PAVING LLC     BETA CIVIL INC",
        "     Item  Qty   Unit Description",
        "      1      1  L.S. Mobilization Including Bonds       $5,000.00   5,000.00 $6,000.00   6,000.00",
        "                     Furnish & Install 6-Inch Flexible Base (TxDOT Item",
        "                     247) Over Mechanically Compacted",
        "      2  4,131  S.Y. Subgrade                            $16.50  68,161.50   $24.00  99,144.00",
        "                     Furnish & Install Reinforced Concrete Pavement",
        "      3  3,110  S.Y. 8-Inch Thick                        $77.00 239,470.00   $74.00 230,140.00",
        "      4     33  S.Y. Remove Sidewalk                     $12.00     396.00    $6.00     198.00",
        "                     Furnish & Install Concrete Driveway Pavement",
        "                     Six Inches Thick Over Two Inches of Flexible",
        "      5  1,365  S.Y. Base                                $79.00 107,835.00   $74.50 101,692.50",
    ])
    recs, audit, strings, info = parse_text(_sidecar(bottom))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("bottom-aligned page: wrapped lines go down",
          dd.get("2") == "Furnish & Install 6-Inch Flexible Base (TxDOT Item 247) Over Mechanically "
                         "Compacted Subgrade"
          and dd.get("3") == "Furnish & Install Reinforced Concrete Pavement 8-Inch Thick"
          and dd.get("4") == "Remove Sidewalk"
          and dd.get("5") == "Furnish & Install Concrete Driveway Pavement Six Inches Thick Over Two "
                             "Inches of Flexible Base"
          and dd.get("1") == "Mobilization Including Bonds", repr(dd))
    #    the item number alone on the line over its row (Tarrant F2023177),
    #    and a group heading with no prices that keeps its own text
    labels = "\n".join([
        "                                                       GROD CONSTRUCTION LLC   ACME LLC",
        "     Line#    Description                              QTY  UOM   Unit   Extended   Unit  Extended",
        "        1     Base Bid                                  1    EA",
        "        2     TxDot Spec 500 - Mobilization             1    LS  $27,000.00 $27,000.00 $30,000.00 $30,000.00",
        "              TxDot Spec 100 - Preparation of Right-of-Way, work fully",
        "        3",
        "              performed                                 1    LS  $24,000.00 $24,000.00 $25,000.00 $25,000.00",
        "        4     DRAINAGE AND ROADWAY IMPROVEMENTS          1    EA",
        "              TxDot Spec 110 - Unclassified Roadway Excavation,",
        "        5",
        "              work fully performed                    175    CY    $66.00 $11,550.00 $70.00 $12,250.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(labels))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("lone item label goes to its row; heading keeps its text",
          dd.get("3") == "TxDot Spec 100 - Preparation of Right-of-Way, work fully performed"
          and dd.get("5") == "TxDot Spec 110 - Unclassified Roadway Excavation, work fully performed",
          repr(dd))
    #    table rules found on the image are hard cell edges: no cue says
    #    where 'Haul-Off Included' belongs, the rule does
    rules = "\n".join([
        "                                                ALPHA LLC             BETA INC",
        "   ITEM  DESCRIPTION                  QTY UNIT  UNIT PRICE  TOTAL   UNIT PRICE  TOTAL",
        RULE_LINE,
        "    1   Excavation                    100 CY     10.00   1,000.00    11.00   1,100.00",
        "        Unsuitable Material",
        "        Haul-Off Included",
        RULE_LINE,
        "        Embankment",
        "    2   Compacted Fill                200 CY      5.00   1,000.00     6.00   1,200.00",
        RULE_LINE,
        "    3   Sod                           300 SY      2.00     600.00     3.00     900.00",
        RULE_LINE,
    ])
    recs, audit, strings, info = parse_text(_sidecar(rules))
    dd = {r["item_no"]: r["description"] for r in recs}
    check("rules are cell edges",
          dd.get("1") == "Excavation Unsuitable Material Haul-Off Included"
          and dd.get("2") == "Embankment Compacted Fill" and dd.get("3") == "Sod"
          and info["page_info"][0]["names"] == ["ALPHA LLC", "BETA INC"]
          and RULE_LINE not in strings, repr((dd, info["page_info"][0]["names"])))

    #    a section heading at the item column is no part of the next row;
    #    a cell's first line carries the item number (Frisco 2003-047)
    frisco = "\n".join([
        "                                                    ALPHA BUILDERS LLC       BETA WORKS INC",
        "    NO.  DESCRIPTION                     UNIT  QTY   UNIT PRICE   AMOUNT    UNIT PRICE   AMOUNT",
        "     A   GENERAL ITEMS",
        "     1   GENERAL SITE PREPARATION          LS    1   $ 2,000.00 $ 2,000.00 $ 6,500.00 $ 6,500.00",
        "     2   TRENCH SAFETY                     LF  2,867  $  5.00 $ 14,335.00  $  2.00 $ 5,734.00",
        "     B   STEWART CREEK WEST REUSE PUMP STATION",
        "     1   DEMOLITION OF EXISTING STEWART CREEK WEST",
        "         REUSE AND BOOSTER PUMP STATIONS   LS    1  $ 40,000.00 $ 40,000.00 $ 29,000.00 $ 29,000.00",
        "     2   CONCRETE PAVING                   SY  1,710  $ 90.00 $ 153,900.00  $ 91.00 $ 155,610.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(frisco))
    dd = {(r["item_no"], r["quantity"]): r["description"] for r in recs}
    check("section heading kept out; first line gives the item number",
          dd.get(("1", 1.0)) == "DEMOLITION OF EXISTING STEWART CREEK WEST REUSE AND BOOSTER PUMP STATIONS",
          repr(dd))
    #    letter-coded items OCR read with letters for digits, by sequence
    alpha = "\n".join([
        "                                          ALPHA LLC                BETA INC",
        "   Item No.  Description             QTY UNIT  Unit Price  Item Cost  Unit Price  Item Cost",
        "   D3   Gate Valve                    2  EA    $300.00    $600.00    $350.00    $700.00",
        "   D4   Fire Hydrant                  3  EA  $1,000.00  $3,000.00  $1,100.00  $3,300.00",
        "   DS   Water Service                 4  EA    $500.00  $2,000.00    $550.00  $2,200.00",
        "   D6   Sewer Service                 5  EA    $400.00  $2,000.00    $450.00  $2,250.00",
        "   Dt7  Pavement Repair               6  SY    $100.00    $600.00    $110.00    $660.00",
        "   Di8  Sidewalk Repair               7  SY     $90.00    $630.00     $95.00    $665.00",
        "   D49  Curb Repair                   8  LF     $30.00    $240.00     $35.00    $280.00",
        "   D1i0Concrete Repair                9  SY    $200.00  $1,800.00    $210.00  $1,890.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(alpha))
    items = sorted({(r["quantity"], r["item_no"]) for r in recs})
    check("OCR'd letter codes read by sequence",
          [it for _q, it in items] == ["D3", "D4", "D5", "D6", "D7", "D8", "D9", "D10"]
          and {r["description"] for r in recs if r["item_no"] == "D10"} == {"Concrete Repair"},
          repr(items))

    #    a size in the description is no quantity; of a number printed twice,
    #    the one in the quantity column is the quantity; 'HEAD' of HEADWALL
    #    is no unit; a line with a quantity but no prices is an item, not text
    sizes = "\n".join([
        "                                                          RELIABLE PAVING INC.",
        "      ITEM   DESCRIPTION                                     QTY      UNIT PRICE      TOTAL",
        "          HEADWALL,    1 BARRELL   15\" TO 30\"                10",
        "       2  HEADWALL,    1 BARRELL   36\" TO 48\"                10    $    7,800.00   $   78,000.00",
        "       3  HEADWALL,    2 BARRELL   36\" TO 48\"                 2    $   12,000.00   $   24,000.00",
        "       4  HEADWALL,    4 BARRELL   15\" TO 30\"                 4    $   16,800.00   $   67,200.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(sizes))
    dd = {r["item_no"]: (r["description"], r["unit"], r["quantity"]) for r in recs}
    check("sizes, the quantity column, glued words",
          dd.get("2") == ('HEADWALL, 1 BARRELL 36" TO 48"', "", 10.0)
          and dd.get("3") == ('HEADWALL, 2 BARRELL 36" TO 48"', "", 2.0)
          and dd.get("4") == ('HEADWALL, 4 BARRELL 15" TO 30"', "", 4.0), repr(dd))

    # -- names: a title with a project number over the price columns, a field
    #    label OCR set a single space after the last name, initials and a
    #    digit in a firm's name (Murphy 2023, Midlothian 2026)
    murphy = "\n".join([
        "                                                 City Project No. 23-P#-20-5710-4399",
        "                                             A & B Construction, LLC  5W Contracting, LLC Project: 2026 Annual Program",
        "   ITEM  DESCRIPTION            UNIT QTY        UNIT PRICE  TOTAL COST  UNIT PRICE  TOTAL COST",
        "    1    Mobilization            LS    1        $50,000.00  $50,000.00  $10,000.00  $10,000.00",
        "    2    Trench Safety           LF  500             $4.00   $2,000.00      $10.00   $5,000.00",
        "    3    Block Sodding           SY  900            $20.00  $18,000.00      $12.20  $10,980.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(murphy))
    check("names under a project title, before a field label",
          info["page_info"][0]["names"] == ["A & B Construction, LLC", "5W Contracting, LLC"],
          repr((info["page_info"][0]["names"], info["page_info"][0]["names_how"])))

    # -- units: OCR misreadings, a rule or period between quantity and unit,
    #    the unit column, another page's copy; none -> empty, with a note
    units = "\n".join([
        "                                            ALPHA LLC                 BETA INC",
        "   ITEM DESCRIPTION              QTY UNIT  UNIT PRICE    TOTAL    UNIT PRICE    TOTAL",
        "   1  Extra Depth Manhole          6 VE     $200.00   $1,200.00    $300.00   $1,800.00",
        "   2  Labor Rate                 120 |Hour$198.00    $23,760.00    $150.00  $18,000.00",
        "   3  Gate Valve                   2. EA$300.00      $600.00      $350.00     $700.00",
        "   4  Pipe                       520 LE      $25.00  $13,000.00     $30.00  $15,600.00",
        "   5  Guard Fence                 81         $100.00   $8,100.00    $120.00   $9,720.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(units))
    uu = {r["item_no"]: (r["unit"], r["unit_note"]) for r in finalize_like_main(recs)}
    check("OCR units: VE=VF, |Hour, '2. EA', LE=LF",
          uu.get("1") == ("VF", "") and uu.get("2") == ("HR", "") and uu.get("3") == ("EA", "")
          and uu.get("4") == ("LF", ""), repr(uu))
    check("no unit: empty unit, note, not unit_suspect",
          uu.get("5") == ("", "ocr_unit_unread")
          and all(r["unit_suspect"] == "" for r in recs if r["item_no"] == "5"), repr(uu.get("5")))
    copy2 = "\n".join([
        "                                            GAMMA LLC                 DELTA INC",
        "   ITEM DESCRIPTION              QTY UNIT  UNIT PRICE    TOTAL    UNIT PRICE    TOTAL",
        "   5  Guard Fence                 81 LF      $110.00   $8,910.00    $105.00   $8,505.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(units, copy2))
    uu = {(r["item_no"], r["bidder_raw"]): r["unit"] for r in recs}
    check("unit from the same pay item on another page",
          uu.get(("5", "ALPHA LLC")) == "LF" and uu.get(("5", "DELTA INC")) == "LF", repr(uu))
    ucol = "\n".join([
        "                                     ALPHA LLC              BETA INC",
        "   ITEM DESCRIPTION        UNIT   QTY   UNIT PRICE  TOTAL   UNIT PRICE  TOTAL",
        "   1  Sod                  SY     100    5.00    500.00    6.00    600.00",
        "   2  Seed                 SY     200    1.00    200.00    2.00    400.00",
        "   3  Mulch                SY     300    3.00    900.00    4.00  1,200.00",
        "   4  Topsoil              Cy      50   20.00  1,000.00   25.00  1,250.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(ucol))
    uu = {r["item_no"]: (r["unit"], r["description"]) for r in recs}
    check("unit read from the page's unit column", uu.get("4") == ("CY", "Topsoil")
          and uu.get("1") == ("SY", "Sod"), repr(uu))
    #    the engine-choice score counts a cell without a unit as half a cell
    no_units = units.replace(" VE ", "    ").replace("|Hour", "     ").replace(" EA", "   ") \
        .replace(" LE ", "    ")
    check("yield score prefers the reading with units",
          yield_score(_sidecar(units))[0] > yield_score(_sidecar(no_units))[0]
          and yield_detail(_sidecar(units))["cells"] == yield_detail(_sidecar(no_units))["cells"],
          repr((yield_detail(_sidecar(units)), yield_detail(_sidecar(no_units)))))

    # -- an invoice in a council packet is no bid tabulation
    invoice = "\n".join([
        "      EDGE CONCRETE SAWING                         INVOICE",
        "      BILL TO: City of Somewhere          Invoice No. 4471",
        "   ITEM  DESCRIPTION                  QTY UNIT  UNIT PRICE  TOTAL",
        "    1   6 Inch Demo Saw               200 LF      1.44     288.00",
        "    2   Curb Cuts                       2 EA      5.00      10.00",
        "    3   Minimum Trip                    1 LS      2.00       2.00",
        "                              AMOUNT DUE                   300.00",
    ])
    recs, audit, strings, info = parse_text(_sidecar(invoice))
    check("invoice page not read as a tabulation", not recs and any("invoice" in n for n in info["notes"])
          and not invoice_page(page) and not invoice_page(centred), repr(info["notes"]))

    # -- a page copied from the PDF's text layer is no OCR'd page
    mixed = _sidecar(page2, page2).replace("### PAGE 1\n", "### PAGE 1 (text layer)\n") \
        .replace("### PAGE 2\n", "### PAGE 2 (OCR)\n")
    recs, audit, strings, info = parse_text(mixed)
    check("text-layer pages give no rows, OCR pages do",
          recs and all(r["src_sheet"] == "ocr_p2" for r in recs) and info["text_layer_pages"] == [1]
          and sum(1 for x in strings if "ALPHA CONSTRUCTION LLC" in x) == 2, repr(len(recs)))

    # -- the record carries every field rows_from_grid emits
    need = {"src_file", "src_sheet", "bid_section", "item_no", "description", "desc_norm",
            "unit_raw", "unit", "quantity", "bidder_raw", "bidder", "is_engineer_estimate",
            "unit_price", "extended_reported"}
    recs, *_ = parse_text(_sidecar(page))
    check("schema", recs and need <= set(recs[0]), repr(sorted(set(recs[0]) if recs else [])))


class Scans(unittest.TestCase):
    """One test for each group of rules above."""

    def check(self, name, condition, extra=""):
        with self.subTest(name):
            self.assertTrue(condition, extra)

    def test_pages_and_sidecars(self):
        pages_and_sidecars(self.check)

    def test_rows_of_a_sidecar(self):
        rows_of_a_sidecar(self.check)


if __name__ == "__main__":
    unittest.main()
