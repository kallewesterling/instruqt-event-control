---
name: write-a-scorable-lab
description: Writes or adapts an Instruqt lab (setup and check scripts) so instruqt-event-control can score it, and the game file that describes it. Use when building a CTF track for the leaderboard, adding a game to games/, debugging why the board doesn't count a stage or bonus, or when the user mentions the log contract.
---

# Write a scorable lab

The board knows nothing about a lab except the lines its scripts print to the Instruqt log. Instruqt prefixes
each line with the script's name (`check-workstation: ...`), so a script just prints the message.

## The lines

Stages are numbered from 0 **within each lab**, in the order the game file lists them.

Setup script of each challenge (`setup-*`), so the board knows where a sandbox is before anything is captured:

```bash
echo "=== Setting up Stage 2: Cut the Nets ==="
```

Check script (`check-*`), on success:

```bash
echo "Stage 2 complete! The propeller turns freely."
```

On failure, a message the facilitators will read on the dashboard, then a non-zero exit:

```bash
echo "FAIL: The propeller is still fouled: check the second net."
exit 1
```

The bonus stage's check prints one line per bonus challenge and then a summary, instead of `Stage N complete!`:

```bash
echo "Bonus A (Deep Diver): Completed. Reached 120 m."   # passed: the name in brackets
echo "Bonus B (Night Vision): 3/4 correct"               # passed, partly: a quiz score out of 4
echo "Bonus C: the knot isn't tied yet"                  # not passed: no name
echo "Bonus challenges completed: 2/5"
```

Bonus letters are single capitals and match the game's `bonus_names`. Two are scored specially, from the workshop
this was built for: B reads `N/4 correct` as a quiz score, and A ranks players by a byte count in its detail
(smallest image wins). Every other letter is passed or not.

A player's written answer for the debrief, shown on the dashboard's Answers and Debrief tabs:

```bash
echo "Your team's explanation, for the debrief:"
sed 's/^/    /' /root/answer.txt     # every answer line indented four spaces
```

Reports and the pot's earnings only count these inside a check run, which Instruqt marks itself (`Executing
action: check for challenge: <id>` ... `All scripts completed for action: check`), so print them from the
check script, not from a background process.

## The game file

`games/<name>.json` here, or in an org folder's `games/`:

```json
{
  "title": "Operation Riptide",
  "subtitle": "Find the lost signal",
  "labs": [
    {"name": "Lab A: The Dive", "track": "my-team/riptide-dive", "stages": ["Briefing", "Sonar Sweep", "Cut the Nets"]},
    {"name": "Lab B: The Trench", "track": "my-team/riptide-trench", "stages": ["Pressure Check", "The Wreck", "The Ascent"]}
  ],
  "bonus": {"lab": 1, "stage": 2},
  "bonus_names": {"A": "Deep Diver", "B": "Night Vision", "C": "Knot Master"}
}
```

`track` is `team-slug/track-slug`. With several labs, the board works out which lab a sandbox is in from the
stage names in its setup lines, so give every stage a name no other lab uses. A player's labs are joined into one
row by the email their invites gave.

## Check it

```bash
python3 org.py check                 # this repo's games (or: org.py check <org folder>)
```

Then score a real or hand-written log. A test run's log, saved from the CLI:

```bash
instruqt track logs my-team/riptide-dive --since 2h > /tmp/test-run.txt
CTF_DB=$(mktemp -d)/ctf.db python3 serve.py --ctf lab-test --replay /tmp/test-run.txt --game riptide --speed 0
```

`--speed 0` opens the replay at the end. Each stage should show as captured on the board. For a quick check
without a browser:

```python
import ctf_report
from pathlib import Path
players = ctf_report.analyse(ctf_report.read_log_text(Path("/tmp/test-run.txt").read_text()), game="riptide")["players"]
print([(p["name"], p["flags"], {k: v["ok"] for k, v in p["bonus"].items()}) for p in players])
```

A line format the board doesn't read yet needs both parsers changed (see AGENTS.md rule 5) and a case in
`tests/test_scoring.py`.
