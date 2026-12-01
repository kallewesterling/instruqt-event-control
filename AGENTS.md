# AGENTS.md

Guidance for coding agents (and people) working in this repo. The README is the user guide; this is how to
change the code, and how to drive the app, without breaking the things that matter.

instruqt-event-control is a live leaderboard and facilitator dashboard for Capture the Flag events on Instruqt.
`serve.py` streams `instruqt track logs`, records every line in SQLite, and serves one page
(`ctf-leaderboard.html`) that scores players from those lines.

## Rules

1. **Standard library only.** Python 3.10+, no `pip install`, no npm, no build step. The page is one HTML file
   with its CSS and JavaScript inline; `assets/qrcode.js` is the only vendored code. Nothing newer than 3.10's
   syntax: in particular, no reusing an f-string's own quote inside its braces (3.12+). CI runs 3.10.
2. **No event data in the repo, ever.** `ctf.db`, names, emails, Instruqt participant and invite IDs, reports,
   runs, team photos, partner logos and licensed fonts stay on the laptop or in an org folder outside the repo.
   Demo data uses invented people at `.example` domains. Run `python3 tools/check_private.py` before committing;
   CI runs it too.
3. **Never touch the user's real database or Instruqt account unless asked.** Set `CTF_DB` to a temp file when
   experimenting. Don't start a live CTF, `instruqt` commands or the Instruqt API: they need the user's login and
   reach real participants. Replays (`examples/riptide-replay`) need neither.
4. **The server stays local and narrow.** It binds `127.0.0.1`, serves only `assets/` and the org folder (paths
   decoded, then resolved and contained), refuses `HEAD`, and refuses POSTs from other sites. Don't widen any of
   that; `tests/test_server.py` checks it.
5. **The log contract is parsed twice.** `ctf_report.py` (reports, `pot.py`, recorded runs) and the page's
   JavaScript ("turn log lines into progress", around line 1870) both read the same lines. Change one, change the
   other, and add a case to `tests/test_scoring.py`.
6. **Settings changes go through `ctfdb`.** `ctfdb.update_ctf` and `set_setting` record each change with its
   source (`cli`, `dashboard`, `import`) for the settings history. Don't write to the tables directly.
7. **Branding lives in org folders.** Nothing org-specific (names, colours, logos, fonts, staff domains) goes in
   the code. Add a token or option the page reads, then set it from `org.json` or a theme.

## Commands

```bash
python3 -m unittest                                  # all tests: ~5 s, no network, temp databases only
python3 tools/check_private.py                       # what's staged holds no event data, fonts or photos
python3 org.py check examples/lanternfish-labs       # an org folder: org.json, its files, themes and games
python3 org.py check                                 # just this repo's games/
python3 serve.py --org examples/lanternfish-labs     # the demo; press play on the dashboard's Countdown card
python3 examples/make_riptide_replay.py              # regenerate the demo run (seeded; a test checks it's current)
```

Turn on the pre-commit check once per clone: `git config core.hooksPath .githooks`.

After changing the page, look at it: start the demo with a temp database
(`CTF_DB=$(mktemp -d)/ctf.db python3 serve.py --org examples/lanternfish-labs --no-open --port 8123`), open
`http://localhost:8123/c/riptide-demo/?view=dashboard` and the board at `/c/riptide-demo/`, and check both the
dark and light themes.

## Where things are

| Path | Is |
| --- | --- |
| `serve.py` | HTTP server, log streaming (`Manager`, one event per CTF), replays, the API below |
| `ctf-leaderboard.html` | The board and the dashboard (`?view=dashboard`); see the map below |
| `ctfdb.py` | SQLite store: CTFs, log lines, names, purchases, settings and their history |
| `ctf.py`, `pot.py`, `preflight.py`, `ctf_report.py` | The command-line tools; each docstring starts with examples |
| `games.py`, `games/*.json` | What a game scores: labs, stages, the bonus stage, bonus names |
| `org.py` | Reads the org folder (`$EVENT_CONTROL_ORG` or `--org`), and `org.py check` |
| `deck.py` | Reads hint card names from a workshop's hints folder |
| `instruqt_api.py` | Instruqt's GraphQL API, for invite form names (needs the user's API key) |
| `examples/` | The demo org (`lanternfish-labs`), the demo run (`riptide-replay`) and its debrief |
| `tests/` | `unittest` tests; `tests/__init__.py` has `run()` for running a script against a temp database |
| `tools/check_private.py`, `.githooks/` | The privacy guard and the pre-commit hook that runs it |

