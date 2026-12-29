"""The fault sweep: one error, or a kill, at each call of a stretch of the engine, and how each slot ends.

A lab tool on synthetic data. A first run without a failure names the calls; then each trial runs the stretch in a process of
its own and makes one call fail. Another new process, which knows only the disk and the destination, says what is left.
Other test files import this module and use Stage and sweep, never its test classes.
"""
import contextlib
import http.client
import json
import os
import pathlib
import pickle
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest import mock

if not hasattr(sys, "monitoring"):
    raise unittest.SkipTest("sys.monitoring, which names each call, is new in Python 3.12")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_pilot as pilot  # noqa: E402
import cleaner  # noqa: E402
import delivery  # noqa: E402
import routine  # noqa: E402

GITHUB = cleaner.github  # the real one: test_pilot replaces it in each setUp
KILL = "kill"
HOWS = (OSError, RuntimeError, FileNotFoundError, cleaner.Occupied, KILL)
ASTRAY = 97  # how a trial ends that never reached its call, or found another one there
CONNECTED = 99  # how a process ends that tried a real connection


# The helper


class Stage:
    """One stretch to sweep. reset puts the disk and the destination back, all of it."""
    modules = (routine, delivery, cleaner)  # whose calls count
    out = None  # a path of its own, outside the state folder

    def begin(self, function, called):
        """From which call on they count. function is "module.function"."""
        return True

    def only(self, calls):
        """The numbers of the calls that fail."""
        return range(len(calls))

    def note(self):
        """Plain data read just before each call of the first run."""

    def reset(self):
        raise NotImplementedError

    def act(self):
        """The stretch. It runs in a process of its own."""
        raise NotImplementedError

    def facts(self, end):
        """Plain data read after a trial, which ended as apart says."""
        raise NotImplementedError

    def close(self):
        """Undo every patch: the first stage of a sweep lives in the process that called it."""


def listen(act, modules, reach):
    """act(), with reach(function, called, bytecode place) just before each call that modules make. What reach raises, the
    call raises."""
    monitoring = sys.monitoring
    files, events, tool = {module.__file__: module.__name__ for module in modules}, monitoring.events, monitoring.PROFILER_ID

    def call(code, place, function, _):
        if code.co_filename not in files:
            return monitoring.DISABLE
        reach(f"{files[code.co_filename]}.{code.co_name}", getattr(function, "__name__", type(function).__name__), place)

    def leave(*_):
        # An exception that leaves a `with` runs its exit without a CALL event. In these stretches only suppress has that.
        frame = sys._getframe(1)
        above = frame.f_back
        if frame.f_locals["exctype"] is not None and above.f_code.co_filename in files:
            reach(f"{files[above.f_code.co_filename]}.{above.f_code.co_name}", "__exit__", above.f_lasti)

    leaving = contextlib.suppress.__exit__.__code__
    monitoring.use_tool_id(tool, "sweep")
    try:
        monitoring.register_callback(tool, events.CALL, call)
        monitoring.register_callback(tool, events.PY_START, leave)
        monitoring.set_events(tool, events.CALL)
        monitoring.set_local_events(tool, leaving, events.PY_START)
        return act()
    finally:
        monitoring.set_local_events(tool, leaving, 0)
        monitoring.set_events(tool, 0)
        monitoring.free_tool_id(tool)


def fail(how):
    """how is KILL, an error's type, or a function that changes something and lets the call go on."""
    if how == KILL:
        os.kill(os.getpid(), signal.SIGKILL)
    if isinstance(how, type):
        raise how("injected")
    how()


def launch(act, out):
    """Start act() in a new process, which SIGALRM ends after 20 seconds."""
    pid = os.fork()
    if pid:
        return pid
    try:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(20)
        socket.socket.connect = lambda *_: os._exit(CONNECTED)
        with open(os.devnull, "wb") as nothing:  # what a failure leaves open makes Python warn, and that is no end
            os.dup2(nothing.fileno(), 2)
        try:
            end = ("returned", act())
        except BaseException as error:
            end = ("raised", type(error).__name__, str(error))
        with open(out, "wb") as file:
            pickle.dump(end, file)
        os._exit(0)
    finally:
        os._exit(98)


def land(pid, out):
    status = os.waitpid(pid, 0)[1]
    if os.WIFSIGNALED(status):
        return {signal.SIGKILL: ("killed",), signal.SIGALRM: ("hung",)}[os.WTERMSIG(status)]
    if os.WEXITSTATUS(status) == ASTRAY:
        return ("astray",)
    assert os.WEXITSTATUS(status) != CONNECTED, "a trial tried a real connection"
    assert os.WEXITSTATUS(status) == 0, f"the process of an attempt ended with {os.WEXITSTATUS(status)}"
    with open(out, "rb") as file:
        return pickle.load(file)


def apart(act, out):
    """act() in a new process: ("returned", value), ("raised", type, text), ("killed",), ("hung",) or ("astray",)."""
    return land(launch(act, out), out)


def record(stage):
    """What act returns, and (call, note) for each call from begin on."""
    calls = []

    def reach(*call):
        if calls or stage.begin(*call[:2]):
            calls.append((call, stage.note()))
    return listen(stage.act, stage.modules, reach), calls


def attempt(stage, calls, number, how):
    """act with one call failing, which must be the very call that had this number in the first run."""
    reached = 0

    def reach(*call):
        nonlocal reached
        if reached or stage.begin(*call[:2]):
            reached += 1
            if reached - 1 == number:
                if call != calls[number][0]:
                    os._exit(ASTRAY)
                fail(how)
    try:
        return listen(stage.act, stage.modules, reach)
    finally:
        if reached <= number:
            os._exit(ASTRAY)


def work(make, calls, trials):
    stage = make()
    try:
        done = []
        for number, how in trials:
            stage.reset()
            end = apart(lambda: attempt(stage, calls, number, how), stage.out)
            assert end != ("astray",), f"call {number}, {calls[number][0]}, was not there again"
            # Before any facts are read, so that no table can take a trial that hung, or outlived its kill, for a good one.
            assert end[0] in (("killed",) if how == KILL else ("returned", "raised")), \
                f"call {number}, {calls[number][0]}, with {how}: the trial {end[0]}"
            done.append((number, how, stage.facts(end)))
        return done
    finally:
        stage.close()


def sweep(make, hows=HOWS):
    """([(call, note), ...], the facts without a failure, [(number, how, facts), ...]). A call is (function, called, place).

    make() gives a fresh Stage: one here, in the calling process, and one per worker. The caller compares the ends with its
    own table. A trial that hung, or that a kill did not end, fails the sweep.
    """
    stage = make()
    try:
        stage.reset()
        end = apart(lambda: record(stage), stage.out)
        assert end[0] == "returned", end
        value, calls = end[1]
        whole = stage.facts(("returned", value))
        trials = [(number, how) for number in stage.only([call for call, _ in calls]) for how in hows]
    finally:
        stage.close()
    assert trials, "no call to fail"
    count, done = min(16, os.cpu_count() or 1, len(trials)), []
    with tempfile.TemporaryDirectory() as folder:
        files, pids = [pathlib.Path(folder, str(number)) for number in range(count)], []
        for number, file in enumerate(files):
            pids.append(os.fork())
            if not pids[-1]:
                try:
                    try:
                        got = work(make, calls, trials[number::count])
                    except BaseException:
                        got = traceback.format_exc()
                    file.write_bytes(pickle.dumps(got))
                finally:
                    os._exit(0)
        for pid in pids:
            os.waitpid(pid, 0)
        for file in files:
            got = pickle.loads(file.read_bytes())
            if isinstance(got, str):
                raise AssertionError(got)
            done += got
    return calls, whole, sorted(done, key=lambda trial: trial[0])


