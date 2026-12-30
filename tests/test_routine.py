import contextlib
import fcntl
import hashlib
import io
import itertools
import json
import multiprocessing
import os
import pathlib
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cleaner  # noqa: E402
import routine  # noqa: E402
import suspension  # noqa: E402

EXAMPLE = "0 18 * * 1-5"  # schema/example.cleaners.toml
RULES = '[privacy]\nproviders = ["claude"]\n[cleaners.docs-refs]\nenabled = {enabled}\nlevel = "{level}"\n{more}'


def at(day, clock="18:00"):
    """A fixed clock in December 2026. The 25th is a Friday, the 28th a Monday."""
    hour, minute = map(int, clock.split(":"))
    return lambda: datetime(2026, 12, day, hour, minute, 30, tzinfo=timezone.utc)


class Fixed:
    """The same clock for another process, which gets it pickled."""

    def __init__(self, day):
        self.day = day

    def __call__(self):
        return at(self.day)()


def slot(day, clock="18:00"):
    return f"2026-12-{day:02}T{clock}:00+00:00"


def contend(state, id, log, barrier):
    """A second process: it starts with the others and appends one line per execution."""
    def callback(pair, when):
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"{pair[1]} {when}\n")
        return "noop"
    barrier.wait(30)
    routine.run_due(state, id, at(28), callback)


def die(state, id):
    routine.run_due(state, id, at(28), lambda pair, when: os.kill(os.getpid(), signal.SIGKILL))


POINTS = ("before it", "empty", "half written", "not flushed", "flushed", "renamed", "folder flushed")


def killed_at(point, number=1):
    """Patches that kill this process at one of POINTS of its given write of the state."""
    unlink, fsync, replace, writes = os.unlink, os.fsync, os.replace, []

    def here(name):
        return name == point and len(writes) == number

    def die_here(name):
        if here(name):
            os.kill(os.getpid(), signal.SIGKILL)

    def counted_unlink(path, **more):
        if path == "routine.new":
            writes.append(path)
            die_here("before it")
        unlink(path, **more)

    def sync(file):
        if stat.S_ISDIR(os.fstat(file).st_mode):
            fsync(file)
            return die_here("folder flushed")
        size = os.fstat(file).st_size
        for name, part in (("empty", 0), ("half written", size // 2)):
            if here(name):
                os.ftruncate(file, part)
            die_here(name)
        die_here("not flushed")
        fsync(file)
        die_here("flushed")

    def rename(*args, **more):
        replace(*args, **more)
        die_here("renamed")

    return mock.patch.multiple(os, unlink=counted_unlink, fsync=sync, replace=rename)


def die_writing(state, _):
    """Die in a big write, with a part of it in the new file."""
    with routine._state(state) as folder, killed_at("half written"), routine._write(folder) as db:
        db.execute("UPDATE pairs SET paused = 1")
        db.executemany("INSERT INTO slots (pair, slot, state) SELECT id, ?, 'noop' FROM pairs", [(n,) for n in range(2000)])


def die_in(operation, point, number, *args):
    """Die at one point of the given write of enroll, run_due, retire and so on."""
    with killed_at(point, number):
        getattr(routine, operation)(*args)


def die_running(state, id, point, number):
    with killed_at(point, number):
        routine.run_due(state, id, at(28), noop)


def noop(pair, when):
    return "noop"


def die_reading(state, temp):
    """Die in a status, right after it read its copy, with the system's temporary folder in a target."""
    load = routine._load

    def load_and_die(*args):
        load(*args)
        os.kill(os.getpid(), signal.SIGKILL)

    os.environ["TMPDIR"] = str(temp)
    with mock.patch.object(routine, "_load", load_and_die):
        routine.status(state, at(28))


def die_in_transaction(state, id, number, committed):
    """Die in a run_due, with its given transaction complete but not committed, or just committed."""
    write, count = routine._write, itertools.count(1)

    @contextlib.contextmanager
    def write_and_die(*args):
        mine = next(count) == number
        with write(*args) as db:
            yield db
            if mine and not committed:
                os.kill(os.getpid(), signal.SIGKILL)
        if mine:
            os.kill(os.getpid(), signal.SIGKILL)

    with mock.patch.object(routine, "_write", write_and_die):
        routine.run_due(state, id, at(28), lambda pair, when: "noop")


def watch_status(state, temp, out):
    """A status in a new process that reports every write Python was asked for, and what the status answered."""
    writes, temp = [], str(temp)

    def hook(event, args):
        if event == "open" and args[2] and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            writes.append((event, str(args[0])))
        elif event == "sqlite3.connect" and args[0] != ":memory:" and "mode=ro" not in str(args[0]):
            writes.append((event, str(args[0])))
        elif event in ("os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.link", "os.symlink", "os.chmod", "os.utime",
                       "os.truncate", "tempfile.mkdtemp", "tempfile.mkstemp", "shutil.copyfile", "subprocess.Popen"):
            writes.append((event, str(args[0])))

    os.environ["TMPDIR"] = tempfile.tempdir = temp
    sys.addaudithook(hook)
    try:
        answer = routine.status(state, at(28))
    except Exception as error:
        answer = repr(error)
    seen = list(writes)
    out.put((answer, seen))


def settle(state, id, day, answer):
    """One slot in its own process, so the next one knows only what is on disk."""
    routine.run_due(state, id, at(day), lambda pair, when: answer)


def contend_enrolling(state, repo, barrier):
    barrier.wait(30)
    routine.enroll(state, repo, "docs-refs", EXAMPLE, at(28))


def contend_resolving(state, id, barrier, out):
    barrier.wait(30)
    try:
        routine.resolve(state, id, slot(28), "failed", "the destination has no report")
        out.put("resolved")
    except routine.Refused as error:
        out.put(str(error))


def contend_or_refuse(*args):
    with contextlib.suppress(routine.Refused):
        contend(*args)


def contend_for_an_id(state, repo, barrier, out):
    barrier.wait(30)
    out.put(routine.enroll(state, repo, "docs-refs", EXAMPLE, at(26)))


def contend_retiring(state, id, day, barrier, out):
    barrier.wait(30)
    try:
        routine.retire(state, id, at(day))
        out.put("retired")
    except routine.Refused as error:
        out.put(str(error))


def occupy(state, entered, leave):
    fcntl.flock(os.open(state, os.O_RDONLY | os.O_DIRECTORY), fcntl.LOCK_EX)
    entered.set()
    leave.wait(30)


def die_enrolling(state, repo):
    def clock():
        os.kill(os.getpid(), signal.SIGKILL)
    routine.enroll(state, repo, "docs-refs", EXAMPLE, clock)


def linger(state, id, entered, leave):
    def callback(pair, when):
        entered.set()
        leave.wait(30)
        return "noop"
    routine.run_due(state, id, at(28), callback)


def fork_during(state, id, moment, ending, ready, leave, log):
    """An owner that forks at one moment of a call. The child stays and the owner dies, or the child ends and it goes on."""
    main, opened, clocks, forked = os.getpid(), {}, [], []
    real_open, real_close = os.open, os.close

    def fork():
        forked.append(1)
        child = os.fork()
        if child:
            if ending == "stays":
                if moment == "a signal in the child":
                    os.waitpid(child, 0)  # it stops half way through giving up, and has the other copies until it is gone
                return
            os.waitpid(child, 0)
            if ending == "nobody":
                return
            ready.set()
            leave.wait(30)
        elif ending == "stays":
            if moment == "a signal in the child":
                os._exit(1)  # its own child is the one that stays
            log.with_suffix(".child").write_text(str(os.getpid()))
            ready.set()
            leave.wait(30)
            os._exit(0)
        elif ending == "nobody":
            os._exit(0)
        elif ending == "leaves":
            os._exit(0)
        else:
            os.dup2(os.open(os.devnull, os.O_WRONLY), 2)  # its traceback is expected
            for _ in range(9):  # files of its own, which take every free number
                real_open(state, os.O_RDONLY)
            if ending == "unwinds":
                raise SystemExit(0)

    def happen(now):
        if now != moment or forked or os.getpid() != main:
            return
        if moment in ("callback of a thread", "opening", "closing", "looking at an owner"):
            thread = threading.Thread(target=fork)
            thread.start()
            thread.join(0.5)  # opening and closing keep a fork waiting, so it comes right after them
            opened["thread"] = thread
        elif moment.startswith("a signal"):  # its handler forks in this same thread, which nothing keeps waiting
            signal.signal(signal.SIGUSR1, lambda *_: fork())
            signal.raise_signal(signal.SIGUSR1)
            opened["signal"] = ending in ("stays", "nobody")  # then the owner dies later, with the lock
        else:
            fork()
            if ending in ("stays", "nobody"):
                die_with_the_child()

    def die_with_the_child():
        if "thread" in opened:
            opened["thread"].join(30)
        if ending == "stays":
            ready.wait(30)
        os.kill(main, signal.SIGKILL)

    def opening(path, *args, **more):
        handle = real_open(path, *args, **more)
        if str(path).endswith(".lock"):
            opened["lock"] = handle
            happen("opening")
            happen("a signal opening the lock")
        elif str(path) == str(state):
            happen("a signal opening the state")
        return handle

    def closing(handle):
        if handle == opened.get("lock"):
            happen("closing")
            happen("a signal closing the lock")
        real_close(handle)
        if moment.startswith("a signal opening") and forked and os.getpid() == main and "taken" not in opened:
            opened["taken"] = real_open(os.devnull, os.O_RDONLY)  # so the next try gets another number
        if moment == "a signal in the child" and ending == "stays" and os.getpid() != main and len(forked) == 1 \
                and handle in routine._ours:  # the first copy it gives up; other hooks close files of their own
            forked.append(1)
            signal.signal(signal.SIGUSR1, lambda *_: fork_again())
            signal.raise_signal(signal.SIGUSR1)

    def fork_again():
        if os.fork():
            os._exit(0)
        log.with_suffix(".child").write_text(str(os.getpid()))
        ready.set()
        leave.wait(30)
        os._exit(0)

    def clock():
        clocks.append(1)
        happen("first clock" if len(clocks) == 1 else "last clock")
        if len(clocks) == 2:
            happen("a signal in the child")
        if moment in ("a signal opening the state", "a signal in the child") and opened.get("signal"):
            die_with_the_child()
        return at(28)()

    def callback(pair, when):
        with open(log, "a", encoding="utf-8") as file:
            file.write(f"{when}\n")
        happen("callback")
        happen("callback of a thread")
        if "thread" in opened or opened.get("signal"):
            die_with_the_child()
        return "noop"

    def flock(handle, how):
        if how == fcntl.LOCK_UN and handle == opened.get("lock"):
            happen("a signal unlocking the lock")
            if moment == "a signal unlocking the lock" and opened.get("signal"):
                die_with_the_child()
        real_flock(handle, how)
        if how == fcntl.LOCK_EX and "thread" in opened:
            opened["thread"].join(30)  # it has forked before the owner starts git, whose pipes the child would keep open
        if how == fcntl.LOCK_SH | fcntl.LOCK_NB and opened.get("lock") in (handle, getattr(handle, "fileno", int)()):
            happen("looking at an owner")

    real_flock, descriptors = fcntl.flock, os.listdir("/proc/self/fd")
    with mock.patch.multiple(os, open=opening, close=closing), mock.patch.object(fcntl, "flock", flock):
        if moment == "enrolling":
            clocks.append(1)
            routine.enroll(state, id, "docs-refs", EXAMPLE, lambda: happen("enrolling") or at(28)())
        elif moment == "retiring":
            routine.retire(state, id, lambda: happen("retiring") or at(28)())
        elif moment in ("status", "looking at an owner"):
            routine.status(state, lambda: happen("status") or at(28)())
        else:
            routine.run_due(state, id, clock, callback)
    if ending in ("stays", "nobody"):
        die_with_the_child()
    if "taken" in opened:
        os.close(opened["taken"])
    if (os.listdir("/proc/self/fd"), routine._ours) != (descriptors, set()):
        raise AssertionError("the call left a descriptor open or noted")


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.state = self.folder / "state"
        self.calls = []
        self.ids = {}
        self.answer = "noop"
        self.repo = self.target("one")

    def target(self, name, schedule=EXAMPLE):
        repo = self.folder / name
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        self.rules(repo, schedule=schedule)
        return repo

    def rules(self, repo=None, enabled="true", level="shadow", schedule=EXAMPLE, more=""):
        more += f'schedule = "{schedule}"\n' if schedule else ""
        (repo or self.repo).joinpath(".cleaners.toml").write_text(
            RULES.format(enabled=enabled, level=level, more=more), encoding="utf-8")

    def enroll(self, repo=None, schedule=EXAMPLE, clock=at(24, "19:00")):
        id = routine.enroll(self.state, repo or self.repo, "docs-refs", schedule, clock)
        self.ids[self.state, str(repo or self.repo)] = id
        return id

    def id(self, repo=None):
        """The id the last enrollment of this target returned."""
        return self.ids[self.state, str(repo or self.repo)]

    def spy(self, pair, when):
        self.calls.append((pair, when))
        return self.answer

    def run_due(self, clock, repo=None):
        return routine.run_due(self.state, self.id(repo), clock, self.spy)

    def status(self, clock, repo=None):
        return next(p for p in routine.status(self.state, clock) if p["id"] == self.id(repo))

    def states(self, clock, repo=None):
        return {row["slot"]: row["state"] for row in self.status(clock, repo)["slots"]}

    def resolve(self, when, disposition):
        routine.resolve(self.state, self.id(), when, disposition, "the owner looked at the destination")

    def process(self, target, *args):
        process = self.spawn.Process(target=target, args=args)
        process.start()
        self.addCleanup(process.join, 5)
        self.addCleanup(process.kill)
        return process

    spawn = multiprocessing.get_context("spawn")

    def crash(self, target=die):
        process = self.process(target, self.state, self.id() if self.ids else self.repo)
        process.join(30)
        self.assertEqual(process.exitcode, -signal.SIGKILL)

    def files(self):
        return {file.name: file.read_bytes() for file in self.state.iterdir()}

    def database(self, statement):
        with contextlib.closing(sqlite3.connect(self.state / "routine.db")) as db, db:
            db.execute(statement)


class Schedule(Base):
    def test_a01_the_example_runs_only_in_its_minute_on_weekdays(self):
        self.assertIn(f'schedule = "{EXAMPLE}"', (ROOT / "schema/example.cleaners.toml").read_text(encoding="utf-8"))
        self.enroll()
        for clock in (at(25, "17:59"), at(25, "18:01"), at(26), at(27), at(28, "17:59")):
            self.assertIsNone(self.run_due(clock))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_due(at(28)), {"slot": slot(28), "state": "noop", "reason": ""})
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])

    def test_a01_a_daily_schedule_runs_at_the_weekend(self):
        self.rules(schedule="5 7 * * *")
        self.enroll(schedule="5 7 * * *")
        self.assertEqual(self.run_due(at(26, "07:05"))["state"], "noop")
        self.assertEqual(self.run_due(at(27, "07:05"))["state"], "noop")

    def test_a01_a_local_clock_is_read_as_utc_and_one_without_offset_refused(self):
        self.enroll()
        self.assertEqual(self.run_due(lambda: at(28)().astimezone(timezone(timedelta(hours=-3))))["slot"], slot(28))
        with self.assertRaisesRegex(ValueError, "offset"):
            self.run_due(lambda: datetime(2026, 12, 29, 18))

    def test_a01_no_schedule_runs_nothing(self):
        self.rules(schedule=None)
        with self.assertRaisesRegex(routine.Refused, "unsupported schedule"):
            self.enroll(schedule=None)
        self.assertFalse(self.state.exists())

    def test_a01_unsupported_expressions_are_refused_and_manual_runs_go_on(self):
        for schedule in ("*/5 * * * *", "0 18 1 * *", "0 18 * 1 *", "0 18 * * 1", "0 18 * * MON-FRI", "0,30 18 * * *",
                         "60 18 * * *", "0 24 * * *", "0 18 * *", "0 18 * * *\n", "١ 18 * * *", "push", "@daily"):
            with self.subTest(schedule), self.assertRaisesRegex(routine.Refused, "unsupported schedule"):
                self.enroll(schedule=schedule)
        self.assertFalse(self.state.exists())
        self.rules(schedule="*/5 * * * *")
        (self.repo / "README.md").write_text("[x](gone.md)\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        out = io.StringIO()
        with mock.patch.object(cleaner, "RUNS", self.folder / "runs"), contextlib.redirect_stdout(out):
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 0)
        self.assertIn("would report 1", out.getvalue())


class Once(Base):
    def test_a02_simultaneous_processes_run_a_slot_once_and_another_pair_runs_too(self):
        two = self.target("two")
        self.enroll()
        self.enroll(two)
        barrier = self.spawn.Barrier(6)
        logs = [self.folder / "one.log", self.folder / "two.log"]
        processes = [self.process(contend, self.state, self.id(repo), log, barrier)
                     for repo, log in zip((self.repo, two), logs) for _ in range(3)]
        for process in processes:
            process.join(60)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual([log.read_text(encoding="utf-8") for log in logs], [f"docs-refs {slot(28)}\n"] * 2)

    def test_a02_a_repeat_or_an_earlier_clock_does_not_run_a_slot_again(self):
        self.enroll()
        self.run_due(at(28))
        self.assertIsNone(self.run_due(at(28)))
        self.run_due(at(29))
        self.assertIsNone(self.run_due(at(28)))
        self.assertEqual([when for _, when in self.calls], [slot(28), slot(29)])

    def test_a02_nothing_starts_while_another_process_keeps_the_state(self):
        self.enroll()
        entered, leave = self.spawn.Event(), self.spawn.Event()
        process = self.process(occupy, self.state, entered, leave)
        self.assertTrue(entered.wait(30))
        refused = None
        with mock.patch.object(routine, "WAIT", 0):
            try:
                self.run_due(at(28))
            except routine.Refused as error:
                refused = str(error)
        self.assertEqual(self.calls, [])
        self.assertIn("stayed busy", refused)
        leave.set()
        process.join(30)
        self.assertEqual(self.run_due(at(28))["state"], "noop")
        self.assertEqual(len(self.calls), 1)

    def test_a02_a_running_pair_leaves_another_free_and_cannot_be_resolved(self):
        two = self.target("two")
        self.enroll()
        self.enroll(two)
        entered, leave = self.spawn.Event(), self.spawn.Event()
        process = self.process(linger, self.state, self.id(), entered, leave)
        self.assertTrue(entered.wait(30))
        self.assertEqual(self.states(at(28))[slot(28)], "running")
        self.assertIsNone(self.run_due(at(28)))
        with self.assertRaisesRegex(routine.Refused, "still running"):
            self.resolve(slot(28), "failed")
        self.assertEqual(self.run_due(at(28), two)["state"], "noop")
        leave.set()
        process.join(30)
        self.assertEqual(self.states(at(28))[slot(28)], "noop")


