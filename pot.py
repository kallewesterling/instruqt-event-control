#!/usr/bin/env python3
"""Record and summarize shared hint purchases for the CTF pot.

    python3 pot.py buy "Team 3" A4 hint              # price inferred from the rules
    python3 pot.py buy "Team 3" A4 solution
    python3 pot.py buy "Team 3" A4 hint --cost 250   # override
    python3 pot.py undo                              # remove the last purchase
    python3 pot.py status                            # what is left, and who has what
    python3 pot.py status --json                     # the same, as JSON
    python3 pot.py export purchases.csv              # write the purchases out as CSV
    python3 pot.py import purchases.csv              # add purchases from a CSV

Purchases are kept per CTF in ctf.db. Without --ctf, the CTF last picked in the dashboard is used.
"""
import argparse
import csv
import difflib
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import ctf_report
import ctfdb
import deck

ROOT = Path(__file__).resolve().parent
VALID_KINDS = {"hint", "solution"}
KIND_LABEL = {"hint": "hint", "solution": "answer key"}
CSV_HEADER = ["timestamp", "team", "card", "kind", "cost"]


def warn_stderr(message):
    print(message, file=sys.stderr, flush=True)


def normalize_team(value):
    return "".join(ch for ch in value.lower().strip() if ch.isalnum())


def parse_cost(raw):
    value = int(str(raw).strip())
    if value < 0:
        raise ValueError("cost must be >= 0")
    return value


def parse_timestamp(value):
    text = str(value).strip()
    if not text:
        raise ValueError("timestamp is blank")
    datetime.fromisoformat(text)
    return text


def parse_enabled(raw):
    """The optional `enabled` column: blank or missing counts as enabled, so older files still read."""
    text = (raw or "").strip().lower()
    if text in {"", "yes", "y", "true", "1", "on"}:
        return True
    if text in {"no", "n", "false", "0", "off"}:
        return False
    raise ValueError(f"enabled {raw!r} should be yes or no")


def check_card(card, cards=None):
    card = str(card).strip().upper()
    valid = deck.codes(cards)
    if card not in valid:
        raise ValueError(f"Card must be one of: {', '.join(valid)}")
    return card


def cards_of(slug):
    ctf = ctfdb.get_ctf(slug)
    return ctf["cards"] if ctf else {}


def check_kind(kind):
    kind = str(kind).strip().lower()
    if kind not in VALID_KINDS:
        raise ValueError("Kind must be 'hint' or 'solution'")
    return kind


def parse_csv(path, warn=warn_stderr, cards=None):
    """Read a purchases.csv; a malformed row is skipped with a warning rather than stopping the import."""
    rows = []
    csv_path = Path(path)
    if not csv_path.exists():
        return rows
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not set(CSV_HEADER).issubset(set(reader.fieldnames or [])):
            if warn:
                warn(f"[pot] {csv_path.name}: missing one of {', '.join(CSV_HEADER)}")
            return rows
        for idx, raw in enumerate(reader):
            try:
                team = (raw.get("team") or "").strip()
                if not team:
                    raise ValueError("team is blank")
                rows.append({
                    "timestamp": parse_timestamp(raw.get("timestamp")),
                    "team": team,
                    "card": check_card(raw.get("card") or "", cards),
                    "kind": check_kind(raw.get("kind") or ""),
                    "cost": parse_cost(raw.get("cost")),
                    "enabled": parse_enabled(raw.get("enabled")),
                })
            except Exception as exc:  # noqa: BLE001 - keep reading the rest of the file
                if warn:
                    warn(f"[pot] {csv_path.name}:{idx + 2}: skipped malformed row: {exc}")
    return rows


def pot_config(slug):
    ctf = ctfdb.get_ctf(slug)
    return (ctf or ctfdb.default_config())["pot"]


def tier_for_remaining(remaining, cfg):
    if remaining >= cfg["gold"]:
        return "gold"
    if remaining >= cfg["silver"]:
        return "silver"
    return "bronze"


