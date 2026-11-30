"""The organization running the events: its name, logo, themes, games and what a new CTF's screen shows.

All of it lives in an org folder, outside this repo if you like, named by $EVENT_CONTROL_ORG (or serve.py's --org):

    my-org/
      org.json        name, logo, mark, staff email domains, default theme and game, screen defaults
      assets/         logos, team photos, fonts; served at /org/assets/...
      themes/*.css    extra themes, each listed in org.json
      games/*.json    extra games, alongside the ones in this repo's games/

Without one, the board is unbranded. examples/lanternfish-labs is a complete example.
Only the standard library is used.
"""
import json
import os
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
