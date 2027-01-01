"""Offline tests for dota.website: what goes into the published site, and what must not."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dota import net, recommend, stratz, website

LISTING = {"current": "9.02", "current_major": "9.02", "active": ["9.02"], "stale": False, "error": None,
           "patches": [{"version": "9.02", "major": "9.02"}, {"version": "9.01", "major": "9.01"}]}
MODEL = {"built_at": 5.0, "patches": ["9.02", "9.01"], "matches": {"9.02": 1}, "through": "2026-12-30",
         "pages": ["https://api.opendota.com/private-detail"], "heroes": {}, "items": {}, "lifts": {},
         "talents": {"7": {}}}


class BuildTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "_site"
        self.listing = dict(LISTING)
        for target, name, value in (
                (website.stats, "status", lambda: {"state": "ready", "stale": False}),
                (website.stats, "model", lambda: MODEL),
                (website.patches, "patch_list", lambda: self.listing),
                (website.patches, "patch", lambda version: {"version": version}),
                (website.patches, "history", lambda kind, id: [{"version": "9.02", "id": id}]),
                (website.gamedata, "heroes", lambda: [{"id": 7}]), (website.gamedata, "items", lambda: []),
                (recommend, "_verdicts", lambda: {3: []}),
                (stratz, "query", mock.Mock(side_effect=AssertionError("the website must not use STRATZ")))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def data(self, name):
        return json.loads((self.out / "data" / name).read_text("utf-8"))

    def test_page_and_data(self):
        website.build(self.out)
        self.assertEqual(self.data("status.json")["stats"]["built_at"], 5.0)
        self.assertEqual(self.data("patch/9.01.json"), {"version": "9.01"})
        self.assertEqual(self.data("history/7.json"), {"entries": [{"version": "9.02", "id": 7}]})
        self.assertEqual(self.data("advice.json")["config"]["DRAFT_WEIGHT"], recommend.DRAFT_WEIGHT)
        self.assertNotIn("pages", self.data("advice.json")["model"])
        page = (self.out / "index.html").read_text("utf-8")
        self.assertIn("Content-Security-Policy", page)
        self.assertNotRegex(page, r'(src|href)="/')  # the site lives in a subfolder
        self.assertIn("canRefresh = false", (self.out / "api.js").read_text("utf-8"))

    def test_only_known_files_are_published(self):
        website.build(self.out)
        names = {path.name for path in self.out.iterdir()}
        expected = {path.name for folder in (website.WEB, website.OVERRIDES) for path in folder.iterdir()}
        self.assertEqual(names, expected | {"data"})
        self.assertNotIn(stratz.TOKEN_FILE.name, {path.name for path in self.out.rglob("*")})

    def test_an_outdated_source_stops_the_build(self):
        self.listing.update(stale=True, error="HTTP Error 503")
        with self.assertRaises(net.FetchError):
            website.build(self.out)
        self.assertFalse(self.out.exists())

    def test_missing_talents_stop_the_build(self):
        with mock.patch.dict(MODEL, talents={}), self.assertRaises(RuntimeError):
            website.build(self.out)
        self.assertFalse(self.out.exists())

    def test_other_folders_are_never_replaced(self):
        self.out.mkdir()
        (self.out / "holiday.txt").write_text("keep me", "utf-8")
        with mock.patch("sys.argv", ["website", str(self.out)]), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                website.main()
        self.assertTrue((self.out / "holiday.txt").exists())

    def test_both_versions_offer_the_same_functions_to_the_page(self):
        def exports(folder):
            text = (folder / "api.js").read_text("utf-8")
            return set(re.findall(r"^export (?:async )?(?:const|function|class) (\w+)", text, re.M))
        used = {name.strip() for path in website.WEB.glob("*.js")
                for names in re.findall(r"import \{([^}]*)\} from \"\./api\.js\"", path.read_text("utf-8"))
                for name in names.split(",")}
        self.assertLessEqual(used, exports(website.WEB) & exports(website.OVERRIDES))


if __name__ == "__main__":
    unittest.main()
