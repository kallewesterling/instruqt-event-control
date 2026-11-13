#!/usr/bin/env python3
"""Package the log of a CTF run into a report of what every participant actually did.

    python3 ctf_report.py                                  # the CTF last picked in the dashboard
    python3 ctf_report.py --ctf demo-nov                 # a CTF recorded in ctf.db
    python3 ctf_report.py --fetch --since 2026-10-19T09:00:00Z --until 2026-10-19T11:00:00Z
    python3 ctf_report.py saved-log.txt instruqt-logs-export.json --names names.csv

It writes a folder and a .zip with the same contents:

    report.html        overview, standings, a progress chart, stage-by-stage stats with the most
                       common failure messages, and each participant's step-by-step workflow
    participants.csv   one row per participant: score, time per stage, attempts, skips
    attempts.csv       every check a participant pressed, with its result and exact message
    timeline.csv       every step of every workflow (lab started, stage opened, check, skip, ...)
    log.txt            the raw log lines the report was built from
    settings-history.csv  every change to the CTF's settings (pot, countdown, links...), when and from where
                       (for a CTF in ctf.db; the same as `ctf.py history`)
    names.json         the names used, so the report can be rebuilt later (not with --anonymize)

Names come from an Instruqt activity report (names.csv), names serve.py saw from a CTF's invites
(kept in ctf.db, or a names.json beside a log), or a JSON file of {participant id: name}; a name of
"-" hides that player.
merges.json ({"restarted sandbox id": "original participant id"}) joins a restarted lab to the
player's first one, as on the leaderboard. In a game with several labs (games.py), a player's labs are
also joined when their invites give the same email. Only the standard library is used.
"""
import argparse
import base64
import csv
import html
import io
import json
import re
import statistics
import subprocess
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import games

ROOT = Path(__file__).resolve().parent
LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s+(\S+)\s+([A-Z]+):\s?(.*)$")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
SETUP = re.compile(r"=== Setting up Stage (\d+)(?::\s*([^=]*?))?\s*(?:===.*)?$")
DEFAULT_TRACK = "lanternfish-labs/ctf-operation-lighthouse"

EXCLUDE_EMAIL = [re.compile(r"@instruqt\.com$", re.I), re.compile(r"@lanternfish\.example$", re.I)]
UNITS = {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3}
MIN_IMAGE_BYTES = 1e6


# ---------- reading logs and names ----------

def entry(ts, pid, severity, message):
    return {"t": ts + "Z", "p": pid, "s": severity, "m": message}


def read_log_text(text):
    """Read an Instruqt log export (JSON) or saved `instruqt track logs` output."""
    if text.lstrip().startswith("{"):
        out = []
        for e in json.loads(text).get("entries", []):
            pid = e.get("sandboxId") or e.get("payload", {}).get("participant_id", "")
            out.append(entry(e["timestamp"][:19], pid, e.get("severity", "INFO"), e.get("message", "")))
        return out
    return [entry(*m.groups()) for m in map(LINE.match, (ANSI.sub("", l).strip() for l in text.splitlines())) if m]


def dedupe(entries):
    seen, out = set(), []
    for e in sorted(entries, key=lambda e: e["t"]):
        key = (e["t"], e["p"], e["m"])
        if key not in seen and e["p"]:
            seen.add(key)
            out.append(e)
    return out


def fetch_logs(cli, track, since, until=None, idle=15, timeout=600):
    """Run `instruqt track logs`, which tails forever, and stop once the backlog has been read."""
    cmd = [cli, "track", "logs", track, "--since", since]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines, last, problems = [], [time.monotonic()], []

    def read():
        for raw in proc.stdout:
            line = ANSI.sub("", raw).strip()
            last[0] = time.monotonic()
            if LINE.match(line):
                lines.append(line)
            elif line and not line.startswith("==>"):
                problems.append(line)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    started = time.monotonic()
    while reader.is_alive() and time.monotonic() - last[0] < idle and time.monotonic() - started < timeout:
        time.sleep(0.5)
    proc.terminate()
    if not lines and problems:
        raise SystemExit(f"instruqt track logs: {problems[-1]}")
    entries = read_log_text("\n".join(lines))
    return [e for e in entries if not until or e["t"] <= until]


def load_names(path):
    """Read names from an activity report CSV or a JSON file into {participant id: info}."""
    text = Path(path).read_text(encoding="utf-8-sig")
    out = {}
    if text.lstrip().startswith("{"):
        for pid, v in json.loads(text).items():
            out[pid] = {"alias": v} if isinstance(v, str) else v
        return out
    for r in csv.DictReader(io.StringIO(text)):
        pid = (r.get("participant_id") or "").strip()
        if not pid:
            continue
        display = (r.get("user_display_name") or "").split()
        out[pid] = {
            "first": r.get("form_first_name") or (display[0] if display else ""),
            "last": r.get("form_last_name") or " ".join(display[1:]),
            "company": r.get("form_company_name") or "",
            "email": (r.get("form_email") or r.get("user_email") or "").lower(),
        }
    return out


def tidy(word):
    """'REYES' and 'reyes' become 'Reyes'; 'McDonald' stays as typed."""
    if word.isupper() or word.islower():
        return re.sub(r"(^|[-'])(\w)", lambda m: m.group(1) + m.group(2).upper(), word.lower())
    return word


def person(info):
    """Turn whatever we know about a participant into {name, email, company}."""
    info = info or {}
    email = info.get("email", "")
    if info.get("first"):
        name = " ".join(tidy(w) for w in f"{info['first']} {info.get('last', '')}".split())
    elif info.get("name") and not re.match(r"<?anonymous\b", info["name"], re.I):
        name = " ".join(tidy(w) for w in info["name"].split())
    elif email:
        name = " ".join(tidy(w) for w in re.split(r"[._+]+", email.split("@")[0]) if w)
    else:
        name = ""
    return {"name": name, "email": email, "company": info.get("company", "")}


# ---------- turning log lines into workflows ----------

def image_bytes(text):
    m = re.match(r"^([\d.]+)\s*([kmgt]i?b|b)\b", str(text).strip(), re.I)
    return float(m.group(1)) * UNITS[m.group(2).lower()] if m and m.group(2).lower() in UNITS else None