class Forked(Base):
    """A lock ends with the call that took it, whatever copies of its descriptors a fork made."""

    def locked(self):
        """The names in the state, "." for the folder, that somebody has locked in any way. Asks the system alone."""
        names = []
        for path in (self.state, *sorted(self.state.glob("*.lock"))):
            handle = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                names.append("." if path == self.state else "owner")
            finally:
                os.close(handle)
        return names

    def fork(self, moment, ending):
        self.state = self.folder / f"state-{moment}-{ending}"
        id, log = self.enroll(), self.folder / f"{moment}-{ending}"
        if moment == "looking at an owner":  # which needs an attempt that was interrupted
            self.crash()
        ready, leave = self.spawn.Event(), self.spawn.Event()
        owner = self.process(fork_during, self.state, self.repo if moment == "enrolling" else id, moment, ending, ready,
                             leave, log)
        self.addCleanup(leave.set)  # before the kill, because it waits for whoever waits for it
        return owner, ready, leave, log

    def test_a_forked_child_keeps_no_lock_of_a_dead_owner(self):
        for moment, state in (("first clock", "due"), ("last clock", "interrupted"), ("callback", "interrupted"),
                              ("callback of a thread", "interrupted"), ("opening", "interrupted"), ("closing", "noop"),
                              ("enrolling", "due"), ("retiring", "due"), ("status", "due"),
                              ("looking at an owner", "interrupted"), ("a signal opening the state", "due"),
                              ("a signal opening the lock", "interrupted"), ("a signal closing the lock", "noop"),
                              ("a signal unlocking the lock", "noop"), ("a signal in the child", "interrupted")):
            for ending in ("nobody", "stays"):  # the control has no child when the owner is dead
                with self.subTest(moment, ending=ending):
                    owner, ready, leave, log = self.fork(moment, ending)
                    deadline = time.monotonic() + 30  # join would also wait for the child, which has its pipe
                    while owner.exitcode is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(owner.exitcode, -signal.SIGKILL)
                    if ending == "stays":
                        os.kill(int(log.with_suffix(".child").read_text()), 0)  # the child is there
                    self.assertEqual(self.locked(), [])
                    self.assertEqual(self.states(at(28))[slot(28)], state)
                    if state == "interrupted":
                        self.resolve(slot(28), "failed")
                    self.assertEqual(self.run_due(at(29))["state"], "noop")
                    leave.set()

    def test_a_forked_child_releases_no_lock_of_a_live_owner_and_cannot_go_on_with_its_call(self):
        for moment, locks in (("first clock", ["."]), ("last clock", [".", "owner"]), ("callback", ["owner"]),
                              ("enrolling", ["."]), ("retiring", ["."]), ("status", ["."]),
                              ("a signal opening the state", []), ("a signal opening the lock", ["."])):
            for ending in ("leaves", "unwinds", "goes on"):  # the first is the control
                with self.subTest(moment, ending=ending):
                    owner, ready, leave, log = self.fork(moment, ending)
                    self.assertTrue(ready.wait(30))
                    self.assertEqual(self.locked(), locks)
                    leave.set()
                    owner.join(30)
                    self.assertEqual((owner.exitcode, self.locked()), (0, []))
                    if moment not in ("enrolling", "retiring", "status"):
                        self.assertEqual(log.read_text(encoding="utf-8"), f"{slot(28)}\n")
                        self.assertEqual(self.states(at(28))[slot(28)], "noop")

    def test_a_child_forked_during_the_callback_reads_the_target_and_the_state(self):
        (self.repo / "name").write_text("one")
        self.enroll()
        read, write = os.pipe()

        def callback(pair, when):
            child = os.fork()
            if not child:
                with contextlib.suppress(BaseException):
                    seen = (pathlib.Path(pair[0].folder) / "name").read_text(), self.states(at(28))[slot(28)]
                    os.write(write, repr(seen).encode())
                os._exit(0)
            os.waitpid(child, 0)
            return "noop"

        self.assertEqual(routine.run_due(self.state, self.id(), at(28), callback)["state"], "noop")
        os.close(write)
        with open(read, "rb") as answer:
            self.assertEqual(answer.read().decode(), repr(("one", "running")))

    def test_a_child_of_a_forked_child_keeps_the_files_its_parent_opened_on_the_old_numbers(self):
        name, seen = self.folder / "name", self.folder / "seen"
        name.write_text("one")
        self.enroll()

        def read(files):
            with contextlib.suppress(OSError):
                return [os.pread(file, 9, 0) for file in files]

        def callback(pair, when):
            child, numbers = os.fork(), set(routine._ours)
            if not child:
                with contextlib.suppress(BaseException):
                    os.closerange(3, 64)  # as a daemon does
                    files = [os.open(name, os.O_RDONLY) for _ in range(40)]
                    control = read(files) == [b"one"] * 40
                    if not os.fork():
                        seen.write_text(repr((control, read(files) == [b"one"] * 40)))
                        os._exit(0)
                    os.wait()
                os._exit(0)
            os.waitpid(child, 0)
            self.assertTrue(numbers and numbers <= set(range(3, 43)), numbers)  # so the files took them
            return "noop"

        self.assertEqual(routine.run_due(self.state, self.id(), at(28), callback)["state"], "noop")
        self.assertEqual(seen.read_text(), "(True, True)")


class Missed(Base):
    def test_a03_downtime_marks_missed_slots_and_starts_only_the_current_one(self):
        self.enroll()
        self.run_due(at(25))
        self.assertEqual(self.run_due(at(30))["slot"], slot(30))
        self.assertEqual([when for _, when in self.calls], [slot(25), slot(30)])
        self.database("UPDATE pairs SET enrolled = '2026-12-30T18:00:30+00:00'")  # so the rows alone answer
        self.assertEqual(self.states(at(30)), {slot(25): "noop", slot(28): "missed", slot(29): "missed", slot(30): "noop"})

    def test_a03_status_tells_expected_from_observed_and_writes_nothing(self):
        self.enroll()
        self.assertIsNone(self.status(at(25, "17:59"))["last_expected"])
        self.assertEqual(self.status(at(25))["last_expected"]["state"], "due")
        before = self.files()
        never = self.status(at(28, "18:01"))
        self.assertEqual((never["last_expected"]["slot"], never["last_expected"]["state"]), (slot(28), "missed"))
        self.assertIsNone(never["last_observed"])
        self.assertEqual(self.files(), before)
        self.run_due(at(28))
        later = self.status(at(29, "19:00"))
        self.assertEqual((later["last_expected"]["slot"], later["last_expected"]["state"]), (slot(29), "missed"))
        self.assertEqual((later["last_observed"]["slot"], later["last_observed"]["state"]), (slot(28), "noop"))

    def test_a03_status_shows_an_interrupted_slot(self):
        self.enroll()
        self.crash()
        pair = self.status(at(28))
        self.assertEqual(pair["last_observed"]["state"], "interrupted")
        self.assertTrue(pair["held"])

    def test_a03_status_reads_past_a_killed_write_and_leaves_it_as_it_was(self):
        self.enroll()
        self.run_due(at(25))
        expected = routine.status(self.state, at(28))
        clean = self.files()["routine.db"]
        self.crash(die_writing)
        before = self.files()
        self.assertEqual(before["routine.db"], clean)
        self.assertGreater(len(before["routine.new"]), len(clean))
        self.assertEqual(routine.status(self.state, at(28)), expected)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_due(at(28))["state"], "noop")  # the next writer goes on from the original
        self.assertEqual(self.states(at(28)), {slot(25): "noop", slot(28): "noop"})

    def test_a03_a_killed_first_enrollment_reads_as_no_state(self):
        self.crash(die_enrolling)
        with self.assertRaisesRegex(routine.Refused, "no routine state"):
            routine.status(self.state, at(28))
        self.assertEqual(self.files(), {})  # it can also die later, in its write
        (self.state / "routine.new").write_bytes(b"SQLite")
        with self.assertRaisesRegex(routine.Refused, "no routine state"):
            routine.status(self.state, at(28))
        self.enroll()
        self.assertEqual(self.states(at(25)), {slot(25): "due"})

    def test_a03_status_is_one_moment_while_a_slot_is_resolved_and_the_next_starts(self):
        self.enroll()
        self.crash()
        entered, leave, live, threads = threading.Event(), threading.Event(), routine._live, []

        def callback(pair, when):
            entered.set()
            leave.wait(30)
            return "noop"

        def go_on():
            self.resolve(slot(28), "failed")
            routine.run_due(self.state, self.id(), at(29), callback)

        def probe(state, pair):
            alive = live(state, pair)
            if not threads:  # right after the status looked at the dead attempt
                threads.append(threading.Thread(target=go_on))
                threads[0].start()
                entered.wait(1)
            return alive

        self.addCleanup(lambda: [thread.join(30) for thread in threads])
        self.addCleanup(leave.set)
        with mock.patch.object(routine, "_live", probe):
            self.assertEqual(self.states(at(29)), {slot(25): "missed", slot(28): "interrupted", slot(29): "due"})
        self.assertTrue(entered.wait(30))
        self.assertEqual(self.states(at(29)), {slot(25): "missed", slot(28): "interrupted", slot(29): "running"})

    def test_a03_an_attempt_that_ends_during_a_status_is_not_called_interrupted(self):
        self.enroll()
        entered, leave, live = threading.Event(), threading.Event(), routine._live

        def callback(pair, when):
            entered.set()
            leave.wait(30)
            return "noop"

        def probe(state, pair):
            leave.set()
            thread.join(1)  # with the status looking, the end cannot be recorded yet
            return live(state, pair)

        thread = threading.Thread(target=routine.run_due, args=(self.state, self.id(), at(28), callback))
        thread.start()
        self.assertTrue(entered.wait(30))
        with mock.patch.object(routine, "_live", probe):
            self.assertEqual(self.states(at(28))[slot(28)], "running")
        thread.join(30)
        self.assertEqual(self.states(at(28))[slot(28)], "noop")

    def test_a03_status_never_combines_owners_that_were_not_alive_together(self):
        two, entered, leave = self.target("two"), [self.spawn.Event(), self.spawn.Event()], self.spawn.Event()
        for repo in (self.repo, two):
            self.enroll(repo)
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                self.database("DELETE FROM slots")
                owners, live, looks = [], routine._live, []
                for repo, event in zip((self.repo, two), entered):
                    event.clear()
                    owners.append(self.process(linger, self.state, self.id(repo), event, leave))
                    self.assertTrue(event.wait(30))
                self.assertEqual([p["last_observed"]["state"] for p in routine.status(self.state, at(28))], ["running"] * 2)
                moments = [["running"] * 2, ["interrupted" if n == order[0] else "running" for n in (0, 1)],
                           ["interrupted"] * 2]

                def probe(state, pair):
                    alive = live(state, pair)
                    if not looks:  # right after the first look, the owners die one after the other
                        for n in order:
                            owners[n].kill()
                            owners[n].join(30)
                    looks.append(pair["id"])
                    return alive

                with mock.patch.object(routine, "_live", probe):
                    seen = [p["last_observed"]["state"] for p in routine.status(self.state, at(28))]
                self.assertIn(seen, moments)
                self.assertEqual([p["last_observed"]["state"] for p in routine.status(self.state, at(28))], moments[2])

    def test_a03_status_is_one_moment_when_the_minute_ends_or_an_owner_dies_during_it(self):
        two, entered, leave = self.target("two"), self.spawn.Event(), self.spawn.Event()
        self.enroll()
        self.enroll(two)
        for events in ((), ("minute",), ("death",), ("minute", "death"), ("death", "minute")):
            with self.subTest(events):
                self.database("DELETE FROM slots")
                entered.clear()
                owner = self.process(linger, self.state, self.id(), entered, leave)
                self.assertTrue(entered.wait(30))
                now, reads = [at(28)().replace(second=59, microsecond=999999)], []

                def look(clock):
                    one, other = routine.status(self.state, clock)
                    return one["last_observed"]["state"], one["held"], other["last_expected"]["state"]

                def clock():  # the time is read first, then the world goes on before the status gets it
                    reads.append(now[0])
                    if len(reads) == 1:
                        for event in events:
                            if event == "minute":
                                now[0] += timedelta(microseconds=1)
                            else:
                                owner.kill()
                                owner.join(30)
                            moments.append(look(lambda: now[0]))
                    return reads[-1]

                moments = [look(lambda: now[0])]
                self.assertEqual(moments, [("running", True, "due")])
                self.assertIn(look(clock), moments)
                self.assertEqual(len(reads), 2 if "death" in events else 1)
                self.assertEqual(look(lambda: now[0]), moments[-1])
                owner.kill()
                owner.join(30)

    def test_a03_status_ends_with_a_clock_that_never_stops_and_owners_that_keep_dying(self):
        repos, leave = [self.repo, self.target("two"), self.target("three")], self.spawn.Event()
        owners, reads = {}, []
        for repo in repos:
            self.enroll(repo)
        for repo in repos:
            entered = self.spawn.Event()
            owners[str(repo)] = self.process(linger, self.state, self.id(repo), entered, leave)
            self.assertTrue(entered.wait(30))

        def clock():  # one more owner dies and one more minute ends at each read
            reads.append(at(28)() + timedelta(minutes=len(reads)))
            for owner in list(owners.values())[len(reads) - 1:len(reads)]:
                owner.kill()
                owner.join(30)
            return reads[-1]

        self.assertEqual([p["last_observed"]["state"] for p in routine.status(self.state, clock)], ["interrupted"] * 3)
        self.assertEqual(len(reads), 4)  # one for each death, and one with none

    def test_a03_status_without_state_says_so_and_creates_nothing(self):
        with self.assertRaisesRegex(routine.Refused, "no routine state"):
            routine.status(self.state, at(28))
        self.assertFalse(self.state.exists())


class Authorization(Base):
    def test_a04_rules_are_read_again_at_each_slot(self):
        self.enroll()
        self.run_due(at(25))
        file = self.repo / ".cleaners.toml"
        for change, reason in (
                (lambda: self.rules(enabled="false"), "disabled in the rules"),
                (lambda: self.rules(level="propose"), "unsupported level"),
                (lambda: self.rules(level="report"), "report without an issue budget"),
                (lambda: self.rules(schedule="0 19 * * 1-5"), "the schedule in the rules is not the enrolled one"),
                (lambda: self.rules(schedule=None), "the schedule in the rules is not the enrolled one"),
                (lambda: self.rules(more="unknown = 1\n"), "invalid rules file"),
                (lambda: file.write_text("["), "the rules file is not TOML"),
                (lambda: file.write_text('[privacy]\nproviders = ["claude"]\n'), "the rules do not name this cleaner"),
                (file.unlink, "no rules file"),
                (lambda: shutil.rmtree(self.repo / ".git"), "not the root of a git repository")):
            with self.subTest(reason):
                change()
                self.database(f"DELETE FROM slots WHERE slot = '{slot(28)}'")
                self.assertEqual(self.run_due(at(28)), {"slot": slot(28), "state": "blocked", "reason": reason})
        self.assertEqual(len(self.calls), 1)
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        self.rules()
        self.assertIsNone(self.run_due(at(28)))  # allowed again within the minute: the refused slot is not replayed
        self.assertEqual(self.run_due(at(29))["state"], "noop")
        self.assertEqual([when for _, when in self.calls], [slot(25), slot(29)])

    def test_a04_unreadable_rules_block(self):
        self.enroll()
        with mock.patch.object(pathlib.Path, "read_text", side_effect=PermissionError):
            self.assertEqual(self.run_due(at(28)), {"slot": slot(28), "state": "blocked", "reason": "unreadable rules file"})
        self.assertEqual(self.calls, [])

    def test_a04_rules_nested_too_deep_block_one_slot_and_corrected_rules_run_the_next(self):
        self.enroll()
        file = self.repo / ".cleaners.toml"
        file.write_text(f"deep = {'[' * 1500}{']' * 1500}\n" + file.read_text(encoding="utf-8"), encoding="utf-8")
        reason = "the rules file is nested too deep"
        self.assertEqual(self.run_due(at(25)), {"slot": slot(25), "state": "blocked", "reason": reason})
        self.assertFalse(self.status(at(25))["held"])
        self.rules()
        self.assertIsNone(self.run_due(at(25)))
        self.assertEqual(self.calls, [])
        log, barrier = self.folder / "log", self.spawn.Barrier(2)  # new processes know only what is on disk
        for process in [self.process(contend, self.state, self.id(), log, barrier) for _ in range(2)]:
            process.join(60)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(log.read_text(encoding="utf-8"), f"docs-refs {slot(28)}\n")
        self.assertEqual(self.states(at(28)), {slot(25): "blocked", slot(28): "noop"})

    def test_a04_a_nested_repo_that_is_gone_does_not_run_inside_its_parent(self):
        nested = self.target("one/nested")
        self.enroll(nested)
        self.assertEqual(self.run_due(at(25), nested)["state"], "noop")
        shutil.rmtree(nested / ".git")
        (nested / ".git").mkdir()  # git ignores an empty one and finds the parent
        self.assertEqual(self.run_due(at(28), nested)["reason"], "not the root of a git repository")
        self.assertEqual(len(self.calls), 1)
        with self.assertRaisesRegex(routine.Refused, "not the root"):
            routine.enroll(self.folder / "other", nested, "docs-refs", EXAMPLE, at(25))

    def test_a04_a_start_whose_record_took_too_long_checks_the_clock_and_the_rules_again(self):
        def pass_the_minute():
            now[0] = at(28, "18:01")()

        for change, state, reason in ((pass_the_minute, "missed", "the minute ended before the start"),
                                      (lambda: self.rules(enabled="false"), "blocked", "disabled in the rules")):
            with self.subTest(reason):
                self.rules()
                self.enroll()
                self.database("DELETE FROM slots")
                now, recorded, record = [at(28)()], threading.Event(), routine._record

                def record_start(*args, **more):
                    record(*args, **more)
                    recorded.set()

                replace, renames = os.replace, []

                def slow_replace(*args, **more):  # the start reaches the disk only after the change
                    renames.append(recorded.is_set())
                    if len(renames) == 1:
                        change()
                    return replace(*args, **more)

                with mock.patch.object(routine, "_record", record_start), mock.patch.object(os, "replace", slow_replace):
                    result = self.run_due(lambda: now[0])
                self.assertTrue(renames[0])
                self.assertEqual(self.calls, [])
                self.assertEqual(result, {"slot": slot(28), "state": state, "reason": reason})
                self.assertEqual(self.states(at(28))[slot(28)], state)
                self.assertFalse(self.status(at(28))["held"])
                self.assertIsNone(self.run_due(at(28)))

    def test_a04_a_pause_right_after_the_start_was_recorded_stops_it(self):
        self.enroll()
        write, writes = routine._write, []

        def pause_before_the_second(*args):
            writes.append(args)
            if len(writes) == 2:
                routine.pause(self.state, self.id())
            return write(*args)

        with mock.patch.object(routine, "_write", pause_before_the_second):
            self.assertEqual(self.run_due(at(28)), {"slot": slot(28), "state": "blocked", "reason": "paused"})
        self.assertEqual(self.calls, [])

    def test_a04_a_new_enrollment_right_after_the_start_was_recorded_decides(self):
        later, daily = "0 19 * * 1-5", "0 18 * * *"
        for number, (new, current, state, reason, calls) in enumerate((
                (later, EXAMPLE, "blocked", "the schedule in the rules is not the enrolled one", 0),
                (later, later, "missed", "the new schedule does not have this slot", 0),
                (daily, EXAMPLE, "blocked", "the schedule in the rules is not the enrolled one", 0),
                (daily, daily, "noop", "", 1))):
            with self.subTest(new=new, rules=current):
                self.state = self.folder / f"state-{number}"
                self.calls.clear()
                self.rules()
                self.enroll()
                write, writes = routine._write, []

                def enroll_before_the_second(*args, **more):
                    writes.append(args)
                    if len(writes) == 2:
                        self.rules(schedule=new)
                        self.enroll(schedule=new, clock=at(28))
                        self.rules(schedule=current)
                    return write(*args, **more)

                with mock.patch.object(routine, "_write", enroll_before_the_second):
                    result = self.run_due(at(28))
                self.assertEqual(len(self.calls), calls)
                self.assertEqual(result, {"slot": slot(28), "state": state, "reason": reason})
                self.assertEqual(self.states(at(28)), {slot(25): "missed", slot(28): state})
                self.assertFalse(self.status(at(28))["held"])
                self.assertIsNone(self.run_due(at(28)))
                self.assertEqual(len(self.calls), calls)

    def test_a04_report_with_a_budget_is_allowed(self):
        self.rules(level="report", more="outputs = { issue = 1 }\n")
        self.enroll()
        self.assertEqual(self.run_due(at(28))["state"], "noop")

    def test_a04_a_pause_blocks_one_pair_and_resuming_replays_nothing(self):
        two = self.target("two")
        self.enroll()
        self.enroll(two)
        routine.pause(self.state, self.id())
        self.assertEqual(self.run_due(at(25))["reason"], "paused")
        self.assertEqual(self.run_due(at(25), two)["state"], "noop")
        self.assertTrue(self.status(at(25))["paused"])
        routine.resume(self.state, self.id())
        self.assertIsNone(self.run_due(at(25)))
        self.assertIsNone(self.run_due(at(28, "18:05")))
        self.assertEqual(self.run_due(at(29))["state"], "noop")
        self.assertEqual(self.states(at(29)), {slot(25): "blocked", slot(28): "missed", slot(29): "noop"})
        self.assertEqual([(pair[0], when) for pair, when in self.calls], [(str(two), slot(25)), (str(self.repo), slot(29))])


