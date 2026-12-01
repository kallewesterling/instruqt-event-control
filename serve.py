#!/usr/bin/env python3
"""Serve the CTF leaderboards locally, streaming Instruqt track logs into them.

Every CTF in ctf.db (see ctf.py) runs side by side, each with its own settings. A live one streams
`instruqt track logs` for each of its tracks and records every line; a replay plays a saved run back. Each has its own
page at /c/<name>/ (add ?view=dashboard for the controls), and / opens the one last picked in a dashboard.

    python3 serve.py                                   # serve every CTF in ctf.db
    python3 serve.py --org ../my-org                   # with your org's logo, themes and games (or $EVENT_CONTROL_ORG)
    python3 serve.py --ctf spring-ctf --game riptide --since 2026-11-12T13:00:00+00:00 --invite <invite id>   # add or update a live one
    python3 serve.py --ctf demo --replay examples/riptide-replay --game riptide --speed 20   # replay a recorded run
    python3 serve.py --ctf demo --replay examples/riptide-replay --speed 20 --purchases examples/riptide-replay/purchases.csv

A live CTF picks up where its recording stops: after a restart (or a crash) its stream starts again from the last
recorded line, so nothing is lost and nothing is counted twice. To pick up an event that is already running, give
it a --since from before it started. Live mode runs `instruqt track logs`, so the instruqt CLI must be installed,
logged in (`instruqt auth login`) and up to date (`instruqt update`). Only the standard library is used.

The logs only carry participant IDs. With invites, `instruqt active-users` is polled to put names on them. It only
lists people who are playing right now, so names are collected while the event runs and kept after players finish.

"Export report" in the dashboard (or `python3 ctf_report.py` on the output of `ctf.py dump`) packages a run into
a report of every participant's workflow under reports/.
"""
import argparse
import json
import mimetypes
import os
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The org folder decides which games exist, and games.py reads them when it's imported, so --org is read first.
for i, arg in enumerate(sys.argv):
    value = sys.argv[i + 1] if arg == "--org" and i + 1 < len(sys.argv) else arg[6:] if arg.startswith("--org=") else None
    if value:
        os.environ["EVENT_CONTROL_ORG"] = str(Path(value).expanduser().resolve())

import ctf_report
import ctfdb
import games
import instruqt_api
import org
import pot

ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "ctf-leaderboard.html"
DEMO = ROOT / "examples" / "riptide-replay"
ASSETS = ROOT / "assets"
LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s+(\S+)\s+([A-Z]+):\s?(.*)$")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# What the Instruqt CLI says when its login has expired or was never made.
AUTH = re.compile(r"refresh your token|log ?in again|not logged in|unauthori[sz]ed|auth login", re.I)
CHILDREN = []
# Changing any of these means a different stream or replay, so the CTF's pages start over.
RESTART_KEYS = ("mode", "track", "since", "replay", "speed", "countdown", "minutes", "game")

DEBRIEF_FILES = ("narrative.md", "briefing.md", "likely-questions.md")


def debrief_docs(ctf):
    """The facilitator's debrief notes for the dashboard's Debrief tab, read fresh from the folder named
    by the CTF's `debrief` setting. Only these three files are ever read, whatever the folder holds."""
    folder = str(ctf.get("debrief") or "").strip()
    out = {"folder": folder, "files": {}, "error": None}
    if not folder:
        out["error"] = "No debrief folder set. Run: python3 ctf.py set <slug> debrief=<folder>"
        return out
    base = resolve(os.path.expanduser(folder))
    if not base.is_dir():
        out["error"] = f"Debrief folder not found: {base}"
        return out
    for name in DEBRIEF_FILES:
        f = base / name
        try:
            out["files"][name] = f.read_text(encoding="utf-8")
        except OSError:
            out["files"][name] = None
    return out
SETTING_KEY = re.compile(r"ctf-[a-z0-9-]+|topN|nameMode")


def stamp():
    return datetime.now().strftime("%H:%M:%S")


