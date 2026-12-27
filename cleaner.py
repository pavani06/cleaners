#!/usr/bin/env python3
"""Make, test and run cleaners.

    python3 cleaner.py new <id>        start a cleaner in cleaners/<id>/
    python3 cleaner.py test [<id>]     run the planted cases of one cleaner, or of all
    python3 cleaner.py run <repo>      run the cleaners a repo's .cleaners.toml enables, in shadow

A shadow run writes nothing in the target repo: its notes and its ledger line go to runs/ here.
Exit 0 when everything ran, 1 when something failed or was refused, 2 on wrong usage.
"""
import contextlib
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


def git(repo, *args):
    # A GIT_* setting of the person's shell can point git at another repo; optional locks would write in the target's .git.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_OPTIONAL_LOCKS": "0"}
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="surrogateescape", env=env)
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


def load_cases(name):
    try:
        card = tomllib.loads((CLEANERS / name / "cleaner.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"cleaners/{name}/cleaner.toml does not exist") from None
    except ValueError as error:
        raise Refused(f"cleaner.toml is not TOML: {error}") from None
    if not validate._text(card.get("problem")):
        raise Refused("cleaner.toml: write the problem it looks for")
    cases = card.get("cases")
    if not isinstance(cases, dict) or not all(
            isinstance(c, dict) and isinstance(c.get("expected"), list) and isinstance(c.get("files"), dict)
            for c in cases.values()):
        raise Refused("cleaner.toml: each case needs a list `expected` and a table `files`")
    if {bool(case["expected"]) for case in cases.values()} != {True, False}:
        raise Refused("cleaner.toml: needs a case with a problem and a case without one")
    return cases


def test(name):
    failed = False
    for case, content in load_cases(name).items():
        with tempfile.TemporaryDirectory() as folder:
            for path, text in content["files"].items():
                file = Path(folder, path)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            found = detect(name, folder, sorted(content["files"]))
        ok = sorted(found) == sorted(content["expected"])
        failed |= not ok
        print(f"{name} / {case}: {'ok' if ok else 'FAILED'}")
        if not ok:
            print(f"  expected: {content['expected']}\n  found:    {found}")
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
        glob = glob.removeprefix("./").strip("/")
        if glob in ("", ".") or re.search(r"[\[\]{}\\|]|[@+?*!]\(|^!", glob):
            raise Refused(f".cleaners.toml: never_read does not take {glob!r}; use names with *, ** and ?")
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


def repo_name(repo):
    try:
        url = git(repo, "remote", "get-url", "origin").strip()
    except Refused:
        url = ""
    match = re.search(r"([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    return match[1] if match else "local/" + re.sub(r"[^\w.-]", "-", repo.name)


def version():
    if not (ROOT / ".git").exists():
        return "unknown"  # a downloaded archive has no git history
    try:
        # Not `describe --dirty`: it rewrites .git/index here. Untracked files count: a new cleaner is one.
        changed = git(ROOT, "status", "--porcelain", "--untracked-files=normal")
        return git(ROOT, "rev-parse", "HEAD").strip() + ("-dirty" if changed else "")
    except Refused:
        return "unknown"


def shadow(name, repo, hidden):
    """Run one cleaner in shadow and record the run. True when it could check."""
    problem, found = None, []
    try:
        load_cases(name)
        # shortcut: copies every readable file on each run; hand over a git worktree if a repo is too big for that.
        with tempfile.TemporaryDirectory() as folder:
            paths = [p for p in git(repo, "ls-files", "-z").split("\0") if p]
            copy_readable(repo, paths, hidden, folder)
            found = detect(name, folder, paths)
    except (Refused, OSError) as error:
        problem = str(error)
    now = datetime.now().astimezone()
    entry = {"ts": now.isoformat(timespec="seconds"), "cleaner": name, "repo": repo_name(repo), "version": version(),
             "level": "shadow", "outcome": "failed" if problem else "reported" if found else "noop", "cost_usd": 0}
    line = json.dumps(entry)
    if errors := validate.check_ledger(line):
        raise Refused(f"the ledger line is invalid: {errors}")
    RUNS.mkdir(exist_ok=True)
    if found:
        notes = RUNS / f"{now:%Y%m%dT%H%M%S%f}-{entry['repo'].replace('/', '-')}-{name}.txt"
        notes.write_text("\n".join(found) + "\n", encoding="utf-8", errors="surrogateescape")
        print(f"{name}: would report {len(found)}, noted in {notes}")
        for item in found:
            print("  " + item.encode("utf-8", "replace").decode("utf-8"))
    else:
        print(f"{name}: {'FAILED, ' + problem if problem else 'nothing to do'}")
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
        rules = tomllib.loads((repo / ".cleaners.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"{repo} has no .cleaners.toml, so no cleaner may run there") from None
    except ValueError as error:
        raise Refused(f".cleaners.toml is not TOML: {error}") from None
    if errors := validate.check_rules(rules):
        raise Refused(".cleaners.toml is invalid:\n  " + "\n  ".join(errors))
    hidden = never_read_filter(rules["privacy"].get("never_read", []))
    enabled = {name: c["level"] for name, c in rules.get("cleaners", {}).items() if c["enabled"]}
    if not enabled:
        print("No cleaner is enabled in .cleaners.toml.")
    ok = True
    for name, level in enabled.items():
        if level != "shadow":
            print(f"{name}: REFUSED, this version runs only the level shadow, not {level}")
            ok = False
        else:
            ok &= shadow(name, repo, hidden)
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
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