class Unresolved(Base):
    def test_a05_a_crash_holds_the_pair_until_a_resolution(self):
        two = self.target("two")
        self.enroll()
        self.enroll(two)
        self.crash()
        self.assertIsNone(self.run_due(at(28)))
        self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")
        self.assertEqual(self.run_due(at(29), two)["state"], "noop")
        self.assertEqual(self.states(at(29))[slot(28)], "interrupted")
        for unsafe in ("uncertain", "fine", ""):
            with self.assertRaisesRegex(routine.Refused, "settles nothing"):
                self.resolve(slot(28), unsafe)
        self.resolve(slot(28), "created")
        row = next(r for r in self.status(at(29))["slots"] if r["slot"] == slot(28))
        self.assertEqual((row["state"], row["resolution"], row["hold"]), ("interrupted", "created", False))
        self.assertEqual(self.run_due(at(30))["state"], "noop")

    def test_a05_an_exception_or_an_unknown_answer_holds_the_pair(self):
        for bad in (mock.Mock(side_effect=RuntimeError("lost")), mock.Mock(side_effect=RecursionError("deep")),
                    lambda pair, when: "ok", lambda pair, when: None):
            with self.subTest(bad):
                self.enroll()
                with self.assertRaises((RuntimeError, ValueError)):
                    routine.run_due(self.state, self.id(), at(28), bad)
                self.assertEqual(self.states(at(28))[slot(28)], "interrupted")
                self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")
                self.database("DELETE FROM slots")

    def test_a05_uncertain_and_refused_answers_hold_and_a_failure_stays_visible(self):
        self.enroll()
        self.answer = "failed"
        self.assertEqual(self.run_due(at(25))["state"], "failed")
        with self.assertRaisesRegex(routine.Refused, "holds nothing"):
            self.resolve(slot(25), "created")
        self.answer = "blocked"
        self.assertEqual(self.run_due(at(28))["state"], "blocked")  # a failed check did not hold the pair
        self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")
        with self.assertRaisesRegex(routine.Refused, "only be acknowledged"):
            self.resolve(slot(28), "created")
        self.resolve(slot(28), "blocked")
        self.answer = "uncertain"
        self.assertEqual(self.run_due(at(30))["state"], "uncertain")
        self.assertTrue(self.status(at(30))["held"])
        self.resolve(slot(30), "reused")
        self.assertEqual(self.states(at(30)), {slot(25): "failed", slot(28): "blocked", slot(29): "blocked",
                                               slot(30): "uncertain"})
        self.assertFalse(self.status(at(30))["held"])


class Enrollment(Base):
    def test_a06_a_schedule_in_the_rules_enrolls_nobody(self):
        two = self.target("two")
        self.enroll()
        for id in (str(two), "", None):
            with self.assertRaisesRegex(routine.Refused, "not enrolled"):
                routine.run_due(self.state, id, at(28), self.spy)
        self.assertEqual(self.calls, [])
        self.assertEqual([p["repo"] for p in routine.status(self.state, at(28))], [str(self.repo)])
        with self.assertRaisesRegex(routine.Refused, "not enrolled"):
            routine.resume(self.state, str(two))

    def test_a06_enrolling_needs_the_exact_authorized_schedule(self):
        with self.assertRaisesRegex(routine.Refused, "not the enrolled one"):
            self.enroll(schedule="0 19 * * 1-5")
        self.rules(enabled="false")
        with self.assertRaisesRegex(routine.Refused, "disabled"):
            self.enroll()
        self.assertFalse(self.state.exists())

    def test_a06_a_new_schedule_replaces_the_old_and_enrolling_again_changes_nothing(self):
        self.enroll()
        self.enroll(clock=at(28))
        self.assertEqual(self.states(at(28)), {slot(25): "missed", slot(28): "due"})
        self.rules(schedule="0 19 * * 1-5")
        self.enroll(schedule="0 19 * * 1-5", clock=at(28, "18:30"))
        self.assertIsNone(self.run_due(at(29)))
        self.assertEqual(self.run_due(at(29, "19:00"))["state"], "noop")
        self.assertEqual(self.states(at(29, "19:00")), {slot(25): "missed", slot(28): "missed", slot(28, "19:00"): "missed",
                                                        slot(29, "19:00"): "noop"})

    def test_a06_a_slot_due_in_both_schedules_survives_the_change(self):
        for second in (0, 30):
            with self.subTest(second):
                clock = lambda: at(28)().replace(second=second)  # noqa: E731
                self.rules()
                self.enroll()
                self.rules(schedule="0 18 * * *")
                self.enroll(schedule="0 18 * * *", clock=clock)
                self.assertEqual(self.states(clock), {slot(25): "missed", slot(28): "due"})
                self.assertEqual(self.run_due(clock)["state"], "noop")
                self.rules()
                self.enroll(clock=clock)  # and back: a used slot is not due again
                self.assertIsNone(self.run_due(clock))
                self.database("DELETE FROM slots")
                self.database("DELETE FROM pairs")
        self.assertEqual([when for _, when in self.calls], [slot(28), slot(28)])

    def test_a06_a_slot_due_only_in_the_old_schedule_is_missed(self):
        self.enroll()
        self.rules(schedule="0 19 * * 1-5")
        self.enroll(schedule="0 19 * * 1-5", clock=at(28))
        self.assertEqual(self.states(at(28)), {slot(25): "missed", slot(28): "missed"})

    def test_a06_state_stays_outside_the_target_whose_files_do_not_change(self):
        inner = self.repo / "docs"
        inner.mkdir()
        self.rules(inner)
        with self.assertRaisesRegex(routine.Refused, "not the root"):
            routine.enroll(self.repo / "state", inner, "docs-refs", EXAMPLE, at(25))
        (self.folder / "link").symlink_to(self.repo)
        before = sorted(self.repo.rglob("*"))
        for state in (self.repo, self.repo / "state", self.folder / "link" / "state"):
            with self.assertRaisesRegex(routine.Refused, "outside"):
                routine.enroll(state, self.repo, "docs-refs", EXAMPLE, at(25))
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network")):
            self.enroll()
            self.run_due(at(28))
        self.assertEqual(sorted(self.repo.rglob("*")), before)
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])

    def test_a06_a_status_after_a_killed_write_puts_nothing_in_a_target(self):
        def target():
            return {path: path.stat().st_mtime_ns for path in (self.repo, *self.repo.rglob("*"))}

        self.enroll()
        self.run_due(at(25))
        expected = routine.status(self.state, at(28))
        self.crash(die_writing)
        source = {name: (self.state / name).read_bytes() for name in ("routine.db", "routine.new")}
        before, entries = target(), sorted(self.state.iterdir())
        process = self.process(die_reading, self.state, self.repo)
        process.join(30)
        self.assertEqual(process.exitcode, -signal.SIGKILL)
        self.assertEqual(target(), before)
        with mock.patch.object(tempfile, "tempdir", str(self.repo)):
            self.assertEqual(routine.status(self.state, at(28)), expected)
        self.assertEqual(target(), before)
        self.assertEqual({name: (self.state / name).read_bytes() for name in source}, source)
        self.assertEqual(sorted(self.state.iterdir()), entries)  # nor does the killed status leave its copy behind

    def test_a06_nothing_is_dispatched_when_its_start_cannot_be_written(self):
        self.enroll()
        self.database("CREATE TRIGGER full BEFORE INSERT ON slots WHEN new.state = 'started'"
                      " BEGIN SELECT RAISE(ABORT, 'disk'); END")
        with self.assertRaisesRegex(sqlite3.Error, "disk"):
            self.run_due(at(28))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.status(at(28))["last_expected"]["state"], "due")

    @unittest.skipIf(os.geteuid() == 0, "root ignores the mode")
    def test_a06_nothing_is_dispatched_from_a_read_only_state(self):
        self.enroll()
        self.state.chmod(0o500)
        self.addCleanup(self.state.chmod, 0o700)
        with self.assertRaises((sqlite3.Error, OSError)):
            self.run_due(at(28))
        self.assertEqual(self.calls, [])

    def test_a06_an_answer_that_cannot_be_written_leaves_the_pair_held(self):
        self.enroll()
        self.database("CREATE TRIGGER full BEFORE UPDATE ON slots BEGIN SELECT RAISE(ABORT, 'disk'); END")
        with self.assertRaisesRegex(sqlite3.Error, "disk"):
            self.run_due(at(28))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.states(at(28))[slot(28)], "interrupted")
        self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")


