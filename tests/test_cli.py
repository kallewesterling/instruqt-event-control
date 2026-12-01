import json
import tempfile
import unittest
from pathlib import Path

from . import DEMO_RUN, run


class Cli(unittest.TestCase):
    """The commands an agent (or a script) drives, and their --json output."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ctf.db"
        run("ctf.py", "add", "demo", "--game", "riptide", "--replay", DEMO_RUN,
            "--purchases", DEMO_RUN / "purchases.csv", db=self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def json_of(self, *args, **kw):
        return json.loads(run(*args, db=self.db, **kw).stdout)

    def test_list(self):
        ctfs = self.json_of("ctf.py", "list", "--json")
        self.assertEqual([(c["slug"], c["mode"], c["game"]) for c in ctfs], [("demo", "replay", "riptide")])

    def test_games(self):
        found = self.json_of("ctf.py", "games", "--json")
        self.assertEqual(found["riptide"]["title"], "Operation Riptide")
        self.assertEqual(len(found["riptide"]["labs"]), 2)

    def test_pot_buy_undo_and_status(self):
        before = self.json_of("pot.py", "--ctf", "demo", "status", "--json")["pot_remaining"]
        run("pot.py", "--ctf", "demo", "buy", "Dev Shah", "A3", "hint", "--cost", "100", db=self.db)
        self.assertEqual(self.json_of("pot.py", "--ctf", "demo", "status", "--json")["pot_remaining"], before - 100)
        run("pot.py", "--ctf", "demo", "undo", db=self.db)
        self.assertEqual(self.json_of("pot.py", "--ctf", "demo", "status", "--json")["pot_remaining"], before)

    def test_settings_are_recorded_with_their_source(self):
        run("ctf.py", "set", "demo", "pot.gold=6000", db=self.db)
        history = run("ctf.py", "history", "demo", db=self.db).stdout
        self.assertIn("pot.gold", history)
        self.assertIn("cli", history)

    def test_preflight_fails_cleanly_for_an_unknown_ctf(self):
        out = run("preflight.py", "nope", "--json", "--port", "1", db=self.db, check=False)
        self.assertEqual(out.returncode, 1)
        report = json.loads(out.stdout)
        self.assertEqual((report["ctf"], report["fails"]), ("nope", 1))

    def test_delete_needs_yes(self):
        self.assertNotEqual(run("ctf.py", "delete", "demo", db=self.db, check=False).returncode, 0)
        self.assertEqual(self.json_of("ctf.py", "list", "--json")[0]["slug"], "demo")


if __name__ == "__main__":
    unittest.main()
