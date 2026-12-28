import contextlib
import fcntl
import io
import itertools
import multiprocessing
import os
import pathlib
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cleaner  # noqa: E402
import routine  # noqa: E402

EXAMPLE = "0 18 * * 1-5"  # schema/example.cleaners.toml
RULES = '[privacy]\nproviders = ["claude"]\n[cleaners.docs-refs]\nenabled = {enabled}\nlevel = "{level}"\n{more}'


def at(day, clock="18:00"):
    """A fixed clock in December 2026. The 25th is a Friday, the 28th a Monday."""
    hour, minute = map(int, clock.split(":"))
    return lambda: datetime(2026, 12, day, hour, minute, 30, tzinfo=timezone.utc)


def slot(day, clock="18:00"):
    return f"2026-12-{day:02}T{clock}:00+00:00"


def contend(state, repo, log, barrier):
    """A second process: it starts with the others and appends one line per execution."""
    def callback(pair, when):
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"{pair[1]} {when}\n")
        return "noop"
    barrier.wait(30)
    routine.run_due(state, repo, "docs-refs", at(28), callback)


def die(state, repo):
    routine.run_due(state, repo, "docs-refs", at(28), lambda pair, when: os.kill(os.getpid(), signal.SIGKILL))


def die_writing(state, _):
    """Die in a transaction too big for the cache, so part of it is in the database and its undo is in the journal."""
    with routine._write(state) as db:
        db.execute("PRAGMA cache_size = 1")
        db.execute("UPDATE pairs SET paused = 1")
        db.executemany("INSERT INTO slots (pair, slot, state) VALUES (1, ?, 'noop')", [(n,) for n in range(2000)])
        os.kill(os.getpid(), signal.SIGKILL)


def die_reading(state, temp):
    """Die in a status, right after it recovered its copy, with the system's temporary folder in a target."""
    recover = routine._rolled_back

    def recover_and_die(*args):
        recover(*args)
        os.kill(os.getpid(), signal.SIGKILL)

    os.environ["TMPDIR"] = str(temp)
    with mock.patch.object(routine, "_rolled_back", recover_and_die):
        routine.status(state, at(28))


def die_in_transaction(state, repo, number, committed):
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
        routine.run_due(state, repo, "docs-refs", at(28), lambda pair, when: "noop")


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


def settle(state, repo, day, answer):
    """One slot in its own process, so the next one knows only what is on disk."""
    routine.run_due(state, repo, "docs-refs", at(day), lambda pair, when: answer)


def contend_enrolling(state, repo, barrier):
    barrier.wait(30)
    routine.enroll(state, repo, "docs-refs", EXAMPLE, at(28))


def contend_resolving(state, repo, barrier, out):
    barrier.wait(30)
    try:
        routine.resolve(state, repo, "docs-refs", slot(28), "failed", "the destination has no report")
        out.put("resolved")
    except routine.Refused as error:
        out.put(str(error))


