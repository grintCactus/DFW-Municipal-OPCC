"""The app's only pricing path: the estimator, web/estimate_low_bid.py.

    engine = ProductionEngine(); engine.load()        # once, at startup
    engine.classify([{row_id, description, unit}], bid_date)
    engine.match([{row_id, description, unit}], bid_date)
    engine.estimate({n_bidders | "auto", owner, work_type, bid_date,
                     items: [{row_id, item_no, description, unit, quantity,
                              amount?, amount_pct?}]})

The estimator is imported through web/upstream.py and called exactly as its
own entry point, run_schedule(), calls it: each line gets its description,
desc_norm, unit and quantity, and an `amount` when a person entered one for
it; then

    tab = Tables()                                           # once
    r = estimate(tab, items, n_bidders, bid_date, discount_f)

Nothing here changes a constant or a fitted number of the estimator. The
server reads every line from its raw text on every request. This module checks
the request, suggests the number of bidders, adds the contingencies that are
given as a share and turns the result into JSON the front end can draw. What a
line is, which earlier bids are the same item and what is shown about them is
web/city_engine.py's.

Public lettings of cities only. This module reads data/clean read-only and
adds nothing from any other source.
"""

from __future__ import annotations

import bisect
import collections
import csv
import datetime as _dt
import json
import logging
import math
import os
import re
import resource
import statistics
import subprocess
import sys
import threading
import time
from typing import Any, Dict

import lettings
import upstream                        # puts shared/ on the path
import city_bids
import city_engine
import fixed_numbers
import similar_projects
from same_item_matching.support.ignore_rule import ignored

log = logging.getLogger("ui.engine")

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(WEB_DIR)
CLEAN = os.path.join(ROOT, "data", "clean")
#: Display names of the public lettings, {letting key: "<owner> – <project
#: name>"}, read from each letting's own bid documents (2026-12-11). Optional:
#: a key without an entry keeps its file name. Display only: nothing that
#: prices, matches or tags a letting reads it.
PROJECT_NAMES_FILE = os.path.join(WEB_DIR, "project_names.json")

#: Words the client may not send. The OPCC / engineer's estimate is a
#: backtest baseline, never an input (app.py answers 400).
FORBIDDEN_INPUTS = ("opcc", "opcc_total", "engineer_estimate",
                    "engineers_estimate", "ee", "our_estimate",
                    "target_price", "budget")

WORK_TYPE_LABELS = {
    "pavement": "Pavement", "drainage": "Drainage",
    "erosion": "Creek erosion / streambank", "utility": "Water / sewer",
    "sidewalk": "Sidewalk / trail", "traffic": "Traffic",
    "building_other": "Building / other structure",
    "materials_supply": "Materials supply", "other": "Other",
}
# Readable owner names for ids the generic title-casing gets wrong.
OWNER_NAMES = {
    "carrolltontx": "Carrollton", "cityofkeller": "Keller",
    "cityoflewisville": "Lewisville", "farmersbranch": "Farmers Branch",
    "nrhtx": "North Richland Hills", "mckinney": "McKinney",
    "fortworth": "Fort Worth", "littleelm": "Little Elm", "desoto": "DeSoto",
    "trwd": "Tarrant Regional Water District", "kaufman_city": "Kaufman",
}
ESTIMATOR = "web/estimate_low_bid.py"
ESTIMATOR_FILES = (ESTIMATOR, "web/city_estimate.py", "web/city_line_price.py",
                   "web/fixed_numbers.py", "shared/city_bids.py",
                   "shared/parse_bidtabs.py",
                   "shared/same_item_matching/matching.py")

#: Safety caps on what one request may carry. A description is cut to
#: MAX_DESC_CHARS (real bid-form wordings are a few hundred characters at
#: most).
MAX_DESC_CHARS = 1000
MAX_LINES = 2000
# Far beyond any engineering quantity or amount; keeps products, totals and
# reference weights safely within finite floating-point arithmetic.
MAX_INPUT_NUMBER = 1e100


class EngineNotReady(RuntimeError):
    """The tables are still loading (or failed to)."""


class BadRequest(ValueError):
    """The request is malformed or not allowed; the API answers 400."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _f(v, default=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def _iso_date(s):
    """'YYYY-MM-DD' or None."""
    s = str(s or "").strip()[:10]
    try:
        return _dt.date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _mtime(path):
    try:
        return _dt.datetime.fromtimestamp(os.path.getmtime(path)).strftime(
            "%Y-%m-%d %H:%M")
    except OSError:
        return None


def rss_mb():
    """(current RSS, peak RSS) of this process in MB."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak = peak / 1e6 if sys.platform == "darwin" else peak / 1e3
    cur = None
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())],
                             capture_output=True, text=True, timeout=5)
        cur = int(out.stdout.strip()) / 1e3
    except Exception:  # noqa: BLE001
        pass
    return cur, peak


def owner_name(oid):
    """The owner's display name, one per city: "legistar/coppell" and
    "coppell" are both "Coppell" (two document sources of one owner)."""
    oid = str(oid or "")
    slug = oid.split("/", 1)[1] if oid.startswith("legistar/") else oid
    return OWNER_NAMES.get(slug) or slug.replace("_", " ").title()


def _norm_name(x):
    return re.sub(r"[^a-z0-9]+", "", str(x or "").lower())


def work_type_label(w):
    w = str(w or "")
    if not w:
        return "(not given)"
    return WORK_TYPE_LABELS.get(w) or w.replace("_", " ").title()