def bonus_item(key, named, rest):
    """Passed bonuses print "Bonus X (Name): ..."; misses print "Bonus X: <reason>"."""
    b = re.match(r"^(\d)/4 correct", rest)
    correct = int(b.group(1)) if b else None
    return {
        "ok": bool(named) and correct != 0,
        "part": correct is not None and 0 < correct < 4,
        "correct": correct,
        "bytes": image_bytes(rest) if key == "A" and named else None,
        "detail": f"{correct}/4 correct" if b else (rest if named and not rest.startswith("Completed") else "Completed" if named else rest),
    }


def bonus_points(items):
    return sum((it["correct"] if k == "B" and it["correct"] is not None else 1) for k, it in items.items() if it["ok"])


def best_bonus(sets):
    """A player whose lab was restarted has bonus results from several sandboxes; keep the best of each."""
    out = {}
    for items in sets:
        for k, it in items.items():
            cur = out.get(k)
            better = cur is None or (it["ok"] and not cur["ok"]) or (it["ok"] == cur["ok"] and (
                (it["correct"] or 0) > (cur["correct"] or 0) if k == "B"
                else k == "A" and it["bytes"] and (not cur["bytes"] or it["bytes"] < cur["bytes"])))
            if better:
                out[k] = it
    return out


def ts(t):
    return datetime.fromisoformat(t.replace("Z", "+00:00"))


def failure_kind(message):
    """Group failure messages that only differ in the value a player typed."""
    first = re.split(r"(?<=[.!?])\s", message, maxsplit=1)[0]
    return re.sub(r"'[^']*'", "'…'", first)


def lab_names(entries, game):
    """Which lab each sandbox plays, and which stage each Instruqt challenge is, from what the setup scripts print."""
    challenge_stage, setup_for, sandbox_lab = {}, {}, {}
    for e in entries:
        if m := re.match(r"Executing action: setup for challenge: (\S+)", e["m"]):
            setup_for[e["p"]] = m.group(1)
        elif (m := re.match(r"setup-\S+: (.*)$", e["m"])) and (st := SETUP.match(m.group(1))):
            lab = game.lab_for(int(st.group(1)), st.group(2) or "", sandbox_lab.get(e["p"]))
            if lab is None:
                continue
            sandbox_lab[e["p"]] = lab
            s = game.stage(lab, int(st.group(1)))
            if s is not None and e["p"] in setup_for:
                challenge_stage[setup_for[e["p"]]] = s
    # A sandbox whose setup output was missed still ran challenges that other sandboxes set up.
    for e in entries:
        if (m := re.match(r"Executing action: \w+ for challenge: (\S+)", e["m"])) and m.group(1) in challenge_stage:
            sandbox_lab.setdefault(e["p"], game.lab_of[challenge_stage[m.group(1)]])
    return challenge_stage, sandbox_lab


def email_joins(entries, names, merges):
    """{sandbox: the player id it joins}, for sandboxes whose invites gave the same email as an earlier one."""
    first = {}
    for e in entries:
        first.setdefault(merges.get(e["p"], e["p"]), e["t"])
    owner, joins = {}, {}
    for pid in sorted(first, key=first.get):
        email = person(names.get(pid))["email"].lower()
        if email and owner.setdefault(email, pid) != pid:
            joins[pid] = owner[email]
    return joins


