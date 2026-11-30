"""The CTF database: every event's settings, its recorded log lines and names, hint purchases and screen settings.

One SQLite file (ctf.db next to this file, or $CTF_DB) holds any number of CTFs, so several can run side by side
with different settings. Each CTF is a row in `ctfs` with a JSON config; everything else is keyed by its slug.
Every change to a CTF's config or screen settings is also written to `changes`, so after an event it shows what
changed, when, and from where (`ctf.py history <slug>`).
Only the standard library is used.
"""
import csv
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import deck
import games
import org

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("CTF_DB", ROOT / "ctf.db"))
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
MODES = ("live", "replay")
TEAM_LABEL = "Ask us\nfor help"
# Filled in when a CTF is read, never stored.
DERIVED = ("slug", "created", "profile")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ctfs (slug TEXT PRIMARY KEY, created TEXT NOT NULL, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log (
    ctf TEXT NOT NULL, t TEXT NOT NULL, p TEXT NOT NULL, s TEXT NOT NULL, m TEXT NOT NULL,
    PRIMARY KEY (ctf, t, p, m)
);
CREATE TABLE IF NOT EXISTS names (ctf TEXT NOT NULL, pid TEXT NOT NULL, name TEXT, email TEXT, PRIMARY KEY (ctf, pid));
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ctf TEXT NOT NULL, timestamp TEXT NOT NULL,
    team TEXT NOT NULL, card TEXT NOT NULL, kind TEXT NOT NULL, cost INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS purchases_by_ctf ON purchases (ctf, id);
CREATE TABLE IF NOT EXISTS settings (ctf TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (ctf, key));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ctf TEXT NOT NULL, t TEXT NOT NULL, source TEXT NOT NULL,
    key TEXT NOT NULL, old TEXT, new TEXT
);
CREATE INDEX IF NOT EXISTS changes_by_ctf ON changes (ctf, id);
"""
# Where a change came from: ctf.py, the dashboard (its Settings dialog, toggles and screen settings), or a CTF being
# filled in from elsewhere (serve.py's own options, or a replay made from a recorded run).
SOURCES = ("cli", "dashboard", "import")
# Screen settings the page saves by itself while the board runs, so they aren't kept in the history:
#   ctf-timer       the countdown, saved again when it starts, stops and runs out
#   ctf-final       the end-of-game freeze, which follows the countdown running out
#   ctf-checked-in  who a helper has checked on, clicked many times an hour
#   ctf-card-held   the join card's pause button
#   ctf-seen        names seen live (the page doesn't send these, the server has them already)
#   ctf-people      a whole activity report of names and emails: data, not a setting
UNTRACKED_SETTINGS = frozenset(("ctf-timer", "ctf-final", "ctf-checked-in", "ctf-card-held", "ctf-seen", "ctf-people"))


def default_config():
    game = games.PRESETS.get(games.DEFAULT) or {}
    return {
        "title": game.get("title") or "Capture the Flag",
        "subtitle": game.get("subtitle") or "",
        "event": "Capture the Flag",
        "mode": "live",
        # The game being scored: a preset in games.py, or a profile of its own.
        "game": games.DEFAULT,
        # Live: the tracks to stream (separated by spaces or commas), where to start, invites to read names from,
        # and whether to stream at all.
        "track": " ".join(games.Game(games.DEFAULT).tracks) if games.DEFAULT else "",
        "since": "4h",
        "invites": [],
        "streaming": True,
        # Replay: a report folder, log export or saved CLI output, and how to play it.
        "replay": "",
        "speed": 0,
        "countdown": "",
        "minutes": 60,
        "pot": {
            "enabled": True,
            "start": int(os.getenv("POT_START", "10000")),
            "gold": int(os.getenv("POT_GOLD_THRESHOLD", "7000")),
            "silver": int(os.getenv("POT_SILVER_THRESHOLD", "4000")),
            # Earn and spend: with a flag payment, the pot starts at earn_start and every flag captured pays into it.
            # 0 keeps it spend-only, starting at `start`.
            "flag_value": int(os.getenv("POT_FLAG_VALUE", "0")),
            # And each bonus challenge completed pays this in, once per challenge per player.
            "bonus_value": int(os.getenv("POT_BONUS_VALUE", "0")),
            "earn_start": int(os.getenv("POT_EARN_START", "5000")),
        },
        # Hint and solution cards: code -> name. Empty means the standard codes, unnamed.
        "cards": {},
        "archived": False,
    }


_ready = set()


@contextmanager
def connect(path=None):
    """A connection for one `with` block: committed (or rolled back) and closed when it ends.

    sqlite3's own `with conn` only commits, so a long-running server would otherwise keep a file handle
    per call until it runs out of them.
    """
    path = Path(path or DB_PATH)
    conn = sqlite3.connect(path, timeout=15)
    try:
        conn.row_factory = sqlite3.Row
        if path not in _ready:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            _ready.add(path)
        with conn:
            yield conn
    finally:
        conn.close()


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:63]
    return slug or "ctf"


def absolute_since(value, now=None):
    """A duration like 4h or 90m becomes the UTC time that long ago, so a restart picks up from the same point."""
    text = str(value or "").strip()
    parts = re.findall(r"(\d+)\s*([dhms])", text)
    if not text or not parts or "".join(n + u for n, u in parts) != re.sub(r"\s+", "", text):
        return text
    units = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
    delta = sum((timedelta(**{units[u]: int(n)}) for n, u in parts), timedelta())
    return ((now or datetime.now(timezone.utc)) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def merge_config(base, changes):
    out = {**base, **{k: v for k, v in changes.items() if k not in ("pot", *DERIVED)}}
    out["pot"] = {**base.get("pot", {}), **(changes.get("pot") or {})}
    return out


def tracks(cfg):
    return [t for t in re.split(r"[\s,]+", str(cfg.get("track") or "")) if t]


def check_config(cfg):
    if cfg["mode"] not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    if cfg["mode"] == "live" and not tracks(cfg):
        raise ValueError("A live CTF needs a track (team-slug/track-slug)")
    cfg["track"] = " ".join(tracks(cfg))
    games.profile(cfg.get("game"))
    cfg["cards"] = deck.normalize(cfg.get("cards"))
    if cfg["mode"] == "replay" and not str(cfg.get("replay") or "").strip():
        raise ValueError("A replay needs a report folder or log file to play")
    if isinstance(cfg.get("invites"), str):
        cfg["invites"] = [i for i in re.split(r"[\s,]+", cfg["invites"]) if i]
    pot = cfg["pot"]
    for key in ("start", "gold", "silver", "flag_value", "bonus_value", "earn_start"):
        pot[key] = int(pot[key])
    earns = pot["flag_value"] > 0 or pot["bonus_value"] > 0
    if not pot["gold"] >= pot["silver"] >= 0:
        raise ValueError("The pot needs gold >= silver >= 0")
    if not earns and pot["start"] < pot["gold"]:
        raise ValueError("A spend-only pot needs start >= gold, or it can never be gold")
    if pot["flag_value"] < 0 or pot["bonus_value"] < 0 or pot["earn_start"] < 0:
        raise ValueError("The flag and bonus payments and the earn-and-spend start can't be negative")
    cfg["speed"] = float(cfg.get("speed") or 0)
    cfg["minutes"] = float(cfg.get("minutes") or 60)
    return cfg


def _row(r):
    cfg = merge_config(default_config(), json.loads(r["config"]))
    return {"slug": r["slug"], "created": r["created"], **cfg, "profile": games.profile(cfg["game"])}


def list_ctfs(include_archived=True):
    with connect() as conn:
        rows = [_row(r) for r in conn.execute("SELECT * FROM ctfs ORDER BY created, slug")]
    return [r for r in rows if include_archived or not r["archived"]]


def get_ctf(slug):
    with connect() as conn:
        r = conn.execute("SELECT * FROM ctfs WHERE slug = ?", (slug,)).fetchone()
    return _row(r) if r else None


def display_defaults():
    """Screen settings a new CTF starts with: the team, the partner logo and the links in org.json's "screen"."""
    cfg = org.screen_defaults()
    if not cfg:
        return {}
    team = [{**m, "image": org.url(m["image"]) or m["image"]} if m.get("image") else m for m in cfg.get("team", [])]
    out = {"ctf-display": {"teamLabel": cfg.get("teamLabel", TEAM_LABEL), "team": team}}
    if cfg.get("partner"):
        out["ctf-partner"] = org.url(cfg["partner"]) or cfg["partner"]
    for key, link in (cfg.get("links") or {}).items():
        out[f"ctf-link-{key}"] = link
    return out