def earning(cfg):
    return cfg.get("flag_value", 0) > 0 or cfg.get("bonus_value", 0) > 0


def summarize(rows, cfg, flags=0, bonuses=0):
    """What is left: the start, plus what flags and bonus challenges paid in (earn and spend only), less what was
    bought, never below 0."""
    rows = [r for r in rows if r.get("enabled", True)]
    spent_total = sum(r["cost"] for r in rows)
    base = cfg["earn_start"] if earning(cfg) else cfg["start"]
    earned = flags * cfg.get("flag_value", 0) + bonuses * cfg.get("bonus_value", 0)
    pot_remaining = max(0, base + earned - spent_total)
    cards_by_team = defaultdict(list)
    for row in rows:
        cards_by_team[row["team"]].append(row["card"])
    cards_by_team = {team: cards for team, cards in sorted(cards_by_team.items(), key=lambda item: item[0].lower())}
    return {
        "spent_total": spent_total,
        "pot_remaining": pot_remaining,
        "cards_by_team": cards_by_team,
        "tier": tier_for_remaining(pot_remaining, cfg),
        "thresholds": {"gold": cfg["gold"], "silver": cfg["silver"]},
        "pot_start": cfg["start"],
        "flag_value": cfg.get("flag_value", 0),
        "bonus_value": cfg.get("bonus_value", 0),
        "earn_start": cfg.get("earn_start", 0),
        "earned": earned,
    }


def build_state(slug, cfg=None, flags=0, bonuses=0):
    """The pot from purchases. The board adds what flags and bonuses paid in itself, from the captures it has parsed."""
    rows = ctfdb.list_purchases(slug)
    state = summarize(rows, cfg or pot_config(slug), flags, bonuses)
    state["purchases"] = rows
    return state


def known_teams(slug, rows):
    """Names a purchase can be for: this CTF's players, their renames, its activity report, and earlier purchases."""
    teams = {}
    settings = ctfdb.get_settings(slug)
    for info in ctfdb.load_names(slug).values():
        if info.get("name"):
            teams.setdefault(info["name"], "players")
    for alias in (settings.get("ctf-aliases") or {}).values():
        if alias and alias != "-":
            teams.setdefault(alias, "renamed on the board")
    for info in (settings.get("ctf-people") or {}).values():
        person = ctf_report.person(info)
        if person["name"]:
            teams.setdefault(person["name"], "activity report")
    for row in rows:
        teams.setdefault(row["team"], "earlier purchases")
    return teams


def match_team(input_team, teams):
    if not teams:
        return input_team, "typed value (no known teams yet)"

    canonical = {normalize_team(name): [] for name in teams}
    for name in teams:
        canonical[normalize_team(name)].append(name)

    needle = normalize_team(input_team)
    exact = canonical.get(needle, [])
    if len(exact) == 1:
        return exact[0], teams[exact[0]]
    if len(exact) > 1:
        raise ValueError(f"'{input_team}' matches several teams: {', '.join(sorted(exact))}")

    close = difflib.get_close_matches(input_team, sorted(teams), n=3, cutoff=0.6)
    tip = f" Did you mean: {', '.join(close)}?" if close else ""
    raise ValueError(f"Unknown team '{input_team}'.{tip}")


def inferred_cost(rows, team, kind):
    if kind == "solution":
        return 1000
    prior_hints = sum(1 for r in rows if r["enabled"] and normalize_team(r["team"]) == normalize_team(team) and r["kind"] == "hint")
    return 100 if prior_hints == 0 else 500