# The laboratory: one target, one id, an earlier attempt and a destination behind the real cleaner.github

NOTE, LABEL = "Links to mend.", "maintenance"
BODY = f"{NOTE}\n\n{pilot.BODY}"
MORE = f'outputs = {{ issue = 1, label = 1 }}\nissue_note = "{NOTE}"\nissue_label = "{LABEL}"\n'
SLUG = "team/one"
SHAPES = {"contradictory": lambda made: made | {"node_id": f"I_Abc{made['number']}"},
          "partial": lambda made: {"node_id": f"I_Abc{made['number']}"},
          "agreeing": lambda made: made,
          "non-object": lambda made: ["x"],
          "partial agreeing": lambda made: {"node_id": made["node_id"]},
          "nameless": lambda made: {"message": "x"},
          "lost": lambda made: None}
FOUR = ("contradictory", "partial", "agreeing", "non-object")
PERSON = "a person looked"  # the evidence of a resolution that no read stands behind
HOLDS, NONE_SAVED, NOT_KEPT = "holds nothing", "no saved report", "could not be kept"
REFUSALS = (HOLDS, NONE_SAVED, NOT_KEPT, "another destination", "still running", "settles nothing", "needs evidence",
            "can only be acknowledged", "sent nothing")


def good(shape):
    return shape not in ("contradictory", "partial")


def refusal(error):
    return next((words for words in REFUSALS if words in str(error)), type(error).__name__)


class Connection:
    """http.client's connection to the destination of the lab. It logs each list of issues that was read whole: whether that
    was after the send began, and whether it held exactly one issue that is the report."""

    def __init__(self, lab):
        self.lab, self.hub = lab, lab.hub

    def request(self, method, path, body, headers):
        self.method, self.path = method, path
        answer = self.hub(method, path, headers["Authorization"].removeprefix("Bearer "), json.loads(body) if body else None)
        self.answer = (SHAPES[self.lab.shape](answer) if method == "POST"
                       else self.lab.twist(path.removeprefix(f"/repos/{SLUG}"), answer))

    def getresponse(self):
        if self.answer is None:
            raise TimeoutError("no reply")
        self.status = 201 if self.method == "POST" else 200
        return self

    def read(self):
        if self.method == "GET" and "/issues?" in self.path:
            exact = [issue for issue in self.answer if isinstance(issue, dict) and "pull_request" not in issue
                     and issue["title"] == pilot.TITLE and (issue["body"] or "").replace("\r\n", "\n").strip() == BODY]
            alone = len(exact) == 1 and {"name": LABEL} in exact[0]["labels"]
            self.hub.change(lists=self.lab.lists() + [[self.lab.saved() or self.lab.sent(), alone]])
        return json.dumps(self.answer).encode()

    def close(self):
        pass


class Lab(pilot.Base):
    """The fixture, not a test. Day 1 has the earlier attempt, and day 2 the attempt that is tried."""

    def __init__(self, shape="agreeing", first=False, real=False):
        super().__init__()
        self.shape, self.found, self.twist = shape, [], lambda path, answer: answer
        self.setUp()
        self.out = self.folder / "out"
        self.patch(mock.patch.object(cleaner, "github", GITHUB))
        self.patch(mock.patch.object(http.client, "HTTPSConnection", lambda host, timeout: Connection(self)))
        # git_env makes one call per variable.
        self.patch(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "GH_TOKEN": pilot.TOKEN}, clear=True))
        if not real:
            self.patch(mock.patch.object(cleaner, "run_cases", lambda name: []))
            self.patch(mock.patch.object(cleaner, "detect", lambda *_: list(self.found)))
        self.id = self.enroll()
        if not first:
            self.must(self.run(lambda: self.tick(1)), ("returned", "noop"))
        self.found = [pilot.FINDING]
        self.commit(self.repo, {"README.md": pilot.BROKEN, ".cleaners.toml": self.rules(more=MORE)})
        self.hub.add(SLUG, pilot.TITLE, "other findings", [LABEL])
        self.hub.change(requests=[], lists=[])
        self.keep()

    def close(self):
        assert self.doCleanups(), "the lab did not close"

    def must(self, got, wanted=True):
        """A fixture that breaks is no end of a row."""
        if got != wanted:
            raise AssertionError(f"broken fixture: {got!r}")

    # The disk and the destination

    def keep(self):
        """Take all of it as what restore puts back."""
        self.kept = {folder: {file.name: file.read_bytes() for file in folder.iterdir()} if folder.exists() else None
                     for folder in (self.state, self.tool / "runs")}
        self.kept_hub = self.hub.file.read_bytes()
        self.past, self.reads = self.attempts(self.id), len(self.lists())

    def restore(self):
        for folder, files in self.kept.items():
            shutil.rmtree(folder, ignore_errors=True)
            if files is not None:
                folder.mkdir()
                for name, data in files.items():
                    (folder / name).write_bytes(data)
        self.hub.file.write_bytes(self.kept_hub)

    def row(self, day=2):
        """The slot as stored: (state, hold, transmission, resolution, evidence), or None. No process is inside it."""
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((self.state / "routine.db").read_bytes())
            row = db.execute("SELECT state, hold, transmission, resolution, evidence FROM slots WHERE slot = ?",
                             (pilot.slot(day),)).fetchone()
        return row and ({"started": "interrupted"}.get(row[0], row[0]), bool(row[1]), *row[2:])

    def report(self):
        """The saved report of the attempt that is tried, or {}."""
        with contextlib.suppress(FileNotFoundError):
            saved = json.loads((self.state / f"{self.id}.report").read_bytes())
            return saved if saved["slot"] == pilot.slot(2) else {}
        return {}

    def lists(self):
        return self.hub.read()["lists"]

    def records(self):
        """What is wrong with the record of the attempts: an earlier one that is not as it was, and how the version and the
        evidence of this one differ from a run without a failure."""
        rows = self.attempts(self.id)
        wrong = [f"changed the attempt of {slot}" for slot in self.past if rows.get(slot) != self.past[slot]]
        if pilot.slot(2) not in rows:
            return wrong + (["sent with no record of the attempt"] if self.sent() else [])
        usual, this = {"version": self.version, "evidence": True}, rows[pilot.slot(2)]
        differs = {field: this[field] for field in usual if this[field] != usual[field]}
        return wrong + ([differs] if differs else [])

    # When a failure comes, and what else can happen at a call

    def saved(self):
        return bool(self.report())

    def sent(self):
        return self.hub.count("POST") > 0

    def claimed(self):
        return "claimed" in self.report()

    def identical(self):
        """Somebody else's issue with the very same text."""
        self.hub.add(SLUG, pilot.TITLE, BODY, [LABEL])

    def nothing(self):
        """The call only marks a moment."""

    # The calls of a person or a clock, by the day of the slot

    def tick(self, day=2):
        done = routine.tick(self.state, self.id, pilot.at(day), ("lab", cleaner.github))
        return done and done["state"]

    def reconcile(self, where="lab"):
        try:
            return routine.reconcile(self.state, self.id, pilot.at(2, "18:05"), (where, cleaner.github))["state"]
        except routine.Refused as error:
            return refusal(error)

    def resolve(self, disposition, evidence=PERSON):
        try:
            return routine.resolve(self.state, self.id, pilot.slot(2), disposition, evidence) or "resolved"
        except routine.Refused as error:
            return refusal(error)

    def due(self, answer):
        """The attempt with a callback that gives this answer."""
        return routine.run_due(self.state, self.id, pilot.at(2), lambda *_: answer)["state"]

    # Processes

    def with_faults(self, act, faults):
        """act with each of the faults in turn: (what happens, function, called, when). None may be left at the end."""
        left = list(faults)

        def reach(function, called, _):
            if left and (function, called) == left[0][1:3] and (len(left[0]) < 4 or left[0][3]()):
                fail(left.pop(0)[0])
        try:
            return listen(act, Stage.modules, reach) if left else act()
        finally:
            if left:
                os._exit(ASTRAY)

    def run(self, act, *faults):
        end = apart(lambda: self.with_faults(act, faults), self.out)
        self.must(end == ("astray",), False)
        return end

    @contextlib.contextmanager
    def inside_the_send(self):
        """The attempt waits in another process while the request is under way. Yields a list that gets how it ended."""
        reached, go, out, ended = self.folder / "reached", self.folder / "go", self.folder / "sender", []

        def wait():
            reached.touch()
            while not go.exists():
                time.sleep(0.005)
        pid = launch(lambda: self.with_faults(self.tick, [(wait, "cleaner.github", "request", self.saved)]), out)
        try:
            limit = time.monotonic() + 15
            while not reached.exists():
                self.must(time.monotonic() < limit)
                time.sleep(0.005)
            yield ended
        finally:
            go.touch()
            ended.append(told(land(pid, out)))

    def twice(self, where="lab"):
        """What reconcile says in a new process, two times."""
        end = apart(lambda: [self.reconcile(where), self.reconcile(where)], self.out)
        return end[1] if end[0] == "returned" else [end[0]] * 2

    def judge(self, where="lab"):
        """What every trial must show after its stretch: [writes, reconcile, reconcile again], and then, only when there is
        any, what no row of the table allows."""
        stored, during = self.row(), self.lists()[self.reads:]
        after, now = self.twice(where), self.row()
        later, wrong = self.lists()[self.reads + len(during):], self.records()
        # The stretch and the new processes answer for their own reads. What a person resolved needs none.
        read = stored[0] == "created" or stored[3] == "created" and stored[4] != PERSON
        for created, lists in ((read, during), ("created" in after, later)):
            if created and [True, True] not in lists:
                wrong.append("created without a read")
        if now != ((stored[0], False, stored[2], "created", now[4]) if "created" in after else stored):
            wrong.append(f"reconcile stored {now}")
        return [self.hub.count("POST"), *after, *wrong]

    def end(self, ended):
        """[what the caller got, slot, held, and what judge says] after a tick."""
        return [ended, *self.row()[:2], *self.judge()]