class Hub:
    """One CTF's state: every log entry seen so far, its names, pot and screen settings, fanned out to its pages."""

    def __init__(self, ctf, record=False):
        self.slug, self.cfg, self.record = ctf["slug"], ctf, record
        self.lock = threading.Lock()
        self.entries, self.keys = [], set()
        if ctf["mode"] == "live":
            for e in ctfdb.load_log(self.slug):
                self._keep(e)
        self.status = {"state": "connecting", "message": "Starting"}
        self.auth = {}
        self.names_api = {}  # invite id -> why the API isn't giving form names, while it isn't
        self.names = ctfdb.load_names(self.slug)
        self.settings = ctfdb.get_settings(self.slug)
        self.clock = None
        self.ctfs = []
        self.clients = set()
        self.pot = self.pot_state()

    def _broadcast(self, kind, data):
        for q in self.clients:
            q.put((kind, data))

    def _keep(self, e):
        key = (e["t"], e["p"], e["m"])
        if key in self.keys:
            return False
        self.keys.add(key)
        self.entries.append(e)
        return True

    def log(self, message):
        print(f"{stamp()} [{self.slug}] {message}", flush=True)

    def add(self, entry):
        """Store, record and broadcast an entry; returns False if it was already seen."""
        with self.lock:
            if not self._keep(entry):
                return False
            if self.record:
                ctfdb.add_log(self.slug, [entry])
            self._broadcast("log", entry)
            return True

    def last_time(self):
        with self.lock:
            return max((e["t"] for e in self.entries), default=None)

    def set_status(self, state, message):
        with self.lock:
            if self.status == {"state": state, "message": message}:
                return
            self.status = {"state": state, "message": message}
            self._broadcast("status", self.status)
        self.log(f"[{state}] {message}")

    def set_auth(self, source, problem):
        """Remember (or, with no problem, forget) that the Instruqt login failed for a stream or a names lookup."""
        with self.lock:
            if self.auth.get(source) == problem or (problem is None and source not in self.auth):
                return
            if problem is None:
                del self.auth[source]
            else:
                self.auth[source] = problem
            self._broadcast("auth", self.auth_state())
        if problem:
            self.log(f"[auth] Instruqt login problem ({source}). Run `instruqt auth login`.")

    def set_names_api(self, source, problem):
        """Remember (or, with no problem, forget) that the API isn't giving invite form names, for the dashboard."""
        with self.lock:
            if self.names_api.get(source) == problem or (problem is None and source not in self.names_api):
                return
            if problem is None:
                del self.names_api[source]
            else:
                self.names_api[source] = problem
            self._broadcast("namesapi", self.names_api_state())

    def names_api_state(self):
        return {"problems": [{"invite": k, "problem": v} for k, v in sorted(self.names_api.items())]}

    def auth_state(self):
        return {"problems": sorted(set(self.auth.values()))}

    def add_names(self, names, save=True):
        with self.lock:
            new = {pid: n for pid, n in names.items() if self.names.get(pid) != n}
            if not new:
                return
            self.names.update(new)
            self._broadcast("names", new)
        if save:
            ctfdb.save_names(self.slug, new)
        for pid, n in new.items():
            self.log(f"[names] {pid} is {n['name'] or '?'} {n['email']}".rstrip())

    def set_clock(self, clock):
        """Tell the page what time it is in a replay: `at` (epoch ms) advancing at `speed`x from now."""
        with self.lock:
            self.clock = clock
            self._broadcast("clock", clock)

    def pot_state(self):
        cfg = self.cfg["pot"]
        return {"enabled": True, **pot.build_state(self.slug, cfg)} if cfg["enabled"] else {"enabled": False}

    def refresh_pot(self):
        state = self.pot_state()
        with self.lock:
            if self.pot == state:
                return
            self.pot = state
            self._broadcast("pot", state)

    def set_config(self, ctf):
        with self.lock:
            if ctf == self.cfg:
                return
            self.cfg = ctf
            self._broadcast("config", ctf)
        self.refresh_pot()

    def set_ctfs(self, ctfs):
        with self.lock:
            if ctfs == self.ctfs:
                return
            self.ctfs = ctfs
            self._broadcast("ctfs", ctfs)

    def set_setting(self, key, value, origin=None):
        """A setting saved from a page: the dashboard, or a board screen."""
        ctfdb.set_setting(self.slug, key, value, source="dashboard")
        with self.lock:
            if value is None:
                self.settings.pop(key, None)
            else:
                self.settings[key] = value
            self._broadcast("setting", {"key": key, "value": value, "from": origin})

    def signal(self, data):
        with self.lock:
            self._broadcast("signal", data)

    def reset(self):
        """Forget every log line, for a replay starting over; names are kept."""
        with self.lock:
            self.entries, self.keys, self.clock = [], set(), None
            self._broadcast("reset", {})

    def close(self):
        """Tell this CTF's pages to reload, once whatever fed it has been replaced."""
        with self.lock:
            self._broadcast("reload", {})

    def subscribe(self):
        q = queue.Queue()
        with self.lock:
            self.clients.add(q)
            return q, {
                "backlog": list(self.entries), "status": dict(self.status), "names": dict(self.names),
                "clock": self.clock, "pot": dict(self.pot), "config": self.cfg, "settings": dict(self.settings),
                "ctfs": list(self.ctfs), "auth": self.auth_state(), "namesapi": self.names_api_state(),
            }

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)


def entry(ts, pid, severity, message):
    return {"t": ts + "Z", "p": pid, "s": severity, "m": message}


EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def parse_active_users(text):
    """Read the table printed by `instruqt active-users` into {participant id: {name, email}}.

    Cells are split on '|' or on runs of 2+ spaces; when that gives the wrong number of
    columns (an empty cell, say), the '+' positions in the separator line are used instead.
    """
    lines = [ANSI.sub("", l).rstrip("\n") for l in text.splitlines()]
    sep = next((i for i, l in enumerate(lines) if re.fullmatch(r"-+(\+-+)+", l.strip())), None)
    if sep is None or sep == 0:
        return {}
    cuts = [i for i, c in enumerate(lines[sep]) if c == "+"]
    spans = list(zip([0] + [c + 1 for c in cuts], cuts + [None]))

    def cells(line):
        if "|" in line:
            return [c.strip() for c in line.strip().strip("|").split("|")]
        split = re.split(r"\s{2,}", line.strip())
        if len(split) == len(spans):
            return split
        return [line[a:b].strip() for a, b in spans]

    head = [h.upper() for h in cells(lines[sep - 1])]
    try:
        pid_col, user_col = head.index("PARTICIPANT ID"), head.index("USER")
    except ValueError:
        return {}

    out = {}
    for line in lines[sep + 1:]:
        if not line.strip() or re.fullmatch(r"[-+\s]+", line):
            continue
        row = cells(line)
        if len(row) <= max(pid_col, user_col):
            continue
        pid, user = row[pid_col], row[user_col]
        # Players who didn't sign in show as "<anonymous> <user id>", which isn't a name.
        if not re.fullmatch(r"[a-z0-9]+", pid) or not user or re.match(r"<?anonymous\b", user, re.I):
            continue
        m = EMAIL.search(user)
        name = re.sub(r"[<>()\[\]\"]", "", EMAIL.sub("", user)).strip(" ,-")
        out[pid] = {"name": name, "email": m.group(0).lower() if m else ""}
    return out


API_FALLBACK = ("Check the key with: python3 instruqt_api.py names {invite}. Meanwhile, log in to Instruqt in a browser, "
                "export the invite's sign-ups (Share > Invites > the invite > ... > Download CSV report) and load the "
                "CSV on the dashboard with Load file.")


def invite_id(value):
    """Accept a bare invite ID or a whole invite link."""
    return value.strip().split("?")[0].rstrip("/").split("/")[-1]


def read_log_file(path):
    """Read an Instruqt log export (.json) or saved `instruqt track logs` output."""
    text = Path(path).read_text()
    if text.lstrip().startswith("{"):
        out = []
        for e in json.loads(text).get("entries", []):
            pid = e.get("sandboxId") or e.get("payload", {}).get("participant_id", "")
            out.append(entry(e["timestamp"][:19], pid, e.get("severity", "INFO"), e.get("message", "")))
        return sorted(out, key=lambda x: x["t"])
    return [entry(*m.groups()) for m in map(LINE.match, map(str.strip, text.splitlines())) if m]


def read_names_file(path):
    """Read a names.json saved by a run or a report into {participant id: {name, email}}."""
    out = {}
    for pid, info in json.loads(Path(path).read_text()).items():
        name = info.get("name") or f"{info.get('first', '')} {info.get('last', '')}".strip()
        # Reports fill in "Player 3" for unknown players; the page numbers those itself.
        if re.fullmatch(r"Player \d+", name) and not info.get("email"):
            continue
        out[pid] = {"name": name, "email": info.get("email", "")}
    return out


def ms(t):
    return int(t.timestamp() * 1000)


