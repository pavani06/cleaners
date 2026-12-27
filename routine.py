"""Run one enrolled cleaner in one repo at its scheduled minute, at most once per slot on this machine.

An external clock calls run_due; nothing here installs a timer or publishes. A slot is a scheduled UTC minute, written
as ISO 8601 text. The state is a folder outside every target. clock is a function that returns an aware datetime.
A crash, an exception or a failed state write during an attempt leaves its slot started, which holds the pair until
resolve() records what happened.
"""
import contextlib
import fcntl
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
import validate  # noqa: E402

DISPOSITIONS = ("noop", "local_only", "created", "reused", "blocked", "failed", "uncertain")
WAIT = 30  # seconds one call may wait for another to leave the state
NO_STATE = "no routine state in this folder; enroll a pair first"
HOLDS = ("blocked", "uncertain")  # what a callback may answer that stops the pair until a resolution

TABLES = ("CREATE TABLE IF NOT EXISTS pairs (id INTEGER PRIMARY KEY, repo TEXT NOT NULL, cleaner TEXT NOT NULL,"
          " schedule TEXT NOT NULL, enrolled TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0, UNIQUE (repo, cleaner))",
          "CREATE TABLE IF NOT EXISTS slots (pair INTEGER NOT NULL, slot TEXT NOT NULL, state TEXT NOT NULL,"
          " reason TEXT NOT NULL DEFAULT '', hold INTEGER NOT NULL DEFAULT 0, resolution TEXT, PRIMARY KEY (pair, slot))")


class Refused(OSError):  # cleaner.py cannot be imported here without a cycle, and its main already reports an OSError
    """Something the person must fix or decide first."""


