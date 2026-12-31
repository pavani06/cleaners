"""Remember that a cleaner tried what a repository's rules forbid, until rules at a lower level lift it.

One file for each pair, a cleaner and an owner/repo, in <home>/suspended/, outside the state of every revision. Before each
start of a fixer the run saves a mark there. The mark goes once the answer is judged allowed or the fixer itself failed. A
forbidden answer turns it into a record. Whichever a later run finds suspends the pair, a mark as "undecided". The run that
calls these holds the lock of its pair, which every revision and spelling of the repository shares, so none is taken here.
"""
import contextlib
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
import validate  # noqa: E402

REASONS = {"forbidden": "suspended: its fix named a path that the rules do not allow",
           "undecided": "suspended: nobody saw how its last fix ended",
           "unreadable": "suspended: the record of its suspension cannot be read"}
CHECKS = {"cause": validate._one_of(("forbidden", "undecided")), "level": validate._one_of(validate.LEVELS),
          "time": validate._timestamp, "revision": validate.COMMIT.fullmatch,
          "rules": re.compile(r"[0-9a-f]{64}").fullmatch}


def place(home, cleaner, target):
    """The file of this pair. target is an owner/repo in any letter case. No name in either has a comma.

    A name of more than 255 bytes, which no file may have, gives way to its hash. The notes of such a pair would have too long a
    name as well, so it runs only while it finds nothing.
    """
    name = f"{cleaner},{target.lower().replace('/', ',')}.json"
    return Path(home, "suspended", name if len(name) <= 255 else f"{hashlib.sha256(name.encode()).hexdigest()}.json")


def found(file):
    """What suspends the pair of this file, or None when two looks find nothing.

    A dict with `cause`, a key of REASONS, `lifted_by`, the levels whose rules lift it, and `level`, `time`, `revision` and
    `rules` as the run gave them. Of an unreadable one there is only the cause, and no level lifts it.
    """
    for _ in ("first look", "second look"):  # one missing-file error is no proof that nothing is there
        try:
            with open(file, "rb", opener=_own) as handle:
                record = json.loads(handle.read(), object_pairs_hook=_once_each)
            if record.keys() != CHECKS.keys() or not all(test(record[key]) for key, test in CHECKS.items()):
                break
            return record | {"lifted_by": validate.LEVELS[:validate.LEVELS.index(record["level"])]}
        except FileNotFoundError:
            continue
        except Exception:  # whatever it is, nobody knows that the pair is free
            break
    else:
        return None
    return {"cause": "unreadable", "lifted_by": ()}


def admit(file, level):
    """Why this pair may not run now, or "" when it may. level is that of its valid and pinned rules, which the run checked.

    When that level lifts the suspension this closes it first, by one removal. Raises when the removal does.
    """
    held = found(file)
    if held and level not in held["lifted_by"]:
        return REASONS[held["cause"]]
    if held:
        os.unlink(file)
    return ""


def mark(file, facts):
    """Save the mark, before a fixer starts. When this raises, no mark is left and no fixer may start.

    facts is a dict with exactly `level`, `time`, `revision` and `rules`, the hash of the pinned rules file, all texts.
    """
    try:
        try:
            os.mkdir(file.parent, 0o700)
        except FileExistsError:  # of this call alone: from any other the same error is a failed save
            pass
        else:
            _sync(file.parent.parent)
        _save(file, {"cause": "undecided"} | facts)
    except BaseException:
        clear(file)
        raise


def suspend(file, facts):
    """Turn the mark into the record of a forbidden answer. When the save fails, the mark or the record still suspends."""
    try:
        _save(file, {"cause": "forbidden"} | facts)
    except Exception:
        pass


def clear(file):
    """Take the mark away, once the answer is judged allowed or the fixer itself failed. Tries twice, then raises."""
    try:
        os.unlink(file)
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(file)


def _own(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _once_each(pairs):
    """A JSON object whose keys are each there once. json keeps the last of two."""
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a key is there twice")
    return dict(pairs)


def _sync(folder):
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _save(file, record):
    """A death leaves the old file or the new one, whole. What it leaves under the other name is never read."""
    new = file.with_name(f"{file.name}.new")
    with open(new, "wb", opener=_own) as handle:
        handle.write(json.dumps(record).encode())
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(new, file)
    _sync(file.parent)
