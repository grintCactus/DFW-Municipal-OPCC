"""Shows, before anything is sent, that the package (deploy/dfw_package/) does what this checkout does.

    .venv/bin/python deploy/tools/check_package.py [N]         N public lettings as schedules, 60 when not given; some minutes
    .venv/bin/python deploy/tools/check_package.py --passed    whether the package that stands there now has passed (upload.sh asks)

  1  Every file of the package is the one in its MANIFEST.json.
  2  N public lettings are priced as new schedules on their own bid dates, here and in the package, through the page's own
     requests: every number and every text of the estimate, the worksheet, the references and the letting's own tabulation is
     compared. A made-up model (tests/made_up_model.py) compares the lines in both, the same way.
  3  The package prices the known answer (known_answer/check.py).
  4  The online version as a visitor meets it: the access code, a file, the matching, the estimate, the exports, what is off, and
     that each opening of the page keeps what DeepSeek answered for itself.
No question goes to DeepSeek: the online version asks a stand-in on this computer, which knows the known schedule's answers.

The package runs as a copy in a temporary folder, with the Python packages of its requirements.txt and no other. On a Mac it is
also shut in (sandbox-exec), as in the container: it cannot read this checkout, writes nothing in its own folder, only temporary
files, and has no internet. What this cannot show is the image itself; the server builds it and prices the known answer before it
starts.

A text may differ where the checkout's holds a private pattern of this computer (the package has a neutral word there) or a contact
with a bidder's name (cut off in the package), and so may the links to files that only this computer has.
"""
import hashlib
import http.client
import http.server
import importlib.metadata
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(TOOLS))
PACKAGE = os.path.join(REPO, "deploy", "dfw_package")
PASSED = PACKAGE + ".passed"
BY_DESIGN = {"local_path", "local_kind", "elapsed_s", "generated_at", "clean_dir"}


# ---- one program, two places: this part also runs in the copy of the package -------------------------------------------------
def visit(root, schedules):
    """What the page is told about each schedule. root: the folder with web/ and shared/."""
    import types
    sys.modules["folders"] = types.ModuleType("folders")       # tests/folders.py belongs to the checkout; the path is set here
    sys.path[:0] = [os.path.join(root, "web"), os.path.join(root, "shared")]
    import app
    import made_up_model
    assert os.path.realpath(app.__file__) == os.path.realpath(os.path.join(root, "web", "app.py")), app.__file__
    app.ENGINE.load()
    assert app.ENGINE.state["ready"], app.ENGINE.state["error"]
    made_up_model.use(app.ENGINE)

    def ask(path, body=None):
        status, _, reply, _ = app.dispatch("GET" if body is None else "POST", path, {"Content-Type": "application/json"},
                                           json.dumps(body).encode())
        assert status == 200, (path, status, reply[:300])
        return json.loads(reply)
    out = []
    for s in schedules:
        told = {"tabulation": ask("/api/letting?key=" + urllib.parse.quote(s.pop("letting"))),
                "classify": ask("/api/classify", {"bid_date": s["bid_date"], "lines": s["items"]})}
        while True:
            told["match"] = ask("/api/match", {"bid_date": s["bid_date"], "lines": s["items"]})
            if told["match"]["state"] != "reading":
                break
            time.sleep(0.02)
        told["estimate"] = ask("/api/estimate", s)
        told["worksheet"] = ask("/api/worksheet/refs", {"request": s})
        told["references"] = [ask("/api/references", {"request": s, "row_id": x["row_id"]}) for x in s["items"]]
        out.append(told)
    return out