def create_ctf(slug, config):
    slug = slugify(slug)
    if not SLUG.fullmatch(slug):
        raise ValueError("Name a CTF with letters, digits and hyphens")
    cfg = check_config(merge_config(default_config(), config))
    if cfg["mode"] == "live":
        cfg["since"] = absolute_since(cfg["since"])
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with connect() as conn:
        if conn.execute("SELECT 1 FROM ctfs WHERE slug = ?", (slug,)).fetchone():
            raise ValueError(f"There is already a CTF called {slug}")
        conn.execute("INSERT INTO ctfs (slug, created, config) VALUES (?, ?, ?)", (slug, created, json.dumps(cfg)))
        for key, value in display_defaults().items():
            conn.execute("INSERT OR IGNORE INTO settings (ctf, key, value) VALUES (?, ?, ?)", (slug, key, json.dumps(value)))
    return get_ctf(slug)


def update_ctf(slug, changes, *, source):
    """Change some of a CTF's config. `source` (one of SOURCES) goes in the history with every key that changed."""
    current = get_ctf(slug)
    if not current:
        raise ValueError(f"No CTF called {slug}")
    base = {k: v for k, v in current.items() if k not in DERIVED}
    cfg = check_config(merge_config(base, changes))
    if cfg["mode"] == "live" and "since" in changes:
        cfg["since"] = absolute_since(cfg["since"])
    with connect() as conn:
        conn.execute("UPDATE ctfs SET config = ? WHERE slug = ?", (json.dumps(cfg), slug))
        record_changes(conn, slug, source, flatten(base), flatten(cfg))
    return get_ctf(slug)