def _parse(schedule):
    """(minute, hour, weekdays only) of a cron line. Only a fixed minute and hour, daily or Monday to Friday."""
    match = re.fullmatch(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* (\*|1-5)", schedule or "")
    if not match or int(match[1]) > 59 or int(match[2]) > 23:
        raise Refused(f"unsupported schedule {schedule!r}; use 'M H * * *' or 'M H * * 1-5', in UTC")
    return int(match[1]), int(match[2]), match[3] == "1-5"


def _expected(schedule, enrolled, now):
    """Every slot from the enrollment up to now."""
    minute, hour, weekdays = _parse(schedule)
    start = datetime.fromisoformat(enrolled)
    slot = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
    while slot <= now:
        if slot >= start and not (weekdays and slot.weekday() > 4):
            yield slot.isoformat()
        slot += timedelta(days=1)


def _now(clock):
    now = clock()
    if now.tzinfo is None:
        raise ValueError("the clock must return a time with its offset")
    return now.astimezone(timezone.utc)


@contextlib.contextmanager
def _locked(state, how, create=False):
    """Hold the state alone (LOCK_EX), as every writer does, or against writers (LOCK_SH)."""
    try:
        lock = open(Path(state) / "routine.lock", "ab" if create else "rb")
    except FileNotFoundError:
        raise Refused(NO_STATE) from None
    with lock:
        deadline = time.monotonic() + WAIT
        while True:
            try:
                fcntl.flock(lock, how | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Refused(f"the routine state in {state} stayed busy for {WAIT} seconds") from None
                time.sleep(0.01)
        yield


def _connect(folder, mode):
    file = Path(folder).resolve() / "routine.db"
    if mode == "rwc" or file.exists():
        db = sqlite3.connect(f"{file.as_uri()}?mode={mode}", uri=True, timeout=WAIT, isolation_level=None)
        db.row_factory = sqlite3.Row
        if mode == "rwc" or db.execute("SELECT 1 FROM sqlite_master WHERE name = 'slots'").fetchone():
            return db
        db.close()
    raise Refused(NO_STATE)  # the first enrollment can die before its tables are on disk


@contextlib.contextmanager
def _write(state, create=False):
    """One transaction, alone. It is on disk when the block ends, and undone when the block raises."""
    with _locked(state, fcntl.LOCK_EX, create), contextlib.closing(_connect(state, "rwc" if create else "rw")) as db:
        db.execute("PRAGMA synchronous = EXTRA")  # a power cut must not forget that an attempt started
        db.execute("BEGIN")
        if create:
            for table in TABLES:
                db.execute(table)
        yield db
        db.execute("COMMIT")


@contextlib.contextmanager
def _read(state):
    """The state at one moment. The state itself is never written."""
    with _locked(state, fcntl.LOCK_SH), contextlib.ExitStack() as opened:
        folder, mode = Path(state), "ro"
        if (folder / "routine.db-journal").exists():
            # A writer died half way. SQLite reads only after undoing that write, so it does that in a copy. The copy
            # stays in the state folder, which enroll keeps outside every target; the system's temporary one may not be.
            folder, mode = opened.enter_context(tempfile.TemporaryDirectory(prefix="copy-", dir=state)), "rw"
            for name in ("routine.db", "routine.db-journal"):
                shutil.copyfile(Path(state) / name, Path(folder) / name)
        yield opened.enter_context(contextlib.closing(_connect(folder, mode)))


def _pair(db, repo, cleaner):
    return db.execute("SELECT * FROM pairs WHERE repo = ? AND cleaner = ?",
                      (str(Path(repo).resolve()), cleaner)).fetchone()


def _enrolled(db, repo, cleaner):
    pair = _pair(db, repo, cleaner)
    if not pair:
        raise Refused(f"{cleaner} is not enrolled for {repo}")
    return pair


def _record(db, pair, slot, state, reason="", hold=0):
    db.execute("INSERT INTO slots (pair, slot, state, reason, hold) VALUES (?, ?, ?, ?, ?)",
               (pair["id"], slot, state, reason, hold))


def _mark_missed(db, pair, slots):
    db.executemany("INSERT OR IGNORE INTO slots (pair, slot, state) VALUES (?, ?, 'missed')",
                   [(pair["id"], slot) for slot in slots])


def _lock_file(state, pair):
    return Path(state) / f"{pair['id']}.lock"


def _live(state, pair):
    """True while a process is inside this pair's callback. The system drops the lock when that process dies."""
    try:
        with open(_lock_file(state, pair), "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def _refusal(repo, cleaner, schedule):
    """Why the repo's rules, as they are now, do not allow this pair; empty when they do. Never quotes the rules."""
    import cleaner as runner  # here, because cleaner.py will import this module
    try:
        if runner.git(repo, "rev-parse", "--show-toplevel").removesuffix("\n") != str(repo):
            return "not the root of a git repository"
    except (runner.Refused, OSError):
        return "not the root of a git repository"
    file = Path(repo) / ".cleaners.toml"
    try:
        if not file.is_file():
            return "no rules file"
        rules = tomllib.loads(file.read_text(encoding="utf-8"))
    except OSError:
        return "unreadable rules file"
    except ValueError:
        return "the rules file is not TOML"
    except RecursionError:
        return "the rules file is nested too deep"
    if validate.check_rules(rules):
        return "invalid rules file"
    rule = rules.get("cleaners", {}).get(cleaner)
    if not rule:
        return "the rules do not name this cleaner"
    if not rule["enabled"]:
        return "disabled in the rules"
    # The same limits cleaner.run sets before run_one, which a scheduled run calls for one pair.
    if rule["level"] not in ("shadow", "report"):
        return "unsupported level"
    if rule["level"] == "report" and not rule.get("outputs", {}).get("issue"):
        return "report without an issue budget"
    if rule.get("schedule") != schedule:
        return "the schedule in the rules is not the enrolled one"
    return ""


def enroll(state, repo, cleaner, schedule, clock):
    """Let this pair run at this exact schedule, from now on. A new schedule replaces the old one and keeps its history."""
    _parse(schedule)
    repo, state = Path(repo).resolve(), Path(state).resolve()
    if state.is_relative_to(repo):
        raise Refused(f"keep the routine state outside {repo}")
    if reason := _refusal(repo, cleaner, schedule):
        raise Refused(f"cannot enroll {cleaner} for {repo}: {reason}")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _write(state, create=True) as db:
        now, pair = _now(clock), _pair(db, repo, cleaner)
        if pair and pair["schedule"] == schedule:
            return
        enrolled = now.isoformat()
        if pair:
            minute = now.replace(second=0, microsecond=0).isoformat()
            old = list(_expected(pair["schedule"], pair["enrolled"], now))
            if minute in old and minute in _expected(schedule, minute, now):
                enrolled = minute  # due in both schedules, so the change does not use it up
                old.remove(minute)
            _mark_missed(db, pair, old)
        db.execute("INSERT INTO pairs (repo, cleaner, schedule, enrolled) VALUES (?, ?, ?, ?) ON CONFLICT (repo, cleaner)"
                   " DO UPDATE SET schedule = excluded.schedule, enrolled = excluded.enrolled",
                   (str(repo), cleaner, schedule, enrolled))


def _set_paused(state, repo, cleaner, paused):
    with _write(state) as db:
        db.execute("UPDATE pairs SET paused = ? WHERE id = ?", (paused, _enrolled(db, repo, cleaner)["id"]))


def pause(state, repo, cleaner):
    """Start nothing more for this pair. An attempt already running goes on."""
    _set_paused(state, repo, cleaner, 1)


def resume(state, repo, cleaner):
    """Lift the pause, not a hold. Slots that passed meanwhile stay blocked or missed."""
    _set_paused(state, repo, cleaner, 0)


def run_due(state, repo, cleaner, clock, callback):
    """Call callback((repo, cleaner), slot) if this minute is an unused slot of the pair and its rules allow it now.

    callback returns one of DISPOSITIONS. Returns {slot, state, reason} for the slot this call settled, or None when
    there was none: not enrolled, not due, or the slot was already taken. Earlier unused slots are marked missed.
    """
    with contextlib.ExitStack() as attempt:
        with _write(state) as db:
            pair = _pair(db, repo, cleaner)
            if not pair:
                return None
            now = _now(clock)
            slot = now.replace(second=0, microsecond=0).isoformat()
            slots = list(_expected(pair["schedule"], pair["enrolled"], now))
            _mark_missed(db, pair, [past for past in slots if past != slot])
            if slot not in slots or db.execute("SELECT 1 FROM slots WHERE pair = ? AND slot = ?",
                                               (pair["id"], slot)).fetchone():
                return None
            if db.execute("SELECT 1 FROM slots WHERE pair = ? AND hold", (pair["id"],)).fetchone():
                reason = "an earlier slot is unresolved"
                _record(db, pair, slot, "blocked", reason)
                return {"slot": slot, "state": "blocked", "reason": reason}
            # Locked before "started" is on disk and until the answer is, so started without the lock means interrupted.
            fcntl.flock(attempt.enter_context(open(_lock_file(state, pair), "ab")), fcntl.LOCK_EX)
            _record(db, pair, slot, "started", hold=1)
        # Writing the start may take long, so the enrollment, the rules and the clock are read after it, right before the
        # callback.
        with _write(state) as db:
            pair = _enrolled(db, pair["repo"], cleaner)
            reason = "paused" if pair["paused"] else _refusal(pair["repo"], cleaner, pair["schedule"])
            result, now = {"slot": slot, "state": "blocked" if reason else "missed", "reason": reason}, _now(clock)
            if not reason and now.replace(second=0, microsecond=0).isoformat() != slot:
                result["reason"] = "the minute ended before the start"
            elif not reason and slot not in _expected(pair["schedule"], pair["enrolled"], now):
                result["reason"] = "the new schedule does not have this slot"
            if result["reason"]:
                db.execute("UPDATE slots SET state = ?, reason = ?, hold = 0 WHERE pair = ? AND slot = ?",
                           (result["state"], result["reason"], pair["id"], slot))
                return result
        answer = callback((pair["repo"], cleaner), slot)
        if answer not in DISPOSITIONS:
            raise ValueError(f"the callback answered {answer!r}, not one of {DISPOSITIONS}")
        with _write(state) as db:
            db.execute("UPDATE slots SET state = ?, hold = ? WHERE pair = ? AND slot = ?",
                       (answer, answer in HOLDS, pair["id"], slot))
    return {"slot": slot, "state": answer, "reason": ""}


def resolve(state, repo, cleaner, slot, disposition):
    """Record what a held slot turned out to have done, which frees the pair. The slot keeps its own state beside it."""
    if disposition not in DISPOSITIONS or disposition == "uncertain":
        raise Refused(f"{disposition!r} settles nothing; a resolution is a disposition other than uncertain")
    with _write(state) as db:
        pair = _enrolled(db, repo, cleaner)
        row = db.execute("SELECT state FROM slots WHERE pair = ? AND slot = ? AND hold", (pair["id"], slot)).fetchone()
        if not row:
            raise Refused(f"{slot} holds nothing for {cleaner} in {repo}")
        if row["state"] == "started" and _live(state, pair):
            raise Refused(f"the attempt of {slot} is still running")
        if row["state"] == "blocked" and disposition != "blocked":
            raise Refused("a refused check can only be acknowledged as blocked")
        db.execute("UPDATE slots SET state = replace(state, 'started', 'interrupted'), hold = 0, resolution = ?"
                   " WHERE pair = ? AND slot = ?", (disposition, pair["id"], slot))


def status(state, clock):
    """Every enrolled pair with its slots, oldest first. Writes nothing, so a slot nobody recorded is worked out here.

    A slot's state is a disposition, missed, due (this minute, not started yet), running or interrupted.
    last_observed is the last slot that is neither missed nor due, or None when there is none.
    """
    with _read(state) as db:
        now, pairs = _now(clock), []
        minute = now.replace(second=0, microsecond=0).isoformat()
        for pair in db.execute("SELECT * FROM pairs ORDER BY repo, cleaner").fetchall():
            slots = {row["slot"]: dict(row) for row in db.execute(
                "SELECT slot, state, reason, hold, resolution FROM slots WHERE pair = ?", (pair["id"],))}
            for slot in _expected(pair["schedule"], pair["enrolled"], now):
                slots.setdefault(slot, {"slot": slot, "state": "due" if slot == minute else "missed", "reason": "",
                                        "hold": 0, "resolution": None})
            slots = [slots[slot] for slot in sorted(slots)]
            for row in slots:
                row["hold"] = bool(row["hold"])
                if row["state"] == "started":  # _read keeps writers out, so the attempt cannot end before this look
                    row["state"] = "running" if _live(state, pair) else "interrupted"
            observed = [row for row in slots if row["state"] not in ("missed", "due")]
            pairs.append({"repo": pair["repo"], "cleaner": pair["cleaner"], "schedule": pair["schedule"],
                          "paused": bool(pair["paused"]), "held": any(row["hold"] for row in slots),
                          "last_expected": slots[-1] if slots else None,
                          "last_observed": observed[-1] if observed else None, "slots": slots})
        return pairs
