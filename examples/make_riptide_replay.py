#!/usr/bin/env python3
"""Write examples/riptide-replay: a made-up hour of Operation Riptide (games/riptide.json), for demos and testing.

    python3 examples/make_riptide_replay.py          # the same run every time
    python3 examples/make_riptide_replay.py --seed 7 # another one

It writes the log lines a real run's labs print (see "The log contract" in the README), names.json for the
names an invite's form would give, and purchases.csv for the shared pot. Everyone in it is invented; emails
use .example domains. Only the standard library is used.
"""
import argparse
import csv
import json
import random
import string
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent / "riptide-replay"
START = datetime(2026, 6, 18, 9, 0, tzinfo=timezone.utc)
MINUTES = 60
GAME = json.loads((Path(__file__).resolve().parent.parent / "games" / "riptide.json").read_text())

PLAYERS = [
    ("Ana Lima", "northwind-shipping.example", .95), ("Ben Okafor", "harbor-analytics.example", .9),
    ("Cleo Park", "bluefin-bank.example", .85), ("Dev Shah", "tidewater-health.example", .8),
    ("Elif Kaya", "northwind-shipping.example", .75), ("Femi Adeyemi", "coralsoft.example", .7),
    ("Greta Lund", "harbor-analytics.example", .65), ("Hiro Tanaka", "bluefin-bank.example", .6),
    ("Isla Brown", "coralsoft.example", .55), ("Jonas Weber", "tidewater-health.example", .5),
    ("Kemi Bello", "northwind-shipping.example", .45), ("Luca Rossi", "coralsoft.example", .35),
    ("Mei Chen", "harbor-analytics.example", .3),
    # Hidden by default: a staff account (see examples/lanternfish-labs/org.json's staffDomains) ...
    ("Marina Reyes", "lanternfish.example", .9),
    # ... and someone who skipped the invite's form, so the board shows them as "Player N".
    (None, None, .5),
]
FAILS = {
    "Briefing": ["That's the ship's call sign, not the beacon's frequency.", "The beacon file is empty: run the scan first."],
    "Sonar Sweep": ["Only 3 of 5 contacts found. Widen the sweep.", "That contact is a whale, not a wreck."],
    "Cut the Nets": ["The net on port side is still attached.", "Propeller still fouled: check the second net."],
    "Surface Report": ["The report is missing the depth reading.", "Report submitted to the wrong channel."],
    "Pressure Check": ["Pressure is still above the safe limit.", "The valve is open, but the gauge wasn't reset."],
    "Lantern Code": ["The code decodes to gibberish: check the shift.", "Close, but the last two letters are swapped."],
    "Hidden Current": ["The drift log doesn't match the current you named.", "That's the surface current. Go deeper."],
    "The Wreck": ["The wreck's name is on the stern, not the bow.", "Right ship, wrong year."],
}
PASSES = {
    "Briefing": "Beacon frequency logged.", "Sonar Sweep": "All five contacts charted.",
    "Cut the Nets": "Propeller is free.", "Surface Report": "Report received at base.",
    "Pressure Check": "Hull pressure is steady.", "Lantern Code": "The lanterns spell DEEPER.",
    "Hidden Current": "Current found: it runs north-east at two knots.", "The Wreck": "It's the Mariana Star, lost in 1911.",
}
ANSWERS = {
    "Surface Report": [
        "We swept in a spiral from the last known position, because the contacts drifted with the tide.",
        "Cut the nets first, so the sonar wasn't picking up our own propeller.",
        "We guessed the beacon was on the old frequency, and it was.",
    ],
    "The Wreck": [
        "The current pointed us to the trench, and the lantern code told us which wreck.",
        "Matched the stern lettering against the harbour records from 1911.",
        "We read the drift log backwards to find where it sank.",
    ],
}
BONUS = {"A": "Completed. Reached 120 m.", "C": "Completed. Three knots tied.", "D": "Completed. Fire lit on the ridge.",
         "E": "Completed. X marks the spot."}


