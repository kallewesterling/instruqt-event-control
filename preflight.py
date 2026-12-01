#!/usr/bin/env python3
"""Check that a CTF is ready to start: run it just before the event, with serve.py already running.

    python3 preflight.py                 # the CTF last picked in a dashboard
    python3 preflight.py spring-ctf      # a named one
    python3 preflight.py --port 8001     # serve.py on another port
    python3 preflight.py --json          # one JSON object: {"ctf", "fails", "warns", "checks": [...]}

It only reads and asks; nothing is changed, started or sent. Each line is OK, WARN (worth a look) or FAIL
(fix before you start). It exits 1 if anything failed.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

import ctfdb

AUTH = re.compile(r"refresh your token|log ?in again|not logged in|unauthori[sz]ed|auth login", re.I)
results = []
as_json = False
where = ""
slug = None


def section(name):
    global where
    where = name
    if not as_json:
        print(f"\n== {name} ==")


def say(level, what, detail=""):
    results.append({"section": where, "level": level, "check": what, "detail": detail})
    if as_json:
        return
    mark = {"OK": "\033[32m OK \033[0m", "WARN": "\033[33mWARN\033[0m", "FAIL": "\033[31mFAIL\033[0m", "INFO": "    "}[level]
    print(f"[{mark}] {what}" + (f"\n         {detail}" if detail else ""), flush=True)


def http_get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def sse_first(url, kinds, seconds=4):
    """Read the dashboard's event stream for a few seconds; the first data of each event kind asked for."""
    got = {}
    try:
        with urllib.request.urlopen(url, timeout=seconds) as r:
            end, kind = time.time() + seconds, None
            while time.time() < end and len(got) < len(kinds):
                line = r.readline().decode("utf-8", "replace").strip()
                if line.startswith("event:"):
                    kind = line[6:].strip()
                elif line.startswith("data:") and kind in kinds and kind not in got:
                    try:
                        got[kind] = json.loads(line[5:])
                    except ValueError:
                        pass
    except Exception:  # noqa: BLE001 - a timeout just means we stop reading
        pass
    return got


