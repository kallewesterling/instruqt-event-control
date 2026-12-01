#!/usr/bin/env python3
"""Create and manage the CTFs that serve.py runs side by side.

    python3 ctf.py list                             # add --json to list and games for machine-readable output
    python3 ctf.py add spring-ctf --game lighthouse --track my-team/my-ctf-track \\
        --since 2026-11-12T13:00:00+00:00 --invite <invite id>
    python3 ctf.py add riptide-spring --game riptide --title "Operation Riptide" \\
        --since 2026-11-12T13:00:00+00:00 --invite <lab A invite> --invite <lab B invite>
    python3 ctf.py add riptide-replay --game riptide --replay examples/riptide-replay --speed 20
    python3 ctf.py games                            # the games a CTF can score, and their stages
    python3 ctf.py cards riptide-spring --from ../riptide/hints   # the deck's card names
    python3 ctf.py cards riptide-spring             # show its cards
    python3 ctf.py screen spring-ctf                # what its screen shows: links, team, partner logo
    python3 ctf.py screen spring-ctf --join https://example.com/join --survey https://example.com/feedback
    python3 ctf.py screen spring-ctf --partner https://example.com/logo.png   # downloaded into assets/
    python3 ctf.py screen spring-ctf --partner assets/partner-logo.png        # or --partner none
    python3 ctf.py screen spring-ctf --team "Marina Reyes|Facilitator|assets/team/marina-reyes.png" \\
        --team "Theo Brandt|Helper"                 # replaces the whole team; --team-label "Ask us|for help"
    python3 ctf.py set spring-ctf pot.start=8000 pot.gold=5600 pot.silver=3200
    python3 ctf.py set spring-ctf pot.flag_value=150 pot.earn_start=5000   # earn and spend; pot.flag_value=0 for spend only
    python3 ctf.py set spring-ctf pot.bonus_value=400   # what each bonus challenge completed pays in
    python3 ctf.py set spring-ctf streaming=no      # stop recording this one
    python3 ctf.py use spring-ctf                   # what / and pot.py open by default
    python3 ctf.py history spring-ctf               # what changed in its settings, when, and from where
    python3 ctf.py dump spring-ctf runs/spring-ctf  # log.txt, names.json and purchases.csv, replayable later
    python3 ctf.py archive spring-ctf               # hide it from the dropdown, keep its data
    python3 ctf.py delete spring-ctf --yes          # remove it and everything recorded for it

A game (games/*.json, and the org folder's games/) is what a CTF scores: its labs and their stages, which stage is
the bonus, and the bonus challenges. The org's "game" in org.json is the default, else Operation Riptide. A game with several labs is streamed from all of its tracks
(--game fills them in, or give --track once per track), and a player's labs are joined into one row when their
invites gave the same email; merges.json joins the rest. `set slug game=<name>` switches an existing CTF.

Hint and solution cards have a code, which purchases record, and a name, which the board shows next to it
("A9 The quiet one"). A CTF's deck is read from the workshop's hints folder with `cards --from`, or typed into
the dashboard's settings. Without one, the standard codes can be bought, unnamed.

A running serve.py notices new and changed CTFs within a few seconds.
"""
import argparse
import base64
import json
import mimetypes
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import ctfdb
import deck
import games
import org


def parse_value(text):
    low = text.strip().lower()
    if low in ("yes", "true", "on"):
        return True
    if low in ("no", "false", "off"):
        return False
    if re.fullmatch(r"-?\d+", low):
        return int(low)
    if re.fullmatch(r"-?\d+\.\d+", low):
        return float(low)
    return text


