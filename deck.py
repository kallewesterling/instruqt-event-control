"""The hint and solution cards a CTF sells: each has a code, which purchases record, and a name, which people say.

A CTF's config holds its deck as {"A9": "The quiet one", ...}. With no deck, any of the standard codes can be
bought, with no names. A deck is read from the workshop's hints folder: the card table in hints/README.md, with
each card's front matter in hints/cards/ filling in any the table leaves out. Retired cards are left out.
"""
import re
from pathlib import Path

DEFAULT_CODES = [*(f"A{i}" for i in range(2, 10)), *(f"B{i}" for i in range(1, 5)), *(f"E{i}" for i in range(1, 6))]
CODE = re.compile(r"[A-Z]\d{1,2}")


def codes(cards):
    """The codes that can be bought: the deck's, or the standard ones."""
    return list(cards) if cards else list(DEFAULT_CODES)


def label(code, cards):
    """"A9 The quiet one", or just the code when it has no name."""
    name = (cards or {}).get(code)
    return f"{code} {name}" if name else code


def normalize(cards):
    """A deck from the config: a dict, or text with one card per line ("A9 The quiet one", "A9: The quiet one")."""
    if not cards:
        return {}
    if isinstance(cards, str):
        out = {}
        for line in cards.splitlines():
            m = re.match(r"\s*([A-Za-z]\d{1,2})\b[\s:|,.-]*(.*?)\s*$", line)
            if m:
                out[m.group(1).upper()] = m.group(2)
            elif line.strip():
                raise ValueError(f"A card line starts with its code, like \"A9 The quiet one\": {line.strip()!r}")
        return out
    if isinstance(cards, dict):
        out = {}
        for code, name in cards.items():
            code = str(code).strip().upper()
            if not CODE.fullmatch(code):
                raise ValueError(f"{code!r} isn't a card code, like A9")
            out[code] = str(name or "").strip()
        return out
    raise ValueError("Cards are a list of codes and names")


def _front_matter(text):
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    fields = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep:
            fields[k.strip().lower()] = v.strip().strip('"\'')
    return fields


def read(path):
    """The deck in a hints folder, its README.md, or its cards/ folder."""
    path = Path(path).expanduser()
    folder = path.parent if path.is_file() else path
    readme = path if path.is_file() else folder / "README.md"
    cards_dir = folder / "cards" if (folder / "cards").is_dir() else folder
    out, retired = {}, set()
    if readme.is_file():
        for line in readme.read_text(encoding="utf-8").splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 2:
                continue
            code = cells[0].strip("~ ").upper()
            if not CODE.fullmatch(code):
                continue
            if cells[0].startswith("~~"):
                retired.add(code)
            else:
                out[code] = cells[1].strip("~ ")
    for f in sorted(cards_dir.glob("*.md")):
        fields = _front_matter(f.read_text(encoding="utf-8"))
        m = re.match(r"([A-Za-z]\d{1,2})\s*(?:\((.*)\))?$", fields.get("card", ""))
        if not m:
            continue
        code = m.group(1).upper()
        if "retired" in fields.get("status", "").lower():
            retired.add(code)
        elif code not in retired:
            out.setdefault(code, fields.get("name") or m.group(2) or "")
    for code in retired:
        out.pop(code, None)
    if not out:
        raise ValueError(f"No cards found in {path}. Point at the hints folder, its README.md, or its cards folder")
    return dict(sorted(out.items(), key=lambda kv: (kv[0][0], int(kv[0][1:]))))
