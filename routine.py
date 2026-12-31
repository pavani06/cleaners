"""Run an enrolled cleaner in one repo at its scheduled minute, at most once per slot on this machine.

A systemd timer calls `clock run` for a pair of the clock, which reports or proposes to GitHub. `clock add` writes that timer
and nothing here turns it on. Whoever rehearses calls tick, which has no timer. Both go through run_due. A slot is a scheduled
UTC minute, written as ISO 8601 text. The state is a folder outside every target. clock is a function that returns an aware
datetime.

For the caller:
- enroll(state, repo, cleaner, schedule, clock) returns the enrollment's id, a random text. Keep it: every other call takes
  that id and no path, and status shows it. Enrolling the same target again returns the same id with its history, used
  slots, holds and pause. repo must be the target's own absolute path; a link, `..`, an extra slash or a relative path is
  refused, and so is a folder or a path that another active id of the same cleaner has.
- Only enroll makes the state folder. Its parent must exist, and the first enrollment must give its plain name last, not
  `.`, `..` or a final slash.
- run_due calls callback((repo, cleaner), slot). repo is the target's path as text, and repo.folder is a name for the very
  folder that was checked, for this process and its children until callback returns. Read the target only through
  repo.folder: the path may lead somewhere else by then.
- A target moved, replaced or redirected before the start is not run: its slot ends blocked with not_sent.
- A crash or an exception during an attempt leaves its slot started, which holds the id until resolve() records what
  happened. So does a failed write of the answer before its rename. One that fails after the rename raises too, but the
  answer is stored and holds the id only if it says so.
- After any error read status again: the call may have been recorded or not. Refused and other failures of the system are
  an OSError. ValueError (such as a clock without offset or an unreadable receipt), sqlite3.Error (a damaged state) and
  whatever clock or callback raises come too.
- The time clock takes to answer counts as passed, so a slow one near the end of the minute can miss the slot.
- A process forked during a call, by os.fork or multiprocessing, gets none of its locks and cannot go on with it: end it
  with os._exit. A new call in it works.
- To move a target or accept a new clone: resolve what is held, retire(state, id, clock), enroll again. The new id has its
  own history and no pause. retire is refused while a slot is held and in a minute whose slot the id used.

One attempt end to end, over the calls above:
- tick(state, id, clock, destination) is run_due with the cleaner of the id as callback. destination is (name, github), and
  tick has no live one: leave it out and nothing is ever sent. It returns what run_due returns, with a fixed text as reason,
  and `simulated`. With a destination that is True, and every reason it stores begins with "simulated: ", as do those of
  reconcile and the evidence it gives. What a person gives resolve stays as given.
- clock_run(home, id, clock) is the same for a pair of the clock, which tick refuses: it brings the engine's copy of the
  target up to date, checks the program and the rules file against what was approved, runs the detector in a cage and reports
  to the live destination. Without a destination reconcile reads the live one.
- At `propose`, which only clock_run runs, an attempt goes through fix.py, suspension.py and proposal.py, in _propose. Its
  intent is in <id>.report too, as `proposal`. reconcile refuses it, and a person releases such a slot as failed or blocked.
- One tick at a time in a process: a second one, in another thread or inside the first, is Refused and uses no slot.
- A stop during a tick, by Ctrl+C or a signal, ends that process: start later scheduled work in a new one. To catch the stop
  and go on in the same process is not supported.
- A check that failed at any step ends its slot failed with not_sent, also when it has findings or the destination already
  shows them.
- The notes and the ledger line go to `runs` beside the tool, or where that leads. When this could be in an enrolled target,
  or the ledger is not an ordinary file with one name before the run, the slot ends blocked with not_sent and nothing is
  written there. The line goes only to a file that is ordinary and has one name when it is opened for the line. A new note
  whose name something already has ends the slot blocked too, and that is left as it was.
- A held slot whose report may exist: reconcile(state, id, clock, destination) reads the destination, never sends, and
  resolves the slot as created only when the destination shows that one report. Until then the slot stays held, and a
  person can look there and call resolve. After an interrupted attempt, or one whose send met an error, created means the
  destination has exactly one open issue with this report's text; who opened it stays unknown. So look there before you trust
  it.
- value(state, id, clock, repo, records) sums up what the cleaner was worth, from status, the attempts and the person's
  records. How an attempt counts, and which ends never support a higher level, is in outcomes.counts_as. For a pair of the
  clock, worth does so over all its installs, with what the owner recorded through judge and minutes.
- Two private files per id stay in the state folder: <id>.attempts, a row for each attempt that got far enough to be
  counted, and <id>.report, the last report about to be sent and what the reply to it said. Only a running tick writes them.
- Four accepted limits, where that created can be wrong:
  - The send meets one ordinary error, or the process is killed after the report is stored and before it is sent. Nothing got
    there, but an identical issue of somebody else is taken for it.
  - The process is stopped or killed after the destination answered and before the reply is in <id>.report. That reply is
    lost, also when <id>.report.new has a copy, so one that named another issue no longer counts.
  - The save of the report fails after its rename, then the removal of the saved report fails, then the answer of the
    attempt cannot be stored. Nothing was sent, but an identical issue of somebody else is taken for it.
  - The report was sent, the save of its reply fails, then the removal of the saved report fails, then the answer of the
    attempt cannot be stored. That reply is lost, also when <id>.report.new has a copy.
- During a tick this process has its temporary files in the state folder and prints nothing. A killed one can leave a tmp*
  folder there, which nothing reads.

Not promised: a change to the target during callback is not looked for, nor one made and undone between two looks. The
state folder must stay where it is during a call, nobody may move the target between the last check and the start of
callback, and the clock must never go back between two calls. A second mount of a target or of the state folder is not
looked for. It needs Linux with /proc and a file system that keeps birth times; elsewhere enroll refuses.
"""
import base64
import contextlib
import ctypes
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
sys.dont_write_bytecode = True  # no __pycache__ beside the tool, which may be in a target
import validate  # noqa: E402

DISPOSITIONS = ("noop", "local_only", "created", "reused", "blocked", "failed", "uncertain")
WAIT = 30  # seconds one call may wait for another to leave the state
NO_STATE = "no routine state in this folder; enroll a pair first"
NAMELESS = "a new state folder needs a plain name of its own"
TRANSMISSIONS = ("not_sent", "attempted", "unknown")  # what a receipt proves about the send
MOVED = "the path of the target now leads to another place"
HANDLE = os.O_DIRECTORY | getattr(os, "O_PATH", 0)  # names a folder without reading it; only Linux has it

TABLES = ("CREATE TABLE pairs (id TEXT PRIMARY KEY, repo TEXT NOT NULL, folder TEXT NOT NULL, cleaner TEXT NOT NULL,"
          " schedule TEXT NOT NULL, enrolled TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0, retired TEXT)",
          "CREATE TABLE slots (pair TEXT NOT NULL, slot TEXT NOT NULL, state TEXT NOT NULL,"
          " reason TEXT NOT NULL DEFAULT '', hold INTEGER NOT NULL DEFAULT 0, transmission TEXT, resolution TEXT,"
          " evidence TEXT, PRIMARY KEY (pair, slot))")
# Made in every loaded state that lacks them, so an older state keeps working. A pair of the clock has a row in clocks, and
# keeps it once retired. A row of starts is what is known of one attempt; empty means that nobody knows.
NEWER = ("CREATE TABLE IF NOT EXISTS clocks (pair TEXT PRIMARY KEY, target TEXT NOT NULL, pin TEXT NOT NULL)",
         "CREATE TABLE IF NOT EXISTS starts (pair TEXT NOT NULL, slot TEXT NOT NULL, began TEXT, revision TEXT,"
         " destination TEXT, at_tip INTEGER, writes INTEGER, allowed INTEGER, known_by TEXT, PRIMARY KEY (pair, slot))")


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


class Target(str):
    """The path of a target, with `folder`, a name for the folder that was checked there."""


class Told(dict):
    """A receipt of this module, with `facts`, what else its attempt knows for the row in starts. No key of a receipt is that."""


_guard = threading.RLock()  # no fork in another thread between opening or closing a descriptor and noting it
_ours = set()  # every open descriptor that may carry a lock
_forks = 0  # how many this process began; a signal handler can fork inside _guard, in the thread that has it


def _before_fork():
    global _forks
    _guard.acquire()
    _forks += 1


def _give_up():
    """In a forked child, close the copies of the descriptors with locks. Unlocking would unlock the parent's."""
    try:
        for handle in _ours:
            with contextlib.suppress(OSError):  # closed already, when a child forks again while it is in here
                os.close(handle)
        if _ours:
            # The call that was copied still knows the numbers. On each one now, every use fails, unlocking included.
            nothing = os.open(os.devnull, os.O_PATH)
            for handle in _ours - {nothing}:
                os.dup2(nothing, handle, inheritable=False)
            if nothing not in _ours:
                os.close(nothing)
            _ours.clear()
    finally:
        _guard.release()


os.register_at_fork(before=_before_fork, after_in_parent=_guard.release, after_in_child=_give_up)


@contextlib.contextmanager
def _opened(path, flags, inside=None):
    with _guard:
        while True:
            forks = _forks
            handle = os.open(path, flags, 0o600, dir_fd=inside)
            _ours.add(handle)
            if forks == _forks:
                break
            # A child may have a copy it does not know of, so nothing is ever locked through this one.
            _ours.discard(handle)
            os.close(handle)
    try:
        yield handle
    finally:
        with _guard:
            # Unlocked while it is still noted, so a child forked from here on copies no lock. An O_PATH one refuses.
            with contextlib.suppress(OSError):
                fcntl.flock(handle, fcntl.LOCK_UN)
            _ours.discard(handle)
            os.close(handle)


@contextlib.contextmanager
def _state(state):
    """The state folder this call works in until it ends, wherever its path leads meanwhile."""
    with contextlib.ExitStack() as opened:
        try:
            folder = opened.enter_context(_opened(state, os.O_RDONLY | os.O_DIRECTORY))
        except FileNotFoundError:
            raise Refused(NO_STATE) from None
        yield folder


def _file(folder, name, mode):
    """Open one of the state's own files, which is never a link. One to lock goes through _opened."""
    return open(name, mode, opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=folder))