def partner_logo(value):
    """What the screen's partner setting should hold: a path the server can serve, a data URL, or "" for none.

    A URL is downloaded into assets/ and served from there. A file inside this folder is referred to by its path;
    one elsewhere is embedded, the way the page's own upload does it.
    """
    if value.strip().lower() in ("", "none", "off"):
        return ""
    if re.match(r"https?://", value):
        name = Path(urllib.parse.urlparse(value).path).name or "partner-logo.png"
        target = ctfdb.ROOT / "assets" / name
        req = urllib.request.Request(value, headers={"User-Agent": "ctf-leaderboard"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            target.write_bytes(resp.read())
        print(f"Downloaded {value} to {target.relative_to(ctfdb.ROOT)}")
        return str(target.relative_to(ctfdb.ROOT))
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"No such file: {value}")
    try:
        return str(path.relative_to(ctfdb.ROOT))
    except ValueError:
        kind = mimetypes.guess_type(path.name)[0] or "image/png"
        return f"data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"


def describe_screen(slug):
    s = ctfdb.get_settings(slug)
    shown = s.get("ctf-display") or {}
    partner = s.get("ctf-partner")
    partner = "(the default placeholder)" if partner is None else "(none)" if partner == "" else \
        "(an uploaded image)" if str(partner).startswith("data:") else partner
    lines = [f"{slug}",
             f"  join link    {s.get('ctf-link-join') or '(none)'}",
             f"  survey link  {s.get('ctf-link-survey') or '(none)'}",
             f"  partner logo {partner}",
             f"  team label   {(shown.get('teamLabel') or '').replace(chr(10), ' | ')}",
             f"  board theme  {s.get('ctf-board-theme') or org.default_theme()}",
             f"  staff shown  {'yes' if s.get('ctf-include-staff') else 'no (players at ' + ', '.join('@' + d for d in org.staff_domains()) + ' are hidden)'}",
             f"  hidden       {', '.join(k for k, v in (s.get('ctf-aliases') or {}).items() if v == '-') or '(nobody)'}",
             "  team"]
    lines += [f"    {m.get('name', '')} | {m.get('role', '')} | {m.get('image', '')}" for m in shown.get("team") or []] \
        or ["    (nobody)"]
    return "\n".join(lines)


def describe(c):
    flags = []
    if c["archived"]:
        flags.append("archived")
    if c["mode"] == "live":
        where = f"live {', '.join(ctfdb.tracks(c))} since {c['since']}" + ("" if c["streaming"] else " (not streaming)")
    else:
        where = f"replay of {c['replay']}"
    p = c["pot"]
    start = (f"{p['earn_start']} + {p['flag_value']} a flag" + (f", {p['bonus_value']} a bonus" if p["bonus_value"] else "")
             if p["flag_value"] or p["bonus_value"] else p["start"])
    pot = f"pot {start} (gold {p['gold']}, silver {p['silver']})" if p["enabled"] else "no pot"
    game = games.preset_of(c["game"]) or "its own game"
    return f"{c['slug']:<20} {c['title']} · {game} · {where} · {pot}" + (f" [{', '.join(flags)}]" if flags else "")


def describe_game(name):
    g = games.Game(name)
    lines = [name]
    for i, lab in enumerate(g.labs):
        stages = ", ".join(f"{n} {s}" + (" (bonus)" if g.offsets[i] + n == g.bonus_stage else "") for n, s in enumerate(lab["stages"]))
        head = f"{lab['name']} ({lab['track']})" if lab["track"] else lab["name"] or "Stages"
        lines.append(f"  {head}: {stages}")
    lines.append(f"  Bonus: {', '.join(f'{k} {v}' for k, v in g.bonus.items())} · {g.flags} flags")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for name, text in (("list", "show every CTF"), ("games", "show the games a CTF can score")):
        sub.add_parser(name, help=text).add_argument("--json", action="store_true", help="print it as JSON")

    add = sub.add_parser("add", help="create a CTF")
    add.add_argument("slug", help="short name used in its address, like spring-ctf")
    add.add_argument("--title")
    add.add_argument("--subtitle")
    add.add_argument("--event", help='the line above the title (default "Capture the Flag")')
    add.add_argument("--game", help=f"what it scores: {', '.join(games.PRESETS)}, or a JSON profile (default {games.DEFAULT})")
    add.add_argument("--track", action="append", default=[],
                     help="live: team-slug/track-slug (repeatable; default: the game's tracks)")
    add.add_argument("--since", help="live: where the log starts, a duration (4h) or a date and time")
    add.add_argument("--invite", action="append", default=[], help="live: invite ID to read names from (repeatable)")
    add.add_argument("--replay", metavar="PATH", help="make it a replay of a report folder, log export or saved CLI output")
    add.add_argument("--speed", type=float, help="replay: playback speed (0 opens at the end, paused)")
    add.add_argument("--countdown", help="replay: when the countdown started (11:29, or a date and time)")
    add.add_argument("--minutes", type=float, help="how long the countdown runs")
    add.add_argument("--no-pot", action="store_true", help="run without the shared hint pot")
    add.add_argument("--pot-start", type=int)
    add.add_argument("--gold", type=int, help="gold while at least this much is left")
    add.add_argument("--silver", type=int, help="silver while at least this much is left")
    add.add_argument("--flag-value", type=int, help="earn and spend: what each captured flag pays into the pot (default 0, spend only)")
    add.add_argument("--bonus-value", type=int, help="earn and spend: what each bonus challenge completed pays in (default 0)")
    add.add_argument("--earn-start", type=int, help="earn and spend: what the pot starts at")
    add.add_argument("--purchases", metavar="CSV", help="purchases to start with (for a replay, the ones made on the day)")
    add.add_argument("--cards", metavar="PATH", help="the deck's card names: the workshop's hints folder")

    st = sub.add_parser("set", help="change settings: key=value, with game, track, pot.start, pot.gold, pot.silver, pot.flag_value, pot.bonus_value, pot.earn_start, pot.enabled")
    st.add_argument("slug")
    st.add_argument("pairs", nargs="+", metavar="key=value")

    for name, text in (("use", "open this CTF by default"), ("archive", "hide it from the dropdown"), ("unarchive", "show it again")):
        sub.add_parser(name, help=text).add_argument("slug")
    dl = sub.add_parser("delete", help="remove a CTF and everything recorded for it")
    dl.add_argument("slug")
    dl.add_argument("--yes", action="store_true", help="really delete it")
    cards = sub.add_parser("cards", help="show a CTF's hint cards, or read them from the workshop's hints folder")
    cards.add_argument("slug")
    cards.add_argument("--from", dest="source", metavar="PATH", help="hints folder, its README.md, or its cards folder")
    cards.add_argument("--clear", action="store_true", help="go back to the standard codes, unnamed")
    sc = sub.add_parser("screen", help="show or change what the screen shows: the links, the team and the partner logo")
    sc.add_argument("slug")
    sc.add_argument("--join", help="the join link the screen shows, and makes a QR code of (empty for none)")
    sc.add_argument("--survey", help="the feedback link the screen shows, and makes a QR code of (empty for none)")
    sc.add_argument("--partner", help="partner logo: a URL (downloaded into assets/), a file, or none")
    sc.add_argument("--team", action="append", metavar="NAME|ROLE|IMAGE",
                    help="one team member, repeatable; replaces the whole team (role and image are optional)")
    sc.add_argument("--team-label", help='the label beside the team, "|" for a line break, like "Ask us|for help"')
    sc.add_argument("--board-theme", choices=org.theme_names(),
                    help="the board's theme, for every screen showing it (the dashboard's own is set in the browser)")
    sc.add_argument("--hide", action="append", metavar="PARTICIPANT_ID", help="hide a player from the board (repeatable)")
    sc.add_argument("--unhide", action="append", metavar="PARTICIPANT_ID", help="show a hidden player again (repeatable)")
    sc.add_argument("--include-staff", choices=("yes", "no"),
                    help="show players at the staff email domains (Instruqt's, and org.json's staffDomains), for test runs; "
                         "they're hidden by default")
    hist = sub.add_parser("history", help="what changed in a CTF's settings, newest first: when, from where, old and new")
    hist.add_argument("slug")
    dump = sub.add_parser("dump", help="write log.txt, names.json and purchases.csv to a folder")
    dump.add_argument("slug")
    dump.add_argument("folder")
    args = ap.parse_args()

    try:
        if args.command == "list":
            ctfs = ctfdb.list_ctfs()
            current = ctfdb.current_slug()
            if args.json:
                print(json.dumps([{**c, "current": c["slug"] == current} for c in ctfs], indent=2, ensure_ascii=False))
                return
            for c in ctfs:
                print(("* " if c["slug"] == current else "  ") + describe(c))
            if not ctfs:
                print("No CTFs yet. Add one with: python3 ctf.py add <name> --track <team/track>")
        elif args.command == "games":
            if args.json:
                print(json.dumps({name: {"title": g.get("title", ""), "subtitle": g.get("subtitle", ""), **games.profile(name)}
                                  for name, g in games.PRESETS.items()}, indent=2, ensure_ascii=False))
                return
            print("\n\n".join(describe_game(name) for name in games.PRESETS))
        elif args.command == "add":
            game = args.game
            if game and game not in games.PRESETS:
                game = games.profile(game)
            filled = games.new_ctf(game) if game else {}
            cfg = {k: v for k, v in {
                "title": args.title or filled.get("title"), "subtitle": args.subtitle, "event": args.event,
                "track": " ".join(args.track) or filled.get("track"), "game": game,
                "since": args.since, "replay": args.replay, "speed": args.speed, "countdown": args.countdown,
                "minutes": args.minutes,
            }.items() if v is not None}
            cfg["mode"] = "replay" if args.replay else "live"
            if args.cards:
                cfg["cards"] = deck.read(args.cards)
            if args.invite:
                cfg["invites"] = args.invite
            cfg["pot"] = {k: v for k, v in {"enabled": not args.no_pot, "start": args.pot_start, "gold": args.gold,
                                             "silver": args.silver, "flag_value": args.flag_value,
                                             "bonus_value": args.bonus_value, "earn_start": args.earn_start}.items() if v is not None}
            c = ctfdb.create_ctf(args.slug, cfg)
            if args.purchases:
                print(f"Imported {ctfdb.import_purchases(c['slug'], args.purchases)} purchases")
            print("Created " + describe(c))
        elif args.command == "set":
            changes = {}
            for pair in args.pairs:
                key, sep, value = pair.partition("=")
                if not sep:
                    raise ValueError(f"{pair} should be key=value")
                if key.startswith("pot."):
                    changes.setdefault("pot", {})[key[4:]] = parse_value(value)
                elif key == "game":
                    changes["game"] = value if value in games.PRESETS else games.profile(value)
                else:
                    changes[key] = parse_value(value)
            print("Updated " + describe(ctfdb.update_ctf(args.slug, changes, source="cli")))
        elif args.command == "cards":
            c = ctfdb.get_ctf(args.slug)
            if not c:
                raise ValueError(f"No CTF called {args.slug}")
            if args.source or args.clear:
                c = ctfdb.update_ctf(args.slug, {"cards": {} if args.clear else deck.read(args.source)}, source="cli")
            if c["cards"]:
                print(f"{args.slug}: {len(c['cards'])} cards")
                for code, name in c["cards"].items():
                    print(f"  {code}  {name}")
            else:
                print(f"{args.slug}: no deck, so the standard codes, unnamed: {', '.join(deck.DEFAULT_CODES)}")
        elif args.command == "use":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            ctfdb.set_meta("current", args.slug)
            print(f"{args.slug} opens by default now")
        elif args.command in ("archive", "unarchive"):
            print("Updated " + describe(ctfdb.update_ctf(args.slug, {"archived": args.command == "archive"}, source="cli")))
        elif args.command == "delete":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            if not args.yes:
                raise ValueError(f"This removes {args.slug} and everything recorded for it. Add --yes to go ahead, "
                                 f"or dump it first: ctf.py dump {args.slug} <folder>")
            ctfdb.delete_ctf(args.slug)
            print(f"Deleted {args.slug}")
        elif args.command == "screen":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            if args.join is not None:
                ctfdb.set_setting(args.slug, "ctf-link-join", args.join.strip(), source="cli")
            if args.survey is not None:
                ctfdb.set_setting(args.slug, "ctf-link-survey", args.survey.strip(), source="cli")
            if args.partner is not None:
                ctfdb.set_setting(args.slug, "ctf-partner", partner_logo(args.partner), source="cli")
            if args.include_staff is not None:
                ctfdb.set_setting(args.slug, "ctf-include-staff", args.include_staff == "yes", source="cli")
            if args.board_theme is not None:
                ctfdb.set_setting(args.slug, "ctf-board-theme", args.board_theme, source="cli")
            if args.hide or args.unhide:
                aliases = ctfdb.get_settings(args.slug).get("ctf-aliases") or {}
                for pid in args.hide or []:
                    aliases[pid.strip()] = "-"
                for pid in args.unhide or []:
                    if aliases.get(pid.strip()) == "-":
                        del aliases[pid.strip()]
                ctfdb.set_setting(args.slug, "ctf-aliases", aliases, source="cli")
            if args.team is not None or args.team_label is not None:
                shown = ctfdb.get_settings(args.slug).get("ctf-display") or {}
                shown.setdefault("teamLabel", ctfdb.TEAM_LABEL)
                if args.team_label is not None:
                    shown["teamLabel"] = "\n".join(p.strip() for p in args.team_label.split("|") if p.strip()) \
                        or ctfdb.TEAM_LABEL
                if args.team is not None:
                    team = []
                    for entry in args.team:
                        name, role, image = (p.strip() for p in (entry.split("|") + ["", ""])[:3])
                        if not name:
                            raise ValueError(f"--team {entry!r} has no name")
                        if image and org.file(image):
                            image = org.url(image)
                        elif image and not (ctfdb.ROOT / image).is_file():
                            print(f"Warning: {image} isn't a file in {ctfdb.ROOT.name}/ or the org folder, so that photo won't show")
                        team.append({"name": name, "role": role, "image": image})
                    shown["team"] = team
                ctfdb.set_setting(args.slug, "ctf-display", shown, source="cli")
            print(describe_screen(args.slug))
            if any(v is not None for v in (args.join, args.survey, args.partner, args.team, args.team_label,
                                           args.include_staff, args.hide, args.unhide, args.board_theme)):
                print("Restart serve.py to see the change: a running server keeps the screen settings it started with.")
        elif args.command == "history":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            rows = ctfdb.history(args.slug)
            width = max([len(r["key"]) for r in rows] + [3])
            # One line per change: a line break (the team label has one) shows as "|", as --team-label takes it.
            one_line = lambda v: ctfdb.shown(v).replace("\n", "|")
            for r in rows:
                when = datetime.fromisoformat(r["t"].replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                print(f"{when}  {r['source']:<9}  {r['key']:<{width}}  {one_line(r['old'])} -> {one_line(r['new'])}")
            if not rows:
                print(f"No changes recorded for {args.slug} yet. The history starts with the first change after it was "
                      f"created (or after this version of ctfdb.py).")
        elif args.command == "dump":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            folder = Path(args.folder)
            folder.mkdir(parents=True, exist_ok=True)
            entries = ctfdb.load_log(args.slug)
            (folder / "log.txt").write_text("".join(f"{e['t']} {e['p']} {e['s']}: {e['m']}\n" for e in entries))
            (folder / "names.json").write_text(json.dumps(ctfdb.load_names(args.slug), indent=2, ensure_ascii=False) + "\n")
            n = ctfdb.export_purchases(args.slug, folder / "purchases.csv")
            print(f"Wrote {len(entries)} log lines, the names and {n} purchases to {folder}/")
    except ValueError as exc:
        raise SystemExit(f"Error: {exc}")


if __name__ == "__main__":
    main()