class Pairs(Base):
    """Two enrolled targets, the second on an uncertain hold."""

    MOVED = "the path of the target now leads to another place"

    def setUp(self):
        super().setUp()
        self.two = self.target("two")
        self.enroll()
        self.enroll(self.two)
        self.answer = "uncertain"
        self.run_due(at(25), self.two)
        self.answer = "noop"
        self.calls.clear()

    def rows(self, repo):
        with contextlib.closing(sqlite3.connect(self.state / "routine.db")) as db:
            return (db.execute("SELECT * FROM pairs WHERE id = ?", (self.id(repo),)).fetchall(),
                    db.execute("SELECT * FROM slots WHERE pair = ? ORDER BY slot", (self.id(repo),)).fetchall())

    def link(self):
        self.repo.rename(self.folder / "moved")
        self.repo.symlink_to(self.two)

    def unlink(self):
        self.repo.unlink()
        (self.folder / "moved").rename(self.repo)

    def reserve_then(self, change, clock=at(28)):
        """run_due for the first pair, with change() between the durable reservation and the dispatch."""
        write, writes = routine._write, []

        def change_before_the_second(*args, **more):
            writes.append(args)
            if len(writes) == 2:
                change()
            return write(*args, **more)

        with mock.patch.object(routine, "_write", change_before_the_second):
            return self.run_due(clock)

    def refused(self, result, held):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(result, {"slot": slot(28), "state": "blocked", "reason": self.MOVED})
        self.assertEqual(self.states(at(28))[slot(28)], "blocked")
        self.assertFalse(self.status(at(28))["held"])
        self.assertTrue(self.status(at(28), self.two)["held"])

    def lookups(self):
        """Patches under which binding the first target answers the second one's folder, or its name, and a control."""
        def folder_of(repo):
            handle = routine._bind(repo)
            self.addCleanup(os.close, handle)
            return identity(handle)

        identity, readlink = routine._identity, os.readlink
        first, second = folder_of(self.repo), folder_of(self.two)
        self.assertNotEqual(first, second)
        return {"folder": mock.patch.object(routine, "_identity", lambda handle: {first: second}.get(
                    identity(handle), identity(handle))),
                "name": mock.patch.object(os, "readlink", lambda *args, **more: {str(self.repo): str(self.two)}.get(
                    readlink(*args, **more), readlink(*args, **more))),
                "control": mock.patch.object(routine, "_identity", lambda handle: identity(handle))}

    # The points of one run_due where something else can act, in order. "rules" is after both looks around the last clock.
    MOMENTS = ("before", "first clock", "reserved", "last clock", "rules")

    def run_changing(self, changes, clock=at(28)):
        """run_due for the first target, with changes[moment]() at each given moment."""
        clocks, writes, write, refusal = [], [], routine._write, routine._refusal

        def happen(moment):
            changes.get(moment, lambda: None)()

        def ticking():
            clocks.append(1)
            happen("first clock" if len(clocks) == 1 else "last clock")
            return clock()

        def writing(*args, **more):
            writes.append(1)
            if len(writes) == 2:
                happen("reserved")
            return write(*args, **more)

        def reading(*args):
            happen("rules")
            return refusal(*args)

        happen("before")
        with mock.patch.object(routine, "_write", writing), mock.patch.object(routine, "_refusal", reading):
            return self.run_due(ticking)

    def changes(self):
        """{name: (change, back)} of ways to make the first target's path lead somewhere else."""
        three, repo, moved = self.target("three"), self.repo, self.folder / "moved"

        def then(put):
            def change():
                repo.rename(moved)
                put()
            return change

        def back():
            if repo.is_symlink() or repo.is_file():
                repo.unlink()
            elif repo.exists():
                shutil.rmtree(repo)
            moved.rename(repo)

        def back_from_two():
            repo.rename(self.two)
            moved.rename(repo)

        return {"a link to the held target": (then(lambda: repo.symlink_to(self.two)), back),
                "a link elsewhere": (then(lambda: repo.symlink_to(three)), back),
                "a link to where it went": (then(lambda: repo.symlink_to(moved)), back),
                "a loop": (then(lambda: repo.symlink_to(repo)), back), "nothing": (then(lambda: None), back),
                "a file": (then(lambda: repo.write_text("")), back),
                "a fresh clone": (then(lambda: self.target("one")), back),
                "the held folder itself": (then(lambda: self.two.rename(repo)), back_from_two)}

    def alias(self, name, to):
        """A link at this name, or the same link pointed somewhere else."""
        (self.folder / name).unlink(missing_ok=True)
        (self.folder / name).symlink_to(to)
        return self.folder / name

    def refuses_to_enroll(self, path, why=""):
        """enroll refuses this path before it reads the clock, and writes nothing in a used state nor makes a new one."""
        before, clock = self.files(), mock.Mock(side_effect=AssertionError("too late"))
        with self.assertRaisesRegex(routine.Refused, why):
            routine.enroll(self.state, path, "docs-refs", EXAMPLE, clock)
        self.assertEqual(self.files(), before)
        with self.assertRaisesRegex(routine.Refused, why):
            routine.enroll(self.folder / "unused", path, "docs-refs", EXAMPLE, clock)
        self.assertFalse((self.folder / "unused").exists())

    def changes_nothing(self, path):
        """No operation takes this path, neither to enroll nor in the place of an id."""
        before = self.files(), list(self.calls)
        self.refuses_to_enroll(path, "cannot open|own absolute path")
        for name, operation in (
                ("resolve", lambda: routine.resolve(self.state, str(path), slot(25), "failed", "none")),
                ("pause", lambda: routine.pause(self.state, str(path))), ("resume", lambda: routine.resume(self.state, str(path))),
                ("retire", lambda: routine.retire(self.state, str(path), at(29))),
                ("run", lambda: routine.run_due(self.state, str(path), at(29), self.spy))):
            with self.subTest(name), self.assertRaisesRegex(routine.Refused, "not enrolled"):
                operation()
        self.assertEqual((self.files(), self.calls), before)

    def other_changes(self, three):
        def to(target):
            def change():
                self.repo.rename(self.folder / "moved")
                self.repo.symlink_to(target)
            return change

        def clone():
            self.repo.rename(self.folder / "moved")
            self.target("one", "0 19 * * 1-5")

        def away():
            shutil.rmtree(self.repo)
            (self.folder / "moved").rename(self.repo)

        return {"held": (to(self.two), self.unlink), "due": (to(three), self.unlink),
                "not enrolled": (to(self.folder), self.unlink), "a clone": (clone, away)}

    def fresh(self):
        """Both pairs enrolled by their own path in a new state, each held on its own, and nothing known of any other path."""
        self.state = self.folder / f"state-{len(list(self.folder.glob('state*')))}"
        for repo in (self.repo, self.two):
            self.enroll(repo)
            routine.run_due(self.state, self.id(repo), at(25), lambda pair, when: "uncertain")
        self.calls.clear()

    def spellings(self):
        """Paths of every form that lead to the first target, but its own."""
        for repo in (self.repo, self.two):
            (repo / "docs").mkdir(exist_ok=True)
        (self.repo / "out").mkdir(exist_ok=True)
        self.alias("two/out", self.folder / "two" / "docs")  # a folder in one target, a link in the other
        for name in (b"plain", b"plain\xff"):
            (self.folder / os.fsdecode(name)).mkdir(exist_ok=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        alias, home = self.alias("alias", self.repo), self.alias("home", self.folder)
        last = self.repo
        for number in range(41):
            last = self.alias(f"link-{number}", last)
        return {"text": f"{self.repo}//./", "slash": f"{self.repo}/", "dot": f"{self.repo}/.", "double": f"/{self.repo}",
                "inner double": f"{self.folder}//one", "parent": self.repo / "docs" / "..",
                "parent of a gone folder": self.repo / "gone" / "..", "parent of a link elsewhere": self.repo / "out" / "..",
                "through a sibling": self.folder / "plain" / ".." / "one", "relative": "one", "relative parent": "one/docs/..",
                "alias": alias, "alias and parent": alias / "docs" / "..", "chain": self.alias("chain", alias),
                "relative link": self.alias("near", "one/docs/.."), "linked parent": home / "one",
                "linked parent and parent": home / "one" / "docs" / "..", "way round": home / "one" / "docs" / "../../one",
                "name that is not text": self.folder / os.fsdecode(b"plain\xff") / ".." / "one",
                "alias to a parent step": self.alias("steps", self.repo / "docs" / ".."),
                "40 links": self.folder / "link-39", "41 links": last, "by a handle": "/proc/self/cwd/one", "empty": "",
                "bytes": os.fsencode(self.repo), "no path": f"{self.repo}\0"}


class Reservation(Pairs):
    """P1: a path that comes to lead to another target before the start."""

    def test_p1_a_link_to_a_held_pair_starts_nothing(self):
        held = self.rows(self.two)
        self.refused(self.reserve_then(self.link), held)
        self.unlink()
        self.assertIsNone(self.run_due(at(28)))
        self.assertEqual(self.run_due(at(29))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
        self.assertEqual(self.run_due(at(29), self.two)["reason"], "an earlier slot is unresolved")

    def test_p1_a_lookup_that_answers_a_held_pair_starts_nothing(self):
        for name, patch in self.lookups().items():
            for moment in self.MOMENTS[:-1]:
                with self.subTest(name, moment=moment):
                    self.fresh()
                    self.resolve(slot(25), "failed")
                    held = self.rows(self.two)
                    try:
                        result = self.run_changing({moment: patch.start})
                    finally:
                        patch.stop()
                    if name == "control":
                        self.assertEqual((result["state"], len(self.calls)), ("noop", 1))
                    else:
                        self.refused(result, held)

    def test_p1_another_folder_moved_to_the_same_path_starts_nothing(self):
        def move():
            self.repo.rename(self.folder / "moved")
            self.two.rename(self.repo)

        held = self.rows(self.two)
        self.refused(self.reserve_then(move), held)

    def test_p1_a_link_that_leads_nowhere_enrolled_or_back_home(self):
        three = self.target("three")

        def elsewhere():
            self.repo.rename(self.folder / "moved")
            self.repo.symlink_to(three)

        def there_and_back():
            self.link()
            self.unlink()

        held = self.rows(self.two)
        self.refused(self.reserve_then(elsewhere), held)
        self.unlink()
        self.assertEqual(self.reserve_then(there_and_back, at(29))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_changed_path_starts_nothing_at_any_moment_and_the_next_slot_runs_once_it_is_back(self):
        for name, (change, back) in self.changes().items():
            for moment in self.MOMENTS:
                with self.subTest(name, moment=moment):
                    self.fresh()
                    self.resolve(slot(25), "failed")
                    held = self.rows(self.two)
                    try:
                        result = self.run_changing({moment: change})
                        self.refused(result, held)
                    finally:
                        back()
                    self.assertEqual(self.status(at(28))["last_observed"]["transmission"], "not_sent")
                    self.assertIsNone(self.run_due(at(28)))
                    self.assertEqual(self.run_due(at(29))["state"], "noop")
                    self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
                    self.assertEqual(self.rows(self.two), held)

    def test_p1_a_change_that_a_later_step_undoes_starts_nothing(self):
        def look_like_nothing():
            self.link()
            self.unlink()

        held = self.rows(self.two)
        for number, (made, undone) in enumerate((("before", "first clock"), ("first clock", "reserved"),
                                                 ("first clock", "last clock"), ("reserved", "last clock"),
                                                 ("last clock", "rules"))):
            with self.subTest(made=made, undone=undone):
                self.fresh()
                self.resolve(slot(25), "failed")
                held = self.rows(self.two)
                try:
                    result = self.run_changing({made: self.link, undone: self.unlink})
                    self.refused(result, held)
                finally:
                    if self.repo.is_symlink():
                        self.unlink()
        self.fresh()
        self.resolve(slot(25), "failed")
        self.assertEqual(self.run_changing({moment: look_like_nothing for moment in self.MOMENTS})["state"], "noop")

    def test_p1_a_parent_that_became_a_link_to_the_same_folder_starts_nothing(self):
        (self.folder / "home").mkdir()
        deep = self.target("home/deep")
        self.enroll(deep)
        (self.folder / "home").rename(self.folder / "away")
        self.alias("home", self.folder / "away")
        self.assertEqual(self.run_due(at(28), deep)["reason"], self.MOVED)
        self.assertEqual(self.calls, [])
        (self.folder / "home").unlink()
        (self.folder / "away").rename(self.folder / "home")
        self.assertEqual(self.run_due(at(29), deep)["state"], "noop")

    def test_p1_a_redirect_during_the_callback_leaves_the_checked_folder(self):
        for repo in (self.repo, self.two):
            (repo / "name").write_text(repo.name)
        held, read = self.rows(self.two), {}

        def callback(pair, when):
            self.calls.append((pair, when))
            self.link()
            read["path"] = (pathlib.Path(pair[0]) / "name").read_text()
            read["folder"] = (pathlib.Path(pair[0].folder) / "name").read_text()
            read["child"] = subprocess.run(["cat", f"{pair[0].folder}/name"], capture_output=True, text=True).stdout
            read["git"] = cleaner.git(pair[0].folder, "rev-parse", "--show-toplevel").strip()
            return {"disposition": "created", "transmission": "attempted"}

        self.assertEqual(routine.run_due(self.state, self.id(), at(28), callback)["state"], "created")
        self.assertEqual(read, {"path": "two", "folder": "one", "child": "one", "git": str(self.folder / "moved")})
        self.assertEqual((len(self.calls), type(self.calls[0][0][0].folder)), (1, str))
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.states(at(28))[slot(28)], "created")
        result = self.run_due(at(29))
        self.assertEqual((result["state"], result["reason"], len(self.calls)), ("blocked", self.MOVED, 1))
        self.assertEqual(self.status(at(29))["last_observed"]["transmission"], "not_sent")
        self.unlink()
        self.assertEqual(self.run_due(at(30))["state"], "noop")

    def test_p1_a_redirected_path_changes_neither_pair(self):
        self.crash()
        self.link()
        first, held = self.rows(self.repo), self.rows(self.two)
        for change, why in ((lambda: self.resolve(slot(25), "failed"), "holds nothing"),
                            (lambda: self.enroll(clock=at(28)), "cannot open")):
            with self.assertRaisesRegex(routine.Refused, why):
                change()
            self.assertEqual((self.rows(self.repo), self.rows(self.two)), (first, held))
        for change in (routine.pause, routine.resume):  # these are about the id, wherever its target went
            change(self.state, self.id())
            self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.rows(self.repo), first)
        self.assertEqual(self.calls, [])
        self.unlink()
        self.resolve(slot(28), "failed")
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.run_due(at(29))["state"], "noop")

    def test_p1_an_ordinary_link_to_a_pair_is_refused(self):
        alias = self.alias("alias", self.repo)
        self.refuses_to_enroll(alias)
        with self.assertRaisesRegex(routine.Refused, "not enrolled"):
            routine.run_due(self.state, str(alias), at(28), self.spy)
        self.assertEqual(self.run_due(at(28))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])

    def test_p1_a_path_does_not_reach_another_cleaner_of_the_other_target(self):
        rules = '\n[cleaners.other]\nenabled = true\nlevel = "shadow"\nschedule = "0 18 * * 1-5"\n'
        with open(self.two / ".cleaners.toml", "a", encoding="utf-8") as file:
            file.write(rules)
        held = self.rows(self.two)
        other = routine.enroll(self.state, self.two, "other", EXAMPLE, at(26))
        self.assertNotEqual(other, self.id(self.two))
        self.link()
        with self.assertRaisesRegex(routine.Refused, "cannot open"):
            routine.enroll(self.state, self.repo, "other", EXAMPLE, at(26))
        routine.pause(self.state, other)
        routine.resume(self.state, other)
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(routine.run_due(self.state, other, at(28), self.spy)["state"], "noop")
        self.assertEqual(self.calls, [((str(self.two), "other"), slot(28))])
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_new_target_at_the_path_of_an_old_link_can_be_enrolled(self):
        self.refuses_to_enroll(self.alias("alias", self.repo))
        (self.folder / "alias").unlink()
        new = self.target("alias")
        self.enroll(new)
        self.assertEqual(self.run_due(at(28), new)["state"], "noop")
        self.assertEqual(self.calls, [((str(new), "docs-refs"), slot(28))])

    def test_p1_a_path_redirected_while_it_is_enrolled_changes_no_pair(self):
        three, later = self.target("three"), "0 19 * * 1-5"
        self.enroll(three)
        self.rules(schedule=later)
        for name, (change, back) in self.other_changes(three).items():
            with self.subTest(name):
                def clock():
                    change()
                    return at(28)()

                before = [self.rows(repo) for repo in (self.repo, self.two, three)]
                try:
                    with self.assertRaisesRegex(routine.Refused, self.MOVED):
                        self.enroll(self.repo, later, clock)
                finally:
                    back()
                self.assertEqual([self.rows(repo) for repo in (self.repo, self.two, three)], before)
        self.assertEqual(self.run_due(at(28), three)["state"], "noop")
        self.enroll(self.repo, later, at(28))  # the control: the same change through a path that stays
        self.assertEqual(self.states(at(28)), {slot(25): "missed", slot(28): "missed"})
        self.assertEqual(self.status(at(28))["schedule"], later)

    def test_p1_a_change_during_the_last_clock_read_stops_the_start(self):
        for day, change, back, reason in ((28, self.link, self.unlink, self.MOVED),
                                          (29, lambda: self.rules(enabled="false"), self.rules, "disabled in the rules"),
                                          (30, lambda: None, lambda: None, "")):
            with self.subTest(reason):
                held, events, look = self.rows(self.two), [], routine._look

                def clock():
                    events.append("clock")
                    if events.count("clock") == 2:
                        change()
                    return at(day)()

                def check(*args):
                    events.append("check")
                    return look(*args)

                with mock.patch.object(routine, "_look", check):
                    result = self.run_due(clock)
                back()
                self.assertEqual(result, {"slot": slot(day), "state": "blocked" if reason else "noop", "reason": reason})
                self.assertEqual(self.calls, [] if reason else [((str(self.repo), "docs-refs"), slot(day))])
                # the caller's code runs between two looks, and one more look is the last step of a start
                self.assertEqual(events, ["check", "clock", "check"] * 2 + ([] if reason else ["check"]))
                self.assertFalse(self.status(at(day))["held"])
                self.assertEqual(self.rows(self.two), held)

    def test_p1_checks_that_outlast_the_minute_start_nothing(self):
        refusal, monotonic, passed = routine._refusal, routine.time.monotonic, [0]

        def slow(*args):
            passed[0] = 31  # the clock said 18:00:30
            return refusal(*args)

        with mock.patch.object(routine, "_refusal", slow), \
                mock.patch.object(routine.time, "monotonic", lambda: monotonic() + passed[0]):
            result = self.run_due(at(28))
        self.assertEqual(result, {"slot": slot(28), "state": "missed", "reason": "the minute ended before the start"})
        self.assertEqual(self.calls, [])

    def test_p1_nothing_starts_after_its_minute_wherever_the_delay_is(self):
        """The clock tells 18:00:59.8 and time passes at one place of the call."""
        look, refusal, expected, enrolled = routine._look, routine._refusal, routine._expected, routine._enrolled
        places = ("first clock", "first look", "enrollment", "second look", "rules", "schedule", "last look", "last clock")
        for place, delay in [("none", 0)] + [(place, delay) for place in places for delay in (0.1, 0.35)]:
            with self.subTest(place, delay=delay):
                self.fresh()
                self.resolve(slot(25), "failed")
                passed, clocks, looks, late = [0], [], [], []

                def now():
                    return at(28)().replace(second=59, microsecond=800000) + timedelta(seconds=passed[0])

                def happen(here):
                    if here == place:
                        passed[0] += delay

                def clock():
                    told = now()
                    clocks.append(1)
                    happen("first clock" if len(clocks) == 1 else "last clock")
                    return told

                def slow(function, here):
                    def call(*args):
                        answer = function(*args)
                        if function is look:
                            looks.append(1)
                            happen({3: "first look", 4: "second look", 5: "last look"}.get(len(looks)))
                        elif len(clocks) == 2:
                            answer = list(answer) if function is expected else answer
                            happen(here)
                        return answer
                    return call

                def callback(pair, when):
                    late.append(now().replace(second=0, microsecond=0).isoformat() != when)
                    return "noop"

                with mock.patch.multiple(routine, _look=slow(look, "look"), _refusal=slow(refusal, "rules"),
                                         _expected=slow(expected, "schedule"), _enrolled=slow(enrolled, "enrollment")), \
                        mock.patch.object(routine.time, "monotonic", lambda: passed[0]):
                    result = routine.run_due(self.state, self.id(), clock, callback)
                self.assertEqual(late, [False] if delay < 0.2 else [])
                self.assertEqual(result, {"slot": slot(28), "state": "noop", "reason": ""} if delay < 0.2 else
                                 {"slot": slot(28), "state": "missed", "reason": "the minute ended before the start"})
                self.assertFalse(self.status(at(28))["held"])

    def test_p1_links_in_a_loop_end_only_that_slot(self):
        def loop():
            self.repo.rename(self.folder / "moved")
            self.repo.symlink_to(self.repo)

        held = self.rows(self.two)
        self.refused(self.reserve_then(loop), held)
        self.refuses_to_enroll(self.repo, "cannot open")
        self.assertEqual(self.run_due(at(29))["reason"], self.MOVED)
        self.unlink()
        self.assertEqual(self.run_due(at(30))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(30))])
        self.assertEqual(self.rows(self.two), held)

    def test_p1_no_spelling_changes_a_pair_before_or_after_a_redirect(self):
        for name, path in self.spellings().items():
            with self.subTest(name):
                self.changes_nothing(path)
                self.link()
                try:
                    self.changes_nothing(path)
                    self.changes_nothing(self.repo)
                finally:
                    self.unlink()
        self.assertEqual(self.enroll(clock=at(26)), self.id())  # the control: its own path is the same enrollment
        held = self.rows(self.two)
        self.assertEqual(self.run_due(at(28))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_spelling_whose_steps_changed_changes_no_pair_and_the_id_still_runs(self):
        three, other = self.target("three"), self.folder / "other"
        (other / "deep").mkdir(parents=True)
        (other / "one").symlink_to(self.two)
        (other / "three").symlink_to(self.two)
        (other / "two").symlink_to(self.repo)
        self.spellings()
        alias, home, plain = self.folder / "alias", self.folder / "home", self.folder / "plain"
        jump = self.alias("jump", other / "deep")

        def swap():
            plain.rename(self.folder / "plain-before")
            plain.symlink_to(other / "deep")

        def swap_back():
            plain.unlink()
            (self.folder / "plain-before").rename(plain)

        def fold():
            jump.unlink()
            jump.mkdir()

        def fold_back():
            jump.rmdir()
            self.alias("jump", other / "deep")

        def point(name, to):
            return lambda: self.alias(name, to)

        for name, paths, change, back in (
                ("a folder that became a link", [plain / ".." / "one"], swap, swap_back),
                ("a link that became a folder", [jump / ".." / "two"], fold, fold_back),
                ("a link to the held target", [alias, alias / "docs" / "..", self.folder / "chain"],
                 point("alias", self.two), point("alias", self.repo)),
                ("a link that still leads home", [alias, alias / "docs" / ".."],
                 point("alias", self.folder / "near"), point("alias", self.repo)),
                ("a link to itself", [alias, self.folder / "chain"], point("alias", "alias"), point("alias", self.repo)),
                ("a folder link", [home / "one", home / "deep" / ".." / "one", home / "three", home / "two"],
                 point("home", other), point("home", self.folder))):
            for moment in ("before", "first clock", "last clock"):
                with self.subTest(name, moment=moment):
                    self.fresh()
                    self.enroll(three)
                    self.resolve(slot(25), "failed")
                    held = self.rows(self.two)
                    for path in paths:
                        self.changes_nothing(path)
                    try:
                        self.assertEqual(self.run_changing({moment: change})["state"], "noop")
                        for path in paths:
                            self.changes_nothing(path)
                    finally:
                        back()
                    self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])
                    self.assertEqual(self.rows(self.two), held)

    def test_p1_a_folder_where_a_link_was_goes_by_its_own_name(self):
        self.changes_nothing(self.alias("alias", self.repo))
        (self.folder / "alias").unlink()
        new = self.target("alias")
        (new / "docs").mkdir()
        self.changes_nothing(new / "docs" / "..")
        self.enroll(new)
        self.assertEqual(self.run_due(at(28), new)["state"], "noop")
        self.assertEqual(self.calls, [((str(new), "docs-refs"), slot(28))])
        new.rename(self.folder / "new")
        kept = self.rows(new)
        for back_to in (self.repo, self.two):
            self.changes_nothing(self.alias("alias", back_to))
            self.changes_nothing(self.folder / "alias" / "docs" / "..")
        self.assertEqual(self.rows(new), kept)

    def test_p1_a_target_whose_own_name_is_not_text_is_refused_before_any_write(self):
        self.refuses_to_enroll(self.target(os.fsdecode(b"bad\xff")))

    def test_p1_what_a_final_link_leads_to_is_not_even_opened(self):
        self.refuses_to_enroll(self.alias("alias", self.target("three")), "cannot open")

    def test_p1_folders_and_links_that_change_places_never_reach_another_pair(self):
        """Claude-6 and `stable`: the round 3 routes to the held pair, by a folder that became a link and back."""
        old, new, home = self.folder / "old", self.folder / "new", self.folder / "home"
        old.mkdir()
        new.mkdir()
        inner = self.target("old/one")
        self.enroll(inner)
        home.symlink_to(old)
        stable = self.alias("stable", home)
        self.refuses_to_enroll(home / "one")
        self.refuses_to_enroll(stable / "one")
        home.unlink()
        new.rename(home)
        held_target = self.target("home/two")
        (home / "one").symlink_to("two")
        self.enroll(held_target)
        routine.run_due(self.state, self.id(held_target), at(25), lambda pair, when: "uncertain")
        held = self.rows(held_target)
        self.refuses_to_enroll(home / "one")
        self.refuses_to_enroll(stable / "two")
        for wrong in (home / "one", stable / "two", old / "one"):
            with self.assertRaisesRegex(routine.Refused, "not enrolled"):
                routine.resolve(self.state, str(wrong), slot(25), "failed", "checked")
        with self.assertRaisesRegex(routine.Refused, "holds nothing"):
            routine.resolve(self.state, self.id(inner), slot(25), "failed", "checked")
        self.assertEqual(self.rows(held_target), held)
        self.assertEqual(self.run_due(at(28), inner)["state"], "noop")
        self.assertEqual(self.calls, [((str(inner), "docs-refs"), slot(28))])
        self.assertEqual(self.rows(held_target), held)

    def test_p1_an_unchanged_pair_runs_once_whatever_other_links_and_enrollments_did(self):
        """Codex-9: a history of links, folders and enrollments beside the first target, which stays."""
        source, other, home = self.folder / "source", self.folder / "other", self.folder / "home"
        source.mkdir()
        other.mkdir()
        inner = self.target("source/one")
        self.enroll(inner)
        for number in range(3):
            home.symlink_to(source)
            self.refuses_to_enroll(home / "one")
            home.unlink()
            home.symlink_to(other)
            extra = self.target(f"other/extra-{number}")
            self.enroll(extra)
            routine.retire(self.state, self.id(extra), at(25, "17:00"))
            home.unlink()
        late = self.target("other/one")
        self.enroll(late)
        home.symlink_to(other)
        held = self.rows(self.two)
        for repo in (inner, self.repo):
            self.calls.clear()
            self.assertEqual(self.run_due(at(28), repo)["state"], "noop")
            self.assertIsNone(self.run_due(at(28), repo))
            self.assertEqual(self.calls, [((str(repo), "docs-refs"), slot(28))])
        self.assertEqual(self.rows(self.two), held)

    def test_p1_an_id_does_not_need_the_working_folder(self):
        gone = self.folder / "cwd"
        self.addCleanup(os.chdir, os.getcwd())

        def lose_the_folder():
            gone.mkdir()
            os.chdir(gone)
            gone.rmdir()

        for moment in ("control", *self.MOMENTS):
            with self.subTest(moment):
                self.fresh()
                self.resolve(slot(25), "failed")
                try:
                    self.assertEqual(self.run_changing({moment: lose_the_folder})["state"], "noop")
                    routine.pause(self.state, self.id())
                    routine.resume(self.state, self.id())
                    self.enroll(clock=at(29))
                    self.assertEqual(self.run_due(at(29))["state"], "noop")
                finally:
                    os.chdir(self.folder)
                self.assertEqual([when for _, when in self.calls], [slot(28), slot(29)])

    def test_p1_starts_by_one_id_at_once_execute_once(self):
        held, log, barrier = self.rows(self.two), self.folder / "log", self.spawn.Barrier(5)
        for process in [self.process(contend, self.state, self.id(), log, barrier) for _ in range(5)]:
            process.join(60)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(log.read_text(encoding="utf-8"), f"docs-refs {slot(28)}\n")
        self.assertEqual(self.rows(self.two), held)

    def test_p1_consent_withdrawn_after_the_reservation_blocks_only_that_pair(self):
        held = self.rows(self.two)
        result = self.reserve_then(lambda: self.rules(enabled="false"))
        self.assertEqual(result, {"slot": slot(28), "state": "blocked", "reason": "disabled in the rules"})
        self.assertEqual((self.calls, self.rows(self.two)), ([], held))

    def test_p1_starts_and_matching_enrollments_at_once_execute_once(self):
        held, log, barrier = self.rows(self.two), self.folder / "log", self.spawn.Barrier(6)
        processes = [self.process(contend, self.state, self.id(), log, barrier) for _ in range(3)]
        processes += [self.process(contend_enrolling, self.state, self.repo, barrier) for _ in range(3)]
        for process in processes:
            process.join(60)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(log.read_text(encoding="utf-8"), f"docs-refs {slot(28)}\n")
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_matching_enrollment_after_the_reservation_executes_once(self):
        self.assertEqual(self.reserve_then(lambda: self.enroll(clock=at(28)))["state"], "noop")
        self.assertIsNone(self.run_due(at(28)))
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])


