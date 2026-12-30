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
