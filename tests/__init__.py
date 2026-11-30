"""Tests: python3 -m unittest (standard library only, no network, nothing written outside a temp folder)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_ORG = ROOT / "examples" / "lanternfish-labs"
DEMO_RUN = ROOT / "examples" / "riptide-replay"


def run(*args, db=None, org=None, check=True):
    """Run one of the repo's scripts with its own database (and org folder), the way a person would."""
    env = {k: v for k, v in os.environ.items() if k not in ("CTF_DB", "EVENT_CONTROL_ORG")}
    env["CTF_DB"] = str(db or Path(tempfile.mkdtemp()) / "ctf.db")
    if org:
        env["EVENT_CONTROL_ORG"] = str(org)
    out = subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    if check and out.returncode:
        raise AssertionError(f"{' '.join(map(str, args))} exited {out.returncode}:\n{out.stdout}\n{out.stderr}")
    return out