def analyse(entries, names=None, merges=None, cutoff=None, include_hidden=False, anonymize=False, spent=None,
            game=None, include_staff=False):
    """Rebuild every participant's workflow from the log, scored the way the leaderboard scores it.

    cutoff (an ISO time) is when time was up: later captures stay in the workflow, marked late,
    but don't count towards the standings.
    spent maps participant ids to what they took from the shared pot, for runs with the pot on;
    it breaks ties after flags and bonus points, as on the board.
    game is a games.Game, a preset name or a profile; Operation Lighthouse if not given.
    """
    g = game if isinstance(game, games.Game) else games.Game(game)
    names, merges = names or {}, merges or {}
    entries = dedupe(entries)
    challenge_stage, sandbox_lab = lab_names(entries, g)
    multi = len(g.labs) > 1
    # The same email joins sandboxes into one player, also on a one-lab game: a restarted lab keeps its earlier
    # flags (decided 2026-11-10). A skip of an already-captured stage is a fast-forward, not a skip.
    joins = email_joins(entries, names, merges)

    players, actions = {}, {}

    def stage_of(sandbox, number):
        s = g.stage(sandbox_lab.get(sandbox, 0), number)
        return number if s is None else s

    def player(sandbox, t):
        pid = merges.get(sandbox, sandbox)
        pid = joins.get(pid, pid)
        p = players.get(pid)
        if p is None:
            p = players[pid] = {"id": pid, "start": t, "last": t, "sandboxes": [], "stage": None, "opened": {},
                                "solved": {}, "skipped": {}, "attempts": [], "events": [], "bonus_by_sandbox": {}}
        if sandbox not in p["sandboxes"]:
            p["sandboxes"].append(sandbox)
        p["last"] = t
        return p

    def event(p, t, kind, text, stage=None, detail=""):
        p["events"].append({"t": t, "kind": kind, "text": text, "stage": stage, "detail": detail})

    stage_label = g.label

    def close(sandbox, how):
        a = actions.pop(sandbox, None)
        if not a:
            return
        p, t, s, out = a["player"], a["t"], a["stage"], a["lines"]
        late = bool(cutoff and t > cutoff)
        if a["kind"] == "setup":
            if s is None:
                return
            again = s in p["opened"]
            p["opened"].setdefault(s, t)
            p["stage"] = s
            restarted = len(p["sandboxes"]) > 1 and sandbox != p["sandboxes"][0]
            text = f"Opened {stage_label(s)}" + (" again" + (" in the restarted lab" if restarted else "") if again else "")
            event(p, t, "open", text + (" (setup didn't finish)" if how == "aborted" else ""), s)
        elif a["kind"] == "solve":
            if s is None:
                return
            if s in p["solved"]:
                event(p, t, "forward", f"Fast-forwarded {stage_label(s)} (already captured)", s)
            else:
                p["skipped"].setdefault(s, t)
                event(p, t, "skip", f"Skipped {stage_label(s)}", s)
        elif a["kind"] == "check":
            fail = next((l[6:] for l in out if l.startswith("FAIL: ")), None)
            done = next((re.match(r"Stage (\d) complete!\s*(.*)", l) for l in out if re.match(r"Stage \d complete!", l)), None)
            bonus = next((re.match(r"Bonus challenges completed: (\d+)/(\d+)", l) for l in out if l.startswith("Bonus challenges completed")), None)
            if done:
                s = stage_of(sandbox, int(done.group(1)))
            attempt = {"t": t, "sandbox": sandbox, "stage": s, "late": late, "message": ""}
            if done:
                repeat = s in p["solved"]
                attempt.update(result="repeat" if repeat else "pass", message=done.group(0))
                if repeat:
                    event(p, t, "forward", f"Passed the {stage_label(s)} check again in the restarted lab", s)
                else:
                    if not late:
                        p["solved"][s] = t
                    event(p, t, "capture", f"Captured the {stage_label(s)} flag" + (" after time was up" if late else ""),
                          s, done.group(2))
            elif bonus:
                items = {}
                for l in out:
                    if m := re.match(r"Bonus ([A-Z])( \([^)]*\))?: (.*)$", l):
                        items[m.group(1)] = bonus_item(m.group(1), m.group(2), m.group(3))
                if not late:
                    p["bonus_by_sandbox"][sandbox] = items
                summary = ", ".join(f"{k} {'✓' if it['ok'] else '½' if it['part'] else '✗'} {it['detail']}" for k, it in sorted(items.items()))
                attempt.update(result="bonus", message=f"{bonus.group(1)}/{bonus.group(2)} bonus challenges: {summary}", items=items)
                event(p, t, "bonus", f"Checked {g.bonus_label}: {bonus.group(1)}/{bonus.group(2)} completed" + (" after time was up" if late else ""),
                      g.bonus_stage, summary)
            elif fail is not None or how == "aborted":
                attempt.update(result="fail", message=fail or "The check failed without a message")
                event(p, t, "fail", f"Check failed on {stage_label(s)}", s, attempt["message"])
            elif how == "done":
                attempt.update(result="pass", message="Check passed")
                event(p, t, "check", f"Check passed on {stage_label(s)}", s)
            else:
                attempt.update(result="running", message="Still running when the log ends")
                event(p, t, "check", f"Pressed Check on {stage_label(s)} (still running when the log ends)", s)
            p["attempts"].append(attempt)

    for e in entries:
        sandbox, t, m = e["p"], e["t"], e["m"]
        p = player(sandbox, t)
        if m == "Setting up environment":
            lab = sandbox_lab.get(sandbox)
            earlier = {sandbox_lab.get(s) for s in p["sandboxes"] if s != sandbox}
            if sandbox == p["sandboxes"][0]:
                text = "Started the lab" + (f" ({g.labs[lab]['name']})" if multi and lab is not None else "")
            elif multi and lab is not None and lab not in earlier:
                text = f"Started {g.labs[lab]['name']} (sandbox {sandbox})"
            else:
                text = f"Restarted the lab (new sandbox {sandbox})"
            event(p, t, "lab", text)
        elif m.startswith("Running terraform destroy"):
            event(p, t, "lab", "The lab was stopped")
        elif am := re.match(r"Executing action: (\w+) for challenge: (\S+)", m):
            close(sandbox, "interrupted")
            kind, challenge = am.groups()
            stage = challenge_stage.get(challenge, p["stage"])
            if kind in ("setup", "check", "solve"):
                actions[sandbox] = {"kind": kind, "player": p, "t": t, "stage": stage, "lines": []}
        elif sandbox in actions:
            if m.startswith("All scripts completed for action"):
                close(sandbox, "done")
            elif m == "script was aborted":
                close(sandbox, "aborted")
            elif sm := re.match(r"(?:setup|check|solve)-\S+: (.*)$", m):
                actions[sandbox]["lines"].append(sm.group(1))
                if (st := SETUP.match(sm.group(1))) and actions[sandbox]["stage"] is None:
                    actions[sandbox]["stage"] = stage_of(sandbox, int(st.group(1)))
    for sandbox in list(actions):
        close(sandbox, "unfinished")

    # Names, hiding, scoring.
    staff = []
    for p in players.values():
        info = names.get(p["id"]) or next((names[s] for s in p["sandboxes"] if s in names), {})
        alias = info.get("alias")
        who = person(info)
        if alias and alias != "-":
            who["name"] = alias
        p.update(who)
        is_staff = any(rx.search(who["email"]) for rx in EXCLUDE_EMAIL) or who["company"].lower() == "test"
        p["hidden"] = alias == "-" or (is_staff and not include_staff)
        if p["hidden"]:
            staff.append(p["id"])
        p["flags"] = len(p["solved"])
        p["bonus"] = best_bonus(p["bonus_by_sandbox"].values())
        p["bonus_points"] = bonus_points(p["bonus"])
        p["done"] = bool(p["bonus_by_sandbox"])
        captures = list(p["solved"].values()) + [a["t"] for a in p["attempts"] if a["result"] == "bonus" and not a["late"]]
        p["last_capture"] = max(captures) if captures else None
        p["elapsed"] = (ts(p["last_capture"]) - ts(p["start"])).total_seconds() if captures else None

    shown = [p for p in players.values() if include_hidden or not p["hidden"]]
    sizes = [p["bonus"]["A"]["bytes"] for p in shown if p["bonus"].get("A", {}).get("bytes") and p["bonus"]["A"]["bytes"] >= MIN_IMAGE_BYTES]
    smallest = min(sizes) if sizes else None
    for p in shown:
        p["smallest"] = smallest is not None and p["bonus"].get("A", {}).get("bytes") == smallest
        p["bonus_points"] += p["smallest"]

    shown.sort(key=lambda p: p["start"])
    for i, p in enumerate(shown, 1):
        p["number"] = i
        if anonymize or not p["name"]:
            p["name"] = f"Player {i}"
        if anonymize:
            p["email"] = p["company"] = ""
    spent = spent or {}
    shown.sort(key=lambda p: (-p["flags"], -p["bonus_points"], spent.get(p["id"], 0),
                              p["elapsed"] if p["elapsed"] is not None else 1e12, p["start"]))
    for i, p in enumerate(shown, 1):
        p["rank"] = i

    # The same email on several labs is usually one person who started over.
    by_email = {}
    for p in shown:
        if p["email"]:
            by_email.setdefault(p["email"], []).append(p)
    for group in by_email.values():
        for p in group:
            p["also"] = [q["name"] + f" (#{q['rank']})" for q in group if q is not p]

    return {"players": shown, "hidden": len(staff) if not include_hidden else 0, "entries": entries,
            "challenge_stage": challenge_stage, "cutoff": cutoff, "game": g,
            "sandboxes": {s for p in shown for s in p["sandboxes"]}}


