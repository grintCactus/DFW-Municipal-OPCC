"""What goes to the server (deploy/): public rows only, and version 1 is left alone. Made-up tables; nothing is built or sent."""

import csv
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
import build_package  # noqa: E402
import check_package  # noqa: E402
import city_bids  # noqa: E402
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
            w = csv.DictWriter(f, ("other", *city_bids.COLUMNS), restval="")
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
        self.assertEqual(text.splitlines()[0], ",".join(city_bids.COLUMNS))

    def test_a_private_word_in_a_public_text_becomes_a_neutral_one_and_a_number_stays(self):
        _, text = self.bids()
        self.assertIn("redacted creek wall", text)
        self.assertEqual(text.count("12345"), 2)               # the scan of the whole package stops the build for it
        self.assertEqual([self.neutral(x) for x in ("SECRETWORD", "Secretword Rd", "nothing")], ["REDACTED", "Redacted Rd", "nothing"])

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
