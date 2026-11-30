import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import games
import org

from . import DEMO_ORG, ROOT


def errors(problems):
    return [p for p in problems if p[0] == "ERROR"]


class OrgFolder(unittest.TestCase):
    def test_the_repo_games_are_valid(self):
        self.assertEqual(errors(org.check()), [])

    def test_the_demo_org_is_valid(self):
        self.assertEqual(org.check(DEMO_ORG), [])

    def test_a_broken_org_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "themes").mkdir()
            (base / "themes" / "sea.css").write_text(':root[data-theme="sea-dark"] { --bg: #000; }')
            (base / "org.json").write_text(json.dumps({
                "logo": "assets/missing.svg", "theme": "sea-dark", "game": "nope",
                "themes": [{"id": "sea", "css": "themes/sea.css"}],
                "screen": {"partner": "../outside.png", "team": [{"role": "no name"}]},
            }))
            found = {(where, msg.split()[0]) for _, where, msg in errors(org.check(base))}
        self.assertIn(("logo", "assets/missing.svg"), found)
        self.assertIn(("themes/sea.css", ':root[data-theme="sea-light"]'), found)
        self.assertIn(("game", "'nope'"), found)
        self.assertIn(("screen.partner", "../outside.png"), found)
        self.assertIn(("screen.team[0]", "needs"), found)

    def test_files_outside_the_org_folder_are_never_served(self):
        with mock.patch.dict(os.environ, {"EVENT_CONTROL_ORG": str(DEMO_ORG)}):
            self.assertEqual(org.file("org.json"), DEMO_ORG / "org.json")
            self.assertIsNone(org.file("../../serve.py"))
            self.assertIsNone(org.file("/etc/hosts"))
            self.assertIsNone(org.file("assets"))  # a folder, not a file

    def test_staff_domains_come_from_the_org(self):
        self.assertTrue(org.is_staff("someone@instruqt.com"))
        self.assertFalse(org.is_staff("marina.reyes@lanternfish.example"))
        with mock.patch.dict(os.environ, {"EVENT_CONTROL_ORG": str(DEMO_ORG)}):
            self.assertTrue(org.is_staff("Marina.Reyes@LANTERNFISH.example"))
            self.assertFalse(org.is_staff("ana.lima@northwind-shipping.example"))

    def test_without_an_org_the_board_is_unbranded(self):
        with mock.patch.dict(os.environ, {"EVENT_CONTROL_ORG": ""}):
            info = org.page_info()
        self.assertEqual((info["name"], info["logo"], info["themes"]), ("", "", []))
        self.assertEqual(org.default_theme(), "slate-dark")


class Games(unittest.TestCase):
    def test_every_game_file_is_a_preset(self):
        self.assertEqual(set(games.PRESETS), {p.stem for p in (ROOT / "games").glob("*.json")})

    def test_stages_are_numbered_across_labs(self):
        g = games.Game("riptide")
        self.assertEqual(len(g.stages), 9)
        self.assertEqual(g.stage(1, 0), 4)  # Lab B's first stage
        self.assertEqual(g.stages[g.bonus_stage], "The Ascent")
        self.assertEqual(g.flags, 8)
        self.assertIsNone(g.stage(0, 9))

    def test_a_profile_without_stages_is_refused(self):
        with self.assertRaises(ValueError):
            games.profile({"labs": [{"stages": []}]})


if __name__ == "__main__":
    unittest.main()