def countdown_start(value, first_ts):
    """A bare time like 11:29 is local time on the day the log starts; a full date and time also works."""
    if re.fullmatch(r"\d{1,2}:\d\d(:\d\d)?", value):
        h, m, *s = map(int, value.split(":"))
        day = datetime.fromisoformat(first_ts).astimezone()
        return day.replace(hour=h, minute=m, second=s[0] if s else 0, microsecond=0)
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t if t.tzinfo else t.astimezone()


class Replay:
    """Plays a saved log back; the page can pause, play, restart and seek to any point.

    With a countdown start, the page's countdown runs on the log's clock. `display` holds the
    partner logo and links that were on screen, so the replay looks the way the event did.
    With speed 0 the replay opens at the end, paused, and plays at 20x if started.
    """

    def __init__(self, hub, entries, name, speed, countdown=None, minutes=60, display=None):
        self.hub, self.name, self.display = hub, name, display or {}
        self.speed, self.paused = (speed, False) if speed > 0 else (20, True)
        self.stopped = False
        self.entries = entries
        self.times = [datetime.fromisoformat(e["t"]) for e in self.entries]
        self.window, self.countdown = None, None
        if countdown and self.entries:
            start = countdown_start(countdown, self.entries[0]["t"])
            self.window = (start, start + timedelta(minutes=minutes))
            self.countdown = {"start": ms(start), "duration": int(minutes * 60000)}
            hub.log(f"[replay] Countdown runs {self.window[0]:%H:%M:%S} to {self.window[1]:%H:%M:%S} on the log's clock")
        elif self.entries:
            hub.log("[replay] No countdown start known, so the clock won't run. Set one in the CTF's settings.")
        self.end = max(self.times[-1], self.window[1]) if self.window and self.entries else (self.times or [None])[-1]
        self.commands = queue.Queue()
        self.pos = 0
        self.base_t, self.base_real = None, 0

    def command(self, action, at=None):
        """Called from the web server: 'play', 'pause', 'restart', 'seek' to `at` (epoch ms), or 'stop'."""
        self.commands.put((action, at))

    def now(self):
        if self.paused:
            return self.base_t
        return min(self.end, self.base_t + timedelta(seconds=(time.monotonic() - self.base_real) * self.speed))

    def rebase(self, t):
        """Make `t` the replay's time as of now and tell the page, which runs its clock from there."""
        self.base_t, self.base_real = t, time.monotonic()
        playing = not self.paused and t < self.end
        self.hub.set_clock({
            "at": ms(t), "speed": self.speed if playing else 0, "paused": not playing,
            "range": [ms(self.times[0]), ms(self.end)], "countdown": self.countdown, "display": self.display,
        })

    def catch_up(self, t):
        while self.pos < len(self.entries) and self.times[self.pos] <= t:
            self.hub.add(self.entries[self.pos])
            self.pos += 1

    def seek(self, t):
        t = min(max(t, self.times[0]), self.end)
        if self.pos and self.times[self.pos - 1] > t:
            self.hub.reset()
            self.pos = 0
        self.rebase(t)
        self.catch_up(t)

    def announce(self):
        t = self.now().astimezone()
        if self.paused:
            msg = f"Replay of {self.name} finished" if t >= self.end else f"Replay paused at {t:%H:%M:%S}"
        else:
            msg = f"Replaying {self.name} at {self.speed:g}x"
        self.hub.set_status("live", msg)

    def handle(self, action, at):
        if action == "stop":
            self.stopped = True
            return
        t = self.now()
        if action == "pause":
            self.paused = True
            self.rebase(t)
        elif action == "play":
            self.paused = False
            self.seek(self.times[0] if t >= self.end else t)
        elif action == "restart":
            self.paused = False
            self.seek(self.times[0])
        elif action == "seek" and at is not None:
            self.seek(datetime.fromtimestamp(at / 1000, timezone.utc))
        self.announce()

    def run(self):
        if not self.entries:
            self.hub.set_status("error", f"{self.name} doesn't contain any log lines")
            return
        self.seek(self.end if self.paused else self.times[0])
        self.announce()
        while not self.stopped:
            now = self.now()
            self.catch_up(now)
            if not self.paused and now >= self.end:
                self.paused = True
                self.rebase(self.end)
                self.announce()
            timeout, skip_to = None, None
            if not self.paused:
                nxt = self.times[self.pos] if self.pos < len(self.entries) else self.end
                timeout = max(0, (nxt - now).total_seconds() / self.speed)
                # Long quiet stretches are cut to 5 s, but never while the countdown is running.
                if timeout > 5 and not (self.window and now < self.window[1] and nxt > self.window[0]):
                    timeout, skip_to = 5, nxt
            try:
                self.handle(*self.commands.get(timeout=timeout))
            except queue.Empty:
                if skip_to:
                    self.rebase(skip_to)


def resolve(path):
    path = Path(path)
    return path if path.is_absolute() else ROOT / path