def told(end):
    return end[1] if end[0] == "returned" else end[0]


# The stretches


class Stretch(Stage):
    """One stretch of the lab. left(lab), if given, makes what was there before it."""

    def __init__(self, shape="agreeing", left=None, **more):
        self.lab = Lab(shape, **more)
        self.out = self.lab.out
        if left:
            left(self.lab)
            self.lab.keep()

    def reset(self):
        self.lab.restore()

    def close(self):
        self.lab.close()

    def note(self):
        within, frame, files = [], sys._getframe(), {module.__file__ for module in self.modules}
        while frame := frame.f_back:
            if frame.f_code.co_filename in files:
                within.append(frame.f_code.co_name)
        row = self.lab.row()
        return {"within": within, "saved": self.lab.saved(), "claimed": self.lab.claimed(), "sent": self.lab.sent(),
                "answered": bool(row) and row[0] != "interrupted", "held": bool(row) and row[1],
                "next": bool(self.lab.row(3))}


class Tick(Stretch):
    """tick, from the stored intent to its end."""

    def begin(self, function, called):
        return (function, called) == ("routine.record", "_save")

    def act(self):
        return self.lab.tick()

    def facts(self, end):
        return self.lab.end(told(end))


class Checks(Tick):
    """tick, from the start of the attempt. to_the_intent leaves out what comes after the checks."""

    def __init__(self, to_the_intent=True, **more):
        super().__init__(**more)
        self.to_the_intent = to_the_intent

    def begin(self, function, called):
        return function == "routine._attempt"

    def only(self, calls):
        names = [call[:2] for call in calls]
        return range(names.index(("routine.record", "_save")) if self.to_the_intent else len(calls))


class Read(Stretch):
    """reconcile, in a new process."""

    def act(self):
        return self.lab.reconcile()

    def facts(self, end):
        _, held, _, resolution, _ = self.lab.row()
        return [told(end), held, resolution, *self.lab.judge()]


class Resolution(Stretch):
    """resolve, in a new process."""

    def __init__(self, disposition, **more):
        super().__init__(**more)
        self.disposition = disposition

    def act(self):
        return self.lab.resolve(self.disposition)

    def facts(self, end):
        return [told(end), self.lab.row(), *self.lab.judge()]


class Next(Stretch):
    """tick at the next slot, while the slot before it is held."""

    def __init__(self, **more):
        super().__init__(**more)
        self.requests = self.lab.hub.count()

    def act(self):
        return self.lab.tick(3)

    def facts(self, end):
        new = self.lab.row(3)
        again = None if new else told(apart(lambda: self.lab.tick(3), self.out))
        return [told(end), self.lab.row(), new and new[:2], again, self.lab.hub.count() - self.requests, *self.lab.records()]


def killed_at(function, called, when):
    def left(lab):
        lab.must(lab.run(lab.tick, (KILL, function, called, getattr(lab, when))), ("killed",))
        lab.must(lab.row()[:2], ("interrupted", True))
    return left


before_the_send = killed_at("delivery.transport", "github", "saved")
with_the_process = killed_at("cleaner.github", "getresponse", "sent")
after_the_reply = killed_at("routine._attempt", "_save", "sent")
after_the_claims = killed_at("routine._attempt", "suppress", "claimed")


def ended(state):
    return lambda lab: lab.must(lab.run(lab.tick), ("returned", state))


# The table of the loops


def said(shape):
    """As the reply says."""
    state, *rest = ("created", False, 1, HOLDS, HOLDS) if good(shape) else ("uncertain", True, 1, "uncertain", "uncertain")
    return [state, state, *rest]


def later(shape):
    return ["created", HOLDS] if good(shape) else ["uncertain", "uncertain"]


def confirming(call, note):
    """True from the call of listed until confirm has answered, everything inside."""
    return bool({"listed", "confirm"} & {*note["within"]}) or call[:2] in (("delivery.reconcile", "listed"),
                                                                          ("delivery.reconcile", "confirm"))


def moment(call, note):
    """The row for an error at a call of tick, from what the disk and the destination hold and from the call's names."""
    function, called, _ = call
    if note["answered"]:
        return "T14"
    if note["claimed"]:
        if "_save" in note["within"]:
            return "T10b"
        if confirming(call, note):
            return "T12a"
        return "T12b" if (function, called) in (("routine._confined", "dup2"), ("routine._confined", "close"),
                                                ("routine._attempt", "close")) else "T12c"
    if note["sent"]:
        if function == "cleaner.github":
            return "T7" if called == "close" else "T6"
        if function == "delivery.transport":
            return "T8"
        return "T10" if "_save" in note["within"] or (function, called) == ("routine._attempt", "_save") else "T9"
    return "T1" if "record" in note["within"] else "T4"


