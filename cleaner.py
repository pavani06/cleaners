#!/usr/bin/env python3
"""Make, test and run cleaners.

    python3 cleaner.py new <id>        start a cleaner in cleaners/<id>/
    python3 cleaner.py test [<id>]     run the planted cases of one cleaner, or of all
    python3 cleaner.py init <repo>     write a first .cleaners.toml in a repo, asking which providers may read it
    python3 cleaner.py init <repo> --pr   propose rules for the GitHub origin instead of writing locally
    python3 cleaner.py onboard --owner <name>   review GitHub repositories and open selected configuration PRs
    python3 cleaner.py run <repo>      run the cleaners a repo's .cleaners.toml enables, in shadow or report

A run writes nothing in the target repo's folder: its notes and its ledger line go to runs/ here. In report, what it finds
also goes to one issue in the target's github.com repo, with the token in GH_TOKEN or GITHUB_TOKEN. For a cleaner whose card
names `inputs`, a run also reads that repo's data from GitHub, with the same token, when its rules list each of them.
Exit 0 when everything ran or you cancelled setup, 1 when something failed or was refused, 2 on wrong usage.
"""
import contextlib
import ctypes
import http.client
import json
import os
import re
import select
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
import unicodedata
from collections import Counter
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "schema"))
sys.dont_write_bytecode = True  # no __pycache__ beside the tool
import validate  # noqa: E402

CLEANERS = ROOT / "cleaners"
RUNS = ROOT / "runs"
CAGED = False  # whether each detector starts in a cage; only `routine.py clock run` and `clock add` set it
TIMEOUT = 300  # seconds one detector may take
API_TIMEOUT = 30  # seconds GitHub may stay silent
ISSUE_LIMIT = 65536  # local cap on characters in one report
RULES = ".cleaners.toml"
SLUG = r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}"  # owner/repo on github.com
INPUTS = validate.INPUTS  # what a card's `inputs` may name
INPUT_FOLDER = ".cleaners-input"  # where a detector finds them; no target may track the name

# What init writes. never_read ignores letter case and holds at any depth.
NEVER_READ = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.ppk", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
              "secrets/", ".secrets/", "secret/", ".ssh/", ".aws/", ".gnupg/", ".netrc", ".npmrc", ".pypirc",
              "credentials.json")
PROVIDER_CHOICES = {"claude": ["claude"], "codex": ["codex"], "both": ["claude", "codex"]}

LANGUAGES = {".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
             ".ts": "TypeScript", ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
             ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C/C++ headers", ".cpp": "C++", ".cc": "C++",
             ".hpp": "C/C++ headers", ".swift": "Swift", ".sh": "Shell", ".sql": "SQL"}
DOCS_CHECKS = {".markdownlint*": "markdownlint", "lychee.toml": "lychee", ".lychee.toml": "lychee", ".vale.ini": "Vale",
               ".markdown-link-check.json": "markdown-link-check", ".remarkrc*": "remark", "check_docs.py": "check_docs.py"}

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
    seen = False  # True only when detect saw a detector end with one line that says why it could not check, and print nothing


REFUSAL = Refused("a refusal")  # what a case may expect. It prints as its words, and no text of an error equals it


class Undelivered(Refused):
    """GitHub did not confirm that the issue exists."""


class Occupied(Refused):
    """Something already has the name of a scheduled run's new note."""


def git_env():
    # A GIT_* setting of the person's shell can point git at another repo; optional locks would write in the target's .git.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
        "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1",
        # Missing blobs must fail locally, including on older git without GIT_NO_LAZY_FETCH.
        "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}


def git(repo, *args):
    # Text mode translates carriage returns, which can silently select a different repository.
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=git_env())
    if done.returncode:
        raise Refused(os.fsdecode(done.stderr).strip() or f"git ended with {done.returncode}")
    return os.fsdecode(done.stdout)


def surely(process):
    """This Popen, whose wait now raises when somebody else collected it. By itself it would say that it ended with 0."""
    wait = process.wait

    def known(timeout=None):
        until, pause = time.monotonic() + (timeout or 0), 0.0005
        while process.returncode is None:
            ended, status = os.waitpid(process.pid, 0 if timeout is None else os.WNOHANG)
            if ended:
                process.returncode = os.waitstatus_to_exitcode(status)
            elif timeout is not None:
                left = until - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                pause = min(pause * 2, left, 0.05)
                time.sleep(pause)
        return wait(timeout)
    process.wait = known
    return process