_PROJECT_NAMES = None


def project_names():
    """{letting key: display name} from PROJECT_NAMES_FILE; {} when the file
    is absent or unreadable."""
    global _PROJECT_NAMES
    if _PROJECT_NAMES is None:
        try:
            with open(PROJECT_NAMES_FILE, encoding="utf-8") as fh:
                d = json.load(fh)
            _PROJECT_NAMES = {str(k): str(v).strip() for k, v in d.items()
                              if str(v or "").strip()}
        except (OSError, ValueError, AttributeError):
            _PROJECT_NAMES = {}
    return _PROJECT_NAMES


def project_title(pk):
    """A readable name for a letting key: its project name ("<owner> –
    <project name>") when PROJECT_NAMES_FILE has one, else the public file
    name it came from."""
    pk = str(pk or "")
    name = project_names().get(pk)
    if name:
        return name
    base = pk.split("::")[0].rsplit("/", 1)[-1]
    base = re.sub(r"(\.(pdf|xlsx|xlsm|xls|csv|txt|zip))+$", "", base,
                  flags=re.I)
    base = re.sub(r"^\d{4}-\d{2}(-\d{2})?_", "", base)
    return re.sub(r"\s+", " ", base.replace("_", " ")).strip() or pk


def _E():
    if not upstream.ESTIMATOR_AVAILABLE:
        raise EngineNotReady("web/estimate_low_bid.py did not import: %s"
                             % upstream.ESTIMATOR_ERROR)
    return upstream.estimator


# ---------------------------------------------------------------------------
# owner-set money and contingencies
# ---------------------------------------------------------------------------

#: Lines worded as the owner's money ("Owner's reserve", "owner directed
#: work"), beside the allowances that the matching leaves out
#: (ignore_rule.ignored), but not owner-FURNISHED material, which bidders
#: still price to install.
OWNER_SET_RE = re.compile(
    r"\bowner(?:'?s)?\b(?!\s*-?\s*(?:furnished|supplied|provided))", re.I)
ALLOWANCE_MISSING = ("Allowance amount missing — enter it from the bid "
                     "form; a historical price is not meaningful for an "
                     "allowance")


def owner_set_like(unit, description):
    """A line that is very likely owner-set money (an allowance the owner
    writes into the bid form), whose amount should be entered, not
    estimated."""
    return ignored(description, unit) == "allowance" or bool(
        OWNER_SET_RE.search(description or ""))


#: A contingency sits BELOW the subtotal (user, 2026-11-21: "first the
#: subtotal, then the contingency below it, then the total"): owner-set money
#: worded as a contingency on a lump sum (LS, an allowance unit, no unit, one
#: EA), or any owner-set line given as a share of the other lines. A
#: "contingency item" measured in SY, CY, TON ... is a bid item bidders price
#: and stays in the subtotal. The page uses the same rule (app.js
#: isContingencyResult / shareOrContingency, via `below_subtotal`).
CONTINGENCY_WORD = re.compile(r"contingenc", re.I)
LUMP_UNIT = re.compile(r"^(?:|LS|L\.?\s*S\.?|L/S|LUMP(?:\s*SUM)?|ALLOW(?:ANCE)?"
                       r"|ALW|ALLW|DOL|\$)$", re.I)


def lump_like(unit, quantity) -> bool:
    u = str(unit or "").strip()
    return bool(LUMP_UNIT.match(u)) or (
        u.upper() in ("EA", "EACH") and not ((quantity or 0) > 1))


def contingency_worded(description, unit, quantity) -> bool:
    return bool(CONTINGENCY_WORD.search(description or "")) and \
        lump_like(unit, quantity)


def split_contingency(value, fixed, share):
    """(subtotal, contingency) of a headline figure that carries contingency
    lines below its subtotal: `fixed` dollars at face value plus `share` (a
    fraction) of the subtotal, so value = subtotal x (1 + share) + fixed.
    Exact for P50 by construction (_run prices a share on the subtotal). P80
    and the ranges are multiples of P50 in the estimator, so a share stays
    that share of their subtotal; a fixed amount stays at face value and the
    subtotal is the rest."""
    if value is None:
        return None, None
    sub = (value - fixed) / (1.0 + share)
    return sub, value - sub


# ---------------------------------------------------------------------------
# a printed cap on mobilization
# ---------------------------------------------------------------------------
# A mobilization line may print a cap ("5% Max", "Max 5% of Total Bid", "not
# to exceed 5%", "(5% max)"). The page offers the cap as a quick pick,
# computed live from the user's other amounts. Read from the line's
# description as written (desc_norm drops "%").
_PCT = r"(\d{1,2}(?:\.\d{1,2})?)\s*(?:%|percent\b|pct\b)"
_CAP_RES = (
    re.compile(_PCT + r"\s*\)?\s*(?:max(?:imum)?\b\.?|cap\b)", re.I),
    re.compile(r"\b(?:max(?:imum)?\.?|not\s+to\s+exceed|nte|n\.t\.e\.?|up\s+to|"
               r"no\s+more\s+than|limited\s+to|cap(?:ped)?\s+at)\s*(?:of\s+)?\(?\s*"
               + _PCT, re.I),
)
_CAP_REST = re.compile(r"\bof\s+(?:the\s+)?(?:rest|remaining|remainder|"
                       r"(?:all\s+)?other\s+(?:bid\s+)?items)\b", re.I)


