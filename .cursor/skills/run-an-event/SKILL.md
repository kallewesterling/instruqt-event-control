---
name: run-an-event
description: Sets up, checks and runs a live Instruqt Capture the Flag event with instruqt-event-control, then keeps its recorded run and report. Use when the user wants to create a CTF, prepare for or run an event, record hint purchases, run preflight, or export a report.
---

# Run an event

A live event uses the user's real database and Instruqt login, so this is the one job where touching real data
is expected. Confirm with the user first: which database (`CTF_DB`, default `ctf.db` in the repo) and which org
folder (`EVENT_CONTROL_ORG` or `--org`). Use those in every command below.

```
Progress:
- [ ] 1. Gather the event's details
- [ ] 2. Create the CTF
- [ ] 3. Cards, pot and screen
- [ ] 4. Start serve.py and pass preflight
- [ ] 5. During the event
- [ ] 6. Afterwards: keep the run, export the report
```

## 1. Gather

Ask for what you can't find: the game (`python3 ctf.py games --json`), each lab's invite ID or link (for
names), when the event starts, the number of teams (for the pot), and the join and survey links. Pick a short
slug like `spring-ctf`.

## 2. Create

```bash
python3 ctf.py add spring-ctf --game riptide --title "Operation Riptide" \
  --since 2026-11-12T13:00:00+00:00 --invite <lab A invite> --invite <lab B invite>
```

`--since` must be before the first player starts; a few minutes early is right. The game fills in its tracks;
`--track team/track` (repeatable) overrides them. Check with `python3 ctf.py list --json`.

## 3. Cards, pot, screen

```bash
python3 ctf.py cards spring-ctf --from <workshop>/hints     # card names, if the workshop has a hints folder
python3 ctf.py set spring-ctf pot.start=10000 pot.gold=7000 pot.silver=4000   # ~2,000 a team; gold 70%, silver 40%
python3 ctf.py screen spring-ctf --join <join link> --survey <survey link>
```

`ctf.py screen --help` covers the team shown on screen, the partner logo and the board theme. Images belong in
the org folder; refer to them by path.

## 4. Start and check

Start the server in the background and leave it running: `python3 serve.py` (add `--no-open` if a browser
shouldn't open). Then:

```bash
python3 preflight.py spring-ctf --json
```

Fix every `FAIL` and re-run until `fails` is 0. Common ones:

| Check says | Do |
| --- | --- |
| Instruqt has logged you out | The user runs `instruqt auth login` (interactive; don't try it yourself) |
| The CLI says there's an update | The user runs `instruqt update` |
| Streaming is off | `python3 ctf.py set spring-ctf streaming=yes` |
| Log starts in the future | `python3 ctf.py set spring-ctf since=<earlier time>` |
| No API key (WARN) | Names then only come from active players; the key is the user's, in `$INSTRUQT_API_KEY` or the Keychain |

Give the user the two addresses it prints: the board for the room's screen, the dashboard for facilitators.

## 5. During

Record card purchases as facilitators call them out, and confirm the pot after each:

```bash
python3 pot.py --ctf spring-ctf buy "Team 3" A4 hint
python3 pot.py --ctf spring-ctf undo            # the last one, if it was a mistake
python3 pot.py --ctf spring-ctf status --json
```

Don't restart `serve.py` unless it has stopped: it resumes from the last recorded line, but the board blinks.

## 6. Afterwards

```bash
python3 ctf.py dump spring-ctf runs/spring-ctf   # log, names and purchases: replayable later
python3 ctf.py set spring-ctf streaming=no
```

Export the report from the dashboard ("Export report"), or with `python3 ctf_report.py --ctf spring-ctf`.
Both `runs/` and `reports/` hold participants' names and emails: they're ignored by git, and must never be
committed or shared without removing names (`ctf_report.py --anonymize`).
