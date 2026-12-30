"""Turn one change into one pull request that only the owner merges, and read what became of the earlier ones.

look reads the whole history before a fixer starts. send writes the content, the branch and the pull request, each at most
once, and then reads that pull request back. Neither raises an Exception: each gives a receipt, a dict with `disposition`,
`transmission`, `reason`, `number` and `url`. request(method, path, payload=None) is cleaner.github with the credential of the
pair. transmission speaks of the branch and the pull request: content that no branch names shows nowhere.

Any doubt from the branch's request on is uncertain, which holds the slot until a person releases it. Nothing here turns it
into created later: the next run reads the history again.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import datetime

import cleaner

TIME = "%Y-%m-%dT%H:%M:%SZ"  # how GitHub writes one
HISTORY = "the history of pull requests could not be read whole, so nothing was sent"
OPEN = "a proposal of this cleaner is open"
REFUSED = "the owner closed the proposal of every finding"


def receipt(disposition, transmission, reason, number=None, repository=None):
    url = f"https://{repository}/pull/{number}" if number else None
    return {"disposition": disposition, "transmission": transmission, "reason": reason, "number": number, "url": url}


def because(words, error):
    """words, and what GitHub answered. No other error is quoted, because its text may hold a path. cleaner.github ends its
    own words with what they mean for an issue, which is left out."""
    return f"{words} ({re.split('[.;] ', str(error))[0]})" if isinstance(error, cleaner.Undelivered) else words


def key(name, repository, line):
    """What a finding is called in a branch. GitHub ignores the letter case of a repository, so the key does too."""
    return hashlib.sha256(json.dumps([name, repository.lower(), line]).encode()).hexdigest()[:32]


# What GitHub's answers say


def api(repository):
    """Raises for a repository that is not one of github.com."""
    return "/repos/" + re.fullmatch(rf"github\.com/({cleaner.SLUG})", repository)[1]


def placed(answer, repository, number=None):
    """Raises when an address of the answer names another repository, or another pull request than this number. An absent one
    says nothing."""
    for field, start, kind in (("url", f"https://api.github.com{api(repository)}", "pulls"),
                               ("html_url", f"https://{repository}", "pull")):
        rest = f"/{kind}/{number}" if number else "(/.*)?"
        if field in answer and not re.fullmatch(f"(?i:{re.escape(start)}){rest}", answer[field]):
            raise cleaner.Undelivered("an address in GitHub's answer names another place")


def numbered(answer, repository):
    number = answer["number"]
    if type(number) is not int or number < 1:
        raise cleaner.Undelivered("GitHub answered with a pull request that has no number")
    placed(answer, repository, number)
    return number


def here(end, repository):
    """Whether this end of a pull request is in the repository itself. A deleted fork is null; a name that no repository can
    have raises."""
    if end["repo"] is None:
        return False
    name = end["repo"]["full_name"]
    if not re.fullmatch(cleaner.SLUG, name):
        raise cleaner.Undelivered("GitHub returned a pull request of a repository without a readable name")
    return f"github.com/{name}".lower() == repository.lower()


def standing(entry):
    """open, closed or merged. Raises for any other state, and for a time that GitHub would not write."""
    state, at = entry["state"], entry["merged_at"]
    if (state not in ("open", "closed")
            or at is not None and (state == "open" or datetime.strptime(at, TIME).strftime(TIME) != at)):
        raise cleaner.Undelivered("GitHub returned a pull request in no readable state")
    return state if at is None else "merged"


# The history


def history(repository, request):
    """{number: (branch or None when it is a fork's, how it stands)} of every pull request. Raises on any doubt.

    Oldest first, so one that opens meanwhile comes last and moves no other. A page that is not full must be the last, and one
    more request shows it. The newest is asked for alone before, and the pages must reach it.
    """
    asked = f"{api(repository)}/pulls?state=all&sort=created&direction="
    newest = request("GET", f"{asked}desc&per_page=1")
    if not isinstance(newest, list) or len(newest) > 1:
        raise cleaner.Undelivered("GitHub did not say which pull request is the newest")
    newest = {numbered(entry, repository) for entry in newest}
    pulls, page, last = {}, 1, False
    while True:
        entries = request("GET", f"{asked}asc&per_page=100&page={page}")
        if not isinstance(entries, list) or last and entries:
            raise cleaner.Undelivered("GitHub's list of pull requests is malformed or goes on after its end")
        if not entries:
            if not newest <= {*pulls} or pulls and not newest:
                raise cleaner.Undelivered("GitHub's list of pull requests does not reach the newest one")
            return pulls
        before = len(pulls)
        for entry in entries:
            number, branch = numbered(entry, repository), entry["head"]["ref"]
            if not isinstance(branch, str) or not branch or not here(entry["base"], repository):
                raise cleaner.Undelivered("GitHub returned an unreadable pull request")
            read = branch if here(entry["head"], repository) else None, standing(entry)
            if pulls.setdefault(number, read) != read:
                raise cleaner.Undelivered(f"pull request {number} is listed in two ways")
        if len(entries) >= 100 and len(pulls) == before:
            raise cleaner.Undelivered("GitHub's list of pull requests repeats")
        last, page = len(entries) < 100, page + 1


def look(name, repository, found, request):
    """(the receipt that ends the run or None, {finding: the branch of its proposal} in the order to try them)."""
    try:
        opened, refused, accepted = [], set(), Counter()
        pulls = history(repository, request)
        for number, (branch, state) in pulls.items():
            if match := re.fullmatch(rf"cleaners/{re.escape(name)}/([0-9a-f]{{32}})-[1-9][0-9]*", branch or ""):
                if state == "open":
                    opened.append(number)
                elif state == "closed":
                    refused.add(match[1])
                else:
                    accepted[match[1]] += 1
        if len(opened) > 1:
            raise cleaner.Undelivered("two proposals of this cleaner are open")
        if opened:
            return receipt("reused", "not_sent", OPEN, opened[0], repository), {}
        keys = {line: key(name, repository, line) for line in sorted(set(found))}
        left = {line: f"cleaners/{name}/{each}-{accepted[each] + 1}" for line, each in keys.items() if each not in refused}
        if {branch for branch, _ in pulls.values()} & {*left.values()}:
            raise cleaner.Undelivered("the next proposal of a finding has its pull request already")
        return (None, left) if left else (receipt("local_only", "not_sent", REFUSED), {})
    except Exception as error:
        words = HISTORY
        try:
            words = because(words, error)
        except Exception:  # the receipt matters more than its words
            pass
        return {"disposition": "failed", "transmission": "not_sent", "reason": words, "number": None, "url": None}, {}
