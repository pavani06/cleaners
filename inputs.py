"""Read from GitHub what the cards of the cleaners name in `inputs`, and never write there.

collect returns (snapshot, missing). snapshot is one object in the format cleaners.github/1, with each section that was read
to its end. missing says, in fixed words and never in GitHub's, why a section is not there. A run keeps both from one cleaner
to the next, so that no section is asked for twice, whatever became of it.
"""
import http.client
import json
import re
import time

REQUESTS = 100  # for one section
SECONDS = 300  # for what one cleaner's turn collects
SILENCE = 30  # seconds GitHub may stay silent
WAIT = 10  # seconds before the one second look at a merge state GitHub was still computing
CUT = "its collection was cut short"
LIMIT = "the limit of requests or of time"
ODD = "GitHub's answer does not have the expected shape"

# GitHub's names for the lists inside an entry, each with its filter and what is read of it.
PAGE = "pageInfo { hasNextPage endCursor }"
LISTS = {
    "labels": ("", "name"),
    "assignedActors": ("", "... on Actor { login }"),
    "blockedBy": ("", "number state repository { nameWithOwner }"),
    "associatedPullRequests": (", states: [OPEN, CLOSED, MERGED]", "number state headRefOid baseRefName mergedAt "
                               "isCrossRepository headRepository { nameWithOwner }")}


def _list(name, after=""):
    more, fields = LISTS[name]
    return f"{name}(first: 100{after}{more}) {{ nodes {{ {fields} }} {PAGE} }}"


def _section(connection, fields, variables=""):
    return (f"query($owner: String!, $name: String!, $after: String{variables}) {{ "
            "repository(owner: $owner, name: $name, followRenames: false) { "
            f"page: {connection} {{ nodes {{ {fields} }} {PAGE} }} }} }}")


OLDEST = "orderBy: {field: CREATED_AT, direction: ASC}"
START = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name, followRenames: false) { "
         "nameWithOwner defaultBranchRef { name } } }")
PULLS = _section(f"pullRequests(states: OPEN, first: 50, after: $after, {OLDEST})",
                 "id number isDraft createdAt updatedAt headRefName headRefOid baseRefName mergeable reviewDecision "
                 "milestone { number } " + _list("labels"))
AGAIN = "query($ids: [ID!]!) { nodes(ids: $ids) { ... on PullRequest { id mergeable } } }"
ISSUES = _section(f"issues(states: OPEN, first: 50, after: $after, {OLDEST})",
                  "id number createdAt updatedAt milestone { number } "
                  + " ".join(map(_list, ("labels", "assignedActors", "blockedBy"))))
MILESTONES = _section(f"milestones(states: [OPEN, CLOSED], first: 50, after: $after, {OLDEST})",
                      "number state dueOn createdAt updatedAt closedAt open: issues(states: OPEN, first: 1) { totalCount } "
                      "closed: issues(states: CLOSED, first: 1) { totalCount }")
BRANCHES = _section('refs(refPrefix: "refs/heads/", first: 25, after: $after, orderBy: {field: ALPHABETICAL, direction: ASC})',
                    "id name target { oid ... on Commit { committedDate } } compare(headRef: $base) { aheadBy behindBy } "
                    "branchProtectionRule { id } refUpdateRule { pattern } rules(first: 1) { totalCount } "
                    + _list("associatedPullRequests"), ", $base: String!")
# The next pages of a list inside an entry.
MORE = {(kind, name): f"query($id: ID!, $after: String) {{ node(id: $id) {{ ... on {kind} {{ "
                      f"page: {_list(name, ', after: $after')} }} }} }}"
        for kind, name in (("PullRequest", "labels"), ("Issue", "labels"), ("Issue", "assignedActors"), ("Issue", "blockedBy"),
                           ("Ref", "associatedPullRequests"))}


class Incomplete(Exception):
    """This section cannot be completed. The text is one of ours, never GitHub's."""


