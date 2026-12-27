#!/usr/bin/env python3
"""Make, test and run cleaners.

    python3 cleaner.py new <id>        start a cleaner in cleaners/<id>/
    python3 cleaner.py test [<id>]     run the planted cases of one cleaner, or of all
    python3 cleaner.py run <repo>      run the cleaners a repo's .cleaners.toml enables, in shadow or report

A run writes nothing in the target repo's folder: its notes and its ledger line go to runs/ here. In report, what it finds
also goes to one issue in the target's github.com repo, with the token in GH_TOKEN or GITHUB_TOKEN.
Exit 0 when everything ran, 1 when something failed or was refused, 2 on wrong usage.
"""
import contextlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "schema"))
sys.dont_write_bytecode = True  # no __pycache__ beside the tool
import validate  # noqa: E402

CLEANERS = ROOT / "cleaners"
RUNS = ROOT / "runs"
TIMEOUT = 300  # seconds one detector may take
API_TIMEOUT = 30  # seconds GitHub may stay silent
ISSUE_LIMIT = 65536  # local cap on characters in one report

CARD = '''# What this cleaner looks for, in one sentence.
problem = ""

# Planted cases: the files of a small repo and the exact lines the detector must print for it.
# At least one case must have a problem, and at least one must have none.
[cases.planted]
expected = []
[cases.planted.files]
"README.md" = "a file with the problem"

[cases.clean]
expected = []
[cases.clean.files]
"README.md" = "a file without it"
'''

DETECTOR = '''"""Print one line per problem found; print nothing when there is none.

Runs in a copy of the target repo that holds only the files it may read. stdin lists every tracked path, one per line,
those left out of the copy included. Exit 0 when the check ran; any other exit means it could not check.
"""
import sys

paths = sys.stdin.read().splitlines()
sys.exit("write the detector")
'''


class Refused(Exception):
    """Something the person must fix before a cleaner can run."""


class Undelivered(Refused):
    """GitHub did not confirm that the issue exists."""


def git_env():
    # A GIT_* setting of the person's shell can point git at another repo; optional locks would write in the target's .git.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
        "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="surrogateescape", env=git_env())
    if done.returncode:
        raise Refused(done.stderr.strip() or f"git ended with {done.returncode}")
    return done.stdout