class Event:
    """One CTF being served: its hub, and whatever feeds it, a live log stream or a replay."""

    def __init__(self, ctf, cli, record, names_every, play=False):
        self.slug, self.cli, self.names_every = ctf["slug"], cli, names_every
        self.stopped = threading.Event()
        self.procs, self.replayer = {}, None
        self.tracks = ctfdb.tracks(ctf)
        self.hub = Hub(ctf, record=record and ctf["mode"] == "live")
        if ctf["mode"] == "replay":
            # A replay waits, empty, until someone asks for it: Replay under Recorded runs, or the page's own controls.
            if play:
                self.start_replay(ctf)
            else:
                self.hub.set_status("idle", "Replay not started. Press play on the dashboard's Countdown card to play it.")
        else:
            for track in self.tracks:
                threading.Thread(target=self.stream, args=(track,), daemon=True).start()
            threading.Thread(target=self.poll_names, daemon=True).start()

    @property
    def cfg(self):
        return self.hub.cfg

    def start_replay(self, ctf):
        if ctf["replay"].startswith(RECORDED):
            return self.start_recorded_replay(ctf)
        log = resolve(ctf["replay"])
        folder = log if log.is_dir() else log.parent
        if log.is_dir():
            log = log / "log.txt"
        settings = {}
        if folder != ROOT:
            if (folder / "names.json").exists():
                self.hub.add_names(read_names_file(folder / "names.json"), save=False)
            if (folder / "replay.json").exists():
                settings = json.loads((folder / "replay.json").read_text())
        if not log.exists():
            self.hub.set_status("error", f"Can't find {log}")
            return
        countdown = ctf["countdown"] or settings.get("countdown")
        minutes = ctf["minutes"] if ctf["countdown"] else settings.get("minutes") or ctf["minutes"]
        self.replayer = Replay(self.hub, read_log_file(log), log.name, ctf["speed"], countdown, minutes, settings.get("display"))
        threading.Thread(target=self.replayer.run, daemon=True).start()

    def start_recorded_replay(self, ctf):
        """Play back a run recorded in the database: its log lines and names, with the countdown it ran."""
        source = ctf["replay"][len(RECORDED):]
        if not ctfdb.get_ctf(source):
            self.hub.set_status("error", f"There is no recorded CTF called {source}")
            return
        self.hub.add_names(ctfdb.load_names(source), save=False)
        countdown, minutes = ctf["countdown"], ctf["minutes"]
        if not countdown:
            countdown, minutes = recorded_countdown(source, minutes)
        self.replayer = Replay(self.hub, ctfdb.load_log(source), f"the recording of {source}", ctf["speed"],
                               countdown, minutes)
        threading.Thread(target=self.replayer.run, daemon=True).start()

    def play(self):
        """Start the replay, or start it over if it is already playing."""
        if self.replayer:
            self.replayer.command("restart")
        else:
            self.start_replay(self.cfg)

    def apply(self, ctf):
        """Take on settings that don't need a new stream: titles, the pot, invites, streaming on or off."""
        self.hub.set_config(ctf)
        if not ctf["streaming"]:
            self.terminate()

    def terminate(self):
        for proc in list(self.procs.values()):
            if proc.poll() is None:
                proc.terminate()

    def stream(self, track):
        """Tail one track's logs until stopped, starting from the last recorded line after any restart.

        The recording doesn't say which track a line came from, so with several tracks a stream that has
        nothing of its own yet starts from the CTF's start; lines already recorded are skipped by the hub.
        """
        hub = self.hub
        streaming = ", ".join(self.tracks)
        own_last = None
        while not self.stopped.is_set():
            cfg = hub.cfg
            if not cfg["streaming"]:
                hub.set_auth(track, None)
                hub.set_status("idle", "Not streaming. Switch streaming on in the CTF's settings to record it.")
                self.stopped.wait(2)
                continue
            last = own_last or (hub.last_time() if len(self.tracks) == 1 else None)
            last_ts, seen = (last[:-1] if last else None), set()
            since = last or cfg["since"]
            cmd = [self.cli, "track", "logs", track, "--since", since]
            hub.set_status("connecting", f"Connecting to Instruqt for {track} (from {since})")
            try:
                self.procs[track] = proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1,
                )
                CHILDREN.append(proc)
            except FileNotFoundError:
                hub.set_status("error", f"Can't find the '{self.cli}' command. Install the Instruqt CLI or pass --cli.")
                return

            started, problem = time.monotonic(), ""
            for raw in proc.stdout:
                line = ANSI.sub("", raw).strip()
                m = LINE.match(line)
                if not m:
                    if line.startswith("==> Tailing"):
                        hub.set_auth(track, None)
                        hub.set_status("live", f"Live: streaming logs for {streaming}")
                    elif line and not line.startswith("==>"):
                        problem = line if len(self.tracks) == 1 else f"{track}: {line}"
                        if AUTH.search(line):
                            hub.set_auth(track, line)
                        hub.set_status("error", problem)
                    continue
                ts, pid, severity, message = m.groups()
                # After a restart the CLI replays the last second; skip what we already have.
                if last_ts and ts < last_ts:
                    continue
                key = (ts, pid, message)
                if ts == last_ts and key in seen:
                    continue
                if ts != last_ts:
                    last_ts, seen = ts, set()
                seen.add(key)
                e = entry(ts, pid, severity, message)
                hub.add(e)
                hub.set_auth(track, None)
                own_last = e["t"]
                hub.set_status("live", f"Live: streaming logs for {streaming}")

            proc.wait()
            if self.stopped.is_set() or not hub.cfg["streaming"]:
                continue
            delay = 15 if time.monotonic() - started < 10 else 3
            hub.set_status("error", f"{problem or 'Instruqt log stream stopped'}. Retrying in {delay} s")
            self.stopped.wait(delay)

    def poll_names(self):
        """Ask Instruqt who is playing each invite, every few seconds, and remember their names.

        With an API key (see instruqt_api.py), the names people typed into the invite's form come from the API
        first, so players who didn't sign in to Instruqt get a name too. The CLI's `active-users` fills in the rest.
        """
        warned, api_ok = set(), set()
        key = instruqt_api.find_key()
        team = (self.cfg.get("track") or "").split()[0].split("/")[0] if self.cfg.get("track") else None
        invites = [invite_id(i) for i in self.cfg.get("invites") or []]
        if not key:
            self.hub.log("[names] No Instruqt API key, so players who didn't sign in stay unnamed. "
                         + API_FALLBACK.format(invite="<invite id>"))
            for invite in invites:
                self.hub.set_names_api(invite, "There's no Instruqt API key on this computer (see instruqt_api.py).")
        else:
            self.hub.log("[names] Checking the Instruqt API for invite form names...")
        while not self.stopped.is_set():
            for invite in [invite_id(i) for i in self.cfg.get("invites") or []]:
                from_api = {}
                if key:
                    try:
                        from_api = instruqt_api.invite_names(invite, team, key=key)
                    except Exception as e:  # noqa: BLE001 - a failing API must never stop the CLI names
                        api_ok.discard(invite)
                        self.hub.set_names_api(invite, str(e))
                        if f"api:{invite}" not in warned:
                            self.hub.log(f"[names] The Instruqt API didn't give names for invite {invite}: {e}. "
                                         f"Players who didn't sign in will show as Player N. {API_FALLBACK.format(invite=invite)}")
                            warned.add(f"api:{invite}")
                    else:
                        warned.discard(f"api:{invite}")
                        self.hub.set_names_api(invite, None)
                        if invite not in api_ok:
                            api_ok.add(invite)
                            self.hub.log(f"[names] Instruqt API: OK, {len(from_api)} participant"
                                         f"{'' if len(from_api) == 1 else 's'} with a name on invite {invite}")
                        self.hub.add_names(from_api)
                cmd = [self.cli, "active-users", "--invite-id", invite]
                try:
                    out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
                except (OSError, subprocess.TimeoutExpired) as e:
                    out, problem = None, str(e)
                else:
                    problem = "" if "Active users for invite" in out.stdout else (out.stdout + out.stderr).strip()
                self.hub.set_auth(f"names:{invite}", ANSI.sub("", problem) if problem and AUTH.search(problem) else None)
                if problem:
                    if invite not in warned:
                        self.hub.log(f"[names] Couldn't list active users for invite {invite}: {ANSI.sub('', problem)}")
                        warned.add(invite)
                    continue
                warned.discard(invite)
                self.hub.add_names({pid: n for pid, n in parse_active_users(out.stdout).items() if pid not in from_api})
            self.stopped.wait(self.names_every)

    def stop(self):
        self.stopped.set()
        self.terminate()
        if self.replayer:
            self.replayer.command("stop")
        self.hub.close()


