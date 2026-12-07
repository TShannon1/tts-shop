#!/usr/bin/env python3
"""Open or update a GitHub issue listing deals held back for review. GitHub emails the repo owner when the
issue is created or a new comment is added, which happens only when the list of held products changes."""
import json, os, subprocess, sys, re

HELD = os.environ.get("HELD_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".cache", "held-deals.json"))
REPO = os.environ.get("GITHUB_REPOSITORY", "TShannon1/tts-shop")
TITLE = "Deals held for review"
DRY = "--dry-run" in sys.argv


def gh(*args, inp=None):
    return subprocess.run(["gh", *args], input=inp, capture_output=True, text=True)


def main():
    try:
        held = json.load(open(HELD))
    except Exception as e:
        print(f"No held list ({e}); nothing to report")
        return
    ids = sorted(h["id"] for h in held)
    lines = [f"@TShannon1 these deals look too good to be true, so they are **hidden from the shop** until you check them. {len(held)} held.", "",
             "To show one, add its part number to `deals-approved.json` (or just tell Claude which ones are fine).", "",
             "| Part number | Product | Price | Supplier | Why held |", "|---|---|---|---|---|"]
    for h in sorted(held, key=lambda x: x["name"]):
        lines.append(f"| `{h['id']}` | {h['name'][:90].replace('|', '/')} | ${h['price']} | {h['supplier']} | {h['reason']} |")
    body = "\n".join(lines) + "\n\n<!-- ids: " + ",".join(ids) + " -->"
    if DRY:
        print(body); return
    r = gh("api", f"repos/{REPO}/issues?state=open&labels=&per_page=50", "--jq", f'[.[] | select(.title=="{TITLE}")][0] | [.number, .body] | @json')
    existing = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() not in ("", "null") else None
    if not held:
        if existing:
            gh("api", f"repos/{REPO}/issues/{existing[0]}", "-X", "PATCH", "-f", "state=closed")
            print("Closed the held-deals issue (nothing is held now)")
        return
    if not existing:
        r = gh("api", f"repos/{REPO}/issues", "-f", f"title={TITLE}", "-f", f"body={body}")
        print("Opened issue" if r.returncode == 0 else f"Could not open issue: {r.stderr[:200]}")
        return
    num, old = existing
    old_ids = (re.search(r"<!-- ids: (.*?) -->", old or "") or [None, ""])[1]
    gh("api", f"repos/{REPO}/issues/{num}", "-X", "PATCH", "-f", f"body={body}")
    if old_ids != ",".join(ids):
        new = sorted(set(ids) - set(old_ids.split(",")))
        gh("api", f"repos/{REPO}/issues/{num}/comments", "-f", f"body=@TShannon1 the held list changed. Newly held: {', '.join(new) or 'none'}. See the issue description for the full list.")
        print("Updated issue and added a comment (this sends the email)")
    else:
        print("Held list unchanged; no new email")


main()