def unversioned(call, note, how):
    """F5: the run goes on as version unknown, with no evidence."""
    return "version" in note["within"] and call[1] != "exists" and how is cleaner.Occupied


def unnamed(call, note, how):
    """The run goes on as one of a local folder, with no evidence, and is blocked because that has no place on GitHub."""
    return "repo_name" in note["within"] and how is cleaner.Occupied


UNPROVEN, LOCAL = {"version": "unknown", "evidence": False}, {"evidence": False}


def free(call, note, how, dead=False):
    """True for an error that answers no check, or says what is so. The end is then the one without a failure."""
    function, called, _ = call
    if how == KILL:
        return False
    return ((function, called) == ("routine._opened", "flock") and how in (OSError, FileNotFoundError)  # F1
            or (function, called) == ("cleaner.github", "close")  # F2
            or function in ("routine._write", "routine._save") and called == "unlink" and how is FileNotFoundError  # F3
            or dead and "_live" in note["within"] and how is FileNotFoundError  # F4
            or unversioned(call, note, how))


# On the first attempt of all there is no record and no ledger, so a missing-file error at the look for one says what is so:
# without a failure these very looks raise it. The amendment of row Q1 wants them to end as without a failure.
TRULY_ABSENT = {("routine._attempts", "stat"), ("routine._absent", "stat"), ("routine._notes", "_name"),
                ("routine._name", "getpid"), ("routine._notes", "own_ledger"), ("cleaner.own_ledger", "open")}

UNKNOWN = ["uncertain", "uncertain"]
ERRORS = {"T1": lambda _: ["blocked", "blocked", False, 0, HOLDS, HOLDS],
          "T4": lambda _: ["uncertain", "uncertain", True, 0, *UNKNOWN],
          "T6": lambda _: said("lost"),
          "T8": lambda _: ["uncertain", "uncertain", True, 1, *UNKNOWN],
          "T10": lambda _: ["uncertain", "uncertain", True, 1, NONE_SAVED, NONE_SAVED],
          "T12c": lambda shape: ["raised", "interrupted", True, 1, *later(shape)],
          **dict.fromkeys(("T7", "T9", "T12b"), said),
          **dict.fromkeys(("T10b", "T12a"), lambda shape: ["uncertain", "uncertain", True, 1, *later(shape)])}


def kills(call, note, shape):
    """Rows T2, T3, T5, T11 and T13."""
    if note["claimed"]:
        return [1, *later(shape)]
    if note["sent"]:
        return [1, "created", HOLDS]  # limit 1 when the reply named another issue
    return [0, *(UNKNOWN if note["saved"] else (NONE_SAVED, NONE_SAVED))]


def of_tick(call, note, how, shape):
    """The ends the table allows for a failure in tick from the intent on."""
    if moment(call, note) == "T14":
        return [[what, *said(shape)[1:]] for what in (("killed",) if how == KILL else ("raised", said(shape)[0]))]
    if how == KILL:
        return [["killed", "interrupted", True, *kills(call, note, shape)]]
    return [said(shape) if free(call, note, how) else ERRORS[moment(call, note)](shape)]