def run_detector(command, *, input, timeout, **options):
    """What subprocess.run gives for this command and both its streams, but with the wait of surely."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               **options)
    try:
        printed, said = surely(process).communicate(input, timeout=timeout)
    finally:
        try:
            if process.returncode is None:
                process.kill()
            process.__exit__(None, None, None)
        except Exception:  # retry the whole cleanup, including a kill or a wait that failed
            process.kill()
            process.__exit__(None, None, None)
            raise
    return subprocess.CompletedProcess(command, process.returncode, printed, said)


def detect(cleaner, folder, paths):
    """The lines cleaner's detector prints for the files in folder. Raises Refused when it could not check."""
    # Only PATH goes in, so no token of the person's environment reaches a detector.
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    command = [str(ROOT / "cleaner.py"), "caged", cleaner] if CAGED else [str(CLEANERS / cleaner / "detect.py")]
    try:
        done = run_detector([sys.executable, *command], cwd=folder, env=env, input="\n".join(paths), text=True,
                            encoding="utf-8", errors="surrogateescape", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Refused(f"the detector took more than {TIMEOUT} seconds") from None
    if done.returncode:
        reason = done.stderr.strip()
        refused = Refused(f"the detector could not check: {reason}")
        refused.seen = one_line(reason) and not done.stdout
        raise refused
    return done.stdout.splitlines()


def caged(name, program="detect.py"):
    """Become this program of the cleaner in a cage around the working folder. Returns its exit code; an error starts none.

    It sees that folder, the cleaners, Python and the system's programs, and may write in the folder alone. It has no network
    and no other process in sight. All that it starts dies with it, and it dies with the process that called this one.
    """
    libc = ctypes.CDLL(None, use_errno=True)

    def call(function, *args):
        if getattr(libc, function)(*(ctypes.c_long(arg) if isinstance(arg, int) else arg for arg in args)) == -1:
            raise OSError(ctypes.get_errno(), f"no cage, {function}: {os.strerror(ctypes.get_errno())}")

    def bind(source, folder):
        call("mount", source, folder, None, 0x1000 | 0x4000, None)  # MS_BIND, MS_REC

    def read_only(folder, takes, gives, flags):  # mount_setattr(AT_FDCWD, ...) of MOUNT_ATTR_RDONLY
        call("syscall", 442, -100, folder, flags, struct.pack("4Q", takes, gives, 0, 0), 32)

    def die_with_the_parent():
        call("prctl", 1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG

    copy, python = os.getcwd(), os.path.realpath(sys.executable)
    shown = [folder for folder in ("/usr", "/bin", "/lib", "/lib64", "/nix/store", os.path.realpath(sys.base_prefix),
                                   str(CLEANERS), str(ROOT / "scripts"))
             if folder == str(CLEANERS) or os.path.isdir(folder)]  # isdir hides an error, and all need the cleaners
    user, group = os.getuid(), os.getgid()
    call("unshare", 0x10000000 | 0x00020000 | 0x40000000 | 0x20000000 | 0x08000000)  # user, mount, network, process, IPC
    for file, text in (("setgroups", "deny"), ("uid_map", f"1000 {user} 1"), ("gid_map", f"1000 {group} 1")):
        Path("/proc/self", file).write_text(text, encoding="ascii")
    die_with_the_parent()
    if child := os.fork():
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        return code if code >= 0 else 128 - code
    die_with_the_parent()
    output = select.poll()
    output.register(1, 0)
    if any(event & select.POLLERR for _, event in output.poll(0)):  # nobody reads: the caller died before the lines above
        raise Refused("no cage, its caller is gone")
    call("mount", None, b"/", None, 0x40000 | 0x4000, None)  # MS_PRIVATE, MS_REC
    call("mount", b"tmpfs", b"/tmp", b"tmpfs", 2 | 4, b"mode=755")  # MS_NOSUID, MS_NODEV
    os.mkdir("/tmp/.old")
    call("pivot_root", b"/tmp", b"/tmp/.old")
    os.chdir("/")
    for folder in (*shown, copy):
        os.makedirs(folder, exist_ok=True)
        bind(os.fsencode("/.old" + folder), os.fsencode(folder))
    call("umount2", b"/.old", 2)  # MNT_DETACH
    os.rmdir("/.old")
    read_only(b"/", 1, 0, 0x8000)  # AT_RECURSIVE
    read_only(os.fsencode(copy), 0, 1, 0)
    os.chdir(copy)
    os.execv(python, [python, str(CLEANERS / name / program)])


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
    return (isinstance(case, dict) and isinstance(case.get("files"), dict)
            and (case["refuses"] is True and "expected" not in case if "refuses" in case
                 else isinstance(case.get("expected"), list) and all(map(one_line, case["expected"])))
            and all(one_line(path) and "\0" not in path and not path.startswith("/") and ".." not in path.split("/")
                    and isinstance(text, str) for path, text in case["files"].items()))


def has_fixer(name):
    """Whether this cleaner has a fix.py."""
    file = CLEANERS / name / "fix.py"
    return os.path.lexists(file) or os.path.lexists(file)  # one failed look is no proof that it is not there


def load_card(name):
    """The card, with its `inputs`, its `ceiling` and its fix cases checked."""
    try:
        card = tomllib.loads((CLEANERS / name / "cleaner.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"cleaners/{name}/cleaner.toml does not exist") from None
    except ValueError as error:
        raise Refused(f"cleaner.toml is not TOML: {error}") from None
    asked = card.setdefault("inputs", [])
    if not isinstance(asked, list) or any(need not in INPUTS for need in asked):
        raise Refused(f"cleaner.toml: `inputs` is a list that takes only {', '.join(INPUTS)}")
    fixer = has_fixer(name)
    if fixer or "ceiling" in card or "fixes" in card:
        import fix
        # As text: `python3 cleaner.py` and fix each have their own copy of Refused.
        if fault := fix.check_card(card, fixer):
            raise Refused(f"cleaner.toml: {fault}")
    return card


def load_cases(card):
    if not isinstance(card.get("problem"), str) or not card["problem"].strip():
        raise Refused("cleaner.toml: write the problem it looks for")
    cases = card.get("cases")
    if not isinstance(cases, dict):
        raise Refused("cleaner.toml: needs a table `cases`")
    if wrong := [case for case, content in cases.items() if not is_case(content)]:
        raise Refused(f"cleaner.toml: case {wrong[0]} needs `expected`, a list of lines of text, or `refuses = true`, "
                      "and `files`, a table from each file's path inside the case to its text")
    if {bool(case["expected"]) for case in cases.values() if "expected" in case} != {True, False}:
        raise Refused("cleaner.toml: needs a case with a problem and a case without one")
    return cases


def run_cases(name):
    """(case, expected lines, lines found) for each planted case, the lines in one order.

    In place of the lines, a refusal is REFUSAL, expected or found, and what stopped a detector is a text.
    """
    for case, content in load_cases(load_card(name)).items():
        with tempfile.TemporaryDirectory() as folder:
            for path, text in content["files"].items():
                file = Path(folder, path)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            refuses = "refuses" in content
            try:
                found = sorted(detect(name, folder, sorted(content["files"])))
            except Refused as error:
                found = REFUSAL if refuses and error.seen else str(error)
        yield case, REFUSAL if refuses else sorted(content["expected"]), found


def every_case(name):
    """run_cases, and then the fix cases of a cleaner that has them."""
    yield from run_cases(name)
    if load_card(name).get("fixes"):
        import fix
        yield from fix.planted(name)


def test(name):
    failed = False
    for case, expected, found in every_case(name):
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


def tracked(repo):
    """Every path git tracks in repo."""
    return checked_paths([p for p in git(repo, "ls-files", "-z").split("\0") if p])


def checked_paths(paths):
    if broken := next((p for p in paths if p.splitlines() != [p]), None):
        raise Refused(f"a tracked file has a line break in its name, so its path cannot be listed: {ascii(broken)}")
    return paths


def is_plain_file(repo, path, handle=False):
    """handle says that repo is the routine's name for an open folder, which is itself a link to that folder."""
    source = repo / path
    try:
        source.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False  # tracked but gone from the working tree
    # A symlink, the file or a folder above it, could lead to what never_read names.
    return source.is_file() and source.resolve() == (repo.resolve() / path if handle else source)


def copy_readable(repo, paths, hidden, folder, handle=False):
    copied = 0
    for path in paths:
        if not hidden(path) and is_plain_file(repo, path, handle):
            Path(folder, path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / path, Path(folder, path))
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
    return checked_paths(paths)


def repo_name(repo, own=None):
    """host/owner/name from the remote, so repos of one name on two hosts differ; else local/ and the folder's name.

    own is the path of the repo when repo is only a name for its open folder.
    """
    try:
        url = git(repo, "remote", "get-url", "origin").strip().rstrip("/").removesuffix(".git")
    except Refused:
        url = ""
    # A user or token in the URL stays out. shortcut: a URL with a port, or an ssh alias for a host, counts as local.
    host, path = r"([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", r"([\w.-]+(?:/[\w.-]+)+)"
    match = (re.fullmatch(rf"(?:https?|ssh|git)://(?:[^/]*@)?{host}/+{path}", url)
             or re.fullmatch(rf"(?:[^/@:]+@)?{host}:/*{path}", url))
    return f"{match[1].lower()}/{match[2]}" if match else "local/" + re.sub(r"[^\w.-]", "-", Path(own or repo).name)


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
    if validate.COMMIT.fullmatch(commit) is None or repo.startswith("local/"):
        return False
    files = [f"cleaners/{name}/{file}" for file in ("cleaner.toml", "detect.py", *["fix.py"] * has_fixer(name))]
    return len(git(ROOT, "ls-files", "--", *files).splitlines()) == len(files)


def github(method, path, token, payload=None, sent=None):
    """The JSON GitHub answers. Raises Undelivered, without the answer's text, on any status but success. sent, when given, is
    called once the request went out."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "cleaners",
               "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"}
    try:
        # http.client follows no redirect, so the token goes to this host alone.
        connection = http.client.HTTPSConnection("api.github.com", timeout=API_TIMEOUT)
        try:
            connection.request(method, path, body=json.dumps(payload).encode() if payload else None, headers=headers)
            if sent:
                sent()
            response = connection.getresponse()
            if response.status != (201 if method == "POST" else 200):
                unsure = ". The issue may already exist" if method == "POST" and response.status >= 500 else ""
                raise Undelivered(f"GitHub answered {method} with status {response.status}{unsure}")
            return json.loads(response.read())
        finally:
            try:
                connection.close()
            except Exception:  # it takes back neither the answer nor what went wrong before
                pass
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        unsure = "; the issue may exist, and the next run looks for it" if method == "POST" else ""
        raise Undelivered(f"no usable answer from GitHub to {method} ({type(error).__name__}){unsure}") from None


def issue_number(issue):
    number = issue.get("number") if isinstance(issue, dict) else None
    if type(number) is not int or number < 1:
        raise Undelivered("GitHub answered with an issue that has no number; if it was just opened, the next run looks for it")
    return number


def check_issue_label(issue, label, url):
    if not label:
        return
    labels = issue.get("labels")
    if not isinstance(labels, list) or not any(isinstance(item, dict) and item.get("name") == label for item in labels):
        raise Undelivered(f"could not confirm the required label on {url}; check the issue before retrying")


def open_issue(name, target, found, commit, rule, transport=None):
    """(URL, True when new) of the one open issue in target that holds found. Raises Refused when there is none."""
    send = transport or github
    slug = re.fullmatch(rf"github\.com/({SLUG})", target)
    if not slug:
        raise Refused("the repo's origin is not a github.com repository, so nothing was sent")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not re.fullmatch(r"[!-~]+", token):  # http.client would print a malformed one in its error
        raise Refused("set GH_TOKEN or GITHUB_TOKEN to a token that may write issues; nothing was sent")
    # In indented code no Markdown, mention or link works. Invisible characters are written as escapes.
    lines = ["    " + "".join(c if c.isprintable() else ascii(c)[1:-1] for c in item) for item in sorted(found)]
    title = f"Cleaner {name}: findings"
    report = f"The cleaner `{name}` found {len(found)}:\n\n" + "\n".join(lines)
    note, label = rule.get("issue_note", "").strip(), rule.get("issue_label")
    body = f"{note}\n\n{report}" if note else report
    if len(body) > ISSUE_LIMIT:
        raise Refused(f"the report takes {len(body)} characters and the limit is {ISSUE_LIMIT}; nothing was sent")
    # Without a ref the list starts at the default branch. A local branch cannot grant itself permission.
    latest = send("GET", f"/repos/{slug[1]}/commits?per_page=1", token)
    if not isinstance(latest, list) or not latest or not isinstance(latest[0], dict) or not latest[0].get("sha"):
        raise Undelivered("GitHub did not identify the default branch tip")
    if latest[0]["sha"] != commit:
        raise Refused("check out the current default branch of the target before reporting")
    path, page = f"/repos/{slug[1]}/issues", 1
    while True:
        issues = send("GET", f"{path}?state=open&per_page=100&page={page}", token)
        if not isinstance(issues, list):
            raise Undelivered("GitHub's list of issues is malformed; nothing was sent")
        for issue in issues:
            number = issue_number(issue)
            if not isinstance(issue.get("title"), str) or not isinstance(issue.get("body", False), (str, type(None))):
                raise Undelivered("GitHub returned an unreadable issue; nothing was sent")
            # GitHub's web editor saves CRLF line ends.
            if "pull_request" in issue or issue.get("title") != title:
                continue
            existing = (issue["body"] or "").replace("\r\n", "\n").strip()
            url = f"https://github.com/{slug[1]}/issues/{number}"
            if existing == body.strip():
                check_issue_label(issue, label, url)
                return url, False
            if existing == report.strip() or existing.endswith("\n\n" + report.strip()):
                raise Refused(f"same findings with a different note at {url}; check the issue before retrying")
        if len(issues) < 100:
            break
        page += 1
    payload = {"title": title, "body": body}
    if label:
        # GitHub can silently drop labels for callers without push access.
        repo = send("GET", f"/repos/{slug[1]}", token)
        permissions = repo.get("permissions") if isinstance(repo, dict) else None
        if not isinstance(permissions, dict) or permissions.get("push") is not True:
            raise Refused("cannot confirm push access for issue labels; nothing was sent")
        current = send("GET", f"/repos/{slug[1]}/labels/{label}", token)
        if not isinstance(current, dict) or current.get("name") != label or current.get("archived_at") is not None:
            raise Refused("cannot confirm an active issue label; nothing was sent")
        payload["labels"] = [label]
    created = send("POST", path, token, payload)
    url = f"https://github.com/{slug[1]}/issues/{issue_number(created)}"
    check_issue_label(created, label, url)
    return url, True


def collect(repo, needs, collected, target=None):
    """(the values, why each section that failed is missing) for repo, once collected has what these inputs name. target as
    run_one takes it."""
    import inputs
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not re.fullmatch(r"[!-~]+", token):
        raise Refused(f"{needs[0]} was not collected: set GH_TOKEN or GITHUB_TOKEN")
    return inputs.collect(target or repo_name(repo), [need.removeprefix("github.") for need in needs], token, collected)


def hand_over(folder, repo, needs, collected, target=None):
    """Write the sections these needs name, and no other, where the detector looks. Raises when one is missing."""
    if collected is None:
        raise Refused("this run collects no inputs")
    try:
        snapshot, missing = collect(repo, needs, collected, target)
        for need in needs:
            if (section := need.removeprefix("github.")) not in snapshot:
                raise Refused(f"{need} was not collected: {missing[section]}")
        mine = {key: value for key, value in snapshot.items() if f"github.{key}" in needs or f"github.{key}" not in INPUTS}
        os.mkdir(Path(folder, INPUT_FOLDER))
        with open(Path(folder, INPUT_FOLDER, "github.json"), "x", encoding="ascii") as handle:
            handle.write(json.dumps(mine))
    except Refused:
        raise
    except Exception as error:  # its text may hold the token
        raise Refused(f"the inputs could not be collected or written ({type(error).__name__})") from None


def has_reserved(names):
    return any(fold(part).casefold() == INPUT_FOLDER for name in names for part in name.split("/"))


def committed_names(repo, commit):
    """Every name in commit, folders too: one that is empty shows in no list of files."""
    return git(repo, "ls-tree", "-rtz", "--name-only", commit).split("\0")


def own_ledger(path, flags):
    """Open a scheduled run's ledger. Raises unless what opened is an ordinary file with this one name."""
    handle = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)  # a pipe must not wait for its reader
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(handle)
        raise Refused("the ledger is not an ordinary file with one name")
    return handle


def run_one(name, repo, hidden, rule, rules, collected=None, transport=None, path=None, begun=None, runs=None,
            commit=None, target=None, admit=None):
    """Run one cleaner in shadow or report and record the run. Returns its ledger entry and the issue's address or None.

    collected is what this run's collector remembers: {} before the first turn. Without it a cleaner whose card names inputs
    ends failed, or blocked when its rules do not list each of them.
    The last seven are for a scheduled run. transport stands in for github. path is the target's own path when repo is only
    the routine's name for its open folder. begun gets the entry once its metadata is valid and before anything is written
    or sent; when it raises, so does this, and nothing was. runs is the routine's name for the open folder of the notes and
    the ledger. There a note whose name is taken raises Occupied, and nothing was written or sent. commit is this program's
    verified revision, and target the enrolled repository as repo_name writes one: neither is then looked up again. admit is
    asked first of all, and a text it gives is why the run ends blocked, with no detector started. A check
    that failed, when it is a scheduled one or its cleaner's card names inputs, sends and reuses nothing, also when it has
    findings.
    """
    scheduled, runs = runs is not None, runs or RUNS
    level = rule["level"]
    problem, found, url = None, [], None
    end = "failed"  # how a run with a problem ends
    needs = None  # what the card names in `inputs`, once it is read
    guard = None  # while the reserved name is checked: the one reason that check fails with, whatever the error
    try:
        if admit and (reason := admit()):
            end = "blocked"
            raise Refused(reason)
        needs = load_card(name)["inputs"]
        if unlisted := validate.unlisted(rule, needs):
            end = "blocked"
            raise Refused(f"{RULES} does not list {', '.join(unlisted)} in cleaners.{name}.inputs")
        cases = list(run_cases(name))
        # What stopped a detector where lines were due is the reason, as it was before a case could expect a refusal.
        if stopped := [lines for _, expected, lines in cases if isinstance(expected, list) and isinstance(lines, str)]:
            raise Refused(stopped[0])
        if wrong := [case for case, expected, lines in cases if lines != expected]:
            raise Refused(f"it fails its own cases ({', '.join(wrong)}); see: python3 cleaner.py test {name}")
        # shortcut: copies every readable file on each run; hand over a git worktree if a repo is too big for that.
        with tempfile.TemporaryDirectory() as folder:
            if level == "report":
                revision = git(repo, "rev-parse", "HEAD").strip()
                if git(repo, "show", f"{revision}:{RULES}").replace("\r\n", "\n") != rules or (repo / RULES).is_symlink():
                    raise Refused("report needs the committed .cleaners.toml")
                paths = copy_commit(repo, revision, hidden, folder)
            else:
                paths = tracked(repo)
                copy_readable(repo, paths, hidden, folder, handle=path is not None)
            guard = "the reserved name could not be checked (%(kind)s)"
            if has_reserved(committed_names(repo, revision) if level == "report" else paths):
                guard = f"the target tracks something named {INPUT_FOLDER}, a name reserved for the collected inputs"
                raise Refused(guard)
            guard = None
            if needs:
                hand_over(folder, repo, needs, collected, target)
            found = detect(name, folder, paths)
    except Exception as error:
        # Every call here can fail as well, so there are few, and none stands outside a `try`.
        if needs is None:  # one more read, only to end this error as this kind of cleaner does
            try:
                needs = load_card(name)["inputs"]
            except Exception:
                pass
        if not (needs or guard):
            try:
                raise
            except (Refused, OSError):  # the ones a cleaner without inputs ends with; any other leaves
                pass
        kind, text = error.__class__.__name__, f"{error}"
        if needs:
            try:
                if any(token and token in text for token in map(os.environ.get, ("GH_TOKEN", "GITHUB_TOKEN"))):
                    text = kind
            except Exception as unchecked:  # neither text is known to be free of the token
                text = unchecked.__class__.__name__
        # An error without a text is a failure too, unless the card could be read and names no input.
        problem = guard % {"kind": kind} if guard else text or (kind if scheduled or needs != [] else "")
    now, target, commit = datetime.now().astimezone(), target or repo_name(repo, path), commit or version()
    entry = {"ts": now.isoformat(timespec="seconds"), "cleaner": name, "repo": target, "version": commit, "level": level,
             "outcome": end if problem else "reported" if found else "noop", "cost_usd": 0,
             "evidence": is_evidence(name, target, commit)}
    # Check the metadata before any publication, then validate the final outcome before appending it.
    if errors := validate.check_ledger(json.dumps(entry)):
        raise Refused(f"the ledger line is invalid: {errors}")
    if begun:
        begun(entry)
    runs.mkdir(exist_ok=True)
    if found:
        # Only owner and name: a whole address can make a file name the disk refuses.
        notes = runs / f"{now:%Y%m%dT%H%M%S%f}-{'-'.join(target.split('/')[-2:])}-{name}.txt"
        try:
            with open(notes, "x" if scheduled else "w", encoding="utf-8", errors="surrogateescape") as handle:
                handle.write("\n".join(found) + "\n")
        except FileExistsError:
            raise Occupied(f"{notes} is taken") from None
        print(f"{name}: {'would report' if level == 'shadow' else 'found'} {len(found)}, noted in {notes}")
        for item in found:
            print("  " + item.encode("utf-8", "replace").decode("utf-8"))
        if needs and problem:
            print(f"{name}: FAILED, {problem}")
        elif level == "report" and not (scheduled and problem):
            try:
                url, is_new = open_issue(name, target, found, revision, rule, *([transport] if transport else []))
                print(f"{name}: {'opened' if is_new else 'already reported in'} {url}")
            except Refused as error:
                problem, entry["outcome"] = str(error), "failed" if isinstance(error, Undelivered) else "blocked"
                print(f"{name}: {entry['outcome'].upper()}, {problem}")
            entry["ts"] = datetime.now().astimezone().isoformat(timespec="seconds")
    else:
        print(f"{name}: {f'{end.upper()}, {problem}' if problem else 'nothing to do'}")
    if not entry["evidence"]:
        prefix = "a test run, " if level == "shadow" else ""
        print(f"{name}: {prefix}no evidence for a higher level: that takes a committed cleaner, with nothing changed or "
              "new in this folder, and a repo with a remote address")
    line = json.dumps(entry)
    if errors := validate.check_ledger(line):
        raise Refused(f"the ledger line is invalid: {errors}")
    with open(runs / "ledger.jsonl", "a", encoding="utf-8", opener=own_ledger if scheduled else None) as handle:
        handle.write(line + "\n")
    return entry, url


def refuse_temp_inside(repo):
    """Settle the temp folder for this process. Raises Refused, before any write, when it would be inside repo."""
    # tempfile tests a folder by writing in it, and its last resort is the current folder, which may be the target.
    with contextlib.chdir(ROOT):
        for name in ("TMPDIR", "TEMP", "TMP"):
            if (value := os.environ.get(name)) and Path(value).resolve().is_relative_to(repo):
                raise Refused(f"{name} points inside {repo}, where a run may not write; set it to a folder outside")
        tempfile.tempdir = os.path.abspath(tempfile.gettempdir())  # tempfile keeps "." as it is


def target_repo(target):
    root = git(target, "rev-parse", "--show-toplevel").removesuffix("\n")
    if root.splitlines() != [root]:
        raise Refused("the repository root has a line break in its name")
    repo = Path(root).resolve()
    if ROOT.is_relative_to(repo):
        raise Refused(f"keep this tool outside {repo}: a run writes its notes beside the tool")
    return repo


def summarize(paths):
    """What the names of a repo's tracked files say about it, as text. Raises Refused when no cleaner could run there."""
    hidden = never_read_filter(NEVER_READ)
    seen, excluded = [], []
    for path in paths:
        (excluded if hidden(path) else seen).append(path)
    markdown = sum(p.endswith(".md") for p in seen)  # the names docs-refs reads
    if not markdown:
        raise Refused("the repo has no tracked .md file a cleaner may read, so there is nothing to set up")
    languages = Counter(LANGUAGES[end] for p in seen if (end := os.path.splitext(p)[1].lower()) in LANGUAGES)
    names = {p.rsplit("/", 1)[-1] for p in seen}
    checks = {tool for pattern, tool in DOCS_CHECKS.items() if any(fnmatchcase(name, pattern) for name in names)}
    private = [glob for glob in NEVER_READ if excluded and any(map(never_read_filter([glob]), excluded))]
    return "\n".join((
        f"Markdown files: {markdown}",
        "Languages: " + (", ".join(f"{name} ({count})" for name, count in languages.most_common()) or "none known"),
        "Docs checks: " + (", ".join(sorted(checks)) or "none known"),
        f"Excluded files: {len(excluded)}" + (f", matched by {', '.join(private)}" if private else "")))


def ask(prompt):
    try:
        return input(prompt).strip()
    except KeyboardInterrupt:
        raise EOFError from None


def choose_rules(summary):
    print(summary)
    print("Recommended: docs-refs (shadow, read-only).")
    choice = ask("Allow which providers to read this repo: claude, codex or both? (blank skips) ").lower()
    if not choice:
        print("Cancelled, nothing was written.")
        return None
    if choice not in PROVIDER_CHOICES:
        raise Refused(f"the providers must be one of: {', '.join(PROVIDER_CHOICES)}")
    # A JSON list of plain text is a TOML list too.
    text = (f"[privacy]\nproviders = {json.dumps(PROVIDER_CHOICES[choice])}\nnever_read = {json.dumps(NEVER_READ)}\n\n"
            '[cleaners.docs-refs]\nenabled = true\nlevel = "shadow"\n')
    if errors := validate.check_rules(tomllib.loads(text)):
        raise Refused(f"{RULES} would be invalid:\n  " + "\n  ".join(errors))
    print(f"\n{text}")
    return text


def init(target):
    """Write a first rules file in target only after an explicit provider choice."""
    repo = target_repo(target)
    file = repo / RULES
    # Keep the write anchored to this directory even if the path changes while waiting for input.
    if os.open not in os.supports_dir_fd:
        raise Refused("local init needs directory-relative file creation. Use init --pr or create the rules by hand.")
    directory = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        paths = tracked(repo)
        if RULES in paths or os.path.lexists(file):
            raise Refused(f"{repo} already has a {RULES}, in git or in the folder; init never replaces one")
        hidden = never_read_filter(NEVER_READ)
        names = []
        for path in sorted(set(paths)):
            if hidden(path):
                names.append(path)  # count exclusions without accessing the files behind them
            elif is_plain_file(repo, path):
                if not os.access(repo / path, os.R_OK):
                    raise Refused(f"cannot read a tracked file: {ascii(path)}")
                names.append(path)
        print(f"Preparing {file}")
        text = choose_rules(summarize(names))
        if not text:
            return
        if not os.path.samestat(repo.stat(), os.fstat(directory)):
            raise Refused("the repository changed during setup")
        with open(RULES, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, dir_fd=directory)) as handle:
            handle.write(text)
    except FileExistsError:
        raise Refused(f"{file} appeared meanwhile; init never replaces one") from None
    finally:
        os.close(directory)
    print(f"Created {file}. Review and commit it, then: python3 cleaner.py run <repo>")


def onboard(repos):
    import onboarding

    ok = True
    found = False
    for repo in repos:
        name = repo["full_name"]
        found = True
        print(f"\n{name}")
        try:
            snapshot = onboarding.snapshot(repo)
            if snapshot is None:
                print(f"Skipped: already has {RULES}.")
                continue
            sha, paths = snapshot
            paths = checked_paths(paths)
            try:
                summary = summarize(paths)
            except Refused as error:
                print(f"Skipped: {error}")
                continue
            text = choose_rules(summary)
            if text and ask(f"Type {name} to create a branch and open a PR, or Enter to skip: ") == name:
                onboarding.propose(repo, sha, text)
            elif text:
                print("Skipped, nothing was written.")
        except EOFError:
            print("Cancelled.")
            return ok
        except (Refused, OSError) as error:
            print(f"{name}: {error}", file=sys.stderr)
            ok = False
    if not found:
        print("No writable repositories found for this owner.")
    return ok


def run(target):
    repo = target_repo(target)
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
    ok, collected = True, {}
    for name, rule in enabled.items():
        level = rule["level"]
        if level not in ("shadow", "report"):
            print(f"{name}: REFUSED, this version runs only the levels shadow and report, not {level}")
            ok = False
        elif level == "report" and not rule.get("outputs", {}).get("issue"):
            print(f"{name}: REFUSED, the level report needs outputs.issue of 1 or more in .cleaners.toml")
            ok = False
        else:
            ok &= run_one(name, repo, hidden, rule, source, collected)[0]["outcome"] not in ("blocked", "failed")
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
            case ["init", target]:
                init(target)
                return 0
            case ["init", target, "--pr"]:
                import onboarding
                name = repo_name(target_repo(target))
                if not re.fullmatch(r"github[.]com/[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", name) or name.endswith(("/.", "/..")):
                    raise Refused("init --pr needs a github.com origin")
                repo = onboarding.request("GET", "/repos/" + name.removeprefix("github.com/"))
                return 0 if onboard([repo]) else 1
            case ["onboard", "--owner", owner]:
                import onboarding
                return 0 if onboard(onboarding.repositories(owner)) else 1
            case ["run", target]:
                return 0 if run(target) else 1
            case ["caged", name]:  # private: how detect starts a detector while CAGED
                try:
                    return caged(name)
                except Exception as error:  # a cancellation would pass for a finding, and one line for a refusal
                    print("the cage failed", error.__class__.__name__, error, sep="\n", file=sys.stderr)
                    return 1
    except EOFError:
        print("Cancelled.")
        return 0
    except (Refused, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
