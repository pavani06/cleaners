#!/usr/bin/env python3
"""Make, test and run cleaners.

    python3 cleaner.py new <id>        start a cleaner in cleaners/<id>/
    python3 cleaner.py test [<id>]     run the planted cases of one cleaner, or of all
    python3 cleaner.py init <repo>     write a first .cleaners.toml in a repo, asking which providers may read it
    python3 cleaner.py init <repo> --pr   propose rules for the GitHub origin instead of writing locally
    python3 cleaner.py onboard --owner <name>   review GitHub repositories and open selected configuration PRs
    python3 cleaner.py run <repo>      run the cleaners a repo's .cleaners.toml enables, in shadow

A shadow run writes nothing in the target repo: its notes and its ledger line go to runs/ here.
Exit 0 when everything ran or you cancelled setup, 1 when something failed or was refused, 2 on wrong usage.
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
TIMEOUT = 300  # seconds one detector may take
RULES = ".cleaners.toml"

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


def git(repo, *args):
    # A GIT_* setting of the person's shell can point git at another repo; optional locks would write in the target's .git.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_OPTIONAL_LOCKS": "0"}
    # Text mode translates carriage returns, which can silently select a different repository.
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env)
    if done.returncode:
        raise Refused(os.fsdecode(done.stderr).strip() or f"git ended with {done.returncode}")
    return os.fsdecode(done.stdout)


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


def tracked(repo):
    """Every path git tracks in repo."""
    return checked_paths([p for p in git(repo, "ls-files", "-z").split("\0") if p])


def checked_paths(paths):
    if broken := next((p for p in paths if p.splitlines() != [p]), None):
        raise Refused(f"a tracked file has a line break in its name, so its path cannot be listed: {ascii(broken)}")
    return paths


def is_plain_file(repo, path):
    source = repo / path
    try:
        source.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False  # tracked but gone from the working tree
    # A symlink, the file or a folder above it, could lead to what never_read names.
    return source.is_file() and source.resolve() == source


def copy_readable(repo, paths, hidden, folder):
    copied = 0
    for path in paths:
        if not hidden(path) and is_plain_file(repo, path):
            Path(folder, path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / path, Path(folder, path))
            copied += 1
    if not copied:
        raise Refused("the repo has no tracked file it may read")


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


def shadow(name, repo, hidden):
    """Run one cleaner in shadow and record the run. True when it could check."""
    problem, found = None, []
    try:
        if wrong := [case for case, expected, found in run_cases(name) if found != expected]:
            raise Refused(f"it fails its own cases ({', '.join(wrong)}); see: python3 cleaner.py test {name}")
        # shortcut: copies every readable file on each run; hand over a git worktree if a repo is too big for that.
        with tempfile.TemporaryDirectory() as folder:
            paths = tracked(repo)
            copy_readable(repo, paths, hidden, folder)
            found = detect(name, folder, paths)
    except (Refused, OSError) as error:
        problem = str(error)
    now, target, commit = datetime.now().astimezone(), repo_name(repo), version()
    entry = {"ts": now.isoformat(timespec="seconds"), "cleaner": name, "repo": target, "version": commit, "level": "shadow",
             "outcome": "failed" if problem else "reported" if found else "noop", "cost_usd": 0,
             "evidence": is_evidence(name, target, commit)}
    line = json.dumps(entry)
    if errors := validate.check_ledger(line):
        raise Refused(f"the ledger line is invalid: {errors}")
    RUNS.mkdir(exist_ok=True)
    if found:
        # Only owner and name: a whole address can make a file name the disk refuses.
        notes = RUNS / f"{now:%Y%m%dT%H%M%S%f}-{'-'.join(target.split('/')[-2:])}-{name}.txt"
        notes.write_text("\n".join(found) + "\n", encoding="utf-8", errors="surrogateescape")
        print(f"{name}: would report {len(found)}, noted in {notes}")
        for item in found:
            print("  " + item.encode("utf-8", "replace").decode("utf-8"))
    else:
        print(f"{name}: {'FAILED, ' + problem if problem else 'nothing to do'}")
    if not entry["evidence"]:
        print(f"{name}: a test run, no evidence for a higher level: that takes a committed cleaner, with nothing changed or "
              "new in this folder, and a repo with a remote address")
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