def stage_stats(players, g):
    stats = []
    for s in range(len(g.stages)):
        tries = [a for p in players for a in p["attempts"] if a["stage"] == s and a["result"] in ("pass", "fail", "bonus")]
        fails = [a for a in tries if a["result"] == "fail"]
        times = [(ts(p["solved"][s]) - ts(p["opened"][s])).total_seconds() / 60 for p in players if s in p["solved"] and s in p["opened"]]
        if s == g.bonus_stage:
            times = []
            for p in players:
                first = next((a["t"] for a in p["attempts"] if a["result"] == "bonus" and not a["late"]), None)
                if first and s in p["opened"]:
                    times.append((ts(first) - ts(p["opened"][s])).total_seconds() / 60)
        firsts = []
        for p in players:
            mine = [a for a in p["attempts"] if a["stage"] == s and a["result"] in ("pass", "fail", "bonus")]
            if mine:
                firsts.append(mine[0]["result"] != "fail")
        kinds = {}
        for a in fails:
            k = kinds.setdefault(failure_kind(a["message"]), {"count": 0, "players": set(), "example": a["message"]})
            k["count"] += 1
            k["players"].add(next(p["id"] for p in players if a in p["attempts"]))
        stats.append({
            "stage": s, "name": g.stages[s],
            "opened": sum(s in p["opened"] for p in players),
            "captured": sum(s in p["solved"] for p in players) if s != g.bonus_stage else sum(p["done"] for p in players),
            "skipped": sum(s in p["skipped"] for p in players),
            "attempts": len(tries), "failed": len(fails),
            "first_try": f"{sum(firsts)}/{len(firsts)}" if firsts else "",
            "median_min": statistics.median(times) if times else None,
            "failures": sorted(kinds.values(), key=lambda k: (-k["count"], -len(k["players"]))),
        })
    return stats


# ---------- writing the package ----------

def fmt_min(minutes):
    if minutes is None:
        return ""
    m = round(minutes)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def local(t, with_date=False):
    d = ts(t).astimezone()
    return d.strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S")


def since(p, t):
    s = int((ts(t) - ts(p["start"])).total_seconds())
    return f"+{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def status_of(p, g):
    if p["done"]:
        return f"Finished {g.bonus_label}"
    if g.bonus_stage in p["skipped"]:
        return f"Skipped {g.bonus_label}"
    if p["stage"] is not None:
        return f"Last seen in {g.label(p['stage'])}"
    return "Never got past the lab start"


def bonus_text(p):
    return " · ".join(f"{k} {it['detail']}" + (" (smallest)" if k == "A" and p["smallest"] else "")
                      for k, it in sorted(p["bonus"].items()) if it["ok"])


def write_csvs(report):
    players, files, g = report["players"], {}, report["game"]
    buf = io.StringIO()
    w = csv.writer(buf)
    head = ["rank", "name", "email", "company", "participant_id", "sandboxes", "started", "last_activity", "flags",
            "bonus_points", "bonus_items", "time_to_last_capture_min", "status", "skipped_stages"]
    for s in range(len(g.stages)):
        head += [f"stage{s}_minutes", f"stage{s}_checks", f"stage{s}_failed"]
    w.writerow(head)
    for p in players:
        row = [p["rank"], p["name"], p["email"], p["company"], p["id"], " ".join(p["sandboxes"]), local(p["start"], True),
               local(p["last"], True), p["flags"], p["bonus_points"], bonus_text(p),
               round(p["elapsed"] / 60, 1) if p["elapsed"] is not None else "", status_of(p, g),
               " ".join(str(s) for s in sorted(p["skipped"]))]
        for s in range(len(g.stages)):
            end = p["solved"].get(s) or next((a["t"] for a in p["attempts"] if a["stage"] == s and a["result"] == "bonus"), None)
            mins = round((ts(end) - ts(p["opened"][s])).total_seconds() / 60, 1) if end and s in p["opened"] else ""
            mine = [a for a in p["attempts"] if a["stage"] == s and a["result"] in ("pass", "fail", "bonus")]
            row += [mins, len(mine), sum(a["result"] == "fail" for a in mine)]
        w.writerow(row)
    files["participants.csv"] = buf.getvalue()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["participant_id", "name", "sandbox", "time_utc", "time_local", "since_start", "stage", "stage_name",
                "result", "after_time_up", "message"])
    for p in players:
        for a in p["attempts"]:
            w.writerow([p["id"], p["name"], a["sandbox"], a["t"], local(a["t"], True), since(p, a["t"]),
                        a["stage"] if a["stage"] is not None else "", g.stages[a["stage"]] if a["stage"] is not None else "",
                        a["result"], "yes" if a["late"] else "", a["message"]])
    files["attempts.csv"] = buf.getvalue()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["participant_id", "name", "time_utc", "time_local", "since_start", "step", "stage", "what", "detail"])
    for p in players:
        for e in p["events"]:
            w.writerow([p["id"], p["name"], e["t"], local(e["t"], True), since(p, e["t"]), e["kind"],
                        e["stage"] if e["stage"] is not None else "", e["text"], e["detail"]])
    files["timeline.csv"] = buf.getvalue()
    return files


