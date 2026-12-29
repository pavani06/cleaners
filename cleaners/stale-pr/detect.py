"""Print each open pull request with no update for READY_DAYS whole days or more, or DRAFT_DAYS when it is a draft.

Reads the GitHub snapshot in the working folder. Its collected_at is the only clock, so the same snapshot prints the
same lines on any day. Exit 0 when the check ran; any other exit means it could not check.
"""
import json
import sys
from datetime import datetime

# The owner chose both windows.
READY_DAYS = 7
DRAFT_DAYS = 30

SNAPSHOT = ".cleaners-input/github.json"

try:
    with open(SNAPSHOT, encoding="utf-8") as file:
        snapshot = json.load(file)
except (OSError, ValueError):
    sys.exit(f"no readable GitHub snapshot at {SNAPSHOT}")
if snapshot.get("schema") != "cleaners.github/1":
    sys.exit(f"{SNAPSHOT}: the schema is not cleaners.github/1")
if "pulls" not in snapshot:
    sys.exit(f"{SNAPSHOT}: the pull requests were not collected")

collected = datetime.fromisoformat(snapshot["collected_at"])
for pull in snapshot["pulls"]:
    updated = datetime.fromisoformat(pull["updated_at"])
    window, mark = (DRAFT_DAYS, " (draft)") if pull["draft"] else (READY_DAYS, "")
    if (collected - updated).days >= window:
        # The date, not the days since: the line stays the same until somebody touches the pull request.
        print(f"pr#{pull['number']}: no update since {updated.date()}{mark}")
