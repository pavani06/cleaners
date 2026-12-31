"""Turn one finding into a change: what a fixer may touch, how it is started, and the second look at its answer.

This is the engine's module. A cleaner's own fixer is cleaners/<id>/fix.py, a program that _start runs in a process of its own
and nothing imports. It gets one JSON object on stdin and prints one: the whole new text of files, or why it abstains. Nothing
it does to its own copy counts.

For the caller, one run at `propose`:
1. `with opened(...) as run` holds the order from the gates to the detector. It raises Blocked where a gate refuses the run,
   and any other error where the run failed. run.found is every line the detector printed.
2. propose(run, findings, starting, judged) tries the findings it is given, one after the other, and returns an End.
Every text of an End, and of an error raised here, is for the owner's machine alone: it may hold text of the target.
"""
import contextlib
import json
import os
import posixpath
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import typing
import unicodedata
from collections import Counter
from pathlib import Path

import cleaner

LEVELS = cleaner.validate.LEVELS
LIMIT = 1_000_000  # bytes one answer may take
ABSTAINS = cleaner.Refused("an abstention")  # as cleaner.REFUSAL: it prints as its words, and no text of an error equals it
CAGE_FAILED = 125  # how a cage ends that failed itself; any other code but 0 is the fixer's
# How a caged fixer starts: as `cleaner.py caged` does for a detector, but any error of the cage ends with that code.
CAGE = f"""import sys
code = {CAGE_FAILED}
try:
    sys.path.insert(0, sys.argv[1])
    import cleaner
    code = cleaner.caged(sys.argv[2], "fix.py")
except BaseException as error:
    print(error, file=sys.stderr)
finally:
    try:
        sys.exit(code)
    except Exception:
        sys.exit({CAGE_FAILED})
"""
FORBIDDEN = "the fixer named a path that the rules do not let it write"
# <path>:<number>: at the start of a line. A ": " ends the path, so "a.md: at 10:30: x" has no line number.
NUMBERED = re.compile(r"(?:(?!: ).)+?:[0-9]+:")


class Blocked(cleaner.Refused):
    """A gate refused the run, so it ends blocked."""


class Failed(cleaner.Refused):
    """The fixer gave no answer that can be used.

    _start and _answer return it. Raised there it would be an error of the engine, as one of any other class is.
    """


class Rights(typing.NamedTuple):
    allow: list  # as the rules have it, for the fixer
    may: typing.Callable  # whether a fixer may name this path
    protected: typing.Callable
    hidden: typing.Callable


class Run(typing.NamedTuple):
    name: str
    rights: Rights
    commit: str
    folder: str  # a clean copy that no program is started in
    paths: list  # what the detector gets on stdin
    modes: dict  # the mode of each regular file of the commit that is not hidden
    found: list  # the lines of the first look, sorted


class File(typing.NamedTuple):
    data: bytes
    mode: str
    protected: bool


class Change(typing.NamedTuple):
    finding: str
    commit: str
    files: dict  # path: File
    before: list  # the detector's lines without the change
    after: list  # and with it


class End(typing.NamedTuple):
    state: str  # change, abstained, failed, or blocked: the last only for a forbidden answer
    reason: str
    change: Change | None
    abstained: list  # (finding, reason) of each abstention, in the order they were tried


def plain(path):
    return path == posixpath.normpath(path) and path not in (".", "..") and not path.startswith(("/", "../"))


def readable(glob):
    """Whether the engine can read this glob of `paths`: plain names with * and ?, and ** in the place of whole names."""
    return (isinstance(glob, str) and cleaner.validate.never_read_glob(glob) and plain(glob)
            and all(name == "**" or "**" not in name for name in glob.split("/")))


def loose(text):
    """text as what refuses or protects compares it. fold keeps some pairs apart that a disk may not, as ß and ss."""
    return unicodedata.normalize("NFC", cleaner.fold(text).casefold())


