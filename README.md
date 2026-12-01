# instruqt-event-control

A live leaderboard and facilitator dashboard for Capture the Flag (CTF) events and workshops run on
[Instruqt](https://instruqt.com). It streams `instruqt track logs` for an event's tracks, scores each player from
the lines the labs' check scripts print, and shows a board for the room and a dashboard for the people running it.

It runs on the facilitator's laptop. Python standard library only, no build step, no account anywhere.

## Try it

```bash
python3 serve.py --org examples/lanternfish-labs
```

On a first run it creates a demo CTF, `riptide-demo`: an invented hour of the Operation Riptide game, with
made-up players, played back at 20 times real time. A browser opens on the board. Add `?view=dashboard` to the
address for the dashboard and press play on the countdown card to start the replay.

Leave out `--org` to see it without any branding. The demo data lives in `examples/` and has nobody real in it.

## What it does

- **Scores live.** Each lab's check scripts print fixed lines (`Stage N complete!`, `Bonus X (Name): ...`; see
  [the log contract](#the-log-contract)). The board reads them as they arrive and keeps every line it has seen,
  so a restart picks up where it stopped and nothing is counted twice.
- **Puts names on players.** The logs only carry participant IDs. With an invite, it polls
  `instruqt active-users` for names while the event runs, and joins a player's labs into one row by email.
  Your own staff (by email domain) are kept off the board.
- **Runs a shared pot.** Hint and answer cards are bought from one pot for the whole room. Purchases are
  recorded per CTF and shown on the board, with gold, silver and bronze lines.
- **Helps facilitators.** The dashboard has tabs for:
  - **Overview:** the standings, the pot and the pace against the clock
  - **Who needs help:** players who look stuck, and how long they have been on a stage
  - **Event log:** flags and bonus checks, with when Check was pressed
  - **Answers:** what players wrote for the debrief
  - **Sandboxes:** each sandbox's state, from the log
  - **Logs:** the raw Instruqt lines, and the settings history
  - **Pot simulator:** what a room of a given size is likely to spend
  - **Debrief:** a script for the closing discussion, with each stage's answers under its question
    (see [the debrief folder](#the-debrief-folder))
- **Replays and reports.** A recorded event can be replayed at any speed, and exported as a report of what
  every participant did.
- **Wears your brand.** An [org folder](#your-org-folder) gives it your name, logo, colours, fonts, games and
  the people shown on screen.

Several CTFs run side by side, each with its own settings, at `/c/<name>/`.

## Requirements

- Python 3.10 or later.
- For a live event: the [Instruqt CLI](https://docs.instruqt.com/reference/cli/commands), logged in
  (`instruqt auth login`) and up to date (`instruqt update`).
- Optional: an Instruqt API key, for the names people type into an invite's form (see `instruqt_api.py`).
  It is read from `$INSTRUQT_API_KEY` or the macOS Keychain item `instruqt-api-key`, never from a file, and your
  Instruqt team slug from `$INSTRUQT_TEAM`.

## Running an event

1. Create the CTF. The game decides which labs and stages it scores (`python3 ctf.py games` lists them):

   ```bash
   python3 ctf.py add spring-ctf --game riptide --title "Operation Riptide" \
     --since 2026-11-12T13:00:00+00:00 --invite <lab A invite> --invite <lab B invite>
   ```

2. Load the hint card names from the workshop's hints folder:

   ```bash
   python3 ctf.py cards spring-ctf --from ../riptide/hints
   ```

3. Set the pot. A rule of thumb from the pot simulator: about 2,000 per team, gold at 70% of the start
   and silver at 40%. For five teams:

   ```bash
   python3 ctf.py set spring-ctf pot.start=10000 pot.gold=7000 pot.silver=4000
   ```

4. Set what the room's screen shows (join link, the people to ask for help, a partner logo) with
   `python3 ctf.py screen spring-ctf`, or from the dashboard. Its `--help` lists the options.

5. Start the server, then check everything is ready:

   ```bash
   python3 serve.py --org ../my-org
   python3 preflight.py spring-ctf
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
   a replayable copy with `python3 ctf.py dump spring-ctf runs/spring-ctf`.

Every change to a CTF's settings is kept with its time and where it came from (`cli`, `dashboard` or
`import`). See it with `python3 ctf.py history spring-ctf`, on the dashboard's Logs tab, or in the report.

## Your org folder

Everything specific to the people running the event lives in a folder of your own, outside this repo. Point the
server at it with `--org <folder>` or `$EVENT_CONTROL_ORG`. `examples/lanternfish-labs/` is a complete one to copy.

```
my-org/
  org.json
  assets/        logos, team photos, fonts: served at /org/assets/...
  themes/        your colour themes, one CSS file each
  games/         your games, one JSON file each
```

`org.json` (every key is optional):

| Key | Is |
| --- | --- |
| `name` | Shown when there is no logo |
| `logo`, `logoLight` | The logo on dark themes, and on light ones |
| `mark` | A small square mark for the dashboard's rail and the browser tab |
| `staffDomains` | Email domains of your own people, kept off the board (`instruqt.com` always is) |
| `themes` | `[{"id", "label", "css"}]`: your themes, added to the theme pickers |
| `theme` | The theme a new screen starts with, like `abyss-dark` |
| `game` | The game a new CTF scores by default |
| `screen` | What a new CTF's screen starts with: `teamLabel`, `team` (`name`, `role`, `image`), `partner`, `links` (`join`, `survey`) |

Paths are relative to the folder. `python3 org.py check <folder>` checks it all: the files it names, the themes
and the games.

### Themes

A theme sets the page's colour tokens for `<id>-dark` and `<id>-light`:

```css
:root[data-theme="abyss-dark"]  { --bg: #021526; --accent: #0ea5b7; --text: #f0f9ff; ... }
:root[data-theme="abyss-light"] { --bg: #f0f9ff; --accent: #0e7490; --text: #021526; ... }
```

The full list of tokens is in the `slate-dark` and `slate-light` blocks at the top of `ctf-leaderboard.html`;
anything a theme leaves out keeps the default. A theme can also bring fonts: add an `@font-face` with a
`url(../assets/fonts/...)` and set `--sans` and `--mono`. The built-in themes are Slate (the default) and
High contrast, each in dark and light.

### Games

A game is what a CTF scores: its labs, their stages, which stage is the bonus round, and the bonus challenges'
names. `games/` here has two (`riptide` with two labs, `lighthouse` with one), and an org folder's `games/`
adds more. The file name is the game's name.

```json
{
  "title": "Operation Lighthouse",
  "subtitle": "Keep the light on",
  "labs": [
    {"name": "", "track": "my-team/ctf-operation-lighthouse",
     "stages": ["Recon", "Trim the Wick", "Fix the Lens", "Log the Ships", "Bonus Round"]}
  ],
  "bonus": {"lab": 0, "stage": 4},
  "bonus_names": {"A": "Smallest Image", "B": "Logbook", "C": "Foghorn"}
}
```

A game with several labs streams all of their tracks, and joins a player's labs into one row when their invites
gave the same email (`merges.json` joins the rest by hand).

## The log contract

The board knows nothing about a lab except what its scripts print to the Instruqt log. A check script named
`check-<anything>` prints:

| Line | Means |
| --- | --- |
| `Stage N complete! <message>` | Stage N (counted from 0 within its lab) is captured |
| `FAIL: <message>` | The check failed; the message shows on the dashboard |
| `Bonus K (Name): <detail>` | Bonus challenge K passed |
| `Bonus K: <reason>` | Bonus challenge K not passed yet |
| `Bonus challenges completed: N/M` | The end of a bonus check |
| `... for the debrief:` then lines indented four spaces | The player's answer, shown under Answers and Debrief |

A setup script named `setup-<anything>` prints `=== Setting up Stage N: <name> ===`, which tells the board which
stage a sandbox is on before anything is captured. Instruqt's own lines (`Executing action: check for challenge:
<id>` ... `All scripts completed for action: check`, `script was aborted`) mark where each check starts and ends,
so print the lines above from the check script itself.

The scoring of two bonus challenges still follows the workshop this was built for: bonus A ranks players by the
size of an image they build (from a byte count in the detail), and bonus B reads `N/4 correct` as a quiz score.
Other bonuses count as passed or not.

`examples/riptide-replay/log.txt` is a full hour of these lines.

## The debrief folder

`python3 ctf.py set <slug> debrief=<folder>` points a CTF at a folder with up to three Markdown files, read fresh
every time the Debrief tab opens. Nothing else in the folder is read.

- `briefing.md`: its `## The Round Table` section is the discussion script. A numbered question that names a
  stage in bold (`**Surface Report:**`) gets that stage's player answers underneath it.
- `narrative.md`: the story of the game, one `###` section per stage, shown folded.
- `likely-questions.md`: questions the audience may ask, one `###` each, with a filter box.

`examples/riptide-debrief/` is one for the demo.

## The demo data

`examples/make_riptide_replay.py` writes `examples/riptide-replay/`: the log, the names an invite's form would
give, and a few card purchases. It is seeded, so it writes the same run every time; `--seed` gives another one.

```bash
python3 examples/make_riptide_replay.py
python3 serve.py --ctf demo --replay examples/riptide-replay --game riptide --speed 20 \
  --purchases examples/riptide-replay/purchases.csv
```

## Files

| File | Does |
| --- | --- |
| `serve.py` | The server: streams the logs, records them, serves the board and dashboard |
| `ctf-leaderboard.html` | The board and the dashboard, one page |
| `ctf.py` | Creates and configures CTFs: tracks, invites, cards, pot, screen |
| `org.py` | Reads the org folder |
| `games.py`, `games/` | What each game scores |
| `pot.py` | Records and summarizes card purchases |
| `deck.py` | Reads a workshop's card deck from its hints folder |
| `preflight.py` | Checks a CTF is ready to start |
| `ctf_report.py` | Packages a run into a report |
| `ctfdb.py` | The SQLite store, `ctf.db` |
| `instruqt_api.py` | Instruqt's GraphQL API, for invite form names |
| `examples/` | The demo org, the demo run and its debrief |
| `tests/` | The tests: `python3 -m unittest` |
| `tools/check_private.py` | Fails if anything staged looks like event data, a font or a photo |
| `AGENTS.md`, `.cursor/skills/` | Guidance for coding agents, and step-by-step guides for common jobs |

## Your data stays local

- Everything recorded (settings, log lines, names, emails, purchases) is in `ctf.db` next to the code, or
  wherever `--db` or `$CTF_DB` points. `ctf.db`, `names.csv`, `purchases.csv`, `merges.json`, `reports/` and
  `runs/` are in `.gitignore`. A report names every participant: remove the names before sharing one.
- The server listens on `127.0.0.1` only. It serves the page, `assets/` and your org folder, and nothing else
  from disk, and it ignores changes sent from other websites open in your browser.
- The Instruqt API key is read from the environment or the Keychain, and only sent to Instruqt.

## Working with agents and contributing

The repo is set up for coding agents as well as people. `AGENTS.md` (read automatically by Cursor, Codex,
Copilot and others; `CLAUDE.md` points Claude Code at it) has the rules, the commands, a map of the code and the
API. `.cursor/skills/` has step-by-step guides an agent can follow: running an event, creating an org folder,
and writing a lab the board can score. The command-line tools print JSON with `--json`, and `org.py check` and
`preflight.py` exit 1 when something needs fixing.

### Example prompts

Open the repo in your agent and ask in plain words. Some to start from:

**Try it out**

```text
Start the demo with a throwaway database and tell me the addresses for the board and the dashboard.
```

```text
Explain how a player's score is worked out, from the lines a lab prints to what the board shows.
```

**Brand it for your organization** (the `create-an-org-folder` skill)

```text
Create an org folder for Acme Corp in ../acme-org. Use the logo in ~/Downloads/acme.svg, our colours
#0b1f3a and #ff6b35, hide anyone at acme.com from the board, and show me the result in dark and light.
```

```text
Our brand font is in ~/fonts/acme-sans.woff2. Add it to the Acme theme and check that the org folder is valid.
```

**Build a lab the board can score** (the `write-a-scorable-lab` skill)

```text
I'm building a three-stage Instruqt track, my-team/haunted-cluster, with a bonus round at the end. Write the
game file and example setup and check scripts that print what the board needs.
```

```text
Here's the log from my test run (/tmp/test-run.txt). Stage 2 never shows as captured: find out why.
```

**Run an event** (the `run-an-event` skill)

```text
Set up a CTF called spring-ctf for tomorrow at 13:00 Europe/Berlin, using the riptide game, with invites
abc123 and def456. Six teams, so size the pot for that. Then run preflight and tell me what to fix.
```

```text
Team 3 just bought the A4 hint, and Team 5 the B2 answer key. Record both and tell me what's left in the pot.
```

```text
The event is over. Keep a replayable copy of the run, stop recording, and make a report without names that I
can share.
```

**Change the code**

```text
Add a "most improved" line to the board for the player who captured the most flags in the last ten minutes.
Keep the Python and JavaScript scoring in step, and add a test.
```

Agents follow the rules in `AGENTS.md`: they use a temporary database, and leave `instruqt` and your Instruqt
account alone, unless you ask them to work on a real event, as the prompts under "Run an event" do.

Before sending a change:

```bash
python3 -m unittest                      # the tests, about five seconds
python3 tools/check_private.py           # nothing private staged
git config core.hooksPath .githooks      # once: run that check before every commit
```

CI runs both on every pull request.

## License

Copyright 2026 Kalle Westerling. Licensed under the [Apache License, Version 2.0](LICENSE).

`assets/qrcode.js` is Kazuhiko Arase's QR code generator, under the MIT license (its notice is in the file).