def chart_svg(players, g):
    """One bar per participant: coloured by stage, red ticks for failed checks, dots for captures."""
    if not players:
        return ""
    t0 = min(ts(p["start"]) for p in players)
    t1 = max(ts(p["last"]) for p in players)
    span = max((t1 - t0).total_seconds(), 60)
    label_w, width, row_h, top = 190, 1100, 22, 26
    plot = width - label_w - 10
    x = lambda t: label_w + (ts(t) - t0).total_seconds() / span * plot
    h = top + row_h * len(players) + 8
    out = [f'<svg class="chart" viewBox="0 0 {width} {h}" role="img" aria-label="Progress of every participant over time">']
    step = next(m for m in (5, 10, 15, 30, 60, 120) if span / 60 / m <= 12)
    tick = t0.replace(second=0, microsecond=0)
    tick = tick.replace(minute=tick.minute - tick.minute % step)
    while tick <= t1:
        if tick >= t0:
            px = label_w + (tick - t0).total_seconds() / span * plot
            out.append(f'<line x1="{px:.1f}" y1="{top - 6}" x2="{px:.1f}" y2="{h - 6}" class="grid"/>'
                       f'<text x="{px:.1f}" y="{top - 10}" class="tick">{tick.astimezone().strftime("%H:%M")}</text>')
        tick = tick.fromtimestamp(tick.timestamp() + step * 60, timezone.utc)
    for i, p in enumerate(players):
        y = top + i * row_h
        out.append(f'<text x="{label_w - 8}" y="{y + 15}" class="who">{html.escape(f"{p['rank']}. {p['name']}")}</text>')
        out.append(f'<rect x="{x(p["start"]):.1f}" y="{y + 9}" width="{max(x(p["last"]) - x(p["start"]), 1):.1f}" height="4" class="idle"/>')
        opened = sorted(p["opened"].items(), key=lambda kv: kv[1])
        for j, (s, t) in enumerate(opened):
            end = p["solved"].get(s) or (opened[j + 1][1] if j + 1 < len(opened) else p["last"])
            if s == g.bonus_stage:
                end = next((a["t"] for a in reversed(p["attempts"]) if a["result"] == "bonus"), p["last"])
            out.append(f'<rect x="{x(t):.1f}" y="{y + 4}" width="{max(x(end) - x(t), 2):.1f}" height="14" rx="3" '
                       f'fill="{g.colors[s]}"><title>{html.escape(g.stages[s])}: {local(t)} to {local(end)}</title></rect>')
        for a in p["attempts"]:
            if a["result"] == "fail":
                out.append(f'<line x1="{x(a["t"]):.1f}" y1="{y + 1}" x2="{x(a["t"]):.1f}" y2="{y + 21}" class="fail">'
                           f'<title>{local(a["t"])} failed check: {html.escape(a["message"])}</title></line>')
        for s, t in p["solved"].items():
            out.append(f'<circle cx="{x(t):.1f}" cy="{y + 11}" r="4.5" class="cap"><title>{local(t)} captured {html.escape(g.stages[s])}</title></circle>')
        for s, t in p["skipped"].items():
            out.append(f'<path d="M{x(t) - 4:.1f} {y + 7}l8 8m0-8l-8 8" class="skip"><title>{local(t)} skipped {html.escape(g.stages[s])}</title></path>')
    out.append("</svg>")
    return "".join(out)


def font_face(family, weight, file):
    path = ROOT / "assets" / "fonts" / file
    if not path.exists():
        return ""
    data = base64.b64encode(path.read_bytes()).decode()
    return f"@font-face{{font-family:'{family}';font-weight:{weight};src:url(data:font/woff2;base64,{data}) format('woff2')}}"


def history_section(history):
    """The settings changes, oldest first, as the report's own section; nothing when there were none."""
    if not history:
        return ""
    import ctfdb

    e = html.escape
    rows = "".join(f"<tr><td>{e(local(r['t'], True))}</td><td>{e(r['source'])}</td><td><code>{e(r['key'])}</code></td>"
                   f"<td>{e(ctfdb.shown(r['old']))}</td><td>{e(ctfdb.shown(r['new']))}</td></tr>" for r in reversed(history))
    return f'''
<h2>Settings changes</h2>
<p class="small">Every change to this CTF's settings, oldest first: "cli" is ctf.py, "dashboard" the dashboard's Settings
dialog, toggles and screen settings, "import" a CTF filled in from elsewhere. Also in settings-history.csv.</p>
<table><thead><tr><th>Time</th><th>From</th><th>Setting</th><th>Was</th><th>Now</th></tr></thead><tbody>{rows}</tbody></table>
'''


def report_html(report, title, event_name, files, history=None):
    e = html.escape
    g = report["game"]
    players, stats = report["players"], stage_stats(report["players"], g)
    entries = [x for x in report["entries"] if x["p"] in report["sandboxes"]]
    first, last = (entries[0]["t"], entries[-1]["t"]) if entries else ("", "")
    zone = datetime.now().astimezone().strftime("%Z (UTC%z)")
    logo = (ROOT / "assets" / "org-logo.svg").read_text() if (ROOT / "assets" / "org-logo.svg").exists() else ""
    last_flag = g.flag_stages[-1]
    all_flags = [p for p in players if p["flags"] == g.flags]
    med_all = statistics.median([(ts(p["solved"][last_flag]) - ts(p["start"])).total_seconds() / 60 for p in all_flags]) if all_flags else None
    attempts = [a for p in players for a in p["attempts"] if a["result"] in ("pass", "fail", "bonus")]
    bonus_title = g.bonus_label[0].upper() + g.bonus_label[1:]
    multi = len(g.labs) > 1

    def stage_name(s):
        return f"{s}. {g.stages[s]}" if not multi else g.label(s)[0].upper() + g.label(s)[1:]

    kpis = [("Participants", len(players)), (f"Captured all {g.flags} flags", len(all_flags)),
            (f"Finished {g.bonus_label}", sum(p["done"] for p in players)),
            (f"Median time to {g.flags} flags", fmt_min(med_all) or "–"),
            ("Checks pressed", len(attempts)), ("Failed checks", sum(a["result"] == "fail" for a in attempts))]

    rows = []
    for p in players:
        pips = "".join(f'<span class="pip{" on" if s in p["solved"] else " skip" if s in p["skipped"] else ""}'
                       f'{" gap" if multi and s and g.lab_of[s] != g.lab_of[s - 1] else ""}" title="{e(g.stages[s])}"></span>'
                       for s in g.flag_stages)
        rows.append(f'<tr><td class="num">{p["rank"]}</td><td><a href="#p-{e(p["id"])}">{e(p["name"])}</a></td><td class="pips">{pips}</td>'
                    f'<td class="num">{p["flags"]}</td><td class="num">{p["bonus_points"]}</td><td class="small">{e(bonus_text(p))}</td>'
                    f'<td class="num">{fmt_min(p["elapsed"] / 60 if p["elapsed"] is not None else None)}</td><td class="small">{e(status_of(p, g))}</td></tr>')

    stage_rows, failure_blocks = [], []
    for st in stats:
        stage_rows.append(f'<tr><td><span class="sw" style="background:{g.colors[st["stage"]]}"></span>{e(stage_name(st["stage"]))}</td>'
                          f'<td class="num">{st["opened"]}</td><td class="num">{st["captured"]}</td><td class="num">{st["skipped"] or ""}</td>'
                          f'<td class="num">{fmt_min(st["median_min"])}</td><td class="num">{st["attempts"]}</td><td class="num">{st["failed"]}</td>'
                          f'<td class="num">{st["first_try"]}</td></tr>')
        if st["failures"]:
            items = "".join(f'<li><span class="count">{k["count"]}× · {len(k["players"])} player{"s" if len(k["players"]) != 1 else ""}</span> {e(k["example"])}</li>'
                            for k in st["failures"][:8])
            failure_blocks.append(f'<h3>{e(stage_name(st["stage"]))}</h3><ul class="fails">{items}</ul>')

    bonus_rows = []
    finished = [p for p in players if p["done"]]
    for k, name in g.bonus.items():
        ok = [p for p in finished if p["bonus"].get(k, {}).get("ok")]
        part = [p for p in finished if p["bonus"].get(k, {}).get("part")]
        details = ", ".join(f'{e(p["name"])}: {e(p["bonus"][k]["detail"])}' for p in ok)
        bonus_rows.append(f'<tr><td>{k}. {e(name)}</td><td class="num">{len(ok)}/{len(finished)}</td><td class="num">{len(part) or ""}</td><td class="small">{details}</td></tr>')

    cards = []
    for p in players:
        who = " · ".join(x for x in (p["email"], p["company"]) if x)
        meta = [f"Participant ID {e(p['id'])}"]
        if len(p["sandboxes"]) > 1:
            meta.append(f"{len(p['sandboxes'])} labs: {e(', '.join(p['sandboxes']))}")
        if p.get("also"):
            meta.append(f"Same email as {e(', '.join(p['also']))}")
        steps = "".join(
            f'<tr class="k-{ev["kind"]}"><td class="mono">{local(ev["t"])}</td><td class="mono muted">{since(p, ev["t"])}</td>'
            f'<td>{e(ev["text"])}{f"<div class=detail>{e(ev["detail"])}</div>" if ev["detail"] else ""}</td></tr>'
            for ev in p["events"])
        fails = sum(a["result"] == "fail" for a in p["attempts"])
        cards.append(f'''<details class="card" id="p-{e(p["id"])}"><summary><span class="rank">{p["rank"]}</span>
<span class="pname">{e(p["name"])}</span><span class="muted">{e(who)}</span>
<span class="sum">{p["flags"]}/{g.flags} flags · {p["bonus_points"]} bonus · {fails} failed check{"s" if fails != 1 else ""} · {fmt_min(p["elapsed"] / 60 if p["elapsed"] is not None else None) or "no captures"}</span></summary>
<p class="meta">{" · ".join(meta)} · {e(status_of(p, g))}</p>
<table class="steps"><thead><tr><th>Time</th><th>Since start</th><th>Step</th></tr></thead><tbody>{steps}</tbody></table></details>''')

    legend = "".join(f'<span><i style="background:{c}"></i>{e(n)}</span>' for c, n in zip(g.colors, g.stages))
    cutoff = f" Time was up at {local(report['cutoff'])}; later captures are shown but don't count." if report["cutoff"] else ""
    hidden = f" {report['hidden']} staff or hidden lab{'s' if report['hidden'] != 1 else ''} left out." if report["hidden"] else ""
    file_list = "".join(f"<li><code>{e(n)}</code></li>" for n in files)
    fonts = font_face("BrandSans", 400, "BrandSans-Regular.woff2") + font_face("BrandSans", 700, "BrandSans-Bold.woff2")

    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} · {e(event_name)} · run report</title>