def check_not_owned(rows, team, card, kind, cards=None, skip_id=None):
    """A team buys each half of a card once, and has no use for the hint once it holds the answer key."""
    mine = [r for r in rows if r["enabled"] and r.get("id") != skip_id and r["card"] == card
            and normalize_team(r["team"]) == normalize_team(team)]
    label = deck.label(card, cards)
    if any(r["kind"] == kind for r in mine):
        raise ValueError(f"{team} already bought the {KIND_LABEL[kind]} for {label}.")
    if kind == "hint" and any(r["kind"] == "solution" for r in mine):
        raise ValueError(f"{team} already has the answer key for {label}, so the hint would add nothing.")


def append_purchase(slug, team, card, kind, cost=None, exact=False):
    """`exact` takes the team name as given, for the dashboard, whose dropdown lists the board's own names."""
    rows = ctfdb.list_purchases(slug)
    if exact:
        matched_team, source = team.strip(), "dashboard"
        if not matched_team:
            raise ValueError("Pick a team")
    else:
        matched_team, source = match_team(team, known_teams(slug, rows))
    cards = cards_of(slug)
    card, kind = check_card(card, cards), check_kind(kind)
    check_not_owned(rows, matched_team, card, kind, cards)
    final_cost = parse_cost(cost) if cost is not None else inferred_cost(rows, matched_team, kind)
    stamp = datetime.now().replace(microsecond=0).isoformat()
    ctfdb.add_purchase(slug, stamp, matched_team, card, kind, final_cost)
    message = f"Recorded: {matched_team} ({source}) bought {kind} {deck.label(card, cards)} for {final_cost}"
    print(message)
    return message


def update_purchase(slug, row_id, timestamp, changes):
    """Edit one line. The timestamp must still match, in case the line was changed elsewhere meanwhile.

    Changing the kind without giving a cost reprices the line by the rules, counting the team's earlier hints.
    """
    rows = ctfdb.list_purchases(slug)
    row = next((r for r in rows if r["id"] == row_id), None)
    if not row or row["timestamp"] != timestamp:
        raise ValueError("That purchase changed since the dashboard last read it. Try again.")
    fields = {}
    if "team" in changes:
        fields["team"] = str(changes["team"]).strip()
        if not fields["team"]:
            raise ValueError("Team can't be blank")
    if "card" in changes:
        fields["card"] = check_card(changes["card"], cards_of(slug))
    if "kind" in changes:
        fields["kind"] = check_kind(changes["kind"])
    if "cost" in changes:
        fields["cost"] = parse_cost(changes["cost"])
    elif "kind" in changes:
        earlier = [r for r in rows if r["id"] < row_id]
        fields["cost"] = inferred_cost(earlier, fields.get("team", row["team"]), fields["kind"])
    if "enabled" in changes:
        fields["enabled"] = bool(changes["enabled"])
    after = {**row, **fields}
    if after["enabled"] and {"team", "card", "kind", "enabled"} & fields.keys():
        check_not_owned(rows, after["team"], after["card"], after["kind"], cards_of(slug), skip_id=row_id)
    ctfdb.update_purchase(slug, row_id, fields)


def undo_last(slug):
    rows = ctfdb.list_purchases(slug)
    if not rows:
        print("Nothing to undo: no purchases yet.")
        return
    removed = rows[-1]
    ctfdb.delete_purchase(slug, removed["id"])
    print(f"Removed last purchase: {removed['team']} {removed['kind']} {deck.label(removed['card'], cards_of(slug))} ({removed['cost']})")


def flags_captured(slug):
    """Flags captured, and bonus challenges completed, by the players on the board, read from the CTF's recorded log."""
    ctf = ctfdb.get_ctf(slug)
    entries = ctfdb.load_log(slug)
    if not entries:
        return 0, 0
    settings = ctfdb.get_settings(slug)
    names = {pid: {**n, **({"alias": settings["ctf-aliases"][pid]} if pid in (settings.get("ctf-aliases") or {}) else {})}
             for pid, n in ctfdb.load_names(slug).items()}
    report = ctf_report.analyse(entries, names, game=ctf["profile"], include_staff=bool(settings.get("ctf-include-staff")))
    flags = sum(p["flags"] for p in report["players"])
    bonuses = sum(sum(1 for it in p["bonus"].values() if it["ok"]) for p in report["players"])
    return flags, bonuses


