"""The fault sweep: one error, or a kill, at each call of a stretch of the engine, and how each slot ends.

A lab tool on synthetic data. A first run without a failure names the calls; then each trial runs the stretch in a process of
its own and makes one call fail. Another new process, which knows only the disk and the destination, says what is left.
Other test files import this module and use Stage and sweep, never its test classes.

A trial is recorded whole: a look before the failure and one after each step. One judge, differs, compares each with the
look just before it, and its text lists what it does not compare.

Not promised: the sweep shows that this engine's trials end as the case table says and that each listed guard is caught when
removed; it does not promise to notice any other fault planted in the engine when every compared value still ends as the
table says.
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


def ended(function, called):
    """The engine asks for the end of a detector or a fixer again and again, as often as it takes. Here that program has ended
    before the first time, so each run of a stretch makes the same calls."""
    if (function, called) == ("cleaner.known", "waitpid"):
        frame = sys._getframe()
        while frame.f_code.co_name != "known":
            frame = frame.f_back
        with contextlib.suppress(ChildProcessError):
            os.waitid(os.P_PID, frame.f_locals["process"].pid, os.WEXITED | os.WNOWAIT)


def record(stage):
    """What act returns, and (call, note) for each call from begin on."""
    calls = []

    def reach(*call):
        ended(*call[:2])
        if calls or stage.begin(*call[:2]):
            calls.append((call, stage.note()))
    return listen(stage.act, stage.modules, reach), calls


def attempt(stage, calls, number, how):
    """act with one call failing, which must be the very call that had this number in the first run."""
    reached = 0

    def reach(*call):
        nonlocal reached
        ended(*call[:2])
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
ID, VERSION = "<id>", "<version>"  # what a trial holds for the two values that each lab has of its own


def good(shape):
    return shape not in ("contradictory", "partial")


class Connection:
    """http.client's connection to the destination of the lab. It logs each request: [method, path with its query, body,
    whether the report was on disk, what it showed]. The last is None but for a list of issues that was read whole: then it
    says whether the list held exactly one issue that is the report."""

    def __init__(self, lab):
        self.lab, self.hub = lab, lab.hub

    def request(self, method, path, body, headers):
        self.method, self.path, payload = method, path, json.loads(body) if body else None
        self.hub.change(log=self.hub.read()["log"] + [[method, path, payload, self.lab.saved(), None]])
        answer = self.hub(method, path, headers["Authorization"].removeprefix("Bearer "), payload)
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
            *earlier, last = self.hub.read()["log"]
            alone = len(exact) == 1 and {"name": LABEL} in exact[0]["labels"]
            self.hub.change(log=[*earlier, [*last[:4], alone]])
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
            self.must(self.run(lambda: self.tick(1))[1]["state"], "noop")
        self.found = [pilot.FINDING]
        self.commit(self.repo, {"README.md": pilot.BROKEN, ".cleaners.toml": self.rules(more=MORE)})
        self.hub.add(SLUG, pilot.TITLE, "other findings", [LABEL])
        self.hub.change(log=[])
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
        self.before = self.look()

    def restore(self):
        for folder, files in self.kept.items():
            shutil.rmtree(folder, ignore_errors=True)
            if files is not None:
                folder.mkdir()
                for name, data in files.items():
                    (folder / name).write_bytes(data)
        self.hub.file.write_bytes(self.kept_hub)

    def look(self):
        """All that a trial can leave, and no row chooses from it: every column of every slot, the record of the attempts,
        the saved report, and every request with its body. Read from the files, as plain data."""
        def saved(name):
            with contextlib.suppress(FileNotFoundError):
                return json.loads((self.state / f"{self.id}.{name}").read_bytes())
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((self.state / "routine.db").read_bytes())
            db.row_factory = sqlite3.Row
            slots = {row["slot"] if row["pair"] == self.id else f"{row['pair']} {row['slot']}": dict(row)
                     for row in db.execute("SELECT * FROM slots")}
        return self.plain({"slots": slots, "attempts": saved("attempts"), "report": saved("report"),
                           "requests": self.hub.read()["log"]})

    def plain(self, data):
        return json.loads(json.dumps(data).replace(self.id, ID).replace(self.version, VERSION))

    def trial(self, *steps, done=None):
        """[[step, how it ended, look], ...]: a look before the steps, and one after each, which runs in a new process.
        A step is (name, act, fault, ...). One that hung is the last. done holds the steps that were taken already."""
        done = done or [["before", None, self.look()]]
        for name, act, *faults in steps:
            done.append([name, self.plain(self.run(act, *faults)), self.look()])
            if done[-1][1] == ["hung"]:
                break
        return done

    def twice(self, where="lab"):
        """The two steps after most stretches."""
        return [("reconcile", lambda: self.reconcile(where))] * 2

    # When a failure comes, and what else can happen at a call

    def report(self):
        """The saved report of the attempt that is tried, or {}."""
        with contextlib.suppress(FileNotFoundError):
            saved = json.loads((self.state / f"{self.id}.report").read_bytes())
            return saved if saved["slot"] == pilot.slot(2) else {}
        return {}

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
        return routine.tick(self.state, self.id, pilot.at(day), ("lab", cleaner.github))

    def reconcile(self, where="lab"):
        return routine.reconcile(self.state, self.id, pilot.at(2, "18:05"), (where, cleaner.github))

    def resolve(self, disposition, evidence=PERSON):
        return routine.resolve(self.state, self.id, pilot.slot(2), disposition, evidence)

    def due(self, answer):
        """The attempt with a callback that gives this answer."""
        return routine.run_due(self.state, self.id, pilot.at(2), lambda *_: answer)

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
            ended.append(self.plain(land(pid, out)))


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
        look = self.lab.look()
        row = look["slots"].get(TWO, stored("started", hold=0))
        return {"within": within, "saved": self.lab.saved(), "claimed": self.lab.claimed(), "sent": self.lab.sent(),
                "begun": TWO in (look["attempts"] or {}), "answered": row["state"] != "started", "held": bool(row["hold"]),
                "next": THREE in look["slots"]}

    def later(self):
        """The steps after the stretch."""
        return self.lab.twice()

    def facts(self, end):
        return self.lab.trial(*self.later(), done=[["before", None, self.lab.before],
                                                   ["swept", self.lab.plain(end), self.lab.look()]])


class Tick(Stretch):
    """tick, from the stored intent to its end."""

    def begin(self, function, called):
        return (function, called) == ("routine.record", "_save")

    def act(self):
        return self.lab.tick()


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


class Resolution(Stretch):
    """resolve, in a new process."""

    def __init__(self, disposition, **more):
        super().__init__(**more)
        self.disposition = disposition

    def act(self):
        return self.lab.resolve(self.disposition)


class Next(Stretch):
    """tick at the next slot, while the slot before it is held."""

    def act(self):
        return self.lab.tick(3)

    def later(self):
        return [("tick again", self.act)]


def killed_at(function, called, when):
    def left(lab):
        lab.must(lab.run(lab.tick, (KILL, function, called, getattr(lab, when))), ("killed",))
    return left


before_the_send = killed_at("delivery.transport", "github", "saved")
with_the_process = killed_at("cleaner.github", "getresponse", "sent")
after_the_reply = killed_at("routine._attempt", "_save", "sent")
after_the_claims = killed_at("routine._attempt", "suppress", "claimed")


def after_a_whole_tick(lab):
    lab.run(lab.tick)


# The judge. The table gives whole ends: first what was there at the start, and then for each step how it ended and all that
# differs from the look just before it.

def step(told, writes=0, requests=(), cut=False, **changes):
    """One step of an end. requests are the usual ones, and changes is what differs from the look before it."""
    return {"told": told, "writes": writes, "requests": requests, "cut": cut, "changes": changes}


def differs(trial, end):
    """None when each step of the trial is as this end says, else the first difference: [step, what, got, wanted]. It is the
    only judge, and compares canonical JSON text, in which 1 is not true.

    Not compared:
    - the type and text of an exception, where the table says raised and gives no words: it is the injected error, or what
      the engine makes of it;
    - how many of its usual requests a step made when a failure or a refused check cut it short, because that is where it
      ended. One that is not usual, or out of its order, is refused, and the writes are counted;
    - what a list of issues showed, but for the one that a created needs: the lab answers that, not the engine.
    """
    def text(data):
        return json.dumps(data, sort_keys=True)

    before = {"slots": {}, "attempts": None, "report": None, "requests": []}
    for (name, told, look), want in zip(trial, end):
        changes, count = want["changes"], len(before["requests"])
        new = look["requests"][count:]
        made = [one[:4] for one in new]
        usual = [one for one in want["requests"] if want["writes"] or one[0] != "POST"]
        left = iter([text(one) for one in usual])
        if want["cut"] and all(text(one) in left for one in made):  # each one is there, after the one before it
            usual = made
        wanted = before | {"requests": before["requests"] + new} | changes
        for field in ("slots", "attempts"):  # one by one, beside those that stay
            if isinstance(changes.get(field), dict):
                wanted[field] = (before[field] or {}) | changes[field]
        for what, got, right in (("told", told[:1] if want["told"] == ["raised"] else told, want["told"]),
                                 ("writes", sum(one[0] != "GET" for one in made), want["writes"]),
                                 ("requests", made, usual), *((field, look[field], wanted[field]) for field in wanted)):
            if text(got) != text(right):
                return [name, what, got, right]
        # A created that no person said needs its own read in this step, after the send: one list, with exactly that issue.
        if any(row["state"] == "created" or row["resolution"] == "created" and row["evidence"] != PERSON
               for row in changes.get("slots", {}).values()) and not any(
                   one[0] == "GET" and one[3] is True and one[4] is True for one in new):
            return [name, "a created without its read", new, None]
        before = look
    return None if len(trial) == len(end) else ["all", "steps", len(trial), len(end)]


# The words of the table, as whole ends

ONE, TWO, THREE = (pilot.slot(day) for day in (1, 2, 3))
SAID = {"created": "the destination confirms the report", "reused": "the destination already had this report",
        "blocked": "the report was refused before anything was sent",
        "failed": "the check or the delivery failed and nothing was sent",
        "uncertain": "the report may exist; the slot is held until that is known"}
NOT_ALLOWED, OUTSIDE = "the rules do not allow this cleaner now", "the notes of this tool could land in an enrolled target"
UNREADABLE, TAKEN = "the record of the attempts is unreadable", "the name of the next note is taken"
SENT = {"created": "attempted", "uncertain": "attempted", "started": None, "missed": None}


def stored(state, day=2, words=None, **more):
    """The whole row of a slot. started, with no process inside, is what the table calls interrupted."""
    words = words or SAID.get(state)
    return {"pair": ID, "slot": pilot.slot(day), "state": state, "reason": f"simulated: {words}" if words else "",
            "hold": int(state in ("started", "uncertain")), "transmission": SENT.get(state, "not_sent"), "resolution": None,
            "evidence": None} | more


def resolved(row, disposition, evidence=PERSON):
    return row | {"state": row["state"].replace("started", "interrupted"), "hold": 0, "resolution": disposition,
                  "evidence": evidence}


def answer(row, **more):
    return ["returned", {field: row[field] for field in ("slot", "state", "reason")} | {"simulated": True} | more]


def refused(words):
    return ["raised", "Refused", words]


HOLDS, NONE_SAVED = refused(f"{ID} holds nothing"), refused(pilot.NO_REPORT)
NOT_KEPT = refused("the reply to this report could not be kept, so only a person can settle the slot")
RUNNING = refused(f"the attempt of {TWO} is still running")
RAISED, KILLED, NOTHING = ["raised"], ["killed"], ["returned", None]
UNKNOWN = ("uncertain", "uncertain")

RECORD = {"repo": f"github.com/{SLUG}", "level": "report", "version": VERSION, "evidence": True, "simulated": True}
UNPROVEN, LOCAL = RECORD | {"version": "unknown", "evidence": False}, RECORD | {"repo": "local/one", "evidence": False}
API, PAYLOAD = f"/repos/{SLUG}", {"title": pilot.TITLE, "body": BODY, "labels": [LABEL]}
START = step(None, slots={ONE: stored("noop", 1, "nothing to report")}, attempts={ONE: RECORD})
INTENT = {"slot": TWO, "destination": "lab", "expected": PAYLOAD | {"path": f"{API}/issues"}}


def lists(pages=1):
    return [["GET", f"{API}/issues?state=open&per_page=100&page={page}", None, True] for page in range(1, pages + 1)]


def before_a_send(pages=1, saved=False):
    return [["GET", path, None, saved] for path in (f"{API}/commits?per_page=1", *(one[1] for one in lists(pages)), API,
                                                    f"{API}/labels/{LABEL}")]


POST = ["POST", f"{API}/issues", PAYLOAD, True]


def claims(shape, number=2):
    """The saved report with what the reply said. None for a reply whose names could not be read."""
    names = {"id": 1000 + number, "node_id": f"I_abc{number}", "number": number,
             "url": f"https://api.github.com{API}/issues/{number}", "repository_url": f"https://api.github.com{API}",
             "html_url": f"https://github.com/{SLUG}/issues/{number}"}
    reply = shape and SHAPES[shape](names)
    return INTENT | {"transmission": "attempted", "claimed": shape and (
        {name: reply[name] for name in names if name in reply} if isinstance(reply, dict) else {})}


def reads(row, *outcomes, pages=1):
    """The steps of reconcile, each in a new process. An outcome is created, uncertain or a refusal."""
    steps = []
    for outcome in outcomes:
        if outcome in UNKNOWN + ("created",):
            url = f"https://github.com/{SLUG}/issues/2" if outcome == "created" else None
            row = resolved(row, "created", f"simulated: {url}") if url else row
            steps.append(step(answer(stored(outcome), url=url), requests=lists(pages), slots={TWO: row}))
        else:
            steps.append(step(outcome))
    return steps


def ticked(state, *outcomes, told=None, words=None, record=RECORD, report=None, writes=0, cut=False, pages=1):
    """tick, and then what reconcile gives."""
    row, sent = stored(state, words=words), [POST, *lists()] if writes or not cut else []
    return [START, step(told or answer(row), writes, [*before_a_send(pages), *sent], cut, slots={TWO: row}, report=report,
                        **({"attempts": {TWO: record}} if record else {})), *reads(row, *(outcomes or (HOLDS, HOLDS)))]


def retold(end, told=None, **changes):
    """The same end, but for what the caller got, or for these changes of its first step."""
    start, first, *rest = end
    return [start, first | {"told": told or first["told"], "changes": first["changes"] | changes}, *rest]


def left_by(end, **changes):
    """The start that the first step of this end leaves, but for these changes."""
    (start, first, *_), both = end, {}
    for field in ("slots", "attempts"):
        both[field] = start["changes"][field] | first["changes"].get(field, {})
    return first | {"told": None, "changes": first["changes"] | both | changes}


def said(shape, number=2, **more):
    """As the reply says."""
    ends = ("created",) if good(shape) else ("uncertain", *UNKNOWN)
    return ticked(*ends, writes=1, report=claims(shape, number), **more)


def later(shape):
    return ("created", HOLDS) if good(shape) else UNKNOWN


def first_of_all(end):
    """The same end on the first attempt of an id, which also records that the slot before it was missed."""
    return [step(None), *retold(end, slots={ONE: stored("missed", 1)} | end[1]["changes"]["slots"])[1:]]


def settled(disposition, row=None):
    """A person resolves the slot, and then it holds nothing."""
    return [step(NOTHING, slots={TWO: resolved(row or stored("started"), disposition)}), step(HOLDS), step(HOLDS)]


def refusing(state, words=None, record=RECORD, **more):
    """A check that says no: blocked or failed, free, 0 writes."""
    return ticked(state, words=words, record=record, cut=True, **more)


def interrupted(told, *outcomes, **more):
    return ticked("started", *(outcomes or (NONE_SAVED, NONE_SAVED)), told=told, cut=True, **more)


REUSED = ticked("reused")
REUSED[1]["requests"] = before_a_send()[:2]
UNSENT = left_by(interrupted(KILLED, report=INTENT))  # what a kill before the send leaves
LOST = left_by(interrupted(KILLED, writes=1, report=INTENT))  # and one before the reply is saved


def claimed(shape):
    """What a kill leaves once the reply is saved."""
    return left_by(interrupted(KILLED, writes=1, report=claims(shape)))


def used_up(row, **more):
    """tick at the slot after, which stores this row, and once more."""
    return [step(answer(row), slots={THREE: row}, **more), step(NOTHING)]


NEXT = used_up(stored("blocked", 3, "an earlier slot is unresolved"))  # with no request at all


# The table of the loops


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
    """The run goes on as one of a local folder, with no evidence, and is blocked because that has no place on GitHub. At the
    two calls after the handler, it is blocked before it is on record, as at any other call."""
    return "repo_name" in note["within"] and call[1] not in ("fullmatch", "lower") and how is cleaner.Occupied


def free(call, note, how):
    """True for an error that answers no check, or says what is so. The end is then the one without a failure."""
    function, called, _ = call
    if how == KILL:
        return False
    return ((function, called) == ("routine._opened", "flock") and how in (OSError, FileNotFoundError)  # F1
            or (function, called) == ("cleaner.github", "close")  # F2
            or function in ("routine._write", "routine._save") and called == "unlink" and how is FileNotFoundError  # F3
            or "_live" in note["within"] and how is FileNotFoundError)  # F4: the attempt is dead in every loop


# On the first attempt of all there is no record and no ledger, so a missing-file error at the look for one says what is so:
# without a failure these very looks raise it. The amendment of row Q1 wants them to end as without a failure.
TRULY_ABSENT = {("routine._attempts", "stat"), ("routine._absent", "stat"), ("routine._notes", "_name"),
                ("routine._name", "getpid"), ("routine._notes", "own_ledger"), ("cleaner.own_ledger", "open")}

ERRORS = {"T1": lambda _: refusing("blocked"),
          "T4": lambda _: ticked("uncertain", *UNKNOWN, report=claims("lost")),
          "T6": lambda _: said("lost"),
          "T8": lambda _: ticked("uncertain", *UNKNOWN, writes=1, report=claims(None)),
          "T10": lambda _: ticked("uncertain", NONE_SAVED, NONE_SAVED, writes=1, cut=True),
          "T12c": lambda shape: interrupted(RAISED, *later(shape), writes=1, report=claims(shape)),
          **dict.fromkeys(("T7", "T9", "T12b"), said),
          **dict.fromkeys(("T10b", "T12a"), lambda shape: ticked("uncertain", *later(shape), writes=1, report=claims(shape),
                                                                 cut=True))}


def kills(note, shape):
    """Rows T2, T3, T5, T11 and T13."""
    if note["claimed"]:
        return interrupted(KILLED, *later(shape), writes=1, report=claims(shape))
    if note["sent"]:
        return interrupted(KILLED, "created", HOLDS, writes=1, report=INTENT)  # limit 1 when the reply named another issue
    return interrupted(KILLED, *UNKNOWN, report=INTENT) if note["saved"] else interrupted(KILLED)


def refusals(call, note, how):
    """Every end of a failure in the checks before a send. The record of this attempt is there once it was saved."""
    if how == KILL:  # Q3
        return [interrupted(KILLED, record=RECORD if note["begun"] else None)]
    if unnamed(call, note, how):
        return [refusing("blocked", record=LOCAL)]
    return [end for record in ([RECORD] if note["begun"] else [None, RECORD]) for end in (
        refusing("failed", record=record), interrupted(RAISED, record=record),
        *(refusing("blocked", words, record) for words in (None, NOT_ALLOWED, OUTSIDE, UNREADABLE, TAKEN)))]


def stands(whole, how):
    """What the caller may get once the end is stored."""
    return [retold(whole, KILLED)] if how == KILL else [retold(whole, RAISED), whole]


class Loops(unittest.TestCase):
    """One trial per call and failure. The names of the tests hold the rows of the frozen table."""
    maxDiff = None

    def compare(self, make, whole, ends, absent=lambda *_: False):
        """whole is the end without a failure, and so that of each free error, in every loop. ends(call, note, how) lists
        those that the table allows for any other failure. Returns the calls."""
        calls, found, trials = sweep(make)
        self.assertIsNone(differs(found, whole))
        wrong = []
        for number, how, trial in trials:
            call, note = calls[number]
            if free(call, note, how) or absent(call, note, how):
                allowed = [whole]
            elif unversioned(call, note, how):
                allowed = [retold(whole, attempts={TWO: UNPROVEN})]
            else:
                allowed = ends(call, note, how)
            if all(differs(trial, end) for end in allowed):
                wrong.append((number, call, getattr(how, "__name__", how), [differs(trial, end) for end in allowed]))
        self.assertEqual(wrong[:5], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")
        return calls

    def ticks(self, shape):
        def ends(call, note, how):
            if moment(call, note) == "T14":
                return stands(said(shape), how)
            return [kills(note, shape) if how == KILL else ERRORS[moment(call, note)](shape)]
        calls = self.compare(lambda: Tick(shape), said(shape), ends)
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

    def reads(self, shape, left, start, *held):
        """R1 to R3. held is what the next two calls of reconcile give while the slot is held."""
        row = start["changes"]["slots"][TWO]
        whole = [start, *reads(row, *held, held[1])]

        def ends(call, note, how):
            if not note["held"]:  # after the put
                return stands(whole, how)
            told = KILLED if how == KILL else answer(stored("uncertain"), url=None) if confirming(call, note) else RAISED
            return [[start, step(told, requests=lists(), cut=True), *reads(row, *held)]]
        calls = self.compare(lambda: Read(shape, left), whole, ends)
        self.assertEqual(any(not note["held"] for _, note in calls), held[0] == "created")

    def test_r1_the_reply_was_lost_with_the_process(self):
        for shape in FOUR:
            with self.subTest(shape):
                self.reads(shape, after_the_reply, LOST, "created", HOLDS)  # limit 1 when the reply named another issue

    def test_r2_nothing_was_sent(self):
        self.reads("agreeing", before_the_send, UNSENT, *UNKNOWN)

    def test_r3_the_claims_were_saved(self):
        for shape in FOUR:
            with self.subTest(shape):
                self.reads(shape, after_the_claims, claimed(shape), *later(shape))
        for shape in ("contradictory", "partial"):
            with self.subTest(shape, left="a whole tick"):
                self.reads(shape, after_a_whole_tick, left_by(said(shape)), *later(shape))

    def test_r5_a_person_resolves_it(self):
        for shape in FOUR:
            for disposition in ("created", "failed"):
                with self.subTest(shape, disposition=disposition):
                    whole = [claimed(shape), *settled(disposition)]

                    def ends(call, note, how):
                        held = [step(KILLED if how == KILL else RAISED), *reads(stored("started"), *later(shape))]
                        return [[whole[0], *held]] if note["held"] else stands(whole, how)
                    self.compare(lambda: Resolution(disposition, shape=shape, left=after_the_claims), whole, ends)

    def test_r6_the_next_slot(self):
        for shape in FOUR:
            whole = [claimed(shape), *NEXT]
            late = [claimed(shape), step(KILLED), NEXT[0]]  # not recorded, and blocked at the next call

            def ends(call, note, how):
                return stands(whole, how) if note["next"] else [late] if how == KILL else [retold(late, RAISED), whole]
            with self.subTest(shape):
                self.compare(lambda: Next(shape=shape, left=after_the_claims), whole, ends)

    def checks(self, first):
        def absent(call, note, how):
            if not first or how is not FileNotFoundError or call[:2] not in TRULY_ABSENT:
                return False
            return call[0] != "routine._name" or note["within"][1] == "_notes"

        there = first_of_all if first else lambda end: end
        self.compare(lambda: Checks(real=True, first=first), there(said("agreeing")),
                     lambda *failure: [there(end) for end in refusals(*failure)], absent)

    def test_q1_to_q3_the_checks_before_a_send(self):
        self.checks(first=False)

    def test_q1_to_q3_the_checks_before_the_first_send_of_all(self):
        self.checks(first=True)

    def test_q4_the_destination_already_has_this_report(self):
        self.compare(lambda: Checks(to_the_intent=False, left=Lab.identical), REUSED, lambda call, note, how: (
            stands(REUSED, how) if note["answered"] else [REUSED, *refusals(call, note, how)]))

    def test_z1_the_exits_do_not_depend_on_a_leftover(self):
        def exits(leftover):
            with contextlib.closing(Tick()) as stage:
                if leftover:
                    for name in ("routine.new", f"{stage.lab.id}.attempts.new", f"{stage.lab.id}.report.new"):
                        (stage.lab.state / name).write_text("{", encoding="utf-8")
                stage.begin = lambda *_: True
                (ended, calls) = apart(lambda: record(stage), stage.out)[1]
                self.assertEqual(ended["state"], "created")
                return Counter(function for (function, called, _), _ in calls if called == "__exit__")
        without = exits(leftover=False)
        self.assertGreater(without["routine._save"], 0)
        self.assertEqual(exits(leftover=True), without)

    def test_z2_a_real_connection_fails_its_trial(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(AssertionError, "real connection"):
            apart(lambda: socket.socket().connect(("192.0.2.1", 9)), f"{folder}/out")


# The named rows. Each gives its trials as plain data. A fixture that breaks raises, or differs from the start in the table.

ROWS = {}  # id: (what gives its trials, the end of each in the table)


def row(id, *ends):
    def add(function):
        ROWS[id] = function, ends
        return function
    return add


def fault(how, function, called, when=None):
    """For with_faults, once there is a lab. how may name something that the lab does at that call."""
    return lambda lab: (getattr(lab, how) if isinstance(how, str) and how != KILL else how, function, called,
                        *([getattr(lab, when)] if when else []))


def ticks(id, end, *faults, shape="agreeing", then=None, **more):
    """A named row that is one tick of a fresh lab, and then what is left, after then(lab) when given."""
    @row(id, end)
    def run():
        with contextlib.closing(Lab(shape, **more)) as lab:
            trial = lab.trial(("tick", lab.tick, *(fault(lab) for fault in faults)))
            if then:
                then(lab)
            return [lab.trial(*lab.twice(), done=trial)]


CREATED, UNCERTAIN = said("agreeing"), said("contradictory")
ticks("W1", CREATED)
ticks("W2", UNCERTAIN, shape="contradictory")
ticks("W3", said("partial"), shape="partial")
ticks("W4", said("partial agreeing"), shape="partial agreeing")
ticks("W4 nameless", said("nameless"), shape="nameless")
ticks("W5", said("non-object"), shape="non-object")
ticks("W6", said("lost"), shape="lost")
ticks("H3", first_of_all(CREATED), first=True)

REPORT_PUT, ANSWER_PUT = ("routine._save", "replace"), ("routine._write", "replace")
ticks("N1", ERRORS["T8"]("contradictory"), fault(OSError, "delivery.transport", "isinstance", "sent"), shape="contradictory")
ticks("N2", UNCERTAIN, fault(OSError, "cleaner.github", "close", "sent"), shape="contradictory")
ticks("N3", ERRORS["T1"]("agreeing"), fault("nothing", "routine.record", "_save"), fault(OSError, *REPORT_PUT))
ticks("N4", ERRORS["T10"]("agreeing"), fault(OSError, *REPORT_PUT, "sent"))
ticks("N5", ERRORS["T10b"]("agreeing"), fault(OSError, "routine._save", "fsync", "claimed"))
ticks("N6", ERRORS["T12c"]("contradictory"), fault(OSError, *ANSWER_PUT, "sent"), shape="contradictory")
ticks("N14", UNCERTAIN, fault(cleaner.Occupied, "cleaner.run_one", "dumps", "sent"), shape="contradictory")
ticks("N15", ERRORS["T12a"]("non-object"), fault(OSError, "delivery.listed", "<lambda>", "sent"), shape="non-object")
ticks("N7", interrupted(KILLED, "created", HOLDS, writes=1, report=INTENT), fault(KILL, "routine._attempt", "_save", "sent"),
      shape="contradictory")
ticks("N8", interrupted(KILLED, "created", HOLDS, report=INTENT), fault(KILL, "delivery.transport", "github", "saved"),
      then=Lab.identical)
ticks("N9", ticked("uncertain", "created", HOLDS, report=claims("lost")),
      fault(OSError, "cleaner.github", "request", "saved"), then=Lab.identical)
ticks("N10", ticked("created", report=claims("lost")), fault(OSError, "cleaner.github", "request", "saved"),
      fault("identical", "delivery.reconcile", "listed"))
ticks("N11", interrupted(RAISED), fault(OSError, "routine._save", "fsync", "saved"), fault(OSError, *ANSWER_PUT),
      then=Lab.identical)
ticks("N12", interrupted(RAISED, writes=1), fault(OSError, *REPORT_PUT, "sent"), fault(OSError, *ANSWER_PUT),
      shape="contradictory")
ticks("N13", ticked("uncertain", NOT_KEPT, NOT_KEPT, writes=1, report=INTENT, cut=True),
      fault(OSError, *REPORT_PUT, "sent"), fault(OSError, "routine._attempt", "unlink"), shape="contradictory")


# The checks before a send


def checks(id, end, *variants, faults=()):
    """Each variant changes a fresh lab before its tick. All of them end the same."""
    variants = variants or (lambda lab: None,)

    @row(id, *[end] * len(variants))
    def run():
        trials = []
        for change in variants:
            with contextlib.closing(Lab()) as lab:
                change(lab)
                trials.append(lab.trial(("tick", lab.tick, *(fault(lab) for fault in faults)), *lab.twice()))
        return trials


BLOCKED, FAILED = refusing("blocked"), refusing("failed")
NO_NOTES = refusing("blocked", OUTSIDE, None)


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
checks("K1", [step(None, slots=START["changes"]["slots"], attempts=[]), *refusing("blocked", UNREADABLE, None)[1:]],
       lambda lab: (lab.state / f"{lab.id}.attempts").write_text("[]", encoding="utf-8"))
checks("K2", refusing("blocked", NOT_ALLOWED, None), rules_change(enabled="false", more=MORE),
       rules_change("propose", more="outputs = { issue = 1 }\n"), rules_change(more="outputs = { issue = 0 }\n"),
       faults=[fault("change_rules", "routine._attempt", "_attempts")])
checks("K3", NO_NOTES, runs_in_a_target, linked_ledger)
checks("K4", refusing("blocked", TAKEN), note_taken)
checks("K5", FAILED, patched(cleaner, "run_cases", lambda name: [("a", ["x"], [])]))
checks("K6", FAILED, uncommitted)
checks("K7", FAILED, patched(cleaner, "detect", refuses))
checks("K8", FAILED, stuck)
checks("K9", refusing("failed", record=None), patched(cleaner, "version", lambda: "bogus"))
checks("K9b", said("agreeing", record=UNPROVEN), patched(cleaner, "version", lambda: "unknown"))
checks("K10", refusing("blocked", record=RECORD | {"repo": f"gitlab.com/{SLUG}"}),
       lambda lab: lab.git(lab.repo, "remote", "set-url", "origin", "https://gitlab.com/team/one.git"))
checks("K11", BLOCKED, token(""), token("two words"))
checks("K12", BLOCKED, lambda lab: lab.found.append("x" * cleaner.ISSUE_LIMIT))
checks("K13", FAILED, answers("/commits", lambda _: {}), answers("/commits", lambda _: [{}]))
checks("K14", BLOCKED, answers("/commits", lambda _: [{"sha": "f" * 40}]))
checks("K15", FAILED, answers("/issues", lambda _: {}), there(number=None), there(title=7))
checks("K16", refusing("failed", pages=2), repeating)
checks("K17", BLOCKED, there(pilot.BODY), there(f"Another note.\n\n{pilot.BODY}"))
checks("K18", FAILED, there(labels=()))
checks("K19", REUSED, there(), there(BODY.replace("\n", "\r\n")))
checks("K20", said("agreeing", number=3), there(pull_request={}), there(title="Another title"), there(BODY + "s"))
checks("K21", BLOCKED, answers("", lambda _: {"permissions": {"push": False}}), answers("", lambda _: {}))
checks("K22", BLOCKED, answers(f"/labels/{LABEL}", lambda _: {"name": "another", "archived_at": None}),
       answers(f"/labels/{LABEL}", lambda answer: answer | {"archived_at": "2026-12-01T00:00:00Z"}))
checks("K24", interrupted(RAISED, record=None), faults=[fault(FileNotFoundError, "routine._attempts", "stat")])
checks("K25", NO_NOTES, linked_ledger, faults=[fault(FileNotFoundError, "routine._notes", "own_ledger")])
checks("K25 opening", NO_NOTES, linked_ledger, faults=[fault(FileNotFoundError, "cleaner.own_ledger", "open")])
checks("K25b", CREATED, unlistable)


@row("K23", [START, step(["returned", ["sent", "refused"]], 1,
                         [["POST", f"{API}/issues", {"title": "x", "body": "x"}, False]])])
def a_second_send():
    with contextlib.closing(Lab()) as lab:
        transport = delivery.recording(cleaner.github, lambda _: None)

        def send():
            try:
                transport("POST", f"/repos/{SLUG}/issues", pilot.TOKEN, {"title": "x", "body": "x"})
                return "sent"
            except cleaner.Refused:
                return "refused"
        return [lab.trial(("two sends", lambda: [send(), send()]))]


# A reply that was lost with the process. Then the destination or the record changes, and reconcile reads it.


def reading(id, outcome, *variants, where="lab", start=LOST, **more):
    """Each variant changes the lab. outcome is what the table says of reconcile, and more is for reads."""
    then = HOLDS if outcome == "created" else outcome

    @row(id, *[[start, *reads(stored("started"), outcome, then, **more)]] * len(variants))
    def run():
        trials = []
        for change in variants:
            with contextlib.closing(Lab()) as lab:
                with_the_process(lab)
                change(lab)
                trials.append(lab.trial(*lab.twice(where)))
        return trials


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
reading("L11", "uncertain", second_page(lambda mine: {}), pages=2)
reading("L12", "uncertain", beside(title=7))
reading("L13", "uncertain", second_page(lambda mine: [mine | {"body": "edited"}]), pages=2)
reading("L14", "uncertain", repeating, pages=2)
reading("L15", "uncertain", recorded(transmission="not_sent", claimed={}), pages=0,
        start=left_by([START, LOST], report=INTENT | {"transmission": "not_sent", "claimed": {}}))
reading("L16", NONE_SAVED, recorded(slot=ONE), start=left_by([START, LOST], report=INTENT | {"slot": ONE}))
reading("L17", refused("the report of this slot was for another destination"), lambda lab: None, where="elsewhere")
reading("L18", "uncertain", beside(title="x", number=None))


# Holds, resolutions, and two processes at once


def third(left, shape):
    """The tick at the next slot, and once more."""
    with contextlib.closing(Lab(shape)) as lab:
        left(lab)
        return lab.trial(*[("tick", lambda: lab.tick(3))] * 2)


@row("H1", [left_by(UNCERTAIN), *NEXT], [claimed("agreeing"), *NEXT])
def the_slot_after_a_hold():
    return [third(after_a_whole_tick, "contradictory"), third(after_the_claims, "agreeing")]


@row("H2", [left_by(CREATED), *used_up(stored("reused", 3), requests=before_a_send(saved=True)[:2],
                                      attempts={THREE: RECORD})])
def the_slot_after_a_confirmed_report():
    return [third(after_a_whole_tick, "agreeing")]


def meanwhile(act, *faults):
    """act(lab) while a second process is inside the send, and then how that attempt ends."""
    with contextlib.closing(Lab()) as lab:
        with lab.inside_the_send() as sender:
            trial = lab.trial(("meanwhile", lambda: act(lab), *faults))
        return lab.trial(*lab.twice(), done=[*trial, ["the attempt", sender[0], lab.look()]])


MEANWHILE = [UNSENT, step(RUNNING), CREATED[1] | {"requests": [POST, *lists()]}, *CREATED[2:]]
RESOLVED = [claimed("agreeing"), *settled("failed")]


@row("H5", MEANWHILE)
def reconcile_during_the_send():
    return [meanwhile(Lab.reconcile)]


def fail_it(lab):
    return lab.resolve("failed")


@row("H6", MEANWHILE)
def resolve_during_the_send():
    return [meanwhile(fail_it)]


def resolving(left, *steps, shape="agreeing", faults=()):
    """Each step is what resolve gets: a disposition, or evidence too."""
    with contextlib.closing(Lab(shape)) as lab:
        left(lab)
        return lab.trial(*(("resolve", lambda step=step: lab.resolve(*step), *faults) for step in steps), *lab.twice())


@row("H14", MEANWHILE, RESOLVED, RESOLVED)
def resolve_with_one_missing_file_error_at_the_lock():
    def no_lock(lab):
        after_the_claims(lab)
        (lab.state / f"{lab.id}.lock").unlink()
    missing = FileNotFoundError, "routine._live", "_opened"
    return [meanwhile(fail_it, missing),
            *(resolving(left, ["failed"], faults=[missing]) for left in (after_the_claims, no_lock))]


@row("H7", RESOLVED)
def resolve_after_an_interruption():
    return [resolving(after_the_claims, ["failed"])]


@row("H8", [left_by(CREATED), step(refused(f"{TWO} holds nothing for {ID}")), step(HOLDS), step(HOLDS)])
def resolve_a_free_slot():
    return [resolving(after_a_whole_tick, ["failed"])]


def answered(disposition, transmission):
    def left(lab):
        lab.run(lambda: lab.due({"disposition": disposition, "transmission": transmission}))
    return left


def bare(disposition, transmission):
    """A held slot whose callback gave no reason."""
    return stored(disposition, reason="", hold=1, transmission=transmission)


@row("H9", [left_by([START, step(None, slots={TWO: bare("blocked", "attempted")})]),
            step(refused("a refused or failed check can only be acknowledged as blocked")),
            *settled("blocked", bare("blocked", "attempted"))])
def resolve_a_refusal():
    return [resolving(answered("blocked", "attempted"), ["created"], ["blocked"])]


@row("H10", [left_by([START, step(None, slots={TWO: bare("uncertain", "not_sent")})]),
             step(refused(f"the attempt of {TWO} sent nothing, so it created nothing")),
             step(NONE_SAVED), step(NONE_SAVED)])
def resolve_as_created_what_sent_nothing():
    return [resolving(answered("uncertain", "not_sent"), ["created"])]


@row("H13", [left_by(UNCERTAIN),
             step(refused("'uncertain' settles nothing; a resolution is a disposition other than uncertain")),
             step(refused("a resolution needs evidence of what happened")), *reads(stored("uncertain"), *UNKNOWN)])
def resolve_without_an_answer():
    return [resolving(after_a_whole_tick, ["uncertain"], ["created", " "], shape="contradictory")]


@row("H11", interrupted(RAISED, record=None))
def an_answer_that_contradicts_itself():
    with contextlib.closing(Lab()) as lab:
        contradiction = {"disposition": "created", "transmission": "not_sent"}
        return [lab.trial(("run_due", lambda: lab.due(contradiction)), *lab.twice())]


class Rows(unittest.TestCase):
    """One test for each named row."""
    maxDiff = None


def off(id, trials):
    """How the trials of a row differ from the table, one entry for each that does."""
    ends = ROWS[id][1]
    assert len(trials) == len(ends), f"{len(trials)} trials for {len(ends)} ends"
    return [wrong for trial, end in zip(trials, ends) if (wrong := differs(trial, end))]


def _test(id):
    return lambda self: self.assertEqual(off(id, ROWS[id][0]()), [])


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
        """The trials of the row in a copy of the tool that has this instead of the text."""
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
                    self.assertTrue(wrong := off(GUARDS[guard][3], trial.result()))
                    self.assertNotIn("before", [step for step, *_ in wrong], "a broken fixture")
                    # Only pages without an end may hang. Any other trial that did shows nothing of its guard.
                    self.assertEqual("hung" in json.dumps(trial.result()), guard == "G25")

    def test_guard_trial_without_a_change_ends_as_the_table_says(self):
        self.assertEqual(off("N6", self.without("routine.py", "import contextlib\n", "import contextlib\n", "N6")), [])


if __name__ == "__main__":
    if sys.argv[1:2] == ["row"]:
        print(json.dumps(ROWS[sys.argv[2]][0]()))
    else:
        unittest.main()
