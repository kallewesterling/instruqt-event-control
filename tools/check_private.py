#!/usr/bin/env python3
"""Fail if anything about to be committed looks like event data, a font or a photo.

    python3 tools/check_private.py                          # every file git tracks or has staged
    PRIVATE_TERMS=~/my-terms.txt python3 tools/check_private.py   # also refuse these words (one per line)

It reads what is in git's index, so it checks exactly what a commit would hold. It runs in CI and, with
`git config core.hooksPath .githooks`, before every commit. Exits 1 if it found anything.

Event data stays out of this repo: ctf.db, names, reports and runs on the laptop (see .gitignore), and logos,
photos and fonts in an org folder of your own. Demo data uses invented people at .example domains.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Paths that only ever hold real event data.
DATA = re.compile(r"(^|/)(ctf\.db.*|.*\.sqlite3?|.*\.db|names\.csv|merges\.json|missing-lines\.txt|probe-[^/]*)$"
                  r"|^(reports|runs)/|^purchases\.csv$")
# Licensed fonts and photos of people belong in an org folder; the repo's own images are SVG.
BINARY = re.compile(r"\.(woff2?|ttf|otf|eot|png|jpe?g|gif|webp|heic|bmp|tiff?|pdf|zip)$", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
ALLOWED_EMAILS = {"someone@instruqt.com"}  # the tests' example of an Instruqt staff account
EXAMPLE_DOMAIN = re.compile(r"(^|\.)(example|invalid|test|localhost)$|(^|\.)example\.(com|org|net)$", re.I)
# A raw `instruqt track logs` line: real participant IDs. The demo's are generated.
LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ [a-z0-9]{12} [A-Z]+: ", re.M)
LOG_OK = ("examples/", "tests/")


def tracked():
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached"], capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def staged(path):
    """The file as git's index holds it, which is what a commit would hold."""
    return subprocess.run(["git", "-C", str(ROOT), "show", f":{path}"], capture_output=True).stdout


def terms():
    path = os.getenv("PRIVATE_TERMS")
    if not path:
        return []
    words = [w.strip() for w in Path(path).expanduser().read_text().splitlines()]
    return [w for w in words if w and not w.startswith("#")]


def main():
    problems = []
    private = [(w, re.compile(re.escape(w), re.I)) for w in terms()]
    for path in tracked():
        if DATA.search(path):
            problems.append((path, "is event data; it stays on the laptop (see .gitignore)"))
            continue
        if BINARY.search(path):
            problems.append((path, "is a font, photo or archive; keep those in your org folder, outside the repo"))
            continue
        data = staged(path)
        if b"\0" in data[:8000]:
            problems.append((path, "is a binary file; the repo only holds text"))
            continue
        text = data.decode("utf-8", "replace")
        for m in EMAIL.finditer(text):
            email, domain = m.group(), m.group().rpartition("@")[2]
            if email.lower() not in ALLOWED_EMAILS and not EXAMPLE_DOMAIN.search(domain):
                problems.append((path, f"has a real-looking email address, {email}; use an .example domain"))
        if not path.startswith(LOG_OK) and LOG_LINE.search(text):
            problems.append((path, "has Instruqt log lines, which carry participant IDs; demo logs go in examples/"))
        for word, pattern in private:
            if pattern.search(text) or pattern.search(path):
                problems.append((path, f"mentions {word!r}, from $PRIVATE_TERMS"))
    for path, why in problems:
        print(f"{path}: {why}")
    if problems:
        print(f"\n{len(problems)} problem(s). Nothing private belongs in this repo: see AGENTS.md.", file=sys.stderr)
        return 1
    print(f"OK: {len(tracked())} files checked" + (f", with {len(private)} private terms" if private else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
