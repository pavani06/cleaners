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
INPUTS = ("github.pulls", "github.issues", "github.milestones", "github.branches")  # what may be collected of GitHub
OUTCOMES = ("noop", "reported", "proposed", "merged", "blocked", "failed")
ID = re.compile(r"[a-z][a-z0-9-]*")
REPO = re.compile(r"local/[\w.-]+|[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[\w.-]+){2,}")
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _text(v):
    return isinstance(v, str) and v != ""


def _texts(v):
    return isinstance(v, list) and all(_text(x) for x in v)


def _issue_note(v):
    return _text(v) and v.strip() and all(c == "\n" or c.isprintable() for c in v)


def never_read_glob(glob):
    """True when the runner can read glob. Only *, ** and ? are special: another symbol read wrongly would show a file."""
    name = glob.removeprefix("./").strip("/")
    return name not in ("", ".") and not re.search(r"[\[\]{}\\|]|[@+?*!]\(|^!", name)


def _version(v):
    return isinstance(v, str) and (v == "unknown" or COMMIT.fullmatch(v.removesuffix("-dirty")))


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
        never_read = data["privacy"].get("never_read")
        errors += [f"privacy.never_read: does not take {glob!r}; use names with *, ** and ?"
                   for glob in (never_read if _texts(never_read) else ()) if not never_read_glob(glob)]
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
                  "issue_note": (_issue_note, "nonblank printable text with optional line breaks"),
                  "issue_label": (lambda v: _text(v) and re.fullmatch(r"[A-Za-z0-9_-]+", v),
                                  "one label name using A-Z, a-z, digits, _ or -"),
                  "outputs": outputs,
                  "inputs": (lambda v: _texts(v) and set(v) <= set(INPUTS), f"a list from {INPUTS}")}
        if not _fields(errors, where, cleaner, checks, ["enabled", "level"]):
            continue
        written = cleaner.get("outputs")
        written = {k for k, n in written.items() if n} if isinstance(written, dict) else set()
        if cleaner.get("level") == "shadow" and written:
            errors.append(f"{where}.outputs: a shadow cleaner writes nothing in the repo")
        if cleaner.get("level") == "report" and "pr" in written:
            errors.append(f"{where}.outputs: a report cleaner opens no pr")
        if "issue_note" in cleaner or "issue_label" in cleaner:
            if cleaner.get("level") != "report":
                errors.append(f"{where}: issue_note and issue_label are allowed only in report")
            if "issue" not in written:
                errors.append(f"{where}: issue metadata needs a positive outputs.issue")
            if "issue_label" in cleaner and "label" not in written:
                errors.append(f"{where}.issue_label: needs a positive outputs.label")
    return errors


def unlisted(rule, needs):
    """The names in needs that this cleaner's rules do not list: all of them when the rules have no `inputs`."""
    return [need for need in needs if need not in rule.get("inputs", ())]


def _contradictions(entry):
    """What a ledger line whose fields are each valid says that cannot be true."""
    level, outcome = LEVELS.index(entry["level"]), entry["outcome"]
    if level < {"proposed": 2, "merged": 3}.get(outcome, 0):
        yield f"outcome: a {entry['level']} cleaner cannot have {outcome}"
    if outcome in ("proposed", "merged") and "pr" not in entry:
        yield f"pr: missing, and the run {outcome} one"
    if "pr" in entry and (level < 2 or outcome in ("noop", "reported")):
        yield f"pr: a {entry['level']} run with outcome {outcome} has none"
    if entry["evidence"] and not (COMMIT.fullmatch(entry["version"]) and not entry["repo"].startswith("local/")):
        yield "evidence: must be false without a commit that holds the cleaner and a repo with its host"


def check_ledger(text):
    errors = []
    checks = {"ts": (_timestamp, "an ISO 8601 time with its offset"),
              "cleaner": (lambda v: isinstance(v, str) and ID.fullmatch(v), "a cleaner id"),
              "repo": (lambda v: isinstance(v, str) and REPO.fullmatch(v), "host/owner/name, or local/name"),
              "version": (_version, "a full commit hash, alone or with -dirty, or unknown"),
              "level": (_one_of(LEVELS), f"one of {LEVELS}"),
              "outcome": (_one_of(OUTCOMES), f"one of {OUTCOMES}"),
              "cost_usd": (lambda v: type(v) in (int, float) and 0 <= v < float("inf"), "a number, 0 or more"),
              "evidence": (lambda v: isinstance(v, bool), "true or false"),
              "pr": (lambda v: type(v) is int and v > 0, "a pull request number")}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            errors.append(f"line {number}: not JSON")
            continue
        faults = []
        _fields(faults, f"line {number}", entry, checks, [k for k in checks if k != "pr"])
        errors += faults or [f"line {number}.{fault}" for fault in _contradictions(entry)]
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
