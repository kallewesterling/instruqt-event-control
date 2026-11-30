import filecmp
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ctf_report

from . import DEMO_ORG, DEMO_RUN, ROOT, run


def score(text, game="lighthouse", **kw):
    return ctf_report.analyse(ctf_report.read_log_text(text), game=game, **kw)["players"]


def log(*lines, pid="abc123def456"):
    """Log lines the way `instruqt track logs` prints them, a second apart."""
    return "".join(f"2026-06-18T09:00:{i:02d}Z {pid} INFO: {m}\n" for i, m in enumerate(lines))


class LogContract(unittest.TestCase):
    """The lines a lab's scripts print, and what the board makes of them (see "The log contract" in the README)."""

    def test_a_passed_check_captures_the_stage(self):
        players = score(log(
            "Executing action: setup for challenge: recon",
            "setup-recon: === Setting up Stage 0: Recon ===",
            "All scripts completed for action: setup",
            "Executing action: check for challenge: recon",
            "check-recon: Stage 0 complete! The beacon is logged.",
            "All scripts completed for action: check",
        ))
        self.assertEqual([p["flags"] for p in players], [1])

    def test_a_failed_check_captures_nothing(self):
        players = score(log(
            "Executing action: check for challenge: recon",
            "check-recon: FAIL: the beacon isn't logged yet",
            "script was aborted",
        ))
        self.assertEqual(sum(p["flags"] for p in players), 0)

    def test_bonus_lines(self):
        players = score(log(
            "Executing action: setup for challenge: bonus",
            "setup-bonus: === Setting up Stage 4: Bonus Round ===",
            "All scripts completed for action: setup",
            "Executing action: check for challenge: bonus",
            "check-bonus: Bonus B (Logbook): 3/4 correct",
            "check-bonus: Bonus C (Foghorn): Completed.",
            "check-bonus: Bonus D: the horn is still silent",
            "check-bonus: Bonus challenges completed: 2/5",
            "All scripts completed for action: check",
        ))
        bonus = players[0]["bonus"]
        self.assertTrue(bonus["C"]["ok"])
        self.assertFalse(bonus["D"]["ok"])
        self.assertEqual(bonus["B"]["correct"], 3)


class DemoRun(unittest.TestCase):
    def setUp(self):
        self.entries = ctf_report.read_log_text((DEMO_RUN / "log.txt").read_text())
        self.names = ctf_report.load_names(DEMO_RUN / "names.json")

    def test_the_demo_scores_as_it_always_has(self):
        players = ctf_report.analyse(self.entries, self.names, game="riptide")["players"]
        self.assertEqual((len(players), sum(p["flags"] for p in players)), (16, 99))
        leader = players[0]
        self.assertEqual((leader["name"], leader["flags"]), ("Ana Lima", 8))

    def test_the_orgs_staff_are_kept_off_the_board(self):
        with mock.patch.dict(os.environ, {"EVENT_CONTROL_ORG": str(DEMO_ORG)}):
            players = ctf_report.analyse(self.entries, self.names, game="riptide")["players"]
            shown = ctf_report.analyse(self.entries, self.names, game="riptide", include_staff=True)["players"]
        self.assertNotIn("Marina Reyes", [p["name"] for p in players])
        self.assertIn("Marina Reyes", [p["name"] for p in shown])

    def test_the_generator_writes_the_committed_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(ROOT / "examples" / "make_riptide_replay.py", "--out", tmp)
            files = ["log.txt", "names.json", "purchases.csv"]
            match, mismatch, missing = filecmp.cmpfiles(tmp, DEMO_RUN, files, shallow=False)
        self.assertEqual((mismatch, missing), ([], []),
                         "examples/riptide-replay is out of date: run python3 examples/make_riptide_replay.py")

    def test_the_demo_has_nobody_real_in_it(self):
        for email in (p.get("email", "") for p in self.names.values()):
            self.assertTrue(not email or email.endswith(".example"), email)


if __name__ == "__main__":
    unittest.main()