def occupy(state, entered, leave):
    with open(state / "routine.lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entered.set()
        leave.wait(30)


def die_enrolling(state, repo):
    def clock():
        os.kill(os.getpid(), signal.SIGKILL)
    routine.enroll(state, repo, "docs-refs", EXAMPLE, clock)


def linger(state, repo, entered, leave):
    def callback(pair, when):
        entered.set()
        leave.wait(30)
        return "noop"
    routine.run_due(state, repo, "docs-refs", at(28), callback)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.state = self.folder / "state"
        self.calls = []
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
        routine.enroll(self.state, repo or self.repo, "docs-refs", schedule, clock)

    def spy(self, pair, when):
        self.calls.append((pair, when))
        return self.answer

    def run_due(self, clock, repo=None):
        return routine.run_due(self.state, repo or self.repo, "docs-refs", clock, self.spy)

    def status(self, clock, repo=None):
        return next(p for p in routine.status(self.state, clock) if p["repo"] == str(repo or self.repo))

    def states(self, clock, repo=None):
        return {row["slot"]: row["state"] for row in self.status(clock, repo)["slots"]}

    def resolve(self, when, disposition):
        routine.resolve(self.state, self.repo, "docs-refs", when, disposition, "the owner looked at the destination")

    def process(self, target, *args):
        process = self.spawn.Process(target=target, args=args)
        process.start()
        self.addCleanup(process.join, 5)
        self.addCleanup(process.kill)
        return process

    spawn = multiprocessing.get_context("spawn")

    def crash(self, target=die):
        process = self.process(target, self.state, self.repo)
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
        processes = [self.process(contend, self.state, repo, log, barrier)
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
        process = self.process(linger, self.state, self.repo, entered, leave)
        self.assertTrue(entered.wait(30))
        self.assertEqual(self.states(at(28))[slot(28)], "running")
        self.assertIsNone(self.run_due(at(28)))
        with self.assertRaisesRegex(routine.Refused, "still running"):
            self.resolve(slot(28), "failed")
        self.assertEqual(self.run_due(at(28), two)["state"], "noop")
        leave.set()
        process.join(30)
        self.assertEqual(self.states(at(28))[slot(28)], "noop")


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
        self.assertIn("routine.db-journal", before)
        self.assertNotEqual(before["routine.db"], clean)
        self.assertEqual(routine.status(self.state, at(28)), expected)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_due(at(28))["state"], "noop")  # the next writer recovers the original
        self.assertEqual(self.states(at(28)), {slot(25): "noop", slot(28): "noop"})

    def test_a03_a_killed_first_enrollment_reads_as_no_state(self):
        self.crash(die_enrolling)
        with self.assertRaisesRegex(routine.Refused, "no routine state"):
            routine.status(self.state, at(28))
        for file in self.state.glob("routine.db*"):  # it can also die earlier, with only the lock file made
            file.unlink()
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
            routine.run_due(self.state, self.repo, "docs-refs", at(29), callback)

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

        thread = threading.Thread(target=routine.run_due, args=(self.state, self.repo, "docs-refs", at(28), callback))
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
                    owners.append(self.process(linger, self.state, repo, event, leave))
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
                owner = self.process(linger, self.state, self.repo, entered, leave)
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
            owners[str(repo)] = self.process(linger, self.state, repo, entered, leave)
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
        for process in [self.process(contend, self.state, self.repo, log, barrier) for _ in range(2)]:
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

                reader = sqlite3.connect(self.state / "routine.db", isolation_level=None, check_same_thread=False)
                self.addCleanup(reader.close)
                reader.execute("BEGIN")
                reader.execute("SELECT * FROM slots").fetchall()  # the start cannot reach the disk until this ends

                def release():
                    recorded.wait(30)
                    change()
                    reader.execute("ROLLBACK")

                thread = threading.Thread(target=release)
                thread.start()
                with mock.patch.object(routine, "_record", record_start):
                    result = self.run_due(lambda: now[0])
                thread.join(30)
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
                routine.pause(self.state, self.repo, "docs-refs")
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
        routine.pause(self.state, self.repo, "docs-refs")
        self.assertEqual(self.run_due(at(25))["reason"], "paused")
        self.assertEqual(self.run_due(at(25), two)["state"], "noop")
        self.assertTrue(self.status(at(25))["paused"])
        routine.resume(self.state, self.repo, "docs-refs")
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
                    routine.run_due(self.state, self.repo, "docs-refs", at(28), bad)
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
        self.assertIsNone(self.run_due(at(28), two))
        self.assertEqual(self.calls, [])
        self.assertEqual([p["repo"] for p in routine.status(self.state, at(28))], [str(self.repo)])
        with self.assertRaisesRegex(routine.Refused, "not enrolled"):
            routine.resume(self.state, two, "docs-refs")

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
        source = {name: (self.state / name).read_bytes() for name in ("routine.db", "routine.db-journal")}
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


class Reservation(Base):
    """P1: a path that comes to lead to another pair after the reservation."""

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
            pair = db.execute("SELECT * FROM pairs WHERE repo = ?", (str(repo),)).fetchall()
            return pair, db.execute("SELECT * FROM slots WHERE pair = ? ORDER BY slot", (pair[0][0],)).fetchall()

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

    def test_p1_a_link_to_a_held_pair_starts_nothing(self):
        held = self.rows(self.two)
        self.refused(self.reserve_then(self.link), held)
        self.unlink()
        self.assertIsNone(self.run_due(at(28)))
        self.assertEqual(self.run_due(at(29))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
        self.assertEqual(self.run_due(at(29), self.two)["reason"], "an earlier slot is unresolved")

    def test_p1_a_lookup_that_answers_a_held_pair_starts_nothing(self):
        held, pair = self.rows(self.two), routine._pair
        patch = mock.patch.object(routine, "_pair", lambda db, repo, name: pair(db, self.two, name))
        self.addCleanup(patch.stop)
        result = self.reserve_then(patch.start)
        patch.stop()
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

    def test_p1_a_redirected_path_changes_neither_pair(self):
        self.crash()
        self.link()
        first, held = self.rows(self.repo), self.rows(self.two)
        for change in (lambda: self.resolve(slot(25), "failed"), lambda: self.resolve(slot(28), "failed"),
                       lambda: routine.pause(self.state, self.repo, "docs-refs"),
                       lambda: routine.resume(self.state, self.repo, "docs-refs"),
                       lambda: self.enroll(clock=at(28)), lambda: self.run_due(at(29))):
            with self.assertRaisesRegex(routine.Refused, self.MOVED):
                change()
        self.assertEqual((self.rows(self.repo), self.rows(self.two)), (first, held))
        self.assertEqual(self.calls, [])
        self.unlink()
        self.resolve(slot(28), "failed")
        self.assertEqual(self.rows(self.two), held)
        self.assertEqual(self.run_due(at(29))["state"], "noop")

    def test_p1_an_ordinary_link_to_a_pair_is_that_pair(self):
        alias = self.folder / "alias"
        alias.symlink_to(self.repo)
        self.assertEqual(self.run_due(at(28), alias)["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])
        self.assertIsNone(self.run_due(at(28)))

    def redirected(self, path, change, back):
        """Every operation through a path that led to the first pair and, after change(), leads to the held one."""
        self.crash()
        for step in (routine.pause, routine.resume):  # while it leads to the first pair it is that pair
            step(self.state, path, "docs-refs")
        change()
        first, held = self.rows(self.repo), self.rows(self.two)
        for name, operation in (
                ("resolve the held slot", lambda: routine.resolve(self.state, path, "docs-refs", slot(25), "failed", "none")),
                ("resolve", lambda: routine.resolve(self.state, path, "docs-refs", slot(28), "failed", "none")),
                ("pause", lambda: routine.pause(self.state, path, "docs-refs")),
                ("resume", lambda: routine.resume(self.state, path, "docs-refs")),
                ("enroll", lambda: self.enroll(path, clock=at(28))), ("run", lambda: self.run_due(at(29), path))):
            with self.subTest(name):
                with self.assertRaisesRegex(routine.Refused, self.MOVED):
                    operation()
                self.assertEqual((self.rows(self.repo), self.rows(self.two), self.calls), (first, held, []))
        self.assertEqual(self.run_due(at(29), self.two)["reason"], "an earlier slot is unresolved")
        held = self.rows(self.two)
        back()
        routine.resolve(self.state, path, "docs-refs", slot(28), "failed", "none")
        self.assertEqual(self.run_due(at(29), path)["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
        self.assertEqual(self.rows(self.two), held)

    def alias(self, name, to):
        """A link at this name, or the same link pointed somewhere else."""
        (self.folder / name).unlink(missing_ok=True)
        (self.folder / name).symlink_to(to)
        return self.folder / name

    def test_p1_a_link_to_a_redirected_path_changes_neither_pair(self):
        self.redirected(self.alias("alias", self.repo), self.link, self.unlink)

    def test_p1_a_redirected_path_below_a_linked_folder_changes_neither_pair(self):
        self.redirected(self.alias("home", self.folder) / "one", self.link, self.unlink)

    def test_p1_the_link_used_to_enroll_changes_neither_pair_once_redirected(self):
        self.enroll(self.alias("alias", self.repo))
        self.redirected(self.folder / "alias", lambda: self.alias("alias", self.two), lambda: self.alias("alias", self.repo))

    def test_p1_the_linked_folder_used_to_enroll_changes_neither_pair_once_redirected(self):
        other = self.folder / "other"
        other.mkdir()
        (other / "one").symlink_to(self.two)
        path = self.alias("home", self.folder) / "one"
        self.enroll(path)
        self.redirected(path, lambda: self.alias("home", other), lambda: self.alias("home", self.folder))

    def test_p1_a_link_first_used_to_run_changes_neither_pair_once_redirected(self):
        alias = self.alias("alias", self.repo)
        self.assertEqual(self.run_due(at(25), alias)["state"], "noop")
        self.alias("alias", self.two)
        held = self.rows(self.two)
        with self.assertRaisesRegex(routine.Refused, self.MOVED):
            routine.resolve(self.state, alias, "docs-refs", slot(25), "failed", "none")
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_link_that_first_enrolled_a_target_changes_no_other_once_redirected(self):
        alias = self.alias("alias", self.target("three"))
        self.enroll(alias)
        self.alias("alias", self.two)
        held = self.rows(self.two)
        with self.assertRaisesRegex(routine.Refused, self.MOVED):
            routine.resolve(self.state, alias, "docs-refs", slot(25), "failed", "none")
        self.assertEqual(self.rows(self.two), held)

    def test_p1_a_redirected_path_does_not_reach_another_cleaner_of_the_other_target(self):
        self.database(f"INSERT INTO pairs (repo, cleaner, schedule, enrolled) SELECT repo, 'other', schedule, enrolled"
                      f" FROM pairs WHERE repo = '{self.two}'")
        self.link()
        with self.assertRaisesRegex(routine.Refused, self.MOVED):
            routine.pause(self.state, self.repo, "other")
        routine.pause(self.state, self.two, "other")

    def test_p1_a_new_target_at_the_path_of_an_old_link_can_be_enrolled(self):
        self.enroll(self.alias("alias", self.repo))
        (self.folder / "alias").unlink()
        new = self.target("alias")
        self.assertIsNone(self.run_due(at(28), new))
        self.enroll(new)
        self.assertEqual(self.run_due(at(28), new)["state"], "noop")
        self.assertEqual(self.calls, [((str(new), "docs-refs"), slot(28))])

    def test_p1_a_path_redirected_while_it_is_enrolled_changes_no_pair(self):
        three, later = self.target("three"), "0 19 * * 1-5"
        self.enroll(three)
        alias = self.alias("alias", self.repo)
        self.rules(schedule=later)
        for name, path, change, back in (
                ("held", alias, lambda: self.alias("alias", self.two), lambda: self.alias("alias", self.repo)),
                ("due", alias, lambda: self.alias("alias", three), lambda: self.alias("alias", self.repo)),
                ("not enrolled", alias, lambda: self.alias("alias", self.folder), lambda: self.alias("alias", self.repo)),
                ("the target itself", self.repo, self.link, self.unlink)):
            with self.subTest(name):
                def clock():
                    change()
                    return at(28)()

                before = [self.rows(repo) for repo in (self.repo, self.two, three)]
                try:
                    with self.assertRaisesRegex(routine.Refused, self.MOVED):
                        self.enroll(path, later, clock)
                finally:
                    back()
                self.assertEqual([self.rows(repo) for repo in (self.repo, self.two, three)], before)
        self.assertEqual(self.run_due(at(28), three)["state"], "noop")
        self.enroll(alias, later, at(28))  # the control: the same change through a link that stays
        self.assertEqual(self.states(at(28)), {slot(25): "missed", slot(28): "missed"})
        self.assertEqual(self.status(at(28))["schedule"], later)

    def test_p1_a_change_during_the_last_clock_read_stops_the_start(self):
        for day, change, back, reason in ((28, self.link, self.unlink, self.MOVED),
                                          (29, lambda: self.rules(enabled="false"), self.rules, "disabled in the rules"),
                                          (30, lambda: None, lambda: None, "")):
            with self.subTest(reason):
                held, events, still_there = self.rows(self.two), [], routine._still_there

                def clock():
                    events.append("clock")
                    if events.count("clock") == 2:
                        change()
                    return at(day)()

                def check(*args):
                    events.append("check")
                    return still_there(*args)

                with mock.patch.object(routine, "_still_there", check):
                    result = self.run_due(clock)
                back()
                self.assertEqual(result, {"slot": slot(day), "state": "blocked" if reason else "noop", "reason": reason})
                self.assertEqual(self.calls, [] if reason else [((str(self.repo), "docs-refs"), slot(day))])
                self.assertEqual(events, ["clock", "clock", "check"])  # the caller's code runs before the checks, not after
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

    def test_p1_links_in_a_loop_end_only_that_slot(self):
        def loop():
            self.repo.rename(self.folder / "moved")
            self.repo.symlink_to(self.repo)

        held = self.rows(self.two)
        self.refused(self.reserve_then(loop), held)
        for operation in (lambda: self.run_due(at(29)), lambda: self.enroll(clock=at(29)),
                          lambda: routine.pause(self.state, self.repo, "docs-refs")):
            with self.assertRaisesRegex(routine.Refused, "loop"):
                operation()
        self.unlink()
        self.assertEqual(self.run_due(at(29))["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])

    def fresh(self):
        """Both pairs enrolled by their own path in a new state, each held on its own, and nothing known of any other path."""
        self.state = self.folder / f"state-{len(list(self.folder.glob('state*')))}"
        for repo in (self.repo, self.two):
            self.enroll(repo)
            routine.run_due(self.state, repo, "docs-refs", at(25), lambda pair, when: "uncertain")
        self.calls.clear()

    def spellings(self):
        """Paths of every form that lead to the first target."""
        for repo in (self.repo, self.two):
            (repo / "docs").mkdir(exist_ok=True)
        (self.repo / "out").mkdir(exist_ok=True)
        self.alias("two/out", self.folder / "two" / "docs")  # a folder in one target, a link in the other
        for name in (b"plain", b"plain\xff"):
            (self.folder / os.fsdecode(name)).mkdir(exist_ok=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        alias, home = self.alias("alias", self.repo), self.alias("home", self.folder)
        return {"canonical": self.repo, "text": f"{self.repo}//./", "parent": self.repo / "docs" / "..",
                "parent of a gone folder": self.repo / "gone" / "..", "parent of a link elsewhere": self.repo / "out" / "..",
                "through a sibling": self.folder / "plain" / ".." / "one", "relative": "one", "relative parent": "one/docs/..",
                "alias": alias, "alias and parent": alias / "docs" / "..", "chain": self.alias("chain", alias),
                "relative link": self.alias("near", "one/docs/.."), "linked parent": home / "one",
                "linked parent and parent": home / "one" / "docs" / "..", "way round": home / "one" / "docs" / "../../one",
                "name that is not text": self.folder / os.fsdecode(b"plain\xff") / ".." / "one",
                "alias to a parent step": self.alias("steps", self.repo / "docs" / "..")}

    def operations(self, path, day=29):
        return (("resolve the other's slot", lambda: routine.resolve(self.state, path, "docs-refs", slot(25), "failed", "none")),
                ("pause", lambda: routine.pause(self.state, path, "docs-refs")),
                ("resume", lambda: routine.resume(self.state, path, "docs-refs")),
                ("enroll", lambda: self.enroll(path, clock=at(day))), ("run", lambda: self.run_due(at(day), path)))

    def changes_nothing(self, path):
        before = self.rows(self.repo), self.rows(self.two)
        for name, operation in self.operations(path):
            with self.subTest(name):
                with self.assertRaisesRegex(routine.Refused, self.MOVED):
                    operation()
                self.assertEqual((self.rows(self.repo), self.rows(self.two), self.calls), (*before, []))

    def works(self, path):
        """The control: every operation through this path is one on the first pair alone."""
        held = self.rows(self.two)
        for _, operation in self.operations(path):
            operation()
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
        self.assertIsNone(self.run_due(at(29)))
        self.assertEqual(self.rows(self.two), held)

    def test_p1_no_spelling_through_a_redirected_target_changes_a_pair(self):
        for name, path in self.spellings().items():
            for seen in (False, True):
                with self.subTest(name, seen=seen):
                    self.fresh()
                    if seen:
                        routine.pause(self.state, path, "docs-refs")
                    self.link()
                    try:
                        self.changes_nothing(path)
                    finally:
                        self.unlink()
                    self.works(path)

    def test_p1_a_spelling_whose_steps_changed_changes_no_pair(self):
        other = self.folder / "other"
        (other / "deep").mkdir(parents=True)
        (other / "one").symlink_to(self.two)
        (other / "three").symlink_to(self.two)
        (other / "two").symlink_to(self.repo)
        self.spellings()
        alias, home, plain = self.folder / "alias", self.folder / "home", self.folder / "plain"

        def swap():
            plain.rename(self.folder / "plain-before")
            plain.symlink_to(other / "deep")

        def swap_back():
            plain.unlink()
            (self.folder / "plain-before").rename(plain)

        def fold():
            self.folder.joinpath("jump").unlink()
            self.folder.joinpath("jump").mkdir()

        def fold_back():
            self.folder.joinpath("jump").rmdir()
            self.alias("jump", other / "deep")

        jump = self.alias("jump", other / "deep")
        to_two, to_one = (lambda: self.alias("alias", self.two)), (lambda: self.alias("alias", self.repo))
        away, home_again = (lambda: self.alias("home", other)), (lambda: self.alias("home", self.folder))
        self.alias("chain", alias)
        for name, used, path, change, back in (
                ("a folder that became a link", plain / ".." / "one", plain / ".." / "one", swap, swap_back),
                ("a link that became a folder", jump / ".." / "two", jump / ".." / "two", fold, fold_back),
                ("a known link, another spelling", alias, alias / "docs" / "..", to_two, to_one),
                ("a known link, by a new one", alias, self.folder / "chain", to_two, to_one),
                ("a known folder link, another spelling", home / "one", home / "deep" / ".." / "one", away, home_again)):
            with self.subTest(name):
                self.fresh()
                routine.pause(self.state, used, "docs-refs")
                change()
                try:
                    self.changes_nothing(path)
                finally:
                    back()
                self.works(used)

    def test_p1_a_known_folder_link_does_not_lead_from_one_target_to_another(self):
        three, other, home = self.target("three"), self.folder / "other", self.alias("home", self.folder)
        other.mkdir()
        (other / "three").symlink_to(self.two)
        self.enroll(three)
        routine.pause(self.state, home / "one", "docs-refs")
        self.alias("home", other)
        self.changes_nothing(home / "three")  # it led to the third target, though nobody used it for that
        self.enroll(self.target("other/new"))
        self.assertEqual(self.run_due(at(28), home / "new")["state"], "noop")  # the control: it led to no target
        self.assertEqual([pair[0] for pair, _ in self.calls], [str(other / "new")])

    def test_p1_the_given_path_must_agree_after_every_clock_and_write(self):
        paths, other = self.spellings(), self.folder / "other"
        (other / "deep").mkdir(parents=True)
        (other / "one").symlink_to(self.two)
        gone = self.folder / "cwd"

        def swap():
            (self.folder / "plain").rename(self.folder / "plain-before")
            (self.folder / "plain").symlink_to(other / "deep")

        def swap_back():
            (self.folder / "plain").unlink()
            (self.folder / "plain-before").rename(self.folder / "plain")

        def lose_the_folder():
            gone.mkdir()
            os.chdir(gone)
            gone.rmdir()

        to_two, to_one = (lambda: self.alias("alias", self.two)), (lambda: self.alias("alias", self.repo))
        away, home = (lambda: self.alias("home", other)), (lambda: self.alias("home", self.folder))
        leave, enter = (lambda: os.chdir(other)), (lambda: os.chdir(self.folder))
        cases = [("canonical", self.link, self.unlink), ("alias", self.link, self.unlink), ("parent", self.link, self.unlink),
                 ("alias", to_two, to_one), ("alias", lambda: self.alias("alias", self.folder), to_one),
                 ("alias", lambda: self.alias("alias", "alias"), to_one), ("alias", (self.folder / "alias").unlink, to_one),
                 ("alias and parent", to_two, to_one), ("chain", to_two, to_one), ("linked parent", away, home),
                 ("linked parent and parent", away, home), ("through a sibling", swap, swap_back),
                 ("relative", leave, enter), ("relative parent", leave, enter), ("relative", lose_the_folder, enter)]
        for number, (name, change, back) in enumerate(cases):
            for moment in ("first clock", "reserved", "last clock"):
                with self.subTest(name, case=number, moment=moment):
                    self.fresh()
                    self.resolve(slot(25), "failed")
                    held, write, happened = self.rows(self.two), routine._write, []

                    def happen(what):
                        happened.append(what)
                        if happened.count(what) == {"first clock": 1, "reserved": 2, "last clock": 2}[moment] and \
                                what == ("write" if moment == "reserved" else "clock"):
                            change()

                    def clock():
                        happen("clock")
                        return at(28)()

                    def writing(*args, **more):
                        happen("write")
                        return write(*args, **more)

                    try:
                        with mock.patch.object(routine, "_write", writing):
                            result = self.run_due(clock, paths[name])
                    finally:
                        back()
                    self.refused(result, held)
                    self.assertEqual(self.status(at(28))["last_observed"]["transmission"], "not_sent")
                    self.assertIsNone(self.run_due(at(28), paths[name]))
                    self.assertEqual(self.run_due(at(29), paths[name])["state"], "noop")
                    self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(29))])
                    self.assertEqual(self.rows(self.two), held)

    def test_p1_another_folder_moved_to_the_path_during_the_first_clock_starts_nothing(self):
        def clock():
            if not (self.folder / "moved").exists():
                self.repo.rename(self.folder / "moved")
                self.two.rename(self.repo)
            return at(28)()

        held = self.rows(self.two)
        self.refused(self.run_due(clock), held)

    def test_p1_an_absolute_path_does_not_need_the_working_folder(self):
        paths, gone = self.spellings(), self.folder / "cwd"

        def lose_the_folder():
            gone.mkdir()
            os.chdir(gone)
            gone.rmdir()

        for name in ("canonical", "parent", "alias", "linked parent"):
            for moment in (0, 1, 2):  # before the call, or during one of its clock reads
                with self.subTest(name, moment=moment):
                    self.fresh()
                    self.resolve(slot(25), "failed")
                    reads = []

                    def clock():
                        reads.append(1)
                        if len(reads) == moment:
                            lose_the_folder()
                        return at(28)()

                    try:
                        if not moment:
                            lose_the_folder()
                        self.assertEqual(self.run_due(clock, paths[name])["state"], "noop")
                        for _, operation in self.operations(paths[name])[1:]:
                            operation()
                    finally:
                        os.chdir(self.folder)
                    self.assertEqual([when for _, when in self.calls], [slot(28), slot(29)])

    def test_p1_a_folder_where_a_link_was_goes_by_its_own_name(self):
        self.enroll(self.alias("alias", self.repo))
        (self.folder / "alias").unlink()
        new = self.target("alias")
        (new / "docs").mkdir()
        self.enroll(new / "docs" / "..")
        self.assertEqual(self.run_due(at(28), new / "docs" / "..")["state"], "noop")
        self.assertEqual(self.calls, [((str(new), "docs-refs"), slot(28))])
        self.calls.clear()
        new.rename(self.folder / "new")
        kept = self.rows(new)
        for back_to in (self.repo, self.two):
            self.changes_nothing(self.alias("alias", back_to))
            self.changes_nothing(self.folder / "alias" / "docs" / "..")
        self.assertEqual(self.rows(new), kept)

    def test_p1_a_given_path_that_changed_but_still_leads_to_the_target_runs(self):
        paths = self.spellings()

        def clock():
            self.alias("alias", self.folder / "near")
            return at(28)()

        self.assertEqual(self.run_due(clock, paths["alias and parent"])["state"], "noop")
        self.assertEqual(self.calls, [((str(self.repo), "docs-refs"), slot(28))])

    def test_p1_links_that_once_led_to_each_other_do_not_hang_a_lookup(self):
        first, others = self.alias("first", self.repo), [self.folder / f"other-{number}" for number in range(3)]
        for other in others:
            self.alias(other.name, self.repo)
            self.alias("first", other)
            routine.pause(self.state, first, "docs-refs")
        self.alias("first", self.repo)
        for other in others:
            self.alias(other.name, first)
            routine.resume(self.state, other, "docs-refs")
        self.assertEqual(self.run_due(at(28), first)["state"], "noop")

    def test_p1_a_path_with_more_earlier_meanings_than_can_be_followed_is_refused(self):
        first, second = self.alias("first", self.repo), self.alias("second", self.repo)
        for name in "xy":
            (self.repo / name).mkdir()
            self.alias("first", f"second/{name}")
            routine.pause(self.state, first / "..", "docs-refs")
        self.alias("first", self.repo)
        self.alias("second", first)
        routine.resume(self.state, second, "docs-refs")  # now each leads through the other, once more at every turn
        held = self.rows(self.two)
        with self.assertRaisesRegex(routine.Refused, "changed too often"):
            self.run_due(at(28), first)
        self.assertEqual((self.calls, self.rows(self.two)), ([], held))
        self.assertEqual(self.run_due(at(28))["state"], "noop")  # the target's own path has one meaning

    def test_p1_a_path_may_have_as_many_links_as_the_system_follows(self):
        last = self.repo
        for number in range(41):
            last = self.alias(f"link-{number}", last)
        self.assertEqual(self.run_due(at(28), self.folder / "link-39")["state"], "noop")
        self.assertTrue(os.path.exists(self.folder / "link-39"))
        self.assertFalse(os.path.exists(last))
        with self.assertRaisesRegex(routine.Refused, "loop or are too many"):
            self.run_due(at(29), last)

    def test_p1_starts_by_many_spellings_at_once_execute_once(self):
        paths = [path for path in self.spellings().values() if os.path.isabs(path)][::3]
        held, log, barrier = self.rows(self.two), self.folder / "log", self.spawn.Barrier(len(paths))
        for process in [self.process(contend, self.state, path, log, barrier) for path in paths]:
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
        processes = [self.process(contend, self.state, self.repo, log, barrier) for _ in range(3)]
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
                process = self.process(settle, self.state, self.repo, 25, answer)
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
                    routine.run_due(self.state, self.repo, "docs-refs", at(28), lambda pair, when: bad)
                self.assertEqual(self.states(at(28))[slot(28)], "interrupted")
                self.assertEqual(self.run_due(at(29))["reason"], "an earlier slot is unresolved")
                self.database("DELETE FROM slots")

    def test_a05_a_resolution_needs_evidence_and_happens_once(self):
        self.enroll()
        self.crash()
        for nothing in ("", "  ", None):
            with self.assertRaisesRegex(routine.Refused, "evidence"):
                routine.resolve(self.state, self.repo, "docs-refs", slot(28), "failed", nothing)
        self.assertTrue(self.status(at(28))["held"])
        with self.assertRaisesRegex(routine.Refused, "holds nothing"):
            self.resolve(slot(25), "failed")
        barrier, out = self.spawn.Barrier(3), self.spawn.Queue()
        for _ in range(3):
            self.process(contend_resolving, self.state, self.repo, barrier, out)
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
            routine.run_due(self.state, self.repo, "docs-refs", at(28), callback)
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
    def test_p2_a_pending_journal_reads_as_interrupted_and_held_at_any_mode(self):
        self.enroll()
        self.run_due(at(25))
        for journal in (False, True):  # without one, the intact database is the control
            if journal:
                self.crash()
                expected = routine.status(self.state, at(28))
                self.assertEqual((expected[0]["last_observed"]["state"], expected[0]["held"]), ("interrupted", True))
                self.crash(die_writing)
            else:
                expected = routine.status(self.state, at(28))
            self.assertEqual("routine.db-journal" in self.files(), journal)
            for mode in (0o700, 0o500):
                with self.subTest(journal=journal, mode=oct(mode)):
                    self.assertEqual(self.observe(mode), (expected, []))

    @unittest.skipIf(os.geteuid() == 0, "root ignores the mode")
    def test_p2_a_writer_killed_at_each_boundary_leaves_one_readable_state(self):
        self.enroll()
        start = self.folder / "start"
        self.state.rename(start)
        held = None
        for number, committed, state in ((1, False, "due"), (1, True, "interrupted"), (2, False, "interrupted"),
                                         (2, True, "interrupted"), (3, False, "interrupted"), (3, True, "noop")):
            with self.subTest(transaction=number, committed=committed):
                shutil.rmtree(self.state, ignore_errors=True)
                shutil.copytree(start, self.state)
                process = self.process(die_in_transaction, self.state, self.repo, number, committed)
                process.join(30)
                self.assertEqual(process.exitcode, -signal.SIGKILL)
                # the second transaction only reads when it allows the dispatch
                self.assertEqual("routine.db-journal" in self.files(), not committed and number != 2)
                answer, writes = self.observe(0o500)
                self.assertEqual(writes, [])
                self.assertEqual((answer[0]["last_expected"]["state"], answer[0]["held"]), (state, state == "interrupted"))
                self.assertEqual(self.observe(0o700), (answer, []))
                if state == "interrupted":
                    held = held or answer
                    self.assertEqual(answer, held)
                self.run_due(at(28))  # the next writer recovers the same state from the disk
                self.assertEqual(self.states(at(28))[slot(28)], "noop" if state == "due" else state)

    def test_p2_any_part_of_a_killed_write_is_undone_as_sqlite_undoes_it(self):
        self.enroll()
        self.crash()
        expected, clean = routine.status(self.state, at(28)), (self.state / "routine.db").read_bytes()
        self.crash(die_writing)
        file, pending = self.state / "routine.db", self.state / "routine.db-journal"
        torn, journal = file.read_bytes(), pending.read_bytes()
        page = int.from_bytes(clean[16:18], "big")
        changed = [n for n in range(0, len(torn), page) if torn[n:n + page] != clean[n:n + page]]
        self.assertGreater(len(changed), 2)

        def partly(count):
            data = bytearray(clean)
            for n in changed[:count]:
                data[n:n + page] = torn[n:n + page]
            return bytes(data)

        cases = [(f"{count} pages written", partly(count), journal) for count in (0, 1, 2, len(changed) // 2, len(changed))]
        summed = 512 + 4 + page - 200  # a byte of the first record that its checksum covers
        # Before the journal is safe on disk no page changes, so a short or torn one has nothing to undo.
        cases += [(f"{size} bytes of journal", clean, journal[:size]) for size in (0, 1, 27, 28, 511, 512, 513, 5000)]
        cases += [("a journal of zeros", clean, bytes(1024)), ("a header not filled in", clean, journal[:8] + bytes(504)),
                  ("a changed record", clean, journal[:summed] + bytes([journal[summed] ^ 1]) + journal[summed + 1:])]
        for name, data, undo in cases:
            with self.subTest(name):
                file.write_bytes(data)
                pending.write_bytes(undo)
                self.assertEqual(routine.status(self.state, at(28)), expected)
                self.assertEqual((file.read_bytes(), pending.read_bytes()), (data, undo))
                copy = self.folder / f"copy {name}"
                shutil.copytree(self.state, copy)
                with contextlib.closing(sqlite3.connect(copy / "routine.db")) as db:  # SQLite's own recovery
                    self.assertEqual(len(db.execute("SELECT * FROM slots").fetchall()), 2)
                self.assertEqual(routine._rolled_back(data, undo), (copy / "routine.db").read_bytes())


if __name__ == "__main__":
    unittest.main()