<style>
{fonts}
:root {{ --ink:#14003d; --muted:#5b5478; --line:#e4defa; --accent:#6226fb; --soft:#f6f3ff; --red:#e0244a; --green:#16a35a; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family:BrandSans,system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:#fff; line-height:1.45; }}
header {{ background:#14003d radial-gradient(circle at 85% -20%, #6226fb 0, transparent 55%); color:#fff; padding:36px 48px 30px; }}
header svg {{ height:22px; width:auto; }}
header h1 {{ font-size:40px; margin:18px 0 4px; letter-spacing:-.01em; }}
header p {{ margin:0; color:#c0a8fd; }}
main {{ max-width:1180px; margin:0 auto; padding:28px 48px 60px; }}
h2 {{ font-size:24px; margin:40px 0 12px; }}
h3 {{ font-size:17px; margin:22px 0 6px; }}
.kpis {{ display:grid; grid-template-columns:repeat(6,1fr); gap:12px; margin-top:-48px; }}
.kpi {{ background:#fff; border:1px solid var(--line); border-radius:14px; padding:14px 16px; box-shadow:0 6px 24px rgb(20 0 61/.08); }}
.kpi b {{ display:block; font-size:28px; }}
.kpi span {{ color:var(--muted); font-size:13px; }}
table {{ width:100%; border-collapse:collapse; font-size:14px; }}
th {{ text-align:left; font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); border-bottom:2px solid var(--line); padding:6px 8px; }}
td {{ border-bottom:1px solid var(--line); padding:6px 8px; vertical-align:top; }}
.num {{ text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }}
.small {{ font-size:13px; color:var(--muted); }}
a {{ color:var(--accent); text-decoration:none; }}
.pips {{ white-space:nowrap; }}
.pip {{ display:inline-block; width:12px; height:12px; border-radius:3px; margin-right:3px; background:var(--line); }}
.pip.on {{ background:var(--accent); }}
.pip.skip {{ background:repeating-linear-gradient(45deg,#bbb 0 2px,#eee 2px 4px); }}
.pip.gap {{ margin-left:9px; }}
.sw {{ display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:8px; }}
.chart {{ width:100%; height:auto; font-size:11px; }}
.chart .who {{ text-anchor:end; fill:var(--ink); font-size:12px; }}
.chart .tick {{ text-anchor:middle; fill:var(--muted); }}
.chart .grid {{ stroke:var(--line); }}
.chart .idle {{ fill:#e9e5f7; }}
.chart .fail {{ stroke:var(--red); stroke-width:2; }}
.chart .cap {{ fill:#fff; stroke:var(--ink); stroke-width:2; }}
.chart .skip {{ stroke:var(--ink); stroke-width:2; fill:none; }}
.legend {{ display:flex; flex-wrap:wrap; gap:16px; font-size:13px; color:var(--muted); margin:6px 0 10px; }}
.legend i {{ display:inline-block; width:12px; height:12px; border-radius:3px; margin-right:6px; vertical-align:-1px; }}
.legend .f {{ width:2px; background:var(--red); }}
.legend .c {{ border-radius:50%; border:2px solid var(--ink); }}
.fails {{ margin:0; padding-left:0; list-style:none; }}
.fails li {{ padding:6px 0; border-bottom:1px solid var(--line); font-size:14px; }}
.count {{ display:inline-block; min-width:118px; color:var(--red); font-weight:700; font-size:13px; }}
.card {{ border:1px solid var(--line); border-radius:12px; margin:8px 0; }}
.card summary {{ cursor:pointer; padding:10px 14px; display:flex; gap:12px; align-items:baseline; flex-wrap:wrap; }}
.card[open] summary {{ border-bottom:1px solid var(--line); background:var(--soft); border-radius:12px 12px 0 0; }}
.rank {{ font-weight:700; color:var(--accent); min-width:22px; }}
.pname {{ font-weight:700; }}
.sum {{ margin-left:auto; font-size:13px; color:var(--muted); }}
.meta {{ margin:8px 14px; font-size:13px; color:var(--muted); }}
.steps {{ margin:0 0 6px; }}
.steps td:first-child, .steps th:first-child {{ padding-left:14px; width:90px; }}
.steps td:nth-child(2) {{ width:90px; }}
.mono {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; white-space:nowrap; }}
.muted {{ color:var(--muted); }}
.detail {{ font-size:13px; color:var(--muted); margin-top:2px; }}
.k-fail td:last-child {{ color:var(--red); }}
.k-capture td:last-child, .k-bonus td:last-child {{ color:var(--green); font-weight:700; }}
.k-skip td:last-child, .k-forward td:last-child {{ color:#9a6b00; }}
.k-lab td:last-child {{ color:var(--muted); }}
.about {{ font-size:14px; color:var(--muted); }}
@media (max-width:900px) {{ .kpis {{ grid-template-columns:repeat(3,1fr); }} main, header {{ padding-left:20px; padding-right:20px; }} }}
@media print {{ details.card {{ break-inside:avoid; }} details.card > :not(summary) {{ display:block; }} .kpi {{ box-shadow:none; }} }}
</style></head><body>
<header>{logo}<h1>{e(title)}</h1><p>{e(event_name)} · {local(first, True) if first else ""} to {local(last) if last else ""} {e(zone)}</p></header>
<main>
<div class="kpis">{"".join(f"<div class=kpi><b>{e(str(v))}</b><span>{e(k)}</span></div>" for k, v in kpis)}</div>

<h2>Final standings</h2>
<table><thead><tr><th class="num">#</th><th>Participant</th><th>Stages</th><th class="num">Flags</th><th class="num">Bonus</th><th>Bonus items</th><th class="num">Time</th><th>Where they ended</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<p class="small">Ranked by flags captured, then bonus points, then least time from starting the lab to the last capture.{cutoff}{hidden}</p>

<h2>Progress over time</h2>
<div class="legend">{legend}<span><i class="f"></i>Failed check</span><span><i class="c"></i>Flag captured</span><span>✕ Skipped</span></div>
{chart_svg(players, g)}

<h2>Stage by stage</h2>
<table><thead><tr><th>Stage</th><th class="num">Opened</th><th class="num">Captured</th><th class="num">Skipped</th><th class="num">Median time</th><th class="num">Checks</th><th class="num">Failed</th><th class="num">Passed first try</th></tr></thead>
<tbody>{"".join(stage_rows)}</tbody></table>
<p class="small">Median time runs from opening a stage to capturing its flag (for {e(g.bonus_label)}, to its check). "Passed first try" counts participants whose first check on that stage passed.</p>

<h2>Where people got stuck</h2>
<p class="small">The exact message each failed check showed, grouped when only the typed value differs.</p>
{"".join(failure_blocks) or "<p>No failed checks.</p>"}

<h2>{e(bonus_title)}</h2>
<table><thead><tr><th>Challenge</th><th class="num">Completed</th><th class="num">Partly</th><th>Answers</th></tr></thead><tbody>{"".join(bonus_rows)}</tbody></table>

<h2>Every participant's workflow</h2>
<p class="small">Click a participant to see every step they took, in order. Times are {e(zone)}.</p>
{"".join(cards)}
{history_section(history)}
<h2>About this report</h2>
<div class="about"><p>Built from {len(entries)} Instruqt log lines on {datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")}.
Instruqt logs each Setup, Check and Skip a participant triggers, and the check scripts print the message the participant saw; this report reads those.
A restarted lab is joined to the participant's first one when merges.json says so.</p>
<p>Files in this package:</p><ul>{file_list}</ul></div>
</main></body></html>'''


def package(report, out_dir, title="Operation Lighthouse", event_name="Capture the Flag", names_used=None, merges=None,
            replay=None, history=None):
    """Write the report folder and a zip next to it; returns (folder, zip path, zip bytes).

    `replay` (the countdown and what was on screen) is saved as replay.json, which
    `serve.py --replay <folder>` reads to play the event back the way it looked.
    `history` (ctfdb.history, newest first) is saved oldest first as settings-history.csv, and shown in the report.
    """
    out_dir = Path(out_dir)
    files = write_csvs(report)
    files["log.txt"] = "".join(f"{x['t']} {x['p']} {x['s']}: {x['m']}\n" for x in report["entries"] if x["p"] in report["sandboxes"])
    if names_used:
        files["names.json"] = json.dumps(names_used, indent=2, ensure_ascii=False) + "\n"
    if merges:
        files["merges.json"] = json.dumps(merges, indent=2) + "\n"
    if replay:
        files["replay.json"] = json.dumps(replay, indent=2, ensure_ascii=False) + "\n"
    if history:
        import ctfdb

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time_utc", "time_local", "source", "key", "old", "new"])
        for r in reversed(history):
            w.writerow([r["t"], local(r["t"], True), r["source"], r["key"], ctfdb.shown(r["old"]), ctfdb.shown(r["new"])])
        files["settings-history.csv"] = buf.getvalue()
    names = ["report.html"] + list(files)
    files = {"report.html": report_html(report, title, event_name, names, history), **files}

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (out_dir / name).write_text(text, encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(f"{out_dir.name}/{name}", text)
    zip_path = out_dir.with_suffix(".zip")
    zip_path.write_bytes(buf.getvalue())
    return out_dir, zip_path, buf.getvalue()


def names_to_save(report, names):
    """The names behind the report, keyed by participant id, in a form load_names reads back."""
    out = {}
    for p in report["players"]:
        info = dict(names.get(p["id"]) or {})
        info.pop("alias", None)
        info.update({"first": p["name"].split(" ")[0], "last": " ".join(p["name"].split(" ")[1:]),
                     "email": p["email"], "company": p["company"]})
        out[p["id"]] = info
    return out


def latest_run():
    runs = sorted((ROOT / "runs").glob("*/log.txt"))
    return runs[-1] if runs else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="*", help="log exports (.json) or saved CLI output (.txt); default: the CTF last picked "
                                            "in the dashboard, or the latest runs/*/log.txt")
    ap.add_argument("--ctf", metavar="NAME", help="a CTF recorded in ctf.db: its log, names, renames and title")
    ap.add_argument("--fetch", action="store_true", help="pull the logs from Instruqt instead (needs --since)")
    ap.add_argument("--since", help="with --fetch: where to start, a duration (4h) or an RFC3339 time")
    ap.add_argument("--until", help="leave out log lines after this UTC time, e.g. 2026-10-19T11:00:00Z")
    ap.add_argument("--track", action="append", default=[],
                    help="with --fetch: team-slug/track-slug (repeatable; default: the CTF's or the game's tracks)")
    ap.add_argument("--game", help=f"how to score the log: {', '.join(games.PRESETS)} or a JSON profile "
                                   f"(default: the CTF's game, or {games.DEFAULT})")
    ap.add_argument("--cli", default="instruqt", help="path to the instruqt CLI")
    ap.add_argument("--names", action="append", default=[], metavar="FILE",
                    help="activity report CSV or names JSON (repeatable; default: names.csv and the run's names.json)")
    ap.add_argument("--merges", metavar="FILE", help="restarted labs to join (default: merges.json if present)")
    ap.add_argument("--time-up", metavar="TIME", help="when time was up (UTC, e.g. 2026-10-19T10:30:00Z): later captures don't count")
    ap.add_argument("--include-hidden", action="store_true", help="keep staff labs and players hidden with '-'")
    ap.add_argument("--anonymize", action="store_true", help="use Player 1, Player 2... and leave out emails")
    ap.add_argument("--title", help='default: the CTF\'s title, or "Operation Lighthouse"')
    ap.add_argument("--event", help='event name for the report header (default: the CTF\'s, or "Capture the Flag")')
    ap.add_argument("--out", help="output folder (default: reports/ctf-run-<date>)")
    args = ap.parse_args()

    utc = lambda v: v and (datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    sources, entries = [], []
    import ctfdb

    ctf = None
    if args.ctf or not (args.logs or args.fetch):
        slug = args.ctf or (ctfdb.current_slug() if ctfdb.DB_PATH.exists() else None)
        ctf = ctfdb.get_ctf(slug) if slug else None
        if args.ctf and not ctf:
            raise SystemExit(f"No CTF called {args.ctf} in {ctfdb.DB_PATH.name}")
    try:
        game = games.Game(args.game or (ctf["game"] if ctf else None))
    except ValueError as exc:
        raise SystemExit(f"Error: {exc}")
    if args.fetch:
        if not args.since:
            raise SystemExit("--fetch needs --since, e.g. --since 2026-10-19T09:00:00Z")
        for track in args.track or (ctfdb.tracks(ctf) if ctf else None) or game.tracks or [DEFAULT_TRACK]:
            print(f"Fetching logs for {track} since {args.since}...", flush=True)
            entries += fetch_logs(args.cli, track, args.since, utc(args.until))
            sources.append(f"instruqt track logs {track}")
    if ctf:
        if ctf["mode"] == "live":
            entries += ctfdb.load_log(ctf["slug"])
            sources.append(f"{ctf['slug']} in {ctfdb.DB_PATH.name}")
        else:
            if ctf["replay"].startswith("ctf:"):
                raise SystemExit(f"{ctf['slug']} is a replay of the recording of {ctf['replay'][4:]}. "
                                 f"Use --ctf {ctf['replay'][4:]} instead.")
            raise SystemExit(f"{ctf['slug']} is a replay of {ctf['replay']}. Pass that folder's log.txt instead.")
    paths = [Path(p) for p in args.logs] or ([] if args.fetch or ctf else [latest_run()] if latest_run() else [])
    if not paths and not args.fetch and not ctf:
        raise SystemExit("No logs given and no CTF recorded yet. Pass a log file, --ctf <name>, or --fetch --since <time>.")
    for path in paths:
        entries += read_log_text(path.read_text(encoding="utf-8-sig"))
        sources.append(str(path))
    if args.until:
        entries = [x for x in entries if x["t"] <= utc(args.until)]
    if not entries:
        raise SystemExit("No log lines found.")

    name_files = [Path(n) for n in args.names]
    if not name_files:
        name_files = [p for p in [ROOT / "names.csv"] + [path.parent / "names.json" for path in paths] if p.exists()]
    names = {}
    if ctf:
        settings = ctfdb.get_settings(ctf["slug"])
        sources_of_names = [ctfdb.load_names(ctf["slug"]), settings.get("ctf-people") or {},
                            {pid: {"alias": a} for pid, a in (settings.get("ctf-aliases") or {}).items()}]
        for source in sources_of_names:
            for pid, info in source.items():
                names.setdefault(pid, {}).update({k: v for k, v in info.items() if v})
        name_files.insert(0, f"{ctf['slug']}'s names and renames")
    for f in name_files:
        if isinstance(f, str):
            continue
        for pid, info in load_names(f).items():
            names.setdefault(pid, {}).update({k: v for k, v in info.items() if v})
    merges_path = Path(args.merges) if args.merges else ROOT / "merges.json"
    merges = json.loads(merges_path.read_text()) if merges_path.exists() else {}

    include_staff = bool(ctf and ctfdb.get_settings(ctf["slug"]).get("ctf-include-staff"))
    report = analyse(entries, names, merges, utc(args.time_up), args.include_hidden, args.anonymize, game=game,
                     include_staff=include_staff)
    day = report["entries"][0]["t"][:10]
    out = Path(args.out) if args.out else ROOT / "reports" / (f"{ctf['slug']}-{day}" if ctf else f"ctf-run-{day}")
    title = args.title or (ctf["title"] if ctf else "Operation Lighthouse")
    event = args.event or (ctf["event"] if ctf else "Capture the Flag")
    folder, zip_path, _ = package(report, out, title, event,
                                  None if args.anonymize else names_to_save(report, names), merges,
                                  history=ctfdb.history(ctf["slug"]) if ctf else None)
    print(f"Read {len(report['entries'])} log lines from {', '.join(sources)}")
    print(f"Names from {', '.join(map(str, name_files)) or 'nowhere (players are numbered)'}")
    print(f"{len(report['players'])} participants" + (f", {report['hidden']} hidden" if report["hidden"] else ""))
    print(f"Wrote {folder}/ and {zip_path}")
    print(f"Open {folder / 'report.html'}")


if __name__ == "__main__":
    main()
