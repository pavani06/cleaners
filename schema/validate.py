#!/usr/bin/env python3
"""Validate a target repo's rules file or a run ledger. The formats: schema/README.md.

    python3 schema/validate.py rules <.cleaners.toml>
    python3 schema/validate.py ledger <ledger.jsonl>

Exit 0 and no output when valid; exit 1 with one line per fault.
"""
import json
import re
import sys
import tomllib
from datetime import datetime

LEVELS = ("shadow", "report", "propose", "merge-delayed", "merge-silent")
OUTPUTS = ("issue", "comment", "label", "pr")
PROVIDERS = ("claude", "codex")
OUTCOMES = ("noop", "reported", "proposed", "merged", "blocked", "failed")
ID = re.compile(r"[a-z][a-z0-9-]*")
REPO = re.compile(r"[\w.-]+/[\w.-]+")


def _text(v):
    return isinstance(v, str) and v != ""


def _texts(v):
    return isinstance(v, list) and all(_text(x) for x in v)


def _count(v):
    return type(v) is int and v >= 0


def _one_of(names):
    return lambda v: isinstance(v, str) and v in names


def _timestamp(v):
    try:
        return datetime.fromisoformat(v).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _fields(errors, where, value, checks, required=()):
    """Check a table against {key: (test, what it must be)}; an unknown key is a fault, so a typo never passes."""
    if not isinstance(value, dict):
        errors.append(f"{where}: must be a table")
        return False
    for key in value:
        if key not in checks:
            errors.append(f"{where}.{key}: unknown key")
    for key in required:
        if key not in value:
            errors.append(f"{where}.{key}: missing")
    for key, (test, want) in checks.items():
        if key in value and not test(value[key]):
            errors.append(f"{where}.{key}: must be {want}")
    return True


def check_rules(data):
    errors = []
    is_table = (lambda v: isinstance(v, dict), "a table")
    if not _fields(errors, "rules", data, {"paths": is_table, "privacy": is_table, "cleaners": is_table}, ["privacy"]):
        return errors
    globs = (_texts, "a list of globs")
    if isinstance(data.get("paths"), dict):
        _fields(errors, "paths", data["paths"], {"allow": globs, "protected": globs})
    if isinstance(data.get("privacy"), dict):
        providers = (lambda v: _texts(v) and v and set(v) <= set(PROVIDERS), f"a non-empty list from {PROVIDERS}")
        _fields(errors, "privacy", data["privacy"], {"never_read": globs, "providers": providers}, ["providers"])
    cleaners = data.get("cleaners")
    for name, cleaner in cleaners.items() if isinstance(cleaners, dict) else ():
        where = f"cleaners.{name}"
        if not ID.fullmatch(name):
            errors.append(f"{where}: the id must match {ID.pattern}")
        outputs = (lambda v: isinstance(v, dict) and all(k in OUTPUTS and _count(n) for k, n in v.items()),
                   f"a table of {OUTPUTS} to a count per run")
        checks = {"enabled": (lambda v: isinstance(v, bool), "true or false"),
                  "level": (_one_of(LEVELS), f"one of {LEVELS}"),
                  "schedule": (_text, "a cron line or an event name"),
                  "outputs": outputs}
        if not _fields(errors, where, cleaner, checks, ["enabled", "level"]):
            continue
        written = cleaner.get("outputs")
        written = {k for k, n in written.items() if n} if isinstance(written, dict) else set()
        if cleaner.get("level") == "shadow" and written:
            errors.append(f"{where}.outputs: a shadow cleaner writes nothing in the repo")
        if cleaner.get("level") == "report" and "pr" in written:
            errors.append(f"{where}.outputs: a report cleaner opens no pr")
    return errors


def check_ledger(text):
    errors = []
    checks = {"ts": (_timestamp, "an ISO 8601 time with its offset"),
              "cleaner": (lambda v: isinstance(v, str) and ID.fullmatch(v), "a cleaner id"),
              "repo": (lambda v: isinstance(v, str) and REPO.fullmatch(v), "owner/name"),
              "version": (_text, "the cleaners commit that ran"),
              "level": (_one_of(LEVELS), f"one of {LEVELS}"),
              "outcome": (_one_of(OUTCOMES), f"one of {OUTCOMES}"),
              "cost_usd": (lambda v: type(v) in (int, float) and v >= 0, "a number, 0 or more"),
              "pr": (lambda v: type(v) is int and v > 0, "a pull request number")}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            errors.append(f"line {number}: not JSON")
            continue
        _fields(errors, f"line {number}", entry, checks, [k for k in checks if k != "pr"])
    return errors


def main(argv):
    if len(argv) != 3 or argv[1] not in ("rules", "ledger"):
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[2], encoding="utf-8") as handle:
        text = handle.read()
    if argv[1] == "ledger":
        errors = check_ledger(text)
    else:
        try:
            errors = check_rules(tomllib.loads(text))
        except tomllib.TOMLDecodeError as error:
            errors = [f"not TOML: {error}"]
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