class Manager:
    """Keeps one Event per CTF in the database, starting, changing and stopping them as the database changes.

    Live CTFs start with the server, so nothing that happens while no page is open is missed. A replay is only set up
    when one of its pages is opened, and only plays when asked to (Replay under Recorded runs, or the page's own
    controls), so the saved runs don't all play back every time the server starts. A replay named on the command
    line (--replay) is the exception: asking for it there counts as asking it to play.
    """

    def __init__(self, cli, record, names_every, play=()):
        self.cli, self.record, self.names_every = cli, record, names_every
        self.play = set(play)  # replays to play as soon as they are set up
        self.events = {}
        self.lock = threading.Lock()

    def get(self, slug):
        with self.lock:
            ev = self.events.get(slug)
            if ev:
                return ev
            c = ctfdb.get_ctf(slug)
            if not c or c.get("archived") or c["mode"] != "replay":
                return None
            ev = self.events[slug] = self.start(c)
        ev.hub.set_ctfs(self.summary())
        ev.hub.refresh_pot()
        return ev

    @staticmethod
    def summary(ctfs=None):
        ctfs = ctfs if ctfs is not None else ctfdb.list_ctfs(include_archived=False)
        return [{"slug": c["slug"], "title": c["title"], "mode": c["mode"],
                 "streaming": c["streaming"], "created": c["created"]} for c in ctfs]

    def start(self, ctf, play=None):
        if play is None:
            play = ctf["slug"] in self.play
            self.play.discard(ctf["slug"])
        ev = Event(ctf, self.cli, self.record, self.names_every, play=play)
        ev.hub.log(f"{ctf['mode']}: {ctf['title']}")
        return ev

    def reconcile(self):
        ctfs = {c["slug"]: c for c in ctfdb.list_ctfs(include_archived=False)}
        with self.lock:
            for slug, ev in list(self.events.items()):
                c = ctfs.get(slug)
                if not c:
                    ev.stop()
                    del self.events[slug]
                elif any(c[k] != ev.cfg[k] for k in RESTART_KEYS):
                    ev.stop()
                    # A replay that was playing plays its new settings; one that was waiting keeps waiting.
                    self.events[slug] = self.start(c, play=bool(ev.replayer) or None)
                else:
                    ev.apply(c)
            for slug, c in ctfs.items():
                # Replays wait for someone to open them (see get), unless asked for on the command line.
                if slug not in self.events and (c["mode"] != "replay" or slug in self.play):
                    self.events[slug] = self.start(c)
            summary = self.summary(list(ctfs.values()))
            events = list(self.events.values())
        for ev in events:
            ev.hub.set_ctfs(summary)
            ev.hub.refresh_pot()

    def run(self, every=2):
        while True:
            time.sleep(every)
            try:
                self.reconcile()
            except Exception as e:  # noqa: BLE001 - keep serving whatever is running
                print(f"{stamp()} [ctfs] {e}", flush=True)


RECORDED = "ctf:"
# Settings a replay of a recorded run takes from it, so it looks the way the event did.
REPLAY_SETTINGS = ("ctf-display", "ctf-aliases", "ctf-people", "ctf-include-staff", "ctf-partner", "ctf-partner-tile",
                   "ctf-board-theme")
_run_cache = {}


def recorded_countdown(slug, minutes):
    """When a recorded run's countdown started, from the timer its dashboard saved, if it was started."""
    timer = ctfdb.get_settings(slug).get("ctf-timer") or {}
    if not timer.get("endsAt") or not timer.get("duration"):
        return None, minutes
    start = datetime.fromtimestamp((timer["endsAt"] - timer["duration"]) / 1000, timezone.utc)
    return start.strftime("%Y-%m-%dT%H:%M:%SZ"), timer["duration"] / 60000


def recorded_runs():
    """Every run recorded in the database, newest first, with enough to tell them apart."""
    ctfs = {c["slug"]: c for c in ctfdb.list_ctfs()}
    runs = []
    for slug, log in ctfdb.log_summary().items():
        c = ctfs.get(slug)
        if not c:
            continue
        key = (log["lines"], log["last"], json.dumps(c["profile"]), bool(ctfdb.get_settings(slug).get("ctf-include-staff")))
        if _run_cache.get(slug, (None,))[0] != key:
            settings = ctfdb.get_settings(slug)
            aliases = settings.get("ctf-aliases") or {}
            names = {pid: {**n, **({"alias": aliases[pid]} if pid in aliases else {})} for pid, n in ctfdb.load_names(slug).items()}
            report = ctf_report.analyse(ctfdb.load_log(slug), names, game=c["profile"],
                                        include_staff=bool(settings.get("ctf-include-staff")))
            _run_cache[slug] = (key, {"players": len(report["players"]), "flags": sum(p["flags"] for p in report["players"])})
        first, last = (datetime.fromisoformat(log[k].replace("Z", "+00:00")) for k in ("first", "last"))
        replay = replay_slug(slug)
        runs.append({"slug": slug, "title": c["title"], "subtitle": c["subtitle"], "game": games.preset_of(c["game"]) or "custom",
                     "mode": c["mode"], "streaming": c["streaming"] and c["mode"] == "live",
                     "first": log["first"], "last": log["last"], "minutes": round((last - first).total_seconds() / 60),
                     "lines": log["lines"], **_run_cache[slug][1], "replay": replay, "replay_exists": replay in ctfs})
    return sorted(runs, key=lambda r: r["first"], reverse=True)


def replay_slug(slug):
    return ctfdb.slugify(f"{slug[:55]}-replay")


def start_run_replay(slug):
    """Make (or refresh) a replay CTF of a recorded run. The run itself is left alone, whatever it is doing."""
    source = ctfdb.get_ctf(slug)
    if not source:
        raise ValueError(f"No CTF called {slug}")
    if not ctfdb.log_summary().get(slug):
        raise ValueError(f"Nothing has been recorded for {slug} yet")
    target = replay_slug(slug)
    config = {k: source[k] for k in ("title", "subtitle", "event", "game", "pot", "cards")}
    config.update(mode="replay", replay=RECORDED + slug, speed=20, countdown="", minutes=source["minutes"])
    ctf = ctfdb.update_ctf(target, config, source="import") if ctfdb.get_ctf(target) else ctfdb.create_ctf(target, config)
    settings = ctfdb.get_settings(slug)
    for key in {*REPLAY_SETTINGS, *(k for k in settings if k.startswith("ctf-link-"))}:
        ctfdb.set_setting(target, key, settings.get(key), source="import")
    ctfdb.copy_purchases(slug, target)
    return ctf