def status(slug, as_json=False):
    cfg = pot_config(slug)
    flags, bonuses = flags_captured(slug) if earning(cfg) else (0, 0)
    state = build_state(slug, cfg, flags, bonuses)
    if as_json:
        print(json.dumps({"ctf": slug, "config": cfg, "flags": flags, "bonuses": bonuses, **state}, indent=2, ensure_ascii=False))
        return
    print(f"CTF:            {slug}")
    if earning(cfg):
        print(f"Pot start:      {cfg['earn_start']} (earn and spend)")
        print(f"Earned:         {state['earned']} ({flags} flags x {cfg['flag_value']}"
              f" + {bonuses} bonus challenges x {cfg.get('bonus_value', 0)})")
    else:
        print(f"Pot start:      {state['pot_start']}")
    print(f"Spent total:    {state['spent_total']}")
    print(f"Pot remaining:  {state['pot_remaining']} ({state['tier']})")
    print(f"Thresholds:     gold>={cfg['gold']}, silver>={cfg['silver']}, bronze<{cfg['silver']}")
    disabled = sum(1 for r in state["purchases"] if not r["enabled"])
    if disabled:
        print(f"Disabled lines: {disabled} (not counted)")
    if not state["cards_by_team"]:
        print("Cards by team:  none")
        return
    print("Cards by team:")
    names = cards_of(slug)
    for team, cards in state["cards_by_team"].items():
        print(f"  - {team}: {', '.join(deck.label(c, names) for c in cards)}")


def resolve_ctf(slug):
    slug = slug or ctfdb.current_slug()
    if not slug:
        raise ValueError("There are no CTFs yet. Create one with ctf.py add, or start serve.py.")
    ctf = ctfdb.get_ctf(slug)
    if not ctf:
        known = ", ".join(c["slug"] for c in ctfdb.list_ctfs()) or "none"
        raise ValueError(f"No CTF called {slug}. Known: {known}")
    if not ctf["pot"]["enabled"]:
        print(f"Note: the pot is switched off for {slug}, so the board won't show this.", file=sys.stderr)
    return slug


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ctf", help="which CTF (default: the one last picked in the dashboard)")
    sub = ap.add_subparsers(dest="command", required=True)

    buy = sub.add_parser("buy", help="record a purchase")
    buy.add_argument("team")
    buy.add_argument("card")
    buy.add_argument("kind", choices=sorted(VALID_KINDS))
    buy.add_argument("--cost", type=int, help="override the inferred default cost")

    sub.add_parser("undo", help="remove the last purchase")
    sub.add_parser("status", help="show pot remaining and cards by team").add_argument(
        "--json", action="store_true", help="print it as one JSON object")
    exp = sub.add_parser("export", help="write the purchases to a CSV file")
    exp.add_argument("csv")
    imp = sub.add_parser("import", help="add the purchases in a CSV file")
    imp.add_argument("csv")
    imp.add_argument("--replace", action="store_true", help="remove this CTF's purchases first")
    args = ap.parse_args()

    try:
        slug = resolve_ctf(args.ctf)
        if args.command == "buy":
            append_purchase(slug, args.team, args.card, args.kind, args.cost)
        elif args.command == "undo":
            undo_last(slug)
        elif args.command == "status":
            status(slug, args.json)
        elif args.command == "export":
            print(f"Wrote {ctfdb.export_purchases(slug, args.csv)} purchases to {args.csv}")
        elif args.command == "import":
            print(f"Imported {ctfdb.import_purchases(slug, args.csv, replace=args.replace, warn=warn_stderr)} purchases into {slug}")
    except Exception as exc:  # noqa: BLE001 - CLI should fail with a short actionable error
        raise SystemExit(f"Error: {exc}")


if __name__ == "__main__":
    main()