def delete_ctf(slug):
    with connect() as conn:
        for table in ("log", "names", "purchases", "settings", "changes"):
            conn.execute(f"DELETE FROM {table} WHERE ctf = ?", (slug,))
        conn.execute("DELETE FROM ctfs WHERE slug = ?", (slug,))


def get_meta(key, default=None):
    with connect() as conn:
        r = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(key, value):
    with connect() as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def current_slug():
    """The CTF last picked in a dashboard, else the newest one that isn't archived."""
    ctfs = list_ctfs(include_archived=False)
    picked = get_meta("current")
    if any(c["slug"] == picked for c in ctfs):
        return picked
    return ctfs[-1]["slug"] if ctfs else None


# ---------- recorded log lines and names ----------

def add_log(slug, entries):
    """Record log entries ({t, p, s, m}); returns how many were new."""
    with connect() as conn:
        before = conn.total_changes
        conn.executemany("INSERT OR IGNORE INTO log (ctf, t, p, s, m) VALUES (?, ?, ?, ?, ?)",
                         [(slug, e["t"], e["p"], e["s"], e["m"]) for e in entries])
        return conn.total_changes - before


def load_log(slug):
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT t, p, s, m FROM log WHERE ctf = ? ORDER BY t, rowid", (slug,))]


def log_summary():
    """Every CTF with recorded log lines: how many, and the first and last line's time."""
    with connect() as conn:
        return {r["ctf"]: {"lines": r["n"], "first": r["first"], "last": r["last"]} for r in conn.execute(
            "SELECT ctf, count(*) AS n, min(t) AS first, max(t) AS last FROM log GROUP BY ctf")}


def last_log_time(slug):
    with connect() as conn:
        r = conn.execute("SELECT max(t) AS t FROM log WHERE ctf = ?", (slug,)).fetchone()
    return r["t"]


def save_names(slug, names):
    with connect() as conn:
        conn.executemany(
            "INSERT INTO names (ctf, pid, name, email) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(ctf, pid) DO UPDATE SET name = excluded.name, email = excluded.email",
            [(slug, pid, n.get("name", ""), n.get("email", "")) for pid, n in names.items()])


def load_names(slug):
    with connect() as conn:
        return {r["pid"]: {"name": r["name"] or "", "email": r["email"] or ""}
                for r in conn.execute("SELECT pid, name, email FROM names WHERE ctf = ?", (slug,))}


# ---------- screen settings (what the page used to keep in the browser) ----------

def get_settings(slug):
    with connect() as conn:
        return {r["key"]: json.loads(r["value"]) for r in conn.execute("SELECT key, value FROM settings WHERE ctf = ?", (slug,))}


def set_setting(slug, key, value, *, source):
    """Save one screen setting (None removes it). `source` is as for update_ctf; see UNTRACKED_SETTINGS for the
    ones left out of the history."""
    with connect() as conn:
        if key not in UNTRACKED_SETTINGS:
            r = conn.execute("SELECT value FROM settings WHERE ctf = ? AND key = ?", (slug, key)).fetchone()
            old = json.loads(r["value"]) if r else None
            record_changes(conn, slug, source, flatten(old, key), flatten(value, key))
        if value is None:
            conn.execute("DELETE FROM settings WHERE ctf = ? AND key = ?", (slug, key))
        else:
            conn.execute("INSERT INTO settings (ctf, key, value) VALUES (?, ?, ?) "
                         "ON CONFLICT(ctf, key) DO UPDATE SET value = excluded.value", (slug, key, json.dumps(value)))


# ---------- the history of config and setting changes ----------

