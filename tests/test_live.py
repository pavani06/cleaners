"""A scheduled run as the clock makes it, on a disposable home: how each slot ends, and all that it leaves.

A lab tool on synthetic data: a real detector, commits and processes, a make-believe GitHub and a given clock. No request
leaves the machine. Every row goes through Host.left, the one look: it runs an act in a process of its own and gives back all
that the act left, as plain data. A row compares it whole with the look before the act and what the row's end changes in it.

The home is laid out as the clock has it. Its own steps, the refresh of the copy among them, are Host.refresh here.
"""
import contextlib
import copy
import http.client
import json
import os
import pathlib
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
import warnings
from datetime import datetime
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_sweep as sweeping  # noqa: E402  needs Python 3.12, and skips this file before it
import test_pilot as pilot  # noqa: E402
import cleaner  # noqa: E402
import inputs  # noqa: E402
import routine  # noqa: E402

KILL, SLUG = sweeping.KILL, "team/one"
API = f"/repos/{SLUG}"
SAID = sweeping.SAID | {"noop": "nothing to report", "local_only": "the findings are in the local notes"}
LATE = "the minute ended before the start"
# What a tip has for each cleaner without a finding and with one, the finding, and the planted cases.
WORK = {"docs-refs": ({"README.md": pilot.CLEAN}, {"README.md": pilot.BROKEN}, pilot.FINDING,
                      list(cleaner.load_cases(cleaner.load_card("docs-refs")))),
        "look": ({"a.md": "fine\n"}, {"a.md": "bad\n"}, "a.md: bad", ["a", "b"])}


def moments(*times, day=2):
    """A clock that answers these in turn, and then the last one again and again."""
    left = [datetime.fromisoformat(f"2026-12-{day:02}T{time}+00:00") for time in times]
    return lambda: left.pop(0) if len(left) > 1 else left[0]


class Wire:
    """http.client's connection to the make-believe GitHub."""

    def __init__(self, host, answer):
        self.host, self.lab = host, answer

    def request(self, method, path, body, headers):
        self.method = method
        self.answer = self.lab.serve(method, path if self.host == "api.github.com" else self.host + path,
                                     headers["Authorization"].removeprefix("Bearer "), json.loads(body) if body else None)

    def getresponse(self):
        if self.answer is None:
            raise TimeoutError("no reply")
        self.status = 201 if self.method == "POST" else 200
        return self

    def read(self):
        return json.dumps(self.lab.came_back(self.answer)).encode()

    def close(self):
        pass