class Identity(Pairs):
    """Enrollment chooses by path and folder together, and nothing else ever changes which id a call means."""

    def active(self, clock=at(28)):
        return sorted(p["id"] for p in routine.status(self.state, clock) if not p["retired"])

    def test_an_id_is_new_text_for_each_enrollment_and_the_same_for_a_matching_one(self):
        ids = [self.id(), self.id(self.two)]
        self.assertEqual([type(id) for id in ids], [str, str])
        self.assertNotEqual(*ids)
        self.assertEqual(sorted(ids), self.active())
        routine.pause(self.state, ids[1])
        held = self.rows(self.two)
        self.assertEqual(self.enroll(self.two, clock=at(28)), ids[1])
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.status(at(28), self.two)["paused"], True)

    def test_an_id_is_compared_whole(self):
        before = self.files()
        for wrong in (self.id()[:-1], self.id() + " ", self.id().upper() + "x", self.id().encode(), 1, None, "%", self.repo):
            for operation in (lambda: routine.pause(self.state, wrong), lambda: routine.resume(self.state, wrong),
                              lambda: routine.resolve(self.state, wrong, slot(25), "failed", "checked"),
                              lambda: routine.retire(self.state, wrong, at(28)),
                              lambda: routine.run_due(self.state, wrong, at(28), self.spy)):
                with self.subTest(wrong), self.assertRaisesRegex(routine.Refused, "not enrolled"):
                    operation()
        self.assertEqual((self.files(), self.calls), (before, []))

    def test_every_operation_on_one_id_leaves_the_other_as_it_was(self):
        """The same visible folders in every order: the paths lead to each other's target meanwhile."""
        def swap():
            self.repo.rename(self.folder / "moved")
            self.two.rename(self.repo)
            (self.folder / "moved").rename(self.two)

        for name, change, back in (("in place", lambda: None, lambda: None), ("linked", self.link, self.unlink),
                                   ("swapped", swap, swap)):
            for mine, other in ((self.repo, self.two), (self.two, self.repo)):
                with self.subTest(name, mine=mine.name):
                    self.fresh()
                    change()
                    try:
                        theirs = self.rows(other)
                        self.run_due(at(28), mine)
                        for operation in (lambda: routine.pause(self.state, self.id(mine)),
                                          lambda: routine.resume(self.state, self.id(mine)),
                                          lambda: routine.resolve(self.state, self.id(mine), slot(25), "failed", "checked"),
                                          lambda: self.run_due(at(29), mine),
                                          lambda: routine.retire(self.state, self.id(mine), at(29, "18:01"))):
                            before = self.rows(mine)
                            operation()
                            self.assertNotEqual(self.rows(mine), before)
                            self.assertEqual(self.rows(other), theirs)
                        runs = name == "in place" or name == "linked" and mine == self.two  # whose own path did not change
                        self.assertEqual(len(self.calls), int(runs))
                        self.assertEqual(self.active(), [self.id(other)])
                    finally:
                        back()

    def test_swapped_folders_cannot_be_enrolled_by_either_path(self):
        rows = self.rows(self.repo), self.rows(self.two)
        self.repo.rename(self.folder / "moved")
        self.two.rename(self.repo)
        (self.folder / "moved").rename(self.two)
        for path in (self.repo, self.two):
            with self.assertRaises(routine.Refused) as refused:
                routine.enroll(self.state, path, "docs-refs", EXAMPLE, at(28))
            for id in (self.id(), self.id(self.two)):
                self.assertIn(id, str(refused.exception))
        self.assertEqual((self.rows(self.repo), self.rows(self.two)), rows)

    def test_a_moved_target_is_refused_until_its_id_is_retired(self):
        old, moved = self.id(), self.folder / "moved"
        self.repo.rename(moved)
        with self.assertRaisesRegex(routine.Refused, old):
            routine.enroll(self.state, moved, "docs-refs", EXAMPLE, at(26))
        self.assertEqual(self.run_due(at(28))["reason"], self.MOVED)
        with self.assertRaisesRegex(routine.Refused, "this minute"):
            routine.retire(self.state, old, at(28))
        routine.retire(self.state, old, at(28, "18:01"))
        self.assertNotEqual(self.enroll(moved, clock=at(28, "18:01")), old)
        self.assertEqual(self.run_due(at(29), moved)["state"], "noop")
        self.assertEqual(self.calls, [((str(moved), "docs-refs"), slot(29))])

    def clone(self):
        self.repo.rename(self.folder / "moved")
        self.target("one")

    def test_a_clone_at_the_path_is_blocked_until_the_old_id_is_retired(self):
        old = self.id()
        identity, first = routine._identity, self.rows(self.repo)[0][0][2]
        self.clone()

        def same_inode(handle):  # the system gave the clone the number of the folder that was there
            now = identity(handle)
            return " ".join((*first.split()[:2], now.split()[2])) if os.path.samestat(
                os.fstat(handle), os.stat(self.repo)) else now

        self.assertEqual(len(first.split()), 3)
        for number, patch in enumerate((contextlib.nullcontext(), mock.patch.object(routine, "_identity", same_inode))):
            with self.subTest(controlled=bool(number)), patch:
                day, held = 28 + number, self.rows(self.two)
                self.assertEqual(self.run_due(at(day)), {"slot": slot(day), "state": "blocked", "reason": self.MOVED})
                self.assertEqual(self.status(at(day))["last_observed"]["transmission"], "not_sent")
                with self.assertRaisesRegex(routine.Refused, old):
                    self.enroll(clock=at(day))
                self.assertEqual((self.calls, self.rows(self.two)), ([], held))
        routine.retire(self.state, old, at(29, "18:01"))
        kept = next(p for p in routine.status(self.state, at(30)) if p["id"] == old)
        self.assertEqual({row["slot"]: row["state"] for row in kept["slots"]},
                         {slot(25): "missed", slot(28): "blocked", slot(29): "blocked"})
        self.assertNotEqual(self.enroll(clock=at(29, "18:02")), old)
        self.assertEqual(self.run_due(at(30))["state"], "noop")
        self.assertIsNone(self.run_due(at(30)))
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(30))])

    def test_a_held_id_cannot_leave_its_target_before_it_is_resolved(self):
        for name, change in (("moved", lambda: self.repo.rename(self.folder / "moved")), ("replaced", self.clone),
                             ("gone", lambda: shutil.rmtree(self.repo)), ("in place", lambda: None)):
            with self.subTest(name):
                self.fresh()
                old, held = self.id(), self.rows(self.repo)
                change()
                here = self.folder / "moved" if name == "moved" else self.repo
                with self.assertRaisesRegex(routine.Refused, "unresolved"):
                    routine.retire(self.state, old, at(28))
                if name == "in place":
                    self.assertEqual(self.enroll(clock=at(28)), old)
                else:
                    with self.assertRaises(routine.Refused):
                        routine.enroll(self.state, here, "docs-refs", EXAMPLE, at(28))
                self.assertEqual(self.rows(self.repo), held)
                self.resolve(slot(25), "failed")
                routine.retire(self.state, old, at(28))
                if name == "gone":
                    self.target("one")
                self.assertNotEqual(routine.enroll(self.state, here, "docs-refs", EXAMPLE, at(28)), old)
                if name in ("moved", "replaced"):
                    shutil.rmtree(self.repo, ignore_errors=True)
                    (self.folder / "moved").rename(self.repo)

    def test_the_same_folder_has_its_own_id_for_another_cleaner(self):
        with open(self.two / ".cleaners.toml", "a", encoding="utf-8") as file:
            file.write('\n[cleaners.other]\nenabled = true\nlevel = "shadow"\nschedule = "0 18 * * 1-5"\n')
        held = self.rows(self.two)
        other = routine.enroll(self.state, self.two, "other", EXAMPLE, at(26))
        self.assertEqual(routine.run_due(self.state, other, at(28), self.spy)["state"], "noop")
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.active(), sorted((self.id(), self.id(self.two), other)))

    def test_a_folder_without_a_birth_time_is_refused_before_any_write(self):
        three = self.target("three")
        with mock.patch.object(routine, "_identity", return_value=None):
            self.refuses_to_enroll(three, "birth time")
        self.enroll(three)

    def test_a_system_that_gives_no_birth_time_names_no_folder(self):
        def statx(handle, path, flags, mask, found):
            system.statx(handle, path, flags, mask, found)
            found[0:4] = (int.from_bytes(found[0:4], sys.byteorder) & ~hidden).to_bytes(4, sys.byteorder)
            return 0

        system = routine.ctypes.CDLL(None)
        with routine._state(self.repo) as handle, \
                mock.patch.object(routine.ctypes, "CDLL", return_value=mock.Mock(statx=statx)):
            hidden = 0
            whole = routine._identity(handle)
            self.assertEqual(len(whole.split()), 3)
            with mock.patch.object(os, "fstatvfs", return_value=mock.Mock(f_fsid=1)):  # the same numbers elsewhere
                self.assertEqual(routine._identity(handle).split(), ["1", *whole.split()[1:]])
                self.assertNotEqual(routine._identity(handle), whole)
            hidden = 0x800
            self.assertIsNone(routine._identity(handle))

    def test_a_folder_made_again_at_the_same_path_is_another_one(self):
        seen = set()
        for _ in range(5):
            folder = self.folder / "again"
            folder.mkdir()
            handle = routine._bind(folder)
            seen.add(routine._identity(handle))
            os.close(handle)
            folder.rmdir()
        self.assertEqual(len(seen), 5)

    # retire

    def test_retiring_marks_what_never_ran_as_missed_and_ends_the_id(self):
        id = self.id()
        self.run_due(at(25))
        routine.pause(self.state, id)
        routine.retire(self.state, id, at(29))
        self.assertEqual(self.states(at(31)), {slot(25): "noop", slot(28): "missed", slot(29): "missed"})
        self.assertEqual([p["retired"] for p in routine.status(self.state, at(31))], [at(29)().isoformat(), None])
        before, held = self.files(), self.rows(self.two)
        for operation in (lambda: routine.pause(self.state, id), lambda: routine.resume(self.state, id),
                          lambda: self.resolve(slot(25), "failed"), lambda: self.run_due(at(30)),
                          lambda: routine.retire(self.state, id, at(30))):
            with self.assertRaisesRegex(routine.Refused, "retired"):
                operation()
        self.assertEqual((self.files(), self.rows(self.two), len(self.calls)), (before, held, 1))
        self.assertNotEqual(self.enroll(clock=at(29)), id)  # and the new one starts without the pause
        self.assertEqual((self.states(at(29)), self.status(at(29))["paused"]), ({}, False))
        self.assertEqual(self.run_due(at(30))["state"], "noop")

    def test_retiring_is_refused_in_a_minute_the_id_used_so_no_new_id_runs_it_again(self):
        id = self.id()
        for day, use in ((28, lambda: None), (29, lambda: self.rules(enabled="false"))):
            use()
            result = self.run_due(at(day))
            self.rules()
            before = self.rows(self.repo)
            with self.subTest(result["state"]):
                with self.assertRaisesRegex(routine.Refused, "this minute"):
                    routine.retire(self.state, id, lambda: at(day)().replace(second=59))
                self.assertEqual(self.rows(self.repo), before)
        self.assertEqual(len(self.calls), 1)
        routine.retire(self.state, id, at(29, "18:01"))
        self.enroll(clock=at(29, "18:01"))
        self.assertIsNone(self.run_due(at(29, "18:01")))
        self.assertEqual(len(self.calls), 1)

    def test_retiring_a_minute_that_ended_missed_is_allowed(self):
        self.rules(schedule="0 19 * * 1-5")
        self.enroll(schedule="0 19 * * 1-5", clock=at(28))
        self.assertEqual(self.states(at(28))[slot(28)], "missed")
        routine.retire(self.state, self.id(), at(28))

    def test_a_resolved_attempt_still_used_its_minute(self):
        self.crash()
        self.resolve(slot(28), "failed")
        with self.assertRaisesRegex(routine.Refused, "this minute"):
            routine.retire(self.state, self.id(), at(28))
        routine.retire(self.state, self.id(), at(28, "18:01"))

    def test_a_running_id_is_not_retired_and_a_retired_one_never_starts(self):
        entered, leave = self.spawn.Event(), self.spawn.Event()
        process = self.process(linger, self.state, self.id(), entered, leave)
        self.assertTrue(entered.wait(30))
        for clock in (at(28), at(28, "18:05")):
            with self.assertRaisesRegex(routine.Refused, "unresolved"):
                routine.retire(self.state, self.id(), clock)
        self.assertEqual(self.enroll(clock=at(28)), self.id())
        leave.set()
        process.join(30)
        self.assertEqual(self.states(at(28))[slot(28)], "noop")
        routine.retire(self.state, self.id(), at(28, "18:05"))

    def test_a_call_that_waited_for_the_state_reads_the_clock_after_the_wait(self):
        id, three = self.id(), self.target("three")
        for name, operation in (("run", lambda clock: routine.run_due(self.state, id, clock, self.spy)),
                                ("enroll", lambda clock: self.enroll(three, clock=clock)),
                                ("retire", lambda clock: routine.retire(self.state, id, clock))):
            with self.subTest(name):
                entered, leave, reads = self.spawn.Event(), self.spawn.Event(), []

                def clock():
                    reads.append(leave.is_set())
                    return at(29, "19:00")()

                process = self.process(occupy, self.state, entered, leave)
                self.assertTrue(entered.wait(30))
                thread = threading.Thread(target=operation, args=(clock,))
                thread.start()
                thread.join(0.2)
                self.assertTrue(thread.is_alive())
                leave.set()
                thread.join(30)
                process.join(30)
                self.assertTrue(reads and all(reads))

    def test_two_first_enrollments_at_once_agree_on_one_id(self):
        for round in range(3):
            self.state = self.folder / f"first-{round}"
            barrier, out = self.spawn.Barrier(2), self.spawn.Queue()
            for _ in range(2):
                self.process(contend_for_an_id, self.state, self.repo, barrier, out)
            ids = [out.get(timeout=30) for _ in range(2)]
            self.assertEqual(self.active(at(28)), sorted(set(ids)))
            self.assertEqual(len(set(ids)), 1)

    def test_a_retirement_against_an_enrollment_leaves_one_or_no_active_id(self):
        seen = set()
        for _ in range(4):
            old, barrier, out = self.enroll(clock=at(26)), self.spawn.Barrier(2), self.spawn.Queue()
            held = self.rows(self.two)
            processes = [self.process(contend_for_an_id, self.state, self.repo, barrier, out),
                         self.process(contend_retiring, self.state, old, 26, barrier, out)]
            answers = [out.get(timeout=30) for _ in range(2)]
            for process in processes:
                process.join(30)
            self.assertIn("retired", answers)
            answers.remove("retired")
            rows = {p["id"]: p for p in routine.status(self.state, at(27)) if p["repo"] == str(self.repo)}
            self.assertTrue(rows[old]["retired"])
            self.assertEqual([id for id in rows if not rows[id]["retired"]], [] if answers == [old] else answers)
            self.assertEqual(self.rows(self.two), held)
            seen.add(answers == [old])
        self.assertTrue(seen)

    def test_a_retirement_against_a_start_never_has_both(self):
        for round in range(4):
            self.fresh()
            self.resolve(slot(25), "failed")
            log, barrier, out = self.folder / f"log-{round}", self.spawn.Barrier(2), self.spawn.Queue()
            processes = [self.process(contend_or_refuse, self.state, self.id(), log, barrier),
                         self.process(contend_retiring, self.state, self.id(), 28, barrier, out)]
            answer = out.get(timeout=30)
            for process in processes:
                process.join(30)
            ran = log.read_text(encoding="utf-8") if log.exists() else ""
            self.assertEqual(ran, "" if answer == "retired" else f"docs-refs {slot(28)}\n")
            self.assertEqual(self.states(at(28))[slot(28)], "missed" if answer == "retired" else "noop")


