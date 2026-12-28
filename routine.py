"""Run one enrolled cleaner in one repo at its scheduled minute, at most once per slot on this machine.

An external clock calls run_due; nothing here installs a timer or publishes. A slot is a scheduled UTC minute, written
as ISO 8601 text. The state is a folder outside every target. clock is a function that returns an aware datetime.
run_due reserves one enrolled pair and slot on disk before anything else. From then on the pair's id and the slot say what
is written, never the target's path, which can come to lead somewhere else. A crash, an exception or a failed state write
during an attempt leaves its slot started, which holds the pair until resolve() records what happened.
"""
import contextlib
import fcntl
import os
import re
import sqlite3
import struct
import sys
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
import validate  # noqa: E402

DISPOSITIONS = ("noop", "local_only", "created", "reused", "blocked", "failed", "uncertain")
WAIT = 30  # seconds one call may wait for another to leave the state
NO_STATE = "no routine state in this folder; enroll a pair first"
TRANSMISSIONS = ("not_sent", "attempted", "unknown")  # what a receipt proves about the send
MOVED = "the path of the target now leads to another place"

TABLES = ("CREATE TABLE IF NOT EXISTS pairs (id INTEGER PRIMARY KEY, repo TEXT NOT NULL, cleaner TEXT NOT NULL,"
          " schedule TEXT NOT NULL, enrolled TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0, UNIQUE (repo, cleaner))",
          "CREATE TABLE IF NOT EXISTS slots (pair INTEGER NOT NULL, slot TEXT NOT NULL, state TEXT NOT NULL,"
          " reason TEXT NOT NULL DEFAULT '', hold INTEGER NOT NULL DEFAULT 0, transmission TEXT, resolution TEXT,"
          " evidence TEXT, PRIMARY KEY (pair, slot))",
          # each path with a link in it that was used for an enrolled target, and the target it led to
          "CREATE TABLE IF NOT EXISTS links (path TEXT PRIMARY KEY, repo TEXT NOT NULL)")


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