`ctf-leaderboard.html`, top to bottom: theme tokens (`:root` blocks, line 11 on), the rest of the CSS, the board
and dashboard markup (`<div class="dash">`), then one script whose sections are marked `// ---------- name ----------`:
themes, log entries, turn log lines into progress (scoring), names, render, the dashboard tabs (sandboxes,
answers, event log, logs, settings history, who needs help, overview), status, live stream, time's up,
countdown, replay scrubber, links, partner logo, which CTF, wiring, pot simulator. Find one with
`grep -n -- "// ---------- " ctf-leaderboard.html`.

## Driving the app

Every script honours `CTF_DB` (the database) and `EVENT_CONTROL_ORG` (the org folder). Use `--json` where it
exists and read the exit code:

| Command | Gives |
| --- | --- |
| `ctf.py list --json` | Every CTF's settings, and which is current |
| `ctf.py games --json` | Every game: title, labs, stages, bonus |
| `pot.py --ctf <slug> status --json` | The pot: remaining, tier, spent, purchases, cards by team |
| `preflight.py <slug> --json` | Readiness checks `{ctf, fails, warns, checks}`; exits 1 on any FAIL |
| `org.py check <folder> --json` | Problems `[{level, where, message}]`; exits 1 on any ERROR |

Changes: `ctf.py add`, `ctf.py set <slug> key=value`, `ctf.py screen`, `pot.py buy|undo|import`. Destructive
ones ask for confirmation in their arguments (`ctf.py delete <slug> --yes`); don't add `--yes` without the user.

With `serve.py` running (default port 8000), the page's own API works for scripts too. Requests without an
`Origin` header are fine; POST bodies are JSON.

| Request | Does |
| --- | --- |
| `GET /api/ctfs`, `GET /api/runs` | CTFs; recorded runs |
| `GET /c/<slug>/events` | Server-sent events: `log` (one per line), `status`, `names`, `pot`, `config`, `setting`, `clock`, `auth`, `namesapi`, `ctfs` |
| `GET /c/<slug>/history`, `GET /c/<slug>/debrief` | Settings history; the debrief folder's documents |
| `POST /c/<slug>/pot` | `{"action": "buy", "team", "card", "kind", "cost"}`, or `undo`, `status`, `toggle` |
| `POST /c/<slug>/config` | `{"changes": {...}}`: the keys `ctf.py set` takes, nested (`{"pot": {"gold": 6000}}`) |
| `POST /c/<slug>/replay` | `{"action": "play" \| "pause" \| "restart" \| "seek", "at": <epoch ms>}` |
| `POST /c/<slug>/setting` | `{"key": "ctf-...", "value": ...}`: screen settings, like `ctf-link-join` |

## Skills

Step-by-step guides for the common jobs, in `.cursor/skills/` (plain Markdown, usable by any agent):

- `run-an-event`: set up, check and run a live CTF, then keep its run and report
- `create-an-org-folder`: brand the app for an organization: org.json, logos, a theme, games
- `write-a-scorable-lab`: what an Instruqt lab's scripts must print for the board to score it, and its game file

## Style

Match the code around you: short functions, plain names, docstrings that say what something is for, comments
only for what the code can't show. User-facing text (CLI output, the page) is plain English in full sentences,
says what to do next, and avoids jargon. Keep the README's "Running an event" and the `--help` text true when
behaviour changes.