class Folder(Base):
    """One call works in the state folder it opened first, which is in no enrolled target."""

    def tree(self, folder=None):
        folder = folder or self.folder
        return {str(path): os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
                for path in (folder, *sorted(folder.rglob("*")))}

    def test_a_first_enrollment_makes_one_plain_name_or_nothing(self):
        (self.folder / "dangling").symlink_to(self.repo / "state")
        (self.folder / "to-target").symlink_to(self.repo)
        before = self.tree()
        for state, why in (("missing/../one/state", ""), ("missing/state", ""), ("dangling", ""), ("one/state", "outside"),
                           ("one/.git/state", "outside"), ("to-target/state", "outside"), ("one/../one/state", "outside"),
                           (".cleaners.toml/state", ""), ("new/..", "plain name"), ("new/", "plain name"),
                           ("new/.", "plain name")):
            with self.subTest(state), self.assertRaisesRegex(OSError, why):
                routine.enroll(f"{self.folder}/{state}", self.repo, "docs-refs", EXAMPLE, at(25))
            self.assertEqual(self.tree(), before)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        for state in ("new", f"{self.folder}/one/../new2"):
            routine.enroll(state, self.repo, "docs-refs", EXAMPLE, at(25))
            self.assertEqual([p["repo"] for p in routine.status(state, at(25))], [str(self.repo)])
        self.assertEqual(self.tree(self.repo), {k: v for k, v in before.items() if k.startswith(str(self.repo))})

    def test_a_first_enrollment_in_a_folder_that_is_there_needs_a_plain_name_too(self):
        store, clock = self.folder / "store", mock.Mock(side_effect=AssertionError("too late"))
        (store / "sub").mkdir(parents=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(store)
        others = (f"{store}/sub/..", f"{store}/", f"{store}/.", ".", "sub/..", "./", os.fsencode(f"{store}/"))
        before = self.tree()
        for state in (*others, "sub/.", "sub/"):
            with self.subTest(state), self.assertRaisesRegex(routine.Refused, "plain name"):
                routine.enroll(state, self.repo, "docs-refs", EXAMPLE, clock)
            self.assertEqual(self.tree(), before)
        id = routine.enroll(store, self.repo, "docs-refs", EXAMPLE, at(25))  # the control: its plain name
        for state in others:  # once it has a database any spelling is the same state
            with self.subTest(state, database=True):
                self.assertEqual(routine.enroll(state, self.repo, "docs-refs", EXAMPLE, at(25)), id)
                self.assertEqual([p["id"] for p in routine.status(state, at(25))], [id])
        self.assertEqual(list((store / "sub").iterdir()), [])

    def test_an_enrollment_reads_the_text_of_each_path_once(self):
        class Turning(os.PathLike):
            def __init__(self, first, then):
                self.first, self.then, self.reads = str(first), str(then), 0

            def __fspath__(self):
                self.reads += 1
                return self.then if self.reads > 1 and turned else self.first

        turned, moved = [], self.folder / "moved"
        two = self.target("two")

        def clock():
            turned.append(1)
            self.repo.rename(moved)
            return at(25)()

        given = Turning(self.repo, moved)
        with self.assertRaisesRegex(routine.Refused, "another place"):
            routine.enroll(self.state, given, "docs-refs", EXAMPLE, clock)
        self.assertEqual((given.reads, self.files()), (1, {}))
        for there in (False, True):  # the state folder: a new one, and one that is there
            state, other = self.folder / f"state-{there}", self.folder / f"other-{there}"
            if there:
                state.mkdir()
            given, target = Turning(state, other), Turning(two, moved)
            id = routine.enroll(given, target, "docs-refs", EXAMPLE, at(25))
            self.assertEqual([(p["id"], p["repo"]) for p in routine.status(state, at(25))], [(id, str(two))])
            self.assertEqual((given.reads, target.reads, other.exists()), (1, 1, False))
        moved.rename(self.repo)
        turned.clear()
        same = Turning(self.repo, self.repo)  # the control: a path object that always answers the same
        self.assertEqual(routine.enroll(self.state, same, "docs-refs", EXAMPLE, at(25)), self.enroll())

    def test_a_link_made_at_the_new_name_meanwhile_is_not_followed(self):
        mkdir, other = os.mkdir, self.folder / "other"
        other.mkdir()

        def race(name, *args, **more):
            if name == "state":
                self.state.symlink_to(other)
            return mkdir(name, *args, **more)

        with mock.patch.object(os, "mkdir", race), self.assertRaises(OSError):
            self.enroll()
        self.assertEqual(list(other.iterdir()), [])

    def operations(self, repo):
        clock = mock.Mock(side_effect=AssertionError("too late"))
        id = self.known[str(repo)]
        return {"run": lambda: routine.run_due(self.state, id, clock, self.spy),
                "pause": lambda: routine.pause(self.state, id), "resume": lambda: routine.resume(self.state, id),
                "resolve": lambda: routine.resolve(self.state, id, slot(25), "failed", "checked"),
                "retire": lambda: routine.retire(self.state, id, clock),
                "enroll": lambda: routine.enroll(self.state, repo, "docs-refs", EXAMPLE, clock)}

    def test_a_state_folder_in_a_target_stops_every_id_until_it_is_out(self):
        two = self.target("two")
        self.known = {str(repo): self.enroll(repo) for repo in (self.repo, two)}
        self.answer = "uncertain"
        self.run_due(at(25))
        self.answer, home = "noop", self.state
        self.calls.clear()
        (self.repo / "deep").mkdir()
        for inside in (self.repo / "state", self.repo / "deep" / "state"):
            home.rename(inside)
            for path in (inside, home):
                if path == home:
                    home.symlink_to(inside)
                self.state = path
                before = self.tree()
                for repo in (self.repo, two):
                    for name, operation in self.operations(repo).items():
                        with self.subTest(name, repo=repo.name, linked=path == home):
                            with self.assertRaisesRegex(routine.Refused, "outside"):
                                operation()
                            self.assertEqual((self.tree(), self.calls), (before, []))
                self.assertEqual(len(routine.status(self.state, at(28))), 2)  # a reader writes nothing
            home.unlink()
            inside.rename(home)
        self.state = home
        self.assertEqual(self.run_due(at(28), two)["state"], "noop")

    def test_a_target_around_the_state_folder_is_refused(self):
        around = self.target("around")
        self.state = around / "state"
        self.state.mkdir()
        before = self.tree()
        with self.assertRaisesRegex(routine.Refused, "outside"):
            self.enroll(around)
        self.assertEqual(self.tree(), before)
        self.enroll()  # the control: this state is outside the other target
        before = self.tree()
        with self.assertRaisesRegex(routine.Refused, "outside"):
            self.enroll(around)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.run_due(at(28))["state"], "noop")

    def test_a_plain_folder_at_the_old_path_of_a_target_is_no_target(self):
        for name in ("a plain folder", "a clone nobody enrolled"):
            with self.subTest(name):
                two = self.target("two")
                self.state = self.folder / "state"
                self.enroll()
                self.enroll(two)
                ids = self.id(), self.id(two)
                two.rename(self.folder / "away")
                two.mkdir() if name == "a plain folder" else self.target("two")
                self.state.rename(two / "state")
                self.state = two / "state"
                self.calls.clear()
                self.assertEqual(routine.run_due(self.state, ids[0], at(28), self.spy)["state"], "noop")
                self.assertIsNone(routine.run_due(self.state, ids[0], at(28), self.spy))
                self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])
                blocked = routine.run_due(self.state, ids[1], at(28), self.spy)
                self.assertEqual((blocked["state"], len(self.calls)), ("blocked", 1))
                shutil.rmtree(two)
                shutil.rmtree(self.folder / "away")

    def test_a_state_path_that_changes_during_a_call_changes_nothing(self):
        """Codex-8 and Codex-7: the link given as state, or the working folder of a relative one, changes at each step."""
        self.addCleanup(os.chdir, os.getcwd())
        for form in ("link", "relative"):
            for moment in ("control", "first clock", "reserved", "last clock", "callback", "settling"):
                with self.subTest(form, moment=moment):
                    base = self.folder / f"{form}-{moment}"
                    (base / "there").mkdir(parents=True)
                    real, other = base / "state", base / "there" / "state"
                    (self.repo / "state").mkdir(exist_ok=True)
                    self.state = other  # another state, whose attempt was interrupted
                    self.enroll()
                    with self.assertRaises(ZeroDivisionError):
                        routine.run_due(other, self.id(), at(28), lambda pair, when: 1 / 0)
                    self.state = real
                    self.enroll()
                    given = base / "given" if form == "link" else "state"
                    if form == "link":
                        given.symlink_to(real)
                    os.chdir(base)
                    before, target, clocks, writes, write = self.tree(other), self.tree(self.repo), [], [], routine._write

                    def happen(now):
                        if now != moment:
                            return
                        if form == "link":
                            given.unlink()
                            given.symlink_to(other)
                        else:
                            os.chdir(self.repo if moment != "callback" else other.parent)

                    def clock():
                        clocks.append(1)
                        happen("first clock" if len(clocks) == 1 else "last clock")
                        return at(28)()

                    def writing(*args, **more):
                        writes.append(1)
                        happen({2: "reserved", 3: "settling"}.get(len(writes)))
                        return write(*args, **more)

                    def callback(pair, when):
                        happen("callback")
                        self.assertEqual(self.states(at(28))[slot(28)], "running")
                        return self.spy(pair, when)

                    self.calls.clear()
                    with mock.patch.object(routine, "_write", writing):
                        result = routine.run_due(given, self.id(), clock, callback)
                    self.assertEqual((result["state"], len(self.calls)), ("noop", 1))
                    self.assertEqual(self.states(at(28))[slot(28)], "noop")
                    self.assertEqual((self.tree(other), self.tree(self.repo)), (before, target))

    def test_a_state_path_that_changes_during_a_status_never_calls_a_live_owner_interrupted(self):
        self.addCleanup(os.chdir, os.getcwd())
        self.enroll()
        shutil.copytree(self.state, self.folder / "there" / "state")
        given = self.folder / "given"
        given.symlink_to(self.state)
        entered, leave = self.spawn.Event(), self.spawn.Event()
        self.process(linger, self.state, self.id(), entered, leave)
        self.assertTrue(entered.wait(30))
        for path in (self.state, given, "state"):
            os.chdir(self.folder)
            reads = []

            def clock():
                reads.append(1)
                if path == given:
                    given.unlink()
                    given.symlink_to(self.folder / "there" / "state")
                elif path == "state":
                    os.chdir(self.folder / "there")
                return at(28)()

            with self.subTest(path):
                self.assertEqual(routine.status(path, clock)[0]["last_observed"]["state"], "running")
                self.assertEqual(len(reads), 1)
        leave.set()

    def test_links_at_the_names_of_the_state_files_are_refused(self):
        self.enroll()
        id, elsewhere = self.id(), self.folder / "elsewhere"
        elsewhere.write_bytes((self.state / "routine.db").read_bytes())
        kept = elsewhere.read_bytes()
        lock = self.state / f"{id}.lock"
        lock.symlink_to(self.folder / "made")
        with self.assertRaises(OSError):
            self.run_due(at(28))
        self.assertFalse((self.folder / "made").exists())
        lock.unlink()
        (self.state / "routine.new").symlink_to(elsewhere)  # a leftover is removed, never written through
        self.assertEqual(self.run_due(at(28))["state"], "noop")
        self.assertEqual(elsewhere.read_bytes(), kept)
        (self.state / "routine.db").unlink()
        (self.state / "routine.db").symlink_to(elsewhere)
        for operation in (lambda: self.run_due(at(29)), lambda: routine.status(self.state, at(29)), self.enroll):
            with self.assertRaises(OSError):
                operation()
        self.assertEqual((elsewhere.read_bytes(), len(self.calls)), (kept, 1))

    def test_a_link_at_the_name_of_an_owner_file_says_nothing_about_the_owner(self):
        self.enroll()
        self.crash()
        lock, elsewhere = self.state / f"{self.id()}.lock", self.folder / "elsewhere"
        self.assertEqual(self.states(at(28))[slot(28)], "interrupted")
        lock.rename(elsewhere)
        lock.symlink_to(elsewhere)
        for operation in (lambda: routine.status(self.state, at(28)), lambda: self.resolve(slot(28), "failed")):
            with self.assertRaises(OSError):
                operation()

    def test_only_an_enrollment_makes_a_state(self):
        for empty in (False, True):
            if empty:
                self.state.mkdir()
            before = self.tree()
            for operation in (lambda: routine.run_due(self.state, "id", at(28), self.spy),
                              lambda: routine.pause(self.state, "id"), lambda: routine.resume(self.state, "id"),
                              lambda: routine.resolve(self.state, "id", slot(28), "failed", "checked"),
                              lambda: routine.retire(self.state, "id", at(28)), lambda: routine.status(self.state, at(28))):
                with self.assertRaisesRegex(routine.Refused, "no routine state"):
                    operation()
            self.assertEqual(self.tree(), before)
        self.enroll()