def ident(rng, n=12):
    return "".join(rng.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def card(lab_no, n):
    """The standard card codes (deck.py): A2 to A9 for Lab A's stages, B1 to B4 for Lab B's."""
    return f"B{n + 1}" if lab_no else f"A{n + 2}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--out", type=Path, default=OUT, help="where to write it (default examples/riptide-replay)")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    challenges = [[ident(rng) for _ in lab["stages"]] for lab in GAME["labs"]]
    bonus_lab, bonus_stage = GAME["bonus"]["lab"], GAME["bonus"]["stage"]
    end = START + timedelta(minutes=MINUTES)
    lines, names, purchases = [], {}, []

    def say(t, sandbox, text):
        if t < end + timedelta(minutes=2):
            lines.append((t, sandbox, text))

    for name, domain, skill in PLAYERS:
        t = START + timedelta(seconds=rng.randint(0, 300))
        sandboxes = []
        for lab_no, lab in enumerate(GAME["labs"]):
            sandbox = ident(rng)
            sandboxes.append(sandbox)
            if name:
                names[sandbox] = {"name": name, "email": f"{name.split()[0].lower()}.{name.split()[1].lower()}@{domain}"}
            say(t, sandbox, "Setting up environment")
            t += timedelta(seconds=rng.randint(40, 80))
            say(t, sandbox, "Terraform apply has been successful")
            for n, stage in enumerate(lab["stages"]):
                if t > end:
                    break
                t += timedelta(seconds=rng.randint(30, 90))
                say(t, sandbox, f"Executing action: setup for challenge: {challenges[lab_no][n]}")
                say(t, sandbox, "Starting script: setup-riptide")
                say(t, sandbox, f"setup-riptide: === Setting up Stage {n}: {stage} ===")
                t += timedelta(seconds=rng.randint(10, 30))
                say(t, sandbox, "Finished running script: setup-riptide")
                say(t, sandbox, "All scripts completed for action: setup")
                bonus = lab_no == bonus_lab and n == bonus_stage
                # Weaker players take longer and fail more; a few give up on a stage and skip it.
                t += timedelta(seconds=int(rng.uniform(140, 420) / (skill + .25)))
                fails = 0 if bonus else min(3, int(rng.expovariate(skill * 2.2)))
                if not bonus and fails >= 2 and rng.random() < .25:
                    if name and rng.random() < .8:
                        purchases.append((t - timedelta(seconds=60), name, card(lab_no, n), "solution"))
                    say(t, sandbox, f"Executing action: solve for challenge: {challenges[lab_no][n]}")
                    say(t, sandbox, "Starting script: solve-riptide")
                    say(t, sandbox, "All scripts completed for action: solve")
                    continue
                for f in range(fails):
                    say(t, sandbox, f"Executing action: check for challenge: {challenges[lab_no][n]}")
                    say(t, sandbox, "Starting script: check-riptide")
                    say(t + timedelta(seconds=6), sandbox, f"check-riptide: FAIL: {rng.choice(FAILS[stage])}")
                    say(t + timedelta(seconds=6), sandbox, "script was aborted")
                    if name and rng.random() < (.3, .6, .8)[f]:
                        purchases.append((t + timedelta(seconds=30), name, card(lab_no, n), "hint"))
                    t += timedelta(seconds=int(rng.uniform(60, 200) / (skill + .25)))
                say(t, sandbox, f"Executing action: check for challenge: {challenges[lab_no][n]}")
                say(t, sandbox, "Starting script: check-riptide")
                t += timedelta(seconds=7)
                if bonus:
                    done = 0
                    for k, bname in GAME["bonus_names"].items():
                        if k == "B":
                            right = rng.randint(1, 4) if rng.random() < skill else 0
                            say(t, sandbox, f"check-riptide: Bonus B ({bname}): {right}/4 correct" if right else
                                "check-riptide: Bonus B: 0/4 correct")
                            done += bool(right)
                        elif rng.random() < skill:
                            say(t, sandbox, f"check-riptide: Bonus {k} ({bname}): {BONUS[k]}")
                            done += 1
                        else:
                            say(t, sandbox, f"check-riptide: Bonus {k}: Not attempted.")
                    say(t, sandbox, f"check-riptide: Bonus challenges completed: {done}/{len(GAME['bonus_names'])}")
                else:
                    say(t, sandbox, f"check-riptide: Stage {n} complete! {PASSES[stage]}")
                    if stage in ANSWERS:
                        say(t, sandbox, "check-riptide: Your team's explanation, for the debrief:")
                        say(t, sandbox, f"check-riptide:     {rng.choice(ANSWERS[stage])}")
                say(t, sandbox, "Finished running script: check-riptide")
                say(t, sandbox, "All scripts completed for action: check")
            t += timedelta(seconds=rng.randint(20, 90))

    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    lines.sort(key=lambda x: x[0])
    (out / "log.txt").write_text("".join(f"{t:%Y-%m-%dT%H:%M:%S}Z {p} INFO: {m}\n" for t, p, m in lines))
    (out / "names.json").write_text(json.dumps(names, indent=2) + "\n")
    with (out / "purchases.csv").open("w", newline="") as handle:
        w = csv.writer(handle)
        w.writerow(["timestamp", "team", "card", "kind", "cost", "enabled"])
        hints = {}
        for t, team, code, kind in sorted(purchases)[:24]:
            hints[team] = hints.get(team, 0) + (kind == "hint")
            cost = 1000 if kind == "solution" else (100, 250, 500)[min(hints[team], 3) - 1]
            w.writerow([f"{t:%Y-%m-%dT%H:%M:%S}+00:00", team, code, kind, cost, ""])
    print(f"Wrote {len(lines)} log lines, {len(names)} names and {min(len(purchases), 24)} purchases to {out}")


if __name__ == "__main__":
    main()
