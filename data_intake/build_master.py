"""
Combine the parsed city sources into one panel.

  city_bidtab  every bidder's unit price on a municipal bid tab  -> all_bids
  garland_avg  one contract price per project per item           -> contract_price

The two have different price semantics, which is why they carry a `price_basis`
column and are never averaged together.  The estimate reads the first alone
(shared/city_bids.py).

`competition_class` operationalises the distinction the user flagged -- some
files came out of a real competitive bidding process and some did not, and only
the former carry trustworthy prices. The observable proxy is how many bidders
the project drew:

  competitive  >= 3 bidders   (a line is priced from these only)
  thin         2 bidders
  sole         1 bidder       (a negotiated or sole-source price)
  unknown      no bidder structure in the source at all

Outputs
  data/clean/master_panel.csv      every usable observation, one schema
  reports/master_summary.md
"""
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shared"))
import bidder_identity  # noqa: E402
import dedup  # noqa: E402
import local_config  # noqa: E402
import rate_kind  # noqa: E402

CLEAN = os.path.join(ROOT, "data", "clean")
REPORTS = os.path.join(ROOT, "reports")
L = []


def say(s=""):
    L.append(s)
    print(s)


def md(df, fmt="%.2f"):
    d = df.copy()
    for c in d.columns:
        if pd.api.types.is_float_dtype(d[c]):
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else fmt % v)
    head = "| " + " | ".join(str(c) for c in d.columns) + " |"
    sep = "|" + "|".join("---" for _ in d.columns) + "|"
    body = ["| " + " | ".join(str(v) for v in r) + " |" for r in d.itertuples(index=False)]
    return "\n".join([head, sep] + body)


def classify(n):
    if n >= 3:
        return "competitive"
    if n == 2:
        return "thin"
    if n == 1:
        return "sole"
    return "unknown"