def covers(globs, loosely=False):
    """A test that is true for a plain path that one of these globs covers whole, from the root."""
    # What protects compares three ways and any is enough: lower keeps ? one letter for every letter there is, fold joins the
    # encodings of an accent, and loose joins what may be one letter or two.
    forms = (str.lower, cleaner.fold, loose) if loosely else (str,)

    def pattern(glob):
        *folders, last = ["**" if name == "**" else "".join({"*": "[^/]*", "?": "[^/]"}.get(c) or re.escape(c) for c in name)
                          for name in glob.split("/")]
        return re.compile("".join("(?:[^/]+/)*" if name == "**" else name + "/" for name in folders)
                          + (".+" if last == "**" else last), re.DOTALL)
    tests = [(form, pattern(form(glob))) for form in forms for glob in globs]
    return lambda path: any(one.fullmatch(form(path)) for form, one in tests)


def rights(paths, never_read=()):
    """What the table `paths` of the rules allows. Raises Blocked when it cannot be read or allows nothing."""
    allow, guarded = paths.get("allow", []), paths.get("protected", [])
    if wrong := [glob for glob in (*allow, *guarded) if not readable(glob)]:
        raise Blocked(f"{cleaner.RULES}: paths does not take {wrong[0]!r}; use names from the root with *, ? and a whole **")
    if not allow:
        raise Blocked(f"{cleaner.RULES} has no paths.allow, so a fixer may write nothing")
    allowed, hidden = covers(allow), cleaner.never_read_filter([*never_read, *cleaner.NEVER_READ])

    def may(path):
        return bool(plain(path) and allowed(path) and not hidden(path) and loose(path) != cleaner.RULES
                    and loose(path.split("/")[0]) != ".github")
    return Rights(allow, may, covers(guarded, loosely=True), hidden)


def check_card(card, fixer):
    """What is wrong with a card's `ceiling` and `fixes`, or None. fixer says whether the cleaner has a fix.py."""
    ceiling, fixes, cases = card.get("ceiling", "report"), card.get("fixes", {}), card.get("cases")
    if ceiling not in LEVELS[1:]:
        return f"`ceiling` is one of {', '.join(LEVELS[1:])}"
    if not isinstance(fixes, dict):
        return "`fixes` is a table of cases"
    for name, case in fixes.items():
        one = isinstance(case, dict) and case.keys() - {"files", "finding", "allow"}
        if not (one in ({"expected_files"}, {"abstains"}) and len(case) == 4
                and cleaner.is_case({"files": case["files"], "expected": [case["finding"]]})
                and isinstance(case["allow"], list) and case["allow"] and all(map(readable, case["allow"]))
                and (case["abstains"] is True if "abstains" in case else case["expected_files"]
                     and cleaner.is_case({"files": case["expected_files"], "expected": []}))):
            return (f"fix case {name} needs `files`, `finding`, one line, `allow`, a list of path globs, and either "
                    "`expected_files`, a table from path to text, or `abstains = true`")
    if fixes and not fixer:
        return "has fix cases and no fix.py"
    if fixer and {"abstains" in case for case in fixes.values()} != {True, False}:
        return "a fix.py needs a fix case with `expected_files` and one with `abstains`"
    if ceiling != "report":
        lines = [line for case in (cases.values() if isinstance(cases, dict) else ()) if cleaner.is_case(case)
                 for line in case.get("expected", ())] + [case["finding"] for case in fixes.values()]
        if wrong := [line for line in lines if NUMBERED.match(line)]:
            return f"a cleaner with a ceiling above report prints no line number: {wrong[0]!r}"


def planted(name):
    """(case, what it expects, what came) for each fix case, judged as on a target at `propose`."""
    for case, content in cleaner.load_card(name).get("fixes", {}).items():
        able, finding = rights({"allow": content["allow"]}), content["finding"]
        with tempfile.TemporaryDirectory() as folder:
            shown = {path: text.encode() for path, text in content["files"].items() if not able.hidden(path)}
            _write(folder, shown)
            paths = [path for path in sorted(content["files"]) if not cleaner.has_reserved([path])]  # its commit
            run = Run(name, able, "", folder, paths, {path: "100644" for path in paths if path in shown}, [])
            try:
                run = _first(run)
                end = propose(run, [finding], lambda: None, lambda forbidden: None) if finding in run.found else None
            except cleaner.Refused as error:
                came = str(error)
            else:
                came = ("the detector does not print the finding" if end is None else ABSTAINS if end.state == "abstained"
                        else {path: file.data.decode() for path, file in end.change.files.items()} if end.change
                        else f"{end.state}: {end.reason}")
        yield f"fixes.{case}", content.get("expected_files", ABSTAINS), came