def read(document, variables, token):
    """The data GitHub answers a query with. Any answer that is not whole raises."""
    if not document.startswith("query("):
        raise Incomplete("only a query is ever sent")
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "cleaners",
               "Content-Type": "application/json"}
    # http.client follows no redirect, so the token goes to this host alone.
    connection = http.client.HTTPSConnection("api.github.com", timeout=SILENCE)
    try:
        connection.request("POST", "/graphql", body=json.dumps({"query": document, "variables": variables}).encode(),
                           headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise Incomplete(f"GitHub answered with status {response.status}")
        answer = json.loads(response.read())
    finally:
        try:
            connection.close()
        except Exception:  # it takes back neither the answer nor what went wrong before
            pass
    # GitHub answers an exceeded limit with 200 and `errors`, sometimes beside a part of the data.
    if not isinstance(answer, dict) or "errors" in answer or not isinstance(answer.get("data"), dict):
        raise Incomplete("GitHub answered with an error or without data")
    return answer["data"]


def _is(value, kind):
    if type(value) is not kind:  # not isinstance: a bool is an int there
        raise Incomplete(ODD)
    return value


def _text(value):
    if not _is(value, str):
        raise Incomplete(ODD)
    value.encode()  # raises on a lone surrogate, which no detector could print
    return value


def _time(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", _is(value, str)):
        raise Incomplete(ODD)
    return value


def _one_of(value, *known):
    if value not in known:
        raise Incomplete(ODD)
    return value.lower()


def _milestone(entry):
    return None if entry["milestone"] is None else _is(entry["milestone"]["number"], int)


def _pages(page, following):
    """Every node of a list that starts with page. following gets a cursor and returns the next page."""
    nodes = []
    while True:
        nodes += _is(page["nodes"], list)
        if not _is(page["pageInfo"]["hasNextPage"], bool):
            return nodes
        page = following(_text(page["pageInfo"]["endCursor"]))


def collect(repo, sections, token, kept):
    """repo is named as in the ledger. kept is {} at first and the same object at each call of one run.

    An ordinary error of a request ends in missing, for its own section only, or for every one at the first request.
    """
    slug = re.fullmatch(r"github\.com/([A-Za-z0-9][A-Za-z0-9_-]{0,38})/((?!\.{1,2}$)[A-Za-z0-9._-]{1,100})", repo)
    if not slug:
        return {}, dict.fromkeys(sections, "the repo's origin is not a github.com repository")
    target, deadline, sent = {"owner": slug[1], "name": slug[2]}, time.monotonic() + SECONDS, 0

    def ask(document, **variables):
        nonlocal sent
        if sent == REQUESTS or time.monotonic() > deadline:
            raise Incomplete(LIMIT)
        sent += 1
        data = read(document, variables, token)
        if time.monotonic() > deadline:
            raise Incomplete(LIMIT)
        return data

    def section(document, **variables):
        def page(cursor):
            return ask(document, **target, **variables, after=cursor)["repository"]["page"]
        return _pages(page(None), page)

    def inner(kind, name, entry):
        return _pages(entry[name], lambda cursor: ask(MORE[kind, name], id=_text(entry["id"]), after=cursor)["node"]["page"])

    def pulls():
        entries = section(PULLS)
        merges = {_text(entry["id"]): entry["mergeable"] for entry in entries}
        unknown = [id for id, state in merges.items() if state == "UNKNOWN"]
        if unknown:
            time.sleep(WAIT)
        for start in range(0, len(unknown), 50):
            ids = unknown[start:start + 50]
            again = {entry["id"]: entry["mergeable"] for entry in ask(AGAIN, ids=ids)["nodes"]}
            if again.keys() != set(ids):
                raise Incomplete("GitHub's second answer lacks a pull request")
            merges |= again
        return [{"number": _is(entry["number"], int), "draft": _is(entry["isDraft"], bool),
                 "created_at": _time(entry["createdAt"]), "updated_at": _time(entry["updatedAt"]),
                 "head_ref": _text(entry["headRefName"]), "head_sha": _text(entry["headRefOid"]),
                 "base_ref": _text(entry["baseRefName"]),
                 "mergeable": _one_of(merges[entry["id"]], "MERGEABLE", "CONFLICTING", "UNKNOWN"),
                 "review_decision": "none" if entry["reviewDecision"] is None else _one_of(
                     entry["reviewDecision"], "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"),
                 "labels": [_text(label["name"]) for label in inner("PullRequest", "labels", entry)],
                 "milestone": _milestone(entry)} for entry in entries]

    def issues():
        def blocker(entry):
            name = _text(entry["repository"]["nameWithOwner"])
            # GitHub's letter case can differ from the origin's, and a detector compares the two.
            return {"repo": repo if name == kept["official"] else f"github.com/{name}", "number": _is(entry["number"], int),
                    "state": _one_of(entry["state"], "OPEN", "CLOSED")}
        return [{"number": _is(entry["number"], int), "created_at": _time(entry["createdAt"]),
                 "updated_at": _time(entry["updatedAt"]),
                 "labels": [_text(label["name"]) for label in inner("Issue", "labels", entry)],
                 "assignees": [_text(actor["login"]) for actor in inner("Issue", "assignedActors", entry)],
                 "milestone": _milestone(entry),
                 "blocked_by": [blocker(other) for other in inner("Issue", "blockedBy", entry)]} for entry in section(ISSUES)]

    def milestones():
        return [{"number": _is(entry["number"], int), "state": _one_of(entry["state"], "OPEN", "CLOSED"),
                 "due_on": None if entry["dueOn"] is None else _time(entry["dueOn"]),
                 "created_at": _time(entry["createdAt"]), "updated_at": _time(entry["updatedAt"]),
                 "closed_at": None if entry["closedAt"] is None else _time(entry["closedAt"]),
                 "open_issues": _is(entry["open"]["totalCount"], int),
                 "closed_issues": _is(entry["closed"]["totalCount"], int)} for entry in section(MILESTONES)]

    def branches():
        def from_here(pull):
            """Whether the pull request came from this repository's branch, not from another's of the same name."""
            if not _is(pull["isCrossRepository"], bool):
                return True
            if pull["headRepository"] is None or _text(pull["headRepository"]["nameWithOwner"]) != kept["official"]:
                return False
            raise Incomplete("a branch has a pull request into another repository, which the format cannot say")

        def row(entry):
            # The head of this comparison is the default branch, so ahead and behind change places.
            compared = entry["compare"]
            ahead, behind = (None, None) if compared is None else (_is(compared["behindBy"], int), _is(compared["aheadBy"], int))
            ruled = _is(entry["rules"]["totalCount"], int) > 0
            return {"name": _text(entry["name"]), "sha": _text(entry["target"]["oid"]),
                    "committed_at": _time(entry["target"]["committedDate"]), "ahead": ahead, "behind": behind,
                    "protected": ruled or entry["branchProtectionRule"] is not None or entry["refUpdateRule"] is not None,
                    "pulls": [{"number": _is(pull["number"], int), "state": _one_of(pull["state"], "OPEN", "CLOSED", "MERGED"),
                               "head_sha": _text(pull["headRefOid"]), "base_ref": _text(pull["baseRefName"]),
                               "merged_at": _time(pull["mergedAt"]) if pull["state"] == "MERGED" else None}
                              for pull in inner("Ref", "associatedPullRequests", entry) if from_here(pull)]}
        return [row(entry) for entry in section(BRANCHES, base=kept["snapshot"]["default_branch"])]

    def start():
        found = ask(START, **target)["repository"]
        return _text(found["nameWithOwner"]), _text(found["defaultBranchRef"]["name"])

    def attempt(step):
        """(what step returns, None), or (None, why it returned nothing). Each step has its own count of requests."""
        nonlocal sent
        sent = 0
        try:
            return step(), None
        except Incomplete as error:
            return None, str(error)
        except Exception as error:  # its text may be GitHub's
            return None, f"no usable answer from GitHub ({type(error).__name__})"

    steps = {"pulls": pulls, "issues": issues, "milestones": milestones, "branches": branches}
    done = [*kept.get("snapshot", ()), *kept.get("missing", ())]
    # Made before START: from its answer to the first section's mark stands no call, so each turn that asks settles a section.
    wanted = [(name, step) for name, step in steps.items() if name in sections and name not in done]
    if "snapshot" not in kept:
        collected_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        # What is asked for is marked first, so that no error can make a later cleaner ask again.
        kept["missing"], kept["snapshot"] = dict.fromkeys(steps, CUT), {}
        begun, reason = attempt(start)
        if reason:
            kept["missing"], wanted = dict.fromkeys(steps, reason), []
        else:
            kept["official"], default = begun
            kept["missing"] = {}
            kept["snapshot"] = {"schema": "cleaners.github/1", "repo": repo, "collected_at": collected_at,
                                "default_branch": default}
    snapshot, missing = kept["snapshot"], kept["missing"]
    for name, step in wanted:
        missing[name] = CUT
        value, reason = attempt(step)
        if reason:
            missing[name] = reason
        else:
            snapshot[name] = value
            del missing[name]
    return snapshot, missing