def _connect(state, mode):
    file = Path(state).resolve() / "routine.db"
    if mode == "rw" and not file.exists():
        raise Refused(NO_STATE)
    db = sqlite3.connect(f"{file.as_uri()}?mode={mode}", uri=True, timeout=WAIT, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def _has_tables(db):  # the first enrollment can die before its tables are on disk
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = 'slots'").fetchone()


@contextlib.contextmanager
def _write(state, create=False):
    """One transaction, alone. It is on disk when the block ends, and undone when the block raises."""
    with _locked(state, fcntl.LOCK_EX, create), contextlib.closing(_connect(state, "rwc" if create else "rw")) as db:
        db.execute("PRAGMA synchronous = EXTRA")  # a power cut must not forget that an attempt started
        db.execute("BEGIN")
        if create:
            for table in TABLES:
                db.execute(table)
        elif not _has_tables(db):
            raise Refused(NO_STATE)
        yield db
        db.execute("COMMIT")


def _rolled_back(data, journal):
    """The database without the write that left this journal, as SQLite's own recovery makes it, but in memory.

    SQLite recovers only in a folder it can write, and no folder is sure to be writable and outside every target.
    The format: https://www.sqlite.org/fileformat2.html#the_rollback_journal
    """
    size, offset, restored = 0, 0, set()
    while journal[offset:offset + 8] == b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7":
        header = journal[offset + 8:offset + 28]
        if len(header) < 20:
            break
        count, nonce, pages, sector, page = struct.unpack(">5I", header)
        if not size:
            if sector < 32 or page < 512 or offset + sector > len(journal):
                break  # it died before this header was safe on disk, so before it changed the database
            size, step = page, sector
            data = bytearray(data[:pages * size].ljust(pages * size, b"\0"))
        offset += step
        if count == 0xFFFFFFFF:  # the rest of the file
            count = (len(journal) - offset) // (size + 8)
        for _ in range(count):
            number, content = int.from_bytes(journal[offset:offset + 4], "big"), journal[offset + 4:offset + 4 + size]
            offset += size + 8
            check = (nonce + sum(content[size - 200:0:-200])) % 2**32
            if not number or offset > len(journal) or check != int.from_bytes(journal[offset - 4:offset], "big"):
                return bytes(data)  # a record that never reached the disk whole, like all that follow it
            if number not in restored and number * size <= len(data):  # the first copy of a page is the original
                data[(number - 1) * size:number * size] = content
                restored.add(number)
        offset = -(-offset // step) * step
    return bytes(data)


def _bytes(file):
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return b""


@contextlib.contextmanager
def _read(state):
    """The state at one moment, in memory: nothing is written anywhere, so a folder this user cannot write reads the same."""
    with _locked(state, fcntl.LOCK_SH), contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        if data := _rolled_back(_bytes(Path(state) / "routine.db"), _bytes(Path(state) / "routine.db-journal")):
            db.deserialize(data)
        if not _has_tables(db):
            raise Refused(NO_STATE)
        yield db


def _names(repo):
    """Every path the links lead through, from the one given to the real one, which is last."""
    path, names = os.path.join(os.getcwd(), repo), []
    while len(names) <= 40:  # the links Linux follows in one path
        real, parts = "/", [part for part in path.split("/") if part not in ("", ".")]
        for number, part in enumerate(parts, 1):
            if part == "..":
                real = os.path.dirname(real)
                continue
            step = os.path.join(real, part)
            try:
                target = os.readlink(step)
            except OSError:  # not a link
                real = step
                continue
            names.append(os.path.join(step, *parts[number:]))
            path = os.path.join(real, target, *parts[number:])
            break
        else:
            return [*names, real]
    raise Refused(f"the links in the path of the target loop or are too many: {repo}")


def _remember(db, names):
    """Keep which target these links led to, so that one pointed at another target later is noticed."""
    db.executemany("INSERT OR IGNORE INTO links (path, repo) VALUES (?, ?)", [(name, names[-1]) for name in names[:-1]])


def _named(db, names, cleaner):
    """The pair enrolled at the last of these names, or None. Refused when another of them belongs to another target."""
    for name in names[:-1]:
        for known in db.execute("SELECT repo FROM pairs WHERE repo = ? UNION SELECT repo FROM links WHERE path = ?",
                                (name, name)):
            if known["repo"] != names[-1]:
                raise Refused(f"{MOVED}: {name}")
    pair = db.execute("SELECT * FROM pairs WHERE cleaner = ? AND repo = ?", (cleaner, names[-1])).fetchone()
    if pair:
        _remember(db, names)
    return pair


def _pair(db, repo, cleaner):
    """The pair enrolled at this path, or None. Refused when the path led to an enrolled target and now leads elsewhere."""
    return _named(db, _names(repo), cleaner)


def _folder(repo):
    """Which folder is at this path, or None when there is none."""
    try:
        found = os.stat(repo)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _still_there(db, pair, folder):
    """True while the reserved pair's path leads to the same enrollment and the same folder."""
    try:
        live = _pair(db, pair["repo"], pair["cleaner"])
    except Refused:
        return False
    return live is not None and live["id"] == pair["id"] and _folder(pair["repo"]) == folder


def _enrolled(db, repo, cleaner):
    pair = _pair(db, repo, cleaner)
    if not pair:
        raise Refused(f"{cleaner} is not enrolled for {repo}")
    return pair


def _record(db, pair, slot, state, reason="", hold=0, transmission=None):
    db.execute("INSERT INTO slots (pair, slot, state, reason, hold, transmission) VALUES (?, ?, ?, ?, ?, ?)",
               (pair["id"], slot, state, reason, hold, transmission))


def _mark_missed(db, pair, slots):
    db.executemany("INSERT OR IGNORE INTO slots (pair, slot, state) VALUES (?, ?, 'missed')",
                   [(pair["id"], slot) for slot in slots])


def _settle(db, pair, slot, state, reason="", hold=False, transmission=None):
    """End the attempt this process reserved, which must still be as it left it."""
    done = db.execute("UPDATE slots SET state = ?, reason = ?, hold = ?, transmission = ?"
                      " WHERE pair = ? AND slot = ? AND state = 'started' AND hold",
                      (state, reason, hold, transmission, pair["id"], slot))
    if done.rowcount != 1:
        raise Refused(f"the attempt of {slot} is no longer the one this process reserved")


def _receipt(answer):
    """(disposition, reason, hold, transmission) of a callback's answer.

    A receipt frees the pair when it proves that nothing was sent or that the report exists. A plain disposition proves
    nothing about the send, so a plain refusal holds.
    """
    plain = isinstance(answer, str)
    if plain:
        answer = {"disposition": answer}
    if not isinstance(answer, dict):
        raise ValueError(f"the callback answered a {type(answer).__name__}, not a disposition or a receipt")
    disposition, sent = answer.get("disposition"), answer.get("transmission", "unknown")
    reason = answer.get("reason") or ""
    if disposition not in DISPOSITIONS:
        raise ValueError(f"the callback answered {disposition!r}, not one of {DISPOSITIONS}")
    if sent not in TRANSMISSIONS or not isinstance(reason, str):
        raise ValueError(f"the receipt needs a transmission of {TRANSMISSIONS} and a text as reason")
    if disposition == "created" and sent == "not_sent":
        raise ValueError("the receipt says created and not sent")
    if disposition in ("blocked", "uncertain"):
        hold = disposition == "uncertain" or sent != "not_sent"
    else:
        hold = not plain and sent != "not_sent" and disposition not in ("created", "reused")
    return disposition, reason, hold, sent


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
    given, repo, state = repo, Path(_names(repo)[-1]), Path(state).resolve()
    if state.is_relative_to(repo):
        raise Refused(f"keep the routine state outside {repo}")
    if reason := _refusal(repo, cleaner, schedule):
        raise Refused(f"cannot enroll {cleaner} for {repo}: {reason}")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _write(state, create=True) as db:
        now, names = _now(clock), _names(given)  # one lookup, after the caller's clock, for every write below
        if names[-1] != str(repo):
            raise Refused(f"{MOVED}: {given}")
        pair = _named(db, names, cleaner)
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
        _remember(db, names)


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

    callback returns a receipt: a dict with `disposition`, one of DISPOSITIONS, `transmission`, one of TRANSMISSIONS, and
    an optional `reason`; its other keys are not read. A plain disposition counts as an unknown transmission. The pair is
    held after uncertain, after blocked unless not_sent, and after a receipt of failed, noop or local_only unless not_sent.
    created and reused never hold it, even with an unknown transmission, so callback must confirm the report before either.
    Returns {slot, state, reason} for the slot this call settled, or None when there was none: not enrolled, not due, or
    the slot was already taken. Earlier unused slots are marked missed.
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
                _record(db, pair, slot, "blocked", reason, transmission="not_sent")
                return {"slot": slot, "state": "blocked", "reason": reason}
            folder = _folder(pair["repo"])
            # Locked before "started" is on disk and until the answer is, so started without the lock means interrupted.
            fcntl.flock(attempt.enter_context(open(_lock_file(state, pair), "ab")), fcntl.LOCK_EX)
            _record(db, pair, slot, "started", hold=1)
        # Writing the start may take long, so the clock, the enrollment, the rules and the path are read after it, right
        # before the callback. The enrollment is read by its id; the path only has to still lead to it. The clock is the
        # caller's code, so it comes first and nothing it changes escapes the checks, whose own time counts too.
        with _write(state) as db:
            now, read = _now(clock), time.monotonic()
            fresh = db.execute("SELECT * FROM pairs WHERE id = ?", (pair["id"],)).fetchone()
            reason = "paused" if fresh["paused"] else _refusal(pair["repo"], cleaner, fresh["schedule"])
            if not _still_there(db, pair, folder):
                reason = MOVED
            now += timedelta(seconds=time.monotonic() - read)
            result = {"slot": slot, "state": "blocked" if reason else "missed", "reason": reason}
            if not reason and now.replace(second=0, microsecond=0).isoformat() != slot:
                result["reason"] = "the minute ended before the start"
            elif not reason and slot not in _expected(fresh["schedule"], fresh["enrolled"], now):
                result["reason"] = "the new schedule does not have this slot"
            if result["reason"]:
                _settle(db, pair, slot, result["state"], result["reason"], transmission="not_sent")
                return result
        disposition, reason, hold, sent = _receipt(callback((pair["repo"], cleaner), slot))
        with _write(state) as db:
            _settle(db, pair, slot, disposition, reason, hold, sent)
    return {"slot": slot, "state": disposition, "reason": reason}


def resolve(state, repo, cleaner, slot, disposition, evidence):
    """Record what a held slot turned out to have done, which frees the pair. The slot keeps its own state beside it.

    A slot that ended blocked or failed can only be acknowledged as that, and one that sent nothing created nothing.
    evidence is a text that says how that is known, such as the address of the report found at the destination. It is
    kept as given: who calls this answers for having looked.
    """
    if disposition not in DISPOSITIONS or disposition == "uncertain":
        raise Refused(f"{disposition!r} settles nothing; a resolution is a disposition other than uncertain")
    if not isinstance(evidence, str) or not evidence.strip():
        raise Refused("a resolution needs evidence of what happened")
    with _write(state) as db:
        pair = _enrolled(db, repo, cleaner)
        row = db.execute("SELECT state, transmission FROM slots WHERE pair = ? AND slot = ? AND hold",
                         (pair["id"], slot)).fetchone()
        if not row:
            raise Refused(f"{slot} holds nothing for {cleaner} in {repo}")
        if row["state"] == "started" and _live(state, pair):
            raise Refused(f"the attempt of {slot} is still running")
        if row["state"] in ("blocked", "failed") and disposition != row["state"]:
            raise Refused(f"a refused or failed check can only be acknowledged as {row['state']}")
        if row["transmission"] == "not_sent" and disposition == "created":
            raise Refused(f"the attempt of {slot} sent nothing, so it created nothing")
        db.execute("UPDATE slots SET state = replace(state, 'started', 'interrupted'), hold = 0, resolution = ?,"
                   " evidence = ? WHERE pair = ? AND slot = ?", (disposition, evidence, pair["id"], slot))


def status(state, clock):
    """Every enrolled pair with its slots, oldest first. Writes nothing, so a slot nobody recorded is worked out here.

    A slot's state is a disposition, missed, due (this minute, not started yet), running or interrupted.
    last_observed is the last slot that is neither missed nor due, or None when there is none.
    """
    with _read(state) as db:
        now, pairs = _now(clock), []
        minute = now.replace(second=0, microsecond=0).isoformat()
        started = db.execute("SELECT DISTINCT pair AS id FROM slots WHERE state = 'started'").fetchall()
        # _read keeps writers out, so an attempt can neither start nor end here, but its process can die at any time.
        # Two equal looks in a row mean that all of it was true at once between them.
        before, live = None, {pair["id"]: _live(state, pair) for pair in started}
        while before != live:
            before, live = live, {pair["id"]: _live(state, pair) for pair in started}
        for pair in db.execute("SELECT * FROM pairs ORDER BY repo, cleaner").fetchall():
            slots = {row["slot"]: dict(row) for row in db.execute(
                "SELECT slot, state, reason, hold, transmission, resolution, evidence FROM slots WHERE pair = ?",
                (pair["id"],))}
            for slot in _expected(pair["schedule"], pair["enrolled"], now):
                slots.setdefault(slot, {"slot": slot, "state": "due" if slot == minute else "missed", "reason": "",
                                        "hold": 0, "transmission": None, "resolution": None, "evidence": None})
            slots = [slots[slot] for slot in sorted(slots)]
            for row in slots:
                row["hold"] = bool(row["hold"])
                if row["state"] == "started":
                    row["state"] = "running" if live[pair["id"]] else "interrupted"
            observed = [row for row in slots if row["state"] not in ("missed", "due")]
            pairs.append({"repo": pair["repo"], "cleaner": pair["cleaner"], "schedule": pair["schedule"],
                          "paused": bool(pair["paused"]), "held": any(row["hold"] for row in slots),
                          "last_expected": slots[-1] if slots else None,
                          "last_observed": observed[-1] if observed else None, "slots": slots})
        return pairs