def detect(cleaner, folder, paths):
    """The lines cleaner's detector prints for the files in folder. Raises Refused when it could not check."""
    # Only PATH goes in, so no token of the person's environment reaches a detector.
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run([sys.executable, str(CLEANERS / cleaner / "detect.py")], cwd=folder, env=env,
                              input="\n".join(paths), capture_output=True, text=True, encoding="utf-8",
                              errors="surrogateescape", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Refused(f"the detector took more than {TIMEOUT} seconds") from None
    if done.returncode:
        raise Refused(f"the detector could not check: {done.stderr.strip()}")
    return done.stdout.splitlines()


def new(name):
    if not validate.ID.fullmatch(name):
        raise Refused(f"the id must match {validate.ID.pattern}")
    folder = CLEANERS / name
    if folder.exists():
        raise Refused(f"cleaners/{name} already exists")
    folder.mkdir(parents=True)
    (folder / "cleaner.toml").write_text(CARD, encoding="utf-8")
    (folder / "detect.py").write_text(DETECTOR, encoding="utf-8")
    print(f"Created cleaners/{name}/. Fill cleaner.toml and detect.py, then: python3 cleaner.py test {name}")


def one_line(text):
    return isinstance(text, str) and text.strip() != "" and text.splitlines() == [text]


def is_case(case):
    return (isinstance(case, dict) and isinstance(case.get("expected"), list) and all(map(one_line, case["expected"]))
            and isinstance(case.get("files"), dict)
            and all(one_line(path) and "\0" not in path and not path.startswith("/") and ".." not in path.split("/")
                    and isinstance(text, str) for path, text in case["files"].items()))


def load_cases(name):
    try:
        card = tomllib.loads((CLEANERS / name / "cleaner.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"cleaners/{name}/cleaner.toml does not exist") from None
    except ValueError as error:
        raise Refused(f"cleaner.toml is not TOML: {error}") from None
    if not isinstance(card.get("problem"), str) or not card["problem"].strip():
        raise Refused("cleaner.toml: write the problem it looks for")
    cases = card.get("cases")
    if not isinstance(cases, dict):
        raise Refused("cleaner.toml: needs a table `cases`")
    if wrong := [case for case, content in cases.items() if not is_case(content)]:
        raise Refused(f"cleaner.toml: case {wrong[0]} needs `expected`, a list of lines of text, and `files`, a table from "
                      "each file's path inside the case to its text")
    if {bool(case["expected"]) for case in cases.values()} != {True, False}:
        raise Refused("cleaner.toml: needs a case with a problem and a case without one")
    return cases


def run_cases(name):
    """(case, expected lines, lines found) for each planted case, the lines in one order."""
    for case, content in load_cases(name).items():
        with tempfile.TemporaryDirectory() as folder:
            for path, text in content["files"].items():
                file = Path(folder, path)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            found = detect(name, folder, sorted(content["files"]))
        yield case, sorted(content["expected"]), sorted(found)


def test(name):
    failed = False
    for case, expected, found in run_cases(name):
        ok = found == expected
        failed |= not ok
        print(f"{name} / {case}: {'ok' if ok else 'FAILED'}")
        if not ok:
            print(f"  expected: {expected}\n  found:    {found}")
    return not failed


def fold(path):
    """path in one letter case and one encoding of its accents."""
    lower = unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).lower())
    # One capital, two small letters: the Greek final sigma and the Turkish dotted and dotless i.
    return lower.replace("i\u0307", "i").translate({0x3C2: "\u03c3", 0x131: "i"})


def never_read_filter(globs):
    """A test that is true for a path the globs cover. A glob holds at any depth and covers all under a folder it names.

    shortcut: a few rare letters (ancient Greek, ligatures) still differ from their capitals; the README says so.
    Only *, ** and ? are special. Any other pattern character is refused, because one read wrongly would show a file.
    """
    parts = []
    for glob in globs:
        if not validate.never_read_glob(glob):
            raise Refused(f".cleaners.toml: never_read does not take {glob!r}; use names with *, ** and ?")
        glob = glob.removeprefix("./").strip("/")
        special = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
        parts.append("".join(special.get(bit) or re.escape(bit) for bit in re.split(r"(\*\*/|\*\*|\*|\?)", fold(glob))))
        parts[-1] = re.sub("\u00df|ss", "(?:\u00df|ss)", parts[-1])  # German: the capital of \u00df is SS
    if not parts:
        return lambda path: False
    pattern = re.compile(f"(?:.*/)?(?:{'|'.join(parts)})(?:/.*)?", re.DOTALL)
    return lambda path: pattern.fullmatch(fold(path))


def copy_readable(repo, paths, hidden, folder):
    copied = 0
    for path in paths:
        if hidden(path):
            continue
        source = repo / path
        try:
            source.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # tracked but gone from the working tree
        # A symlink, the file or a folder above it, could lead to what never_read names.
        if source.is_file() and source.resolve() == source:
            Path(folder, path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, Path(folder, path))
            copied += 1
    if not copied:
        raise Refused("the repo has no tracked file it may read")


def copy_commit(repo, commit, hidden, folder):
    """Report only committed bytes. Local edits and symlinks must never turn into an issue."""
    paths = []
    blobs = []
    for item in git(repo, "ls-tree", "-rz", commit).split("\0"):
        if not item:
            continue
        info, path = item.split("\t", 1)
        mode, _, oid = info.split()
        if path == ".cleaners.toml" and mode not in ("100644", "100755"):
            raise Refused("report needs a regular .cleaners.toml file")
        if path.startswith("/") or ".." in path.split("/"):
            raise Refused("a committed path leaves the copy")
        paths.append(path)
        if mode in ("100644", "100755") and not hidden(path):
            blobs.append((path, oid))
    if not blobs:
        raise Refused("the repo has no tracked file it may read")
    with subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], env=git_env(),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as batch:
        for path, oid in blobs:
            batch.stdin.write((oid + "\n").encode())
            batch.stdin.flush()
            header = batch.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise Refused("git could not read a committed file")
            dest = Path(folder, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(batch.stdout.read(int(header[2])))
            if batch.stdout.read(1) != b"\n":
                raise Refused("git returned an incomplete file")
    if batch.returncode:
        raise Refused("git could not finish reading committed files")
    return paths


def repo_name(repo):
    """host/owner/name from the remote, so repos of one name on two hosts differ; else local/ and the folder's name."""
    try:
        url = git(repo, "remote", "get-url", "origin").strip().rstrip("/").removesuffix(".git")
    except Refused:
        url = ""
    # A user or token in the URL stays out. shortcut: a URL with a port, or an ssh alias for a host, counts as local.
    host, path = r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", r"([\w.-]+(?:/[\w.-]+)+)"
    match = (re.fullmatch(rf"(?:https?|ssh|git)://(?:[^/]*@)?{host}/+{path}", url)
             or re.fullmatch(rf"(?:[^/@:]+@)?{host}:/*{path}", url))
    return f"{match[1].lower()}/{match[2]}" if match else "local/" + re.sub(r"[^\w.-]", "-", repo.name)


def version():
    if not (ROOT / ".git").exists():
        return "unknown"  # a downloaded archive has no git history
    try:
        # Not `describe --dirty`: it rewrites .git/index here. Untracked files count: a new cleaner is one.
        changed = git(ROOT, "status", "--porcelain", "--untracked-files=normal")
        return git(ROOT, "rev-parse", "HEAD").strip() + ("-dirty" if changed else "")
    except Refused:
        return "unknown"


def is_evidence(name, repo, commit):
    """True when the run can count towards a higher level: a commit holds the cleaner, and repo names one repository."""
    files = [f"cleaners/{name}/{file}" for file in ("cleaner.toml", "detect.py")]
    return (validate.COMMIT.fullmatch(commit) is not None and not repo.startswith("local/")
            and len(git(ROOT, "ls-files", "--", *files).splitlines()) == len(files))


def github(method, path, token, payload=None):
    """The JSON GitHub answers. Raises Undelivered, without the answer's text, on any status but success."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "cleaners",
               "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"}
    try:
        # http.client follows no redirect, so the token goes to this host alone.
        with contextlib.closing(http.client.HTTPSConnection("api.github.com", timeout=API_TIMEOUT)) as connection:
            connection.request(method, path, body=json.dumps(payload).encode() if payload else None, headers=headers)
            response = connection.getresponse()
            if response.status != (201 if method == "POST" else 200):
                raise Undelivered(f"GitHub answered {method} with status {response.status}")
            return json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        unsure = "; the issue may exist, and the next run looks for it" if method == "POST" else ""
        raise Undelivered(f"no usable answer from GitHub to {method} ({type(error).__name__}){unsure}") from None


def issue_number(issue):
    number = issue.get("number") if isinstance(issue, dict) else None
    if type(number) is not int or number < 1:
        raise Undelivered("GitHub answered with an issue that has no number; if it was just opened, the next run looks for it")
    return number


def open_issue(name, target, found, commit):
    """(URL, True when new) of the one open issue in target that holds found. Raises Refused when there is none."""
    slug = re.fullmatch(r"github\.com/([A-Za-z0-9][A-Za-z0-9_-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100})", target)
    if not slug:
        raise Refused("the repo's origin is not a github.com repository, so nothing was sent")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not re.fullmatch(r"[!-~]+", token):  # http.client would print a malformed one in its error
        raise Refused("set GH_TOKEN or GITHUB_TOKEN to a token that may write issues; nothing was sent")
    # In indented code no Markdown, mention or link works. Invisible characters are written as escapes.
    lines = ["    " + "".join(c if c.isprintable() else ascii(c)[1:-1] for c in item) for item in sorted(found)]
    title = f"Cleaner {name}: findings"
    body = f"The cleaner `{name}` found {len(found)}:\n\n" + "\n".join(lines)
    if len(body) > ISSUE_LIMIT:
        raise Refused(f"the findings take {len(body)} characters and the limit is {ISSUE_LIMIT}; nothing was sent")
    # Without a ref the list starts at the default branch. A local branch cannot grant itself permission.
    latest = github("GET", f"/repos/{slug[1]}/commits?per_page=1", token)
    if not isinstance(latest, list) or not latest or not isinstance(latest[0], dict) or not latest[0].get("sha"):
        raise Undelivered("GitHub did not identify the default branch tip")
    if latest[0]["sha"] != commit:
        raise Refused("check out the current default branch of the target before reporting")
    path, page = f"/repos/{slug[1]}/issues", 1
    while True:
        issues = github("GET", f"{path}?state=open&per_page=100&page={page}", token)
        if not isinstance(issues, list) or not all(
                isinstance(issue, dict) and isinstance(issue.get("title"), str) and "body" in issue for issue in issues):
            raise Undelivered("GitHub's list of issues is malformed; nothing was sent")
        for issue in issues:
            number = issue_number(issue)
            # GitHub's web editor saves CRLF line ends.
            if ("pull_request" not in issue and issue.get("title") == title
                    and str(issue.get("body")).replace("\r\n", "\n").strip() == body.strip()):
                return f"https://github.com/{slug[1]}/issues/{number}", False
        if len(issues) < 100:
            break
        page += 1
    number = issue_number(github("POST", path, token, {"title": title, "body": body}))
    return f"https://github.com/{slug[1]}/issues/{number}", True


def run_one(name, repo, hidden, level, rules):
    """Run one cleaner in shadow or report and record the run. True when it could check and, in report, tell."""
    problem, found = None, []
    try:
        if wrong := [case for case, expected, found in run_cases(name) if found != expected]:
            raise Refused(f"it fails its own cases ({', '.join(wrong)}); see: python3 cleaner.py test {name}")
        # shortcut: copies every readable file on each run; hand over a git worktree if a repo is too big for that.
        with tempfile.TemporaryDirectory() as folder:
            if level == "report":
                revision = git(repo, "rev-parse", "HEAD").strip()
                if git(repo, "show", f"{revision}:.cleaners.toml") != rules or (repo / ".cleaners.toml").is_symlink():
                    raise Refused("report needs the committed .cleaners.toml")
                paths = copy_commit(repo, revision, hidden, folder)
            else:
                paths = [p for p in git(repo, "ls-files", "-z").split("\0") if p]
            if broken := [p for p in paths if p.splitlines() != [p]]:
                raise Refused(f"a tracked file has a line break in its name, so its path cannot be listed: {ascii(broken[0])}")
            if level == "shadow":
                copy_readable(repo, paths, hidden, folder)
            found = detect(name, folder, paths)
    except (Refused, OSError) as error:
        problem = str(error)
    now, target, commit = datetime.now().astimezone(), repo_name(repo), version()
    entry = {"ts": now.isoformat(timespec="seconds"), "cleaner": name, "repo": target, "version": commit, "level": level,
             "outcome": "failed" if problem else "reported" if found else "noop", "cost_usd": 0,
             "evidence": is_evidence(name, target, commit)}
    # Check the metadata before any publication, then validate the final outcome before appending it.
    if errors := validate.check_ledger(json.dumps(entry)):
        raise Refused(f"the ledger line is invalid: {errors}")
    RUNS.mkdir(exist_ok=True)
    if found:
        # Only owner and name: a whole address can make a file name the disk refuses.
        notes = RUNS / f"{now:%Y%m%dT%H%M%S%f}-{'-'.join(target.split('/')[-2:])}-{name}.txt"
        notes.write_text("\n".join(found) + "\n", encoding="utf-8", errors="surrogateescape")
        print(f"{name}: {'would report' if level == 'shadow' else 'found'} {len(found)}, noted in {notes}")
        for item in found:
            print("  " + item.encode("utf-8", "replace").decode("utf-8"))
        if level == "report":
            try:
                url, is_new = open_issue(name, target, found, revision)
                print(f"{name}: {'opened' if is_new else 'already reported in'} {url}")
            except Refused as error:
                problem, entry["outcome"] = str(error), "failed" if isinstance(error, Undelivered) else "blocked"
                print(f"{name}: {entry['outcome'].upper()}, {problem}")
            entry["ts"] = datetime.now().astimezone().isoformat(timespec="seconds")
    else:
        print(f"{name}: {'FAILED, ' + problem if problem else 'nothing to do'}")
    if not entry["evidence"]:
        prefix = "a test run, " if level == "shadow" else ""
        print(f"{name}: {prefix}no evidence for a higher level: that takes a committed cleaner, with nothing changed or "
              "new in this folder, and a repo with a remote address")
    line = json.dumps(entry)
    if errors := validate.check_ledger(line):
        raise Refused(f"the ledger line is invalid: {errors}")
    with open(RUNS / "ledger.jsonl", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return not problem


def refuse_temp_inside(repo):
    """Settle the temp folder for this process. Raises Refused, before any write, when it would be inside repo."""
    # tempfile tests a folder by writing in it, and its last resort is the current folder, which may be the target.
    with contextlib.chdir(ROOT):
        for name in ("TMPDIR", "TEMP", "TMP"):
            if (value := os.environ.get(name)) and Path(value).resolve().is_relative_to(repo):
                raise Refused(f"{name} points inside {repo}, where a run may not write; set it to a folder outside")
        tempfile.tempdir = os.path.abspath(tempfile.gettempdir())  # tempfile keeps "." as it is


def run(target):
    repo = Path(git(target, "rev-parse", "--show-toplevel").rstrip("\n")).resolve()
    if ROOT.is_relative_to(repo):
        raise Refused(f"keep this tool outside {repo}: a run writes its notes beside the tool")
    refuse_temp_inside(repo)
    try:
        source = (repo / ".cleaners.toml").read_text(encoding="utf-8")
        rules = tomllib.loads(source)
    except FileNotFoundError:
        raise Refused(f"{repo} has no .cleaners.toml, so no cleaner may run there") from None
    except ValueError as error:
        raise Refused(f".cleaners.toml is not TOML: {error}") from None
    if errors := validate.check_rules(rules):
        raise Refused(".cleaners.toml is invalid:\n  " + "\n  ".join(errors))
    hidden = never_read_filter(rules["privacy"].get("never_read", []))
    enabled = {name: c for name, c in rules.get("cleaners", {}).items() if c["enabled"]}
    if not enabled:
        print("No cleaner is enabled in .cleaners.toml.")
    ok = True
    for name, rule in enabled.items():
        level = rule["level"]
        if level not in ("shadow", "report"):
            print(f"{name}: REFUSED, this version runs only the levels shadow and report, not {level}")
            ok = False
        elif level == "report" and not rule.get("outputs", {}).get("issue"):
            print(f"{name}: REFUSED, the level report needs outputs.issue of 1 or more in .cleaners.toml")
            ok = False
        else:
            ok &= run_one(name, repo, hidden, level, source)
    return ok


def main(argv):
    try:
        match argv[1:]:
            case ["new", name]:
                new(name)
                return 0
            case ["test", name]:
                return 0 if test(name) else 1
            case ["test"]:
                return 0 if all([test(p.parent.name) for p in sorted(CLEANERS.glob("*/cleaner.toml"))]) else 1
            case ["run", target]:
                return 0 if run(target) else 1
    except (Refused, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