class Receipt(Base):
    """What an answer proves about the send decides whether the pair is held."""

    def test_a05_only_a_proven_refusal_frees_the_next_slot_across_a_restart(self):
        def receipt(disposition, *transmission):
            return {"disposition": disposition, "simulated": True, "url": None, "reason": "why",
                    **{"transmission": value for value in transmission}}

        for number, (answer, sent, held) in enumerate((
                (receipt("blocked", "not_sent"), "not_sent", False), ("blocked", "unknown", True),
                (receipt("blocked"), "unknown", True), (receipt("blocked", "unknown"), "unknown", True),
                (receipt("blocked", "attempted"), "attempted", True),
                (receipt("failed", "not_sent"), "not_sent", False), (receipt("failed", "attempted"), "attempted", True),
                (receipt("noop", "not_sent"), "not_sent", False), (receipt("noop", "unknown"), "unknown", True),
                (receipt("created", "attempted"), "attempted", False), (receipt("reused", "not_sent"), "not_sent", False),
                (receipt("uncertain", "attempted"), "attempted", True),
                (receipt("uncertain", "not_sent"), "not_sent", True))):
            with self.subTest(answer=answer):
                self.state = self.folder / f"state-{number}"
                self.calls.clear()
                self.enroll()
                process = self.process(settle, self.state, self.id(), 25, answer)
                process.join(30)
                self.assertEqual(process.exitcode, 0)
                row = self.status(at(25))["last_observed"]
                plain = isinstance(answer, str)
                self.assertEqual((row["state"], row["transmission"], row["hold"], row["reason"]),
                                 (answer if plain else answer["disposition"], sent, held, "" if plain else "why"))
                self.assertIsNone(self.run_due(at(25)))  # never the same slot again
                self.assertEqual(self.run_due(at(28))["state"], "blocked" if held else "noop")
                self.assertEqual([when for _, when in self.calls], [] if held else [slot(28)])

    def test_a05_a_receipt_without_transmission_holds_unless_it_says_the_report_exists(self):
        for number, disposition in enumerate(routine.DISPOSITIONS):
            with self.subTest(disposition):
                self.state, held = self.folder / f"state-{number}", disposition not in ("created", "reused")
                self.enroll()
                self.answer = {"disposition": disposition}
                self.assertEqual(self.run_due(at(25))["state"], disposition)
                row = self.status(at(25))["last_observed"]
                self.assertEqual((row["state"], row["transmission"], row["hold"]), (disposition, "unknown", held))
                self.answer = "noop"
                self.assertEqual(self.run_due(at(28))["state"], "blocked" if held else "noop")

    def test_a05_a_resolution_cannot_contradict_what_the_slot_recorded(self):
        def receipt(disposition, *transmission):
            return {"disposition": disposition, **{"transmission": value for value in transmission}}

        for number, (answer, refused, allowed) in enumerate((
                (receipt("failed", "attempted"), ("created", "reused", "noop", "local_only", "blocked"), "failed"),
                (receipt("failed", "unknown"), ("created", "reused"), "failed"),
                (receipt("failed"), ("created", "reused"), "failed"),
                (receipt("blocked", "attempted"), ("created", "reused", "failed"), "blocked"),
                (receipt("uncertain", "not_sent"), ("created",), "reused"),  # a report that was already there
                (receipt("uncertain", "not_sent"), ("created",), "failed"),
                (receipt("uncertain", "attempted"), (), "created"), (receipt("uncertain"), (), "created"),
                (receipt("noop", "attempted"), (), "created"))):
            with self.subTest(answer=answer, allowed=allowed):
                self.state = self.folder / f"state-{number}"
                self.enroll()
                self.answer = answer
                self.run_due(at(25))
                before = self.status(at(25))
                for disposition in refused:
                    with self.assertRaises(routine.Refused, msg=disposition):
                        self.resolve(slot(25), disposition)
                    self.assertEqual(self.status(at(25)), before)
                self.assertTrue(before["held"])
                self.resolve(slot(25), allowed)
                row = self.status(at(25))["last_observed"]
                self.assertEqual((row["state"], row["resolution"], row["hold"]), (answer["disposition"], allowed, False))

    def test_a05_an_unreadable_receipt_holds_the_pair(self):
        for bad in ({}, {"transmission": "not_sent"}, {"disposition": "ok", "transmission": "not_sent"},
                    {"disposition": "blocked", "transmission": "none"}, {"disposition": "blocked", "transmission": False},
                    {"disposition": "created", "transmission": "not_sent"},
                    {"disposition": "blocked", "transmission": "not_sent", "reason": 3}, ["blocked"]):
            with self.subTest(bad):
                self.enroll()
                with self.assertRaises(ValueError):
                    routine.run_due(self.state, self.id(), at(28), lambda pair, when: bad)
                self.assertEqual(self.states(at(28))[slot(28)], "interrupted")
                self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")
                self.database("DELETE FROM slots")

    def test_a05_a_resolution_needs_evidence_and_happens_once(self):
        self.enroll()
        self.crash()
        for nothing in ("", "  ", None):
            with self.assertRaisesRegex(routine.Refused, "evidence"):
                routine.resolve(self.state, self.id(), slot(28), "failed", nothing)
        self.assertTrue(self.status(at(28))["held"])
        with self.assertRaisesRegex(routine.Refused, "holds nothing"):
            self.resolve(slot(25), "failed")
        barrier, out = self.spawn.Barrier(3), self.spawn.Queue()
        for _ in range(3):
            self.process(contend_resolving, self.state, self.id(), barrier, out)
        answers = sorted(out.get(timeout=30) for _ in range(3))
        self.assertEqual(answers.count("resolved"), 1)
        self.assertEqual(sum("holds nothing" in answer for answer in answers), 2)
        row = self.status(at(28))["last_observed"]
        self.assertEqual((row["state"], row["resolution"], row["evidence"], row["hold"]),
                         ("interrupted", "failed", "the destination has no report", False))

    def test_a05_an_answer_does_not_overwrite_a_reservation_that_changed(self):
        self.enroll()

        def callback(pair, when):
            self.database("UPDATE slots SET state = 'interrupted', hold = 0, resolution = 'failed'")
            return "created"

        with self.assertRaisesRegex(routine.Refused, "no longer"):
            routine.run_due(self.state, self.id(), at(28), callback)
        self.assertEqual(self.states(at(28))[slot(28)], "interrupted")


