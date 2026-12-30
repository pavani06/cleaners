"""Turn one change into one pull request that only the owner merges, and read what became of the earlier ones.

look reads the whole history before a fixer starts. send writes the content, the branch and the pull request, each at most
once, and then reads that pull request back. Neither raises an Exception: each gives a receipt, a dict with `disposition`,
`transmission`, `reason`, `number` and `url`. request(method, path, payload=None) is cleaner.github with the credential of the
pair. transmission speaks of the branch and the pull request: content that no branch names shows nowhere.

Any doubt from the branch's request on is uncertain, which holds the slot until a person releases it. Nothing here turns it
into created later: the next run reads the history again.
"""
import base64
import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import quote

import cleaner

TIME = "%Y-%m-%dT%H:%M:%SZ"  # how GitHub writes one
AUTHOR = {"name": "cleaners", "email": "cleaners@noreply.invalid"}  # .invalid is nobody's, so GitHub links no account
HISTORY = "the history of pull requests could not be read whole, so nothing was sent"
OPEN = "a proposal of this cleaner is open"
REFUSED = "the owner closed the proposal of every finding"
PREPARING = "the proposal could not be prepared, and nothing was sent"
MOVED = "the default branch moved, and nothing was sent"
UNSAVED = "the proposal could not be saved first, so nothing was sent"
CONTENT = "GitHub did not take the proposal's content; no branch and no pull request was asked for"
BRANCH = "the proposal's branch may exist; the slot is held until a person looks"
PULL = "the pull request may exist; the slot is held until a person looks"
CREATED = "a later read shows the pull request"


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
        if field in answer and not re.fullmatch(f"(?i:{re.escape(start)}){rest}", answer[field], re.ASCII):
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


def named(answer, wanted, repository):
    """Raises unless the answer has this hash and is of this repository."""
    placed(answer, repository)
    if answer["sha"] != wanted:
        raise cleaner.Undelivered("GitHub answered with another object than the one computed here")


def points(answer, branch, repository):
    """The commit that this branch is at, as the answer says."""
    placed(answer, repository)
    if answer["ref"] != f"refs/heads/{branch}" or answer["object"]["type"] != "commit":
        raise cleaner.Undelivered("GitHub answered with another branch")
    if not re.fullmatch(r"[0-9a-f]{40}", answer["object"]["sha"]):
        raise cleaner.Undelivered("GitHub answered with a branch at no readable commit")
    return answer["object"]["sha"]


def agrees(answer, intent):
    """The number of the pull request in this answer. Raises unless all else in it is what the intent says, in any state."""
    number, base, head = numbered(answer, intent["repository"]), answer["base"], answer["head"]
    if not (here(base, intent["repository"]) and here(head, intent["repository"]) and base["ref"] == intent["base"]
            and head["ref"] == intent["branch"] and head["sha"] == intent["commit"]):
        raise cleaner.Undelivered(f"GitHub shows pull request {number} otherwise than it was asked for")
    return number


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


# The proposal


def sha(kind, data):
    return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def prepare(repo, name, change):
    """The objects of the proposal, computed here from the base commit: {"blobs", "tree", "commit"}, each as (hash, payload).

    Only the folders above a named file are read and hashed again, each with every other entry byte for byte.
    """
    def raw(kind, oid):
        return os.fsencode(cleaner.git(repo, "cat-file", kind, oid))

    base = change.commit
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise cleaner.Refused("GitHub keeps commits under SHA-1 names, and the base has another")
    head = raw("commit", base).partition(b"\n\n")[0].split(b"\n")
    root = head[0].removeprefix(b"tree ").decode()
    seconds = int(next(line for line in head if line.startswith(b"committer ")).split(b" ")[-2])
    blobs = {path: sha("blob", file.data) for path, file in change.files.items()}
    new = {path.encode(): (blobs[path], file.mode.encode()) for path, file in change.files.items()}

    def replaced(oid, folder=b""):
        """The hash of this folder's tree with the new files in it."""
        data, out, at = raw("tree", oid), bytearray(), 0
        left = {path for path in new if path.startswith(folder)}
        while at < len(data):
            end = data.index(b"\0", at) + 21  # an entry is "<mode> <name>", a zero and the 20 bytes of its hash
            mode, called = data[at:end - 21].split(b" ", 1)
            path, oid = folder + called, data[end - 20:end].hex()
            inside = {one for one in left if one.startswith(path + b"/")}
            if inside and mode == b"40000":  # git would read a submodule's commit as a folder too
                oid = replaced(oid, path + b"/")
                left -= inside
            elif path in left:
                oid, wanted = new[path]
                if mode not in (b"100644", b"100755") or mode != wanted:
                    raise cleaner.Refused("a named file is not the regular file that the change says")
                left.remove(path)
            out += data[at:end - 20] + bytes.fromhex(oid)
            at = end
        if left:
            raise cleaner.Refused("a named file is not in the base commit")
        return sha("tree", out)

    tree = replaced(root)
    message = f"Cleaner {name}: correct one finding\n\nBase: {base}"
    person = f"{AUTHOR['name']} <{AUTHOR['email']}> {seconds} +0000"
    commit = sha("commit", f"tree {tree}\nparent {base}\nauthor {person}\ncommitter {person}\n\n{message}".encode())
    signed = AUTHOR | {"date": datetime.fromtimestamp(seconds, timezone.utc).strftime(TIME)}
    return {
        "blobs": [(blobs[path], {"content": base64.b64encode(file.data).decode(), "encoding": "base64"})
                  for path, file in change.files.items()],
        "tree": (tree, {"base_tree": root, "tree": [{"path": path, "mode": file.mode, "type": "blob", "sha": blobs[path]}
                                                    for path, file in change.files.items()]}),
        "commit": (commit, {"message": message, "tree": tree, "parents": [base], "author": signed, "committer": signed})}


