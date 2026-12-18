"""What goes to the server and into the data file of a release (deploy/): public rows only, and version 1 is left alone. Made-up
tables; nothing is built or sent."""

import contextlib
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import folders  # noqa: E402 (puts web/, shared/ and data_intake/ on the path)

DEPLOY = os.path.join(folders.ROOT, "deploy")
sys.path.append(os.path.join(DEPLOY, "tools"))
import build_data  # noqa: E402
import build_package  # noqa: E402
import check_package  # noqa: E402
import fetch_data  # noqa: E402
import fetch_model  # noqa: E402
import numpy as np  # noqa: E402
import semantic_embed  # noqa: E402
from same_item_matching.support import library  # noqa: E402


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as f:
        return f.read()


class Package(unittest.TestCase):
    """build_package.py on a small made-up working copy."""

    ROWS = (("external", "city_bidtab", "external/plano/a.pdf::L1", "gabion wall"),
            ("external", "city_bidtab", "external/plano/a.pdf::L1", "secretword creek wall"),
            ("external", "txdot", "external/txdot/b.csv::L1", "riprap"),
            ("internal", "company", "private.xlsx::L1", "a private wording"),
            ("public_test", "city_bidtab", "external/allen/locked.pdf::L1", "a locked wording"))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.out = os.path.join(folder.name, "source"), os.path.join(folder.name, "out")
        os.makedirs(self.source), os.makedirs(self.out)
        patterns = re.compile("secretword|12345", re.I)
        for name, stand_in in (("ANY", patterns), ("find", lambda text: [("company", *m.span()) for m in patterns.finditer(text)])):
            patch = mock.patch.object(build_package.scan_public, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        self.neutral = build_package.Neutral()

    def bids(self, rows=ROWS):
        source, out = os.path.join(self.source, "master_panel.csv"), os.path.join(self.out, "master_panel.csv")
        with open(source, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, ("other", *build_package.COLUMNS), restval="")
            w.writeheader()
            for source_set, kind, project, wording in rows:
                w.writerow({"source_set": source_set, "source": kind, "project_key": project, "desc_norm": wording,
                            "quantity": "12345", "other": "a private note"})
        return build_package.bids(source, out, self.neutral), read(out)

    def test_only_rows_of_public_city_tabulations(self):
        (files, public, n), text = self.bids()
        self.assertEqual((files, n), ({"external/plano/a.pdf"}, 2))
        self.assertEqual(public, {"gabion wall", "secretword creek wall", "riprap"})
        for never in ("private", "locked", "riprap", "secretword"):
            self.assertNotIn(never, text)
        self.assertEqual(text.splitlines()[0], ",".join(build_package.COLUMNS))

    def test_a_private_word_in_a_public_text_becomes_a_neutral_one_and_a_number_stays(self):
        _, text = self.bids()
        self.assertIn("redacted creek wall", text)
        self.assertEqual(text.count("12345"), 2)               # the scan of the whole package stops the build for it
        self.assertEqual([self.neutral(x) for x in ("SECRETWORD", "Secretword Rd", "nothing")], ["REDACTED", "Redacted Rd", "nothing"])

    def test_a_bidder_s_name_stands_without_the_contact_that_is_printed_with_it(self):
        panel = os.path.join(self.source, "bidders.csv")

        def names(*rows):
            with open(panel, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerows([("source_set", "project_key", "bidder", "bidder_norm"), *((s, p, b, b) for s, p, b in rows)])
            return build_package.bidders(panel)
        plain = [("external", "a", "BOLT PAVING, INC."), ("internal", "b", "Bolt Paving Jo Doe Ltd")]
        self.assertEqual(names(*plain, ("external", "c", "Bolt Paving Jo Doe jo.doe@example.com"),
                               ("public_test", "d", "Bolt Paving, Inc. Contact: Jo Doe 214-555-0100"), ("external", "e", "jo@example.net")),
                         {"Bolt Paving Jo Doe jo.doe@example.com": "Bolt Paving",
                          "Bolt Paving, Inc. Contact: Jo Doe 214-555-0100": "Bolt Paving, Inc.", "jo@example.net": "example.net"})
        with self.assertRaisesRegex(SystemExit, "two bidders of one letting"):
            names(*plain, ("external", "a", "Bolt Paving, Inc. (214) 555-0100"), ("external", "a", "Bolt Paving, Inc. 214 555 0101"))

    def test_a_file_with_public_and_private_rows_stops_the_build(self):
        with self.assertRaisesRegex(SystemExit, "1 files stand in public and in private rows"):
            self.bids((*self.ROWS, ("internal", "company", "external/plano/a.pdf::L2", "x")))

    def same_items(self, *wordings):
        for name, lines in ((library.WORDINGS, [{"key": w, "text": w.upper()} for w in wordings]), (library.LINKS, []),
                            (library.WORD_COUNTS, [{"wall": 2}])):
            with open(os.path.join(self.source, name), "w", encoding="utf-8") as f:
                f.writelines(json.dumps(x) + "\n" for x in lines)
        return build_package.same_items(self.source, self.out, {"gabion wall", "secretword creek wall"}, self.neutral)

    def test_the_library_holds_public_wordings_only(self):
        self.assertEqual(self.same_items("gabion wall", "secretword creek wall")[library.WORDINGS], 2)
        self.assertIn('"REDACTED CREEK WALL"', read(self.out, library.WORDINGS))
        with self.assertRaisesRegex(SystemExit, "1 wordings of the library are in no public row"):
            self.same_items("gabion wall", "a private wording")

    def test_the_vectors_of_private_wordings_stay_here(self):
        with open(os.path.join(self.source, semantic_embed.INDEX_NAME), "w", encoding="utf-8") as f:
            json.dump(["a private wording", "gabion wall", "riprap"], f)
        np.save(os.path.join(self.source, semantic_embed.VECTORS_NAME), np.arange(6.0).reshape(3, 2))
        self.assertEqual(build_package.vectors(self.source, self.out, {"gabion wall", "riprap"}, self.neutral), 2)
        self.assertEqual(json.loads(read(self.out, semantic_embed.INDEX_NAME)), ["gabion wall", "riprap"])
        self.assertEqual(np.load(os.path.join(self.out, semantic_embed.VECTORS_NAME)).tolist(), [[2.0, 3.0], [4.0, 5.0]])


    def test_the_locked_rows_go_into_a_file_of_their_own(self):
        self.bids()
        out = os.path.join(self.out, "locked.csv")
        self.assertEqual(build_data.locked(os.path.join(self.source, "master_panel.csv"), out, self.neutral), 1)
        with open(out, encoding="utf-8", newline="") as f:
            self.assertEqual([(r["source_set"], r["desc_norm"]) for r in csv.DictReader(f)], [("public_test", "a locked wording")])

    def test_an_answer_stands_under_the_question_as_the_package_has_it(self):
        md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
        answers = os.path.join(self.source, "answers.jsonl")
        asked = {"1. gabion wall": "1 S", "1. Secretword creek wall": "1 Secretword creek wall S"}
        with open(answers, "w", encoding="utf-8") as f:
            f.writelines(json.dumps({"kind": "judge", "prompt": "p", "question": md5(q), "reply": r}) + "\n" for q, r in asked.items())
        with gzip.open(os.path.join(self.source, "questions.jsonl.gz"), "wt", encoding="utf-8") as f:
            f.writelines(json.dumps({"question": q}) + "\n" for q in asked)
        another = os.path.join(self.out, "another.jsonl")
        with open(another, "w", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "judge", "prompt": "p", "question": md5("1. gabion wall"), "reply": "1 N"}))
        out = os.path.join(self.out, "answers.jsonl")
        self.assertEqual(build_data.answers([answers, another], out, self.neutral), (2, 1))          # the first answer stays
        self.assertEqual({r["question"]: r["reply"] for r in map(json.loads, read(out).splitlines())},
                         {md5("1. gabion wall"): "1 S", md5("1. Redacted creek wall"): "1 Redacted creek wall S"})

    def test_the_page_s_own_answers_never_go_out(self):
        with self.assertRaisesRegex(SystemExit, "one of the page's own files"):
            build_data.answers([os.path.join(build_data.PAGE, "same_item_answers.jsonl")], os.path.join(self.out, "answers.jsonl"),
                               self.neutral)