def export(hub, body):
    """Build the run report from everything streamed so far, plus the names and renames the page knows."""
    names = {}

    def merge(source):
        for pid, info in (source or {}).items():
            names.setdefault(pid, {}).update({k: v for k, v in info.items() if v})

    with hub.lock:
        entries, seen = list(hub.entries), dict(hub.names)
    if not entries:
        raise ValueError("There are no log lines to export yet.")
    merge(seen)
    merge(body.get("seen"))
    if (ROOT / "names.csv").exists():
        merge(ctf_report.load_names(ROOT / "names.csv"))
    merge(body.get("people"))
    merge({pid: {"alias": a} for pid, a in (body.get("aliases") or {}).items()})
    merges = json.loads((ROOT / "merges.json").read_text()) if (ROOT / "merges.json").exists() else {}
    cutoff = body.get("cutoff")
    cutoff = datetime.fromtimestamp(cutoff / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if cutoff else None

    report = ctf_report.analyse(entries, names, merges, cutoff, anonymize=bool(body.get("anonymize")),
                                spent=body.get("spent"), game=hub.cfg["profile"],
                                include_staff=bool(hub.settings.get("ctf-include-staff")))
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    saved = None if body.get("anonymize") else ctf_report.names_to_save(report, names)
    folder, zip_path, data = ctf_report.package(report, ROOT / "reports" / f"{hub.slug}-{stamp}",
                                                body.get("title") or hub.cfg["title"],
                                                body.get("event") or hub.cfg["event"], saved, merges,
                                                body.get("replay"), ctfdb.history(hub.slug))
    hub.log(f"[export] {len(report['players'])} participants -> {zip_path}")
    return zip_path.name, data


def pot_action(ev, body):
    hub, action = ev.hub, body.get("action")
    if action == "toggle":
        hub.set_config(ctfdb.update_ctf(hub.slug, {"pot": {"enabled": bool(body.get("enabled"))}}, source="dashboard"))
        return hub.pot
    if not hub.cfg["pot"]["enabled"]:
        raise ValueError("The pot is switched off for this CTF.")
    if ev.replayer and action in ("buy", "update", "undo"):
        raise ValueError("Purchases are fixed during a replay.")
    if action == "buy":
        pot.append_purchase(hub.slug, body.get("team", ""), body.get("card", ""), body.get("kind", ""),
                            body.get("cost"), exact=bool(body.get("exact")))
    elif action == "update":
        pot.update_purchase(hub.slug, int(body.get("id")), str(body.get("timestamp") or ""), body.get("changes") or {})
    elif action == "undo":
        pot.undo_last(hub.slug)
    elif action != "status":
        raise ValueError("action must be one of: buy, update, undo, toggle, status")
    hub.refresh_pot()
    return hub.pot


def boot_page(ev):
    """The page, with its CTF's settings written in, so it starts with them rather than a flash of defaults."""
    boot = {"slug": ev.slug, "config": ev.hub.cfg, "settings": ev.hub.settings, "ctfs": ev.hub.ctfs,
            "games": {name: games.profile(name) for name in games.PRESETS}, "defaultGame": games.DEFAULT,
            "org": org.page_info()}
    data = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.read_text(encoding="utf-8").replace("window.CTF_BOOT = null;", f"window.CTF_BOOT = {data};", 1)


def no_ctf_page(slug=None):
    ctfs = ctfdb.list_ctfs(include_archived=False)
    items = "".join(f'<li><a href="/c/{c["slug"]}/?view=dashboard">{c["title"]}</a> ({c["slug"]}, {c["mode"]})</li>'
                    for c in ctfs)
    head = f"There is no running CTF called <b>{slug}</b>." if slug else "There are no CTFs yet."
    return (f"<!doctype html><meta charset=utf-8><title>CTF leaderboard</title>"
            f"<body style='font:16px system-ui;padding:40px;background:#0f172a;color:#fff'>"
            f"<p>{head}</p>" + (f"<ul>{items}</ul>" if items else "") +
            "<p>Create one with <code>python3 ctf.py add &lt;name&gt; --track &lt;team/track&gt;</code>.</p>")


def make_handler(manager):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(ROOT), **kwargs)

        def log_message(self, *args):
            pass

        def reply(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
            body = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def json_reply(self, data):
            self.reply(200, json.dumps(data), "application/json; charset=utf-8")

        def redirect(self, to):
            self.send_response(302)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def read_body(self):
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

        def parts(self):
            path, _, query = self.path.partition("?")
            m = re.fullmatch(r"/c/([a-z0-9-]+)(/.*)?", path)
            return path, query, (m.group(1) if m else None), (m.group(2) if m else None)

        def do_GET(self):
            path, query, slug, rest = self.parts()
            if path == "/":
                current = ctfdb.current_slug()
                if not current:
                    return self.reply(200, no_ctf_page(), "text/html; charset=utf-8")
                return self.redirect(f"/c/{current}/" + (f"?{query}" if query else ""))
            if path == "/api/ctfs":
                return self.json_reply(ctfdb.list_ctfs())
            if path == "/api/runs":
                return self.json_reply(recorded_runs())
            if slug and rest is None:
                return self.redirect(f"/c/{slug}/" + (f"?{query}" if query else ""))
            if slug and rest in ("/", "/index.html"):
                ev = manager.get(slug)
                if not ev:
                    return self.reply(404, no_ctf_page(slug), "text/html; charset=utf-8")
                return self.reply(200, boot_page(ev), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if slug and rest == "/events":
                ev = manager.get(slug)
                return self.events(ev) if ev else self.send_error(404)
            if slug and rest == "/history":
                return self.json_reply(ctfdb.history(slug, 300)) if ctfdb.get_ctf(slug) else self.send_error(404)
            if slug and rest == "/debrief":
                ctf = ctfdb.get_ctf(slug)
                return self.json_reply(debrief_docs(ctf)) if ctf else self.send_error(404)
            # Only the page's own assets and the org folder are served: the rest of this folder holds names, logs
            # and reports. Paths are decoded before they're checked, and must resolve to inside one of the two.
            static = urllib.parse.unquote(rest if slug else path)
            if static.startswith("/org/"):
                file = org.file(static[5:])
                return self.send_file(file) if file else self.send_error(404)
            if not static.startswith("/assets/"):
                return self.send_error(404)
            file = (ROOT / static[1:]).resolve()
            if file.is_file() and ASSETS in file.parents:
                return self.send_file(file)
            # Screen settings saved as assets/... (a team photo, a partner logo) may be the org folder's.
            file = org.file(static[1:])
            return self.send_file(file) if file else self.send_error(404)

        def send_file(self, file):
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            return self.reply(200, file.read_bytes(), kind, {"Cache-Control": "no-cache"})

        def do_HEAD(self):
            # SimpleHTTPRequestHandler's own would answer for any file in this folder.
            self.send_error(405)

        def do_POST(self):
            # Any web page can make the browser POST here. Only this server's own pages (and clients that send
            # no Origin, like curl or a script) may change anything.
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                return self.reply(403, "Requests from other sites aren't accepted.")
            path, _, slug, rest = self.parts()
            try:
                body = self.read_body()
                if path == "/api/ctfs":
                    cfg = body.get("config") or {}
                    ctf = ctfdb.create_ctf(body.get("slug") or cfg.get("title") or "ctf", cfg)
                    manager.reconcile()
                    return self.json_reply(ctf)
                m = re.fullmatch(r"/api/runs/([a-z0-9-]+)/replay", path)
                if m:
                    ctf = start_run_replay(m.group(1))
                    manager.reconcile()
                    ev = manager.get(ctf["slug"])
                    if ev:
                        ev.play()
                    return self.json_reply(ctf)
                ev = manager.get(slug) if slug else None
                if not ev:
                    return self.reply(404, "There is no running CTF by that name.")
                if rest == "/replay":
                    if ev.cfg["mode"] != "replay":
                        raise ValueError("This CTF isn't a replay.")
                    if not ev.replayer:
                        ev.play()  # its own Play or Restart button starts a replay that is still waiting
                    if ev.replayer and body.get("action") not in ("play", "restart"):
                        ev.replayer.command(body.get("action"), body.get("at"))
                    return self.reply(204)
                if rest == "/pot":
                    return self.json_reply(pot_action(ev, body))
                if rest == "/setting":
                    key = str(body.get("key") or "")
                    if not SETTING_KEY.fullmatch(key):
                        raise ValueError(f"Unknown setting {key!r}")
                    ev.hub.set_setting(key, body.get("value"), body.get("from"))
                    return self.reply(204)
                if rest == "/signal":
                    ev.hub.signal(body)
                    return self.reply(204)
                if rest == "/select":
                    ctfdb.set_meta("current", slug)
                    return self.reply(204)
                if rest == "/config":
                    ctf = ctfdb.update_ctf(slug, body.get("changes") or {}, source="dashboard")
                    manager.reconcile()
                    return self.json_reply(ctf)
                if rest == "/export":
                    name, data = export(ev.hub, body)
                    return self.reply(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{name}"'})
                return self.send_error(404)
            except Exception as e:  # noqa: BLE001 - report any failure back to the page
                return self.reply(400, str(e))

        def send_event(self, kind, data):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        def events(self, ev):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            q, snap = ev.hub.subscribe()
            try:
                for kind in ("status", "auth", "namesapi", "config", "ctfs", "settings", "names", "pot"):
                    self.send_event(kind, snap[kind])
                if snap["clock"]:
                    self.send_event("clock", snap["clock"])
                self.send_event("backlog", snap["backlog"])
                while True:
                    try:
                        self.send_event(*q.get(timeout=15))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                ev.hub.unsubscribe(q)

    return Handler


def define_ctf(args):
    """The single-event options still work: they add a CTF, or update it, and it then opens by default."""
    if not (args.ctf or args.replay or args.track or args.since or args.invite or args.no_pot or args.purchases or args.names
            or args.game):
        return None
    changes = {"game": args.game} if args.game else {}
    if args.replay:
        path = resolve(args.replay).resolve()
        slug = args.ctf or ctfdb.slugify(path.name if path.is_dir() else path.stem)
        changes.update(mode="replay", replay=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path))
        changes.update({k: v for k, v in {"speed": args.speed, "countdown": args.countdown, "minutes": args.minutes}.items()
                        if v is not None})
    else:
        slug = args.ctf or "live"
        if args.track or args.since or args.invite or not ctfdb.get_ctf(slug):
            changes["mode"] = "live"
        changes.update({k: v for k, v in {"track": args.track, "since": args.since}.items() if v})
        if args.invite:
            changes["invites"] = args.invite
    if args.game and not ctfdb.get_ctf(slug):
        filled = games.new_ctf(args.game)
        changes.setdefault("title", filled.get("title"))
        if changes.get("mode") == "live" and "track" not in changes and filled.get("track"):
            changes["track"] = filled["track"]
        changes = {k: v for k, v in changes.items() if v is not None}
    if args.no_pot:
        changes["pot"] = {"enabled": False}
    if ctfdb.get_ctf(slug):
        ctf = ctfdb.update_ctf(slug, changes, source="import") if changes else ctfdb.get_ctf(slug)
    else:
        ctf = ctfdb.create_ctf(slug, changes)
        print(f"Added the CTF {slug} to {ctfdb.DB_PATH.name}", flush=True)
    if args.purchases:
        if ctf["mode"] == "replay":
            n = ctfdb.import_purchases(slug, args.purchases, replace=True)
            print(f"[{slug}] {n} purchases from {args.purchases}", flush=True)
        elif ctfdb.list_purchases(slug):
            print(f"[{slug}] Already has purchases, so {args.purchases} wasn't imported. "
                  f"Use: python3 pot.py --ctf {slug} import {args.purchases}", flush=True)
        else:
            n = ctfdb.import_purchases(slug, args.purchases)
            print(f"[{slug}] Imported {n} purchases from {args.purchases}", flush=True)
    for path in args.names:
        ctfdb.save_names(slug, read_names_file(path))
    ctfdb.set_meta("current", slug)
    return slug


def _lsof(pid, *what):
    try:
        out = subprocess.run(["lsof", "-nP", "-a", "-p", str(pid), *what, "-Fn"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line[1:] for line in out.splitlines() if line.startswith("n")]


def other_servers():
    """Other serve.py processes on this computer: their pid, port, folder and database (best guess without $CTF_DB)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in out.splitlines():
        pid, _, command = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            argv = shlex.split(command)
        except ValueError:
            argv = command.split()
        script = next((a for a in argv if Path(a).name == "serve.py"), None)
        if not script or not any("python" in Path(a).name.lower() for a in argv[:argv.index(script)]):
            continue
        cwd = next(iter(_lsof(pid, "-d", "cwd")), None)
        ports = sorted({int(n.rsplit(":", 1)[1]) for n in _lsof(pid, "-iTCP", "-sTCP:LISTEN") if n.rsplit(":", 1)[-1].isdigit()})
        db = None
        if cwd:
            base = Path(cwd)
            given = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--db"), None)
            given = given or next((a.split("=", 1)[1] for a in argv if a.startswith("--db=")), None)
            db = (base / given).resolve() if given else (base / script).resolve().parent / "ctf.db"
        found.append({"pid": int(pid), "ports": ports, "cwd": cwd, "db": db, "command": " ".join(argv[argv.index(script):])})
    return found


def check_other_servers(port):
    """Say which other leaderboards are running and offer to stop them; those on the same database stream twice."""
    others = other_servers()
    if not others:
        return
    here = ctfdb.DB_PATH.resolve()
    print(f"{len(others)} other leaderboard server{'s are' if len(others) > 1 else ' is'} running:", flush=True)
    for o in others:
        where = f"port {', '.join(map(str, o['ports']))}" if o["ports"] else "no port"
        same = o["db"] == here
        print(f"  pid {o['pid']:<7} {where:<11} {o['command']}", flush=True)
        if same:
            print("                      uses this database too, so it streams and records the same CTFs", flush=True)
        if port in o["ports"]:
            print(f"                      has port {port}, which this one needs", flush=True)
    pids = " ".join(str(o["pid"]) for o in others)
    if not sys.stdin.isatty():
        print(f"Stop them with: kill {pids}", flush=True)
        return
    try:
        answer = input(f"Stop {'them' if len(others) > 1 else 'it'} before starting? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes"):
        print(f"Leaving {'them' if len(others) > 1 else 'it'} running. To stop later: kill {pids}", flush=True)
        return
    for o in others:
        try:
            os.kill(o["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            print(f"  Not allowed to stop pid {o['pid']}", flush=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_alive(o["pid"]) for o in others):
        time.sleep(.2)
    for o in others:
        print(f"  pid {o['pid']}: {'still running, try kill -9 ' + str(o['pid']) if _alive(o['pid']) else 'stopped'}", flush=True)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--org", metavar="FOLDER", help="your org folder: name, logo, themes, games (default $EVENT_CONTROL_ORG)")
    ap.add_argument("--db", metavar="FILE", help="the CTF database (default ctf.db here, or $CTF_DB)")
    ap.add_argument("--cli", default="instruqt", help="path to the instruqt CLI")
    ap.add_argument("--names-every", type=float, default=20, metavar="SECONDS", help="how often to check who is playing")
    ap.add_argument("--no-open", action="store_true", help="don't open a browser window")
    ap.add_argument("--no-record", action="store_true", help="don't record live log lines and names in the database")
    ap.add_argument("--no-check", action="store_true", help="don't look for other leaderboard servers before starting")
    one = ap.add_argument_group("add or update one CTF from here (ctf.py can do more)")
    one.add_argument("--ctf", metavar="NAME", help="the CTF the options below are for; it opens by default")
    one.add_argument("--track", help="team-slug/track-slug to stream (several separated by spaces)")
    one.add_argument("--game", help=f"what it scores: {', '.join(games.PRESETS)} (default {games.DEFAULT}; "
                                    "a game's tracks are streamed unless --track is given)")
    one.add_argument("--since", help="where the live log starts: a duration (4h, 90m) or an RFC3339 time")
    one.add_argument("--invite", action="append", default=[], metavar="ID",
                     help="invite ID or link to fetch player names from (repeat for several invites)")
    one.add_argument("--replay", metavar="PATH",
                     help="replay a report folder, a log export (.json) or saved CLI output instead of going live; "
                          "names.json and replay.json (countdown, partner logo, links) in the same folder are used too")
    one.add_argument("--speed", type=float, help="with --replay: playback speed (20 = 20x real time; 0 = open at the end, paused)")
    one.add_argument("--countdown", metavar="TIME",
                     help="with --replay: when the countdown was started (11:29 local time, or a full date and time)")
    one.add_argument("--minutes", type=float, help="how long the countdown ran (default 60)")
    one.add_argument("--names", action="append", default=[], metavar="FILE",
                     help="names.json from an earlier run or report to show player names (repeat for several files)")
    one.add_argument("--no-pot", action="store_true", help="switch the shared hint pot off for this CTF")
    one.add_argument("--purchases", metavar="CSV",
                     help="hint purchases to load; in a replay they replace its purchases and drain along its clock")
    args = ap.parse_args()
    if args.db:
        ctfdb.DB_PATH = Path(args.db).resolve()
    if not args.no_check:
        check_other_servers(args.port)
    # The port comes first, so a server that can't start doesn't leave streams running.
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), None)
    except OSError as e:
        raise SystemExit(f"Can't listen on port {args.port} ({e.strerror}). Stop what is using it, or try another --port.")

    try:
        named = define_ctf(args)
    except ValueError as e:
        raise SystemExit(f"Error: {e}")
    if not ctfdb.list_ctfs() and (DEMO / "log.txt").exists():
        ctfdb.create_ctf("riptide-demo", {"mode": "replay", "replay": str(DEMO.relative_to(ROOT)), "game": "riptide",
                                          "title": "Operation Riptide", "speed": 20,
                                          "debrief": "examples/riptide-debrief"})
        ctfdb.import_purchases("riptide-demo", DEMO / "purchases.csv")
        print("Added riptide-demo, a replay of the example run in examples/riptide-replay. Press play on the "
              "Countdown card in its dashboard to play it; add your own CTFs in the dashboard or with ctf.py.",
              flush=True)

    manager = Manager(args.cli, not args.no_record, args.names_every,
                      play=[named] if args.replay and named else [])
    server.RequestHandlerClass = make_handler(manager)
    manager.reconcile()
    threading.Thread(target=manager.run, daemon=True).start()
    server.daemon_threads = True

    url = f"http://localhost:{args.port}/"
    print(f"Database: {ctfdb.DB_PATH}", flush=True)
    for c in ctfdb.list_ctfs(include_archived=False):
        note = "   replay, plays when you press play in its dashboard" if c["mode"] == "replay" and not (args.replay and named == c["slug"]) else ""
        print(f"  {c['slug']:<22} {url}c/{c['slug']}/   (dashboard: ?view=dashboard){note}", flush=True)
    print(f"Leaderboard running at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        threading.Timer(0.5, webbrowser.open, (url,)).start()

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        for proc in CHILDREN:
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    main()