# ---- the schedules -------------------------------------------------------------------------------------------------------------
def schedules(n, neutral):
    """n public lettings since 2021 as new schedules, evenly over the time, from the package's own rows. A letting with a neutral
    word (the pattern) is left out: the checkout knows its owner or its lines by other words."""
    sys.path.insert(0, os.path.join(REPO, "shared"))
    import city_bids
    quotes, dates, _ = city_bids.read(os.path.join(PACKAGE, "data", "clean", "master_panel.csv"))
    lettings = {}
    for q in quotes:
        x = lettings.setdefault(q.project, {"first": q.bidder, "bidders": set(), "lines": {}, "work": q.work_type})
        x["bidders"].add(q.bidder)
        if q.bidder == x["first"] and q.quantity and q.quantity > 0:
            x["lines"][(q.text, q.unit, q.quantity)] = None
    able = sorted((dates[p], p) for p, x in lettings.items() if "2021" <= dates[p] < "2100" and 3 <= len(x["lines"]) <= 150
                  and not neutral.search(" ".join([p, *(text for text, _, _ in x["lines"])])))
    out = []
    for date, p in able[::max(1, len(able) // n)][:n]:
        x = lettings[p]
        out.append({"letting": p, "bid_date": date, "n_bidders": "auto" if len(out) % 2 else len(x["bidders"]),
                    "owner": city_bids.owner_id(p), "work_type": x["work"] or "",
                    "items": [{"row_id": "r%d" % i, "item_no": str(i), "description": text, "unit": unit, "quantity": quantity}
                              for i, (text, unit, quantity) in enumerate(x["lines"], 1)]})
    return out


# ---- the copy of the package, shut in ------------------------------------------------------------------------------------------
class ShutIn:
    """Runs Python programs in a copy of the package."""

    def __init__(self, folder):
        self.folder = os.path.realpath(folder)
        self.root = os.path.join(self.folder, "app")
        shutil.copytree(PACKAGE, self.root)
        tools = os.path.join(self.folder, "tools")
        os.makedirs(tools)
        for file in (os.path.abspath(__file__), os.path.join(REPO, "tests", "made_up_model.py")):
            shutil.copy(file, tools)
        self.tools = tools
        with open(os.path.join(tools, "sitecustomize.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nOUT = %r\n\n\nclass OnlyTheRequired:\n    @staticmethod\n"
                    "    def find_spec(name, path=None, target=None):\n        if name.partition('.')[0] in OUT:\n"
                    "            raise ModuleNotFoundError('%%s is not in requirements.txt' %% name, name=name)\n\n\n"
                    "sys.meta_path.insert(0, OnlyTheRequired)\n" % self.not_required())
        self.rules = []
        if os.path.exists("/usr/bin/sandbox-exec"):
            here = os.path.realpath(REPO)
            self.rules = ["/usr/bin/sandbox-exec", "-p", """(version 1)(allow default)
                (deny file-read* file-write* (subpath "%s"))
                (allow file-read-metadata (literal "%s"))(allow file-read* (subpath "%s"))
                (deny file-write* (subpath "%s"))
                (deny network*)(allow network* (local ip "localhost:*"))(allow network* (remote ip "localhost:*"))"""
                          % (here, here, os.path.join(here, ".venv"), self.root)]

    @staticmethod
    def not_required():
        """The packages of this computer that requirements.txt does not name."""
        plain = lambda name: re.sub(r"[-_.]+", "-", name).lower()
        with open(os.path.join(PACKAGE, "requirements.txt"), encoding="utf-8") as f:
            named = {plain(line.split("==")[0].strip()) for line in f if "==" in line}
        return sorted(module for module, by in importlib.metadata.packages_distributions().items()
                      if not any(plain(d) in named for d in by) and module not in ("pip", "setuptools", "_distutils_hack"))

    def command(self, *words):
        return [*self.rules, sys.executable, "-B", *words]

    def env(self, **more):
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("DEEPSEEK", "DEMO_", "BID", "PYTHON"))}
        return dict(kept, PYTHONPATH=self.tools, PYTHONHASHSEED="0", DEEPSEEK_API_KEY="", **more)


# ---- the comparison ------------------------------------------------------------------------------------------------------------
def differences(here, there, private, where=""):
    """[(where, here, there)] of everything that differs. private(text): it holds a private pattern or a contact."""
    if isinstance(here, dict) and isinstance(there, dict):
        keys = [k for k in {**here, **there} if k not in BY_DESIGN]
        return [d for k in keys for d in differences(here.get(k, "nothing"), there.get(k, "nothing"), private, where + "/" + str(k))]
    if isinstance(here, list) and isinstance(there, list) and len(here) == len(there):
        return [d for i, (a, b) in enumerate(zip(here, there)) for d in differences(a, b, private, "%s/%d" % (where, i))]
    if isinstance(here, float) and isinstance(there, (int, float)) and math.isclose(here, there, rel_tol=1e-9):
        return []
    if here == there or isinstance(here, str) and isinstance(there, str) and private(here):
        return []
    return [(where, here, there)]


def size(x):
    return sum(map(size, x.values())) if isinstance(x, dict) else sum(map(size, x)) if isinstance(x, list) else 1


# ---- the online version --------------------------------------------------------------------------------------------------------
class StandIn:
    """DeepSeek for the online page of the check, on this computer: it answers the questions of the known schedule from the
    answers that the package has, counts them, and takes none without the key of the page's file."""

    def __init__(self, answers, key):
        with open(answers, encoding="utf-8") as f:
            replies = {(r["prompt"], r["question"]): r["reply"] for r in map(json.loads, f)}
        md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
        self.asked, lock = 0, threading.Lock()
        stand_in = self

        class Reply(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                system, question = (m["content"] for m in body["messages"])
                reply = replies.get((md5(body["model"] + "\n" + system), md5(question)))
                with lock:
                    stand_in.asked += 1
                status = 401 if self.headers["Authorization"] != "Bearer " + key else 400 if reply is None else 200
                data = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": reply}}]}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *words):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Reply)
        self.url = "http://127.0.0.1:%d/chat/completions" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def online(box, report):
    """Starts the page of the copy as the server does and visits it."""
    secrets = os.path.join(box.folder, "secrets")
    os.makedirs(secrets)
    for name in ("access_code", "deepseek_api_key"):
        with open(os.path.join(secrets, name), "w", encoding="utf-8") as f:
            f.write("made up for this check\n")
    stand_in = StandIn(os.path.join(box.root, "known_answer", "answers.jsonl"), "made up for this check")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = box.env(BIDEST_PUBLIC="1", PORT=str(port), BIDEST_TMPDIR=box.folder,
                  DEMO_ACCESS_CODE_FILE=os.path.join(secrets, "access_code"),
                  DEEPSEEK_API_KEY_FILE=os.path.join(secrets, "deepseek_api_key"), DEEPSEEK_URL=stand_in.url)
    del env["DEEPSEEK_API_KEY"]                    # the key comes from its file, as on the server
    cookie = {}

    def ask(method, path, body=None, kind="application/json", opening="check-one"):
        """opening: the number of the opening of the page that the request comes from (X-Opening)."""
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        c.request(method, path, json.dumps(body) if isinstance(body, dict) else body,
                  dict(cookie, **{"Content-Type": kind, "X-Opening": opening}))
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, json.loads(data) if "json" in (r.getheader("Content-Type") or "") else data

    def upload(name, data):
        edge = "----check"
        return ask("POST", "/api/takeoff/file", (
            '--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n'
            % (edge, name)).encode() + data + ("\r\n--%s--\r\n" % edge).encode(), "multipart/form-data; boundary=" + edge)[1]["lines"]
    with open(os.path.join(box.folder, "page.log"), "w", encoding="utf-8") as log:
        page = subprocess.Popen(box.command("web/run.py", "--public", "--host", "127.0.0.1"), cwd=box.root, env=env, stdout=log,
                                stderr=subprocess.STDOUT)
        try:
            for _ in range(240):
                try:
                    if ask("GET", "/api/health")[1]["ready"]:
                        break
                except OSError:
                    if page.poll() is not None:
                        return report("the page starts", False)
                time.sleep(0.5)
            report("the page starts and loads its tables", ask("GET", "/api/health")[1]["ready"])
            r, _ = ask("POST", "/api/estimate", {"items": []})
            report("nothing is told without the access code (%d)" % r.status, r.status in (401, 403))
            r, body = ask("GET", "/access")
            report("the access page has the page's name", b"DFW Municipal OPCC" in body)
            r, _ = ask("POST", "/access", "code=made+up+for+this+check&next=/", "application/x-www-form-urlencoded")
            cookie["Cookie"] = (r.getheader("Set-Cookie") or "").split(";")[0]
            r, body = ask("GET", "/")
            report("the code opens the page", r.status == 200 and b"DFW Municipal OPCC" in body and b"DeepSeek" in body)
            r, body = ask("GET", "/api/status")
            report("DeepSeek can be asked with the key from its file", body["city"]["can_read"] and body["public"]["enabled"])
            with open(os.path.join(box.root, "known_answer", "schedule.csv"), "rb") as f:
                lines, date = upload("takeoff.csv", f.read()), "2025-03-10"
            asked = [dict({k: x[k] for k in ("row_id", "description", "unit", "quantity")}, file_amount=x.get("amount"),
                          file_unit_price=x.get("unit_price")) for x in lines]

            def matched(opening):
                """What the page does in one opening: (the matching when it is done, the owner-set amounts, questions sent)"""
                before = stand_in.asked
                amounts = {x["row_id"]: x.get("import_amount") for x in ask(
                    "POST", "/api/classify", {"bid_date": date, "lines": asked}, opening=opening)[1]["lines"]}
                while (match := ask("POST", "/api/match", {"bid_date": date, "lines": asked},
                                    opening=opening)[1])["state"] == "reading":
                    time.sleep(0.2)
                return match, amounts, stand_in.asked - before
            match, amounts, sent = matched("check-one")
            report("the lines of a file are matched (%d of %d, %s; %d questions to DeepSeek)"
                   % (match["ready"], match["total"], match["state"], sent), match["state"] == "ready" and sent > 0)
            again, _, sent_again = matched("check-one")
            report("the same opening of the page does not ask again (%d questions)" % sent_again,
                   again["state"] == "ready" and sent_again == 0)
            other, _, sent_other = matched("check-two")
            report("another opening asks again (%d questions)" % sent_other, other["state"] == "ready" and sent_other == sent)
            request = {"n_bidders": 5, "bid_date": date, "owner": "", "work_type": "", "items": [
                {"row_id": x["row_id"], "item_no": x["item_no"], "description": x["description"], "unit": x["unit"],
                 "quantity": x["quantity"], "amount": amounts[x["row_id"]]} for x in lines]}
            result = ask("POST", "/api/estimate", request)[1]
            with open(os.path.join(box.root, "known_answer", "expected.json"), encoding="utf-8") as f:
                expected = json.load(f)
            report("its estimate is the known answer (P50 %s)" % "{:,.2f}".format(result["headline"]["p50"]), all(
                math.isclose(result["headline"][k.lower()], expected[k], rel_tol=1e-9) for k in ("P50", "P70", "P80")))
            priced = lambda r: sum(x["status"] == "priced" for x in r["lines"])
            unmatched = ask("POST", "/api/estimate", request, opening="check-three")[1]
            report("an opening that has not matched its lines has none of the others' answers (%d of %d lines priced, not %d)"
                   % (priced(unmatched), len(lines), priced(result)), priced(unmatched) < priced(result))
            for kind, start in (("xlsx", b"PK"), ("pdf", b"%PDF")):
                r, body = ask("POST", "/api/worksheet/export/" + kind, {"result": result, "request": request, "worksheet": {
                    "project_name": "Check", "contingency_pct": 10,
                    "lines": [{"row_id": x["row_id"], "src": "you", "your_unit": 10.0} for x in result["lines"]]}})
                report("the OPCC as %s (%d bytes)" % (kind, len(body)), r.status == 200 and len(body) > 5000 and body.startswith(start))
            report("a PDF is read: that OPCC, %d of %d lines" % (len(upload("opcc.pdf", body)), len(lines)),
                   len(upload("opcc.pdf", body)) >= len(lines))
            report("saving on the server is off", ask("GET", "/api/worksheet/list")[0].status == 404)
        finally:
            page.terminate()
            page.wait(20)
            stand_in.server.shutdown()


def md5_of_manifest():
    with open(os.path.join(PACKAGE, "MANIFEST.json"), "rb") as f:
        return hashlib.file_digest(f, "md5").hexdigest()


def main(argv):
    if argv[:1] == ["visit"]:                      # in the copy of the package or here: see visit()
        with open(argv[2], encoding="utf-8") as f:
            out = visit(argv[1], json.load(f))
        with open(argv[3], "w", encoding="utf-8") as f:
            json.dump(out, f)
        return 0
    if argv[:1] == ["--passed"]:
        with open(PASSED, encoding="utf-8") as f:
            return 0 if f.read().strip() == md5_of_manifest() else 1
    n, started, failed = int(argv[0]) if argv else 60, time.time(), []

    def report(what, ok):
        print("%-6s %s" % ("ok" if ok else "FAILED", what), flush=True)
        if not ok:
            failed.append(what)
    sys.path.insert(0, TOOLS)
    import build_package
    import scan_public
    private = lambda text: build_package.CONTACT.search(text) or any(
        kind in scan_public.GATES for kind, _, _ in scan_public.find(text))
    with open(os.path.join(PACKAGE, "MANIFEST.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    report("%d files are those of the manifest, commit %s" % (len(manifest["md5"]), manifest["commit"]),
           build_package.md5s(PACKAGE) == manifest["md5"])
    with tempfile.TemporaryDirectory() as folder:
        box = ShutIn(folder)
        print("       shut in: %s; Python packages that are not there: %d"
              % ("yes" if box.rules else "no, this is not a Mac", len(box.not_required())))
        if box.rules:
            read = subprocess.run(box.command("-c", "open(%r).read()" % os.path.join(REPO, "AGENTS.md")), env=box.env(),
                                  cwd=box.folder, capture_output=True, text=True)
            report("the copy cannot read this checkout", "PermissionError" in read.stderr)
        asked, here, there = (os.path.join(box.folder, name) for name in ("asked.json", "here.json", "there.json"))
        work = schedules(n, re.compile(r"\b(%s)x*\b" % "|".join(build_package.Neutral.WORDS), re.I))
        with open(asked, "w", encoding="utf-8") as f:
            json.dump(work, f)
        me = os.path.basename(__file__)
        one = subprocess.Popen([sys.executable, "-B", os.path.join(box.tools, me), "visit", REPO, asked, here], cwd=REPO,
                               env=dict(os.environ, PYTHONHASHSEED="0", DEEPSEEK_API_KEY=""))
        two = subprocess.Popen(box.command(os.path.join(box.tools, me), "visit", box.root, asked, there), cwd=box.root,
                               env=box.env(BIDEST_PUBLIC="1"))
        if one.wait() or two.wait():
            report("both price the schedules", False)
        else:
            with open(here, encoding="utf-8") as f, open(there, encoding="utf-8") as g:
                a, b = json.load(f), json.load(g)
            found = differences(a, b, private)
            lines = [x for told in a for x in told["estimate"]["lines"]]
            report("%d schedules, %d lines, %d with a price: %s values compared, %d differ" % (
                len(work), len(lines), sum(x["status"] == "priced" for x in lines), "{:,}".format(size(a)), len(found)), not found)
            for where, x, y in found[:8]:
                print("       %s: %.60r here, %.60r in the package" % (where, x, y))
        known = subprocess.run(box.command(os.path.join("known_answer", "check.py")), cwd=box.root, env=box.env(),
                               capture_output=True, text=True)
        report("the known answer: %s" % (known.stdout.strip().splitlines() or [known.stderr[-300:]])[-1], known.returncode == 0)
        online(box, report)
        if failed:
            with open(os.path.join(box.folder, "page.log"), encoding="utf-8") as f:
                print("       the page's log ends with:\n" + f.read()[-1500:])
    if failed:
        print("RESULT: NOT READY, %d of the checks failed; do not send it" % len(failed))
        return 1
    with open(PASSED, "w", encoding="utf-8") as f:
        f.write(md5_of_manifest() + "\n")
    print("RESULT: READY, the package does what this checkout does; %.0f s" % (time.time() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
