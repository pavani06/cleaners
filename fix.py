"""Turn one finding into a change: what a fixer may touch, how it is started, and the second look at its answer.

This is the engine's module. A cleaner's own fixer is cleaners/<id>/fix.py, a program that _start runs in a process of its own
and nothing imports. It gets one JSON object on stdin and prints one: the whole new text of files, or why it abstains. Nothing
it does to its own copy counts.
"""
import posixpath
import re
import typing
import unicodedata

import cleaner

LEVELS = cleaner.validate.LEVELS
# <path>:<number>: at the start of a line. A ": " ends the path, so "a.md: at 10:30: x" has no line number.
NUMBERED = re.compile(r"(?:(?!: ).)+?:[0-9]+:")


class Blocked(cleaner.Refused):
    """A gate refused the run, so it ends blocked."""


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