def printed_cap(description):
    """{"pct": 0.05, "basis": "total" | "rest", "text": "5%"} when the line
    prints a cap, else None. "of the rest" (or the remaining / other items)
    makes the cap a share of the other items; otherwise it is a share of the
    total bid / contract."""
    s = str(description or "")
    for rx in _CAP_RES:
        m = rx.search(s)
        if m:
            pct = float(m.group(1))
            if not 0 < pct < 50:
                return None
            return {"pct": pct / 100.0,
                    "basis": "rest" if _CAP_REST.search(s) else "total",
                    "text": ("%g%%" % pct)}
    return None


# ---------------------------------------------------------------------------
# the earlier lettings
# ---------------------------------------------------------------------------

class PanelIndex:
    """What the page shows of an earlier letting beside its prices, from the
    same public bids that price the lines (city_bids.read):

      totals        letting -> every bidder's total, sorted
      winner_total  letting -> the total of the bidder who got the job
      unit_total    letting -> the middle bidder's total without lump sums
                    and allowances
      rawdesc       (letting, wording) -> the description as printed
      lettings      the lettings behind the number of bidders and the lists
                    of owners and work types (city_bids.lettings)
      meta          letting -> its name and source page (project_metadata
                    .csv, public files only)"""

    def __init__(self, tab):
        totals = city_bids.totals(tab.quotes)
        self.lettings = city_bids.lettings(tab.quotes, tab.dates, totals)
        self.totals = {pk: sorted(v.values()) for pk, v in totals.items()}
        self.unit_total = {
            pk: statistics.median(v.values()) for pk, v in city_bids.totals(
                x for x in tab.quotes if not ignored(x.text, x.unit)).items()}
        won = collections.defaultdict(float)
        self.rawdesc = {}
        for x in tab.quotes:
            self.rawdesc.setdefault((x.project, x.wording), x.text)
            if x.low and x.quantity and x.quantity > 0:
                won[x.project] += x.quantity * x.price
        self.winner_total = dict(won)
        self.meta = self._metadata(set(self.totals))

    @staticmethod
    def _metadata(keys):
        meta = {}
        try:
            with open(os.path.join(CLEAN, "project_metadata.csv"),
                      encoding="utf-8-sig", newline="") as fh:
                for r in csv.DictReader(fh):
                    sf = r.get("src_file") or ""
                    if not sf.startswith("external/"):
                        continue
                    meta[sf] = {"title": (r.get("project_title") or "").strip(),
                                "url": (r.get("url") or "").strip(),
                                "source_group": r.get("source_group") or ""}
        except OSError:
            pass
        files = {pk: pk.split("::")[0] for pk in keys}
        return {pk: meta[f] for pk, f in files.items() if f in meta}


# Expected bidders: rule N1.
N1_MIN = 10
N1_DEFAULT = 4
SIZE_EDGES = (5e5, 2e6)
SIZE_LABELS = ("under $0.5M", "$0.5M-2M", "$2M and over")


def size_class(x):
    return bisect.bisect_right(SIZE_EDGES, x or 0.0)


class BidderHistory:
    """How many bidders to expect (rule N1).

    The median number of bidders of earlier lettings (dated strictly before
    the bid date) of the same work type and size class; the first cell with
    >= 10 lettings wins: (work type, size), then (size), then every city
    letting; else 4. Rounded half up.

    An earlier letting takes the size class of its median bidder total, the
    schedule being priced that of its own lines before the discount plus the
    amounts that were entered (market_total + fixed_total of the estimate,
    which the number of bidders does not enter). suggest() also returns the
    cell's bidder counts ("counts"; [4] for the default): with no count given,
    the competition discount is the expected one over them
    (estimate_low_bid.expected_discount).
    """

    def __init__(self, lettings_):
        """lettings_: [city_bids.Letting]"""
        self.H = sorted((x.date, x.project, x.bidders, x.work_type or "",
                         size_class(x.total)) for x in lettings_ if x.total > 0)
        self.dates = [h[0] for h in self.H]

    def suggest(self, work_type, total, date):
        """The number of bidders for a schedule of `work_type` whose own total
        is `total`, bid on `date`."""
        D = _iso_date(date) or _dt.date.today().isoformat()
        prior = self.H[:bisect.bisect_left(self.dates, D)]
        w, s = work_type or "", size_class(total)
        out = {"rule": "N1", "before": D, "size_total": total,
               "size_class": SIZE_LABELS[s], "work_type": w,
               "note": "History sized by each earlier letting's median bidder "
                       "total."}
        cells = [
            ("work type, size",
             "city / county jobs with work type '%s' and size %s"
             % (work_type_label(w) if w else "(blank)", SIZE_LABELS[s]),
             [h[2] for h in prior if h[3] == w and h[4] == s]),
            ("size", "city / county jobs of size %s" % SIZE_LABELS[s],
             [h[2] for h in prior if h[4] == s]),
            ("all", "city / county jobs of any size", [h[2] for h in prior]),
        ]
        for key, label, v in cells:
            if len(v) >= N1_MIN:
                m = statistics.median(v)
                return dict(out, n=int(math.floor(m + 0.5)), cell=key,
                            cell_label=label, history_lettings=len(v),
                            median=m, counts=v)
        return dict(out, n=N1_DEFAULT, cell="default", counts=[N1_DEFAULT],
                    cell_label="fewer than %d similar earlier jobs" % N1_MIN,
                    history_lettings=0, median=None)