@contextlib.contextmanager
def opened(name, rules, repo, commit, collected=None, target=None):
    """The gates, the planted runs and the first look at this commit, in that order. Gives the Run.

    rules are the whole parsed rules, already valid. collected and target are what cleaner.hand_over takes.
    """
    card, rule = cleaner.load_card(name), rules["cleaners"][name]
    if LEVELS.index(card.get("ceiling", "report")) < LEVELS.index(rule["level"]):
        raise Blocked(f"the card's ceiling does not reach {rule['level']}")
    if not card.get("fixes"):
        raise Blocked("the cleaner has no fixer")
    if unlisted := cleaner.validate.unlisted(rule, card["inputs"]):
        raise Blocked(f"{cleaner.RULES} does not list {', '.join(unlisted)} in cleaners.{name}.inputs")
    able = rights(rules.get("paths", {}), rules["privacy"].get("never_read", []))
    for cases in (cleaner.run_cases, planted):
        if wrong := [case for case, expected, came in cases(name) if came != expected]:
            raise cleaner.Refused(f"it fails its own cases ({', '.join(wrong)}); see: python3 cleaner.py test {name}")
    with tempfile.TemporaryDirectory() as folder:
        paths = cleaner.copy_commit(repo, commit, able.hidden, folder)
        if cleaner.has_reserved(cleaner.committed_names(repo, commit)):
            raise cleaner.Refused(f"the target tracks something named {cleaner.INPUT_FOLDER}, a name reserved for the "
                                  "collected inputs")
        modes = {path: info.split()[0] for info, path in
                 (item.split("\t", 1) for item in cleaner.git(repo, "ls-tree", "-rz", commit).split("\0") if item)}
        if card["inputs"]:  # once, in the clean copy, so that every look has the same bytes
            cleaner.hand_over(folder, repo, card["inputs"], collected, target)
        yield _first(Run(name, able, commit, folder, paths, {path: mode for path, mode in modes.items() if mode in (
            "100644", "100755") and not able.hidden(path)}, []))


def _write(folder, files):
    for path, data in files.items():
        file = Path(folder, path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)


@contextlib.contextmanager
def _copy(run, files):
    """A copy of the clean one, for one program, with these bytes in the place of what it has."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(run.folder, folder, dirs_exist_ok=True)
        _write(folder, files)
        yield folder


def look(run, files={}):
    """What the detector prints for the commit with these new bytes, sorted."""
    with _copy(run, files) as folder:
        return sorted(cleaner.detect(run.name, folder, run.paths))


def _first(run):
    """run with what its first look found, which may hold no line number."""
    found = look(run)
    if any(map(NUMBERED.match, found)):
        raise cleaner.Refused("the detector prints a line number, so the owner's no to a finding could be lost")
    return run._replace(found=found)


def _start(name, folder, asked):
    """The bytes this cleaner's fixer prints, or a Failed when it is known that the fixer did not end well. Any error is the
    engine's."""
    command = (["-P", "-c", CAGE, str(cleaner.ROOT), name] if cleaner.CAGED  # -P: no module comes from the target's copy
               else [str(cleaner.CLEANERS / name / "fix.py")])
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}  # as detect gives
    late, said = Failed(f"the fixer took more than {cleaner.TIMEOUT} seconds"), bytearray()
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as told:
        given.write(json.dumps(asked).encode())
        given.seek(0)
        until = time.monotonic() + cleaner.TIMEOUT
        with subprocess.Popen([sys.executable, *command], cwd=folder, env=env, stdin=given, stdout=subprocess.PIPE,
                              stderr=told) as fixer:
            try:
                cleaner.surely(fixer)
                while True:
                    left = until - time.monotonic()
                    if left <= 0 or not select.select([fixer.stdout], [], [], left)[0]:
                        return late
                    if not (part := os.read(fixer.stdout.fileno(), 65536)):
                        break
                    said += part
                    if len(said) > LIMIT:
                        return Failed(f"the fixer printed more than {LIMIT} bytes")
                left = max(0, until - time.monotonic())
                try:
                    fixer.wait(left)
                except subprocess.TimeoutExpired:
                    if time.monotonic() < until:  # only the clock says that the fixer is late
                        raise
                    return late
            finally:
                try:
                    fixer.kill()
                except Exception:  # once more, because the wait at the end of `with` has no limit
                    fixer.kill()
                    raise
        if code := fixer.returncode:
            told.seek(max(0, told.seek(0, os.SEEK_END) - 2000))
            words = told.read().decode("utf-8", "replace").strip()
            if cleaner.CAGED and (code == CAGE_FAILED or code < 0):  # below 0 a signal ended the cage itself
                raise cleaner.Refused(f"the fixer's cage ended with {code}: {words}")
            return Failed(f"the fixer ended with {code}: {words}")
    return bytes(said)


