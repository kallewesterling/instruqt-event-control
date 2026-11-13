# instruqt-basic-leaderboard

A local leaderboard and facilitator dashboard for the host's Instruqt Capture the Flag (CTF) events. It
streams `instruqt track logs` for an event's tracks, scores each team from the lines the labs print, and shows a
board for the room and a dashboard for facilitators.

It runs on the facilitator's laptop. Python standard library only, no build step.

## What it does

- **Scores live.** Each lab's check scripts print fixed lines (`Stage N complete!`, `Bonus X (Name): ...`).
  The board reads them as they arrive and keeps every line it has seen, so a restart picks up where it stopped.
- **Puts names on players.** The logs only carry participant IDs. With an invite, it polls
  `instruqt active-users` for names while the event runs, and joins a player's labs into one row by email.
- **Runs the shared pot.** Hint and answer cards are bought from one pot for the whole room. Purchases are
  recorded per CTF and shown on the board, with gold, silver and bronze lines.
- **Helps facilitators.** The dashboard (`?view=dashboard`) has tabs for:
  - **Overview:** the standings and the pot
  - **Who needs help:** teams that look stuck
  - **Event log:** flags and bonus checks, with when Check was pressed
  - **Answers:** what teams wrote for the debrief
  - **Sandboxes:** each sandbox's state, from the log
  - **Logs:** the raw Instruqt lines, and the settings history
  - **Pot simulator:** what a room of a given size is likely to spend
  - **Debrief:** the Round Table script (the `## The Round Table` section of a `briefing.md`) with each stage's team answers under its question, the story (`narrative.md`) with one folding section per stage, and likely audience questions (`likely-questions.md`) with a filter box. All three are read fresh from the folder set with `python3 ctf.py set <slug> debrief=<folder>`; only those three files are ever read
- **Replays and reports.** A recorded event can be replayed at speed, and exported as a report of what every
  participant did.

Several CTFs run side by side, each with its own settings, at `/c/<name>/`.

## Requirements

- Python 3.10 or later.
- For a live event: the [Instruqt CLI](https://docs.instruqt.com/reference/cli/commands), logged in
  (`instruqt auth login`) and up to date (`instruqt update`).
- Optional: an Instruqt API key, for the names people type into an invite's form (see `instruqt_api.py`).
  It is read from `$INSTRUQT_API_KEY` or the macOS Keychain item `instruqt-api-key`, never from a file in
  this repo.

## Quick start

Try it on the synthetic Operation Riptide run that ships in `example-data/`:

```bash
python3 serve.py --replay example-data/riptide-synthetic --game riptide
```

Then open <http://localhost:8000/> for the board, and add `?view=dashboard` for the dashboard.

## Running an event

1. Create the CTF. The game decides which labs and stages it scores (`python3 ctf.py games` lists them):

   ```bash
   python3 ctf.py add riptide-demo --game riptide --title "Operation Riptide" \
     --since 2026-11-12T13:00:00+00:00 --invite <lab A invite> --invite <lab B invite>
   ```

2. Load the hint card names from the workshop's hints folder:

   ```bash
   python3 ctf.py cards riptide-demo --from ../riptide/hints
   ```

3. Set the pot. A rule of thumb from the pot simulator: about 2,000 per team, gold at 70% of the start
   and silver at 40%. For five teams:

   ```bash
   python3 ctf.py set riptide-demo pot.start=10000 pot.gold=7000 pot.silver=4000
   ```

4. Set what the room's screen shows (join link, Lanternfish team, partner logo) with `python3 ctf.py screen`.
   Its `--help` lists the options.

5. Start the server, then check everything is ready:

   ```bash
   python3 serve.py
   python3 preflight.py riptide-demo
   ```

   `preflight.py` only reads. Each line is OK, WARN or FAIL, and it exits 1 if anything failed.

6. During the event, record card purchases from the dashboard, or from the command line:

   ```bash
   python3 pot.py buy "Team 3" A4 hint
   python3 pot.py buy "Team 3" A4 solution
   python3 pot.py undo
   python3 pot.py status
   ```

7. Afterwards, export a report from the dashboard ("Export report") or with `python3 ctf_report.py`, and keep
   a replayable copy with `python3 ctf.py dump riptide-demo runs/riptide-demo`.

### Settings history

Every change to a CTF's settings is kept in `ctf.db` with its time and where it came from: `cli` (`ctf.py`),
`dashboard` (the Settings dialog, the toggles and the screen settings) or `import` (serve.py's own options, or a
replay made from a recorded run). Nested values are kept one by one, like `pot.gold`. Things the board saves by
itself, such as the countdown and check-ins, are left out (the list is in `ctfdb.py`). See it with
`python3 ctf.py history riptide-demo` (newest first, local times), under the logs on the dashboard's Logs tab,
or in the exported report, which has a "Settings changes" section and `settings-history.csv`.

## Files

| File | Does |
| --- | --- |
| `serve.py` | The server: streams the logs, records them, serves the board and dashboard |
| `ctf-leaderboard.html` | The board and the dashboard, one page |
| `ctf.py` | Creates and configures CTFs: tracks, invites, cards, pot, screen |
| `games.py` | What each game scores: its labs, stages and bonus challenges |
| `pot.py` | Records and summarizes card purchases |
| `deck.py` | Reads a workshop's card deck from its hints folder |
| `preflight.py` | Checks a CTF is ready to start |
| `ctf_report.py` | Packages a run into a report |
| `ctfdb.py` | The SQLite store, `ctf.db` |
| `instruqt_api.py` | Instruqt's GraphQL API, for invite form names |

Design notes: `POT-SPEC.md` (the pot), `RIPTIDE-SPEC.md` (the Operation Riptide game and its log
contract), `NEXT_STEPS.md` (open work).

## Local data

`ctf.db`, `names.csv`, `purchases.csv`, `merges.json` and `reports/` hold participant names, emails and
recorded logs. They are in `.gitignore` and stay on the laptop. Don't commit them, and don't share a report
outside Lanternfish without removing names first.