@contextlib.contextmanager
def _locked(folder, how):
    """Hold the state alone (LOCK_EX), as every writer does, or against writers (LOCK_SH)."""
    deadline = time.monotonic() + WAIT
    while True:
        try:
            fcntl.flock(folder, how | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise Refused(f"the routine state stayed busy for {WAIT} seconds") from None
            time.sleep(0.01)
    try:
        yield
    finally:
        fcntl.flock(folder, fcntl.LOCK_UN)


def _load(folder, create=False):
    """The state in memory. SQLite never sees the file, so it writes nothing beside it or in a temporary folder."""
    try:
        with _file(folder, "routine.db", "rb") as file:
            data = file.read()
    except FileNotFoundError:
        if not create or not _absent(folder, "routine.db"):  # a state made anew would take the place of one that is there
            raise Refused(NO_STATE) from None
        data = None
    if data == b"":  # SQLite would take it for a new state
        raise Refused("the routine state in this folder is empty, so nothing is known of it")
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA temp_store = MEMORY")
    try:
        if data:
            db.deserialize(data)
        for table in NEWER if data else TABLES + NEWER:
            db.execute(table)
    except BaseException:  # a damaged state
        db.close()
        raise
    return db


@contextlib.contextmanager
def _write(folder, create=False):
    """One transaction, alone. It is on disk when the block ends, and nothing of it is when the block raises."""
    with _locked(folder, fcntl.LOCK_EX), contextlib.closing(_load(folder, create)) as db:
        yield db
        if not db.total_changes:
            return
        # A death leaves the old file or the new one, whole. A leftover of an earlier one is never read.
        with contextlib.suppress(FileNotFoundError):
            os.unlink("routine.new", dir_fd=folder)
        with _file(folder, "routine.new", "xb") as file:
            file.write(db.serialize())
            file.flush()
            os.fsync(file.fileno())
        os.replace("routine.new", "routine.db", src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)  # a power cut must not forget that an attempt started


def _identity(handle):
    """Which folder this is: its file system, inode and birth time. None when the system does not say when it was born."""
    # Python has no statx. The numbers are AT_EMPTY_PATH, STATX_INO | STATX_BTIME and offsets in struct statx.
    libc, found = ctypes.CDLL(None, use_errno=True), ctypes.create_string_buffer(256)
    if libc.statx(handle, b"", 0x1000, 0x900, found):
        raise OSError(ctypes.get_errno(), "statx failed")

    def number(start, end):
        return int.from_bytes(found[start:end], sys.byteorder)

    if not number(0, 4) & 0x800:
        return None
    return f"{os.fstatvfs(handle).f_fsid} {number(32, 40)} {number(80, 88)}.{number(88, 92):09}"


def _name(handle):
    """A path to this open folder that works in child processes too."""
    return f"/proc/{os.getpid()}/fd/{handle}"


def _same(path, folder):
    """Whether the very folder that was enrolled is at this path, by its identity. Raises when nobody can tell."""
    if _gone(path):
        return False
    there = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        return _identity(there) == folder
    finally:
        os.close(there)


def _bind(path, folder=None):
    """Open the target at this path, which must be the folder's own name, and the given folder when there is one."""
    try:
        os.fsencode(path).decode()  # the state keeps the path as text
        target = os.open(path, HANDLE | os.O_NOFOLLOW)
    except (OSError, ValueError) as error:
        raise Refused(f"cannot open the target: {error}") from None
    try:
        own = os.readlink(_name(target))
        if own != os.fspath(path):
            raise Refused(f"give the target's own absolute path, {own!r}, not {os.fspath(path)!r}")
        if folder and _identity(target) != folder:
            raise Refused(MOVED)
    except BaseException:
        os.close(target)
        raise
    return target


def _look(opened, pair):
    """The enrolled target, open until the opened stack ends, or None when its path does not lead to it now."""
    try:
        target = _bind(pair["repo"], pair["folder"])
    except OSError:
        return None
    opened.callback(os.close, target)
    return target


def _outside(folder, targets):
    """Refuse when this folder is one of the targets or in one, by what the folders are and not by their names."""
    with contextlib.ExitStack() as opened:
        while True:
            if _identity(folder) in targets:
                raise Refused("keep the routine state outside every enrolled target")
            above = opened.enter_context(_opened("..", HANDLE, folder))
            if os.path.sameopenfile(above, folder):
                return
            folder = above


def _active(db):
    return db.execute("SELECT * FROM pairs WHERE retired IS NULL ORDER BY rowid").fetchall()


def _enrolled(db, id):
    """The active enrollment with exactly this id."""
    for pair in db.execute("SELECT * FROM pairs").fetchall():
        if pair["id"] == id:
            if pair["retired"]:
                raise Refused(f"{id} is retired")
            return pair
    raise Refused(f"{id!r} is not enrolled")


@contextlib.contextmanager
def _change(folder, id):
    """The first transaction of a call about one id. Nothing is written while the state is in any enrolled target."""
    with _write(folder) as db:
        _outside(folder, {pair["folder"] for pair in _active(db)})
        yield db, _enrolled(db, id)


def _clocked(db, id):
    """The row in clocks, which a pair of the clock has."""
    return db.execute("SELECT * FROM clocks WHERE pair = ?", (id,)).fetchone()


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


def _live(folder, pair):
    """True while a process is inside this pair's callback. The system drops the lock when that process dies."""
    for _ in ("first look", "second look"):  # one missing-file error is no proof that there is no lock
        try:
            with _opened(f"{pair['id']}.lock", os.O_RDONLY | os.O_NOFOLLOW, folder) as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except FileNotFoundError:
            continue
        except BlockingIOError:
            return True
    return False


def _refusal(target, cleaner, schedule, clocked):
    """Why the rules in this open target do not allow the cleaner now; empty when they do. Never quotes the rules. clocked says
    whether the clock runs it, which alone proposes."""
    import cleaner as runner  # here, because cleaner.py will import this module
    repo = _name(target)
    try:
        if runner.git(repo, "rev-parse", "--show-toplevel").removesuffix("\n") != os.readlink(repo):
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
    if rule["level"] not in ("shadow", "report") and not (clocked and rule["level"] == "propose"):
        return "unsupported level"
    if rule["level"] == "report" and not rule.get("outputs", {}).get("issue"):
        return "report without an issue budget"
    if rule.get("schedule") != schedule:
        return "the schedule in the rules is not the enrolled one"
    return ""


def _pinned(db, id, clocked):
    """Make this id one of the clock's, or give it another pin. clocked is as enroll takes it."""
    if clocked:
        db.execute("INSERT INTO clocks (pair, target, pin) VALUES (?, ?, ?)"
                   " ON CONFLICT (pair) DO UPDATE SET pin = excluded.pin WHERE pin != excluded.pin", (id, *clocked))
    return id


def enroll(state, repo, cleaner, schedule, clock, clocked=None):
    """Let this cleaner run in this target at this exact schedule, from now on. Returns the enrollment's id.

    A target and schedule that an active id already has change nothing. A new schedule replaces the old one and keeps its
    history. clocked is (owner/repo, the approved hash of its rules file) for a pair of the clock, saved with the rest.
    """
    _parse(schedule)
    # The text of each path, taken once: a path object may answer something else the next time.
    state, repo = str(os.fsdecode(state)), str(os.fspath(repo))
    above, name = os.path.split(state)
    plain = name not in ("", ".", "..")
    with contextlib.ExitStack() as opened:
        parent = None
        try:
            folder = opened.enter_context(_opened(state, os.O_RDONLY | os.O_DIRECTORY))
        except FileNotFoundError:
            if not plain:
                raise Refused(f"{NAMELESS}: {state}") from None
            parent = opened.enter_context(_opened(above or ".", HANDLE))
        target = _bind(repo)
        opened.callback(os.close, target)
        identity = _identity(target)
        if not identity:
            raise Refused(f"the file system of {repo} {NO_BIRTH}")
        if reason := _refusal(target, cleaner, schedule, clocked is not None):
            raise Refused(f"cannot enroll {cleaner} for {repo}: {reason}")
        if parent is not None:
            _outside(parent, {identity})
            with contextlib.suppress(FileExistsError):  # another enrollment made it meanwhile
                os.mkdir(name, 0o700, dir_fd=parent)
            folder = opened.enter_context(_opened(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, parent))
        with _write(folder, create=True) as db:
            if not plain and not db.execute("SELECT 1 FROM pairs").fetchone():
                raise Refused(f"{NAMELESS}: {state}")
            _outside(folder, {pair["folder"] for pair in _active(db)} | {identity})
            now = _now(clock)
            # The clock is the caller's code, and the wait for the state may be long.
            if _look(opened, {"repo": repo, "folder": identity}) is None:
                raise Refused(f"{MOVED}: {repo}")
            near = [pair for pair in _active(db)
                    if pair["cleaner"] == cleaner and (pair["repo"] == repo or pair["folder"] == identity)]
            if not near:
                id = secrets.token_hex(16)
                db.execute("INSERT INTO pairs (id, repo, folder, cleaner, schedule, enrolled) VALUES (?, ?, ?, ?, ?, ?)",
                           (id, repo, identity, cleaner, schedule, now.isoformat()))
                return _pinned(db, id, clocked)
            pair = near[0]  # when it has both, no other active id has either
            if (pair["repo"], pair["folder"]) != (repo, identity):
                ids = ", ".join(pair["id"] for pair in near)
                raise Refused(f"{repo} or the folder there belongs to {ids}; retire that first")
            if pair["schedule"] != schedule:
                enrolled, minute = now.isoformat(), now.replace(second=0, microsecond=0).isoformat()
                old = list(_expected(pair["schedule"], pair["enrolled"], now))
                if minute in old and minute in _expected(schedule, minute, now):
                    enrolled = minute  # due in both schedules, so the change does not use it up
                    old.remove(minute)
                _mark_missed(db, pair, old)
                db.execute("UPDATE pairs SET schedule = ?, enrolled = ? WHERE id = ?", (schedule, enrolled, pair["id"]))
            return _pinned(db, pair["id"], clocked)


def _set_paused(state, id, paused):
    with _state(state) as folder, _change(folder, id) as (db, pair):
        db.execute("UPDATE pairs SET paused = ? WHERE id = ?", (paused, pair["id"]))


def pause(state, id):
    """Start nothing more for this id. An attempt already running goes on."""
    _set_paused(state, id, 1)


def resume(state, id):
    """Lift the pause, not a hold. Slots that passed meanwhile stay blocked or missed."""
    _set_paused(state, id, 0)


def _held(db, pair):
    return db.execute("SELECT 1 FROM slots WHERE pair = ? AND hold", (pair["id"],)).fetchone()


def retire(state, id, clock):
    """Close this id for good and keep its history. Its target is never looked at, so it may be gone."""
    with _state(state) as folder, _change(folder, id) as (db, pair):
        now = _now(clock)
        if _held(db, pair):
            raise Refused(f"{id} has an unresolved slot")
        # A new id of the same target may be due in this same minute, so an attempt here would run twice.
        if db.execute("SELECT 1 FROM slots WHERE pair = ? AND slot = ? AND state != 'missed'",
                      (id, now.replace(second=0, microsecond=0).isoformat())).fetchone():
            raise Refused(f"{id} used its slot of this minute; retire it in the next one")
        _mark_missed(db, pair, _expected(pair["schedule"], pair["enrolled"], now))
        db.execute("UPDATE pairs SET retired = ? WHERE id = ?", (now.isoformat(), id))


def run_due(state, id, clock, callback, mark="", run=None):
    """Call callback((repo, cleaner), slot) if this minute is an unused slot of the id and its rules allow it now.

    callback returns a receipt: a dict with `disposition`, one of DISPOSITIONS, `transmission`, one of TRANSMISSIONS, and
    an optional `reason`; its other keys are not read. A plain disposition counts as an unknown transmission. The id is
    held after uncertain, after blocked unless not_sent, and after a receipt of failed, noop or local_only unless not_sent.
    created and reused never hold it, even with an unknown transmission, so callback must confirm the report before either.
    mark is put before every reason. run is (revision, destination) in a run of the clock, for its row in starts. Such a run
    reads the clock once more after the last check, and saves that time before callback is called.
    Returns {slot, state, reason} for the slot this call settled, or None when there was none: not due, or the slot was
    already taken. Earlier unused slots are marked missed.
    """
    with contextlib.ExitStack() as attempt:
        folder = attempt.enter_context(_state(state))
        with _change(folder, id) as (db, pair):
            if not run and _clocked(db, id):
                raise Refused(f"{id} belongs to the clock, and only `clock run` starts it")
            looks = [_look(attempt, pair)]  # one on each side of the clock, which is the caller's code
            now = _now(clock)
            looks.append(_look(attempt, pair))
            slot = now.replace(second=0, microsecond=0).isoformat()
            slots = list(_expected(pair["schedule"], pair["enrolled"], now))
            _mark_missed(db, pair, [past for past in slots if past != slot])
            if slot not in slots or db.execute("SELECT 1 FROM slots WHERE pair = ? AND slot = ?",
                                               (pair["id"], slot)).fetchone():
                return None
            if reason := "an earlier slot is unresolved" if _held(db, pair) else MOVED if None in looks else "":
                _record(db, pair, slot, "blocked", mark + reason, transmission="not_sent")
                return {"slot": slot, "state": "blocked", "reason": mark + reason}
            # Locked before "started" is on disk and until the answer is, so started without the lock means interrupted.
            fcntl.flock(attempt.enter_context(
                _opened(f"{pair['id']}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, folder)), fcntl.LOCK_EX)
            _record(db, pair, slot, "started", hold=1)
            db.execute("INSERT OR REPLACE INTO starts (pair, slot, revision, destination) VALUES (?, ?, ?, ?)",
                       (pair["id"], slot, *(run or (None, None))))
        # Writing the start may take long, so everything is read again after it. The clock is the caller's code, so it
        # comes first and nothing it changes escapes the checks. Its own time and theirs count too.
        with _write(folder) as db:
            looks = [_look(attempt, pair)]
            asked = time.monotonic()
            now = _now(clock)
            looks.append(_look(attempt, pair))
            fresh = _enrolled(db, id)
            if None in looks:
                reason = MOVED
            else:
                reason = "paused" if fresh["paused"] else _refusal(
                    looks[1], pair["cleaner"], fresh["schedule"], run is not None)
            due = slot in _expected(fresh["schedule"], fresh["enrolled"], now)
            # The last look fixes the folder callback gets. Only the time of the dispatch comes after it.
            if not reason and (target := _look(attempt, pair)) is None:
                reason = MOVED
            now = _now(clock) if run else now + timedelta(seconds=time.monotonic() - asked)
            result = {"slot": slot, "state": "blocked" if reason else "missed", "reason": reason}
            if not reason and now.replace(second=0, microsecond=0).isoformat() != slot:
                result["reason"] = "the minute ended before the start"
            elif not reason and not due:
                result["reason"] = "the new schedule does not have this slot"
            if result["reason"]:
                result["reason"] = mark + result["reason"]
                _settle(db, pair, slot, result["state"], result["reason"], transmission="not_sent")
                db.execute("UPDATE starts SET writes = 0 WHERE pair = ? AND slot = ?", (pair["id"], slot))
                return result
            began = now.isoformat()
            if run:
                db.execute("UPDATE starts SET began = ? WHERE pair = ? AND slot = ?", (began, pair["id"], slot))
        repo = Target(pair["repo"])
        repo.folder = _name(target)
        answer = callback((repo, pair["cleaner"]), slot)
        disposition, reason, hold, sent = _receipt(answer)
        facts = answer.facts if isinstance(answer, Told) else {}
        with _write(folder) as db:
            _settle(db, pair, slot, disposition, mark + reason, hold, sent)
            db.execute("UPDATE starts SET began = ?, at_tip = ?, writes = ?, allowed = ?, known_by = ?"
                       " WHERE pair = ? AND slot = ?",
                       (began, *map(facts.get, ("at_tip", "writes", "allowed", "known_by")), pair["id"], slot))
    return {"slot": slot, "state": disposition, "reason": mark + reason}


def _writes(folder, db, id, slot):
    """How many writes this attempt asked for, or None when nobody knows.

    An attempt of the clock that died, or whose end could not be stored, has no number in its row until it is resolved. Its
    saved report tells it: none of this slot is 0, one without a reply is unknown, and one with a reply has the number.
    """
    row = db.execute("SELECT state, revision, writes FROM starts JOIN slots USING (pair, slot) WHERE pair = ? AND slot = ?",
                     (id, slot)).fetchone()
    if not row or row["state"] != "started" or not row["revision"]:
        return row and row["writes"]
    report = _saved(folder, f"{id}.report")
    if not isinstance(report, dict):
        return 0 if _absent(folder, f"{id}.report") else None
    return report.get("writes") if report.get("slot") == slot else 0


def resolve(state, id, slot, disposition, evidence, known_by="person"):
    """Record what a held slot turned out to have done, which frees the id. The slot keeps its own state beside it.

    A slot that ended blocked or failed can only be acknowledged as that, and one that sent nothing created nothing. One of the
    clock ends otherwise only with its own report of an issue saved, or when its attempt was at `shadow` or `report`, and never
    while a report is there that cannot be read.
    evidence is a text that says how that is known, such as the address of the report found at the destination. It is
    kept as given: who calls this answers for having looked. known_by is how the report was recognized, when a read did it.
    """
    if disposition not in DISPOSITIONS or disposition == "uncertain":
        raise Refused(f"{disposition!r} settles nothing; a resolution is a disposition other than uncertain")
    if not isinstance(evidence, str) or not evidence.strip():
        raise Refused("a resolution needs evidence of what happened")
    with _state(state) as folder, _change(folder, id) as (db, pair):
        row = db.execute("SELECT state, transmission FROM slots WHERE pair = ? AND slot = ? AND hold",
                         (pair["id"], slot)).fetchone()
        if not row:
            raise Refused(f"{slot} holds nothing for {id}")
        if row["state"] == "started" and _live(folder, pair):
            raise Refused(f"the attempt of {slot} is still running")
        if row["state"] in ("blocked", "failed") and disposition != row["state"]:
            raise Refused(f"a refused or failed check can only be acknowledged as {row['state']}")
        if row["transmission"] == "not_sent" and disposition == "created":
            raise Refused(f"the attempt of {slot} sent nothing, so it created nothing")
        if disposition not in ("blocked", "failed") and db.execute(  # only a run of the clock has a revision there
                "SELECT 1 FROM starts WHERE pair = ? AND slot = ? AND revision IS NOT NULL", (id, slot)).fetchone():
            report = _saved(folder, f"{id}.report")
            if report is None and not _absent(folder, f"{id}.report") or not (
                    isinstance(report, dict) and report.get("slot") == slot and "expected" in report) and (
                    _levels(folder, id) or {}).get(slot) not in ("shadow", "report"):
                raise Refused(BY_PERSON)  # whoever calls, and whatever known_by claims
        db.execute("UPDATE starts SET writes = ?, known_by = ? WHERE pair = ? AND slot = ?",
                   (_writes(folder, db, id, slot), known_by, id, slot))
        db.execute("UPDATE slots SET state = replace(state, 'started', 'interrupted'), hold = 0, resolution = ?,"
                   " evidence = ? WHERE pair = ? AND slot = ?", (disposition, evidence, pair["id"], slot))


def status(state, clock):
    """Every enrollment with its slots, oldest first, and when it was retired or None. Writes nothing, so a slot nobody
    recorded is worked out here.

    A slot's state is a disposition, missed, due (this minute, not started yet), running or interrupted.
    last_observed is the last slot that is neither missed nor due, or None when there is none.
    """
    with _state(state) as folder, _locked(folder, fcntl.LOCK_SH), \
            contextlib.closing(_load(folder)) as db:
        started = db.execute("SELECT DISTINCT pair AS id FROM slots WHERE state = 'started'").fetchall()
        # The lock keeps writers out, so an attempt can neither start nor end here, but its process can die at any time.
        # So two equal looks with the clock read between them mean that all of it was true at the time the clock told.
        # Each round but the last saw a process die, so there is at most one more than there are attempts.
        before, live = None, {pair["id"]: _live(folder, pair) for pair in started}
        while before != live:
            now, before, live = _now(clock), live, {pair["id"]: _live(folder, pair) for pair in started}
        pairs, minute = [], now.replace(second=0, microsecond=0).isoformat()
        for pair in db.execute("SELECT * FROM pairs ORDER BY repo, cleaner, rowid").fetchall():
            until = datetime.fromisoformat(pair["retired"]) if pair["retired"] else now
            slots = {row["slot"]: dict(row) for row in db.execute(
                "SELECT slot, state, reason, hold, transmission, resolution, evidence FROM slots WHERE pair = ?",
                (pair["id"],))}
            for slot in _expected(pair["schedule"], pair["enrolled"], until):
                slots.setdefault(slot, {"slot": slot, "state": "due" if slot == minute else "missed", "reason": "",
                                        "hold": 0, "transmission": None, "resolution": None, "evidence": None})
            slots = [slots[slot] for slot in sorted(slots)]
            for row in slots:
                row["hold"] = bool(row["hold"])
                if row["state"] == "started":
                    row["state"] = "running" if live[pair["id"]] else "interrupted"
            observed = [row for row in slots if row["state"] not in ("missed", "due")]
            pairs.append({"id": pair["id"], "repo": pair["repo"], "cleaner": pair["cleaner"], "schedule": pair["schedule"],
                          "retired": pair["retired"], "paused": bool(pair["paused"]),
                          "held": any(row["hold"] for row in slots),
                          "last_expected": slots[-1] if slots else None,
                          "last_observed": observed[-1] if observed else None, "slots": slots})
        return pairs


def overview(state, clock):
    """What the command `status` prints: status, with the `level` that each slot's attempt recorded in the slot, and what
    suspends each pair in `suspended`."""
    after, pairs = status(state, clock), None
    while after != pairs:  # equal on both sides of the reads, so a mark found between them is of no run that ended meanwhile
        pairs, levels, found = after, {}, {}
        with _state(state) as folder:
            home = _home(folder)
            for pair in pairs:
                levels[pair["id"]] = _levels(folder, pair["id"])
                copy = Path(pair["repo"])  # of a pair of the clock it is <home>/pairs/<cleaner>/<owner>/<repo>/<revision>
                if not pair["retired"] and copy.is_relative_to(home / "pairs"):
                    import suspension  # here, because a rehearsal needs none of it
                    found[pair["id"]] = suspension.found(suspension.place(home, pair["cleaner"], "/".join(copy.parts[-3:-1])))
        after = status(state, clock)
    for pair in pairs:
        known, held = levels[pair["id"]], found.get(pair["id"])
        for slot in pair["slots"]:
            slot["level"] = NO_RECORD if known is None else known.get(slot["slot"], "no attempt")
        if held and held["cause"] == "undecided" and any(slot["state"] == "running" for slot in pair["slots"]):
            held = None  # the mark of the run that goes on
        pair["suspended"] = held and held | {"reason": suspension.REASONS[held["cause"]], "lifted_by": (
            f"a run under approved rules at the level {' or '.join(held['lifted_by'])}" if held["lifted_by"] else
            "you alone: look at this pair's file in <home>/suspended/ and delete it")}
    return pairs


# One scheduled attempt end to end. Only laboratory callers give it a destination. A run of the clock has the live one.

NO_RECORD = "the record of the attempts is unreadable"
LIVE = "live"  # the name of the real destination
SIMULATED = "simulated: "  # begins every reason and evidence that came from a laboratory destination
HOST = "https://github.com"  # where the copies of the clock's pairs come from; tests put a folder in its place
FETCH_LIMIT = 30  # seconds one fetch may take
NOT_APPROVED = "this program is not at the revision that its folder names"
NOT_OURS = "the copy of the target is not as the clock left it"
STALE = "the copy of the target could not be brought up to date"
UNPINNED = "the rules file is not the approved one"
BUSY = "another run of this pair is going on"
NO_BIRTH = "does not tell the birth time of a folder"
MARK = "cleaners-copy"  # in the .git of a copy that `clock add` made, where no clone takes it: the identity of that very folder
NO_REPORT = "no saved report for this slot; look at the destination before you acknowledge it"
REASONS = {"noop": "nothing to report", "local_only": "the findings are in the local notes",
           "created": "the destination confirms the report", "reused": "the destination already had this report",
           "blocked": "the report was refused before anything was sent",
           "failed": "the check or the delivery failed and nothing was sent",
           "uncertain": "the report may exist; the slot is held until that is known"}
NO_ALLOWANCE = "the rules have no positive outputs.pr, so this cleaner may propose nothing"
GATED = "the card, its inputs or the globs of paths do not let this cleaner propose; the notes say which"
NO_CREDENTIAL = "this pair has no credential to propose, or a malformed one; store it with clock token"
TAKEN = "the name of the next note is taken"
QUOTE = " ("  # where a reason of proposal stops being fixed text
BY_PERSON = ("this slot left no report to confirm, and a proposal is never settled as proposed; look at the repository and"
             " acknowledge the slot as failed or blocked")
LINES = {"noop": "noop", "local_only": "reported", "reused": "reported", "created": "proposed", "blocked": "blocked",
         "failed": "failed", "uncertain": "failed"}  # what the ledger's line says of each end at `propose`
USAGE = """usage, with the time of this machine in UTC:
    python3 routine.py enroll <state> <repo> <cleaner> <schedule>
    python3 routine.py tick <state> <id>
    python3 routine.py status <state>
    python3 routine.py value <state> <id> <repo> <records.json>
    python3 routine.py pause|resume|retire <state> <id>
    python3 routine.py resolve <state> <id> <slot> failed|blocked <evidence>
    python3 routine.py clock engine <home> <source> <revision>
    python3 routine.py clock token <home>     with the token on standard input
    python3 routine.py clock token [--remove] <home> <owner/repo> <cleaner>     the pair's own, to propose
    python3 routine.py clock add <home> <units> <owner/repo> <cleaner> <schedule> <rules hash>
    python3 routine.py clock run|settle <home> <id>
    python3 routine.py clock remove <home> <units> <id>
    python3 routine.py proof [--daily] <home> <first-day> <revision> <id>...
    python3 routine.py judge <home> <owner/repo> <cleaner> [true|false <code> [<reason>]]     a reason in quotes, as the guide has it
    python3 routine.py minutes <home> <owner/repo> <cleaner> <kind>=<minutes so far>...
    python3 routine.py value <home> <owner/repo> <cleaner>"""


def _utc():
    return datetime.now(timezone.utc)


def _save(folder, name, data, write=json.dumps):
    """Replace one private record. A death leaves the old file or the new one, whole. write makes its text of data."""
    text = write(data).encode()
    with contextlib.suppress(FileNotFoundError):  # a leftover, which may be another name of somebody's file
        os.unlink(f"{name}.new", dir_fd=folder)
    with _file(folder, f"{name}.new", "xb") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(f"{name}.new", name, src_dir_fd=folder, dst_dir_fd=folder)
    os.fsync(folder)


def _saved(folder, name, pairs=None):
    """The private record with this name, or None when it is absent or unreadable. pairs is json's object_pairs_hook."""
    try:
        with _file(folder, name, "rb") as file:
            return json.loads(file.read(), object_pairs_hook=pairs)
    except (OSError, ValueError, RecursionError):
        return None


def _absent(folder, name):
    """The second look at a name after a missing-file error, because one such error is no proof that nothing is there."""
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return True
    return False


def _gone(path):
    """True when two looks found nothing with this name."""
    return _absent(None, path) and _absent(None, path)


def _attempts(folder, id, pairs=None):
    """The attempts of this id by slot, none when no file is there. Raises Refused on a file that says anything else, or that
    pairs, as _saved takes it, refuses."""
    import outcomes
    name = f"{id}.attempts"
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        if _absent(folder, name):
            return {}
        raise
    checks = {field: outcomes.ATTEMPT[field] for field in ("repo", "level", "version", "evidence")}
    checks["simulated"] = checks["evidence"]
    rows = _saved(folder, name, pairs)
    if not isinstance(rows, dict) or not all(
            isinstance(row, dict) and row.keys() == checks.keys() and all(checks[field](row[field]) for field in checks)
            for row in rows.values()):
        raise Refused(NO_RECORD)
    return rows


def _levels(folder, id):
    """{slot: the level that its attempt recorded}, or None when that record cannot be read or has a key twice."""
    try:
        return {slot: row["level"] for slot, row in _attempts(folder, id, _once_each).items()}
    except Exception:  # whatever it is, nobody knows the level
        return None


@contextlib.contextmanager
def _confined(temp):
    """Print nothing, not even through a child, and make temporary files only in temp."""
    before, errors = tempfile.tempdir, os.dup(2)
    try:
        tempfile.tempdir = temp  # set like this, Python tries no other folder and writes no probe
        with open(os.devnull, "wb") as nothing:
            os.dup2(nothing.fileno(), 2)
        with contextlib.redirect_stdout(io.StringIO()):
            yield
    finally:
        with contextlib.suppress(Exception):  # the answer of the attempt must still be stored
            os.dup2(errors, 2)
            os.close(errors)
        tempfile.tempdir = before


_ticking = threading.Lock()  # held by the one tick of this process, which changes settings all of it shares


def _tick_anew():
    """A forked child has no tick of its own yet, whatever its parent was doing."""
    global _ticking
    _ticking = threading.Lock()


os.register_at_fork(after_in_child=_tick_anew)


def _nowhere(*_):
    import cleaner
    raise cleaner.Refused("there is no destination")


def _counter(send, says):
    """send for one attempt. `writes` on the result is how many requests that are not a read went out, None when nobody knows.

    A write counts when it went out: once it is answered, and before that when send calls its last argument, which only one
    that says so gets. A write that raised before either may have gone out or not.
    """
    def github(method, path, token, payload=None):
        if method == "GET":
            return send(method, path, token, payload)
        count = None if github.writes is None else github.writes + 1

        def sent():
            github.writes = count
        github.writes = None
        answer = send(method, path, token, payload, *([sent] if says else []))
        github.writes = count  # no call from here on, because an error now would make a reply look lost
        return answer
    github.writes = 0
    return github


def _known_by(claimed):
    """How a later read knew the report: by a name its reply gave, or by its text alone. A repository names no issue."""
    return "reply" if claimed.keys() - {"repository_url"} else "text"


def _reader(github):
    """A GET of its own, with the token open_issue would use."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    return lambda path: github("GET", path, token)


def _notes(folder):
    """Open the folder for the notes and the ledger, made when missing. The run writes through it, wherever its path leads.

    Raises unless it is outside every active target and a ledger there is an ordinary file.
    """
    import cleaner
    with contextlib.closing(_load(folder)) as db:
        targets = {pair["folder"] for pair in _active(db)}
    if not os.path.lexists(cleaner.RUNS):
        with _opened(cleaner.ROOT, HANDLE) as root:
            _outside(root, targets)
            with contextlib.suppress(FileExistsError):
                os.mkdir(cleaner.RUNS.name, dir_fd=root)
    runs = os.open(cleaner.RUNS, HANDLE)
    try:
        _outside(runs, targets)
        try:
            os.close(cleaner.own_ledger(f"{_name(runs)}/ledger.jsonl", os.O_PATH))  # looks at it without opening it to write
        except FileNotFoundError:
            if not _absent(runs, "ledger.jsonl"):
                raise
    except BaseException:
        os.close(runs)
        raise
    return runs


def _home(folder):
    """The home of the clock whose state this open folder is, <home>/state/<revision>."""
    return Path(os.readlink(_name(folder))).parent.parent  # of a rehearsal's folder too, which may be right below /


def _of_pair(name, target):
    """Where in the home the credential is that this pair alone proposes with. target is an owner/repo in any letter case. The
    end is fixed, so that no repository's name makes it the `.new` of another pair's save."""
    return f"tokens/{name},{target.lower().replace('/', ',')}.token"


def _attempt(folder, id, repo, name, slot, destination, clocked, facts):
    """The callback of run_due: run this cleaner once, keep its private records and return its receipt.

    clocked is (revision, pin, owner/repo) in a run of the clock, whose target was just brought to its default branch's tip.
    facts gets what the receipt does not say.
    """
    import cleaner
    import delivery

    def blocked(reason):
        return {"disposition": "blocked", "transmission": "not_sent", "reason": reason}

    try:
        rows = _attempts(folder, id, clocked and _once_each)  # the proof refuses a key that is twice, so no run may mend it
    except Refused:  # in fixed words, because an error of this class may quote the target
        return blocked(NO_RECORD)
    root = Path(repo.folder)
    try:
        if clocked:  # the committed bytes, read once: the ones compared with the pin are the ones obeyed
            blob = os.fsencode(cleaner.git(root, "cat-file", "blob", f"HEAD:{cleaner.RULES}"))
            if hashlib.sha256(blob).hexdigest() != clocked[1]:
                return blocked(UNPINNED)
            source = blob.decode("utf-8").replace("\r\n", "\n")  # as run_one compares it
        else:
            source = (root / cleaner.RULES).read_text(encoding="utf-8")
        rules = tomllib.loads(source)
        rule = None if validate.check_rules(rules) else rules.get("cleaners", {}).get(name)
    except (OSError, ValueError, RecursionError, cleaner.Refused):
        rule = None
    if not (rule and rule["enabled"] and (rule["level"] == "shadow" or rule["level"] == "report"
                                          and rule.get("outputs", {}).get("issue")
                                          or clocked and rule["level"] == "propose")):
        return blocked("the rules do not allow this cleaner now")
    proposes, suspended = rule["level"] == "propose", ""
    if not proposes:  # how many issues, and a pair that proposes opens none
        facts["allowed"] = rule["outputs"]["issue"] if rule["level"] == "report" else 0
    if clocked and not proposes:  # before any work, so that an attempt that dies leaves it
        with _write(folder) as db:
            db.execute("UPDATE starts SET allowed = ? WHERE pair = ? AND slot = ?", (facts["allowed"], id, slot))
    hidden = cleaner.never_read_filter(rules["privacy"].get("never_read", []))
    simulated = destination is not None
    where, send = destination or ((LIVE, cleaner.github) if clocked else ("", _nowhere))
    github = _counter(send, says=clocked is not None)
    file, report, kept = f"{id}.report", None, False

    def begun(entry):
        rows[slot] = {field: entry[field] for field in ("repo", "level", "version", "evidence")} | {"simulated": simulated}
        _save(folder, f"{id}.attempts", rows)

    def record(expected):
        nonlocal report
        report = {"slot": slot, "destination": where, "expected": expected}
        try:
            _save(folder, file, report)
        except BaseException:  # the save may have got as far as the rename, and nothing will be sent
            with contextlib.suppress(OSError):
                os.unlink(file, dir_fd=folder)
            raise

    def admit():  # inside the check, so that an error of it ends as the check's own do
        nonlocal suspended
        suspended = suspension.admit(suspension.place(_home(folder), name, clocked[2]), rule["level"])
        return suspended

    transport = delivery.recording(github, record)
    try:
        notes = _notes(folder)
    except (OSError, cleaner.Refused):
        return blocked("the notes of this tool could land in an enrolled target")
    if clocked:
        import suspension
    if proposes:
        try:
            return _propose(folder, id, root, name, slot, rules, clocked, where, github, begun, Path(_name(notes)), facts)
        finally:
            with contextlib.suppress(Exception):
                os.close(notes)
    try:
        entry, url = cleaner.run_one(name, root, hidden, rule, source, transport=transport, path=str(repo), begun=begun,
                                     runs=Path(_name(notes)), commit=clocked and clocked[0],
                                     collected={} if clocked else None, target=clocked and f"github.com/{clocked[2]}",
                                     admit=admit if clocked else None)
    except Exception as error:
        if isinstance(error, cleaner.Occupied) and transport.transmission == "not_sent":
            return blocked(TAKEN)
        entry, url = {"outcome": "failed", "level": rule["level"]}, None
    finally:  # also when this process is told to stop
        facts["writes"] = github.writes
        if transport.transmission == "attempted":  # first of all, so that no other error comes before the reply is saved
            if clocked:
                report["writes"] = github.writes
            try:
                _save(folder, file, report | {"transmission": transport.transmission, "claimed": transport.claimed})
                kept = True
            except Exception:
                # A report without its reply must not look like one whose process died before any reply came.
                whole = False
                with contextlib.suppress(Exception):
                    whole = "claimed" in _saved(folder, file)
                if not whole:
                    with contextlib.suppress(Exception):
                        os.unlink(file, dir_fd=folder)
        with contextlib.suppress(Exception):
            os.close(notes)
    receipt = delivery.settle(entry, transport.transmission, url, simulated=simulated, read=transport.read,
                              label=rule.get("issue_label"))
    if receipt["disposition"] == "uncertain" and kept:
        receipt = delivery.reconcile(report["expected"], _reader(github), claimed=transport.claimed,
                                     transmission=transport.transmission, simulated=simulated)
    if receipt["disposition"] == "created":
        facts["known_by"] = _known_by(transport.claimed)
    if receipt["disposition"] == "noop":
        at_tip = clocked is not None
        if not clocked:
            with contextlib.suppress(Exception):  # without this fact the slot ends the same, and supports nothing
                at_tip = send.tip(entry["repo"]) == cleaner.git(root, "rev-parse", "HEAD").strip()
        facts["at_tip"] = 1 if at_tip else None
    reason = suspended if receipt["disposition"] == "blocked" else ""
    return receipt | {"reason": reason or REASONS[receipt["disposition"]]}


def _quoted(reason):
    """What an error said, in a list, when this reason of proposal quotes one: in parentheses, after words of its own."""
    said = reason.partition(QUOTE)[2]
    return [said.removesuffix(")")] if said else []


def _gate(name, rules):
    """Why the card, its inputs or the globs of paths do not let this cleaner propose, or "" when they do.

    fix.opened asks the same and raises. Asked here first, a refusal is a text, and no error passes for one.
    """
    import cleaner
    import fix
    card, rule, paths = cleaner.load_card(name), rules["cleaners"][name], rules.get("paths", {})
    if fix.LEVELS.index(card.get("ceiling", "report")) < fix.LEVELS.index("propose"):
        return "the card's ceiling does not reach propose"
    if not card.get("fixes"):
        return "the cleaner has no fixer"
    if unlisted := validate.unlisted(rule, card["inputs"]):
        return f"{cleaner.RULES} does not list {', '.join(unlisted)} in cleaners.{name}.inputs"
    if wrong := [glob for glob in (*paths.get("allow", []), *paths.get("protected", [])) if not fix.readable(glob)]:
        return f"{cleaner.RULES}: paths does not take {wrong[0]!r}; use names from the root with *, ? and a whole **"
    return "" if paths.get("allow") else f"{cleaner.RULES} has no paths.allow, so a fixer may write nothing"


def _propose(folder, id, root, name, slot, rules, clocked, where, github, begun, runs, facts):
    """The rest of _attempt at `propose`: one pull request or none, and the receipt of the slot. Only the clock gets here.

    An error here ends the run failed, whatever its class. What is known already stays, whatever fails after it: a gate's
    refusal, a forbidden answer, and what proposal.look and proposal.send say, which raise none. Before a send, a second note
    whose name is taken still ends it blocked, and once the fixer ran one that cannot be written ends it failed, but neither
    changes a forbidden answer. A ledger line that is not written fails an end that says that all is well and sent nothing.
    The slot's reason is fixed text and a branch at most. What a gate, a fixer or any error says goes to the second note alone,
    because it may hold a word of the target.
    """
    import cleaner
    import fix
    import proposal
    import suspension

    def note(ending, lines, mode="x"):
        """Whether the name was free, and these lines are there."""
        # Named as run_one names one, because `judge` finds the first by its ending.
        path = runs / f"{now:%Y%m%dT%H%M%S%f}-{clocked[2].replace('/', '-')}-{name}{ending}"
        try:
            file = open(path, mode, encoding="utf-8", errors="surrogateescape")
        except FileExistsError:
            return False
        with file:
            file.write("\n".join(lines) + "\n")
        return True

    def request(method, path, payload=None):
        return github(method, path, token, payload)

    def record(data):
        try:
            _save(folder, f"{id}.report", {"slot": slot, "destination": where, "proposal": data})
        except BaseException as error:  # as _attempt's record: the save may have got as far as the rename
            if data["step"] == "intent":
                with contextlib.suppress(OSError):
                    os.unlink(f"{id}.report", dir_fd=folder)
            late.append(f"{error}" or error.__class__.__name__)
            raise

    receipt = failed = {"disposition": "failed", "transmission": "not_sent", "reason": REASONS["failed"], "number": None}
    end, entry, words, late = None, None, [], []  # the second note gets words before a send, and late after it
    try:
        now, target = datetime.now().astimezone(), f"github.com/{clocked[2]}"
        line = {"cleaner": name, "repo": target, "version": clocked[0], "level": "propose", "cost_usd": 0,
                "evidence": cleaner.is_evidence(name, target, clocked[0])}
        begun(line)
        entry = line
        held = suspension.place(_home(folder), name, clocked[2])
        marks = {"level": "propose", "time": slot, "revision": clocked[0], "rules": clocked[1]}
        if suspended := suspension.admit(held, "propose"):
            receipt = failed | {"disposition": "blocked", "reason": suspended}
        elif not rules["cleaners"][name].get("outputs", {}).get("pr"):
            receipt = failed | {"disposition": "blocked", "reason": NO_ALLOWANCE}
        elif refusal := _gate(name, rules):
            receipt, words = failed | {"disposition": "blocked", "reason": GATED}, [refusal]
        else:
            commit = cleaner.git(root, "rev-parse", "HEAD").strip()
            with fix.opened(name, rules, root, commit, {}, target) as run:
                if not run.found:
                    receipt = failed | {"disposition": "noop", "reason": REASONS["noop"]}
                elif not note(".txt", run.found):
                    receipt = failed | {"disposition": "blocked", "reason": TAKEN}
                elif not (token := _token(_home(folder), _of_pair(name, clocked[2]))):
                    receipt = failed | {"disposition": "blocked", "reason": NO_CREDENTIAL}
                else:
                    known, branches = proposal.look(name, target, run.found, request)
                    if known:
                        receipt = known
                        words = _quoted(known["reason"])  # after it, because the end is known
                    else:
                        end = fix.propose(run, branches, lambda: suspension.mark(held, marks), lambda forbidden: (
                            suspension.suspend(held, marks) if forbidden else suspension.clear(held)))
    except Exception as error:
        if receipt is failed and not end:
            words = [f"{error}" or error.__class__.__name__]
    if forbidden := end and end.state == "blocked":
        receipt = failed | {"disposition": "blocked", "reason": suspension.REASONS["forbidden"]}
    try:
        if end:
            words = [text for finding, why in end.abstained for text in (finding, f"    {why}")]
            if end.state == "abstained":
                receipt = failed | {"disposition": "local_only", "reason": REASONS["local_only"]}
            elif end.state == "failed":
                words.append(end.reason)
        if words and not note(".abstained.txt", words):
            receipt = receipt if forbidden else failed | {"disposition": "blocked", "reason": TAKEN}
        elif end and end.change:
            receipt = proposal.send(root, name, target, branches[end.change.finding], end.change, clocked[0], request, record)
    except Exception:
        if end and not forbidden:
            receipt = failed
    said, receipt = receipt["reason"], receipt | {"reason": REASONS[receipt["disposition"]]}
    try:
        receipt = receipt | {"reason": said.partition(QUOTE)[0]}
        if end and end.change and (late := late + _quoted(said)):
            note(".abstained.txt", late, "a" if words else "x")
    except Exception:  # the end is known, and matters more than its words
        pass
    if entry:
        try:
            text = json.dumps({"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **entry,
                               "outcome": LINES[receipt["disposition"]]}
                              | ({"pr": receipt["number"]} if receipt["disposition"] == "created" else {}))
            if validate.check_ledger(text):
                raise Refused("the ledger line is invalid")
            with open(runs / "ledger.jsonl", "a", encoding="utf-8", opener=cleaner.own_ledger) as ledger:
                ledger.write(text + "\n")
        except Exception:  # as in run_one, an end that says that all is well needs its line
            if receipt["disposition"] in ("noop", "local_only", "reused"):
                receipt = failed
    facts["writes"] = github.writes
    if receipt["disposition"] == "noop":
        facts["at_tip"] = 1
    if receipt["disposition"] == "created":  # only when the reply and the later read agree
        facts["known_by"] = "reply"
    number = receipt["number"]
    return receipt | {"reason": receipt["reason"] + (f": pull request {number}" if number else "")}


def _once(state, id, clock, destination, run=None, clocked=None, stop=None):
    """tick, or scheduled when run is what run_due takes and clocked what _attempt takes."""
    simulated, alone = destination is not None, _ticking

    def callback(pair, slot):
        facts = {"writes": 0}
        if stop:
            receipt = {"disposition": stop[0], "transmission": "not_sent", "reason": stop[1]}
        else:
            with _confined(_name(folder)):
                receipt = _attempt(folder, id, *pair, slot, destination, clocked, facts)
        told = Told(receipt)
        told.facts = facts
        return told

    if not alone.acquire(blocking=False):
        raise Refused("this process is already in a tick")
    try:
        with _state(state) as folder:
            done = run_due(_name(folder), id, clock, callback, SIMULATED if simulated else "", *([run] if run else []))
        return done and done | {"simulated": simulated}
    finally:
        alone.release()


def tick(state, id, clock, destination=None):
    """Run the cleaner of this id if its slot is due now, and return what run_due returns, with `simulated`.

    destination is (name, github): a text and a function with the signature of cleaner.github. Without one every request
    is refused, so a check at report that succeeded with findings ends blocked. When the check itself failed, the slot ends
    failed. Refused while this process is in another tick. A slot that found nothing supports a higher level only when github
    has a function `tip` that gives, for the repository's name in the ledger, the commit the target is at.
    """
    return _once(state, id, clock, destination)


def scheduled(state, id, clock, revision, pin, target, stop=None, destination=None):
    """tick as a run of the clock: against the live destination, and with each fact of the attempt saved as soon as it is known.

    revision is the verified commit of this program, pin the approved hash of the rules file, and target the enrolled
    owner/repo, which must have just been brought to its default branch's tip. When it was not, stop is how the attempt ends
    instead: (disposition, reason).
    A destination that is given stands in for the live one, and its github gets one more argument than cleaner.github
    needs: a function to call when a write went out.
    """
    return _once(state, id, clock, destination, (revision, LIVE if destination is None else "simulated"),
                 (revision, pin, target), stop)


def _copy_git(copy, lock, *args, limit=None, env=None):
    """What git prints in a copy that only the engine writes. It knows no setting, hook or password of the person.

    It gets the pair's lock, so that one which outlives a killed engine still holds the pair. When this call ends without its
    answer, git and all that it started are killed.
    """
    import cleaner
    settings = ("core.hooksPath=/dev/null", "maintenance.auto=false", "gc.auto=0", "http.followRedirects=false")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""} | (env or {})
    with subprocess.Popen(["git", "-C", copy, *(part for setting in settings for part in ("-c", setting)), *args], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(lock,),
                          process_group=0) as git:
        try:
            printed = git.communicate(timeout=limit)[0]
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(git.pid, signal.SIGKILL)
            raise
    if git.returncode:
        raise cleaner.Refused(f"git ended with {git.returncode}")
    return os.fsdecode(printed)


def _marked(copy):
    """The identity of the folder at this path when its .git has the mark of that very folder, else None. Follows no link."""
    with contextlib.suppress(OSError), contextlib.ExitStack() as opened:  # a mark that cannot be read is none
        folder = opened.enter_context(_opened(copy, HANDLE | os.O_NOFOLLOW))
        git = opened.enter_context(_opened(".git", HANDLE | os.O_NOFOLLOW, folder))
        mark = opened.enter_context(_opened(MARK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, git))  # a pipe would block
        identity = _identity(folder)
        if identity and os.read(mark, 1000) == identity.encode():
            return identity
    return None


def _refresh(copy, target, token, lock, folder):
    """Bring the engine's copy to the tip of the default branch of target, an owner/repo. Returns why it must not, or None.

    refs/cleaners/tip is where the last whole refresh left the copy, and refs/cleaners/next what the last fetch got. folder is
    the identity of the copy, as its enrollment or its mark has it. Nothing changes before all of them say that it is the
    engine's. Any error means that the copy may be behind.
    """
    if not _same(copy, folder):
        return MOVED
    refs = dict(line.split() for line in _copy_git(
        copy, lock, "for-each-ref", "--format=%(refname) %(objectname)", "refs/cleaners/").splitlines())
    tip = refs.get("refs/cleaners/tip")
    if not tip or _copy_git(copy, lock, "rev-parse", "HEAD").strip() not in (tip, refs.get("refs/cleaners/next")):
        return NOT_OURS
    for left in list(Path(copy, ".git").rglob("*.lock")):  # by a killed git; the pair's lock says that none is running
        left.unlink()
    _fetch(copy, target, token, lock)


def _fetch(copy, target, token, lock):
    """Put the copy at the tip of the default branch of target, whatever it was at. Any error means that it may not be there."""
    import cleaner
    env = {"GIT_ALLOW_PROTOCOL": HOST.partition(":")[0]}
    if token:  # in the environment, because everybody can read a command line, and for this host alone
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env |= {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{HOST}/.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}"}
    _copy_git(copy, lock, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
              f"{HOST}/{target}.git", "+HEAD:refs/cleaners/next", limit=FETCH_LIMIT, env=env)
    _copy_git(copy, lock, "checkout", "--quiet", "--detach", "--force", "refs/cleaners/next")
    head, fetched = _copy_git(copy, lock, "rev-parse", "HEAD", "refs/cleaners/next").split()
    if head != fetched:
        raise cleaner.Refused("the checkout did not reach the fetched commit")
    _copy_git(copy, lock, "update-ref", "refs/cleaners/tip", head)


def _token(home, name="token"):
    """The token in this file of the home, the report's by default. Empty when there is none or it is malformed."""
    file = home / name
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        if os.path.lexists(file):  # one missing-file error is no proof that it is not there
            raise
        return ""
    return text if re.fullmatch(r"[!-~]+", text) else ""


def _credential(home):
    """The home's token, put in the environment in place of every token there. Empty when there is none."""
    token = _token(home)
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        os.environ.pop(name, None)
    if token:
        os.environ["GH_TOKEN"] = token  # where cleaner.open_issue looks
    return token


@contextlib.contextmanager
def _alone(file, words=BUSY):
    """Hold this lock file, made when missing, or raise Refused at once. The file stays. Yields what git gets of it."""
    with _opened(file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(words) from None
        yield lock


def clock_run(home, id, clock, destination=None):
    """One run of the clock: bring the copy of this id's target up to date, then run its cleaner if its slot is due.

    This program must be <home>/engine/<revision>/, at that revision. Returns what tick returns, and takes a destination as
    scheduled does. Refused, with nothing recorded, while another run of the pair or a git that it left goes on. The tokens
    in the environment of this process are replaced by the one of the home, and from here on it starts detectors in a cage.
    """
    import cleaner
    cleaner.CAGED = True
    home, revision = Path(home), cleaner.ROOT.name
    state = home / "state" / revision

    def enrolled():
        with _state(state) as folder, contextlib.closing(_load(folder)) as db:
            pair, clocked = _enrolled(db, id), _clocked(db, id)
        if not clocked:
            raise Refused(f"{id} does not belong to the clock")
        return pair, clocked
    with _alone(Path(enrolled()[0]["repo"]).parent / "lock") as lock:
        pair, clocked = enrolled()  # again, because a `clock add` or `clock remove` may have ended before the lock was ours
        token = _credential(home)
        if cleaner.version() != revision:
            stop = "blocked", NOT_APPROVED
        else:
            try:
                refusal = _refresh(pair["repo"], clocked["target"], token, lock, pair["folder"])
                stop = refusal and ("blocked", refusal)
            except Exception:
                stop = "failed", STALE
        return scheduled(state, id, clock, revision, clocked["pin"], clocked["target"], stop, destination)


# The host's commands. Each holds one lock from before the first look that counts to its end, and git gets it too. What is
# half made or half removed has a name that nothing reads, `part` for a folder and `*.new` for a file, until one rename. A copy
# is the engine's when it is the very folder that its active id enrolled or, with no active id, when it has the mark of itself.

HOME_BUSY = "another command is changing this home"


def _clear(folder):
    """Remove a folder of ours, or what an earlier command left of it."""
    if not _gone(folder):
        shutil.rmtree(folder)


def clock_engine(home, source, revision):
    """Put this program at the commit revision of source, a repository on this machine, in <home>/engine/<revision>/. Makes the
    home when it is missing, and changes nothing when the folder is there."""
    engine, source = Path(home, "engine"), Path(source).absolute()
    os.makedirs(home, 0o700, exist_ok=True)
    with _alone(Path(home, "lock"), HOME_BUSY) as lock:
        os.makedirs(engine, exist_ok=True)
        if not _gone(engine / revision):
            return
        _copy_git(source, lock, "cat-file", "-e", f"{revision}^{{commit}}")  # before anything is made
        part = engine / "part"
        _clear(part)
        # A local clone has every commit of the source, also one that only a remote branch there leads to.
        _copy_git(engine, lock, "clone", "--quiet", "--no-hardlinks", "--no-checkout", source, "part",
                  env={"GIT_ALLOW_PROTOCOL": "file"})
        _copy_git(part, lock, "checkout", "--quiet", "--detach", revision)
        os.mkdir(part / "runs")
        (part / "runs/ledger.jsonl").touch()  # so that no two first runs make it at once
        os.rename(part, engine / revision)


def clock_token(home, text):
    """Store the report's token, with or without a line end after it. Refused, with the old one kept, when it is malformed."""
    token = text.strip()
    if not re.fullmatch(r"[!-~]+", token):
        raise Refused("give the token alone, in one line, on standard input")
    with _alone(Path(home, "lock"), HOME_BUSY), _opened(home, os.O_RDONLY | os.O_DIRECTORY) as folder:
        _save(folder, "token", token, str)


def clock_credential(home, target, name, text=None):
    """Store the token that this pair alone proposes with, an owner/repo and a cleaner's id, as clock_token does the report's.
    Without text take it away."""
    import cleaner
    if not (re.fullmatch(cleaner.SLUG, target) and validate.ID.fullmatch(name)):
        raise Refused("name the target as owner/repo, and the cleaner by its id")
    token, place = (text or "").strip(), Path(home, _of_pair(name, target))
    if text is not None and not re.fullmatch(r"[!-~]+", token):
        raise Refused("give the token alone, in one line, on standard input")
    with _alone(Path(home, "lock"), HOME_BUSY):
        os.makedirs(place.parent, 0o700, exist_ok=True)
        with _opened(place.parent, os.O_RDONLY | os.O_DIRECTORY) as folder:
            if token:
                _save(folder, place.name, token, str)
            else:
                for left in (f"{place.name}.new", place.name):  # half a save has the token too
                    if not _gone(place.with_name(left)):
                        os.unlink(left, dir_fd=folder)


def _clock_pairs(state):
    """The clock's pairs in this state, retired ones too, each with the columns of pairs and clocks."""
    with _state(state) as folder:
        if _absent(folder, "routine.db") and _absent(folder, "routine.db"):  # a cut install leaves none
            return []
        with contextlib.closing(_load(folder)) as db:
            return db.execute("SELECT * FROM pairs JOIN clocks ON pair = id").fetchall()


def _units(home, revision, id, schedule):
    """{kind: text} of the two units that start `clock run` for this id, in the order they are written."""
    def quoted(text):
        return '"' + f"{text}".replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    minute, hour, weekdays = _parse(schedule)
    path = f"PATH={os.path.dirname(shutil.which('git'))}:{os.defpath}"
    program = home / "engine" / revision / "routine.py"
    # The colon keeps systemd from reading a $ in a path as a variable.
    return {"service": f"""[Unit]
Description=Cleaners, one run of {id}

[Service]
Type=oneshot
ExecStart=:{quoted(sys.executable)} {quoted(program)} clock run {quoted(home)} {id}
TimeoutStartSec=30min
UMask=0077
Environment={quoted(path)}
""", "timer": f"""[Unit]
Description=Cleaners, the minute of {id}

[Timer]
OnCalendar={"Mon..Fri " if weekdays else ""}*-*-* {hour:02}:{minute:02}:00 UTC
AccuracySec=1s
Persistent=false

[Install]
WantedBy=timers.target
"""}


def clock_add(home, units, target, name, schedule, pin, clock):
    """Install one pair: this cleaner in target, an owner/repo, from this very program, <home>/engine/<revision>/. Returns its id.

    pin is the approved hash of the target's rules file. Another one than the tip's is refused, and the refusal says what the
    tip has. units is the folder of the person's systemd units; nothing here turns them on. Given again, it finishes an
    install that was cut, or changes the pin of the same id. Another schedule needs `clock remove` first. A folder in the
    place of the copy that is not the engine's is refused and stays as it is.
    """
    import cleaner
    _parse(schedule)
    if not validate.ID.fullmatch(name) or not re.fullmatch(cleaner.SLUG, target):
        raise Refused("name the target as owner/repo, and the cleaner by its id")
    home, revision = Path(home).resolve(), cleaner.version()
    if cleaner.ROOT != home / "engine" / revision:
        raise Refused(NOT_APPROVED)
    # Small letters, so that two spellings of a repository are one pair.
    states, place = home / "state", home / "pairs" / name / target.lower()
    copy, part = place / revision, place / "part"

    def enrolled():
        """(revision, pair) for each of the clock's pairs in this home. Refused when pairs or clocks of a state there cannot be
        read."""
        return [(other, pair) for other in ([] if _gone(states) else sorted(os.listdir(states)))
                for pair in _clock_pairs(states / other)]
    enrolled()  # so that a refusal comes before anything is made; the reading that counts is the one under the lock
    os.makedirs(place, exist_ok=True)
    with _alone(place / "lock") as lock:
        os.makedirs(states, exist_ok=True)
        folder, others = None, set()  # the identity of the copy, when this pair is enrolled, and those of the other pairs
        for other, pair in enrolled():
            if pair["retired"]:
                continue
            if (pair["cleaner"], pair["target"].lower()) != (name, target.lower()):
                others.add(pair["folder"])
                continue
            if other != revision:
                raise Refused("another revision has this pair; give `clock remove` there first")
            if pair["schedule"] != schedule:
                raise Refused("this pair has another schedule; give `clock remove` first")
            folder = pair["folder"]
        cleaner.CAGED = True
        if any(found != expected for _, expected, found in cleaner.run_cases(name)):
            raise Refused(f"the planted cases of {name} do not pass in a cage on this machine")
        token = _token(home)
        try:
            if not folder and _gone(copy):
                _clear(part)
                _copy_git(place, lock, "init", "--quiet", "part")
                _copy_git(part, lock, "remote", "add", "origin", f"https://github.com/{target}.git")
                _fetch(part, target, token, lock)
                with _opened(part, HANDLE) as made, _opened(".git", os.O_RDONLY | os.O_DIRECTORY, made) as git:
                    if not (identity := _identity(made)):
                        raise Refused(f"the file system of <home> {NO_BIRTH}")
                    _save(git, MARK, identity, str)
                os.rename(part, copy)
            else:
                if not folder and (not (folder := _marked(copy)) or folder in others):
                    raise Refused(NOT_OURS)
                if refusal := _refresh(copy, target, token, lock, folder):
                    raise Refused(refusal)
        except (cleaner.Refused, subprocess.TimeoutExpired):
            raise Refused(STALE) from None
        commit = _copy_git(copy, lock, "rev-parse", "HEAD").strip()
        try:
            found = hashlib.sha256(os.fsencode(_copy_git(copy, lock, "cat-file", "blob", f"HEAD:{cleaner.RULES}"))).hexdigest()
        except cleaner.Refused:
            raise Refused(f"the target has no {cleaner.RULES} at commit {commit}") from None
        if found != pin:
            raise Refused(f"{UNPINNED}: at commit {commit} its hash is {found}")
        try:
            id = enroll(states / revision, copy, name, schedule, clock, (target, pin))
        except Refused as error:  # it names the folders, and nothing that the clock prints has a path
            raise Refused(f"{error}".replace(str(copy), target).replace(str(home), "<home>")) from None
        os.makedirs(units, exist_ok=True)
        with _opened(units, os.O_RDONLY | os.O_DIRECTORY) as opened:
            for kind, text in _units(home, revision, id, schedule).items():
                _save(opened, f"cleaners-{id}.{kind}", text, str)
        return id


def clock_settle(home, id, clock):
    """reconcile for the held slot of this id, with the home's token."""
    import cleaner
    _credential(Path(home))
    return reconcile(Path(home, "state", cleaner.ROOT.name), id, clock)


def clock_remove(home, units, id, clock):
    """Retire this id, then remove its units and its copy of the target. Refused as retire is, and while a run goes on.

    Given again, also for a retired id, it finishes a removal that was cut. The history stays, and so does a copy that
    another active id has, or another folder in the place of this id's.
    """
    import cleaner
    state = Path(home, "state", cleaner.ROOT.name)

    def pairs():
        return {pair["id"]: pair for pair in _clock_pairs(state)}
    if id not in (found := pairs()):
        raise Refused(f"{id!r} does not belong to the clock")
    copy = Path(found[id]["repo"])
    with _alone(copy.parent / "lock"):
        if not pairs()[id]["retired"]:
            retire(state, id, clock)
        for kind in ("timer", "service"):
            for unit in (Path(units, f"cleaners-{id}.{kind}.new"), Path(units, f"cleaners-{id}.{kind}")):
                if not _gone(unit):
                    os.unlink(unit)
        if any(pair["repo"] == str(copy) and not pair["retired"] for pair in pairs().values()):
            return
        part = copy.with_name("part")
        _clear(part)
        if _same(copy, found[id]["folder"]):
            os.rename(copy, part)
            _clear(part)


def _shown(folder, id, clock):
    """What status says of this id."""
    for pair in status(_name(folder), clock):
        if pair["id"] == id:
            return pair
    raise Refused(f"{id!r} is not enrolled")


def reconcile(state, id, clock, destination=None):
    """Look at the destination for the saved report of the held slot and, once it is confirmed, resolve it as created.

    Without a destination this reads the live one, for a slot of the clock.

    Returns {slot, state, url, reason, simulated}. Anything but created leaves the slot held. It only reads the destination
    and writes no private record. After an interrupted attempt nobody knows who opened the issue it confirms.
    """
    import cleaner
    import delivery
    simulated, (where, github) = destination is not None, destination or (LIVE, cleaner.github)
    mark = SIMULATED if simulated else ""
    with _state(state) as folder:
        held = next((row for row in _shown(folder, id, clock)["slots"] if row["hold"]), None)
        if not held:
            raise Refused(f"{id} holds nothing")
        slot = held["slot"]
        if held["state"] == "running":
            raise Refused(f"the attempt of {slot} is still running")
        # That attempt ended and no other starts while the slot is held, so this file is final.
        report = _saved(folder, f"{id}.report")
        if not isinstance(report, dict) or report.get("slot") != slot:
            raise Refused(NO_REPORT)
        if "proposal" in report:
            raise Refused(BY_PERSON)
        if report.get("destination") != where:
            raise Refused("the report of this slot was for another destination")
        if "transmission" not in report:
            if held["state"] != "interrupted":
                raise Refused("the reply to this report could not be kept, so only a person can settle the slot")
            report |= {"transmission": "unknown", "claimed": {}}
        receipt = delivery.reconcile(report.get("expected"), _reader(github), claimed=report.get("claimed"),
                                     transmission=report["transmission"], simulated=simulated)
        created = receipt["disposition"] == "created"
        if created:
            resolve(_name(folder), id, slot, "created", mark + receipt["url"], _known_by(report["claimed"]))
        disposition = "created" if created else "uncertain"
        return {"slot": slot, "state": disposition, "url": receipt["url"], "reason": mark + REASONS[disposition],
                "simulated": simulated}


def value(state, id, clock, repo, records):
    """What this id's cleaner was worth in repo, named as in the ledger. Writes nothing.

    records is a dict with exactly the lists observations, judgments and minutes, as outcomes.summarize takes them.
    """
    import outcomes
    if not isinstance(records, dict) or records.keys() != {"observations", "judgments", "minutes"}:
        raise Refused("the records need exactly observations, judgments and minutes")
    with _state(state) as folder:
        cleaner, tried, simulated, without, _ = _tried(folder, id, clock)
    return {"cleaner": cleaner, "repo": repo, "summary": outcomes.summarize(cleaner, repo, **records, attempts=tried),
            "simulated": repo in simulated, "other_repositories": sum(row["repo"] != repo for row in tried),
            "without_attempt": dict(without)}


def _tried(folder, id, clock, pairs=None):
    """(the cleaner of this id, its attempts as outcomes takes them, the repositories of the simulated ones, its slots without
    an attempt by state, how many of its slots a person settled). pairs is as _attempts takes it."""
    import outcomes
    pair = _shown(folder, id, clock)  # before the attempts, so one that starts later is left out
    rows = _attempts(folder, id, pairs)
    with contextlib.closing(_load(folder)) as db:
        starts = {row["slot"]: dict(row) for row in
                  db.execute("SELECT slot, at_tip, known_by FROM starts WHERE pair = ?", (id,))}
    slots = {row["slot"]: {"at_tip": None, "known_by": None} | starts.get(row["slot"], {}) | row
             for row in pair["slots"] if row["state"] != "due"}
    rows = {slot: row for slot, row in rows.items() if slot in slots}
    tried = []
    for slot, row in rows.items():
        disposition = outcomes.counts_as(slots[slot], row["level"])
        tried.append({"cleaner": pair["cleaner"], "id": f"{id} {slot}", "disposition": disposition,
                      **{field: row[field] for field in ("repo", "level", "version")},
                      # Nothing found in a copy that nobody compared with the default branch's tip supports nothing.
                      "evidence": row["evidence"] and (bool(slots[slot]["at_tip"]) or disposition != "noop")})
    without = Counter(row["state"] for slot, row in slots.items() if slot not in rows)
    return (pair["cleaner"], tried, {row["repo"] for row in rows.values() if row["simulated"]}, without,
            sum(map(outcomes.by_person, slots.values())))


# What the owner says of one pair of the clock, which findings are right and its minutes, and the pair's summary. What the owner
# said is in <home>/value/, one file for each pair, which only these commands read and write.

NO_PAIR = "the clock of this home never had this pair"
SHARED = "another pair of this home gives its notes the same name, so nobody can tell their findings apart"
NO_ENTRIES = "what you recorded for this pair cannot be read"
NO_FINDING = "this pair has no finding with this code"
OTHER_VERDICT = "this reason belongs to the other verdict; nothing was saved"
KINDS = ("saved", "setup", "triage", "recovery", "upkeep")  # as the owner types them; outcomes calls saved `avoided`
SPENT = f"give each kind once, as <kind>=<minutes so far>, a whole number; the kinds are {', '.join(KINDS)}"


def _pair(home, target, name):
    """(its installs as [(revision, id)], what the names of its notes end with, the name of its entries) of this pair."""
    def ending(target, name):
        return f"-{target}-{name}.txt".replace("/", "-")
    states, pair = Path(home, "state"), (target.lower(), name)
    rows = [(revision, row["id"], (row["target"].lower(), row["cleaner"]))
            for revision in ([] if _gone(states) else sorted(os.listdir(states))) for row in _clock_pairs(states / revision)]
    installs = [(revision, id) for revision, id, other in rows if other == pair]
    if not installs:
        raise Refused(NO_PAIR)
    if any(other != pair and ending(*other) == ending(*pair) for _, _, other in rows):
        raise Refused(SHARED)
    return installs, ending(*pair), f"{name},{pair[0].replace('/', ',')}.json"


def _found(home, installs, end):
    """{code: line} of every finding in the notes of these installs, in the order they were first seen, each line the last one.

    The code is of the line with a line end, which no line has, in place of its line number. Only a line with one `: `, the one
    after that number, is changed so: in any other the number may be part of a name. What follows a note's last line end is
    still being written.
    """
    found, notes = {}, []
    for revision in {revision for revision, _ in installs}:
        runs = Path(home, "engine", revision, "runs")
        notes += [runs / name for name in os.listdir(runs) if name[name.find("-"):].lower() == end]
    for note in sorted(notes, key=lambda note: note.name):  # which begins with its time
        for line in note.read_bytes().split(b"\n")[:-1]:
            same = re.sub(rb":[0-9]+: ", b"\n", line) if line.count(b": ") == 1 else line
            found[hashlib.sha256(same).hexdigest()[:12]] = line
    return found


def _whole(entries):
    """Whether these are entries as the commands write them: every key, code, judgment, kind and number."""
    import outcomes
    return (isinstance(entries, dict) and entries.keys() == {"judgments", "minutes"}
            and all(isinstance(part, dict) for part in entries.values())
            and all(re.fullmatch("[0-9a-f]{12}", code) and isinstance(judgment, list) and len(judgment) in (2, 3)
                    and isinstance(outcomes._instant(judgment[0]), datetime) and isinstance(judgment[1], bool)
                    and all(outcomes.fits(reason, judgment[1]) for reason in judgment[2:])
                    for code, judgment in entries["judgments"].items())
            and all(kind in KINDS and type(number) is int and 0 <= number < 10 ** 9
                    for kind, number in entries["minutes"].items()))


def _entries(folder, file):
    """What the owner recorded: {"judgments": {code: [time, whether it is false]}, "minutes": {kind: number}}, the last judgment
    given at the end, and one with a reason has it as a third item. Nothing when a listing does not have the file, so no
    missing-file error passes for that."""
    if file not in os.listdir(folder):
        return {"judgments": {}, "minutes": {}}
    entries = _saved(folder, file, _once_each)
    if not _whole(entries):
        raise Refused(NO_ENTRIES)
    return entries


def _recorded(home, file):
    """_entries without a change, from a home that may have none."""
    if _gone(Path(home, "value")):
        return {"judgments": {}, "minutes": {}}
    with _opened(Path(home, "value"), os.O_RDONLY | os.O_DIRECTORY) as folder:
        return _entries(folder, file)


@contextlib.contextmanager
def _recording(home, file):
    """The entries, saved when the block ends and as they were when it raises."""
    os.makedirs(Path(home, "value"), 0o700, exist_ok=True)
    with _opened(Path(home, "value"), os.O_RDONLY | os.O_DIRECTORY) as folder, _locked(folder, fcntl.LOCK_EX):
        entries = _entries(folder, file)
        yield entries
        _save(folder, file, entries)


def _reasons(words):
    """Whether each of these words of a command is a reason that a judgment may have."""
    import outcomes
    return all(word in outcomes.REASONS for word in words)


def judge(home, target, name, clock, verdict=None, code=None, reason=None):
    """List the pair's findings or, with a verdict, true or false, record it for the one with this code, with the reason when
    there is one. Returns the lines to print. The list has text of the target, so it is for the owner's screen alone."""
    import outcomes

    def said(judgment):
        return " ".join(["false" if judgment[1] else "true", *(f"({reason})" for reason in judgment[2:])])
    if reason is not None and not outcomes.fits(reason, verdict == "false"):
        raise Refused(OTHER_VERDICT)
    installs, end, file = _pair(home, target, name)
    found = _found(home, installs, end)
    if verdict:
        if code not in found and code not in _recorded(home, file)["judgments"]:  # before the folder is made
            raise Refused(NO_FINDING)
        with _recording(home, file) as entries:
            before = entries["judgments"].pop(code, None)  # one that is given again goes to the end
            entries["judgments"][code] = [_now(clock).isoformat(), verdict == "false", *([] if reason is None else [reason])]
        return [f"{code} {said(entries['judgments'][code])}" + (f", was {said(before)}" if before else "")]
    judged = _recorded(home, file)["judgments"]
    left = [code for code in found if code not in judged]
    lines = [f"{code} {said(judged[code]) if code in judged else '-'} "
             + "".join(c if c.isprintable() else ascii(c)[1:-1] for c in found[code].decode("utf-8", "surrogateescape"))
             for code in [*(code for code in judged if code in found), *left]]
    return [*lines, f"{len(left)} still to judge"]


def minutes(home, target, name, spent):
    """Record the pair's minutes so far, each of spent as <kind>=<number>. Returns the lines to print."""
    given = dict(word.split("=") for word in spent if re.fullmatch(rf"({'|'.join(KINDS)})=[0-9]{{1,9}}", word))
    if len(given) != len(spent):
        raise Refused(SPENT)
    _, _, file = _pair(home, target, name)
    with _recording(home, file) as entries:
        before = dict(entries["minutes"])
        entries["minutes"] |= {kind: int(number) for kind, number in given.items()}
    return [f"{kind} {entries['minutes'][kind]}, was {before.get(kind, 'unknown')}" for kind in given]


def worth(home, target, name, clock):
    """The lines of the pair's summary over all its installs: counts, minutes, fixed words and this project's hashes only."""
    import outcomes
    installs, end, file = _pair(home, target, name)
    # One name for the repository, however each install spelled it.
    pair, tried, without, settled = {"cleaner": name, "repo": f"github.com/{target.lower()}"}, [], Counter(), 0
    for revision, id in installs:
        with _state(Path(home, "state", revision)) as folder:
            # Of a level that is there twice nobody knows which one the attempt had.
            _, attempts, _, others, persons = _tried(folder, id, clock, _once_each)
        tried += [attempt | pair for attempt in attempts]
        without, settled = without + others, settled + persons
    entries = _recorded(home, file)
    judged = entries["judgments"]
    summary = outcomes.summarize(
        **pair, observations=[pair | {"case": code} for code in judged | _found(home, installs, end)],
        judgments=[pair | {"case": code, "ts": ts, "false": false} | ({"reason": reason[0]} if reason else {})
                   for code, (ts, false, *reason) in judged.items()],
        minutes=[pair | {"id": kind, "kind": "avoided" if kind == "saved" else kind, "minutes": number}
                 for kind, number in entries["minutes"].items()], attempts=tried)
    findings, spent = summary["findings"], summary["minutes"]
    last, balance = findings["last"], spent["saved"]

    def counted(counts):
        return ", ".join(f"{word} {counts[word]}" for word in sorted(counts)) or "none"
    lines = [f"findings: {findings['judged']} judged, {findings['false']} false, {findings['pending']} still to judge",
             f"goal 2: {findings['goal']}, {last['false']} false in the last {last['judged']} judged,"
             f" of the {outcomes.WINDOW} it needs",
             "minutes: " + ", ".join(f"{kind} {entries['minutes'].get(kind, 'unknown')}" for kind in KINDS),
             "goal 1: balance " + ("unknown" if balance is None else f"{balance}, {spent['result']}")]
    for group in summary["history"]:
        lines += [f"level {group['level']}, revision {group['version']}: {group['attempts']} attempts",
                  f"  support: {counted(group['supporting'])}", f"  apart: {counted(group['excluded'])}"]
    return [*lines, f"slots without an attempt: {counted(without)}", f"settled by a person: {settled}"]


UNREAD = "a state of this home could not be read"
WORDS = (*DISPOSITIONS, "missed", "due", "running", "interrupted")  # the states of a slot, as status has them


def _once_each(pairs):
    """A JSON object whose keys are each there once. json keeps the last of two."""
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a key is there twice")
    return dict(pairs)


def _moment(text):
    """The time that this text of a record says, or None when it says none."""
    try:
        return _now(lambda: datetime.fromisoformat(text))
    except (TypeError, ValueError, OverflowError):
        return None


def _enrollments(folder, now):
    """{id: (cleaner, owner/repo in small letters, slots)} of the clock's pairs in this open state, retired ones too.

    The slots are those of status at now, each with its day, whether the schedule has it and the state stores it, its row in
    starts and its writes. Raises on anything in the state that cannot be read, on a key that a table has twice, on a row of
    starts with no slot and on a hold that is neither 0 nor 1.
    """
    found = {}
    with contextlib.closing(_load(folder)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Refused(NO_STATE)
        keys = {table: [tuple(row) for row in db.execute(f"SELECT {key} FROM {table}")] for table, key in (
            ("pairs", "id"), ("clocks", "pair"), ("slots", "pair, slot"), ("starts", "pair, slot"))}
        stored = set(keys["slots"])
        # On the rows as they are stored, because from here on the last of two is kept and nobody meets a start with no slot.
        if (any(len(set(rows)) != len(rows) for rows in keys.values()) or not stored.issuperset(keys["starts"])
                or db.execute("SELECT 1 FROM slots WHERE hold IS NOT 0 AND hold IS NOT 1").fetchone()):
            raise Refused(NO_STATE)
        shown = {pair["id"]: pair for pair in status(_name(folder), lambda: now)}
        for row in db.execute("SELECT pair, target, enrolled FROM clocks LEFT JOIN pairs ON id = pair").fetchall():
            id, pair = row["pair"], shown[row["pair"]]
            until = datetime.fromisoformat(pair["retired"]) if pair["retired"] else now
            expected = set(_expected(pair["schedule"], row["enrolled"], until))
            starts = {start["slot"]: dict(start) for start in db.execute("SELECT * FROM starts WHERE pair = ?", (id,))}
            found[id] = pair["cleaner"], row["target"].lower(), [
                slot | {"at": _now(lambda: datetime.fromisoformat(slot["slot"])), "expected": slot["slot"] in expected,
                        "stored": (id, slot["slot"]) in stored, "start": starts.get(slot["slot"], {}),
                        "writes": _writes(folder, db, id, slot["slot"])}
                for slot in pair["slots"]]
    return found


def _complete(slot, attempt, target, revision):
    """Whether this one slot of a day, with its row of the attempts, is all that a complete day needs."""
    start, state, writes = slot["start"], slot["state"], slot["writes"]
    began, allowed, known_by = _moment(start.get("began")), start.get("allowed"), start.get("known_by")
    if state == "created":
        sent = slot["transmission"] == "attempted" and known_by in ("reply", "text")
        least, most = 1, allowed
    else:
        sent = slot["transmission"] == "not_sent" and known_by is None
        least = most = 0
    return (state in ("noop", "created", "reused") and slot["expected"] and not slot["hold"]
            and slot["resolution"] is None and slot["evidence"] is None
            and began is not None and began.replace(second=0, microsecond=0) == slot["at"]
            and start["revision"] == revision and start["destination"] == LIVE
            and attempt is not None and attempt["version"] == revision and attempt["simulated"] is False
            and attempt["repo"].lower() == f"github.com/{target}" and attempt["level"] == "report"
            and type(allowed) is int and allowed >= 1 and sent and type(writes) is int and least <= writes <= most)


def _ended(slot):
    return slot["state"] if slot["state"] in WORDS else "-"


def _told(slot):
    """How the proof prints this slot, a value that is empty or none of its kind as `-`."""
    start, began = slot["start"], _moment(slot["start"].get("began"))
    revision, destination = start.get("revision"), start.get("destination")
    writes, allowed = (str(count) if type(count) is int else "-" for count in (slot["writes"], start.get("allowed")))
    return (f"slot {slot['at']:%H:%M}Z ended {_ended(slot)} started {f'{began:%H:%M:%S}Z' if began else '-'}"
            f" revision {revision if isinstance(revision, str) and validate.COMMIT.fullmatch(revision) else '-'}"
            f" {destination if destination in (LIVE, 'simulated') else 'destination -'}"
            f" writes {'-' if writes == allowed == '-' else f'{writes} of {allowed}'}")


def proof(home, first, revision, ids, clock, daily=False):
    """Whether seven days in a row, from the date first, were complete for every one of these ids at this revision.

    Returns (the lines to print, that verdict). Writes nothing. An id is named by its place, and a line has no path or name.
    A day is complete when its one slot, in all states of the home, was dispatched in its minute by this revision against
    the live destination and ended with nothing pending, and every record of it says so. Whatever is missing, twice,
    contradictory or unreadable never counts. daily gives one line, on the last day that has a slot which is not due.
    """
    folders, states, unread = {}, {}, False
    with contextlib.ExitStack() as held:
        try:
            names = sorted(os.listdir(Path(home, "state")))
        except OSError:
            names, unread = [], True
        for name in names:
            try:
                folder = held.enter_context(_opened(Path(home, "state", name), os.O_RDONLY | os.O_DIRECTORY))
                held.enter_context(_locked(folder, fcntl.LOCK_SH))
                folders[name] = folder
            except OSError:
                unread = True
        now = _now(clock)
        for name, folder in folders.items():
            try:
                if not (_absent(folder, "routine.db") and _absent(folder, "routine.db")):  # a cut install leaves none
                    states[name] = _enrollments(folder, now)
            except Exception:  # whatever it is, this state may have an entry for any pair
                unread = True
        given, pairs = states.get(revision, {}), []
        whose = [given[id][:2] if id in given else None for id in ids]
        for id, pair in zip(ids, whose):
            attempts, days = {}, {first + timedelta(days=number): [] for number in range(7)}
            with contextlib.suppress(Exception):  # without its attempts no day is complete
                attempts = _attempts(folders[revision], id, _once_each)
                if not attempts.keys() <= {slot["slot"] for slot in given[id][2] if slot["stored"]}:
                    attempts = {}
            for name, state in states.items():
                for other, (*same, slots) in state.items():
                    for slot in slots if pair == tuple(same) else ():
                        if slot["at"].date() in days:
                            days[slot["at"].date()].append(slot | {"own": (name, other) == (revision, id)})
            pairs.append({day: (sorted(slots, key=lambda slot: slot["at"]), not unread and whose.count(pair) == 1
                                and len(slots) == 1 and slots[0]["own"]
                                and _complete(slots[0], attempts.get(slots[0]["slot"]), pair[1], revision))
                          for day, slots in days.items()})
    done = {day: [pair[day][1] for pair in pairs] for day in days}
    if daily:
        day = max((day for pair in pairs for day, (slots, _) in pair.items()
                   if any(slot["state"] != "due" for slot in slots)), default=None)
        ended = Counter(_ended(slot) for pair in pairs for slot in (pair[day][0] if day else ()))
        lines = [", ".join([f"{day or '-'}: {sum(done.get(day, ()))} of {len(ids)} ended with nothing pending",
                            *(f"{word} {ended[word]}" for word in WORDS if ended[word])])
                 + f"; {sum(map(all, done.values()))} of 7 days complete"]
    else:
        lines = [f"pair {place} {day} {told}: {'complete' if whole else f'not complete, {word}'}"
                 for place, pair in enumerate(pairs, 1) for day, (slots, whole) in pair.items()
                 for told, word in [(_told(slot), _ended(slot)) for slot in slots] or [
                     ("slot - ended - started - revision - destination - writes -", "-")]]
        lines.append(f"{sum(map(sum, done.values()))} of {7 * len(ids)} complete")
    return lines + [UNREAD] * unread, all(map(all, done.values()))


def _day(text):
    """The date that this argument of a command names, or None."""
    with contextlib.suppress(ValueError):  # no such date
        return date.fromisoformat(text) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) else None


def main(argv):
    try:
        # A parent that ignores it hands that on, and then no failed git, detector or cage is seen.
        if argv[1:2] == ["clock"] and signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        match argv[1:]:
            case ["enroll", state, repo, name, schedule]:
                print(enroll(state, repo, name, schedule, _utc))
            case ["tick", state, id] | ["clock", "run", state, id]:
                done = (clock_run if argv[1] == "clock" else tick)(state, id, _utc)
                print(f"{done['slot']} {done['state']}: {done['reason']}" if done else "nothing was due")
                return 1 if done and done["state"] in ("blocked", "failed", "uncertain", "missed") else 0
            case ["clock", "engine", home, source, revision] if validate.COMMIT.fullmatch(revision):
                clock_engine(home, source, revision)
            case ["clock", "token", home]:
                clock_token(home, sys.stdin.read())
            case ["clock", "token", "--remove", home, target, name]:
                clock_credential(home, target, name)
            case ["clock", "token", home, target, name]:
                clock_credential(home, target, name, sys.stdin.read())
            case ["clock", "add", home, units, target, name, schedule, pin]:
                print(clock_add(home, units, target, name, schedule, pin, _utc))
            case ["clock", "settle", home, id]:
                done = clock_settle(home, id, _utc)
                print(f"{done['slot']} {done['state']}: {done['reason']}")
                return 0 if done["state"] == "created" else 1
            case ["clock", "remove", home, units, id]:
                clock_remove(home, units, id, _utc)
            case ["status", state]:
                print(json.dumps(overview(state, _utc), indent=2))
            case ["value", state, id, repo, records]:
                print(json.dumps(value(state, id, _utc, repo, json.loads(Path(records).read_text(encoding="utf-8"))), indent=2))
            case ["value", home, target, name]:
                print(*worth(home, target, name, _utc), sep="\n")
            case (["judge", home, target, name] | ["judge", home, target, name, "true" | "false", _]
                  | ["judge", home, target, name, "true" | "false", _, _]) if _reasons(argv[7:]):
                print(*judge(home, target, name, _utc, *argv[5:]), sep="\n")
            case ["minutes", home, target, name, _, *_]:
                print(*minutes(home, target, name, argv[5:]), sep="\n")
            case ["pause", state, id]:
                pause(state, id)
            case ["resume", state, id]:
                resume(state, id)
            case ["retire", state, id]:
                retire(state, id, _utc)
            case ["resolve", state, id, slot, disposition, evidence]:
                if disposition not in ("failed", "blocked"):
                    raise Refused("this command only acknowledges a slot as failed or blocked")
                resolve(state, id, slot, disposition, evidence)
            case (["proof", "--daily", home, first, revision, *ids] | ["proof", home, first, revision, *ids]) if (
                    ids and _day(first) and validate.COMMIT.fullmatch(revision)):
                lines, whole = proof(home, _day(first), revision, ids, _utc, argv[2] == "--daily")
                print(*lines, sep="\n")
                return 0 if whole else 1
            case _:
                print(USAGE, file=sys.stderr)
                return 2
        return 0
    except Refused as error:
        print(error, file=sys.stderr)
    except Exception as error:  # its text could name a file, a finding or an address
        print(f"{type(error).__name__}; read `status` before you go on", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