def _apply_sourced_bid_dates(d):
    """Replace extracted dates with ones read off the documents by hand.

    data/external/_sourced_bid_dates.csv covers EVERY file from that collection
    -- 36 rows, no omissions -- and says why each one does or does not get a
    date: 20 verified, 3 inferred from a sibling document, 1 ambiguous,
    5 not a bid at all, 7 undetermined.  Completeness is the point: a side
    table that silently skipped files would be worse than none, because the
    absent ones would read as "fine".

    This matters most where the automatic extraction is systematically late.
    The agenda packets are named by MEETING date, and even when a bid-opening
    line is found, "take the latest candidate" picks a later item's date out of
    a 170-page bundle:
        Dry Branch     extracted 2024-04-30, actually opened 2023-11-13
                       -- 169 days, and across a year boundary
        Pollock Place  extracted 2025-03-18, actually opened 2024-12-16
                       -- that one says "assisted in a bid opening on
                          December 16, 2024", not "BID OPENED:"

    Only `verified` is treated as precise.  `inferred` dates come from a
    sibling document rather than the tab itself, and `ambiguous` /
    `undetermined` / `not_a_bid` supply no date at all -- in particular the
    2023-11-21 Drainage Ditch packet is deliberately left ambiguous because its
    first bid-opening line post-dates the meeting and so belongs to another
    item.  Resolving that one needs per-section dating, which does not exist
    yet, so it keeps its approximate date and stays out of the index.
    """
    p = os.path.join(ROOT, "data", "external", "_sourced_bid_dates.csv")
    if not os.path.exists(p):
        return d
    try:
        sv = pd.read_csv(p, encoding="utf-8-sig", dtype=str)
    except Exception as e:
        print("  !! could not read _sourced_bid_dates.csv: %s" % type(e).__name__)
        return d
    need = {"file", "bid_opened", "confidence"}
    if not need.issubset(set(sv.columns)):
        return d
    sv["base"] = (sv.file.astype(str).str.replace("\\", "/", regex=False)
                  .str.split("/").str[-1].str.strip())
    sv["conf"] = sv.confidence.astype(str).str.strip().str.lower()
    # Entries my own check of the document contradicts.  The side table is good
    # -- 20 of its 23 dated rows survived verification -- but it dates the
    # AGENDA ITEM, and where a packet's tabulation belongs to a different
    # letting than the item it was filed under, that is the wrong date for the
    # priced rows.
    #
    # Dry Branch: the table said 2023-11-13, so 766 rows were moved out of 2024
    # and into 2023.  Checking the PDF, the pages that actually carry the prices
    # (57-59 of 76) print "Bid Opening Date: Tuesday, April 30 at 3:00 PM" three
    # times; "November 13, 2023" occurs once in the packet and not on any
    # bid-opening line; "Dry Branch" appears on pages 2, 51, 53 and 54 and NOT
    # on the priced pages; and there is no "re-bid" anywhere.  So the automatic
    # extraction's 2024-04-30 was right and the correction was wrong -- it would
    # have put 766 rows into the wrong inflation year, which is exactly the
    # error it was adopted to fix, in the opposite direction.
    CONTRADICTED = {
        "2024-05-21_Dry_Branch_Channel_Slope_Reconstruction_"
        "DevCommittee_Packet_with_Bid_Tabulation.pdf",
    }
    usable = sv[sv.conf.isin(["verified", "inferred"])
                & ~sv.base.isin(CONTRADICTED)
                & sv.bid_opened.astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$", na=False)]
    if not len(usable):
        return d
    dmap = dict(zip(usable.base, usable.bid_opened.astype(str).str.strip()))
    cmap = dict(zip(usable.base, usable.conf))
    base = (d.src_file.astype(str).str.replace("\\", "/", regex=False)
            .str.split("/").str[-1].str.strip())
    # A row the parser dated from its OWN table's page ('bid_open_table',
    # parser round 3: a council packet bundling several lettings) keeps that
    # date: a sourced date is one per FILE, and Grand Prairie's 2025-09-03
    # packet holds the Kirby Creek tab (opened 2025-08-04) and Mansfield's Day
    # Miar Road tab (opened 2023-06-14).
    own_page = (d.get("bid_date_source", pd.Series("", index=d.index)).fillna("")
                .astype(str).str.startswith("bid_open_table"))
    hit = base.isin(dmap) & ~own_page
    if hit.any():
        changed = int((d.loc[hit, "bid_date"].astype(str)
                       != base[hit].map(dmap)).sum())
        d.loc[hit, "bid_date"] = base[hit].map(dmap)
        conf = base[hit].map(cmap)
        d.loc[hit, "bid_date_source"] = np.where(
            conf == "verified", "bid_open_or_due_sourced", "sourced_inferred")
        print("  sourced bid dates applied to %d rows / %d files "
              "(%d rows had a different date before)"
              % (int(hit.sum()), base[hit].nunique(), changed))
    return d


def _apply_local_date_overrides(d):
    """Fill bid_date for company (test) files whose documents carry no date.

    Some of the company spreadsheets in the private test set print no date at
    all: they were scanned sheet by sheet and hold zero date cells and zero
    textual dates, and the missing dates cannot be supplied.

    Without a year those projects cannot be escalated, and escalation is not a
    rounding correction here -- the official indices move +55% to +95% over
    2016-2026, so scoring an un-escalated price against a current reference
    can be wrong by more than the model's own error.

    So externally researched dates are used, each with its evidence and a
    confidence level recorded in a CSV named by the private local
    configuration (shared/local_config.py, key "date_overrides_csv"), and they are
    marked `company_date_inferred` rather than borrowed into
    `bid_open_or_due`.  That keeps them out of the escalation index, which tests
    for exactly "bid_open_or_due" -- these dates are good enough to escalate a
    test case for scoring, not good enough to help DEFINE the index.

    The "medium" entries rest on reading a year out of a bid number, and that
    inference has been shown to fail: Arlington's PWDR12001C numbers as 2012
    and opened in 2022, ten years out.  They are usable for scoring with the
    confidence column in hand, and should not be treated as facts.

    A public checkout has no such configuration and no company files: the
    function then only applies the sourced public dates.
    """
    d = _apply_sourced_bid_dates(d)
    name = local_config.get("date_overrides_csv")
    if not name:
        return d
    p = os.path.join(ROOT, "data", name)
    if not os.path.exists(p):
        return d
    ov = pd.read_csv(p, encoding="utf-8-sig", dtype=str)
    mp = dict(zip(ov.src_file.astype(str).str.strip(),
                  ov.bid_date.astype(str).str.strip()))
    cf = dict(zip(ov.src_file.astype(str).str.strip(),
                  ov.confidence.astype(str).str.strip()))
    base = d.src_file.astype(str).str.replace("\\", "/", regex=False).str.split("/").str[-1]
    blank = d.bid_date.isna() | (d.bid_date.astype(str).str.strip() == "")
    hit = blank & base.isin(mp)
    if hit.any():
        d.loc[hit, "bid_date"] = base[hit].map(mp)
        d.loc[hit, "bid_date_source"] = (
            "company_date_inferred_" + base[hit].map(cf).fillna("unknown"))
        print("  company date overrides applied to %d rows / %d files"
              % (int(hit.sum()), base[hit].nunique()))
    return d


def load_city():
    p = os.path.join(CLEAN, "line_items.csv")
    if not os.path.exists(p):
        return pd.DataFrame()
    d = pd.read_csv(p, encoding="utf-8-sig", low_memory=False)
    d = _apply_local_date_overrides(d)
    d["is_engineer_estimate"] = d.is_engineer_estimate.astype(str).str.lower().isin(
        ["true", "1", "yes"])
    for c in ("quantity", "unit_price", "size_in"):
        d[c] = pd.to_numeric(d[c], errors="coerce")

    # ---- one letting recorded twice ------------------------------------
    # Run BEFORE the quality filters, so the two copies are compared on the
    # same footing: the filters drop rows unevenly between copies (one scan is
    # cleaner than the other), which would depress the measured overlap of a
    # pair that is in fact identical.
    #
    # This is the chokepoint, and the reason the rule is applied here as well
    # as in the ETL is that the two are rebuilt on different schedules.  The
    # measured cost of letting a duplicate through is NOT a wider sample, it is
    # a narrower one: counting a letting twice leaves the median about where it
    # was and tightens the spread, so sigma and the competition discount read
    # as better-determined than the evidence supports.  Live corpus, 1,034 rows
    # over two pairs: pipe_fittings was inflated 14.4%, shoring 16.0%, trm
    # 9.8%, gabion_wall 8.8%.
    # ---- documents whose TEXT is damaged, not whose prices are -----------
    # Two text extractors disagree on 35 files in the corpus because the PDF
    # interleaves adjacent text columns character by character:
    #     'MCleoawniinngg, otrfi mtramshin,g...'
    #   = 'Mowing, trimming/edging of standard...' + 'Cleaning of trash,...'
    # The quantity and the unit price sit in their own columns and are fine.
    # That is exactly what makes it dangerous: the row looks complete, the
    # price is right, and the text the item_family rules read is rubbish --
    # the same hazard as an OCR row, from a different cause.
    #
    # So the family is set to `needs_review` rather than left to the
    # classifier, which would return a confident wrong family: `Subgrade` for
    # what is actually flexible base is an order-of-magnitude error in price.
    # `needs_review` is in UNCLASSIFIED_FAMILIES, so these refuse to price
    # VISIBLY instead of being silently discarded.
    #
    # The match count is printed, because INDEX.csv stores paths relative to
    # data/external while line_items.csv stores them with the `external/`
    # prefix: a path-convention mismatch here would mark zero rows and say
    # nothing, which is the failure mode this whole session kept hitting.
    # ROOT/data/external, not DATA: this module defines ROOT and CLEAN only.
    # Written as `DATA` first, which is the name build_line_items uses -- and the
    # join sat OUTSIDE the try below, so the NameError was not caught and
    # build_master.py died outright.  Every later step then ran against the
    # PREVIOUS panel and reported success, which is the failure shape this
    # session kept finding: the run looked like it worked.
    idx_p = os.path.join(ROOT, "data", "external", "INDEX.csv")
    if os.path.exists(idx_p):
        try:
            ix = pd.read_csv(idx_p, encoding="utf-8-sig", low_memory=False)
            if "text_quality" in ix.columns and "file" in ix.columns:
                bad = ix.loc[ix.text_quality.astype(str)
                             == "interleaved_columns", "file"].astype(str)
                bad = {"external/" + x.replace("\\", "/").strip("/")
                       for x in bad}
                hit = d.src_file.astype(str).str.replace("\\", "/",
                                                         regex=False).isin(bad)
                print("  city: %d file(s) flagged interleaved_columns, "
                      "%d row(s) matched -> item_family=needs_review"
                      % (len(bad), int(hit.sum())))
                if len(bad) and not hit.any():
                    print("    !! none matched -- check the path convention "
                          "between INDEX.csv and line_items.csv")
                d.loc[hit, "item_family"] = "needs_review"
            # WORK TYPE -- pavement, drainage, erosion, utility, sidewalk,
            # traffic.  Also in INDEX.csv and also empty in all 706,841 panel
            # rows until now, the same dropped-column shape as `material` and
            # `source_set`.  It is carried because the question it answers is
            # the client's: does the same pay item price differently in an
            # erosion job than in a drainage job?
            #
            # Measured on the municipal rows joined back through INDEX.csv, it
            # currently does NOT: holding family, unit, size_bucket and
            # quantity band fixed, the dearest work type runs 1.86x the
            # cheapest, against 1.77x from shuffling the work-type labels
            # inside the same cells -- a 5% excess over chance.  The dramatic
            # cases (sidewalk SF at $73.25 against drainage SF at $2.00, 36x)
            # are all in the `other` catch-all, which is two different items
            # sharing a label, not one item priced two ways.  And as a price
            # key it takes municipal lettings that can be fully priced from 49
            # to 13, which is the same wall exact-description matching hit.
            #
            # So it is NOT a price key today.  It is carried so the question is
            # re-testable when the municipal corpus grows, instead of being
            # re-derived from the index by whoever asks next.
            if "work_type" in ix.columns and "file" in ix.columns:
                wt = (ix.assign(_f=ix.file.astype(str).str.replace(
                          "\\\\", "/", regex=False).str.strip("/"))
                      .drop_duplicates("_f").set_index("_f")["work_type"])
                base = (d.src_file.astype(str).str.replace("\\\\", "/",
                                                           regex=False)
                        .str.replace(r"^external/", "", regex=True))
                d["work_type"] = base.map(wt).fillna("")
                n_wt = int((d.work_type != "").sum())
                print("  city: work_type joined on %d of %d rows (%.1f%%)"
                      % (n_wt, len(d), 100.0 * n_wt / max(len(d), 1)))
        except Exception as e:
            print("  city: could not read INDEX.csv text_quality (%s: %s)"
                  % (type(e).__name__, e))
    if "work_type" not in d.columns:
        d["work_type"] = ""

    d, dup_sheets, dup_overlaps = dedup.dedupe_frame(d)
    if dup_sheets:
        print("  city: dropped %d duplicate sheet(s), %d rows, %d file pair(s)"
              % (len(dup_sheets),
                 sum(v["rows_dropped"] for v in dup_sheets.values()),
                 len(set(tuple(sorted((o["file_a"], o["file_b"])))
                         for o in dup_overlaps))))
        for o in dup_overlaps:
            print("    %s  <- dropped (cover %.3f / bidder-free %.3f, %s)"
                  % (o["dropped"], o["overlap"], o["overlap_bidderfree"],
                     o["basis"]))
        # APPEND, do not overwrite: build_line_items.py writes this table first
        # with the drops it made at source, and overwriting it here erased
        # them -- which is how three Mesquite pairs became invisible to a
        # consumer joining against the table.  `stage` says which pass decided.
        dd = pd.DataFrame(dup_overlaps)
        dd["stage"] = "panel"
        dp = os.path.join(CLEAN, "duplicate_lettings.csv")
        if os.path.exists(dp):
            try:
                dd = pd.concat([pd.read_csv(dp, encoding="utf-8-sig"), dd],
                               ignore_index=True)
            except Exception:
                pass
        dd.to_csv(dp, index=False, encoding="utf-8-sig")

    d = d[(d.unit_price > 0) & (d.ext_mismatch != "Y")
           & (d["unit_suspect"].fillna("") != "Y") & (d.section_role == "base")]
    # n_bidders counts DISTINCT CONTRACTORS, so it must count canonical names.
    # Two spellings of one firm in one document would otherwise read as two
    # bidders and move that letting into a more competitive class -- and the
    # discount is the whole second stage of the estimate.  A bidder cell holding
    # only header text ("Bid Amount", "Item 15") is a failed parse, not a
    # bidder, and normalise_series returns "" for it so nunique skips it.
    #
    # Measured, and the measurement is mostly a NEGATIVE result worth recording:
    # over 424 files this moves n_bidders on 5 of them and changes the
    # competition class on 2.  The corpus-wide effect on the discount is
    # negligible.  The reason to do it anyway is the per-bidder work -- see
    # bidder_identity.py -- where contractors present in >=3 projects go from
    # 76 to 113 once the spellings are joined up.
    # WHO WON.  A municipal bid tab prints every bidder and says nothing about
    # the award, so there is no column to carry over -- it is derived in
    # award_identity.py and merged here.  Without this the
    # panel holds every bid but cannot tell a winning price from a losing one,
    # and the rule that only transacted prices may train the model has nothing
    # to stand on.
    #
    # Derivation and panel must agree on the letting, so the merge is on
    # (src_file, src_sheet) and the comparison on the CANONICAL bidder name:
    # award_identity canonicalises before deciding, so comparing raw strings
    # would miss the winner wherever the tab spells the firm two ways.
    d["is_low_bidder"] = pd.Series(pd.NA, index=d.index, dtype="boolean")
    d["award_basis"] = ""
    d["price_basis"] = "all_bids"
    d["letting_id"] = d.src_file
    ap = os.path.join(CLEAN, "municipal_award_sheets.csv")
    if os.path.exists(ap):
        aw = pd.read_csv(ap, encoding="utf-8-sig", low_memory=False)
        aw = aw[["src_file", "src_sheet", "award_basis", "winner",
                 "comparable", "letting_id"]].rename(
                     columns={"letting_id": "letting_id_aw"})
        d = d.merge(aw, on=["src_file", "src_sheet"], how="left",
                    suffixes=("", "_aw"))
        d["award_basis"] = d.award_basis_aw.fillna("")
        d = d.drop(columns=[c for c in ("award_basis_aw",) if c in d.columns])
        wk = bidder_identity.normalise_series(d.winner.fillna(""))
        bk = bidder_identity.normalise_series(d.bidder.fillna(""))
        decided = d.winner.fillna("") != ""
        d.loc[decided, "is_low_bidder"] = (wk == bk)[decided]
        # An engineer estimate is not a bidder and never won anything.
        d.loc[d.is_engineer_estimate, "is_low_bidder"] = pd.NA
        # A letting whose bidders are not pricing the same job yields no
        # comparable price, so it is marked here rather than silently averaged.
        bad = d.comparable.fillna("true").astype(str).str.lower() == "false"
        d.loc[bad, "price_basis"] = "uneven_proposal"
        # THE LETTING, not the file.  src_file was standing in for "one bid
        # opening" and on 20 of 435 city files it is not: a development
        # committee packet carries up to 6 separate lettings, and a tab too
        # wide for the page splits one letting across 8 sheets.  6.2% of city
        # rows sat in a fused key.  It mattered twice over -- the two-stage
        # median pooled two different projects as one, and `n_bidders`, counted
        # per file, read 18 for Briar Hill's 8-bidder letting and so priced it
        # from the wrong competition class.  award_identity reconstructs the
        # letting; n_bidders below is counted on it.
        d["letting_id"] = d.letting_id_aw.fillna(d.src_file)
        d = d.drop(columns=["winner", "comparable", "letting_id_aw"])
        print("   award: %d of %d city rows tagged win/lose, %d winning, "
              "%d rows from non-comparable lettings"
              % (int(d.is_low_bidder.notna().sum()), len(d),
                 int((d.is_low_bidder == True).sum()), int(bad.sum())))

    # n_bidders counts DISTINCT CONTRACTORS IN ONE LETTING, on canonical names.
    # Two spellings of one firm would otherwise read as two bidders and move
    # that letting into a more competitive class -- and the discount is the
    # whole second stage of the estimate.  A bidder cell holding only header
    # text ("Bid Amount", "Item 15", "Low Bidder") is a failed parse, not a
    # bidder, and normalise_series returns "" for it so nunique skips it.
    bids = d[~d.is_engineer_estimate]
    nb = (bids.assign(_b=bidder_identity.normalise_series(bids.bidder))
          .replace({"_b": {"": np.nan}})
          .groupby("letting_id")["_b"].nunique().rename("n_bidders"))
    if "n_bidders" in d.columns:
        d = d.drop(columns=["n_bidders"])
    d = d.merge(nb, left_on="letting_id", right_index=True, how="left")

    return pd.DataFrame({
        "source": "city_bidtab",
        "price_basis": d.price_basis,
        "award_basis": d.award_basis,
        # PROVENANCE, carried not invented.  line_items.csv has source_set, but
        # this explicit DataFrame({...}) used to omit it, so the column was
        # silently discarded here and master_panel.csv was written without any
        # way to tell the company's files from the public ones -- while `source`
        # reads 'city_bidtab' for BOTH.  Missing defaults to "internal" because
        # withholding a public row from training costs a row, whereas admitting
        # a company row destroys the validity of the test set.
        "source_set": d.source_set.fillna("internal").replace("", "internal"),
        "owner": d.owner.fillna("internal").replace("", "internal"),
        # the reconstructed letting, not the file (see above)
        "project_key": d.letting_id,
        "bid_date": d.bid_date,
        # Only a date read from the bid-opening/closing line is precise. A
        # council-agenda date lands weeks late, and a solicitation number gives
        # a FISCAL year that can be a year off. Escalation work must use the
        # precise ones only, or the index measures filing conventions.
        # `bid_open_or_due_sourced` counts as precise too: it is a date read off
        # the document body by hand and recorded in
        # data/external/_sourced_bid_dates.csv, which is the same standard as the
        # automatic extraction, not a weaker one.  Admitting it ENLARGES the
        # index's usable sample, where the agenda and bid-number tiers stay out.
        # `bid_open_table` (parser round 3) is that same opening line, read on
        # the table's own page of a packet that bundles several lettings.
        "date_precision": np.where(
            d.get("bid_date_source", pd.Series("", index=d.index))
            .fillna("").isin(["bid_open_or_due", "bid_open_or_due_sourced", "bid_open_table"]),
            "precise", "approx"),
        "item_no": d.item_no,
        "description": d.description,
        "desc_norm": d.desc_norm,
        "item_family": d.item_family,
        "size_in": d.size_in,
        # MATERIAL, which this DataFrame({...}) used to omit.  line_items.csv
        # carries it for 4,324 rows -- PVC 2,259, RCP 973, C900 338, SDR 26
        # 277, HDPE 241, ductile iron 158, CMP 78 -- and the panel had it empty
        # in all 706,841, so it was parsed and then thrown away.  Same shape of
        # bug as the dropped source_set and is_low_bidder: a column absent from
        # this literal disappears with no error.  It matters because README
        # rule 10 is exactly this -- concrete riprap $624/CY against stone
        # $242/CY, 2.6x -- so a family median that mixes materials is mixing
        # two prices.
        "material": d.get("material", pd.Series("", index=d.index)).fillna(""),
        "work_type": d.work_type,
        "unit": d.unit,
        "quantity": d.quantity,
        "bidder": d.bidder,
        "is_engineer_estimate": d.is_engineer_estimate,
        "is_low_bidder": d.is_low_bidder,
        "n_bidders": d.n_bidders.fillna(0),
        "unit_price": d.unit_price,
        # Where the row's text came from: "text_layer", or "ocr" for a scan
        # read by parse_ocr_sidecars.py (ocr_check says which identity the
        # row passed).  Carried explicitly because, as the comments above show,
        # any column missing from this literal vanishes without an error.
        "text_source": d.get("text_source", pd.Series("", index=d.index))
                        .fillna("").replace("", "text_layer"),
        "ocr_check": d.get("ocr_check", pd.Series("", index=d.index)).fillna(""),
    })


def load_garland():
    p = os.path.join(CLEAN, "garland_item_prices.csv")
    if not os.path.exists(p):
        return pd.DataFrame()
    d = pd.read_csv(p, encoding="utf-8-sig", low_memory=False)
    for c in ("quantity", "unit_price", "size_in"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d[(d.unit_price > 0) & (d.ext_mismatch != "Y")]
    return pd.DataFrame({
        "source": "garland_avg",
        # One contract price per project: already the competitive OUTCOME, so it
        # must never have a competition discount applied on top of it.
        "price_basis": "contract_price",
        "work_type": "",
        # declared, not left to the concat (see load_city)
        "material": "",
        # one awarded contract price per project, as published
        "award_basis": "published_contract",
        "date_precision": "precise",   # printed per project row in the report
        "source_set": "external",      # Garland's published annual report
        "owner": "garland",
        "project_key": d.project_name.fillna("") + " | " + d.bid_date.fillna(""),
        "bid_date": d.bid_date,
        "item_no": d.item_no,
        "description": d.description,
        "desc_norm": d.desc_norm,
        "item_family": d.item_family,
        "size_in": d.size_in,
        "unit": d.unit,
        "quantity": d.quantity,
        "bidder": "(contract)",
        "is_engineer_estimate": False,
        "is_low_bidder": pd.Series(True, index=d.index, dtype="boolean"),
        "n_bidders": np.nan,
        "unit_price": d.unit_price,
    })


def size_bucket(v):
    if pd.isna(v):
        return ""
    for lo, hi in [(0, 6), (6, 9), (9, 13), (13, 19), (19, 25), (25, 37), (37, 1e9)]:
        if lo <= v < hi:
            return "%g-%g in" % (lo, hi) if hi < 1e9 else "37+ in"
    return ""


def main():
    parts = [p for p in (load_city(), load_garland()) if len(p)]
    m = pd.concat(parts, ignore_index=True)
    # bid_date arrives as str from some sources and NaN from others; a mixed
    # column breaks min/max, so normalise to a plain string once here.
    m["bid_date"] = m.bid_date.fillna("").astype(str).str.slice(0, 10)

    # One contractor, one identity -- across both sources, resolved once here
    # so the two cannot disagree.  `bidder` keeps the spelling as printed (it is
    # the evidence); `bidder_norm` is what any per-bidder grouping should use.
    # Empty means the cell held only column-header text.
    m["bidder_norm"] = bidder_identity.normalise_series(m.bidder)
    # What KIND of price each number is.  `price_basis` is already taken and
    # means something else (all_bids / contract_price / trimmed_mean), so this
    # is its own column.  Annual service contracts are tabulated on the same
    # forms as construction and reach the same pool: see data_intake/rate_kind.py for
    # the measured cases and for why the damage is contained today.
    m["rate_kind"] = rate_kind.classify_frame(m.description, m.unit)
    m["n_bidders"] = pd.to_numeric(m.n_bidders, errors="coerce")
    m["competition_class"] = m.n_bidders.map(
        lambda n: classify(int(n)) if pd.notna(n) and n > 0 else "unknown")
    m.loc[m.source == "garland_avg", "competition_class"] = "unknown"
    m["year"] = m.bid_date.astype(str).str[:4]
    m["size_bucket"] = m.size_in.map(size_bucket)
    # An item is one wording of one owner: the cities have only free text, and
    # wording differs from city to city.
    m["item_key"] = (m.source.astype(str) + "|" + m.owner.astype(str) + "|"
                     + m.desc_norm.astype(str))

    say("# Master panel")
    say()
    say("## 1. Data overview")
    say()
    g = (m.groupby(["source", "price_basis"])
         .agg(rows=("unit_price", "size"), projects=("project_key", "nunique"),
              items=("desc_norm", "nunique"), bidders=("bidder", "nunique"),
              first=("bid_date", lambda s: min([x for x in s if x] or [""])),
              last=("bid_date", lambda s: max([x for x in s if x] or [""]))).reset_index())
    say(md(g))
    say()
    say(f"Total: **{len(m):,}** unit-price observations, **{m.project_key.nunique():,}** projects, "
        f"**{m.bidder.nunique():,}** contractors.")
    say()
    say("## 2. Competition-intensity classes (they decide which prices can be trusted)")
    say()
    cc = (m[~m.is_engineer_estimate].groupby("competition_class")
          .agg(rows=("unit_price", "size"), projects=("project_key", "nunique"))
          .reindex(["competitive", "thin", "sole", "unknown"]).reset_index())
    say(md(cc))
    say()
    say("Only `competitive` (>=3 bidders) prices a line. `sole` is a single-bidder price; `unknown` "
        "means the source data has no bidder structure (the Garland average-price table).")
    say()

    # ---- is this project even construction? ------------------------------
    # Collin County's bid-tab folder is largely goods and services (plumbing
    # hourly rates, trucks, software subscriptions) and most of those files are
    # named only by a number, so the title tells us nothing. Judge by CONTENT:
    # a construction tab prices work in SY/CY/LF/TON/SF/STA under a recognised
    # construction family; a services contract prices hours and licences.
    # The signal is the ITEM FAMILY, not the unit: maintenance, striping and
    # signal work is genuine construction priced per EA / DAY / MO, so a gate on
    # engineering units (SY/CY/LF) would throw it out. What actually separates a
    # services contract is that almost none of its items resolve to a
    # construction family at all -- hourly rates, software licences and
    # vehicles all land in `other`.
    m["constr_row"] = (~m.item_family.isin(["other", ""])).astype(float)
    share = m.groupby("project_key")["constr_row"].mean().rename("constr_share")
    m = m.merge(share, left_on="project_key", right_index=True, how="left")
    m["project_kind"] = np.where(m.constr_share >= 0.50, "construction",
                                 np.where(m.constr_share >= 0.25, "mixed",
                                          "non_construction"))
    m.to_csv(os.path.join(CLEAN, "master_panel.csv"), index=False, encoding="utf-8-sig")

    pk = m.drop_duplicates("project_key")
    say("## 3. Project-kind screening (by content, not by title)")
    say()
    say(md(pk.groupby("project_kind").agg(projects=("project_key", "size")).reset_index(),
           fmt="%.0f"))
    say()
    say("Criterion: the share of rows in a project that "
        "**fall into a recognised construction item family** (>=50% construction, 25~50% mixed).")
    say()
    say("This step is necessary. Most of the Collin County files are named only by a number, so the "
        "title does not show what is being bought, but the content is plumbing hourly rates, trucks "
        "and software subscriptions. Mesquite has Allison transmissions and steel purchases. "
        "Mixed into the construction prices, these would contaminate items with the same unit.")
    say()
    nonc = pk[pk.project_kind == "non_construction"]
    if len(nonc):
        say(f"The **{len(nonc)}** excluded non-construction projects, by source:")
        say()
        say(md(nonc.groupby("owner").agg(projects=("project_key", "size"))
               .sort_values("projects", ascending=False).head(8).reset_index(), fmt="%.0f"))
        say()

    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, "master_summary.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n-> data/clean/master_panel.csv")
    print("-> reports/master_summary.md")


if __name__ == "__main__":
    main()
