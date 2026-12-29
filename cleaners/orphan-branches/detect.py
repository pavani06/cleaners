"""Print each branch whose only merged pull request went into the default branch and took the branch's last commit.

Reads the GitHub snapshot in .cleaners-input/ and nothing else, and never deletes a branch. Exit 0 when the check ran;
any other exit means it could not check.
"""
import json
import sys


def visible(name):
    """The name with each character that would break the line as its escape: git accepts U+0085, U+2028 and U+2029."""
    return "".join(ascii(char)[1:-1] if char.splitlines() != [char] else char for char in name)


try:
    with open(".cleaners-input/github.json", encoding="utf-8") as file:
        snapshot = json.load(file)
except FileNotFoundError:
    sys.exit("no GitHub snapshot at .cleaners-input/github.json")
if snapshot.get("schema") != "cleaners.github/1":
    sys.exit("the GitHub snapshot's schema is not cleaners.github/1")
for section in ("branches", "pulls"):
    if section not in snapshot:
        sys.exit(f"the GitHub snapshot has no section `{section}`: it was not collected")

default = snapshot["default_branch"]
bases = {pull["base_ref"] for pull in snapshot["pulls"]}  # an open pull request still builds on these
for branch in snapshot["branches"]:
    if branch["name"] == default or branch["protected"] or branch["name"] in bases:
        continue
    if any(pull["state"] == "open" for pull in branch["pulls"]):
        continue
    merged = [pull for pull in branch["pulls"] if pull["state"] == "merged"]
    # A branch that several merged pull requests came from is one somebody keeps on purpose.
    if len(merged) == 1 and merged[0]["head_sha"] == branch["sha"] and merged[0]["base_ref"] == default:
        name, target = visible(branch["name"]), visible(default)
        print(f"branch {name}: landed in {target} by pr#{merged[0]['number']}, no commit since")
