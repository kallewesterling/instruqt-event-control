#!/usr/bin/env python3
"""Instruqt's GraphQL API, for what the CLI can't tell us: the names people typed into an invite's form.

The API key is read from $INSTRUQT_API_KEY, or from the macOS Keychain item "instruqt-api-key":

    security add-generic-password -a "$USER" -s instruqt-api-key -w     # paste the key twice

    python3 instruqt_api.py probe             # what the API offers for invites and reports (names only, no data)
    python3 instruqt_api.py try <file.graphql> [variables JSON]   # run one query, print the reply
    python3 instruqt_api.py fields User Play UserDetails           # the fields of some types
    python3 instruqt_api.py names <invite id> [team slug]          # who is on an invite, with their form names
                                                                   # (team slug defaults to $INSTRUQT_TEAM)

serve.py uses invite_names() to put names on players who didn't sign in to Instruqt: `instruqt active-users`
only shows them as "<anonymous>", but the API has what they typed into the invite's form.

Only the standard library is used.
"""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

URL = "https://play.instruqt.com/graphql"
KEYCHAIN_ITEM = "instruqt-api-key"


def api_key():
    key = os.environ.get("INSTRUQT_API_KEY", "").strip()
    if key:
        return key
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
                             capture_output=True, text=True, timeout=10)
        key = out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        key = ""
    if not key:
        raise SystemExit(f"No Instruqt API key: set INSTRUQT_API_KEY, or add it to the Keychain as {KEYCHAIN_ITEM!r}")
    return key


def query(text, variables=None, key=None):
    """Run a GraphQL query. Returns (data, errors)."""
    body = json.dumps({"query": text, "variables": variables or {}}).encode()
    req = urllib.request.Request(URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key or api_key()}",
        "User-Agent": "ctf-leaderboard"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            reply = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            reply = json.loads(e.read())
        except ValueError:
            return None, [{"message": f"HTTP {e.code}"}]
    return reply.get("data"), reply.get("errors") or []


INTROSPECT = """
{ __schema { queryType { name }
    types { name kind
      fields { name args { name type { name kind ofType { name kind ofType { name kind } } } }
               type { name kind ofType { name kind ofType { name kind ofType { name } } } } } } } }
"""

WORDS = ("invite", "claim", "report", "play", "registration", "form", "participant")


def type_name(t):
    while t and not t.get("name"):
        t = t.get("ofType")
    return t.get("name") if t else "?"


def probe():
    data, errors = query(INTROSPECT)
    if errors or not data:
        print("Introspection didn't work:", "; ".join(e.get("message", "") for e in errors))
        return
    types = {t["name"]: t for t in data["__schema"]["types"] if t.get("fields")}
    root = types.get(data["__schema"]["queryType"]["name"], {})
    print("== Queries that look relevant")
    for f in root.get("fields") or []:
        if any(w in f["name"].lower() for w in WORDS):
            args = ", ".join(f"{a['name']}: {type_name(a['type'])}" for a in f["args"])
            print(f"  {f['name']}({args}) -> {type_name(f['type'])}")
    print("\n== Types with fields that look like form answers or people")
    for name, t in sorted(types.items()):
        if name.startswith("__"):
            continue
        hits = [f["name"] for f in t["fields"] if any(w in f["name"].lower() for w in
                ("form", "first", "last", "email", "participant", "company", "registration", "claim"))]
        if hits and any(w in name.lower() for w in WORDS + ("user", "profile")):
            print(f"  {name}: {', '.join(hits)}")
    print("\n== Fields of the invite and report types")
    for name, t in sorted(types.items()):
        if any(w in name.lower() for w in ("invite", "playreport", "claim")) and not name.startswith("__"):
            print(f"  {name}: " + ", ".join(f"{f['name']}: {type_name(f['type'])}" for f in t["fields"]))


def fields(names):
    data, errors = query(INTROSPECT)
    if errors or not data:
        print("Introspection didn't work:", "; ".join(e.get("message", "") for e in errors))
        return
    types = {t["name"]: t for t in data["__schema"]["types"] if t.get("fields")}
    for name in names:
        t = types.get(name)
        if not t:
            print(f"{name}: (no such type)")
            continue
        print(f"{name}:")
        for f in t["fields"]:
            args = ", ".join(f"{a['name']}: {type_name(a['type'])}" for a in f["args"])
            print(f"  {f['name']}{f'({args})' if args else ''}: {type_name(f['type'])}")


def find_key():
    """The API key, or None when there isn't one (serve.py then makes do with the CLI)."""
    try:
        return api_key()
    except SystemExit:
        return None


INVITE_NAMES = """
query ($id: String!, $team: String) {
  trackInvite(inviteID: $id) {
    plays {
      participant { id }
      user {
        is_anonymous
        profile { display_name email }
        details(teamSlug: $team) { firstName lastName email }
      }
    }
  }
}
"""


def invite_names(invite, team=None, key=None):
    """{participant id: {"name", "email"}} for everyone who has played an invite.

    The name is what they typed into the invite's form when there is one, else their Instruqt display name.
    Raises RuntimeError with the API's message when the query fails.
    """
    data, errors = query(INVITE_NAMES, {"id": invite, "team": team}, key=key)
    if errors:
        raise RuntimeError("; ".join(e.get("message", "?") for e in errors))
    out = {}
    for play in ((data or {}).get("trackInvite") or {}).get("plays") or []:
        pid = ((play or {}).get("participant") or {}).get("id")
        user = (play or {}).get("user") or {}
        if not pid:
            continue
        details = user.get("details") or {}
        profile = user.get("profile") or {}
        name = " ".join(p for p in (details.get("firstName"), details.get("lastName")) if p and p.strip()).strip()
        if not name and not user.get("is_anonymous"):
            name = (profile.get("display_name") or "").strip()
        email = (details.get("email") or profile.get("email") or "").strip().lower()
        if name or email:
            out[pid] = {"name": name, "email": email}
    return out


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("probe", "try", "fields", "names"):
        raise SystemExit(__doc__)
    if sys.argv[1] == "names":
        if len(sys.argv) < 3:
            raise SystemExit("Usage: instruqt_api.py names <invite id> [team slug]")
        team = sys.argv[3] if len(sys.argv) > 3 else os.getenv("INSTRUQT_TEAM", "")
        if not team:
            raise SystemExit("Give the team slug, or set $INSTRUQT_TEAM")
        try:
            names = invite_names(sys.argv[2], team)
        except RuntimeError as e:
            raise SystemExit(f"The API said: {e}")
        for pid, n in names.items():
            print(f"{pid}  {n['name'] or '?'}  {n['email']}")
        print(f"{len(names)} participants with a name or email")
        return
    if sys.argv[1] == "probe":
        probe()
    elif sys.argv[1] == "fields":
        fields(sys.argv[2:])
    else:
        text = open(sys.argv[2]).read()
        variables = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        data, errors = query(text, variables)
        print(json.dumps({"data": data, "errors": errors}, indent=2))


if __name__ == "__main__":
    main()