class DataFile(unittest.TestCase):
    """fetch_data.py puts the file of a release in place on another computer."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        new, self.root = os.path.join(folder.name, "new"), os.path.join(folder.name, "checkout")
        self.file = os.path.join(folder.name, "data.tar.gz")
        self.table, self.answers = (os.path.join(self.root, path) for path in (
            os.path.join("data", "clean", "master_panel.csv"), fetch_data.STORED))
        os.makedirs(os.path.join(new, "data", "clean"))
        answer = lambda n: json.dumps({"kind": "judge", "prompt": "p", "question": str(n), "reply": "S"}) + "\n"
        for path, text in ((os.path.join(new, "data", "clean", "master_panel.csv"), "a table\n"),
                           (os.path.join(new, "answers.jsonl"), answer(1) + answer(2))):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        build_data.pack(new, self.file, 1_700_000_000)
        with open(self.file, "rb") as f:
            self.what = {"sha256": hashlib.file_digest(f, "sha256").hexdigest()}

    def test_the_tables_and_the_answers_are_put_in_place(self):
        self.assertEqual(fetch_data.unpack(self.file, self.what, self.root), ["1 files", "2 answers of DeepSeek"])
        self.assertEqual((read(self.table), os.path.getmtime(self.table)), ("a table\n", 1_700_000_000))
        self.assertEqual(re.findall(r'^{.*"question": "(\d)".*}$', read(self.answers), re.M), ["1", "2"])
        self.assertTrue(self.answers.startswith(os.path.join(self.root, "data", "llm_labels", "deepseek_answers_")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "answers.jsonl")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "web")))      # the page keeps no answers

    def test_another_file_is_not_unpacked(self):
        with self.assertRaisesRegex(SystemExit, "not the one"):
            fetch_data.unpack(self.file, {"sha256": "0" * 64}, self.root)
        self.assertFalse(os.path.exists(self.table))

    def test_the_text_model_comes_the_same_way_and_another_file_is_not_kept(self):
        def download(address, out):
            self.assertTrue(address.startswith("https://huggingface.co/"))
            with open(out, "w", encoding="utf-8") as f:
                f.write("another file")
        with mock.patch.object(fetch_data, "download", download), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fetch_model.fetch(self.root), 1)
        self.assertEqual(os.listdir(fetch_model.model_dir(self.root)), [])

    def test_what_is_there_stays_unless_told_otherwise(self):
        for path, text in ((self.table, "a larger table\n"), (self.answers, "more answers\n")):
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            with self.assertRaisesRegex(SystemExit, "Nothing was changed"):
                fetch_data.unpack(self.file, self.what, self.root)
        self.assertEqual((read(self.table), read(self.answers)), ("a larger table\n", "more answers\n"))
        fetch_data.unpack(self.file, self.what, self.root, replace=True)
        self.assertEqual((read(self.table), read(self.answers).count("\n")), ("a table\n", 2))


class Server(unittest.TestCase):
    """The files for the server, read as text."""

    def test_version_1_is_left_alone(self):
        compose, setup, site = (read(DEPLOY, "server", name) for name in ("docker-compose.yml", "setup.sh", "site.caddy"))
        services = re.findall(r"^  ([\w-]+):$", compose.split("\nservices:\n")[1].split("\nnetworks:\n")[0], re.M)
        self.assertEqual(services, ["dfw-opcc"])               # "app" is version 1's name on the network that both are on
        self.assertIn("\nname: dfw-opcc\n", compose)
        self.assertNotIn("ports:", compose)
        self.assertIn("reverse_proxy dfw-opcc:7860", site)
        self.assertEqual((site[:16], site.splitlines()[-1]), ("# BEGIN dfw-opcc", "# END dfw-opcc"))
        for word in ("opcc/oracle", "opcc/space", "docker compose down", "docker restart", "docker stop"):
            self.assertNotIn(word, setup)
        for path in re.findall(r"dfw-opcc/[\w/]*", read(DEPLOY, "upload.sh")):
            self.assertRegex(path, r"^dfw-opcc/(package|server|secrets)")

    def test_the_page_keeps_nothing_on_the_server_s_disk(self):
        # owner, 2026-12-17: what DeepSeek answers is kept for one opening of the page, in memory
        compose, setup = (read(DEPLOY, "server", name) for name in ("docker-compose.yml", "setup.sh"))
        volumes = compose.split("\n    volumes:\n")[1].split("\n    read_only: true")[0]
        self.assertEqual(re.findall(r"^      - (\S+)", volumes, re.M), ["../secrets:/run/secrets:ro"])
        self.assertNotIn("state", setup)
        self.assertNotIn("web/.local", read(DEPLOY, "package", "Dockerfile"))

    def test_no_secret_stands_in_the_files(self):
        compose = read(DEPLOY, "server", "docker-compose.yml")
        self.assertIn("DEEPSEEK_API_KEY_FILE: /run/secrets/deepseek_api_key", compose)
        self.assertIn("DEMO_ACCESS_CODE_FILE: /run/secrets/access_code", compose)
        self.assertNotRegex(compose, r"(DEEPSEEK_API_KEY|DEMO_ACCESS_CODE):")

    def test_the_image_has_the_versions_of_this_project(self):
        ours = dict(re.findall(r"^([\w.-]+)==(\S+)", read(folders.ROOT, "requirements.txt"), re.M))
        image = dict(re.findall(r"^([\w.-]+)==(\S+)", read(DEPLOY, "package", "requirements.txt"), re.M))
        self.assertEqual({k: image[k] for k in image if k in ours}, {k: ours[k] for k in image if k in ours})
        self.assertLessEqual({"numpy", "openpyxl", "pdfplumber", "PyMuPDF", "fpdf2", "onnxruntime"}, set(image))


class Comparison(unittest.TestCase):
    def test_what_counts_as_a_difference(self):
        private = lambda text: "secretword" in text
        here = {"p": 1.0, "n": 3, "t": "wall", "list": [1.5, "secretword"], "elapsed_s": 1}
        same = {"p": 1.0 + 1e-12, "n": 3, "t": "wall", "list": [1.5, "redacted"], "elapsed_s": 2}
        self.assertEqual(check_package.differences(here, same, private), [])
        for other in (dict(same, p=1.0001), dict(same, n=4), dict(same, t="walls"), dict(same, list=[1.5]), {**same, "new": 1}):
            self.assertEqual(len(check_package.differences(here, other, private)), 1, other)


if __name__ == "__main__":
    unittest.main()