# ---------------------------------------------------------------------------
# the engine
# ---------------------------------------------------------------------------

# The lines that carry much of the money on almost no evidence are named in
# the result's alerts.
THIN_HEAVY_SHARE = 0.15          # of the expected low bid, before
THIN_HEAVY_MAX_PROJECTS = 3      # fewer earlier projects than this


class ProductionEngine:
    """Tables loaded once and reused; every estimate goes through
    estimate_low_bid.estimate()."""

    def __init__(self):
        self._lock = threading.RLock()
        self.tab = None
        self.panel = None
        self.history = None
        #: what a line is and the earlier bids behind it (web/city_engine.py)
        self.city = city_engine.CityEngine(self)
        #: public source pages and local copies of the lettings shown
        self.sources = lettings.SourceLinks()
        #: full bid tabulations, read from master_panel on demand
        self.tabs = lettings.LettingTabs()
        self.state = {"ready": False, "loading": False, "error": "",
                      "step": "", "started": None, "load_s": None,
                      "rss_mb": None, "peak_rss_mb": None}
        self.info: Dict[str, Any] = {}
        self._owners: list = []
        self._work_types: list = []

    # -- loading ------------------------------------------------------------
    def load(self, ask_model=True):
        """Read the public city bids once, with the library of same items and
        the lists made from them. Safe to call from a background thread.
        ask_model False: DeepSeek is not asked, and a line that was not
        compared with earlier bids before is left to the person."""
        with self._lock:
            if self.state["ready"] or self.state["loading"]:
                return self
            self.state.update(loading=True, error="", started=time.time(),
                              step="public city bids")
        try:
            t0 = time.time()
            tab = _E().Tables()
            if tab.missing:
                raise RuntimeError("the bid prices are missing (%s): run deploy/tools/fetch_data.py"
                                   % tab.missing)
            if tab.same_item is not None and not ask_model:
                tab.same_item.model = None
            self.state["step"] = "earlier lettings"
            panel = PanelIndex(tab)
            self.city.index(tab.quotes)
            cur, peak = rss_mb()
            with self._lock:
                self.tab = tab
                self.panel = panel
                self.history = BidderHistory(panel.lettings)
                self._build_lists()
                self.info = self._describe()
                self.state.update(ready=True, loading=False, step="ready",
                                  load_s=round(time.time() - t0, 2),
                                  rss_mb=cur and round(cur),
                                  peak_rss_mb=round(peak))
            log.info("estimator ready: %.1fs, RSS %s MB (peak %.0f MB)",
                     self.state["load_s"], cur and round(cur), peak)
        except Exception as e:  # noqa: BLE001
            log.exception("the estimator failed to load")
            with self._lock:
                self.state.update(ready=False, loading=False,
                                  error="%s: %s" % (type(e).__name__, e))
        return self

    def require(self):
        if not self.state["ready"]:
            raise EngineNotReady(self.state["error"] or
                                 "the estimator is still loading (%s)"
                                 % (self.state["step"] or "starting"))
        return _E()

    def _build_lists(self):
        """The owners and the work types of the earlier lettings."""
        groups = collections.defaultdict(list)
        for o, n in collections.Counter(
                x.owner for x in self.panel.lettings).items():
            groups[_norm_name(owner_name(o))].append((n, o))
        entries = []
        for g in groups.values():      # one entry per owner, however many ids
            g.sort(key=lambda x: (-x[0], x[1]))
            entries.append({"id": g[0][1], "label": owner_name(g[0][1]),
                            "lettings": sum(n for n, _ in g),
                            "ids": sorted(o for _, o in g)})
        self._owners = sorted(entries, key=lambda x: (x["label"].lower(),
                                                      x["id"]))
        self._work_types = [
            {"id": w, "label": work_type_label(w), "lettings": n}
            for w, n in collections.Counter(
                x.work_type for x in self.panel.lettings).most_common() if w]

    def _describe(self):
        md5 = {f: upstream.program_md5(f) for f in ESTIMATOR_FILES}
        return {
            "estimator": {"file": ESTIMATOR, "md5": md5[ESTIMATOR],
                          "md5_short": (md5[ESTIMATOR] or "")[:8],
                          "rule": city_engine.RULE, "md5_all": md5},
            "data": {"clean_dir": CLEAN,
                     "master_panel_mtime": _mtime(
                         os.path.join(CLEAN, "master_panel.csv")),
                     "latest_letting": self.tab.latest,
                     "lettings": len(self.panel.totals)},
            "bidder_history": {"lettings": len(self.history.H)},
        }

    # -- lists for the front end ----------------------------------------------
    def options(self):
        self.require()
        return {
            "owners": self._owners, "work_types": self._work_types,
            "units": sorted(upstream.KNOWN_UNITS),
            "discount": [dict(v, n_bidders=n) for n, v in
                         sorted(fixed_numbers.DISCOUNT.items())],
            "accuracy": self.city.accuracy.schedules(),
            "today": _dt.date.today().isoformat(),
        }

    # -- the takeoff ----------------------------------------------------------
    def classify(self, lines, bid_date=None):
        _E()
        return self.city.classify(lines, _iso_date(bid_date))

    def match(self, lines, bid_date=None, retry=False):
        """The matching of a takeoff with earlier bids: how far it is."""
        self.require()
        return self.city.match(lines, _iso_date(bid_date), retry)

    @staticmethod
    def import_amount(c, file_amount, file_unit_price, quantity):
        """The owner-set amount an uploaded takeoff gives a line: its amount
        / total column, else quantity x its unit-price column -- for an
        owner-set allowance line only. Every other line is estimated, never
        read off the file."""
        if not c.get("owner_set_like"):
            return None
        a = _f(file_amount)
        if a and a > 0:
            return a
        up, q = _f(file_unit_price), _f(quantity)
        if up and up > 0 and q and q > 0:
            return up * q
        return None

    # -- expected bidders -------------------------------------------------------
    def suggest_bidders(self, payload):
        """Rule N1's number of bidders for a schedule: its own total before
        the discount (which the number of bidders does not enter) read off one
        estimate at a placeholder count, then the history cell."""
        self.require()
        q = self._request(dict(payload, n_bidders=N1_DEFAULT))
        with self._lock:
            items, _ = self.build_items(q["raw"])
            r = self._price(items, N1_DEFAULT, q["bid_date"])
            return self._suggest(q, r)

    def _suggest(self, q, r):
        return self.history.suggest(q["work_type"], r["market_total"]
                                    + r["fixed_total"], q["bid_date"])

    # -- the estimate -------------------------------------------------------------
    def _request(self, payload):
        for k in FORBIDDEN_INPUTS:
            if k in payload:
                raise BadRequest(
                    "'%s' is not an accepted input. The OPCC / engineer's "
                    "estimate is neither a target nor a feature of this "
                    "estimate -- it is only a backtest baseline. Feeding it "
                    "in would recycle the very bias the tool exists to "
                    "remove." % k)
        items_in = payload.get("items") or []
        if not isinstance(items_in, list) or not all(
                isinstance(it, dict) for it in items_in):
            # a malformed request is a 400 with a reason, not a 500
            raise BadRequest("items must be a list of objects "
                             "({description, unit, quantity, ...}).")
        raw = [it for it in items_in if it.get("include", True)]
        if not raw:
            raise BadRequest("No line items supplied.")
        if len(raw) > MAX_LINES:
            raise BadRequest("This takeoff has %d lines; the estimate takes up "
                             "to %d at once. Split it into parts."
                             % (len(raw), MAX_LINES))
        row_ids = set()
        for i, it in enumerate(raw, 1):
            row_id = str(it.get("row_id") or "r%d" % i)
            if row_id in row_ids:
                raise BadRequest("Each line must have a different row_id; "
                                 "check line %d." % i)
            row_ids.add(row_id)
            for field in ("quantity", "amount", "amount_pct"):
                value = it.get(field)
                if value is None or value == "":
                    continue
                if isinstance(value, bool):
                    raise BadRequest("Line %d: %s must be a number." % (i, field))
                try:
                    number = float(value)
                except OverflowError:
                    raise BadRequest("Line %d: %s is too large; enter a smaller "
                                     "number." % (i, field))
                except (TypeError, ValueError):
                    continue  # missing or unreadable values keep their flags
                if not math.isfinite(number) or abs(number) > MAX_INPUT_NUMBER:
                    raise BadRequest("Line %d: %s is too large or not finite; "
                                     "enter a smaller number." % (i, field))
        bid_date = _iso_date(payload.get("bid_date"))
        if payload.get("bid_date") and not bid_date:
            raise BadRequest("bid_date must be YYYY-MM-DD, got %r"
                             % payload.get("bid_date"))
        nb = payload.get("n_bidders")
        auto = nb in (None, "", "auto")
        n = None
        if not auto:
            try:
                if isinstance(nb, bool) or (isinstance(nb, float)
                                           and not nb.is_integer()):
                    raise ValueError
                n = int(nb)
            except (TypeError, ValueError, OverflowError):
                raise BadRequest("n_bidders must be a whole number or "
                                 "'auto', got %r" % (nb,))
            if n < 1 or n > 60:
                raise BadRequest("n_bidders must be between 1 and 60")
        # owner / work type: a known id or nothing; what the user typed is
        # kept for the results header and the export
        owner_in = str(payload.get("owner") or "").strip()
        owner_text = str(payload.get("owner_text") or "").strip()
        owner = self.resolve_owner(owner_in or owner_text)
        wt_in = str(payload.get("work_type") or "").strip()
        wt_text = str(payload.get("work_type_text") or "").strip()
        work_type = self.resolve_work_type(wt_in or wt_text)
        return {"raw": raw, "bid_date": bid_date, "n": n, "auto": auto,
                "owner": owner,
                "owner_text": "" if owner else (owner_text or owner_in),
                "work_type": work_type,
                "work_type_text": "" if work_type else (wt_text or wt_in)}

    def resolve_owner(self, text):
        """The owner id for a typed or picked owner name (or id), or "" when
        it is not in the price history."""
        t = _norm_name(text)
        if not t:
            return ""
        for e in self._owners:
            if t == _norm_name(e["label"]) or any(
                    t == _norm_name(i) for i in e["ids"]):
                return e["id"]
        return ""

    def resolve_work_type(self, text):
        """The work type id for a typed or picked one, or "" when it is not in
        the price history."""
        t = _norm_name(text)
        if not t:
            return ""
        for e in self._work_types:
            if t in (_norm_name(e["label"]), _norm_name(e["id"])):
                return e["id"]
        return ""

    def build_items(self, raw):
        """(estimator line dicts, classifications) for the included lines --
        the dicts run_schedule() builds from a schedule CSV."""
        items, cls = [], []
        for i, it in enumerate(raw):
            desc = str(it.get("description") or "").strip()[:MAX_DESC_CHARS]
            c = self.city.classify_one(desc, it.get("unit"))
            c["row_id"] = str(it.get("row_id") or "r%d" % (i + 1))
            quantity = _f(it.get("quantity"), 0.0)
            if upstream.takeoff_unit(it.get("unit")) == "100 LF":
                c["bid_form_quantity"] = quantity
                quantity *= 100
                if abs(quantity) > MAX_INPUT_NUMBER:
                    raise BadRequest("Line %s: converted quantity is too large." % c["row_id"])
            elif upstream.unresolved_linear_unit(it.get("unit")):
                raise BadRequest("Line %s has an unconfirmed grouped unit. "
                                 "Confirm its quantity and unit with the engineer "
                                 "or deselect it before estimating." % c["row_id"])
            amount = _f(it.get("amount"))
            # an owner-set line given as a share of the other lines ("Owner's
            # Contingency Allowance" = 10% of the rest), resolved in _run();
            # an entered amount wins over a share
            pct = _f(it.get("amount_pct"))
            pct = pct if (pct is not None and 0 < pct <= 100
                          and not (amount and amount > 0)) else None
            items.append({
                "item_no": str(it.get("item_no") or "").strip(),
                "description": desc,
                "desc_norm": c["desc_norm"],
                "unit": c["unit"],
                "quantity": quantity,
                # what a person entered for the line: taken at face value,
                # without the discount
                "amount": amount if amount and amount > 0 else None,
                "amount_pct": pct,
            })
            cls.append(c)
        return items, cls

    def _price(self, items, n_bidders, date, discount_f=None):
        return _E().estimate(self.tab, items, n_bidders, date, discount_f)

    def _run(self, payload):
        """One estimate, exactly as /api/estimate runs it: (request, items,
        classifications, estimator result, bidders). Call with the lock
        held."""
        E = self.require()
        q = self._request(payload)
        items, cls = self.build_items(q["raw"])
        date = q["bid_date"]
        bidders = {"source": "user", "n": q["n"], "suggestion": None}
        # Owner-set lines given as a share of the other lines are priced on
        # the schedule without them first: amount = share x the SUBTOTAL,
        # that schedule's expected low bid with its owner-set allowances but
        # without another contingency line, which sits below the subtotal
        # too (user, 2026-11-21: subtotal, then contingency, then total).
        # The amount then goes in at face value like any entered owner-set
        # amount, so the estimator (and run_schedule, given the same amount)
        # prices the rest unchanged.
        pct_items = [it for it in items if it["amount_pct"]]
        base_items = [it for it in items if not it["amount_pct"]]
        f = None
        if q["auto"]:
            # the schedule's own total does not depend on the number of
            # bidders: price once at a placeholder count to read it
            sug = self._suggest(q, self._price(base_items, N1_DEFAULT, date))
            bidders = {"source": "rule N1", "n": sug["n"], "suggestion": sug}
            # with no count given, the competition discount is the expected
            # one over the bidder counts of the suggestion's history cell; the
            # default cell keeps the discount of four bidders
            if sug["cell"] != "default":
                f = bidders["discount_f"] = E.expected_discount(sug["counts"])
        if pct_items:
            ra = self._price(base_items, bidders["n"], date, f)
            below = sum(it["amount"] for it in base_items if it["amount"]
                        and contingency_worded(it["description"], it["unit"],
                                               it["quantity"]))
            # P70 / P80 add entered amounts at face value, so a share is taken
            # of each figure's own subtotal
            base, bases = None, {}
            if ra.get("expected_low") is not None:
                base = ra["expected_low"] - below
                bases = {k: ra["expected_low_" + k] - below
                         for k in ("p70", "p80")}
            for it in pct_items:
                if base and base > 0:
                    it["amount"] = round(it["amount_pct"] / 100.0 * base, 2)
                    it["amount_from_pct"] = {"pct": it["amount_pct"],
                                             "base": round(base, 2)}
                    for k, b in bases.items():
                        if b > 0:
                            it["amount_from_pct"]["base_" + k] = b
        r = self._price(items, bidders["n"], date, f)
        for k in ("p70", "p80"):
            if r.get("expected_low_" + k) is None:
                continue
            r["expected_low_" + k] += sum(
                it["amount_from_pct"]["pct"] / 100.0
                * it["amount_from_pct"]["base_" + k] - it["amount"]
                for it in pct_items
                if (it.get("amount_from_pct") or {}).get("base_" + k))
        if not q["auto"]:
            bidders["suggestion"] = self._suggest(q, r)
        return q, items, cls, r, bidders

    def estimate(self, payload):
        self.require()
        t0 = time.time()
        with self._lock:
            out = self._result(*self._run(payload))
        out["elapsed_s"] = round(time.time() - t0, 3)
        return out

    # -- result -> JSON -----------------------------------------------------------
    def _result(self, q, items, cls, r, bidders):
        el = r["expected_low"]
        s50 = self.scale(r)
        lines = [self._line(c, it, t, s50)
                 for c, it, t in zip(cls, items, r["trace"])]
        headline = {
            "p50": el, "p70": r.get("expected_low_p70"),
            "p80": r.get("expected_low_p80"),
            "p70_multiplier": r.get("p70_multiplier"),
            "p80_multiplier": r.get("p80_multiplier"),
            "recommended_basis": "p70",
            "p50_band": r.get("p50_band"), "p80_band": r.get("p80_band"),
            "calibration_n": r.get("calibration_n"),
            "fixed_total": r["fixed_total"], "contingency": None,
        }
        # contingency lines sit below the subtotal: each figure as subtotal
        # + contingency (split_contingency), for the page and the export
        below = [ln for ln in lines if ln["below_subtotal"]]
        if below:
            fixed = sum(ln["amount_p50"] or 0.0 for ln in below
                        if not ln["amount_from_pct"])
            share = sum(ln["amount_from_pct"]["pct"] for ln in below
                        if ln["amount_from_pct"]) / 100.0
            cont = headline["contingency"] = {
                "row_ids": [ln["row_id"] for ln in below],
                "pct": round(100.0 * share, 6) if share else None,
                "fixed": fixed}
            for k in ("p50", "p70", "p80"):
                s, cv = split_contingency(headline[k], fixed, share)
                cont[k] = None if s is None else {"subtotal": s,
                                                   "contingency": cv}
        d = r.get("discount") or {}
        competition = {
            "n_bidders": bidders["n"], "source": bidders["source"],
            "suggestion": bidders["suggestion"],
            "expected_discount": bidders.get("discount_f"),
            "f": d.get("f"), "bin": d.get("bin"),
            "lettings": d.get("lettings"), "p25": d.get("p25"),
            "p75": d.get("p75"), "extrapolated": d.get("extrapolated"),
            "note": d.get("note"), "available": bool(d),
        }
        date = q["bid_date"]
        return {
            "ok": el is not None,
            #: a bid date that the history has reached: only the lettings
            #: before it count
            "as_of": date if date and date <= self.tab.latest else None,
            "inputs": {"owner": q["owner"],
                       "owner_label": (owner_name(q["owner"]) if q["owner"]
                                       else ("%s (not in the price history)"
                                             % q["owner_text"])
                                       if q["owner_text"] else ""),
                       "owner_in_history": bool(q["owner"]),
                       "work_type": q["work_type"],
                       "work_type_label": (work_type_label(q["work_type"])
                                           if q["work_type"] else
                                           ("%s (not in the price history)"
                                            % q["work_type_text"])
                                           if q["work_type_text"] else ""),
                       "work_type_in_history": bool(q["work_type"]),
                       "bid_date": date, "to_year": date[:4] if date else None,
                       "n_bidders": bidders["n"],
                       "bidders_source": bidders["source"]},
            "headline": headline,
            "context": self.city.accuracy.schedules(),
            "alerts": self._alerts(r, lines, competition),
            "warnings": r["warnings"],
            "lines": lines,
            "competition": competition,
            "totals": {"market_total": r["market_total"],
                       "fixed_total": r["fixed_total"],
                       "n_fixed": r["n_fixed"], "n_items": r["n_items"],
                       "priced": r["priced"], "unpriced": r["unpriced"],
                       "scale_to_p50": s50},
            "engine": {"md5": self.info["estimator"]["md5"],
                       "rule": city_engine.RULE,
                       "data": self.info["data"]["master_panel_mtime"],
                       "latest_letting": self.tab.latest},
        }

    @staticmethod
    def scale(r):
        """What brings a line's price to P50: the competition discount."""
        if r["expected_low"] is None or not r["market_total"] > 0:
            return None
        return (r["expected_low"] - r["fixed_total"]) / r["market_total"]

    @staticmethod
    def _alerts(r, lines, comp):
        """What the reader must not miss, decided on the result's keys (the
        estimator's own warnings follow verbatim, as notes). Each alert is
        short (user, 2026-11-21: "shorter and clearer"): a `title` (what is
        wrong, one sentence), an `action` (what to do) and `items` (the lines
        it is about); `text` joins them for the exports."""
        out = []
        el = r["expected_low"]

        def name(ln):
            return (ln["description"] or ln["item_no"] or "a line")[:60]

        def add(level, code, title, action="", items=(), **kw):
            items = list(items)
            text = " ".join(x for x in (title, action) if x)
            if items:
                text += " " + "; ".join(items[:6]) + ("; ..." if len(items) > 6 else "") + "."
            out.append(dict({"level": level, "code": code, "title": title,
                             "action": action, "items": items[:6],
                             "more": max(0, len(items) - 6), "text": text}, **kw))

        if el is None:
            add("severe", "no_estimate",
                "No estimate: not a single line could be priced.")
        # one alert for the lines the model leaves to you; the page names only
        # the ones still without your price (`rows`)
        yp = [ln for ln in lines if ln["status"] == "unpriced"]
        if yp and el is not None:
            add("caution", "your_price",
                "%d line%s left to your price: the model does not price %s."
                % (len(yp), " is" if len(yp) == 1 else "s are",
                   "it" if len(yp) == 1 else "them"),
                "Enter your price in Pricing inputs or the OPCC worksheet.",
                [name(ln) for ln in yp], rows=[ln["row_id"] for ln in yp])
        al = [ln for ln in lines if ln["amount_missing"]]
        if al:
            add("severe", "allowance_missing",
                "%d owner-set allowance%s no amount, so the totals are too low."
                % (len(al), " has" if len(al) == 1 else "s have"),
                "Enter the amount from the bid form under Project details.",
                [name(ln) for ln in al], placement="above_headline")
        if el:
            heavy = sorted(
                [ln for ln in lines if ln["status"] == "priced"
                 and (ln["amount_p50"] or 0) >= THIN_HEAVY_SHARE * el
                 and 0 < ln["n_projects"] < THIN_HEAVY_MAX_PROJECTS],
                key=lambda ln: -(ln["amount_p50"] or 0))
            if heavy:
                share = sum(ln["amount_p50"] for ln in heavy) / el
                add("caution", "thin_heavy_lines",
                    "%d big line%s on only 1–%d past jobs (%.0f%% of the "
                    "expected low bid)." % (len(heavy), " rests" if len(heavy) == 1
                                            else "s rest",
                                            THIN_HEAVY_MAX_PROJECTS - 1,
                                            100 * share),
                    "Check %s references." % ("its" if len(heavy) == 1 else "their"),
                    ["%s — %s, %d past job%s" % (
                        name(ln), "${:,.0f}".format(ln["amount_p50"]),
                        ln["n_projects"], "" if ln["n_projects"] == 1 else "s")
                     for ln in heavy])
        if comp["extrapolated"]:
            add("info", "bin_extrapolated",
                "No past jobs with exactly %s bidders; the nearest count (%s) "
                "was used for the competition discount." % (comp["n_bidders"],
                                                            comp["bin"]))
        return out

    @staticmethod
    def line_status(t, it):
        """priced | owner_set (an amount was entered) | unpriced (a person
        prices it)"""
        if t.get("fixed_amount"):
            return "owner_set"
        return "priced" if t["price"] and it["quantity"] > 0 else "unpriced"

    def _line(self, c, it, t, s50):
        status = self.line_status(t, it)
        priced = status == "priced"
        unit_p50 = amount_p50 = None
        if priced and s50 is not None:
            unit_p50 = t["price"] * s50
            amount_p50 = t["price"] * it["quantity"] * s50
        elif status == "owner_set":
            amount_p50 = t["fixed_amount"]
        basis, warns = self.city.basis(t, c, status, it)
        return {
            "row_id": c["row_id"], "item_no": it["item_no"],
            **({"bid_form_unit": c["bid_form_unit"],
                "bid_form_quantity": c["bid_form_quantity"]}
               if "bid_form_unit" in c else {}),
            "description": it["description"], "unit": it["unit"],
            "quantity": it["quantity"],
            "mobilization": c["mobilization"],
            "owner_set_like": c["owner_set_like"],
            # an owner-set-like line without an amount
            "amount_missing": status != "owner_set" and c["owner_set_like"],
            "status": status,
            "market_unit_price": t["price"] if priced else None,
            "unit_price_p50": unit_p50, "amount_p50": amount_p50,
            "fixed_amount": t.get("fixed_amount"),
            "amount_from_pct": it.get("amount_from_pct"),
            # a contingency: shown below the subtotal, not among the items
            "below_subtotal": status == "owner_set" and bool(
                it.get("amount_from_pct") or contingency_worded(
                    it["description"], it["unit"], it["quantity"])),
            "basis": basis, "why": t["why"], "n_projects": t["n_projects"],
            "accuracy": self.city.accuracy.of_line(status, t["n_projects"]),
            "warnings": warns,
            # a printed cap on a mobilization line ("5% Max"): the page
            # offers it as a quick pick, computed from the user's amounts
            "printed_cap": (printed_cap(it["description"])
                            if c["mobilization"] else None),
        }

    # -- the references ------------------------------------------------------------
    def references(self, payload, row_id):
        """The earlier projects behind one line of an estimate request (the
        same request /api/estimate takes)."""
        self.require()
        with self._lock:
            q, items, cls, r, _ = self._run(payload)
            for c, it, t in zip(cls, items, r["trace"]):
                if c["row_id"] == str(row_id):
                    return self.city.references(q, c, it, t, self.scale(r))
        raise BadRequest("no included line with row_id %r" % (row_id,))

    def _all_references(self, request):
        """(the request as it was read, every line with its references)"""
        with self._lock:
            q, items, cls, r, _ = self._run(request)
            s50 = self.scale(r)
            return q, [self.city.references(q, c, it, t, s50)
                       for c, it, t in zip(cls, items, r["trace"])]

    def top_references(self, request):
        """Every line's first references (the export's sheet): as many as the
        page lists before "show all"."""
        self.require()
        return [{"row_id": x["row_id"], "item_no": x["item_no"],
                 "description": x["description"], "unit": x["unit"],
                 "status": x["status"],
                 "text": x.get("text") or x.get("derivation"),
                 "references": x["references"][:x["top"]]}
                for x in self._all_references(request)[1]]

    def worksheet_refs(self, request):
        """What the OPCC worksheet shows next to each line: the range of the
        earlier projects' prices at this bid's year and quantity (low / median
        / high, how many), the most recent one, and the projects to pick a
        price from. Read-only: nothing here is stored, and nothing the user
        picks or types ever comes back in. With them come the similar projects,
        which the page shows and no price uses (similar_projects.py)."""
        self.require()
        date = _iso_date(request.get("bid_date"))
        q, lines = self._all_references(request)
        similar = similar_projects.find(lines, self.panel, q["work_type"])
        return {"lines": [self.city.worksheet_line(x) for x in lines],
                "similar": [dict(x, work_type=work_type_label(x["work_type"]))
                            for x in similar],
                "to_year": date[:4] if date else None,
                "note": city_engine.RANGE_NOTE}

    # -- the status block ----------------------------------------------------------
    def status(self):
        return {"state": dict(self.state), "info": self.info,
                "city": self.city.status()}