def _parsed(said):
    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a key given twice")
        return dict(pairs)
    answer = json.loads(said.decode("utf-8"), object_pairs_hook=once)
    json.dumps(answer, ensure_ascii=False).encode("utf-8")  # raises on a lone surrogate, which is no text
    return answer


def _answer(said):
    """The files by path, or the reason of an abstention as text, or a Failed when said is neither of the two."""
    try:
        answer = _parsed(said)
    except (ValueError, RecursionError):
        try:
            _parsed(said)
        except (ValueError, RecursionError) as error:
            return Failed(f"the fixer's answer is not one JSON object ({type(error).__name__})")
        raise  # the same bytes can be read, so the engine failed and not the fixer
    if isinstance(answer, dict) and len(answer) == 1:
        files = answer.get("files")
        if isinstance(files, dict) and files and all(isinstance(text, str) for text in files.values()):
            return files
        if cleaner.one_line(answer.get("abstain")):
            return answer["abstain"]
    return Failed("the fixer's answer is neither files with their text nor one line that says why it abstains")


def propose(run, findings, starting, judged):
    """Try these findings of run.found in sorted order until one gives a change. Returns an End, also after an error.

    starting() is called just before each start of the fixer; when it raises, no fixer starts. judged(forbidden) is called once
    the paths of the answer are judged, or once the fixer itself failed. After any other error it is not called.
    """
    abstained, state, reason, change = [], "failed", "", None
    try:
        for finding in sorted(set(findings)):
            with _copy(run, {}) as folder:
                starting()
                said = _start(run.name, folder, {"finding": finding, "allow": run.rights.allow})
            answer = said if isinstance(said, Failed) else _answer(said)
            if isinstance(answer, Failed):
                judged(False)
                raise answer
            if isinstance(answer, dict) and not all([run.rights.may(path) for path in answer]):
                state, reason = "blocked", FORBIDDEN  # from here on, whatever becomes of its record
                judged(True)
                break
            judged(False)
            if isinstance(answer, dict):
                change = _change(run, finding, answer)
                state = "change"
                break
            abstained.append((finding, answer))
        else:
            state = "abstained"
    except Exception as error:  # no call here: it would be outside every guard
        if state == "failed":
            reason = f"{error}" or error.__class__.__name__
    try:
        return End(state, reason, change, abstained)
    except Exception:  # the end is known, so it is only told once more
        return End(state, reason, change, abstained)


def _change(run, finding, answer):
    files = {}
    for path, text in answer.items():
        if path not in run.modes:
            raise Failed("the fixer named a path that is no regular file of the commit")
        old, new = Path(run.folder, path).read_bytes(), text.encode()
        try:
            old.decode("utf-8")
        except UnicodeDecodeError:
            raise Failed("the fixer named a file that is not UTF-8") from None
        if new == old:
            raise Failed("the fixer gave a file the text it already has")
        files[path] = File(new, run.modes[path], run.rights.protected(path))
    after = look(run, {path: file.data for path, file in files.items()})
    if finding in after:
        raise Failed("the finding is still there after the change")
    if Counter(after) - Counter(run.found):
        raise Failed("the change brings a new finding")
    return Change(finding, run.commit, files, run.found, after)
