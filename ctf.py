#!/usr/bin/env python3
"""Create and manage the CTFs that serve.py runs side by side.

    python3 ctf.py list
    python3 ctf.py add demo-nov --title "Operation Lighthouse" --track lanternfish-labs/ctf-operation-lighthouse \\
        --since 2026-11-12T13:00:00+00:00 --invite abcdefinvite
    python3 ctf.py add riptide-demo --game riptide --title "Operation Riptide" \\
        --since 2026-11-12T13:00:00+00:00 --invite <lab A invite> --invite <lab B invite>
    python3 ctf.py add demo-oct --replay reports/ctf-run-2026-10-19 --purchases example-data/purchases-2026-10-19.csv
    python3 ctf.py games                            # the games a CTF can score, and their stages
    python3 ctf.py cards riptide-demo --from ../riptide/hints   # the deck's card names
    python3 ctf.py cards riptide-demo            # show its cards
    python3 ctf.py set demo-nov pot.start=8000 pot.gold=5600 pot.silver=3200
    python3 ctf.py set demo-nov pot.flag_value=150 pot.earn_start=5000   # earn and spend; pot.flag_value=0 for spend only
    python3 ctf.py set demo-nov streaming=no      # stop recording this one
    python3 ctf.py use demo-nov                   # what / and pot.py open by default
    python3 ctf.py dump demo-nov runs/demo-nov  # log.txt, names.json and purchases.csv, replayable later
    python3 ctf.py archive demo-oct                 # hide it from the dropdown, keep its data
    python3 ctf.py delete demo-oct --yes            # remove it and everything recorded for it

A game (games.py) is what a CTF scores: its labs and their stages, which stage is the bonus, and the bonus
challenges. Operation Lighthouse is the default. A game with several labs is streamed from all of its tracks
(--game fills them in, or give --track once per track), and a player's labs are joined into one row when their
invites gave the same email; merges.json joins the rest. `set slug game=<name>` switches an existing CTF.

Hint and solution cards have a code, which purchases record, and a name, which the board shows next to it
("A9 The quiet one"). A CTF's deck is read from the workshop's hints folder with `cards --from`, or typed into
the dashboard's settings. Without one, the standard codes can be bought, unnamed.

A running serve.py notices new and changed CTFs within a few seconds.
"""
import argparse
import json
import re
from pathlib import Path

import ctfdb
import deck
import games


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


def describe(c):
    flags = []
    if c["archived"]:
        flags.append("archived")
    if c["mode"] == "live":
        where = f"live {', '.join(ctfdb.tracks(c))} since {c['since']}" + ("" if c["streaming"] else " (not streaming)")
    else:
        where = f"replay of {c['replay']}"
    p = c["pot"]
    start = f"{p['earn_start']} + {p['flag_value']} a flag" if p["flag_value"] else p["start"]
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
    sub.add_parser("list", help="show every CTF")
    sub.add_parser("games", help="show the games a CTF can score")

    add = sub.add_parser("add", help="create a CTF")
    add.add_argument("slug", help="short name used in its address, like demo-nov")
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
    add.add_argument("--earn-start", type=int, help="earn and spend: what the pot starts at")
    add.add_argument("--purchases", metavar="CSV", help="purchases to start with (for a replay, the ones made on the day)")
    add.add_argument("--cards", metavar="PATH", help="the deck's card names: the workshop's hints folder")

    st = sub.add_parser("set", help="change settings: key=value, with game, track, pot.start, pot.gold, pot.silver, pot.flag_value, pot.earn_start, pot.enabled")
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
    dump = sub.add_parser("dump", help="write log.txt, names.json and purchases.csv to a folder")
    dump.add_argument("slug")
    dump.add_argument("folder")
    args = ap.parse_args()

    try:
        if args.command == "list":
            ctfs = ctfdb.list_ctfs()
            current = ctfdb.current_slug()
            for c in ctfs:
                print(("* " if c["slug"] == current else "  ") + describe(c))
            if not ctfs:
                print("No CTFs yet. Add one with: python3 ctf.py add <name> --track <team/track>")
        elif args.command == "games":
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
                                             "earn_start": args.earn_start}.items() if v is not None}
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
            print("Updated " + describe(ctfdb.update_ctf(args.slug, changes)))
        elif args.command == "cards":
            c = ctfdb.get_ctf(args.slug)
            if not c:
                raise ValueError(f"No CTF called {args.slug}")
            if args.source or args.clear:
                c = ctfdb.update_ctf(args.slug, {"cards": {} if args.clear else deck.read(args.source)})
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
            print("Updated " + describe(ctfdb.update_ctf(args.slug, {"archived": args.command == "archive"})))
        elif args.command == "delete":
            if not ctfdb.get_ctf(args.slug):
                raise ValueError(f"No CTF called {args.slug}")
            if not args.yes:
                raise ValueError(f"This removes {args.slug} and everything recorded for it. Add --yes to go ahead, "
                                 f"or dump it first: ctf.py dump {args.slug} <folder>")
            ctfdb.delete_ctf(args.slug)
            print(f"Deleted {args.slug}")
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