class Loops(unittest.TestCase):
    """One trial per call and failure. The names of the tests hold the rows of the frozen table."""
    maxDiff = None

    def compare(self, trials, calls, allowed):
        """allowed(call, note, how) lists the ends of the table."""
        wrong = [(number, calls[number][0], getattr(how, "__name__", how), facts) for number, how, facts in trials
                 if facts not in allowed(*calls[number], how)]
        self.assertEqual(wrong[:20], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")

    def ticks(self, shape):
        calls, whole, trials = sweep(lambda: Tick(shape))
        self.assertEqual(whole, said(shape))
        self.compare(trials, calls, lambda call, note, how: of_tick(call, note, how, shape))
        self.assertEqual({moment(*call) for call in calls}, {*ERRORS, "T14"})
        self.assertEqual({(note["saved"], note["sent"], note["claimed"]) for _, note in calls},
                         {(False, False, False), (True, False, False), (True, True, False), (True, True, True)})
        return {call[:2] for call, _ in calls}

    def test_t1_to_t14_contradictory(self):
        self.assertLessEqual({("routine.record", "_save"), ("delivery.transport", "isinstance"),
                              ("cleaner.issue_number", "type"), ("routine._attempt", "_save"), ("routine._save", "fsync"),
                              ("routine._write", "replace"), ("routine._settle", "execute")}, self.ticks("contradictory"))

    def test_t1_to_t14_partial(self):
        self.ticks("partial")

    def test_t1_to_t14_agreeing(self):
        self.ticks("agreeing")

    def test_t1_to_t14_non_object(self):
        self.ticks("non-object")

    def reads(self, shape, left, writes, held):
        """R1 to R3. held is what the next two calls of reconcile give while the slot is held."""
        calls, whole, trials = sweep(lambda: Read(shape, left))
        resolved, after = held[0] == "created", [False, "created", writes, HOLDS, HOLDS]
        self.assertEqual(whole, ["created", *after] if resolved else ["uncertain", True, None, writes, *held])
        self.assertEqual(any(not note["held"] for _, note in calls), resolved)

        def allowed(call, note, how):
            if not note["held"]:  # after the put
                return [[what, *after] for what in (("killed",) if how == KILL else ("raised", "created"))]
            if how == KILL:
                return [["killed", True, None, writes, *held]]
            if free(call, note, how, dead=True):
                return [whole]
            # The lab shows a Refused of the routine, which is raised too, by its words or its name.
            return [[what, True, None, writes, *held] for what in
                    (("uncertain",) if confirming(call, note) else ("raised", NONE_SAVED, "Refused"))]
        self.compare(trials, calls, allowed)

    def test_r1_the_reply_was_lost_with_the_process(self):
        for shape in FOUR:
            with self.subTest(shape):
                self.reads(shape, after_the_reply, 1, ["created", HOLDS])  # limit 1 when the reply named another issue

    def test_r2_nothing_was_sent(self):
        self.reads("agreeing", before_the_send, 0, UNKNOWN)

    def test_r3_the_claims_were_saved(self):
        for shape in FOUR:
            with self.subTest(shape):
                self.reads(shape, after_the_claims, 1, later(shape))
        for shape in ("contradictory", "partial"):
            with self.subTest(shape, left="a whole tick"):
                self.reads(shape, ended("uncertain"), 1, later(shape))

    def test_r5_a_person_resolves_it(self):
        for shape in FOUR:
            for disposition in ("created", "failed"):
                with self.subTest(shape, disposition=disposition):
                    calls, whole, trials = sweep(lambda: Resolution(disposition, shape=shape, left=after_the_claims))
                    before = [("interrupted", True, None, None, None), 1, *later(shape)]
                    after = [("interrupted", False, None, disposition, PERSON), 1, HOLDS, HOLDS]
                    self.assertEqual(whole, ["resolved", *after])

                    def allowed(call, note, how):
                        if free(call, note, how, dead=True):
                            return [whole]
                        if how == KILL:
                            return [["killed", *(before if note["held"] else after)]]
                        # Who is told that it is resolved must find it so.
                        return ([["raised", *before], ["Refused", *before]] if note["held"]
                                else [["raised", *after], whole])
                    self.compare(trials, calls, allowed)

    def test_r6_the_next_slot(self):
        old, new = ("interrupted", True, None, None, None), ("blocked", False)
        recorded, unrecorded = [old, new, None, 0], [old, None, "blocked", 0]
        for shape in FOUR:
            with self.subTest(shape):
                calls, whole, trials = sweep(lambda: Next(shape=shape, left=after_the_claims))
                self.assertEqual(whole, ["blocked", *recorded])

                def allowed(call, note, how):
                    # Who is told that the new slot is blocked must find it recorded.
                    broken = "killed" if how == KILL else "raised"
                    return [[broken, *recorded], *([] if how == KILL else [whole]),
                            *([] if note["next"] else [[broken, *unrecorded]])]
                self.compare(trials, calls, allowed)

    def checks(self, first):
        calls, whole, trials = sweep(lambda: Checks(real=True, first=first))
        self.assertEqual(whole, said("agreeing"))

        def absent(call, note, how):
            if not first or how is not FileNotFoundError or call[:2] not in TRULY_ABSENT:
                return False
            return call[0] != "routine._name" or note["within"][1] == "_notes"

        def allowed(call, note, how):
            if how == KILL:  # Q3
                return [["killed", "interrupted", True, 0, NONE_SAVED, NONE_SAVED]]
            if unversioned(call, note, how):  # Q2
                return [[*said("agreeing"), UNPROVEN]]
            if free(call, note, how) or absent(call, note, how):
                return [said("agreeing")]
            return [BLOCKED, FAILED, ["raised", "interrupted", True, 0, NONE_SAVED, NONE_SAVED],
                    *([[*BLOCKED, LOCAL]] if unnamed(call, note, how) else [])]
        self.compare(trials, calls, allowed)

    def test_q1_to_q3_the_checks_before_a_send(self):
        self.checks(first=False)

    def test_q1_to_q3_the_checks_before_the_first_send_of_all(self):
        self.checks(first=True)

    def test_q4_the_destination_already_has_this_report(self):
        calls, whole, trials = sweep(lambda: Checks(to_the_intent=False, left=Lab.identical))
        self.assertEqual(whole, ["reused", "reused", False, 0, HOLDS, HOLDS])
        settled = [[state, False, 0, HOLDS, HOLDS] for state in ("reused", "blocked", "failed")]
        open_end = ["interrupted", True, 0, NONE_SAVED, NONE_SAVED]
        self.compare(trials, calls, lambda call, note, how: [
            *([what, *end, *([UNPROVEN] if unversioned(call, note, how) else [])]
              for end in [*settled, open_end] for what in (("killed",) if how == KILL else ("raised", end[0]))),
            *([[*BLOCKED, LOCAL]] if unnamed(call, note, how) else [])])

    def test_z1_the_exits_do_not_depend_on_a_leftover(self):
        def exits(leftover):
            with contextlib.closing(Tick()) as stage:
                if leftover:
                    for name in ("routine.new", f"{stage.lab.id}.attempts.new", f"{stage.lab.id}.report.new"):
                        (stage.lab.state / name).write_text("{", encoding="utf-8")
                stage.begin = lambda *_: True
                (ended, calls) = apart(lambda: record(stage), stage.out)[1]
                self.assertEqual(ended, "created")
                return Counter(function for (function, called, _), _ in calls if called == "__exit__")
        without = exits(leftover=False)
        self.assertGreater(without["routine._save"], 0)
        self.assertEqual(exits(leftover=True), without)

    def test_z2_a_real_connection_fails_its_trial(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(AssertionError, "real connection"):
            apart(lambda: socket.socket().connect(("192.0.2.1", 9)), f"{folder}/out")


# The named rows. Each gives its end as plain data, and a fixture that breaks raises instead.

ROWS = {}  # id: (how to run it, the end in the table)


def row(id, end):
    def add(function):
        ROWS[id] = function, end
        return function
    return add


def fault(how, function, called, when=None):
    """For with_faults, once there is a lab. how may name something that the lab does at that call."""
    return lambda lab: (getattr(lab, how) if isinstance(how, str) and how != KILL else how, function, called,
                        *([getattr(lab, when)] if when else []))


def ticks(id, end, *faults, shape="agreeing", then=None, **more):
    """A named row that is one tick of a fresh lab, and then what is left, after then(lab) when given."""
    def run():
        with contextlib.closing(Lab(shape, **more)) as lab:
            got = told(lab.run(lab.tick, *(fault(lab) for fault in faults)))
            if then:
                then(lab)
            return lab.end(got)
    ROWS[id] = run, end


CREATED, UNCERTAIN = said("agreeing"), said("contradictory")
ticks("W1", CREATED)
ticks("W2", UNCERTAIN, shape="contradictory")
ticks("W3", UNCERTAIN, shape="partial")
ticks("W4", CREATED, shape="partial agreeing")
ticks("W4 nameless", CREATED, shape="nameless")
ticks("W5", CREATED, shape="non-object")
ticks("W6", CREATED, shape="lost")
ticks("H3", CREATED, first=True)

REPORT_PUT, ANSWER_PUT = ("routine._save", "replace"), ("routine._write", "replace")
ticks("N1", UNCERTAIN, fault(OSError, "delivery.transport", "isinstance", "sent"), shape="contradictory")
ticks("N2", UNCERTAIN, fault(OSError, "cleaner.github", "close", "sent"), shape="contradictory")
ticks("N3", ["blocked", "blocked", False, 0, HOLDS, HOLDS],
      fault("nothing", "routine.record", "_save"), fault(OSError, *REPORT_PUT))
ticks("N4", ["uncertain", "uncertain", True, 1, NONE_SAVED, NONE_SAVED], fault(OSError, *REPORT_PUT, "sent"))
ticks("N5", ["uncertain", "uncertain", True, 1, "created", HOLDS], fault(OSError, "routine._save", "fsync", "claimed"))
ticks("N6", ["raised", "interrupted", True, 1, *UNKNOWN], fault(OSError, *ANSWER_PUT, "sent"), shape="contradictory")
ticks("N14", UNCERTAIN, fault(cleaner.Occupied, "cleaner.run_one", "dumps", "sent"), shape="contradictory")
ticks("N15", ["uncertain", "uncertain", True, 1, "created", HOLDS], fault(OSError, "delivery.listed", "<lambda>", "sent"),
      shape="non-object")
ticks("N7", ["killed", "interrupted", True, 1, "created", HOLDS], fault(KILL, "routine._attempt", "_save", "sent"),
      shape="contradictory")
ticks("N8", ["killed", "interrupted", True, 0, "created", HOLDS], fault(KILL, "delivery.transport", "github", "saved"),
      then=Lab.identical)
ticks("N9", ["uncertain", "uncertain", True, 0, "created", HOLDS], fault(OSError, "cleaner.github", "request", "saved"),
      then=Lab.identical)
ticks("N10", ["created", "created", False, 0, HOLDS, HOLDS], fault(OSError, "cleaner.github", "request", "saved"),
      fault("identical", "delivery.reconcile", "listed"))
ticks("N11", ["raised", "interrupted", True, 0, NONE_SAVED, NONE_SAVED], fault(OSError, "routine._save", "fsync", "saved"),
      fault(OSError, *ANSWER_PUT), then=Lab.identical)
ticks("N12", ["raised", "interrupted", True, 1, NONE_SAVED, NONE_SAVED], fault(OSError, *REPORT_PUT, "sent"),
      fault(OSError, *ANSWER_PUT), shape="contradictory")
ticks("N13", ["uncertain", "uncertain", True, 1, NOT_KEPT, NOT_KEPT], fault(OSError, *REPORT_PUT, "sent"),
      fault(OSError, "routine._attempt", "unlink"), shape="contradictory")


# The checks before a send


def checks(id, end, *variants, faults=()):
    """Each variant changes a fresh lab before its tick. All of them end the same."""
    variants = variants or (lambda lab: None,)

    def run():
        ends = []
        for change in variants:
            with contextlib.closing(Lab()) as lab:
                change(lab)
                lab.past = lab.attempts(lab.id)  # K1 has none that can be read
                ends.append(lab.end(told(lab.run(lab.tick, *(fault(lab) for fault in faults)))))
        return ends
    ROWS[id] = run, [end] * len(variants)


BLOCKED, FAILED = ([state, state, False, 0, HOLDS, HOLDS] for state in ("blocked", "failed"))


def answers(path, change):
    """GitHub answers change(answer) to a GET of this path below the repository."""
    def variant(lab):
        lab.twist = lambda asked, answer: change(answer) if asked.partition("?")[0] == path else answer
    return variant


def patched(owner, name, value):
    return lambda lab: lab.patch(mock.patch.object(owner, name, value))


def refuses(*_):
    raise cleaner.Refused("it could not check")


def note_taken(lab):
    when = datetime.fromisoformat("2026-12-02T18:00:30.123456+00:00")
    clock = mock.Mock(wraps=datetime)
    clock.now.return_value = when
    lab.patch(mock.patch.object(cleaner, "datetime", clock))
    (lab.tool / f"runs/{when.astimezone():%Y%m%dT%H%M%S%f}-team-one-docs-refs.txt").write_text("mine", encoding="utf-8")


def stuck(lab):
    real = tempfile.TemporaryDirectory.cleanup

    def cleanup(folder):
        real(folder)
        raise OSError("not removed")
    lab.patch(mock.patch.object(tempfile.TemporaryDirectory, "cleanup", cleanup))


def runs_in_a_target(lab):
    other = lab.target("other", "team/other")
    lab.enroll(other)
    shutil.rmtree(lab.tool / "runs")
    (lab.tool / "runs").symlink_to(other)


def linked_ledger(lab):
    file = lab.tool / "runs/ledger.jsonl"
    file.rename(lab.folder / "elsewhere")
    file.symlink_to(lab.folder / "elsewhere")


def rules_change(*args, **more):
    """These rules are committed after run_due read the ones before."""
    def variant(lab):
        lab.change_rules = lambda: lab.commit(lab.repo, {cleaner.RULES: lab.rules(*args, **more)})
    return variant


def uncommitted(lab):
    (lab.repo / cleaner.RULES).write_text(lab.rules(more=MORE) + "# not committed\n", encoding="utf-8")


def token(value):
    return lambda lab: os.environ.__setitem__("GH_TOKEN", value)


def there(body=BODY, labels=(LABEL,), **fields):
    """An issue that is open at the destination before the attempt."""
    def variant(lab):
        lab.hub.add(SLUG, pilot.TITLE, body, labels)
        issues = lab.hub.read()["issues"]
        issues[SLUG][-1] |= fields
        lab.hub.change(issues=issues)
    return variant


def fill(lab, count):
    """Make it count open issues, each new one with another title."""
    for number in range(len(lab.hub.read()["issues"][SLUG]), count):
        lab.hub.add(SLUG, f"other {number}", "x")


def repeating(lab):
    fill(lab, 100)
    lab.hub.change(repeat=True)


def unlistable(lab):
    runs = lab.tool / "runs"
    runs.chmod(0o300)
    lab.addCleanup(runs.chmod, 0o700)
    lab.must(os.access(runs, os.R_OK), False)


checks("K0", CREATED)
checks("K1", BLOCKED, lambda lab: (lab.state / f"{lab.id}.attempts").write_text("[]", encoding="utf-8"))
checks("K2", BLOCKED, rules_change(enabled="false", more=MORE), rules_change("propose", more="outputs = { issue = 1 }\n"),
       rules_change(more="outputs = { issue = 0 }\n"), faults=[fault("change_rules", "routine._attempt", "_attempts")])
checks("K3", BLOCKED, runs_in_a_target, linked_ledger)
checks("K4", BLOCKED, note_taken)
checks("K5", FAILED, patched(cleaner, "run_cases", lambda name: [("a", ["x"], [])]))
checks("K6", FAILED, uncommitted)
checks("K7", FAILED, patched(cleaner, "detect", refuses))
checks("K8", FAILED, stuck)
checks("K9", FAILED, patched(cleaner, "version", lambda: "bogus"))
checks("K9b", [*CREATED, UNPROVEN], patched(cleaner, "version", lambda: "unknown"))
checks("K10", BLOCKED, lambda lab: lab.git(lab.repo, "remote", "set-url", "origin", "https://gitlab.com/team/one.git"))
checks("K11", BLOCKED, token(""), token("two words"))
checks("K12", BLOCKED, lambda lab: lab.found.append("x" * cleaner.ISSUE_LIMIT))
checks("K13", FAILED, answers("/commits", lambda _: {}), answers("/commits", lambda _: [{}]))
checks("K14", BLOCKED, answers("/commits", lambda _: [{"sha": "f" * 40}]))
checks("K15", FAILED, answers("/issues", lambda _: {}), there(number=None), there(title=7))
checks("K16", FAILED, repeating)
checks("K17", BLOCKED, there(pilot.BODY), there(f"Another note.\n\n{pilot.BODY}"))
checks("K18", FAILED, there(labels=()))
checks("K19", ["reused", "reused", False, 0, HOLDS, HOLDS], there(), there(BODY.replace("\n", "\r\n")))
checks("K20", CREATED, there(pull_request={}), there(title="Another title"), there(BODY + "s"))
checks("K21", BLOCKED, answers("", lambda _: {"permissions": {"push": False}}), answers("", lambda _: {}))
checks("K22", BLOCKED, answers(f"/labels/{LABEL}", lambda _: {"name": "another", "archived_at": None}),
       answers(f"/labels/{LABEL}", lambda answer: answer | {"archived_at": "2026-12-01T00:00:00Z"}))
checks("K24", ["raised", "interrupted", True, 0, NONE_SAVED, NONE_SAVED],
       faults=[fault(FileNotFoundError, "routine._attempts", "stat")])
checks("K25", BLOCKED, linked_ledger, faults=[fault(FileNotFoundError, "routine._notes", "own_ledger")])
checks("K25 opening", BLOCKED, linked_ledger, faults=[fault(FileNotFoundError, "cleaner.own_ledger", "open")])
checks("K25b", CREATED, unlistable)


@row("K23", ["sent", "refused", 1])
def a_second_send():
    with contextlib.closing(Lab()) as lab:
        transport = delivery.recording(cleaner.github, lambda _: None)

        def send():
            try:
                transport("POST", f"/repos/{SLUG}/issues", pilot.TOKEN, {"title": "x", "body": "x"})
                return "sent"
            except cleaner.Refused:
                return "refused"
        return [*told(lab.run(lambda: [send(), send()])), lab.hub.count("POST")]


# A reply that was lost with the process. Then the destination or the record changes, and reconcile reads it.


def reading(id, end, *variants, where="lab"):
    """Each variant changes the lab. It gives what judge says."""
    def run():
        ends = []
        for change in variants:
            with contextlib.closing(Lab()) as lab:
                with_the_process(lab)
                change(lab)
                ends.append(lab.judge(where))
        return ends
    ROWS[id] = run, [[1, end, HOLDS if end == "created" else end]] * len(variants)


def issues(change):
    """change(ours, the other one) gives the issues that are there instead."""
    def variant(lab):
        other, mine = lab.hub.read()["issues"][SLUG]
        lab.must(mine["body"], BODY)
        lab.hub.change(issues={SLUG: change(mine, other)})
    return variant


def edited(**fields):
    return issues(lambda mine, other: [other, mine | fields])


def beside(**fields):
    """A third issue, which is ours under another number and identity but for these fields."""
    return issues(lambda mine, other: [other, mine, mine | {
        "number": 3, "id": 3, "node_id": "I_3", "url": mine["url"][:-1] + "3",
        "html_url": mine["html_url"][:-1] + "3"} | fields])


def second_page(change):
    """Page 1 is full and holds the report; page 2 is change(ours)."""
    def variant(lab):
        fill(lab, 100)
        mine = lab.hub.read()["issues"][SLUG][1]
        lab.twist = lambda asked, answer: change(mine) if asked.endswith("&page=2") else answer
    return variant


def recorded(**fields):
    def variant(lab):
        file = lab.state / f"{lab.id}.report"
        file.write_text(json.dumps(json.loads(file.read_bytes()) | fields), encoding="utf-8")
    return variant


reading("L1", "created", edited(
    body=BODY.replace("\n", "\r\n") + "\r\n", url="https://API.github.com/repos/TEAM/one/issues/2",
    repository_url="https://API.github.com/repos/TEAM/one", html_url="https://GitHub.com/TEAM/one/issues/2"))
reading("L2", "uncertain", issues(lambda mine, other: [other]))
reading("L3", "uncertain", beside())
reading("L4", "uncertain", issues(lambda mine, other: [mine | {"body": "edited"}]))
reading("L5", "uncertain", edited(title="Another title"))
reading("L6", "uncertain", edited(state="closed"))
reading("L7", "uncertain", edited(pull_request={}))
reading("L8", "uncertain", edited(labels=[]))
reading("L9", "uncertain", edited(node_id=None), edited(repository_url="https://api.github.com/repos/team/two"))
reading("L10", "uncertain", beside(title="x", body="x", id=1002))
reading("L11", "uncertain", second_page(lambda mine: {}))
reading("L12", "uncertain", beside(title=7))
reading("L13", "uncertain", second_page(lambda mine: [mine | {"body": "edited"}]))
reading("L14", "uncertain", repeating)
reading("L15", "uncertain", recorded(transmission="not_sent", claimed={}))
reading("L16", NONE_SAVED, recorded(slot=pilot.slot(1)))
reading("L17", "another destination", lambda lab: None, where="elsewhere")
reading("L18", "uncertain", beside(title="x", number=None))


# Holds, resolutions, and two processes at once


def next_slot(left, shape):
    """[the tick at the next slot, its requests, all writes, and what is wrong with the record of the attempts]"""
    with contextlib.closing(Lab(shape)) as lab:
        left(lab)
        requests = lab.hub.count()
        return [told(lab.run(lambda: lab.tick(3))), lab.hub.count() - requests, lab.hub.count("POST"), *lab.records()]


@row("H1", [["blocked", 0, 1]] * 2)
def the_slot_after_a_hold():
    return [next_slot(ended("uncertain"), "contradictory"), next_slot(after_the_claims, "agreeing")]


@row("H2", ["reused", 1])
def the_slot_after_a_confirmed_report():
    got, _, *rest = next_slot(ended("created"), "agreeing")
    return [got, *rest]


def meanwhile(act, *faults):
    """What act(lab) gives while a second process is inside the send, and how that attempt then ends."""
    with contextlib.closing(Lab()) as lab:
        with lab.inside_the_send() as sender:
            got = told(lab.run(lambda: act(lab), *faults))
        return [got, *lab.end(sender[0])]


@row("H5", ["still running", *CREATED])
def reconcile_during_the_send():
    return meanwhile(Lab.reconcile)


def fail_it(lab):
    return lab.resolve("failed")


@row("H6", ["still running", *CREATED])
def resolve_during_the_send():
    return meanwhile(fail_it)


def resolving(left, *steps, shape="agreeing", faults=()):
    """[what each resolve gives, ..., held, resolution, and what judge says]. A step is what resolve gets: a disposition, or
    evidence too."""
    with contextlib.closing(Lab(shape)) as lab:
        left(lab)
        got = [told(lab.run(lambda: lab.resolve(*step), *faults)) for step in steps]
        return [*got, lab.row()[1], lab.row()[3], *lab.judge()]


@row("H14", [["still running", *CREATED], *[["resolved", False, "failed", 1, HOLDS, HOLDS]] * 2])
def resolve_with_one_missing_file_error_at_the_lock():
    def no_lock(lab):
        after_the_claims(lab)
        (lab.state / f"{lab.id}.lock").unlink()
    missing = FileNotFoundError, "routine._live", "_opened"
    return [meanwhile(fail_it, missing),
            *(resolving(left, ["failed"], faults=[missing]) for left in (after_the_claims, no_lock))]


@row("H7", ["resolved", False, "failed", 1, HOLDS, HOLDS])
def resolve_after_an_interruption():
    return resolving(after_the_claims, ["failed"])


@row("H8", [HOLDS, False, None, 1, HOLDS, HOLDS])
def resolve_a_free_slot():
    return resolving(ended("created"), ["failed"])


def answered(disposition, transmission):
    def left(lab):
        answer = {"disposition": disposition, "transmission": transmission}
        lab.must(lab.run(lambda: lab.due(answer)), ("returned", disposition))
        lab.must(lab.row()[1])
    return left


@row("H9", ["can only be acknowledged", "resolved", False, "blocked", 0, HOLDS, HOLDS])
def resolve_a_refusal():
    return resolving(answered("blocked", "attempted"), ["created"], ["blocked"])


@row("H10", ["sent nothing", True, None, 0, NONE_SAVED, NONE_SAVED])
def resolve_as_created_what_sent_nothing():
    return resolving(answered("uncertain", "not_sent"), ["created"])


@row("H13", ["settles nothing", "needs evidence", True, None, 1, *UNKNOWN])
def resolve_without_an_answer():
    return resolving(ended("uncertain"), ["uncertain"], ["created", " "], shape="contradictory")


@row("H11", ["raised", "interrupted", True, 0, NONE_SAVED, NONE_SAVED])
def an_answer_that_contradicts_itself():
    with contextlib.closing(Lab()) as lab:
        return lab.end(told(lab.run(lambda: lab.due({"disposition": "created", "transmission": "not_sent"}))))


class Rows(unittest.TestCase):
    """One test for each named row."""
    maxDiff = None


def _test(id):
    function, end = ROWS[id]
    return lambda self: self.assertEqual(function(), end)


for _id in ROWS:
    setattr(Rows, f"test_{_id.lower().replace(' ', '_')}", _test(_id))


# The guards: (file, its text, what the copy has instead, the row that must then end otherwise)

GUARDS = {
    "G1": ("delivery.py", 'transport.transmission = None, "attempted"', 'transport.transmission = {}, "attempted"', "N1"),
    "G2": ("delivery.py", "                transport.claimed = {}\n                raise", "                raise", "W6"),
    "G3": ("delivery.py",
           'raise cleaner.Refused(f"could not save the report first, so nothing was sent: {error}") from error',
           "pass", "N3"),
    "G4": ("delivery.py", "if isinstance(answer, dict) else {})", "if isinstance(answer, dict) else None)", "W5"),
    "G5": ("delivery.py", 'return held(transmission, simulated, "the issue may exist, but no later read has confirmed it")',
           'return receipt("created", transmission, simulated)', "W2"),
    "G6": ("delivery.py", "for key, value in claimed.items():", "for key, value in ():", "W2"),
    "G7": ("delivery.py", "if len(matches) != 1:", "if not matches:", "L3"),
    "G8": ("delivery.py", "if not names_it(key, issue.get(key)):", "if False:", "L9"),
    "G9": ("delivery.py", 'if issue.get("state") != "open":', "if False:", "L6"),
    "G10": ("delivery.py", '"pull_request" not in issue and ', "", "L7"),
    "G11": ("delivery.py", 'text(issue) == expected["body"].strip()', "True", "L4"),
    "G12": ("delivery.py", 'if transmission == "not_sent":\n        return receipt("blocked"',
            'if False:\n        return receipt("blocked"', "L15"),
    "G13": ("delivery.py", "cleaner.check_issue_label(issue, label, address(slug, number))", "pass", "L8"),
    "G14": ("delivery.py", "if seen.setdefault(number, exact) != exact:",
            "if seen.setdefault(number, exact) is None:", "L13"),
    "G15": ("delivery.py", 'if issue["number"] != match["number"] and any(', "if False and any(", "L10"),
    "G16": ("delivery.py", 'raise cleaner.Undelivered("GitHub\'s list of issues is malformed")', "return entries", "L11"),
    "G17": ("delivery.py", 'raise cleaner.Undelivered("GitHub returned an unreadable issue")', "pass", "L12"),
    "G18": ("delivery.py", 'issue["title"] == expected["title"]', "True", "L5"),
    "G19": ("routine.py", "with contextlib.suppress(OSError):\n                os.unlink(file, dir_fd=folder)\n",
            "pass\n", "N11"),
    "G20": ("routine.py",
            '_save(folder, file, report | {"transmission": transport.transmission, "claimed": transport.claimed})',
            "pass", "N6"),
    "G21": ("routine.py", "with contextlib.suppress(Exception):\n                        os.unlink(file, dir_fd=folder)",
            "pass", "N12"),
    "G22": ("routine.py", 'whole = "claimed" in _saved(folder, file)', "pass", "N5"),
    "G23": ("routine.py", 'receipt["disposition"] == "uncertain" and kept:', 'receipt["disposition"] == "uncertain":', "N4"),
    "G24": ("routine.py", ' or report.get("slot") != slot:', ":", "L16"),
    "G25": ("delivery.py", "        check_progress(issues, seen)\n        page += 1", "        page += 1", "L14"),
    "G26": ("routine.py", 'if held["state"] != "interrupted":', "if False:", "N13"),
    "G27": ("routine.py", 'if report.get("destination") != where:', "if False:", "L17"),
    "G28": ("routine.py", '"an earlier slot is unresolved" if _held(db, pair) else MOVED', "MOVED", "H1"),
    "G29": ("routine.py", '_record(db, pair, slot, "started", hold=1)', '_record(db, pair, slot, "started", hold=0)', "H3"),
    "G30": ("routine.py", 'hold = disposition == "uncertain" or sent != "not_sent"', "hold = False", "W2"),
    "G31": ("routine.py", 'if held["state"] == "running":', "if False:", "H5"),
    "G32": ("routine.py", 'if row["state"] == "started" and _live(folder, pair):', "if False:", "H6"),
    "G33": ("routine.py", 'WHERE pair = ? AND slot = ? AND hold",', 'WHERE pair = ? AND slot = ?",', "H8"),
    "G34": ("routine.py", 'if row["state"] in ("blocked", "failed") and disposition != row["state"]:', "if False:", "H9"),
    "G35": ("routine.py", 'if row["transmission"] == "not_sent" and disposition == "created":', "if False:", "H10"),
    "G36": ("routine.py", 'if disposition == "created" and sent == "not_sent":', "if False:", "H11"),
    "G37": ("routine.py", "os.O_CREAT | os.O_NOFOLLOW, folder)), fcntl.LOCK_EX)",
            "os.O_CREAT | os.O_NOFOLLOW, folder)), fcntl.LOCK_SH)", "H5"),
    "G38": ("routine.py", "if not isinstance(report, dict) or report", "if report", "N4"),
    "G39": ("delivery.py", 'if transport.transmission != "not_sent":', "if False:", "K23"),
    "G40": ("cleaner.py", "went wrong before\n                pass", "went wrong before\n                raise", "N2"),
    "G41": ("delivery.py", "            cleaner.issue_number(issue)\n", "", "L18"),
    "G42": ("routine.py", 'if disposition not in DISPOSITIONS or disposition == "uncertain":', "if False:", "H13"),
    "G43": ("routine.py", "if not isinstance(evidence, str) or not evidence.strip():", "if False:", "H13"),
    "G44": ("routine.py", 'isinstance(error, cleaner.Occupied) and transport.transmission == "not_sent"',
            "isinstance(error, cleaner.Occupied)", "N14"),
    "G45": ("delivery.py", 'return held(transmission, simulated, f"{type(error).__name__}: {error}")',
            'url = address(re.fullmatch(r"/repos/([^/]+/[^/]+)/issues", expected["path"])[1], 2)', "N15"),
    "C4": ("routine.py", 'for _ in ("first look", "second look"):', 'for _ in ("first look",):', "H14"),
}


class Guards(unittest.TestCase):
    maxDiff = None

    def without(self, name, text, instead, id):
        """How the row ends in a copy of the tool that has this instead of the text."""
        with tempfile.TemporaryDirectory() as folder:
            for file in (*pilot.TOOL, "tests/test_sweep.py"):
                path = pathlib.Path(folder, file)
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(pilot.ROOT / file, path)
            source = (path := pathlib.Path(folder, name)).read_text(encoding="utf-8")
            if source.count(text) != 1:
                raise AssertionError(f"its text is {source.count(text)} times in {name}: write a new entry")
            path.write_text(source.replace(text, instead), encoding="utf-8")
            done = subprocess.run([sys.executable, "-B", str(pathlib.Path(folder, "tests/test_sweep.py")), "row", id],
                                  capture_output=True, text=True, cwd=folder)
        if done.returncode:
            raise AssertionError(f"row {id} did not run: {done.stderr[-800:]}")
        return json.loads(done.stdout)

    def test_guard_that_is_removed_makes_its_row_end_otherwise(self):
        with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
            running = {guard: pool.submit(self.without, *entry) for guard, entry in GUARDS.items()}
            for guard, trial in running.items():
                with self.subTest(guard):
                    self.assertNotEqual(trial.result(), ROWS[GUARDS[guard][3]][1])
                    # Only pages without an end may hang. Any other trial that did shows nothing of its guard.
                    self.assertEqual("hung" in json.dumps(trial.result()), guard == "G25")

    def test_guard_trial_without_a_change_ends_as_the_table_says(self):
        self.assertEqual(self.without("routine.py", "import contextlib\n", "import contextlib\n", "N6"), ROWS["N6"][1])


if __name__ == "__main__":
    if sys.argv[1:2] == ["row"]:
        print(json.dumps(ROWS[sys.argv[2]][0]()))
    else:
        unittest.main()
