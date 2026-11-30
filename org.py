"""The organization running the events: its name, logo, themes, games and what a new CTF's screen shows.

All of it lives in an org folder, outside this repo if you like, named by $EVENT_CONTROL_ORG (or serve.py's --org):

    my-org/
      org.json        name, logo, mark, staff email domains, default theme and game, screen defaults
      assets/         logos, team photos, fonts; served at /org/assets/...
      themes/*.css    extra themes, each listed in org.json
      games/*.json    extra games, alongside the ones in this repo's games/

Without one, the board is unbranded. examples/lanternfish-labs is a complete example.
Only the standard library is used.

    python3 org.py check examples/lanternfish-labs   # what's wrong with an org folder; exits 1 on errors
    python3 org.py check                             # just this repo's games/
"""
import argparse
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV = "EVENT_CONTROL_ORG"
# Instruqt's own accounts are hidden from the board unless a CTF shows staff.
STAFF_DOMAINS = ("instruqt.com",)
# Theme families built into the page; each has a dark and a light mode.
BUILTIN_THEMES = ("slate", "high-contrast")


def folder():
    value = os.getenv(ENV, "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    return (path if path.is_absolute() else Path.cwd() / path).resolve()


@lru_cache(maxsize=None)
def _load(path):
    if path is None:
        return {}
    try:
        return json.loads((path / "org.json").read_text())
    except FileNotFoundError:
        raise SystemExit(f"{ENV} is {path}, but there is no org.json in it") from None
    except ValueError as e:
        raise SystemExit(f"{path / 'org.json'} isn't valid JSON: {e}") from None


def config():
    """org.json, or {} without an org folder."""
    return _load(folder())


def file(rel):
    """A file in the org folder, or None if it isn't there or would be outside it."""
    base = folder()
    if not base or not rel:
        return None
    path = (base / rel).resolve()
    return path if path.is_file() and base in path.parents else None


def url(rel):
    return f"/org/{rel}" if file(rel) else ""


def name():
    return str(config().get("name") or "")


def staff_domains():
    return sorted({*STAFF_DOMAINS, *(str(d).lower().lstrip("@") for d in config().get("staffDomains") or [])})


def is_staff(email):
    domain = str(email or "").lower().rpartition("@")[2]
    return bool(domain) and domain in staff_domains()


def themes():
    """Extra theme families: [{id, label, css}], with css as a URL."""
    out = []
    for t in config().get("themes") or []:
        if t.get("id") and url(t.get("css")):
            out.append({"id": str(t["id"]), "label": str(t.get("label") or t["id"]), "css": url(t["css"])})
    return out


def theme_names():
    """Every theme a board can be set to, like slate-dark or high-contrast-light."""
    return [f"{f}-{m}" for f in (*BUILTIN_THEMES, *(t["id"] for t in themes())) for m in ("dark", "light")]


def default_theme():
    theme = str(config().get("theme") or "")
    return theme if theme in theme_names() else "slate-dark"


def games_folders():
    base = folder()
    return [ROOT / "games"] + ([base / "games"] if base and (base / "games").is_dir() else [])


def screen_defaults():
    """What a new CTF's screen starts with: {teamLabel, team, partner, links}."""
    return config().get("screen") or {}


def page_info():
    """What the page needs to know about the org."""
    cfg = config()
    return {
        "name": name(),
        "logo": url(cfg.get("logo")),
        "logoLight": url(cfg.get("logoLight")),
        "mark": url(cfg.get("mark")),
        "theme": str(cfg.get("theme") or ""),
        "themes": themes(),
        "staffDomains": staff_domains(),
        "teamLabel": str(screen_defaults().get("teamLabel") or ""),
    }


KEYS = {"name", "logo", "logoLight", "mark", "staffDomains", "theme", "themes", "game", "screen"}
THEME_ID = re.compile(r"[a-z][a-z0-9-]*")


def check(path=None):
    """What's wrong with an org folder (or, with none, this repo's games): [(level, where, message)], level ERROR or WARN."""
    import games  # games reads the org folder when it's imported, so not at the top

    problems = []
    say = lambda level, where, msg: problems.append((level, where, msg))
    builtin_games = {p.stem for p in (ROOT / "games").glob("*.json")}
    org_games = set()
    folders = [ROOT / "games"]
    cfg = {}
    if path is not None:
        base = Path(path).expanduser().resolve()
        if not (base / "org.json").is_file():
            return [("ERROR", str(base), "there is no org.json here")]
        try:
            cfg = json.loads((base / "org.json").read_text())
        except ValueError as e:
            return [("ERROR", "org.json", f"isn't valid JSON: {e}")]
        if not isinstance(cfg, dict):
            return [("ERROR", "org.json", "should be a JSON object")]
        folders.append(base / "games")
        org_games = {p.stem for p in (base / "games").glob("*.json")}

        def local(where, rel, *, urls=False):
            if not rel or (urls and re.match(r"(https?:|data:)", str(rel))):
                return
            target = (base / str(rel)).resolve()
            if base not in target.parents:
                say("ERROR", where, f"{rel} is outside the org folder")
            elif not target.is_file():
                say("ERROR", where, f"{rel} doesn't exist")

        for key in sorted(set(cfg) - KEYS):
            say("WARN", "org.json", f"unknown key {key!r}; the known ones are {', '.join(sorted(KEYS))}")
        for key in ("logo", "logoLight", "mark"):
            local(key, cfg.get(key))
        domains = cfg.get("staffDomains", [])
        if not isinstance(domains, list) or not all(isinstance(d, str) and d and "@" not in d for d in domains):
            say("ERROR", "staffDomains", 'should be a list of domains, like ["example.com"]')

        known = set(re.findall(r"(--[\w-]+)\s*:", (ROOT / "ctf-leaderboard.html").read_text()))
        ids = []
        for i, t in enumerate(cfg.get("themes") or []):
            where = f"themes[{i}]"
            tid = str(t.get("id") or "")
            if not THEME_ID.fullmatch(tid):
                say("ERROR", where, f"id {tid!r} should be lowercase letters, digits and hyphens")
                continue
            if tid in BUILTIN_THEMES:
                say("ERROR", where, f"id {tid!r} is a built-in theme")
                continue
            ids.append(tid)
            local(where, t.get("css"))
            css_path = (base / str(t.get("css") or "")).resolve()
            if not css_path.is_file():
                continue
            css = css_path.read_text()
            for mode in ("dark", "light"):
                if f':root[data-theme="{tid}-{mode}"]' not in css:
                    say("ERROR", t["css"], f':root[data-theme="{tid}-{mode}"] is missing')
            for token in sorted(set(re.findall(r"(--[\w-]+)\s*:", css)) - known):
                say("WARN", t["css"], f"{token} isn't a token the page uses")
            for font in re.findall(r"url\(([^)]+)\)", css):
                local(t["css"], (Path(str(t["css"])).parent / font.strip("'\" ")).as_posix())
        theme = cfg.get("theme")
        families = (*BUILTIN_THEMES, *ids)
        if theme and theme not in [f"{f}-{m}" for f in families for m in ("dark", "light")]:
            say("ERROR", "theme", f"{theme!r} isn't one of {', '.join(f'{f}-dark/-light' for f in families)}")

        game = cfg.get("game")
        if game and game not in builtin_games | org_games:
            say("ERROR", "game", f"{game!r} isn't a game here or in the org's games/: {', '.join(sorted(builtin_games | org_games))}")

        screen = cfg.get("screen") or {}
        if not isinstance(screen, dict):
            say("ERROR", "screen", "should be an object")
            screen = {}
        for i, member in enumerate(screen.get("team") or []):
            if not isinstance(member, dict) or not member.get("name"):
                say("ERROR", f"screen.team[{i}]", "needs a name")
                continue
            local(f"screen.team[{i}]", member.get("image"), urls=True)
        local("screen.partner", screen.get("partner"), urls=True)
        for key in sorted(set(screen.get("links") or {}) - {"join", "survey"}):
            say("WARN", "screen.links", f"unknown link {key!r}; the board shows join and survey")

    for folder_ in folders:
        for game_file in sorted(folder_.glob("*.json")):
            where = str(game_file.relative_to(folder_.parent))
            try:
                data = json.loads(game_file.read_text())
                games.profile(data)
            except (ValueError, KeyError, TypeError) as e:
                say("ERROR", where, str(e) or type(e).__name__)
                continue
            if not data.get("title"):
                say("WARN", where, "has no title, so new CTFs of it start untitled")
            stages = [s for lab in data["labs"] for s in lab["stages"]]
            if len(set(s.lower() for s in stages)) < len(stages) and len(data["labs"]) > 1:
                say("WARN", where, "two labs share a stage name, so the board can't always tell which lab a sandbox is in")
            for k in data.get("bonus_names") or {}:
                if not re.fullmatch(r"[A-Z]", k):
                    say("ERROR", where, f"bonus name key {k!r} should be one capital letter, as the log prints it")
    return problems


def main():
    ap = argparse.ArgumentParser(description="Check an org folder: org.json, the files it names, its themes and games.")
    sub = ap.add_subparsers(dest="command", required=True)
    ck = sub.add_parser("check", help="check an org folder, or with none, this repo's games")
    ck.add_argument("folder", nargs="?", help="the org folder (default $EVENT_CONTROL_ORG, if set)")
    ck.add_argument("--json", action="store_true", help="print the problems as JSON")
    args = ap.parse_args()
    target = args.folder or folder()
    problems = check(target)
    if args.json:
        print(json.dumps([{"level": lv, "where": w, "message": m} for lv, w, m in problems], indent=2))
    else:
        for lv, w, m in problems:
            print(f"{lv:5}  {w}: {m}")
        errors = sum(1 for p in problems if p[0] == "ERROR")
        print(f"{target or 'games/'}: " + (f"{errors} errors, {len(problems) - errors} warnings" if problems else "OK"))
    return 1 if any(p[0] == "ERROR" for p in problems) else 0


if __name__ == "__main__":
    sys.exit(main())