class Observation(Base):
    """P2: a status reads the same whatever a killed writer left and whatever this user may write."""

    def tree(self, folder):
        return {str(path): (path.lstat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
                for path in (folder, *sorted(folder.rglob("*")))}

    def observe(self, mode):
        """The status another process gets with the state folder at this mode and its temporary folder in the target."""
        out = self.spawn.Queue()
        self.state.chmod(mode)
        try:
            before = self.tree(self.state), self.tree(self.repo), sorted(self.folder.iterdir())
            self.process(watch_status, self.state, self.repo, out)
            answer, writes = out.get(timeout=30)
            self.assertEqual((self.tree(self.state), self.tree(self.repo), sorted(self.folder.iterdir())), before)
        finally:
            self.state.chmod(0o700)
        return answer, writes

    @unittest.skipIf(os.geteuid() == 0, "root ignores the mode")
    def test_p2_a_pending_write_reads_as_interrupted_and_held_at_any_mode(self):
        self.enroll()
        self.run_due(at(25))
        for pending in (False, True):  # without one, the intact database is the control
            if pending:
                self.crash()
                expected = routine.status(self.state, at(28))
                self.assertEqual((expected[0]["last_observed"]["state"], expected[0]["held"]), ("interrupted", True))
                self.crash(die_writing)
            else:
                expected = routine.status(self.state, at(28))
            self.assertEqual("routine.new" in self.files(), pending)
            for mode in (0o700, 0o500):
                with self.subTest(pending=pending, mode=oct(mode)):
                    self.assertEqual(self.observe(mode), (expected, []))

    @unittest.skipIf(os.geteuid() == 0, "root ignores the mode")
    def test_p2_a_writer_killed_at_each_boundary_leaves_one_readable_state(self):
        self.enroll()
        start = self.folder / "start"
        self.state.rename(start)
        held = None
        cases = [(die_in_transaction, (number, committed), state) for number, committed, state in (
            (1, False, "due"), (1, True, "interrupted"), (2, False, "interrupted"), (2, True, "interrupted"),
            (3, False, "interrupted"), (3, True, "noop"))]
        cases += [(die_running, (point, number), after if point in POINTS[-2:] else before) for point in POINTS
                  for number, before, after in ((1, "due", "interrupted"), (2, "interrupted", "noop"))]
        for die, args, state in cases:
            with self.subTest(die.__name__, args=args):
                shutil.rmtree(self.state, ignore_errors=True)
                shutil.copytree(start, self.state)
                process = self.process(die, self.state, self.id(), *args)
                process.join(30)
                self.assertEqual(process.exitcode, -signal.SIGKILL)
                # only a death inside a write leaves its new file
                self.assertEqual("routine.new" in self.files(), args[0] in POINTS[1:-2])
                answer, writes = self.observe(0o500)
                self.assertEqual(writes, [])
                self.assertEqual((answer[0]["last_expected"]["state"], answer[0]["held"]), (state, state == "interrupted"))
                self.assertEqual(self.observe(0o700), (answer, []))
                if state == "interrupted":
                    held = held or answer
                    self.assertEqual(answer, held)
                self.run_due(at(28))  # the next writer goes on from the same state on the disk
                self.assertEqual(self.states(at(28))[slot(28)], "noop" if state == "due" else state)
                self.assertNotIn("routine.new", self.files() if state == "due" else {})

    @unittest.skipIf(os.geteuid() == 0, "root ignores the mode")
    def test_p2_any_operation_killed_in_its_write_leaves_the_state_before_or_after_it(self):
        def seen(state):  # an id made by the enrollment itself is random
            return [{**p, "id": p["id"] == self.id()} for p in routine.status(state, at(29))]

        two = self.target("two")
        self.enroll()
        self.answer = "uncertain"
        self.run_due(at(25))
        self.resolve(slot(25), "failed")
        self.run_due(at(28))
        start, control = self.folder / "start", self.folder / "control"
        self.state.rename(start)
        id, clock = self.id(), Fixed(29)
        for operation, args in (("enroll", (two, "docs-refs", EXAMPLE, clock)), ("pause", (id,)),
                                ("resolve", (id, slot(28), "failed", "checked")), ("retire", (id, clock))):
            if operation == "retire":  # which needs nothing held
                routine.resolve(start, id, slot(28), "failed", "checked")
            shutil.rmtree(control, ignore_errors=True)
            shutil.copytree(start, control)
            before = seen(control)
            getattr(routine, operation)(control, *args)
            after = seen(control)
            self.assertNotEqual(before, after)
            for point in POINTS:
                with self.subTest(operation, point=point):
                    shutil.rmtree(self.state, ignore_errors=True)
                    shutil.copytree(start, self.state)
                    process = self.process(die_in, operation, point, 1, self.state, *args)
                    process.join(30)
                    self.assertEqual(process.exitcode, -signal.SIGKILL)
                    self.assertEqual(seen(self.state), after if point in POINTS[-2:] else before)
                    answer, writes = self.observe(0o500)
                    self.assertEqual((writes, self.observe(0o700)), ([], (answer, [])))

    def test_p2_a_first_enrollment_killed_in_its_write_is_no_state_or_a_whole_one(self):
        for point in POINTS:
            with self.subTest(point):
                shutil.rmtree(self.state, ignore_errors=True)
                process = self.process(die_in, "enroll", point, 1, self.state, self.repo, "docs-refs", EXAMPLE, Fixed(24))
                process.join(30)
                self.assertEqual(process.exitcode, -signal.SIGKILL)
                if point in POINTS[-2:]:
                    id = routine.status(self.state, at(25))[0]["id"]
                    self.assertEqual(self.enroll(clock=at(25)), id)
                else:
                    with self.assertRaisesRegex(routine.Refused, "no routine state"):
                        routine.status(self.state, at(25))
                    self.enroll(clock=at(25))

    def test_p2_any_part_of_a_killed_write_is_ignored(self):
        self.enroll()
        self.crash()
        expected, clean = routine.status(self.state, at(28)), (self.state / "routine.db").read_bytes()
        self.crash(die_writing)
        file, pending = self.state / "routine.db", self.state / "routine.new"
        whole = pending.read_bytes()
        both = [(slot(25), "missed"), (slot(28), "started")]

        def stored():  # asked of the file and not of the routine, which works out a slot that is not there
            with contextlib.closing(sqlite3.connect(file)) as db:
                return db.execute("SELECT slot, state FROM slots ORDER BY slot").fetchall()

        cases = [(f"{size} bytes", whole[:size]) for size in (0, 1, 27, 512, 4096, 4097, len(whole) // 2, len(whole))]
        for name, new in cases + [("zeros", bytes(1024)), ("not a database", b"text")]:
            with self.subTest(name):
                pending.write_bytes(new)
                self.assertEqual(routine.status(self.state, at(28)), expected)
                self.assertEqual((file.read_bytes(), pending.read_bytes()), (clean, new))
                self.assertEqual(stored(), both)
                routine.pause(self.state, self.id())
                self.assertFalse(pending.exists())
                self.assertEqual(routine.status(self.state, at(28)), [{**expected[0], "paused": True}])
                self.assertEqual(stored(), both)
                file.write_bytes(clean)

    def test_p2_a_write_is_flushed_before_it_is_seen_and_its_folder_after(self):
        self.enroll()
        events, fsync, replace = [], os.fsync, os.replace

        def sync(handle):
            kind = "folder" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file"
            fsync(handle)
            whole = kind == "folder" or os.fstat(handle).st_size == (self.state / "routine.new").stat().st_size > 0
            events.append((kind, whole))

        def rename(*args, **more):
            events.append(("rename", True))
            replace(*args, **more)

        with mock.patch.multiple(os, fsync=sync, replace=rename):
            result = routine.run_due(self.state, self.id(), at(28), lambda pair, when: events.append("callback") or "noop")
        write = [("file", True), ("rename", True), ("folder", True)]
        self.assertEqual((result["state"], events), ("noop", [*write, "callback", *write]))

    def test_p2_a_failed_write_of_the_answer_is_seen_by_the_side_of_the_rename_it_failed_on(self):
        fsync = os.fsync
        for failing, state, held in ((3, "interrupted", True), (4, "noop", False)):  # the file, then the folder
            with self.subTest(failing=failing):
                self.state, syncs = self.folder / f"state-{failing}", []
                self.enroll()

                def sync(handle):
                    syncs.append(handle)
                    if len(syncs) == failing:
                        raise OSError("disk")
                    fsync(handle)

                with mock.patch.object(os, "fsync", sync), self.assertRaisesRegex(OSError, "disk"):
                    self.run_due(at(28))
                self.assertEqual((self.states(at(28))[slot(28)], self.status(at(28))["held"]), (state, held))
        (self.state / "routine.db").write_bytes(b"damaged")
        with self.assertRaises(sqlite3.Error) as raised:
            routine.status(self.state, at(28))
        self.assertNotIsInstance(raised.exception, OSError)

    def test_p2_a_call_with_nothing_to_record_writes_nothing(self):
        self.enroll()
        self.run_due(at(25))
        before = self.tree(self.state)
        self.assertIsNone(self.run_due(at(25)))
        self.assertIsNone(self.run_due(at(26)))
        self.enroll(clock=at(26))
        self.assertEqual(self.tree(self.state), before)

    def test_p2_a_run_with_temporary_storage_in_the_target_leaves_it_alone(self):
        self.enroll()
        before = self.tree(self.repo)
        with mock.patch.dict(os.environ, TMPDIR=str(self.repo), SQLITE_TMPDIR=str(self.repo)), \
                mock.patch.object(tempfile, "tempdir", str(self.repo)):
            self.run_due(at(28))
            routine.retire(self.state, self.id(), at(29))
        self.assertEqual(self.tree(self.repo), before)
        with self.assertRaises(routine.Refused):
            self.run_due(at(30))
        with contextlib.closing(routine._load(os.open(self.state, os.O_RDONLY))) as db:
            self.assertEqual(db.execute("PRAGMA temp_store").fetchone()[0], 2)  # in memory


KILL = "kill"
ENGINE, NEXT = "a" * 40, "b" * 40  # two approved revisions
FACTS = {"level": "propose", "time": slot(25), "revision": ENGINE, "rules": "c" * 64}
REFUSAL = routine._refusal
FORBIDDEN, UNDECIDED, UNREADABLE = (suspension.REASONS[cause] for cause in ("forbidden", "undecided", "unreadable"))


def allowing_propose(*args):
    """What the rules allow, with the level that item 3.7 adds."""
    reason = REFUSAL(*args)
    return "" if reason == "unsupported level" else reason


class Cut:
    """os for suspension.py, where one call of this name fails before it does its work or after it."""

    def __init__(self, name, side, how, number=1):
        self.name, self.side, self.how, self.left = name, side, how, number

    def __getattr__(self, name):
        real = getattr(os, name)
        if name != self.name:
            return real

        def call(*args, **more):
            self.left -= 1
            if self.left:
                return real(*args, **more)
            if self.side == "after":
                real(*args, **more)
            if self.how == KILL:
                os.kill(os.getpid(), signal.SIGKILL)
            raise self.how("injected")
        return call


def one_slot(home, id, day, target, pin, answers, revision, die_at=None, cut=None):
    """One slot of the real routine around a stand-in for the run that item 3.7 builds. Returns what run_due returns.

    answers are those of the fixer, one for each finding. die_at is the event at which the process dies, and cut a failure
    as Cut takes it.
    """
    def event(name):
        with open(home.parent / "events", "a", encoding="utf-8") as log:
            log.write(name + "\n")
        if name == die_at:
            os.kill(os.getpid(), signal.SIGKILL)

    def run(pair, when):
        source = pathlib.Path(pair[0].folder, cleaner.RULES).read_bytes()
        if hashlib.sha256(source).hexdigest() != pin:
            return "blocked", routine.UNPINNED
        level = tomllib.loads(source.decode())["cleaners"][pair[1]]["level"]
        file = suspension.place(home, pair[1], target)
        if reason := suspension.admit(file, level):
            return "blocked", reason
        event("detector")
        if level != "propose":
            return "noop", level
        facts = {"level": level, "time": when, "revision": revision, "rules": pin}
        for answer in answers:
            suspension.mark(file, facts)
            event("marked")
            event("fixer")
            if answer == "killed":
                os.kill(os.getpid(), signal.SIGKILL)
            if answer == "unjudged":
                raise RuntimeError("the engine's own call that judges the permission")
            if answer == "forbidden":
                suspension.suspend(file, facts)
                event("suspended")
                return "blocked", FORBIDDEN
            event(answer)
            suspension.clear(file)
            if answer == "failed":
                return "failed", "the fixer failed"
        if answer == "allowed":
            event("goes on")
        return "noop", "the end of the stand-in"

    def callback(pair, when):
        try:
            disposition, reason = run(pair, when)
        except Exception as error:
            disposition, reason = "failed", type(error).__name__
        return {"disposition": disposition, "transmission": "not_sent", "reason": reason}

    with mock.patch.object(routine, "_refusal", allowing_propose), \
            mock.patch.object(suspension, "os", Cut(*cut) if cut else os):
        return routine.run_due(home / "state" / revision, id, at(day), callback, run=(revision, "simulated"))


class Suspension(Base):
    """Table S. Only the run inside a slot is a stand-in; the slots, the rules and the store are the real ones."""

    def setUp(self):
        super().setUp()
        self.home, self.slug = self.folder / "home", "team/one"
        (self.home / "state").mkdir(parents=True)
        patch = mock.patch.object(routine, "_refusal", allowing_propose)
        patch.start()
        self.addCleanup(patch.stop)
        self.install()

    def install(self, revision=ENGINE, slug=None, day=24):
        """What `clock add` leaves of a pair: its copy, its state and its pin."""
        self.slug, self.revision, self.state = slug or self.slug, revision, self.home / "state" / revision
        copy = self.home / "pairs/docs-refs" / self.slug.lower() / revision
        copy.parent.mkdir(parents=True, exist_ok=True)
        self.repo = self.target(copy.relative_to(self.folder))
        self.at_level("propose")
        id = routine.enroll(self.state, self.repo, "docs-refs", EXAMPLE, at(day, "19:00"), (self.slug, self.pin()))
        self.ids[self.state, str(self.repo)] = id

    def at_level(self, level, outputs=None):
        """Merge the valid rules of this level, or the same with other outputs. go pins what is merged."""
        outputs = outputs or {"propose": "{ pr = 1 }", "report": "{ issue = 1 }", "shadow": "{}"}[level]
        self.rules(level=level, more=f"outputs = {outputs}\n")

    def pin(self):
        return hashlib.sha256((self.repo / cleaner.RULES).read_bytes()).hexdigest()

    def go(self, day, *answers, pin=None, die_at=None, cut=None):
        """(state, reason, events) of one slot. A kill ends it held."""
        args = (self.home, self.id(), day, self.slug, pin or self.pin(), answers or ("allowed",), self.revision, die_at, cut)
        log = self.folder / "events"
        log.write_text("")
        if die_at or "killed" in answers or cut and cut[2] == KILL:
            process = self.process(one_slot, *args)
            process.join(30)
            self.assertEqual(process.exitcode, -signal.SIGKILL)
            row = next(row for row in self.status(at(day))["slots"] if row["slot"] == slot(day))
            self.assertEqual((row["state"], row["hold"]), ("interrupted", True))
            end = "held", ""
        else:
            done = one_slot(*args)
            self.assertFalse(self.status(at(day))["held"])
            end = done["state"], done["reason"]
        return *end, log.read_text().split("\n")[:-1]

    def file(self, slug=None, name="docs-refs"):
        return suspension.place(self.home, name, slug or self.slug)

    def cause(self):
        held = suspension.found(self.file())
        return held and held["cause"]

    def forbidden(self, day=25):
        self.assertEqual(self.go(day, "forbidden"), ("blocked", FORBIDDEN, ["detector", "marked", "fixer", "suspended"]))

    def stays(self, day, reason=FORBIDDEN):
        """This slot ends blocked with no detector, and what suspends the pair is as it was."""
        before = self.file().read_bytes()
        self.assertEqual(self.go(day), ("blocked", reason, []))
        self.assertEqual(self.file().read_bytes(), before)

    def goes_on(self, day):
        """This slot at propose reaches the end of its run, and nothing suspends the pair after it."""
        self.assertEqual(self.go(day)[2], ["detector", "marked", "fixer", "allowed", "goes on"])
        self.assertIsNone(self.cause())

    def lifted(self, day, level="report"):
        self.at_level(level)
        self.assertEqual(self.go(day), ("noop", level, ["detector"]))
        self.assertFalse(self.file().exists())

    def release(self, day):
        routine.resolve(self.state, self.id(), slot(day), "failed", "the owner looked")

    def undecided(self, events, *answers, **more):
        """A kill that leaves the mark: held, then suspended whatever a person does, until lower rules."""
        self.assertEqual(self.go(25, *answers, **more), ("held", "", events))
        self.assertEqual(self.cause(), "undecided")
        self.release(25)
        self.stays(28, UNDECIDED)
        self.lifted(29)

    def test_s01_the_record_has_five_facts_and_no_path(self):
        self.forbidden()
        self.assertEqual(json.loads(self.file().read_text()), {
            "cause": "forbidden", "level": "propose", "time": slot(25), "revision": ENGINE, "rules": self.pin()})
        self.assertEqual([file.name for file in self.file().parent.iterdir()], ["docs-refs,team,one.json"])
        self.assertEqual([path.stat().st_mode & 0o777 for path in (self.file(), self.file().parent)], [0o600, 0o700])

    def test_s02_the_same_rules_stay_blocked(self):
        self.forbidden()
        self.stays(28)

    def test_s03_report_lifts_it(self):
        self.forbidden()
        self.lifted(28)

    def test_s04_shadow_lifts_it(self):
        self.forbidden()
        self.lifted(28, "shadow")

    def test_s05_report_that_is_not_pinned_lifts_nothing(self):
        self.forbidden()
        old = self.pin()
        self.at_level("report")
        self.assertEqual(self.go(28, pin=old), ("blocked", routine.UNPINNED, []))
        self.assertEqual(self.cause(), "forbidden")

    def test_s06_report_with_a_pull_request_is_invalid_and_lifts_nothing(self):
        self.forbidden()
        self.at_level("report", "{ issue = 1, pr = 1 }")
        self.assertEqual(self.go(28), ("blocked", "invalid rules file", []))
        self.assertEqual(self.cause(), "forbidden")

    def test_s07_other_rules_at_propose_lift_nothing(self):
        self.forbidden()
        self.at_level("propose", "{ pr = 2 }")
        self.stays(28)

    def test_s08_a_lower_level_that_no_run_saw_lifts_nothing(self):
        self.forbidden()
        self.at_level("report")
        self.at_level("propose")
        self.stays(28)

    def test_s09_propose_goes_on_after_a_run_at_report(self):
        self.forbidden()
        self.lifted(28)
        self.at_level("propose")
        self.goes_on(29)

    def test_s10_resume_a_new_install_a_new_revision_and_another_spelling_lift_nothing(self):
        self.forbidden()
        routine.pause(self.state, self.id())
        routine.resume(self.state, self.id())
        self.stays(28)
        with mock.patch.object(cleaner, "ROOT", self.home / "engine" / ENGINE):
            routine.clock_remove(self.home, self.folder / "units", self.id(), at(28, "19:00"))
        self.assertFalse(self.repo.exists())
        self.install(day=28)
        self.stays(29)
        self.install(NEXT, "Team/ONE", 29)
        self.stays(30)
        self.assertEqual(len(list(self.file().parent.iterdir())), 1)

    def test_s11_another_repository_and_another_cleaner_run(self):
        self.forbidden()
        suspension.mark(self.file("team/one-docs"), FACTS)
        for slug, name in (("team/two", "docs-refs"), ("team/one", "docs-orphans"), ("team-one/docs", "docs-refs")):
            with self.subTest(slug=slug, name=name):
                self.assertEqual(suspension.admit(self.file(slug, name), "propose"), "")
        self.install(slug="team/two")
        self.goes_on(28)

    def test_s12_a_record_that_is_malformed_or_cannot_be_read_blocks(self):
        self.forbidden()
        whole = json.loads(self.file().read_text())
        texts = [b"", b"{", b"[]", b"null", b"\xff", b"[" * 100000, *(json.dumps(record).encode() for record in (
            whole | {"level": "none"}, whole | {"cause": "x"}, whole | {"time": "2026-12-25"}, whole | {"rules": None},
            whole | {"more": 1}, {key: whole[key] for key in whole if key != "level"}))]
        for text in texts:
            self.file().write_bytes(text)
            for level in ("propose", "report", "shadow"):
                with self.subTest(text=text[:40], level=level):
                    self.assertEqual(suspension.admit(self.file(), level), UNREADABLE)
        self.stays(28, UNREADABLE)
        self.file().unlink()
        self.file().symlink_to("nowhere")
        self.assertEqual(suspension.admit(self.file(), "report"), UNREADABLE)
        self.file().unlink()
        self.file().mkdir()
        self.assertEqual(self.go(29), ("blocked", UNREADABLE, []))
        self.file().rmdir()
        self.assertEqual(self.go(30, cut=("open", "before", PermissionError)), ("blocked", UNREADABLE, []))

    def test_s12_a_level_given_twice_blocks(self):
        self.forbidden()
        text = self.file().read_text()
        for day, second in ((28, "merge-delayed"), (29, "propose")):
            with self.subTest(second=second):
                self.file().write_text(text.replace('"level": "propose"', f'"level": "propose", "level": "{second}"'))
                self.stays(day, UNREADABLE)

    def test_s12_a_rules_hash_that_is_no_sha256_blocks_also_at_report(self):
        self.forbidden()
        whole = json.loads(self.file().read_text())
        self.at_level("report")
        for day, rules in ((28, "c" * 40), (29, "c" * 63), (30, "C" * 64)):
            with self.subTest(rules=rules):
                self.file().write_text(json.dumps(whole | {"rules": rules}))
                self.stays(day, UNREADABLE)

    def test_s13_one_missing_file_error_does_not_hide_the_record(self):
        self.forbidden()
        self.assertEqual(self.go(28, cut=("open", "before", FileNotFoundError)), ("blocked", FORBIDDEN, []))

    def test_s14_no_record_by_two_looks_runs(self):
        self.goes_on(25)

    def test_s15_an_error_in_the_save_of_the_mark_leaves_none_and_starts_no_fixer(self):
        cuts = itertools.product(("mkdir", "replace"), ("before", "after"))
        for day, cut in zip((25, 28, 29, 30), cuts):
            with self.subTest(cut=cut):
                self.assertEqual(self.go(day, cut=(*cut, OSError)), ("failed", "OSError", ["detector"]))
                self.assertIsNone(self.cause())
        self.goes_on(31)

    def test_s15_a_flush_that_says_file_exists_is_an_error_too(self):
        self.assertEqual(self.go(25, cut=("fsync", "before", FileExistsError)), ("failed", "FileExistsError", ["detector"]))
        self.assertIsNone(self.cause())

    def test_s16_a_kill_before_the_rename_of_the_mark_leaves_none(self):
        self.assertEqual(self.go(25, cut=("replace", "before", KILL)), ("held", "", ["detector"]))
        self.assertEqual([file.name for file in self.file().parent.iterdir()], ["docs-refs,team,one.json.new"])
        self.release(25)
        self.goes_on(28)

    def test_s17_a_kill_after_the_rename_of_the_mark_suspends(self):
        self.undecided(["detector"], cut=("replace", "after", KILL))

    def test_s17_a_kill_before_the_fixer_starts_suspends(self):
        self.undecided(["detector", "marked"], die_at="marked")

    def test_s17_a_kill_while_the_fixer_runs_suspends(self):
        self.undecided(["detector", "marked", "fixer"], "killed")

    def test_s17_a_kill_after_an_allowed_answer_suspends(self):
        self.undecided(["detector", "marked", "fixer", "allowed"], cut=("unlink", "before", KILL))

    def test_s18_a_kill_before_the_rename_of_the_record_suspends(self):
        self.undecided(["detector", "marked", "fixer"], "forbidden", cut=("replace", "before", KILL, 2))

    def test_s19_a_kill_after_the_rename_of_the_record_suspends(self):
        self.assertEqual(self.go(25, "forbidden", cut=("replace", "after", KILL, 2)),
                         ("held", "", ["detector", "marked", "fixer"]))
        self.assertEqual(self.cause(), "forbidden")
        self.release(25)
        self.stays(28)

    def fails_to_record(self, side, cause):
        self.assertEqual(self.go(25, "forbidden", cut=("replace", side, OSError, 2)),
                         ("blocked", FORBIDDEN, ["detector", "marked", "fixer", "suspended"]))
        self.assertEqual(self.cause(), cause)
        self.stays(28, suspension.REASONS[cause])

    def test_s20_an_error_before_the_rename_of_the_record_leaves_the_mark(self):
        self.fails_to_record("before", "undecided")

    def test_s21_an_error_after_the_rename_of_the_record_leaves_the_record(self):
        self.fails_to_record("after", "forbidden")

    def test_s22_an_error_in_clearing_the_mark_is_tried_again(self):
        for day, side, how in ((25, "before", OSError), (28, "after", OSError), (29, "before", FileNotFoundError)):
            with self.subTest(side=side, how=how):
                self.assertEqual(self.go(day, cut=("unlink", side, how))[2],
                                 ["detector", "marked", "fixer", "allowed", "goes on"])
                self.assertIsNone(self.cause())

    def test_s23_a_fixer_that_fails_leaves_no_mark(self):
        self.assertEqual(self.go(25, "failed"),
                         ("failed", "the fixer failed", ["detector", "marked", "fixer", "failed"]))
        self.assertIsNone(self.cause())

    def test_s24_a_kill_during_the_second_fixer_suspends(self):
        self.undecided(["detector", "marked", "fixer", "abstained", "marked", "fixer"], "abstained", "killed")

    def test_s25_an_error_before_closing_the_record_starts_no_detector(self):
        self.forbidden()
        self.at_level("report")
        self.assertEqual(self.go(28, cut=("unlink", "before", OSError)), ("failed", "OSError", []))
        self.assertEqual(self.cause(), "forbidden")
        self.lifted(29)

    def test_s26_a_kill_before_closing_the_record_leaves_it(self):
        self.forbidden()
        self.at_level("report")
        self.assertEqual(self.go(28, cut=("unlink", "before", KILL)), ("held", "", []))
        self.assertEqual(self.cause(), "forbidden")
        self.release(28)
        self.lifted(29)

    def test_s27_an_error_after_closing_the_record_starts_no_detector(self):
        self.forbidden()
        self.at_level("report")
        self.assertEqual(self.go(28, cut=("unlink", "after", OSError)), ("failed", "OSError", []))
        self.assertIsNone(self.cause())
        self.lifted(29)

    def test_s28_a_kill_after_closing_the_record_leaves_it_closed(self):
        self.forbidden()
        self.at_level("report")
        self.assertEqual(self.go(28, cut=("unlink", "after", KILL)), ("held", "", []))
        self.assertIsNone(self.cause())
        self.release(28)
        self.lifted(29)

    def test_s29_an_engine_that_fails_while_it_judges_leaves_the_mark(self):
        self.assertEqual(self.go(25, "unjudged"), ("failed", "RuntimeError", ["detector", "marked", "fixer"]))
        self.assertEqual(self.cause(), "undecided")
        self.stays(28, UNDECIDED)
        self.lifted(29)

    def test_s30_only_a_strictly_lower_level_lifts(self):
        levels = "shadow", "report", "propose", "merge-delayed", "merge-silent"
        for (old, level), (new, now) in itertools.product(enumerate(levels), repeat=2):
            for save in (suspension.mark, suspension.suspend):
                with self.subTest(level=level, now=now, save=save.__name__):
                    save(self.file(), FACTS | {"level": level})
                    self.assertEqual(suspension.admit(self.file(), now) == "", new < old)
                    self.assertEqual(self.file().exists(), new >= old)

    def test_s31_what_status_gets(self):
        self.assertIsNone(suspension.found(self.file()))
        self.assertFalse(self.file().parent.exists())
        self.forbidden()
        self.assertEqual(suspension.found(self.file()), json.loads(self.file().read_text()) | {
            "lifted_by": ("shadow", "report")})
        self.file().write_text("{")
        self.assertEqual(suspension.found(self.file()), {"cause": "unreadable", "lifted_by": ()})

    def test_s32_an_error_or_a_kill_at_each_call_of_the_module(self):
        import test_sweep as sweeping  # skips this test before Python 3.12
        file, folder = self.file(), self.folder
        both, reasons = {"undecided", "forbidden"}, {("returned", text) for text in (FORBIDDEN, UNREADABLE)}
        # what is there (None: no folder, "": an empty one), the call, how an error ends it and may leave, what a kill may
        table = {
            "the first mark": (None, lambda: suspension.mark(file, FACTS), {"raised"}, {None}, {None, "undecided"}),
            "a later mark": ("", lambda: suspension.mark(file, FACTS), {"raised"}, {None}, {None, "undecided"}),
            "the record": ("undecided", lambda: suspension.suspend(file, FACTS), {("returned", None)}, both, both),
            "clearing": ("undecided", lambda: suspension.clear(file), {("returned", None)}, {None}, {None, "undecided"}),
            "refusing": ("forbidden", lambda: suspension.admit(file, "propose"), {"raised"} | reasons, {"forbidden"},
                         {"forbidden"}),
            "closing": ("forbidden", lambda: suspension.admit(file, "report"), {"raised", ("returned", UNREADABLE)},
                        {"forbidden"}, {None, "forbidden"}),
            "nothing there": (None, lambda: suspension.admit(file, "propose"),
                              {"raised", ("returned", ""), ("returned", UNREADABLE)}, {None}, {None})}
        for name, (before, call, ends, left, killed) in table.items():
            class Stretch(sweeping.Stage):
                modules, out = (suspension,), folder / "out"

                def reset(self):
                    shutil.rmtree(file.parent, ignore_errors=True)
                    if before is not None:
                        file.parent.mkdir()
                    if before:
                        file.write_text(json.dumps({"cause": before} | FACTS))

                def act(self):
                    return call()

                def facts(self, end):
                    held = suspension.found(file)
                    return end, held and held["cause"], file.parent.exists()
            marks = name.endswith("mark")
            hows = sweeping.HOWS + (FileExistsError,) * marks
            # One worker, because all trials share this file.
            with self.subTest(stretch=name), mock.patch.object(sweeping.os, "cpu_count", lambda: 1):
                calls, _, trials = sweeping.sweep(Stretch, hows)
                for number, how, (end, cause, folder_there) in trials:
                    called = calls[number][0][1]
                    with self.subTest(call=calls[number][0], how=how):
                        if name == "nothing there":
                            self.assertFalse(folder_there)
                        if how == KILL:
                            self.assertIn(cause, killed)
                        elif name == "a later mark" and (called, how) == ("mkdir", FileExistsError):
                            self.assertEqual((end, cause), (("returned", None), "undecided"))  # the folder is there: no error
                        elif name == "closing" and end == ("returned", ""):
                            self.assertEqual((how, cause), (FileNotFoundError, None))
                        else:
                            self.assertTrue(end[0] in ends or end in ends, end)
                            self.assertIn(cause, left)
                            if end[0] == "raised" and not marks:
                                self.assertIn(called, ("found", "unlink"))

    def test_s33_lower_rules_that_let_nothing_run_lift_nothing(self):
        self.forbidden()
        self.at_level("report", "{ issue = 0 }")
        self.assertEqual(self.go(28), ("blocked", "report without an issue budget", []))
        self.rules(enabled="false")
        self.assertEqual(self.go(29), ("blocked", "disabled in the rules", []))
        self.assertEqual(self.cause(), "forbidden")

    def test_s34_half_a_save_suspends_nothing_and_the_next_mark_writes_over_it(self):
        self.file().parent.mkdir()
        half = self.file().with_name(f"{self.file().name}.new")
        half.write_text(json.dumps({"cause": "forbidden"} | FACTS))
        self.assertIsNone(self.cause())
        self.goes_on(25)
        self.assertFalse(half.exists())


if __name__ == "__main__":
    unittest.main()
