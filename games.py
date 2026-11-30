"""What a CTF's game looks like: its labs and their stages, which stage is the bonus, and the bonus challenges.

Games are JSON files named for their preset, in this repo's games/ and in the org folder's games/ (see org.py); an
org's game replaces a built-in one of the same name. A CTF's config names a preset (`"game": "riptide"`) or holds a
profile of its own in the same shape. Stages are numbered across labs, Lab A's first, so a two-lab game with four
and six stages has stages 0 to 9; the log's per-lab numbers are turned into these by working out which lab each
sandbox is playing.
"""
import json
import re
from pathlib import Path

import org


def _presets():
    out = {}
    for folder in org.games_folders():
        for path in sorted(folder.glob("*.json")):
            try:
                out[path.stem] = json.loads(path.read_text())
            except ValueError as e:
                raise SystemExit(f"{path} isn't valid JSON: {e}") from None
    return out


PRESETS = _presets()
DEFAULT = next((g for g in (org.config().get("game"), "riptide") if g in PRESETS), next(iter(PRESETS), None))
BONUS_COLOR = "#e0c400"
PALETTE = ["#38bdf8", "#818cf8", "#f472b6", "#fb923c", "#16a35a", "#0e7490", "#a78bfa", "#db2777", "#b45309"]


def profile(game):
    """A preset name, a path to a JSON profile, or a profile itself, checked and filled out."""
    if not game:
        game = DEFAULT
    if isinstance(game, str):
        if game in PRESETS:
            game = PRESETS[game]
        elif Path(game).exists():
            game = json.loads(Path(game).read_text())
        else:
            raise ValueError(f"No game called {game}. Known: {', '.join(PRESETS)}, or a path to a JSON profile")
    labs = [{"name": str(lab.get("name") or ""), "track": str(lab.get("track") or ""),
             "stages": [str(s) for s in lab["stages"]]} for lab in game.get("labs") or []]
    if not labs or not all(lab["stages"] for lab in labs):
        raise ValueError("A game needs at least one lab, and every lab at least one stage")
    bonus = game.get("bonus") or {"lab": len(labs) - 1, "stage": len(labs[-1]["stages"]) - 1}
    lab, stage = int(bonus["lab"]), int(bonus["stage"])
    if not (0 <= lab < len(labs) and 0 <= stage < len(labs[lab]["stages"])):
        raise ValueError("The bonus stage isn't one of the game's stages")
    names = {k: str(v) for k, v in (game.get("bonus_names") or {}).items()}
    return {"labs": labs, "bonus": {"lab": lab, "stage": stage}, "bonus_names": names}


def new_ctf(game):
    """What choosing a game fills in for a new CTF: its title and its tracks."""
    title = PRESETS[game].get("title") if isinstance(game, str) and game in PRESETS else None
    tracks = " ".join(Game(game).tracks)
    return {k: v for k, v in {"title": title, "track": tracks}.items() if v}


def preset_of(game):
    """The preset name a profile matches, if any, so a CTF's settings can say "riptide"."""
    p = profile(game)
    return next((name for name in PRESETS if profile(name) == p), None)


class Game:
    """A profile, with stages numbered across labs."""

    def __init__(self, game=None):
        self.profile = profile(game)
        self.labs = self.profile["labs"]
        self.offsets, self.stages, self.lab_of = [], [], []
        for i, lab in enumerate(self.labs):
            self.offsets.append(len(self.stages))
            self.stages += lab["stages"]
            self.lab_of += [i] * len(lab["stages"])
        b = self.profile["bonus"]
        self.bonus_stage = self.offsets[b["lab"]] + b["stage"]
        self.bonus = self.profile["bonus_names"]
        self.flag_stages = [s for s in range(len(self.stages)) if s != self.bonus_stage]
        self.flags = len(self.flag_stages)
        name = self.stages[self.bonus_stage]
        self.bonus_label = re.sub(r"^The ", "the ", name) if name.startswith("The ") else f"the {name}"
        others = iter(PALETTE)
        self.colors = [BONUS_COLOR if s == self.bonus_stage else next(others, "#888888") for s in range(len(self.stages))]

    @property
    def tracks(self):
        return [lab["track"] for lab in self.labs if lab["track"]]

    def lab_for(self, number, name="", current=None):
        """Which lab prints "Setting up Stage <number>: <name>": the one with that stage name, else the only fit."""
        if len(self.labs) == 1:
            return 0
        key = name.strip().lower()
        named = [i for i, lab in enumerate(self.labs) if number < len(lab["stages"]) and lab["stages"][number].lower() == key]
        if len(named) == 1:
            return named[0]
        fits = [i for i, lab in enumerate(self.labs) if number < len(lab["stages"])]
        if current in fits:
            return current
        return fits[0] if len(fits) == 1 else None

    def stage(self, lab, number):
        """The stage number across labs, or None if the lab doesn't have that many."""
        lab = lab or 0
        return self.offsets[lab] + number if number < len(self.labs[lab]["stages"]) else None

    def label(self, s):
        """"Stage 2: Clear the Room", or "Lab B stage 1: The Swap" when there are several labs, or the bonus's name."""
        if s is None:
            return "an unknown stage"
        if s == self.bonus_stage:
            return self.bonus_label
        lab = self.lab_of[s]
        number = s - self.offsets[lab]
        prefix = f"{self.labs[lab]['name'].split(':')[0]} stage" if len(self.labs) > 1 else "Stage"
        return f"{prefix} {number}: {self.stages[s]}"