def text(name, change, commit, version):
    """(title, body) of the pull request. What came from the target stands in indented code, where no Markdown, mention or
    link works, with each invisible character as an escape."""
    def inert(lines):
        return "\n".join("    " + "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line) for line in lines)

    protected = [path for path, file in change.files.items() if file.protected]
    body = "\n\n".join((
        f"The cleaner `{name}` proposes a correction of one finding:", inert([change.finding]),
        "It changes these files and no other:", inert(change.files),
        *(("This repository protects these of them:", inert(protected)) if protected else
          ("This repository protects none of them.",)),
        f"Before the change the cleaner's check printed {len(change.before)} finding(s), this one among them. After it, on "
        f"the same commit, the check printed {len(change.after)}: this one is gone and none is new. That does not show that "
        "the correction is right, and no test of this repository was run.",
        "The engine's revision, the base commit and the proposed commit:", inert([version, change.commit, commit]),
        "Merge it to accept the correction. Close it without merging to refuse it: this finding is then never proposed "
        "again."))
    if len(body) > cleaner.ISSUE_LIMIT:
        raise cleaner.Refused(f"the text takes {len(body)} characters and the limit is {cleaner.ISSUE_LIMIT}")
    return f"Cleaner {name}: correct one finding", body


def send(repo, name, repository, branch, change, version, request, record):
    """The receipt of this change's one pull request, on the branch that look gave.

    record(data) saves the intent before the first write, and again with `step` after the branch and after the pull request
    was confirmed. When it raises, nothing more is sent. No request that failed is sent again.
    """
    end = "failed", "not_sent", PREPARING  # what an error means from here on
    try:
        root, objects = api(repository), prepare(repo, name, change)
        (tree, tree_payload), (commit, commit_payload) = objects["tree"], objects["commit"]
        title, body = text(name, change, commit, version)
        about = request("GET", root)
        base = about["default_branch"]
        placed(about, repository)
        if not re.fullmatch(f"(?i:{re.escape(repository)})", f"github.com/{about['full_name']}", re.ASCII):
            raise cleaner.Undelivered("GitHub answered with another repository")
        refs = request("GET", f"{root}/git/matching-refs/heads/{branch}")
        if not isinstance(refs, list):
            raise cleaner.Undelivered("GitHub's list of branches is malformed")
        for ref in refs:
            placed(ref, repository)
            if not ref["ref"].startswith(f"refs/heads/{branch}"):
                raise cleaner.Undelivered("GitHub listed a branch that was not asked for")
        at = [points(ref, branch, repository) for ref in refs if ref["ref"] == f"refs/heads/{branch}"]
        if at and at != [commit]:
            return receipt("blocked", "not_sent", f"the branch {branch} holds another commit; delete it to go on")
        if points(request("GET", f"{root}/git/ref/heads/{quote(base)}"), base, repository) != change.commit:
            return receipt("blocked", "not_sent", MOVED)
        intent = {"repository": repository, "base": base, "base_commit": change.commit, "branch": branch, "tree": tree,
                  "commit": commit, "step": "intent"}
        end = "blocked", "not_sent", UNSAVED
        record(intent)
        end = "failed", "not_sent", CONTENT
        if not at:
            for blob, payload in objects["blobs"]:
                named(request("POST", f"{root}/git/blobs", payload), blob, repository)
            named(request("POST", f"{root}/git/trees", tree_payload), tree, repository)
            made = request("POST", f"{root}/git/commits", commit_payload)
            named(made, commit, repository)
            if ("tree" in made and made["tree"]["sha"] != tree
                    or "parents" in made and [parent["sha"] for parent in made["parents"]] != [change.commit]):
                raise cleaner.Undelivered("GitHub answered with a commit of another tree or parent")
            end = "uncertain", "attempted", BRANCH
            made = request("POST", f"{root}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit})
            if points(made, branch, repository) != commit:
                raise cleaner.Undelivered("GitHub answered with another commit")
            record(intent | {"step": "branch"})
        end = "uncertain", "attempted", PULL
        made = request("POST", f"{root}/pulls", {"title": title, "head": branch, "base": base, "body": body})
        number = agrees(made, intent)
        record(intent | {"step": "pull", "number": number})
        if agrees(request("GET", f"{root}/pulls/{number}"), intent) != number:
            raise cleaner.Undelivered("GitHub shows another pull request")
        return receipt("created", "attempted", CREATED, number, repository)
    except Exception as error:
        disposition, transmission, words = end
        try:
            words = because(words, error)
        except Exception:  # the receipt matters more than its words
            pass
        return {"disposition": disposition, "transmission": transmission, "reason": words, "number": None, "url": None}