def flatten(value, prefix=""):
    """{"pot": {"gold": 7000}} becomes {"pot.gold": 7000}. Lists, and anything else that isn't a dict, stay whole.
    An empty dict has no keys, so a first alias shows as that alias being set, not as {} being unset."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix: value}


def _kept(value):
    """What the history keeps of a value: JSON, with an image (a partner logo as a data URL) cut down to its size."""
    if value is None:
        return None
    if isinstance(value, str) and value.startswith("data:"):
        value = f"(image, {max(1, len(value) * 3 // 4 // 1024)} kB)"
    return json.dumps(value, ensure_ascii=False)


def record_changes(conn, slug, source, old, new):
    """Write a row for each key whose value differs between two flattened configs; a key only on one side was
    unset on the other. Compared as JSON, so True and 1 aren't taken for the same value."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of: {', '.join(SOURCES)}")
    t = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for key in sorted(set(old) | set(new)):
        before, after = _kept(old.get(key)), _kept(new.get(key))
        if before != after:
            rows.append((slug, t, source, key, before, after))
    conn.executemany("INSERT INTO changes (ctf, t, source, key, old, new) VALUES (?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def history(slug, limit=None):
    """A CTF's changes, newest first: {id, t, source, key, old, new}, with old and new as values (None for unset)."""
    sql = "SELECT id, t, source, key, old, new FROM changes WHERE ctf = ? ORDER BY id DESC"
    with connect() as conn:
        rows = conn.execute(sql + (" LIMIT ?" if limit else ""), (slug, int(limit)) if limit else (slug,)).fetchall()
    return [{**dict(r), "old": None if r["old"] is None else json.loads(r["old"]),
             "new": None if r["new"] is None else json.loads(r["new"])} for r in rows]


def shown(value):
    """A history value as text: unset, a string as it is, anything else as JSON."""
    if value is None:
        return "(unset)"
    if isinstance(value, str):
        return value if value else '""'
    return json.dumps(value, ensure_ascii=False)


# ---------- hint purchases ----------

def list_purchases(slug):
    with connect() as conn:
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in conn.execute(
            "SELECT id, timestamp, team, card, kind, cost, enabled FROM purchases WHERE ctf = ? ORDER BY id", (slug,))]


def add_purchase(slug, timestamp, team, card, kind, cost, enabled=True):
    with connect() as conn:
        cur = conn.execute("INSERT INTO purchases (ctf, timestamp, team, card, kind, cost, enabled) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (slug, timestamp, team, card, kind, int(cost), int(bool(enabled))))
        return cur.lastrowid


def update_purchase(slug, row_id, fields):
    cols = {k: v for k, v in fields.items() if k in ("team", "card", "kind", "cost", "enabled")}
    if "enabled" in cols:
        cols["enabled"] = int(bool(cols["enabled"]))
    if not cols:
        return
    with connect() as conn:
        conn.execute(f"UPDATE purchases SET {', '.join(f'{k} = ?' for k in cols)} WHERE ctf = ? AND id = ?",
                     (*cols.values(), slug, row_id))


def delete_purchase(slug, row_id):
    with connect() as conn:
        conn.execute("DELETE FROM purchases WHERE ctf = ? AND id = ?", (slug, row_id))


def import_purchases(slug, path, replace=False, warn=None):
    """Read a purchases.csv (timestamp,team,card,kind,cost[,enabled]); rows that don't parse are skipped."""
    import pot

    ctf = get_ctf(slug)
    rows = pot.parse_csv(path, warn=warn, cards=ctf["cards"] if ctf else None)
    with connect() as conn:
        if replace:
            conn.execute("DELETE FROM purchases WHERE ctf = ?", (slug,))
        conn.executemany("INSERT INTO purchases (ctf, timestamp, team, card, kind, cost, enabled) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(slug, r["timestamp"], r["team"], r["card"], r["kind"], r["cost"], int(r["enabled"])) for r in rows])
    return len(rows)


def copy_purchases(source, target):
    """Make target's purchases the same as source's, for a replay of a recorded run."""
    with connect() as conn:
        conn.execute("DELETE FROM purchases WHERE ctf = ?", (target,))
        conn.execute("INSERT INTO purchases (ctf, timestamp, team, card, kind, cost, enabled) "
                     "SELECT ?, timestamp, team, card, kind, cost, enabled FROM purchases WHERE ctf = ? ORDER BY id",
                     (target, source))


def export_purchases(slug, path):
    rows = list_purchases(slug)
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "team", "card", "kind", "cost", "enabled"])
        for r in rows:
            writer.writerow([r["timestamp"], r["team"], r["card"], r["kind"], r["cost"], "yes" if r["enabled"] else "no"])
    return len(rows)
