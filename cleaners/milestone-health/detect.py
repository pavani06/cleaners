"""Print each open milestone that is past its due date with open issues, or done and not closed.

Reads only the GitHub snapshot in its working folder; `collected_at` is its clock. Exit 0 when the check ran; any other
exit means it could not check.
"""
import json
import sys
from datetime import date, datetime, time, timedelta, timezone

try:
    with open(".cleaners-input/github.json", encoding="utf-8") as handle:
        snapshot = json.load(handle)
except FileNotFoundError:
    sys.exit("no GitHub snapshot at .cleaners-input/github.json")
if snapshot.get("schema") != "cleaners.github/1":
    sys.exit("the snapshot's schema is not cleaners.github/1")
for section in ("milestones", "pulls"):
    if section not in snapshot:
        sys.exit(f"the snapshot has no {section} section")

collected = datetime.fromisoformat(snapshot["collected_at"])
with_pulls = {pull["milestone"] for pull in snapshot["pulls"]}  # open pull requests only, drafts included

for milestone in snapshot["milestones"]:
    if milestone["state"] != "open":
        continue
    number = milestone["number"]
    if milestone["open_issues"]:
        if milestone["due_on"]:
            due = date.fromisoformat(milestone["due_on"][:10])
            # A day ends last at UTC-12, which is 12:00 UTC of the next day.
            if collected >= datetime.combine(due + timedelta(days=1), time(12), timezone.utc):
                print(f"milestone#{number}: past its due date {due} with open issues")
    elif milestone["closed_issues"] and number not in with_pulls:
        print(f"milestone#{number}: every issue closed, milestone still open")
