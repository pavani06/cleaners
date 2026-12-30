"""Turn one finding into a change: what a fixer may touch, how it is started, and the second look at its answer.

This is the engine's module. A cleaner's own fixer is cleaners/<id>/fix.py, a program that _start runs in a process of its own
and nothing imports. It gets one JSON object on stdin and prints one: the whole new text of files, or why it abstains. Nothing
it does to its own copy counts.
"""
import json
import os
import posixpath
import re
import select
import subprocess
import sys
import tempfile
import time
import typing
import unicodedata

import cleaner

LEVELS = cleaner.validate.LEVELS
LIMIT = 1_000_000  # bytes one answer may take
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
# <path>:<number>: at the start of a line. A ": " ends the path, so "a.md: at 10:30: x" has no line number.
NUMBERED = re.compile(r"(?:(?!: ).)+?:[0-9]+:")


class Blocked(cleaner.Refused):
    """A gate refused the run, so it ends blocked."""


class Failed(cleaner.Refused):
    """The fixer gave no answer that can be used."""


class Rights(typing.NamedTuple):
    allow: list  # as the rules have it, for the fixer
    may: typing.Callable  # whether a fixer may name this path
    protected: typing.Callable
    hidden: typing.Callable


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


def _start(name, folder, asked):
    """The bytes this cleaner's fixer prints. Raises Failed when it is known that the fixer did not end well; any other error
    is the engine's."""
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
                while True:
                    left = until - time.monotonic()
                    if left <= 0 or not select.select([fixer.stdout], [], [], left)[0]:
                        raise late
                    if not (part := os.read(fixer.stdout.fileno(), 65536)):
                        break
                    said += part
                    if len(said) > LIMIT:
                        raise Failed(f"the fixer printed more than {LIMIT} bytes")
                fixer.wait(max(0, until - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise late from None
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
            raise Failed(f"the fixer ended with {code}: {words}")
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
    """The files by path, or the reason of an abstention as text. Raises Failed when said is neither of the two objects."""
    try:
        answer = _parsed(said)
    except (ValueError, RecursionError):
        try:
            _parsed(said)
        except (ValueError, RecursionError) as error:
            raise Failed(f"the fixer's answer is not one JSON object ({type(error).__name__})") from None
        raise  # the same bytes can be read, so the engine failed and not the fixer
    if isinstance(answer, dict) and len(answer) == 1:
        files = answer.get("files")
        if isinstance(files, dict) and files and all(isinstance(text, str) for text in files.values()):
            return files
        if cleaner.one_line(answer.get("abstain")):
            return answer["abstain"]
    raise Failed("the fixer's answer is neither files with their text nor one line that says why it abstains")
