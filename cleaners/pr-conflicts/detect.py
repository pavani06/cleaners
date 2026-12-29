"""Print each open pull request, out of draft, that GitHub reports in conflict with its base branch.

Reads the GitHub snapshot in the working folder. Any exit but 0 means it could not check, and prints no finding.
"""
import json
import sys

SNAPSHOT = ".cleaners-input/github.json"

try:
    with open(SNAPSHOT, encoding="utf-8") as file:
        snapshot = json.load(file)
except (OSError, ValueError) as error:
    sys.exit(f"no readable GitHub snapshot at {SNAPSHOT}: {error}")
if snapshot.get("schema") != "cleaners.github/1":
    sys.exit(f"{SNAPSHOT} is not in the format cleaners.github/1")
if "pulls" not in snapshot:
    sys.exit(f"{SNAPSHOT} has no pulls section: the pull requests were not collected")

found = []
for pull in snapshot["pulls"]:
    state = pull.get("mergeable")
    if pull["draft"] or state == "mergeable":
        continue  # a draft does not ask to merge yet, whatever its state
    if state != "conflicting":  # silence here would be a wrong "clean"
        sys.exit(f"cannot tell if pr#{pull['number']} conflicts: its merge state is {state!r}")
    # Git accepts line separators such as U+2028 in a branch name: shown as text, they keep the finding on one line.
    base = "".join(c if c.splitlines() == [c] else ascii(c)[1:-1] for c in pull["base_ref"])
    found.append(f"pr#{pull['number']}: conflicts with {base}")
for line in found:
    print(line)