class Host(pilot.Base):
    """The fixture, not a test: a home with one pair, enrolled the day before at report with issue = 1, whose copy is at the
    tip. given: the destination is a function and not the real cleaner.github over a connection. rehearsal: the pair is none
    of the clock's, and tick runs it."""

    def __init__(self, broken=True, given=False, name="docs-refs", level="report", at="18:00", rehearsal=False):
        super().__init__()
        self.given, self.name, self.level, self.at, self.rehearsal = given, name, level, at, rehearsal
        self.clean, self.broken, self.finding, self.cases = WORK[name]
        self.finds = broken
        self.mark = "simulated: " if given else ""
        self.title = f"Cleaner {name}: findings"
        self.body = f"The cleaner `{name}` found 1:\n\n    {self.finding}"
        self.words = {}  # what plain writes for a value that each home has of its own
        # What the destination does with a write: makes the issue or not, answers reply(issue), then changes something. It can
        # also raise, before or after the request reached it.
        self.makes, self.reply, self.then, self.breaks = True, lambda made: made, lambda: None, None
        self.day = 2
        self.setUp()
        self.home, self.book = self.folder / "home", self.folder / "book"  # book: what the fixture keeps, in no look
        for folder in (self.home / "engine", self.home / "state", self.book, self.folder / "person"):
            folder.mkdir(parents=True)
        self.tool = self.tool.rename(self.home / "engine" / self.version)
        self.use(self.tool)
        self.planted = cleaner.load_card(name)["cases"]
        (self.tool / "runs").mkdir()
        (self.tool / "runs/ledger.jsonl").touch()
        self.hub.file = self.hub.file.rename(self.book / "hub.json")
        self.hub.change(log=[])
        (self.folder / "person/notes.txt").write_text("private", encoding="utf-8")
        (self.folder / "aim").write_text("untouched", encoding="utf-8")
        self.out, self.starts = self.book / "out", self.book / "detectors"
        self.starts.touch()
        self.patch(mock.patch.object(cleaner, "github", sweeping.GITHUB))
        self.patch(mock.patch.object(http.client, "HTTPSConnection", lambda host, timeout: Wire(host, self)))
        self.patch(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "GH_TOKEN": pilot.TOKEN,
                                                "HOME": str(self.folder / "person")}, clear=True))
        self.patch(mock.patch.object(cleaner, "detect", self.watched(cleaner.detect)))
        self.remote = self.repo  # its folder stands for GitHub's side
        minute, hour = int(at[3:]), int(at[:2])
        self.schedule = f"{minute} {hour} * * *"
        self.commit(self.remote, {".cleaners.toml": self.rules(level, name=name, schedule=self.schedule)})
        self.advance(self.broken if broken else self.clean, "<tip>")
        self.copy = self.home / "pairs" / name / SLUG / self.version
        self.copy.parent.mkdir(parents=True)
        self.git(self.folder, "clone", "-q", str(self.remote), str(self.copy))
        self.git(self.copy, "remote", "set-url", "origin", f"https://github.com/{SLUG}.git")
        self.refresh()
        self.state = self.home / "state" / self.version
        self.id = routine.enroll(self.state, self.copy, name, self.schedule, pilot.at(1, "18:30"))
        if not rehearsal:
            with routine._state(self.state) as folder, routine._write(folder) as db:
                db.execute("INSERT INTO clocks VALUES (?, ?, ?)", (self.id, SLUG, "0" * 64))
        self.words |= {self.id: "<id>", self.version: "<version>", str(self.folder): "<root>"}
        self.still = {"remote": self.refs(), "copy": self.copied()}

    def close(self):
        assert self.doCleanups(), "the home did not close"

    def advance(self, files, word):
        """A push to the default branch. word is what plain writes for the commit."""
        self.commit(self.remote, files)
        self.words[self.git(self.remote, "rev-parse", "HEAD")] = word

    def refresh(self):
        """What the clock does before a run: the copy goes to the default branch's tip."""
        self.git(self.copy, "fetch", "-q", "--no-tags", str(self.remote), "+HEAD:refs/cleaners/next")
        self.git(self.copy, "checkout", "-q", "--detach", "--force", "refs/cleaners/next")
        self.git(self.copy, "update-ref", "refs/cleaners/tip", "refs/cleaners/next")

    # The destination

    def saved(self):
        with contextlib.suppress(FileNotFoundError):
            return json.loads((self.state / f"{self.id}.report").read_bytes())["slot"] == self.slot()
        return False

    def serve(self, method, address, token, payload):
        """Answer one request that got here, or None for a reply that is lost."""
        writes = method != "GET"
        if writes and self.breaks == "before":
            self.then()
            raise OSError("broken before the request got there")
        verdict = "right" if token == pilot.TOKEN else "another" if token else "none"
        self.hub.change(log=self.hub.read()["log"] + [[method, address, payload, verdict, self.saved(), None]])
        if not writes:
            return self.hub(method, address, pilot.TOKEN)
        answer = self.reply(self.hub.add(SLUG, payload["title"], payload["body"])) if self.makes else None
        self.then()
        if self.breaks == "after":
            raise OSError("broken after the request got there")
        return answer

    def came_back(self, answer):
        *earlier, last = self.hub.read()["log"]
        self.hub.change(log=[*earlier, [*last[:5], answer]])
        return answer

    def function(self, method, path, token, payload=None, sent=None):
        """The given destination. It says that a write went out as cleaner.github does."""
        try:
            answer = self.serve(method, path, token, payload)
        except OSError as error:
            raise cleaner.Undelivered(str(error)) from None
        if sent:
            sent()
        if answer is None:
            raise cleaner.Undelivered("no reply")
        return self.came_back(answer)

    def issue(self, number=1, **fields):
        """The issue that the destination makes of this report."""
        api = f"https://api.github.com{API}"
        return {"id": 1000 + number, "node_id": f"I_abc{number}", "number": number, "title": self.title, "body": self.body,
                "state": "open", "labels": [], "url": f"{api}/issues/{number}", "repository_url": api,
                "html_url": f"https://github.com/{SLUG}/issues/{number}"} | fields

    def there(self, *issues):
        """These are the open issues, the oldest first."""
        self.hub.change(issues={SLUG: list(issues)})

    # The acts

    def slot(self, day=None):
        return f"2026-12-{day or self.day:02}T{self.at}:00+00:00"

    def destination(self):
        return ("lab", self.function) if self.given else None

    def run(self, day=2, clock=None, *faults):
        """The act of one scheduled run, with these faults, as test_sweep's with_faults takes them."""
        self.day = day
        clock = clock or moments(f"{self.at}:30", day=day)
        return lambda: sweeping.Lab.with_faults(self, lambda: routine.scheduled(
            self.state, self.id, clock, self.version, True, self.destination()), faults)

    def settle(self):
        """The act of `clock settle` in the slot's day."""
        return lambda: routine.reconcile(self.state, self.id, pilot.at(self.day, "18:15"), self.destination())

    def resolve(self, disposition):
        return lambda: routine.resolve(self.state, self.id, self.slot(), disposition, "a person looked")

    def watched(self, detect):
        def watched(name, folder, paths):
            found, target = pathlib.Path(folder, cleaner.INPUT_FOLDER, "github.json"), cleaner.RULES in paths
            case = "the target" if target else next(
                case for case, content in self.planted.items() if content["files"] == {
                    path: pathlib.Path(folder, path).read_text(encoding="utf-8") for path in paths})
            with open(self.starts, "a", encoding="utf-8") as file:
                file.write(json.dumps([name, case, "caged" if getattr(cleaner, "CAGED", False) else "not caged",
                                       found.read_text(encoding="utf-8") if found.exists() else None]) + "\n")
            return detect(name, folder, paths)
        watched.__name__ = "detect"
        return watched

    # The one look

    def left(self, act):
        """All that act leaves, run in a process of its own."""
        return self.look(sweeping.apart(lambda: self.apart(act), self.out))

    def apart(self, act):
        """act in a session of its own, so that what it leaves running is found, with its output in files."""
        os.setsid()
        (self.book / "session").write_text(str(os.getpid()), encoding="utf-8")
        for number, name in ((1, "stdout"), (2, "stderr")):
            handle = os.open(self.book / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.dup2(handle, number)
            os.close(handle)
        with open(1, "w", encoding="utf-8", closefd=False) as out, open(2, "w", encoding="utf-8", closefd=False) as err, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return act()

    def look(self, end=None):
        """Not in it: the times of files, ledger lines and note names, the fraction of a began, a folder's birth identity, what
        is in a database's or a private record's leftover, git's own files, and a tmp folder that a killed run leaves. An
        error is known by its type."""
        def lines(name):
            file = self.book / name
            return file.read_text(encoding="utf-8").splitlines() if end and file.exists() else []
        with contextlib.suppress(FileNotFoundError):
            self.still["copy"] = self.copied()
        return self.plain({"exit": end and list(end[:2]), "out": lines("stdout"), "err": lines("stderr"), **self.records(),
                           "remote": self.refs(), "copy": self.still["copy"], "files": self.files(),
                           "alive": self.alive() if end else 0})

    def plain(self, data):
        text = json.dumps(data)
        for value, word in self.words.items():
            text = text.replace(value, word)
        return json.loads(text)

    def records(self):
        """What a run records, at the destination and in the fixture's book too."""
        def saved(name):
            with contextlib.suppress(FileNotFoundError):
                return json.loads((self.state / f"{self.id}.{name}").read_bytes())
        with routine._state(self.state) as folder, contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((self.state / "routine.db").read_bytes())
            db.row_factory = sqlite3.Row
            for table in routine.NEWER:  # as the engine loads an older state
                db.execute(table)
            rows = {table: [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
                    for table in ("pairs", "clocks", "slots", "starts")}
            writes = {row["slot"]: routine._writes(folder, db, row["pair"], row["slot"]) for row in rows["starts"]}
        for row in rows["pairs"]:
            del row["folder"]
        for row in rows["starts"]:
            row["began"] = row["began"] and re.sub(r"\.\d+", "", row["began"])
        ledgers, notes = {}, {}
        for runs in (self.home / "engine").glob("*/runs"):
            ledgers[runs.parent.name] = [{key: value for key, value in json.loads(line).items() if key != "ts"} for line in
                                         (runs / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
            notes[runs.parent.name] = [[re.sub(r"^\d{8}T\d{12}-", "", file.name), file.read_text(encoding="utf-8")]
                                       for file in sorted(runs.glob("*.txt"))]
        return {"pairs": rows["pairs"], "clocks": rows["clocks"], "slots": {row["slot"]: row for row in rows["slots"]},
                "starts": {row["slot"]: row for row in rows["starts"]}, "writes": writes, "attempts": saved("attempts") or {},
                "report": saved("report"), "ledger": ledgers, "notes": notes, "requests": self.hub.read()["log"],
                "detectors": [json.loads(line) for line in self.starts.read_text(encoding="utf-8").splitlines()]}

    def refs(self):
        return self.git(self.remote, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()

    def copied(self):
        """HEAD, tip and next, every working file, and any lock file that git left."""
        return {"refs": self.git(self.copy, "rev-parse", "HEAD", "refs/cleaners/tip", "refs/cleaners/next").splitlines(),
                "files": {str(file.relative_to(self.copy)): file.read_text(encoding="utf-8")
                          for file in sorted(self.copy.rglob("*")) if file.is_file() and ".git" not in file.parts},
                "locks": [str(file.relative_to(self.copy)) for file in sorted((self.copy / ".git").rglob("*.lock"))]}

    def files(self):
        """Every other file, with its mode and its text. One that records or copied has read shows its mode alone."""
        found = {}
        for folder, folders, names in os.walk(self.folder):
            here = pathlib.Path(folder)
            folders[:] = [name for name in folders if name != ".git" and here / name not in (self.book, self.copy)
                          and not (here == self.state and name.startswith("tmp"))]
            for name in names:
                file = here / name
                read = here == self.state and not name.endswith(".lock") or here.name == "runs"
                name = re.sub(r"^\d{8}T\d{12}-", "", name) if here.name == "runs" else name
                found[str(here / name)] = [oct(stat.S_IMODE(file.stat().st_mode)),
                                           None if read else file.read_text(encoding="utf-8")]
        return found

    def alive(self):
        """How many processes of the act go on. One that only has to notice that the act is dead gets five seconds."""
        session, limit = (self.book / "session").read_text(encoding="utf-8"), time.monotonic() + 5
        while True:
            count = 0
            for file in pathlib.Path("/proc").glob("[0-9]*/stat"):
                with contextlib.suppress(OSError):
                    fields = file.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
                    count += fields[3] == session and fields[0] not in "ZX"
            if not count or time.monotonic() > limit:
                return count
            time.sleep(0.01)

    # What the table says

    def reads(self, *shown, saved=False):
        """The reads of the tip and of the lists that showed these issues, the newest first."""
        tip = [["GET", f"{API}/commits?per_page=1", None, "right", False, [{"sha": "<tip>"}]]]
        return ([] if saved else tip) + [["GET", f"{API}/issues?state=open&per_page=100&page=1", None, "right", saved,
                                          list(issues)] for issues in shown]

    def sent(self, before=(), reply=None, after=(), there=True):
        """The requests of a run that sent its report."""
        post = [["POST", f"{API}/issues", {"title": self.title, "body": self.body}, "right", True, reply]] if there else []
        return [*self.reads(before), *post, *self.reads(after, saved=True)]

    def report(self, reply=None, writes=1, answered=True):
        """The saved report. reply is what came back."""
        expected = {"path": f"{API}/issues", "title": self.title, "body": self.body}
        names = ("id", "node_id", "number", "url", "repository_url", "html_url")
        return {"slot": self.slot(), "destination": "lab" if self.given else "live", "expected": expected} | (
            {"transmission": "attempted", "claimed": {name: reply[name] for name in names if name in (reply or {})},
             "writes": writes} if answered else {})

    def ends(self, before, state, line=None, words=None, note=False, detectors=None, requests=(), report=None, record=True,
             start=None, told=None):
        """The look before, with what a run that ended like this changes. The words of the table are methods below. note is
        True, or the text of one that is there in part."""
        look, slot = copy.deepcopy(before), self.slot()
        sent = {"created": "attempted", "uncertain": "attempted", "started": None}.get(state, "not_sent")
        reason = "" if state == "started" else self.mark + (words or SAID[state])
        look |= {"exit": told or ["returned", {"slot": slot, "state": state, "reason": reason, "simulated": self.given}],
                 "out": [], "err": [], "alive": 0}
        look["slots"][slot] = {"pair": "<id>", "slot": slot, "state": state, "reason": reason, "transmission": sent,
                               "hold": int(state in ("started", "uncertain")), "resolution": None, "evidence": None}
        clocked = not self.rehearsal
        start = {"pair": "<id>", "slot": slot, "began": f"{slot[:17]}30+00:00", "revision": "<version>" if clocked else None,
                 "destination": ("simulated" if self.given else "live") if clocked else None, "at_tip": None, "writes": 0,
                 "allowed": int(self.level == "report"), "known_by": None} | (start or {})
        look["writes"][slot] = start.pop("proof", start["writes"])
        look["starts"][slot] = start
        repo = {"repo": f"github.com/{SLUG}", "level": self.level, "version": "<version>", "evidence": True}
        repo |= record if isinstance(record, dict) else {}
        added = {f"{self.id}.lock": ""}
        if record:
            look["attempts"][slot] = repo | {"simulated": self.given}
            added[f"{self.id}.attempts"] = None
        if report:
            look["report"] = report
            added[f"{self.id}.report"] = None
        for name, text in added.items():
            look["files"][f"<root>/home/state/<version>/{name.replace(self.id, '<id>')}"] = ["0o600", text]
        if note is not False:
            name = f"{'-'.join(repo['repo'].split('/')[-2:])}-{self.name}.txt"
            look["notes"]["<version>"].append([name, self.finding + "\n" if note is True else note])
            mode = oct(0o666 & ~self.umask())
            look["files"][f"<root>/home/engine/<version>/runs/{name}"] = [mode, None]
        if line:
            look["ledger"]["<version>"].append({"cleaner": self.name, "outcome": line, "cost_usd": 0} | repo)
        look["requests"] += requests
        look["detectors"] += self.detected() if detectors is None else detectors
        return look

    @staticmethod
    def umask():
        mask = os.umask(0)
        os.umask(mask)
        return mask

    def detected(self):
        """Each planted case and the target."""
        return [[self.name, case, "not caged", None] for case in (*self.cases, "the target")]

    def noop(self, before, at_tip=1, **more):
        return self.ends(before, "noop", "noop", start={"at_tip": at_tip} | more.pop("start", {}), **more)

    def created(self, before, shown=(), number=1, reply=..., line="reported", known="reply", writes=1, there=True, start=None,
                got=..., **more):
        """number is the new issue's. got is what came back when it is not the reply."""
        made = self.issue(number)
        reply = made if reply is ... else reply
        return self.ends(before, "created", line, note=True, report=self.report(reply, writes),
                         requests=self.sent(shown, reply if got is ... else got, [made, *shown], there),
                         start={"writes": writes, "known_by": known} | (start or {}), **more)

    def uncertain(self, before, line, reply, after, **more):
        return self.ends(before, "uncertain", line, note=True, report=self.report(reply), requests=self.sent((), reply, after),
                         start={"writes": 1}, **more)

    def refused(self, before, state, line, requests):
        return self.ends(before, state, line, note=True, requests=requests)

    def reused(self, before, *shown):
        return self.ends(before, "reused", "reported", note=True, requests=self.reads(shown))

    def not_started(self, before, words="an earlier slot is unresolved"):
        """The day after a held slot. No row in starts, and nothing else."""
        look, slot = copy.deepcopy(before), self.slot()
        reason = self.mark + words
        look["exit"] = ["returned", {"slot": slot, "state": "blocked", "reason": reason, "simulated": self.given}]
        look["slots"][slot] = {"pair": "<id>", "slot": slot, "state": "blocked", "reason": reason, "transmission": "not_sent",
                               "hold": 0, "resolution": None, "evidence": None}
        return look

    def late(self, before):
        return self.ends(before, "missed", words=LATE, detectors=[], record=False, start={"began": None, "allowed": None})

    def interrupted(self, before, told=("killed",), proof=0, start=None, **more):
        """proof is how many writes the saved report tells, which the row does not have until the slot is resolved."""
        return self.ends(before, "started", told=list(told), start={"writes": None, "proof": proof} | (start or {}), **more)

    def settled(self, before, shown, known=None):
        """What `clock settle` leaves when the list shows these. known says how it knew the one issue."""
        look, slot, url = copy.deepcopy(before), self.slot(), known and shown[0]["html_url"]
        state = "created" if known else "uncertain"
        look["exit"] = ["returned", {"slot": slot, "state": state, "url": url, "reason": self.mark + SAID[state],
                                     "simulated": self.given}]
        look["requests"] += self.reads(shown, saved=True)
        return self.freed(look, "created", self.mark + url, known) if known else look

    def freed(self, before, disposition, evidence="a person looked", known="person", told=None):
        look, slot = copy.deepcopy(before), self.slot()
        look["exit"] = told or look["exit"]
        row = look["slots"][slot]
        look["slots"][slot] = row | {"state": row["state"].replace("started", "interrupted"), "hold": 0,
                                     "resolution": disposition, "evidence": evidence}
        look["starts"][slot] |= {"known_by": known, "writes": look["writes"][slot]}
        return look


def differs(look, end, path=""):
    """Every place where the whole look is not as this end says: [place, what is there, what the end has]. 1 is not true."""
    if isinstance(look, dict) and isinstance(end, dict):
        return [wrong for key in sorted(look.keys() | end.keys())
                for wrong in differs(look.get(key, "nothing"), end.get(key, "nothing"), f"{path}/{key}")]
    return [] if json.dumps(look, sort_keys=True) == json.dumps(end, sort_keys=True) else [[path, look, end]]


class Rows(unittest.TestCase):
    maxDiff = None

    def same(self, look, end):
        self.assertEqual(differs(look, end), [])

    def shapes(self, **more):
        """A fresh home for each shape of the destination."""
        for given in (False, True):
            with contextlib.closing(Host(given=given, **more)) as host:
                yield host

    def one(self, act, end, **more):
        """One run on each shape. act(host) changes the fixture, and end(host, look before) is the row's end."""
        for host in self.shapes(**more):
            act(host)
            before = host.look()
            self.same(host.left(host.run()), end(host, before))


class Slots(Rows):
    """S: how a slot ends, on both shapes of the destination."""

    def test_s1_nothing_found(self):
        self.one(lambda host: None, Host.noop, broken=False)

    def test_s2_the_later_read_shows_that_one_issue(self):
        self.one(lambda host: None, Host.created)

    def test_s3_a_good_reply_and_another_later_read(self):
        def none(host):
            host.then = lambda: host.there()
            return host.issue(), []

        def two(host):
            host.then = lambda: host.there(host.issue(), host.issue(2))
            return host.issue(), [host.issue(2), host.issue()]

        def edited(host):
            host.then = lambda: host.there(host.issue(body="edited"))
            return host.issue(), [host.issue(body="edited")]

        def another(host):
            host.reply = lambda made: host.issue(7)
            return host.issue(7), [host.issue()]
        for change in (none, two, edited, another):
            with self.subTest(change.__name__):
                self.one(change, lambda host, before: host.uncertain(before, "reported", *change(host)))

    def test_s4_the_reply_is_lost_and_its_issue_is_there(self):
        self.one(lambda host: setattr(host, "reply", lambda made: None),
                 lambda host, before: host.created(before, reply=None, line="failed", known="text"))

    def test_s5_somebody_elses_exact_issue_appears(self):
        for breaks, writes, there in ((None, 1, True), ("before", None, False), ("after", None, True)):
            def act(host):
                host.makes, host.breaks, host.then = False, breaks, lambda: host.there(host.issue())
            with self.subTest(breaks=breaks):
                self.one(act, lambda host, before: host.created(before, reply=None, line="failed", known="text", writes=writes,
                                                                there=there))

    def test_s6_the_reply_names_no_issue(self):
        with self.subTest("no reply and no issue"):
            self.one(lambda host: setattr(host, "makes", False),
                     lambda host, before: host.uncertain(before, "failed", None, []))
        only = {"repository_url": f"https://api.github.com{API}"}
        with self.subTest("the repository alone"):
            self.one(lambda host: setattr(host, "reply", lambda made: only),
                     lambda host, before: host.created(before, reply=only, line="failed", known="text"))

    def test_s7_the_same_report_was_open(self):
        self.one(lambda host: host.there(host.issue()), lambda host, before: host.reused(before, host.issue()))

    def test_s8_near_misses_of_the_same_report(self):
        with self.subTest("another finding"):
            other = {"body": "The cleaner `docs-refs` found 1:\n\n    another"}
            self.one(lambda host: host.there(host.issue(**other)),
                     lambda host, before: host.created(before, [host.issue(**other)], number=2))
        with self.subTest("another note"):
            def noted(host):
                return host.issue(body=f"Another note.\n\n{host.body}")
            self.one(lambda host: host.there(noted(host)),
                     lambda host, before: host.refused(before, "blocked", "blocked", host.reads([noted(host)])))

    def test_s9_the_rules_say_shadow(self):
        self.one(lambda host: None, lambda host, before: host.ends(before, "local_only", "reported", note=True), level="shadow")

    def test_s10_two_exact_issues_were_open(self):
        self.one(lambda host: host.there(host.issue(), host.issue(2)),
                 lambda host, before: host.refused(before, "failed", "reported", host.reads([host.issue(2), host.issue()])))

    def test_s11_the_check_fails(self):
        for text in ("crash\n", "bad\ncrash\n"):
            def act(host):
                host.advance({"a.md": text}, "<tip>")
                host.refresh()
            with self.subTest(text):
                self.one(act, lambda host, before: host.ends(before, "failed", "failed"), name="look")
        real = tempfile.TemporaryDirectory.cleanup

        def cleanup(folder):
            target = pathlib.Path(folder.name, cleaner.RULES).exists()
            real(folder)
            if target:
                raise OSError("not removed")
        with self.subTest("the copy cannot be removed"):
            self.one(lambda host: host.patch(mock.patch.object(tempfile.TemporaryDirectory, "cleanup", cleanup)),
                     lambda host, before: host.ends(before, "failed", "failed", note=True))

    def test_s12_a_lost_reply_is_settled_once_its_issue_shows(self):
        for host in self.shapes():
            host.makes = False
            first = host.left(host.run())
            second = host.left(host.settle())
            self.same(second, host.settled(first, []))
            host.there(host.issue())
            self.same(host.left(host.settle()), host.settled(second, [host.issue()], "text"))

    def test_s13_a_named_issue_is_settled_once_it_shows(self):
        for host in self.shapes():
            host.then = host.there
            first = host.left(host.run())
            host.there(host.issue())
            self.same(host.left(host.settle()), host.settled(first, [host.issue()], "reply"))

    def test_s14_a_person_resolves_it(self):
        for host in self.shapes():
            host.makes = False
            first = host.left(host.run())
            self.same(host.left(host.resolve("failed")), host.freed(first, "failed", told=["returned", None]))

    def test_s15_the_minute_ends_between_the_last_check_and_the_dispatch(self):
        for host in self.shapes():
            before = host.look()
            first = host.left(host.run(clock=moments("18:00:30", "18:00:59", "18:01:00")))
            self.same(first, host.late(before))
            self.same(host.left(host.run(3)), host.created(first))

    def test_s16_the_process_is_killed(self):
        def saved(host):
            return host.hub.read()["log"][-1][0] == "POST"

        def check(host, before):
            return host.interrupted(before, record=False, detectors=host.detected()[:-1])

        def intent(host, before):
            return host.interrupted(before, note=True, requests=host.reads([]), report=host.report(answered=False),
                                    proof=None)

        def post(host, before):
            return host.interrupted(before, note=True, requests=host.sent((), host.issue())[:3],
                                    report=host.report(answered=False), proof=None)

        def replied(host, before):
            return host.interrupted(before, line="reported", note=True, requests=host.sent((), host.issue())[:3],
                                    report=host.report(host.issue()), proof=1)
        # The kill comes at the engine's next call.
        for end, function, called, when in (
                (check, "cleaner.run_one", "detect", None), (intent, "delivery.transport", "github", Host.saved),
                (post, "cleaner.open_issue", "issue_number", saved), (replied, "delivery.settle", "held", None)):
            for resolution in ("settle", "a person"):
                for host in self.shapes():
                    with self.subTest(end.__name__, resolution=resolution):
                        before, fault = host.look(), [KILL, function, called]
                        first = host.left(host.run(2, None, (*fault, *([lambda: when(host)] if when else []))))
                        self.same(first, end(host, before))
                        host.day = 3
                        second = host.left(host.run(3))
                        self.same(second, host.not_started(first))
                        host.day = 2
                        if resolution == "a person":
                            self.same(host.left(host.resolve("failed")),
                                             host.freed(second, "failed", told=["returned", None]))
                        elif end is check:
                            words = second | {"exit": ["raised", "Refused"]}
                            self.same(host.left(host.settle()), words)
                        elif end is intent:
                            self.same(host.left(host.settle()), host.settled(second, []))
                        else:
                            known = "reply" if end is replied else "text"
                            self.same(host.left(host.settle()), host.settled(second, [host.issue()], known))


class Copies(Rows):
    def test_c6_a_rehearsal_gets_credit_only_at_a_tip_its_destination_gives(self):
        excluded, supported = [({}, {"unidentifiable": 1})], [({"noop": 1}, {})]
        for given, tip, credit in ((False, None, excluded), (True, "another", excluded), (True, None, excluded),
                                   (True, "gone", excluded), (True, "the copy's", supported)):
            with self.subTest(given=given, tip=tip), \
                    contextlib.closing(Host(broken=False, given=given, rehearsal=True)) as host:
                stale = host.git(host.copy, "rev-parse", "HEAD")
                host.words[stale] = "<old>"
                host.advance(host.broken, "<tip>")

                def function(*request):
                    return host.function(*request)
                if tip:
                    function.tip = {"another": host.hub.tip, "gone": lambda repo: None, "the copy's": lambda repo: stale}[tip]
                before = host.look()
                look = host.left(lambda: routine.tick(host.state, host.id, pilot.at(2), ("lab", function) if given else None))
                self.same(look, host.noop(before, at_tip=1 if credit is supported else None))
                self.assertEqual(host.history(host.id, 2), credit)


    def test_a_state_from_before_the_two_tables_goes_on(self):
        with contextlib.closing(Host(broken=False)) as host:
            with contextlib.closing(sqlite3.connect(host.state / "routine.db")) as db:
                db.execute("DROP TABLE clocks")
                db.execute("DROP TABLE starts")
            before = host.look()
            self.assertEqual((before["clocks"], before["starts"]), ([], {}))
            self.same(host.left(host.run()), host.noop(before))


class Minutes(Rows):
    def test_m3_the_minute_ends_before_the_last_check_or_after_the_dispatch(self):
        for host in self.shapes(broken=False):
            before = host.look()
            self.same(host.left(host.run(clock=moments("18:00:59", "18:01:00"))), host.late(before))
        for host in self.shapes(broken=False):
            before = host.look()
            self.same(host.left(host.run(clock=moments("18:00:58", "18:00:59", "18:00:59", "18:01:05"))),
                             host.noop(before, start={"began": "2026-12-02T18:00:59+00:00"}))

    def test_m9_began_is_what_the_clock_said_at_the_dispatch(self):
        began = "2026-12-02T18:07:37+00:00"
        for host in self.shapes(broken=False, at="18:07"):
            before, clock = host.look(), moments("18:07:36", "18:07:36", "18:07:37", "18:07:50")
            self.same(host.left(host.run(clock=clock)), host.noop(before, start={"began": began}))
        for host in self.shapes(broken=False, at="18:07"):
            before, clock = host.look(), moments("18:07:36", "18:07:36", "18:07:37", "18:07:50")
            self.same(host.left(host.run(2, clock, (KILL, "cleaner.run_cases", "detect"))), host.interrupted(
                before, record=False, detectors=[], start={"began": began}))

    def test_m10_the_counter(self):
        def before(method, path, token, payload, sent):
            raise OSError("no request")

        def after(method, path, token, payload, sent):
            sent()
            raise OSError("no reply")
        for send, times, writes in ((lambda *_: {}, 2, 2), (before, 1, None), (after, 1, 1), (before, 2, None)):
            github = routine._counter(send, says=True)
            self.assertEqual((github.writes, github.__name__), (0, "github"))
            for _ in range(times):
                with contextlib.suppress(OSError):
                    github("POST", "/x", pilot.TOKEN, {})
            self.assertEqual(github.writes, writes)
        github = routine._counter(lambda method, path, token, payload: {}, says=False)  # a rehearsal's cannot say
        github("GET", "/x", pilot.TOKEN)
        self.assertEqual(github.writes, 0)
        github("POST", "/x", pilot.TOKEN, {})
        self.assertEqual(github.writes, 1)



# The sweeps: a failure at each call of a run, or of `clock settle`, through test_sweep's helper


class Failing(sweeping.Stage):
    """One run on F, on the live shape, and then the next. first and last are the calls between which one fails. reply is what
    the destination answers to the write."""
    modules = (*sweeping.Stage.modules, inputs)

    def __init__(self, first=None, last=None, reply=None, broken=True):
        self.host, self.first, self.last = Host(broken, name="look"), first, last
        if reply:
            self.host.reply = lambda made: reply(self.host)
        self.out = self.host.out
        self.prepare()
        self.kept = {folder: self.read(folder) for folder in (self.host.state, self.host.tool / "runs")}
        self.book = {file: file.read_bytes() for file in (self.host.hub.file, self.host.starts)}

    def prepare(self):
        """What was there before the act."""

    def read(self, folder):
        return {file.name: file.read_bytes() for file in folder.iterdir()}

    def begin(self, function, called):
        return (function, called) == ("routine.run_due", "_record")

    def only(self, calls):
        names = [call[:2] for call in calls]
        return range(names.index(self.first) if self.first else 0, names.index(self.last) if self.last else len(calls))

    def note(self):
        within, frame, files = [], sys._getframe(), {module.__file__ for module in self.modules}
        while frame := frame.f_back:
            if frame.f_code.co_filename in files:
                within.append(frame.f_code.co_name)
        return {"within": within} | self.host.plain(self.host.records())

    def reset(self):
        for folder, files in self.kept.items():
            shutil.rmtree(folder)
            folder.mkdir(0o700 if folder == self.host.state else 0o777)
            for name, data in files.items():
                (folder / name).write_bytes(data)
                if folder == self.host.state:
                    (folder / name).chmod(0o600)
        for file, data in self.book.items():
            file.write_bytes(data)

    def quiet(self):
        """What a failure leaves open makes Python itself complain, and that is no line of the engine."""
        sys.unraisablehook = lambda *_: None
        warnings.simplefilter("ignore", ResourceWarning)

    def act(self):
        self.quiet()
        return self.host.apart(self.host.run())

    def next(self):
        return self.host.run(3)

    def facts(self, end):
        self.host.day = 2
        return [self.host.look(end), self.host.left(self.next())]

    def close(self):
        self.host.close()


class Settling(Failing):
    """`clock settle` on S12's slot, once its issue is there, and again."""

    def prepare(self):
        self.host.makes = False
        self.host.left(self.host.run())
        self.host.there(self.host.issue())

    def begin(self, function, called):
        return True

    def act(self):
        self.quiet()
        return self.host.apart(self.host.settle())

    next = lambda self: self.host.settle()  # noqa: E731


def tidy(look):
    """The look without what a cut save leaves beside its file, and how many of those there are."""
    left = [name for name in look["files"] if re.fullmatch(r"<root>/home/state/<version>/(routine|<id>\.\w+)\.new", name)]
    return look | {"files": {name: file for name, file in look["files"].items() if name not in left}}, len(left)


SENT_AT, STORED = ("cleaner.github", "sent"), ("noop", "created", "uncertain")
REFUSES, RAISES, INTENT = cleaner.Occupied, ["raised"], ("routine.record", "_save")
# What is put back after a run. An error there changes nothing.
CLOSING = ("routine._confined", "dup2"), ("routine._confined", "close"), ("routine._attempt", "close")
# On the first attempt of all there is no record of them, so a missing-file error at these says what is so.
NO_ATTEMPTS = ("routine._attempts", "stat"), ("routine._absent", "stat")
# Why a slot may end blocked for an error that is caught before the check: at the target, and in the attempt.
AT_THE_TARGET = (routine.MOVED, "not the root of a git repository", "no rules file", "unreadable rules file",
                 "the rules file is not TOML", "invalid rules file")
IN_THE_ATTEMPT = (sweeping.NOT_ALLOWED, sweeping.OUTSIDE, sweeping.UNREADABLE)


class Table:
    """What section W of the table says of each trial: the looks that may follow a failure at one call. How far the run was
    comes from the disk and the destination just before that call; what is there by then comes from the end without a failure.
    """

    def __init__(self, host, calls, reply=None, known="reply", line="reported"):
        """known is how a later read knows the issue by this reply, None when the reply rules it out."""
        self.host, self.known, self.before = host, known, host.look()
        self.reply = reply(host) if reply else host.issue()
        self.names = [call[:2] for call, _ in calls]
        self.line = line
        self.whole = self.final(line) if host.finds else host.noop(self.before)

    def at(self, *name, after=0):
        return self.names.index(name, after)

    def final(self, line, before=None, **more):
        """The run whose reply was kept."""
        host, made, before = self.host, self.host.issue(), before or self.before
        if self.known:
            return host.created(before, reply=self.reply, line=line, known=self.known, **more)
        return host.uncertain(before, line, self.reply, [made], **more)

    def requests(self, note):
        """Those of the whole run up to here. The last one may have no answer yet."""
        made = copy.deepcopy(self.whole["requests"][:len(note["requests"])])
        if made and note["requests"][-1][5] is None:
            made[-1][5] = None
        return made

    def far(self, note):
        """What is there of the whole run, as arguments of ends."""
        slot, host = self.host.slot(), self.host
        notes, start = note["notes"]["<version>"], note["starts"][slot]
        report = note["report"] and (host.report(self.reply) if "claimed" in note["report"] else host.report(answered=False))
        return {"detectors": self.whole["detectors"][:len(note["detectors"])], "requests": self.requests(note),
                "note": (notes[0][1] and True) if notes else False, "record": slot in note["attempts"], "report": report,
                "start": {name: self.whole["starts"][slot][name] if start[name] is not None else None
                          for name in ("began", "allowed")}}

    def interrupted(self, note, told):
        far, report = self.far(note), note["report"]
        lined = note["ledger"]["<version>"] and self.line
        return self.host.interrupted(self.before, told, line=lined or None,
                                     proof=1 if report and "claimed" in report else None if report else 0, **far)

    def ends(self, number, call, note, how):
        """Every look that the table allows, one for each way in which the engine may handle this error."""
        host, slot, told = self.host, self.host.slot(), ["killed"] if how == KILL else RAISES
        row = note["slots"].get(slot)
        if sweeping.free(call, note, how) or how is FileNotFoundError and call[:2] in NO_ATTEMPTS:
            return [self.whole]
        if not row:  # W3, before the rename
            look = copy.deepcopy(self.before) | {"exit": told}
            look["files"]["<root>/home/state/<version>/<id>.lock"] = ["0o600", ""]
            return [look]
        if row["state"] in STORED:  # W9
            return [self.whole | {"exit": told}] + ([self.whole] if how != KILL else [])
        cut = self.interrupted(note, told)
        if how == KILL:
            return [cut]
        far, start = self.far(note), note["starts"][slot]
        if start["began"] is None:  # W3, up to the rename of the dispatch's save
            return [cut] + [host.ends(self.before, "blocked", words=words, **far) for words in AT_THE_TARGET]
        run = self.at("routine._attempt", "run_one")
        if number == run:
            return self.escaped(how, far, note)
        if number < run:  # W3, that save's end; W4, of which only the allowance's save is this step's
            return [cut] + [host.ends(self.before, "blocked", words=words, **far) for words in IN_THE_ATTEMPT]
        if not far["record"]:
            return self.check(number, call, note, how, far)
        if not self.host.finds:  # W5c on C
            if call[:2] in CLOSING:
                return [self.whole]
            return [cut] if number >= self.at("routine._attempt", "suppress") else self.escaped(
                how, far, note, late=number > self.at("cleaner.run_one", "write"))
        if number < self.at("cleaner.run_one", "open_issue"):  # W5c
            return self.escaped(how, far, note)
        return self.sending(number, call, note, how, far, cut)

    def escaped(self, how, far, note, late=False):
        """An error that leaves run_one before anything was sent. late: the ledger's line was handed over, and is on disk when
        the file is closed, whenever that is."""
        lines = [self.line] if note["ledger"]["<version>"] else [None, self.line] if late else [None]
        state, words = ("blocked", sweeping.TAKEN) if how is REFUSES else ("failed", None)
        notes = {far.pop("note")}
        notes |= {True} if notes == {""} else set()  # the same of the note
        return [self.host.ends(self.before, state, line, words=words, note=note, **far) for line in lines for note in notes]

    def check(self, number, call, note, how, far):
        """W5a and W5b."""
        host, planted = self.host, self.host.detected()[:-1]
        now = self.at("cleaner.run_one", "now")
        if number >= now:
            if sweeping.unversioned(call, note, how):
                return [self.final(self.line, record={"version": "unknown", "evidence": False}) if host.finds
                        else host.noop(self.before, record={"version": "unknown", "evidence": False})]
            if sweeping.unnamed(call, note, how):
                record = {"repo": "local/<version>", "evidence": False}
                return [host.ends(self.before, "blocked", "blocked", note=True, record=record) if host.finds
                        else host.noop(self.before, record=record)]
            return self.escaped(how, far, note)
        guarded = self.at("cleaner.run_one", "committed_names") <= number < self.at("cleaner.run_one", "detect")
        if how is RuntimeError and not guarded:
            return self.escaped(how, far, note)
        far |= {"record": True, "note": number == now - 1 and host.finds}  # when the copy could not be removed
        ran = [far.pop("detectors")]
        if how is REFUSES and "run_cases" in note["within"] or call[:2] == ("cleaner.run_cases", "detect"):
            # A refusal of one planted case is that case's answer, and the others run.
            ran += [planted, *([one for one in planted if one != case] for case in planted)]
        return [host.ends(self.before, "failed", "failed", detectors=detectors, **far) for detectors in ran]

    def said(self, number, call, note, how):
        """The ledger's lines that an error may leave between open_issue's start and the line."""
        if note["ledger"]["<version>"]:
            return [self.line]
        opened = self.at("cleaner.run_one", "open_issue")
        # The last call that run_one's handler for open_issue's refusals covers. A line of failed means that it was in there.
        last = (self.at("cleaner.run_one", "print", after=opened) if self.line == "reported"
                else self.at("cleaner.run_one", "str", after=opened) - 1)
        if number <= last:
            return (["blocked"] if how is REFUSES or "record" in (*note["within"], call[1])
                    else ["failed"] if call[0] == "cleaner.github" and how is not RuntimeError else [None])
        return [None, self.line] if number > self.at("cleaner.run_one", "write", after=opened) else [None]

    def sending(self, number, call, note, how, far, cut):
        """W5d to W8."""
        host, function = self.host, call[0]
        lines, saving = self.said(number, call, note, how), "_save" in note["within"] or call[1] == "_save"
        if not note["report"] or "record" in note["within"]:
            return [host.ends(self.before, "blocked" if line == "blocked" else "failed", line, **far | {"report": None})
                    for line in lines]
        posted, claimed = note["requests"][-1][0] == "POST", "claimed" in note["report"]
        if claimed:
            if saving or sweeping.confirming(call, note):
                return [host.ends(self.before, "uncertain", self.line, **far | {"start": far["start"] | {"writes": 1}})]
            return [self.whole] if call[:2] in CLOSING else [cut]
        writes = 1 if posted and call[:2] != SENT_AT else 0 if function == "delivery.transport" else None
        if not posted:
            return [host.ends(self.before, "uncertain", line, note=True, report=host.report(None, writes),
                              start={"writes": writes}, requests=host.sent(there=False)) for line in lines]
        if function == "cleaner.github":
            return [host.created(self.before, reply=None, line=line, known="text", writes=writes,
                                 got=note["requests"][-1][5] and self.reply) for line in lines]
        if function == "delivery.transport":
            return [host.ends(self.before, "uncertain", line, note=True, report=host.report(None) | {"claimed": None},
                              start={"writes": 1}, requests=host.sent((), self.reply, [host.issue()])) for line in lines]
        if saving and note["ledger"]["<version>"]:
            return [host.ends(self.before, "uncertain", self.line, **far | {"report": None,
                                                                          "start": far["start"] | {"writes": 1}})]
        return [self.final(line) for line in lines]

    def next(self, look):
        """The next day's run, after this look."""
        host, slot = self.host, self.host.slot()
        host.day, before = 3, copy.deepcopy(look)
        try:
            if slot not in look["slots"]:
                before["slots"][slot] = {"pair": "<id>", "slot": slot, "state": "missed", "reason": "", "transmission": None,
                                         "hold": 0, "resolution": None, "evidence": None}
            elif look["slots"][slot]["hold"]:
                return host.not_started(before)
            if not host.finds:
                return host.noop(before)
            there = any(request[0] == "POST" for request in look["requests"])
            return host.reused(before, host.issue()) if there else self.final(self.line, before)
        finally:
            host.day = 2


class Failures(Rows):
    """W, with one trial for each call and failure."""

    def sweep(self, make, hows=sweeping.HOWS, **more):
        """Compares each trial, and the run after it, with the table. Returns the calls."""
        calls, whole, trials = sweeping.sweep(make, hows)
        with contextlib.closing(make()) as stage:
            table, wrong = Table(stage.host, calls, **more), []
            self.assertEqual(differs(whole, [table.whole, table.next(table.whole)]), [])
            for number, how, (first, then) in trials:
                call, note = calls[number]
                (first, left), (then, _) = tidy(first), tidy(then)
                first["exit"] = first["exit"][:1] if first["exit"][0] == "raised" else first["exit"]
                ends = [differs(first, end) for end in table.ends(number, call, note, how)]
                saving = {"_save", "_write"} & {*note["within"], call[1]}
                later = differs(then, table.next(first))
                if all(ends) or later or left > bool(saving):
                    wrong.append([number, call[:2], getattr(how, "__name__", how), left, min(ends, key=len), later])
        self.assertEqual(wrong[:4], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")
        return [call[:2] for call, _ in calls]

    def test_w3_the_save_that_takes_the_slot_and_the_dispatch(self):
        self.sweep(lambda: Failing(last=("routine._attempt", "_notes")))

    def test_w5_the_check_the_records_and_the_reads_before_the_send(self):
        self.sweep(lambda: Failing(("routine._attempt", "run_one"), INTENT))

    def test_w5_a_run_that_finds_nothing(self):
        self.sweep(lambda: Failing(("cleaner.run_one", "now"), broken=False), line="noop")

    def test_w6_to_w9_from_the_intent_to_the_end(self):
        self.sweep(lambda: Failing(INTENT))

    def test_w7_a_reply_that_names_another_issue(self):
        def reply(host):
            return host.issue() | {"node_id": "I_another"}
        self.sweep(lambda: Failing(INTENT, reply=reply), reply=reply, known=None)

    def test_w7_a_reply_without_a_number_that_names_the_issue(self):
        def reply(host):
            return {"node_id": host.issue()["node_id"]}
        self.sweep(lambda: Failing(INTENT, reply=reply), reply=reply, line="failed")

    def test_w7_a_reply_that_is_no_object(self):
        def reply(host):
            return ["x"]
        self.sweep(lambda: Failing(INTENT, reply=reply), reply=reply, known="text", line="failed")

    def test_w10_the_settling_of_a_lost_reply(self):
        calls, (whole, again), trials = sweeping.sweep(Settling)
        with contextlib.closing(Settling()) as stage:
            host = stage.host
            before, shown = host.look(), [host.issue()]
            settled = host.settled(before, shown, "text")
            nothing = {"exit": ["raised", "Refused"]}  # no slot is held
            self.assertEqual(differs([whole, again], [settled, settled | nothing]), [])
            wrong = []
            for number, how, (first, then) in trials:
                call, note = calls[number]
                (first, left), (then, _) = tidy(first), tidy(then)
                first["exit"] = first["exit"][:1] if first["exit"][0] == "raised" else first["exit"]
                told, held = {"exit": ["killed"] if how == KILL else RAISES}, note["slots"][host.slot()]["hold"]
                asked = {"requests": settled["requests"][:len(note["requests"])]}
                if len(note["requests"]) > len(before["requests"]) and note["requests"][-1][5] is None:
                    asked["requests"] = [*asked["requests"][:-1], [*asked["requests"][-1][:5], None]]
                if how != KILL and sweeping.free(call, note, how):
                    end = settled
                elif not held:  # after the rename of its save
                    end = settled | told
                elif how != KILL and sweeping.confirming(call, note):  # the read did not confirm it
                    end = host.settled(before, []) | asked
                else:
                    end = before | asked | told
                later = differs(then, settled | nothing | {"requests": first["requests"]} if first["slots"] == settled["slots"]
                                else host.settled(first, shown, "text"))
                if differs(first, end) or later or left > ("_write" in (*note["within"], call[1])):
                    wrong.append([number, call[:2], getattr(how, "__name__", how), left, differs(first, end), later])
        self.assertEqual(wrong[:4], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")


if __name__ == "__main__":
    unittest.main()