def main():
    ap = argparse.ArgumentParser(description="Check that a CTF is ready to start.")
    ap.add_argument("ctf", nargs="?", help="the CTF's short name (default: the one last picked in a dashboard)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--cli", default="instruqt")
    ap.add_argument("--json", action="store_true", help="print the results as one JSON object instead")
    args = ap.parse_args()
    global as_json, slug
    as_json = args.json
    base = f"http://localhost:{args.port}"

    section("The CTF")
    slug = args.ctf or ctfdb.current_slug()
    ctf = ctfdb.get_ctf(slug) if slug else None
    if not ctf:
        say("FAIL", f"No CTF called {slug!r} in {ctfdb.DB_PATH.name}", "See them with: python3 ctf.py list")
        return finish()
    say("INFO", f"{slug}: {ctf['title']}" + (f" · {ctf['subtitle']}" if ctf.get("subtitle") else ""))
    settings = ctfdb.get_settings(slug)
    if ctf["mode"] != "live":
        say("FAIL", f"It's a {ctf['mode']}, not live", "Change Kind to Live in its Settings.")
    else:
        say("OK", "Kind: live")
    tracks = ctfdb.tracks(ctf)
    if tracks:
        say("OK", f"Tracks: {' '.join(tracks)}")
    else:
        say("FAIL", "No tracks set", "Settings > Tracks.")
    if ctf.get("streaming"):
        say("OK", "Streaming and recording is on")
    else:
        say("FAIL", "Streaming is off, so nothing will be recorded", "Cogwheel menu > Start recording, or Settings > Stream and record.")
    since = str(ctf.get("since") or "")
    try:
        t = datetime.fromisoformat(ctfdb.absolute_since(since).replace("Z", "+00:00"))
        ago = (datetime.now(timezone.utc) - t).total_seconds() / 3600
        local = t.astimezone().strftime("%a %d %b %H:%M %Z")
        if ago < 0:
            say("FAIL", f"Log starts in the future ({local})", "Players' early lines would be missed. Set it to before the event.")
        elif ago > 12:
            say("WARN", f"Log starts {ago:.0f} h ago ({local})", "Earlier test runs on the same track would show up. Fine if they're hidden.")
        else:
            say("OK", f"Log starts {local} ({ago:.1f} h ago)")
    except ValueError:
        say("WARN", f"Log starts is {since!r}, which this can't read")
    invites = ctf.get("invites") or []
    if invites:
        say("OK", f"Invites for player names: {' '.join(invites)}")
    else:
        say("WARN", "No invites set, so players without an Instruqt name show as Player N", "Settings > Invites.")
    timer = settings.get("ctf-timer") or {}
    dur = (timer.get("duration") or 60 * 60000) / 60000
    if timer.get("endsAt"):
        say("WARN", f"The countdown is already running ({dur:g} min)", "Reset it on the Countdown tile if this isn't the real start.")
    elif timer.get("left") is not None and timer.get("left") < timer.get("duration", 0):
        say("WARN", f"The countdown is paused part way ({timer['left'] / 60000:.0f} of {dur:g} min left)", "Reset it on the Countdown tile.")
    else:
        say("OK", f"Countdown: {dur:g} min, ready to start")
    if settings.get("ctf-include-staff"):
        say("WARN", "Staff accounts are shown on the board", "Settings > untick Show staff accounts, unless you want them.")
    pot = ctf.get("pot") or {}
    say("INFO", f"Shared pot: {'on, starts at ' + str(pot.get('start')) if pot.get('enabled') else 'off'}")
    links = {k: settings.get(f"ctf-link-{k}") for k in ("join", "survey")}
    for kind, link in links.items():
        if not link:
            say("WARN" if kind == "join" else "INFO", f"No {kind} link set" + (" (the QR card on the board)" if kind == "join" else ""))
            continue
        try:
            req = urllib.request.Request(link, method="HEAD", headers={"User-Agent": "Mozilla/5.0 instruqt-event-control-preflight"})
            with urllib.request.urlopen(req, timeout=8) as r:
                final = r.geturl()
            say("OK", f"{kind.title()} link works: {link}", f"goes to {final}" if final != link else "")
        except Exception as e:  # noqa: BLE001
            say("WARN", f"{kind.title()} link didn't answer: {link}", str(e))

    section("This computer")
    cli = shutil.which(args.cli)
    if not cli:
        say("FAIL", "The instruqt CLI isn't on the PATH", "Install it, then: instruqt auth login")
    else:
        try:
            v = subprocess.run([cli, "version"], capture_output=True, text=True, timeout=15)
            out = (v.stdout + v.stderr).strip().splitlines()
            say("OK", f"instruqt CLI: {out[0] if out else cli}")
            if any("new version" in l.lower() or "update" in l.lower() for l in out[1:]):
                say("WARN", "The CLI says there's an update", "instruqt update")
        except subprocess.TimeoutExpired:
            say("WARN", "instruqt version didn't answer in 15 s")
        if tracks:
            # The same call serve.py makes. Still running after a few seconds with no login complaint means it works.
            p = subprocess.Popen([cli, "track", "logs", tracks[0], "--since", "2m"], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            try:
                out, _ = p.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
                out, _ = p.communicate()
                out = out or ""
                if AUTH.search(out):
                    say("FAIL", "Instruqt has logged you out", "instruqt auth login")
                else:
                    say("OK", f"instruqt track logs {tracks[0]} streams")
            else:
                if AUTH.search(out or ""):
                    say("FAIL", "Instruqt has logged you out", "instruqt auth login")
                else:
                    say("FAIL" if p.returncode else "WARN", f"instruqt track logs stopped by itself (exit {p.returncode})",
                        (out or "").strip().splitlines()[-1] if (out or "").strip() else "")
    try:
        import instruqt_api
        key = None
        try:
            key = instruqt_api.api_key()
            say("OK", "Instruqt API key found (for player names)")
        except SystemExit as e:
            say("WARN", "No Instruqt API key, so names only come from active-users", str(e))
        for inv in invites if key else []:
            try:
                # The names query needs the team, the same one serve.py uses: the first part of the track's slug.
                team = tracks[0].split("/")[0] if tracks and "/" in tracks[0] else os.getenv("INSTRUQT_TEAM", "")
                if not team:
                    say("WARN", f"Can't read names for invite {inv}", "Its CTF has no team-slug/track-slug track; set $INSTRUQT_TEAM.")
                    continue
                names = instruqt_api.invite_names(inv, team, key=key)
                # The invite counts everyone who has ever played it, test runs included; the log since Log starts
                # is what this event will actually show.
                when = lambda x: datetime.fromisoformat(str(x).replace("Z", "+00:00"))
                start = when(ctfdb.absolute_since(since))
                in_log = {e["p"] for e in ctfdb.load_log(slug) if e.get("p") and when(e["t"]) >= start}
                here = len(set(names) & in_log)
                say("OK", f"Invite {inv}: the API answers. {len(names)} have played it in total; "
                          f"{here} of them are in this CTF's log since Log starts ({len(in_log)} players in the log in all)")
            except Exception as e:  # noqa: BLE001
                say("WARN", f"Invite {inv}: the API didn't give names", str(e))
    except ImportError:
        pass

    section("serve.py")
    try:
        http_get(f"{base}/api/ctfs")
        say("OK", f"serve.py is answering on port {args.port}")
    except Exception as e:  # noqa: BLE001
        say("FAIL", f"serve.py isn't answering on port {args.port}", f"Start it: python3 serve.py   ({e})")
        return finish()
    got = sse_first(f"{base}/c/{slug}/events", {"status", "auth", "namesapi"})
    st = got.get("status") or {}
    state, msg = st.get("state"), st.get("message", "")
    if state == "live":
        say("OK", f"Log stream is live: {msg}")
    elif state == "connecting":
        say("WARN", f"Log stream is still connecting: {msg}", "Give it a few seconds and run this again.")
    elif state:
        say("FAIL", f"Log stream is {state}: {msg}")
    else:
        say("WARN", "Couldn't read the stream's status from serve.py")
    for k, label in (("auth", "Instruqt login"), ("namesapi", "Names API")):
        problems = (got.get(k) or {}).get("problems") or []
        if problems:
            say("FAIL" if k == "auth" else "WARN", f"{label}: " + " · ".join(map(str, problems)))
    last = ctfdb.last_log_time(slug)
    if last:
        say("INFO", f"Newest recorded log line: {last}")
    if not as_json:
        print(f"\nDashboard: {base}/c/{slug}/?view=dashboard   Board: {base}/c/{slug}/")
    return finish()


def finish():
    levels = [r["level"] for r in results]
    fails, warns = levels.count("FAIL"), levels.count("WARN")
    if as_json:
        print(json.dumps({"ctf": slug, "fails": fails, "warns": warns, "checks": results}, indent=2, ensure_ascii=False))
    else:
        print(f"\n{fails} to fix, {warns} to look at." if fails or warns else "\nAll good. Have a great CTF.")
    return 1 if fails else 0


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
