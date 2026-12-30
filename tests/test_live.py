"""A scheduled run as the clock makes it, on a disposable home: how each slot ends, and all that it leaves.

A lab tool on synthetic data: a real detector, commits and processes, a make-believe GitHub and a given clock. No request
leaves the machine. Every row goes through Host.left, the one look: it runs an act in a process of its own and gives back all
that the act left, as plain data. A row compares it whole with the look before the act and what the row's end changes in it.

The home is laid out as the clock has it, and a run is `clock run`, with a folder in the place of github.com for its fetch.
"""
import base64
import contextlib
import copy
import ctypes
import fcntl
import hashlib
import http.client
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
import warnings
from datetime import datetime
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_sweep as sweeping  # noqa: E402  needs Python 3.12, and skips this file before it
import test_pilot as pilot  # noqa: E402
import test_guides as guides  # noqa: E402
import cleaner  # noqa: E402
import inputs  # noqa: E402
import routine  # noqa: E402

KILL, SLUG = sweeping.KILL, "team/one"
API = f"/repos/{SLUG}"
SAID = sweeping.SAID | {"noop": "nothing to report", "local_only": "the findings are in the local notes"}
LATE = "the minute ended before the start"
# What a tip has for each cleaner without a finding and with one, the finding, and the planted cases.
LOOK = {"a.md": "fine\n"}, {"a.md": "bad\n"}, "a.md: bad", ["a", "b"]
WORK = {"docs-refs": ({"README.md": pilot.CLEAN}, {"README.md": pilot.BROKEN}, pilot.FINDING,
                      list(cleaner.load_cases(cleaner.load_card("docs-refs")))),
        "look": LOOK, "bold": LOOK, "asks": (LOOK[0], LOOK[0], "pull 7 conflicts", ["a", "b"])}
GIVEN = f"{cleaner.INPUT_FOLDER}/github.json"
# (card, detector) of the cleaners that only this file has. bold is look, and does first what a target's do.py says. asks reads
# a collected value.
OWN = {"bold": (pilot.CARD, "import pathlib\nif pathlib.Path('do.py').exists(): exec(pathlib.Path('do.py').read_text())\n"
                + pilot.LOOK),
       "asks": ('problem = "x"\ninputs = ["github.pulls"]\n' + "".join(
           f"[cases.{case}]\nexpected = {lines}\n[cases.{case}.files]\n'{GIVEN}' = '{{\"pulls\": {pulls}}}'\n"
           for case, lines, pulls in (("a", '["pull 3 conflicts"]', '[{"number": 3, "mergeable": "conflicting"}]'),
                                      ("b", "[]", "[]"))),
                f"import json\nfor pull in json.load(open('{GIVEN}'))['pulls']:\n"
                "    if pull['mergeable'] == 'conflicting': print(f'pull {pull[\"number\"]} conflicts')\n")}


def moments(*times, day=2):
    """A clock that answers these in turn, and then the last one again and again."""
    left = [datetime.fromisoformat(f"2026-12-{day:02}T{time}+00:00") for time in times]
    return lambda: left.pop(0) if len(left) > 1 else left[0]


class Wire:
    """http.client's connection to the make-believe GitHub."""

    def __init__(self, host, answer):
        self.host, self.lab = host, answer

    def request(self, method, path, body, headers):
        self.good = 201 if method == "POST" and path != "/graphql" else 200
        self.answer = self.lab.serve(method, path if self.host == "api.github.com" else self.host + path,
                                     headers["Authorization"].removeprefix("Bearer "), json.loads(body) if body else None)

    def getresponse(self):
        if self.answer is None:
            raise TimeoutError("no reply")
        self.status = self.good
        return self

    def read(self):
        return json.dumps(self.lab.came_back(self.answer)).encode()

    def close(self):
        pass


class Popen(subprocess.Popen):
    """subprocess's own, which puts each fetch of the program in the log of the requests, as git was told to make it, and logs
    each detector that the program starts, as it was told to."""
    host = None  # the one whose act this process runs

    def __init__(self, args, **more):
        self.killed = "process_group" in more  # by the program, when its call is cut
        self.fetches = "fetch" in args
        if self.fetches:
            env = more["env"]
            token = base64.b64decode(env.get("GIT_CONFIG_VALUE_0", "").removeprefix("Authorization: Basic ")).decode()
            bound = env.get("GIT_CONFIG_KEY_0") == f"http.{routine.HOST}/.extraHeader"
            verdict = ("none" if not token else "right" if token == f"x-access-token:{pilot.TOKEN}" and bound
                       and pilot.TOKEN not in str(args) else "another")
            log = self.host.hub.read()["log"]
            self.host.hub.change(log=[*log, ["FETCH", args[-2], None, verdict, self.host.saved(), None]])
        self.detects = args[0] == sys.executable
        if self.detects:
            self.host.starting(args, pathlib.Path(more["cwd"]))
            args = self.host.instead(args)
        super().__init__(args, **more)

    def communicate(self, *args, **more):
        if self.detects:
            self.host.detecting()
        done = super().communicate(*args, **more)
        if self.fetches and not self.returncode:
            self.host.came_back(self.host.git(self.args[2], "rev-parse", "refs/cleaners/next"))
        return done

    def __exit__(self, kind, *error):
        if kind and self.killed:  # it is dead by now. One that the program left alive stays here, and the trial hangs
            self.send_signal(signal.SIGSTOP)
        super().__exit__(kind, *error)


class Host(pilot.Base):
    """The fixture, not a test: a home with one pair, enrolled the day before at report with issue = 1, whose copy is at the
    tip. given: the destination is a function and not the real cleaner.github over a connection. rehearsal: the pair is none
    of the clock's, and tick runs it. lists: the rules list what the card names in `inputs`."""

    def __init__(self, broken=True, given=False, name="docs-refs", level="report", at="18:00", rehearsal=False, lists=True):
        super().__init__()
        self.given, self.name, self.level, self.at, self.rehearsal = given, name, level, at, rehearsal
        self.clean, self.broken, self.finding, self.cases = WORK[name]
        self.finds = broken
        self.mark = "simulated: " if given else ""
        self.words = {}  # what plain writes for a value that each home has of its own
        # What the destination does with a write: makes the issue or not, answers reply(issue), then changes something. It can
        # also raise, before or after the request reached it.
        self.makes, self.reply, self.then, self.breaks = True, lambda made: made, lambda: None, None
        self.arrives = lambda method, address: None  # what happens elsewhere when a request gets there
        self.instead, self.detecting = lambda args: args, lambda: None  # another command for a detector, and what comes after
        # The open pull requests by page, None for one that GitHub answers with an error.
        self.pulls = [[self.pull(6)], [self.pull(7, mergeable="CONFLICTING" if broken else "MERGEABLE")]]
        self.day = 2
        self.setUp()
        self.home, self.book = self.folder / "home", self.folder / "book"  # book: what the fixture keeps, in no look
        self.units = self.folder / "units"  # for the systemd units, not there until `clock add` makes it
        for folder in (self.home / "engine", self.home / "state", self.book, self.folder / "person"):
            folder.mkdir(parents=True)
        self.tool = self.tool.rename(self.home / "engine" / self.version)
        self.use(self.tool)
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
        self.patch(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": str(self.folder / "person")}, clear=True))
        self.holds = "right"  # which token a request has
        self.token(pilot.TOKEN)
        self.patch(mock.patch.object(subprocess, "Popen", type("Popen", (Popen,), {"host": self})))
        self.patch(mock.patch.object(inputs, "time", types.SimpleNamespace(
            monotonic=time.monotonic, gmtime=time.gmtime, strftime=lambda *_: "2026-12-02T18:00:31Z")))
        self.remote = self.repo  # its folder stands for GitHub's side
        (self.book / "github.com/team").mkdir(parents=True)
        (self.book / f"github.com/{SLUG}.git").symlink_to(self.remote)
        self.patch(mock.patch.object(routine, "HOST", f"file://{self.book}/github.com"))
        self.words[routine.HOST] = "<host>"
        more = "outputs = { issue = 1 }\n" if level == "report" else ""
        if lists and name in OWN and "inputs" in OWN[name][0]:
            more += 'inputs = ["github.pulls"]\n'
        self.commit(self.remote, {".cleaners.toml": self.rules(level, name=name, schedule=self.daily(at), more=more)})
        self.advance(self.broken if broken else self.clean, "<tip>")
        self.state = self.home / "state" / self.version
        self.pair(name, at)
        self.words |= {self.version: "<version>", str(self.folder): "<root>"}

    @staticmethod
    def daily(at):
        return f"{int(at[3:])} {int(at[:2])} * * *"

    def git(self, repo, *args):
        """No maintenance after a commit: it goes on in the background, packs what a look compares, and its lock file gets into
        a clone. git starts one by chance, when two of the first objects have a name that begins with 17."""
        return super().git(repo, "-c", "maintenance.auto=false", *args)

    def copy_tool(self, tool):
        super().copy_tool(tool)
        for name, texts in OWN.items():
            (tool / "cleaners" / name).mkdir()
            for file, text in zip(("cleaner.toml", "detect.py"), texts):
                (tool / "cleaners" / name / file).write_text(text, encoding="utf-8")
        self.git(tool, "add", "-A")
        self.git(tool, "commit", "-qm", "more cleaners")
        self.version = self.git(tool, "rev-parse", "HEAD")
        return tool

    def pair(self, name, at):
        """Enroll this cleaner, by hand because that takes a tenth of the time of `clock add`. From here on the host is about
        this pair. A look shows of an earlier one all but the refs of its copy and the text of its private records, and two
        pairs need two times."""
        self.about(name, at)
        if "id" in vars(self):
            self.words[self.id] = "<earlier id>"
        self.copy.parent.mkdir(parents=True)
        self.git(self.folder, "clone", "-q", str(self.remote), str(self.copy))
        self.git(self.copy, "remote", "set-url", "origin", f"https://github.com/{SLUG}.git")
        for ref in ("tip", "next"):
            self.git(self.copy, "update-ref", f"refs/cleaners/{ref}", "HEAD")
        self.git(self.copy, "checkout", "-q", "--detach")
        (self.copy.parent / "lock").touch(0o600)
        self.id = routine.enroll(self.state, self.copy, name, self.daily(at), pilot.at(1, "23:30"))
        if not self.rehearsal:
            with routine._state(self.state) as folder, routine._write(folder) as db:
                db.execute("INSERT INTO clocks VALUES (?, ?, ?)", (self.id, SLUG, self.hash()))
        self.words[self.id] = "<id>"
        self.still = {"remote": self.refs(), "copy": self.copied()}

    def about(self, name, at):
        """From here on the host is about this cleaner in the target."""
        self.name, self.at = name, at
        self.clean, self.broken, self.finding, self.cases = WORK[name]
        self.planted = cleaner.load_card(name)["cases"]
        self.title = f"Cleaner {name}: findings"
        self.body = f"The cleaner `{name}` found 1:\n\n    {self.finding}"
        self.copy = self.home / "pairs" / name / SLUG / self.version

    def close(self):
        assert self.doCleanups(), "the home did not close"

    def advance(self, files, word):
        """A push to the default branch. word is what plain writes for the commit."""
        self.commit(self.remote, files)
        self.words[self.git(self.remote, "rev-parse", "HEAD")] = word

    def push(self, files):
        """A push that leaves the copy behind."""
        self.words[self.git(self.remote, "rev-parse", "HEAD")] = "<old>"
        self.advance(files, "<tip>")

    def behind(self):
        """C1: the copy is at a commit without a finding, and the tip has one."""
        self.push(self.broken)
        self.finds = True

    def cut(self):
        """A checkout of the copy was killed: its lock file is there, and a file is empty."""
        (self.copy / ".git/index.lock").touch()
        (self.copy / "a.md").write_text("", encoding="utf-8")

    def refresh(self):
        """The clock's own step, outside a run."""
        with routine._opened(self.copy.parent / "lock", os.O_RDWR) as lock, routine._opened(self.copy, os.O_RDONLY) as copy:
            assert not routine._refresh(str(self.copy), SLUG, pilot.TOKEN, lock, routine._identity(copy))

    def hash(self):
        """The hash of the rules file at the tip."""
        return hashlib.sha256(subprocess.run(["git", "-C", self.remote, "cat-file", "blob", "HEAD:.cleaners.toml"], check=True,
                                             capture_output=True).stdout).hexdigest()

    def pin(self):
        """The owner approves the rules file at the tip."""
        with routine._state(self.state) as folder, routine._write(folder) as db:
            db.execute("UPDATE clocks SET pin = ?", (self.hash(),))

    def token(self, text):
        """What the home has as its token, None for no file."""
        file = self.home / "token"
        file.unlink(missing_ok=True)
        if text is not None:
            file.touch(0o600)
            file.write_text(text, encoding="utf-8")

    def stand_in(self, script):
        """A git, first in PATH, that runs these lines of a shell before the real one."""
        git, folder = shutil.which("git"), self.book / "bin"
        folder.mkdir()
        (folder / "git").write_text(f'#!/bin/sh\n{script}\nexec {git} "$@"\n', encoding="utf-8")
        (folder / "git").chmod(0o700)
        self.patch(mock.patch.dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}"))

    def dying(self, command, then):
        """The engine is killed when it starts this git command, once, and then the stand-in does this."""
        self.stand_in(f'case " $* " in *hooksPath*" {command} "*) if [ ! -e {self.book}/died ]; then touch {self.book}/died; '
                      f'kill -9 $PPID; {then}; fi;; esac')

    # The destination

    def saved(self):
        with contextlib.suppress(FileNotFoundError):
            return json.loads((self.state / f"{self.id}.report").read_bytes())["slot"] == self.slot()
        return False

    def serve(self, method, address, token, payload):
        """Answer one request that got here, or None for a reply that is lost."""
        writes = method != "GET" and address != "/graphql"
        self.arrives(method, address)
        if writes and self.breaks == "before":
            self.then()
            raise OSError("broken before the request got there")
        verdict = "right" if token == pilot.TOKEN else "another" if token else "none"
        self.hub.change(log=self.hub.read()["log"] + [[method, address, payload, verdict, self.saved(), None]])
        if address == "/graphql":
            return self.tells(payload)
        if not writes:
            return self.hub(method, address, pilot.TOKEN)
        slug = "/".join(address.split("/")[2:4])
        answer = self.reply(self.hub.add(slug, payload["title"], payload["body"])) if self.makes else None
        self.then()
        if self.breaks == "after":
            raise OSError("broken after the request got there")
        return answer

    @staticmethod
    def pull(number, **more):
        """An open pull request as GitHub has it."""
        return {"id": f"PR_{number}", "number": number, "isDraft": False, "createdAt": "2026-11-01T10:00:00Z",
                "updatedAt": "2026-11-28T10:00:00Z", "headRefName": f"task/{number}", "headRefOid": f"{number:040x}",
                "baseRefName": "main", "mergeable": "MERGEABLE", "reviewDecision": None, "milestone": None,
                "labels": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}} | more

    def tells(self, asked):
        """What GitHub answers to a query of the collector."""
        if asked["query"] == inputs.START:
            return {"data": {"repository": {"nameWithOwner": SLUG, "defaultBranchRef": {"name": "main"}}}}
        assert asked["query"] == inputs.PULLS, "no other section was asked for"
        number = int(asked["variables"]["after"] or 0)
        if self.pulls[number] is None:
            return {"errors": [{"type": "RATE_LIMITED"}]}
        return {"data": {"repository": {"page": {"nodes": self.pulls[number], "pageInfo": {
            "hasNextPage": number + 1 < len(self.pulls), "endCursor": str(number + 1)}}}}}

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

        def clock_run():
            routine._utc = clock  # this process is the act's own
            if self.given:
                real = routine.clock_run
                routine.clock_run = lambda *args: real(*args, self.destination())
            return routine.main(["routine.py", "clock", "run", str(self.home), self.id])

        def rehearse():
            os.environ["GH_TOKEN"] = pilot.TOKEN
            function = lambda *request: self.function(*request)  # noqa: E731
            function.tip = self.hub.tip
            return routine.tick(self.state, self.id, clock, ("lab", function) if self.given else None)
        return lambda: sweeping.Lab.with_faults(self, rehearse if self.rehearsal else clock_run, faults)

    def settle(self):
        """The act of `clock settle` in the slot's day."""
        def settle():
            os.environ["GH_TOKEN"] = pilot.TOKEN
            return routine.reconcile(self.state, self.id, pilot.at(self.day, "18:15"), self.destination())
        return settle

    def command(self, *args, day=2, time="18:30", revision=None, text=""):
        """The act of `clock` with these arguments, by the program at this revision, with this text on standard input."""
        def act():
            if revision:
                self.use(self.home / "engine" / revision)
            routine._utc, sys.stdin = pilot.at(day, time), io.StringIO(text)
            return routine.main(["routine.py", "clock", *map(str, args)])
        return act

    def add(self, pin=None, schedule=None, target=SLUG, **more):
        """The act of `clock add` for the cleaner that the host is about."""
        return self.command("add", self.home, self.units, target, self.name, schedule or self.daily(self.at),
                            pin or self.hash(), **more)

    def remove(self, id, **more):
        return self.command("remove", self.home, self.units, id, **more)

    def second(self, change=lambda source: None):
        """Another revision of the program, in a repository beside the home: (its folder, the revision)."""
        source = self.book / "source"
        self.git(self.book, "clone", "-q", str(self.tool), str(source))
        change(source)
        self.git(source, "commit", "-qam", "another", "--allow-empty")
        revision = self.git(source, "rev-parse", "HEAD")
        self.words[revision] = "<another>"
        return source, revision

    def resolve(self, disposition):
        return lambda: routine.resolve(self.state, self.id, self.slot(), disposition, "a person looked")

    def starting(self, args, folder):
        """Log one detector: the cleaner, the planted case or the target, how the command starts it, and its collected file."""
        case = "the target" if (folder / cleaner.RULES).exists() else next(
            case for case, content in self.planted.items() if content["files"] == {
                str(file.relative_to(folder)): file.read_text(encoding="utf-8") for file in folder.rglob("*") if file.is_file()})
        caged, given = args[-2:] == ["caged", self.name], folder / GIVEN
        assert caged or args[1:] == [str(self.tool / "cleaners" / self.name / "detect.py")], "another command"
        with open(self.starts, "a", encoding="utf-8") as file:
            file.write(json.dumps([self.name, case, "caged" if caged else "not caged",
                                   given.read_text(encoding="utf-8") if given.exists() else None]) + "\n")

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
        alive = self.alive() if end else 0  # first, because a git that goes on still changes the copy
        with contextlib.suppress(FileNotFoundError):
            self.still["copy"] = self.copied()
        return self.plain({"exit": end and list(end[:2]), "out": lines("stdout"), "err": lines("stderr"), **self.records(),
                           "remote": self.refs(), "copy": self.still["copy"], "files": self.files(),
                           "alive": alive})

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
            if runs.parent.name == "part":  # an install that was cut
                continue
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
        """HEAD, tip and next, every working file, and any lock file that git left. None without a copy."""
        if not self.copy.exists():
            return None
        names = "HEAD", "refs/cleaners/tip", "refs/cleaners/next"
        try:
            refs = self.git(self.copy, "rev-parse", *names).splitlines()
        except subprocess.CalledProcessError:  # one is not there
            refs = self.git(self.copy, "for-each-ref", "--format=%(refname) %(objectname)", "refs/cleaners/").splitlines()
        return {"refs": refs,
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
                read = here.parent == self.home / "state" and not name.endswith(".lock") or here.name == "runs"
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

    def queries(self):
        """The collector's, page by page."""
        target = dict(zip(("owner", "name"), SLUG.split("/")))
        asked = [{"query": inputs.START, "variables": target}, *({"query": inputs.PULLS, "variables": target | {
            "after": str(page) if page else None}} for page in range(len(self.pulls)))]
        return [["POST", "/graphql", one, "right", False, self.tells(one)] for one in asked]

    def snapshot(self):
        """The file that the detector gets for the target."""
        def merges(pull):
            return pull["mergeable"].lower()
        return json.dumps({"schema": "cleaners.github/1", "repo": f"github.com/{SLUG}", "collected_at": "2026-12-02T18:00:31Z",
                           "default_branch": "main", "pulls": [
                               {"number": pull["number"], "draft": False, "created_at": pull["createdAt"],
                                "updated_at": pull["updatedAt"], "head_ref": pull["headRefName"], "head_sha": pull["headRefOid"],
                                "base_ref": "main", "mergeable": merges(pull), "review_decision": "none", "labels": [],
                                "milestone": None} for page in self.pulls for pull in page or ()]})

    def fetch(self, answer="<tip>"):
        return ["FETCH", f"<host>/{SLUG}.git", None, self.holds, False, answer]

    def fetched(self, look, answer="<tip>"):
        """look, with a run's fetch and what the refresh made of the copy."""
        if not self.rehearsal and answer != "no fetch":
            look["requests"].append(self.fetch(answer))
            if answer:
                now = {str(file.relative_to(self.remote)): file.read_text(encoding="utf-8")
                       for file in sorted(self.remote.rglob("*")) if file.is_file() and ".git" not in file.parts}
                look["copy"] = {"refs": [answer] * 3, "files": now, "locks": []}
        return look

    def printed(self, look, told, state=None, reason=None):
        """look, with how the run said that it ended. told is for one that a failure cut."""
        code = int(state in ("blocked", "failed", "uncertain", "missed"))
        look |= {"exit": told or ["returned", code], "err": [], "alive": 0,
                 "out": [] if told else [f"{self.slot()} {state}: {reason}" if state else "nothing was due"]}
        if self.rehearsal:
            done = {"slot": self.slot(), "state": state, "reason": reason, "simulated": self.given}
            look |= {"exit": told or ["returned", done], "out": []}
        return look

    def ends(self, before, state, line=None, words=None, note=False, detectors=None, requests=(), report=None, record=True,
             start=None, told=None, fetch="<tip>", queries=()):
        """The look before, with what a run that ended like this changes. The words of the table are methods below. note is
        True, or the text of one that is there in part. fetch is what the fetch gave, and "no fetch" when there was none.
        queries are the collector's."""
        look, slot = copy.deepcopy(before), self.slot()
        sent = {"created": "attempted", "uncertain": "attempted", "started": None}.get(state, "not_sent")
        reason = "" if state == "started" else self.mark + (words or SAID[state])
        self.fetched(self.printed(look, told, state, reason), fetch)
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
        look["requests"] += [*queries, *requests]
        look["detectors"] += self.detected() if detectors is None else detectors
        return look

    @staticmethod
    def umask():
        mask = os.umask(0)
        os.umask(mask)
        return mask

    def detected(self):
        """Each planted case and the target."""
        caged = "not caged" if self.rehearsal else "caged"
        return [*([self.name, case, caged, self.planted[case]["files"].get(GIVEN)] for case in self.cases),
                [self.name, "the target", caged, self.snapshot() if self.name == "asks" else None]]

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

    def early(self, before, state, words, **more):
        """Refused early: a stop of the refresh, or the pin."""
        return self.ends(before, state, words=words, detectors=[], record=False,
                         start={"allowed": None} | more.pop("start", {}), **more)

    def not_taken(self, before, *missed, code=0, words=None, fetch="<tip>"):
        """missed are the days whose slots this call saw go by. words is what a refused run said."""
        look = self.fetched(self.printed(copy.deepcopy(before), None), fetch)
        if words:
            look |= {"exit": ["returned", 1], "out": [], "err": [words]}
        for day in missed:
            look["slots"][self.slot(day)] = self.missed(day)
        return look

    def missed(self, day):
        return {"pair": "<id>", "slot": self.slot(day), "state": "missed", "reason": "", "transmission": None, "hold": 0,
                "resolution": None, "evidence": None}

    def refused(self, before, state, line, requests):
        return self.ends(before, state, line, note=True, requests=requests)

    def reused(self, before, *shown):
        return self.ends(before, "reused", "reported", note=True, requests=self.reads(shown))

    def replaced(self, how):
        """Another folder stands at the path of the copy, and the engine's is aside. how: a copy of it, git's files too, or a
        clone with the same refs, each with a changed file, a repository without them, or a link to the engine's. A git left a
        lock file in each."""
        aside = self.book / "aside"
        self.copy.rename(aside)
        if how == "a link":
            self.copy.symlink_to(aside)
        elif how == "the right refs":
            shutil.copytree(aside, self.copy)
            (self.copy / "README.md").write_text("mine\n", encoding="utf-8")
        elif how == "a clone":
            self.git(self.folder, "clone", "-q", str(aside), str(self.copy))
            for ref in ("tip", "next"):
                self.git(self.copy, "update-ref", f"refs/cleaners/{ref}", "HEAD")
            (self.copy / "README.md").write_text("mine\n", encoding="utf-8")
        else:
            self.git(self.folder, "init", "-q", str(self.copy))
            (self.copy / "mine.md").write_text("mine\n", encoding="utf-8")
        (self.copy / ".git/index.lock").touch()

    def not_started(self, before, words="an earlier slot is unresolved", fetch="<tip>"):
        """The day after a held slot. No row in starts, and nothing else."""
        look, slot = copy.deepcopy(before), self.slot()
        reason = self.mark + words
        self.fetched(self.printed(look, None, "blocked", reason), fetch)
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
        look |= {"out": [], "err": []}
        look["requests"] += self.reads(shown, saved=True)
        return self.freed(look, "created", self.mark + url, known) if known else look

    def freed(self, before, disposition, evidence="a person looked", known="person", told=None):
        look, slot = copy.deepcopy(before), self.slot()
        look |= {"exit": told or look["exit"], "out": [], "err": []}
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


def changed(tree, before):
    """The names of a pilot.tree that are not as they were."""
    return [name for name in sorted(tree.keys() | before.keys()) if tree.get(name) != before.get(name)]


class Rows(unittest.TestCase):
    maxDiff = None

    def same(self, look, end):
        self.assertEqual(differs(look, end), [])

    def shapes(self, shapes=(False, True), **more):
        """A fresh home for each shape of the destination."""
        for given in shapes:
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
            for resolution, shapes in (("settle", (False, True)), ("clock settle", (False,)), ("a person", (False, True))):
                for host in self.shapes(shapes):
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
                            continue
                        act, state = host.settle(), "uncertain" if end is intent else "created"
                        if end is check:
                            settled = second | {"exit": ["raised", "Refused"], "out": []}
                        elif end is intent:
                            settled = host.settled(second, [])
                        else:
                            settled = host.settled(second, [host.issue()], "reply" if end is replied else "text")
                        if resolution == "clock settle":
                            act = host.command("settle", host.home, host.id, time="18:15")
                            settled |= {"exit": ["returned", 1], "err": [routine.NO_REPORT]} if end is check else {
                                "exit": ["returned", int(end is intent)], "out": [f"{host.slot()} {state}: {SAID[state]}"]}
                        self.same(host.left(act), settled)


REFUSED = {"revision": routine.NOT_APPROVED, "copy": routine.NOT_OURS, "pin": routine.UNPINNED}
BUSY = "another run of this pair is going on"


class Tokens(Rows):
    """T: the home's token."""

    def test_t1_no_token_or_a_malformed_one(self):
        for text in (None, "", "inert token"):
            def act(host):
                host.token(text)
                host.holds = "none"
            with self.subTest(text=text):
                self.one(act, lambda host, before: host.refused(before, "blocked", "blocked", []))

    def test_t2_no_token_where_the_remote_asks_for_none(self):
        def act(host):
            host.token(None)
            host.holds = "none"
        self.one(act, Host.noop, broken=False)

    def test_t3_no_token_where_the_remote_asks_for_one(self):
        def act(host):
            host.token(None)
            host.holds = "none"
            host.stand_in('case " $* " in *" fetch "*) [ -n "$GIT_CONFIG_VALUE_0" ] || exit 128;; esac')
        self.one(act, lambda host, before: host.early(before, "failed", routine.STALE, fetch=None), broken=False)
        self.one(lambda host: (act(host), host.token(pilot.TOKEN), setattr(host, "holds", "right")), Host.noop, broken=False)

    def test_t4_an_inherited_token_is_not_used(self):
        for name in ("GH_TOKEN", "GITHUB_TOKEN"):
            def act(host):
                host.token(None)
                host.holds = "none"
                host.patch(mock.patch.dict(os.environ, {name: "inherited"}))
            with self.subTest(name):
                self.one(act, lambda host, before: host.refused(before, "blocked", "blocked", []))


class Copies(Rows):
    """C: the engine's copy of the target."""

    def test_c1_the_copy_is_behind(self):
        self.one(Host.behind, Host.created, broken=False)

    def test_c2_the_fetch_fails_or_passes_its_limit(self):
        for script, limit in (("exit 128", 30), ("sleep 60", 0.3)):
            def act(host):
                host.behind()
                host.stand_in(f'case " $* " in *" fetch "*) {script};; esac')
                host.patch(mock.patch.object(routine, "FETCH_LIMIT", limit))
            with self.subTest(script):
                self.one(act, lambda host, before: host.early(before, "failed", routine.STALE, fetch=None), broken=False)

    def after_the_fetch(self, host, first, then):
        """A clock that goes from the first time to the other one while the fetch goes on."""
        times = [datetime.fromisoformat(f"2026-12-02T{time}+00:00") for time in (first, then)]
        return lambda: times[any(request[0] == "FETCH" for request in host.hub.read()["log"])]

    def test_c3_the_minute_ends_during_the_fetch(self):
        for script, answer in (("", "<tip>"), ("exit 128", None)):
            for host in self.shapes(broken=False):
                with self.subTest(script):
                    host.behind()
                    host.stand_in(f'case " $* " in *" fetch "*) {script};; esac')
                    before = host.look()
                    self.same(host.left(host.run(clock=self.after_the_fetch(host, "18:00:59", "18:01:00"))),
                              host.not_taken(before, 2, fetch=answer))

    def test_c4_the_minute_begins_during_the_fetch(self):
        for host in self.shapes(broken=False):
            host.behind()
            before = host.look()
            self.same(host.left(host.run(clock=self.after_the_fetch(host, "17:59:59", "18:00:00"))),
                      host.created(before, start={"began": "2026-12-02T18:00:00+00:00"}))

    def test_c5_a_person_calls_tick(self):
        for host in self.shapes(broken=False):
            host.behind()

            def by_hand():
                routine._utc = pilot.at(2)
                return routine.main(["routine.py", "tick", str(host.state), host.id])
            before = host.look()
            first = host.left(by_hand)
            self.same(first, host.not_taken(before, fetch="no fetch",
                                            words="<id> belongs to the clock, and only `clock run` starts it"))
            self.same(host.left(host.run()), host.created(first))

    def test_c7_somebody_committed_in_the_copy(self):
        for diverged in (False, True):
            def act(host):
                host.git(host.copy, "commit", "-qm", "own", "--allow-empty")
                host.words[host.git(host.copy, "rev-parse", "HEAD")] = "<own>"
                if diverged:
                    host.push({"more.md": pilot.CLEAN})

            def end(host, before):
                self.assertEqual(before["copy"]["refs"], ["<own>", *["<old>" if diverged else "<tip>"] * 2])
                return host.early(before, "blocked", routine.NOT_OURS, fetch="no fetch")
            with self.subTest(diverged=diverged):
                self.one(act, end, broken=False)

    def test_c8_files_changed_in_the_copy(self):
        def act(host):
            (host.copy / "README.md").write_text(pilot.BROKEN, encoding="utf-8")
            (host.copy / "other.md").write_text(pilot.BROKEN, encoding="utf-8")

        def end(host, before):
            look = host.noop(before)
            look["copy"]["files"]["other.md"] = pilot.BROKEN
            return look
        self.one(act, end, broken=False)

    def test_c9_the_default_branch_was_rewritten_or_renamed(self):
        def rewritten(host):
            host.behind()
            host.git(host.remote, "reset", "-q", "--soft", "HEAD~2")  # the copy's commit is in no branch now
            host.advance({}, "<tip>")

        def renamed(host):
            host.git(host.remote, "branch", "-m", "another")
            host.behind()
        for change in (rewritten, renamed):
            with self.subTest(change.__name__):
                self.one(change, Host.created, broken=False)

    def test_c10_the_copy_has_no_tip(self):
        def end(host, before):
            self.assertEqual(before["copy"]["refs"], ["refs/cleaners/next <tip>"])
            return host.early(before, "blocked", routine.NOT_OURS, fetch="no fetch")
        self.one(lambda host: host.git(host.copy, "update-ref", "-d", "refs/cleaners/tip"), end, broken=False)

    def unchanged(self, act, end, **more):
        """one, whose run leaves the folder of the copy as it is, git's own files too."""
        kept = []

        def acts(host):
            act(host)
            kept.append((host.copy, pilot.tree(host.copy)))

        def ends(host, before):
            folder, tree = kept.pop()
            self.assertTrue(before["copy"]["locks"])
            self.assertEqual(changed(pilot.tree(folder), tree), [])
            return end(host, before)
        self.one(acts, ends, **more)

    def test_e3_a_lock_file_in_a_copy_that_is_not_the_engines(self):
        def no_tip(host):
            host.git(host.copy, "update-ref", "-d", "refs/cleaners/tip")

        def another_head(host):
            host.git(host.copy, "commit", "-qm", "own", "--allow-empty")
        for change in (no_tip, another_head):
            def act(host):
                change(host)
                for name in ("index", "refs/cleaners/next"):
                    (host.copy / f".git/{name}.lock").touch()
            with self.subTest(change.__name__):
                self.unchanged(act, lambda host, before: host.early(before, "blocked", routine.NOT_OURS, fetch="no fetch"),
                               broken=False)

    def test_e4_another_folder_is_in_the_place_of_the_copy(self):
        for how in ("the right refs", "no refs", "a link"):
            with self.subTest(how):
                self.unchanged(lambda host: host.replaced(how), lambda host, before: host.not_started(
                    before, routine.MOVED, fetch="no fetch"), broken=False)

    def test_e1_the_persons_git_settings_give_the_target_another_address(self):
        two, away = "https://github.com/team/two", "/somewhere/else"  # the second one is no address on GitHub

        def rewritten(host, address):
            """Both repositories have the same tip."""
            (host.folder / "person/.gitconfig").write_text(
                f'[url "{address}"]\n\tinsteadOf = https://github.com/{SLUG}\n', encoding="utf-8")
            tips = host.hub.read()["tips"]
            host.hub.change(tips=tips | {"team/two": tips[SLUG]})
        for address in (two, away):
            for name, broken, end in (
                    ("docs-refs", True, Host.created), ("docs-refs", False, Host.noop),
                    ("asks", True, lambda host, before: host.created(before, queries=host.queries()))):
                with self.subTest(address, name=name, broken=broken):
                    self.one(lambda host: rewritten(host, address), end, name=name, broken=broken)
        with self.subTest("near miss: a rehearsal goes on reading origin"), \
                contextlib.closing(Host(broken=False, given=True, rehearsal=True)) as host:
            rewritten(host, two)
            self.assertEqual(host.left(host.run())["attempts"][host.slot()]["repo"], "github.com/team/two")

    def test_c11_a_push_after_the_fetch(self):
        def act(host, moment):
            old = host.git(host.remote, "rev-parse", "HEAD")
            host.advance({"README.md": pilot.WORSE}, "<newer>")
            new, tips = host.git(host.remote, "rev-parse", "HEAD"), host.hub.read()["tips"]
            host.git(host.remote, "reset", "-q", "--hard", old)
            host.hub.change(tips=tips | {SLUG: old})

            def push(method, address):
                if moment in address and host.hub.read()["tips"][SLUG] == old:
                    host.git(host.remote, "reset", "-q", "--soft", new)  # its files stay those of the fetched commit
                    host.hub.change(tips=tips)
            host.arrives = push

        def moved(look):
            look["remote"] = [ref.replace("<tip>", "<newer>") for ref in look["remote"]]
            return look

        def seen(host, before):
            tip, = host.reads()
            return moved(host.refused(before, "blocked", "blocked", [[*tip[:5], [{"sha": "<newer>"}]]]))
        with self.subTest("before the check of the tip"):
            self.one(lambda host: act(host, "/commits?"), seen)
        with self.subTest("while the list is read"):
            self.one(lambda host: act(host, "/issues?"), lambda host, before: moved(host.created(before)))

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
        with contextlib.closing(Host(broken=False, given=True, rehearsal=True)) as host:  # it can have no pair of the clock
            with contextlib.closing(sqlite3.connect(host.state / "routine.db")) as db:
                db.execute("DROP TABLE clocks")
                db.execute("DROP TABLE starts")
            before = host.look()
            self.assertEqual((before["clocks"], before["starts"]), ([], {}))
            self.same(host.left(host.run()), host.noop(before))


class Told(Rows):
    """What a run reads of its own records, and what run_due reads of a receipt."""

    @staticmethod
    def doubled(host, key):
        """The host's attempts with the first row, or the first field of it, there twice. Gives the bytes."""
        file = host.state / f"{host.id}.attempts"
        text = file.read_text(encoding="utf-8")
        row = text[1:text.index("}") + 1]
        field = '"level": "shadow", '
        file.write_text("{" + row + ", " + text[1:] if key == "slot" else text.replace('"level"', field + '"level"', 1),
                        encoding="utf-8")
        return file.read_bytes()

    def test_e7_a_key_twice_in_the_attempts_before_a_run(self):
        for key in ("slot", "field"):
            for host in self.shapes(broken=False):
                with self.subTest(key, given=host.given):
                    host.left(host.run())
                    file, kept = host.state / f"{host.id}.attempts", self.doubled(host, key)
                    host.day, before = 3, host.look()
                    self.same(host.left(host.run(3)), host.early(before, "blocked", routine.NO_RECORD))
                    self.assertEqual(file.read_bytes(), kept)
                    self.assertEqual(host.value(host.id, 3)["cleaner"], host.name)  # value reads it as before
            with self.subTest(key, near_miss="tick reads it as before"), \
                    contextlib.closing(Host(broken=False, given=True, rehearsal=True)) as host:
                host.left(host.run())
                self.doubled(host, key)
                host.day, before = 3, host.look()
                self.same(host.left(host.run(3)), host.noop(before))

    def test_e8_the_other_keys_of_a_receipt_are_not_read(self):
        receipt = {"disposition": "noop", "transmission": "not_sent"}
        facts = {"at_tip": 1, "writes": 7, "allowed": 7, "known_by": "reply"}
        for more in ({}, {"facts": None}, {"facts": "secret"}, {"facts": facts}, facts):
            with self.subTest(more), contextlib.closing(Host(broken=False, rehearsal=True)) as host:
                look = host.left(lambda: routine.run_due(host.state, host.id, pilot.at(2), lambda *_: receipt | more))
                self.assertEqual(look["exit"], ["returned", {"slot": host.slot(), "state": "noop", "reason": ""}])
                slot, start = look["slots"][host.slot()], look["starts"][host.slot()]
                self.assertEqual((slot["state"], slot["hold"], slot["transmission"]), ("noop", 0, "not_sent"))
                self.assertEqual([start[name] for name in facts], [None] * 4)


class Approved(Rows):
    """R: the rules file and its pin."""

    def changed(self, host):
        host.push({".cleaners.toml": host.rules(more="outputs = { issue = 1 }\n# more\n")})

    def line_ends(self, host):
        """The file in the copy stays the same, byte for byte, and the blob changes."""
        host.advance({".gitattributes": ".cleaners.toml text eol=crlf\n"}, "<tip>")
        host.refresh()
        file = host.copy / ".cleaners.toml"
        file.unlink()  # git writes it anew by the rule
        host.git(host.copy, "checkout", "-q", "--force", "HEAD")
        text, old = file.read_bytes(), host.git(host.remote, "rev-parse", "HEAD")
        self.assertIn(b"\r\n", text)
        blob = subprocess.run(["git", "-C", host.remote, "hash-object", "-w", "--no-filters", "--stdin"], input=text,
                              capture_output=True, check=True).stdout.decode().strip()
        host.git(host.remote, "update-index", "--cacheinfo", f"100644,{blob},.cleaners.toml")
        host.git(host.remote, "commit", "-qm", "line ends")
        new = host.git(host.remote, "rev-parse", "HEAD")
        host.words |= {old: "<old>", new: "<tip>"}
        host.hub.change(tips={SLUG: new})
        (host.remote / ".cleaners.toml").write_bytes(text)

    def test_r1_the_rules_are_not_the_pinned_ones(self):
        for change in (self.changed, self.line_ends):
            with self.subTest(change.__name__):
                self.one(change, lambda host, before: host.early(before, "blocked", routine.UNPINNED))

    def test_r2_the_same_with_the_new_pin(self):
        for change in (self.changed, self.line_ends):
            with self.subTest(change.__name__):
                self.one(lambda host: (change(host), host.pin()), Host.created)

    def test_r3_another_file_changed(self):
        self.one(lambda host: host.push({"more.md": pilot.CLEAN}), Host.created)

    def not_allowed(self, host, before, words):
        """Not started, by a check after the slot was taken: it has a row in starts."""
        return host.early(before, "blocked", words, start={"began": None})

    def test_r4_disabled_and_then_as_pinned(self):
        for host in self.shapes():
            pinned = (host.remote / ".cleaners.toml").read_text(encoding="utf-8")
            host.push({".cleaners.toml": host.rules(enabled="false")})
            before = host.look()
            first = host.left(host.run())
            self.same(first, self.not_allowed(host, before, "disabled in the rules"))
            host.push({".cleaners.toml": pinned})
            before = host.look() | {"exit": None, "out": [], "err": []}
            self.same(host.left(host.run(3)), host.created(before))

    def test_r5_the_rules_are_a_link_or_gone(self):
        def link(host):
            rules = host.remote / ".cleaners.toml"
            rules.rename(host.remote / "rules.toml")
            rules.symlink_to("rules.toml")
            host.push({})

        def gone(host):
            (host.remote / ".cleaners.toml").unlink()
            host.push({})
        with self.subTest("a link"):
            self.one(link, lambda host, before: host.early(before, "blocked", routine.UNPINNED))
        with self.subTest("gone"):
            self.one(gone, lambda host, before: self.not_allowed(host, before, "no rules file"))


class Minutes(Rows):
    """M: the minute and the revision."""

    def test_m1_asleep_over_one_slot_and_over_three(self):
        for missed in ((2,), (2, 3, 4)):
            for host in self.shapes(broken=False):
                before = host.look()
                self.same(host.left(host.run(missed[-1], moments("19:00:30", day=missed[-1]))),
                          host.not_taken(before, *missed))

    def test_m2_the_clock_fires_twice_one_after_the_other(self):
        for host in self.shapes(broken=False):
            first = host.left(host.run())
            self.same(host.left(host.run()), host.not_taken(first))

    @contextlib.contextmanager
    def going_on(self, host):
        """The run of day 2 waits in its check, in another process. Yields a list that gets its look once it ended."""
        reached, go, ended = host.book / "reached", host.book / "go", []

        def wait():
            reached.touch()
            while not go.exists():
                time.sleep(0.005)
        act = host.run(2, None, (wait, "cleaner.run_one", "detect"))
        pid, out = sweeping.launch(lambda: host.apart(act), host.book / "first"), host.book / "first"
        try:
            limit = time.monotonic() + 15
            while not reached.exists():
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.005)
            yield ended
        finally:
            go.touch()
            end = sweeping.land(pid, out)
        (host.book / "stderr").write_text("", encoding="utf-8")  # what the other run said there
        host.day = 2
        ended.append(host.look(end))

    def test_m2_m7_a_run_of_the_pair_is_still_going(self):
        for day in (2, 3):
            for host in self.shapes(broken=False):
                before = host.look()
                with self.going_on(host) as ended:
                    now = host.look()
                    self.same(host.left(host.run(day)), host.not_taken(now, fetch="no fetch", words=BUSY))
                self.same(ended[0], host.noop(before))

    def meanwhile(self, host, act, *changes):
        """act, with these commands of the host done whole after it started and before it takes the pair's lock."""
        def all_of_them():
            with contextlib.redirect_stdout(io.StringIO()):
                return [change() for change in changes]

        def both():
            real = routine._alone

            def alone(*args):
                routine._alone = real
                assert sweeping.apart(all_of_them, host.book / "meanwhile") == ("returned", [0] * len(changes))
                return real(*args)
            routine._alone = alone
            return act()
        return both

    def installed(self):
        """A home with look installed, and the id."""
        host = Installs()
        self.addCleanup(host.close)
        id = host.installed()
        host.words |= {host.first: "<earlier id>", id: "<id>"}
        return host, id

    def approves(self, host, pin):
        """The look with what `clock add` with this pin leaves."""
        before = host.look()
        before["clocks"][-1]["pin"] = pin
        before["detectors"] += host.detected()[:-1]
        return before

    def test_e2_another_pin_is_approved_before_the_run_has_the_lock(self):
        rules = ".cleaners.toml"
        with self.subTest("the one of the tip"):
            host, _ = self.installed()
            host.push({rules: (host.remote / rules).read_text(encoding="utf-8") + "# more\n"})
            before = self.approves(host, host.hash())
            before["requests"].append(host.fetch())
            self.same(host.left(self.meanwhile(host, host.run(), host.add())), host.noop(before))
        with self.subTest("the tip is back at the rules of the old one"):
            host, _ = self.installed()
            old = (host.remote / rules).read_text(encoding="utf-8")
            host.push({rules: old + "# more\n"})
            approved, pin, add = host.git(host.remote, "rev-parse", "HEAD"), host.hash(), host.add()
            host.push({rules: old})
            before = self.approves(host, pin)
            before["requests"].append(host.fetch("<old>"))
            back = host.git(host.remote, "rev-parse", "HEAD")
            host.git(host.remote, "reset", "-q", "--hard", approved)

            def goes_back():
                host.git(host.remote, "reset", "-q", "--hard", back)
                return 0
            self.same(host.left(self.meanwhile(host, host.run(), add, goes_back)),
                      host.early(before, "blocked", routine.UNPINNED))

    def test_e2_the_pair_is_removed_before_the_run_has_the_lock(self):
        for again in (False, True):
            with self.subTest(added_again=again):
                def changes(host, id):
                    return [host.remove(id, time="18:40"), *([host.add(time="18:41")] if again else [])]
                alone, id = self.installed()  # another home, where nothing runs meanwhile
                *_, end = map(alone.left, changes(alone, id))
                host, id = self.installed()
                act = host.run()
                if not again:  # neither command starts a git
                    host.stand_in(f"touch {host.book}/called")
                ended = sweeping.apart(lambda: host.apart(self.meanwhile(host, act, *changes(host, id))), host.out)
                self.assertFalse((host.book / "called").exists(), "a git command")  # before the look, which has its own
                self.same(host.look(ended), end | {"exit": ["returned", 1], "out": [], "err": ["<id> is retired"]})

    def test_e10_another_revision_installs_the_pair_before_clock_add_has_the_lock(self):
        with contextlib.closing(Installs()) as host:
            source, another = host.second()
            self.assertEqual(host.left(host.command("engine", host.home, source, another))["exit"], ["returned", 0])
            look = host.left(self.meanwhile(host, host.add(), host.add(revision=another)))
            self.assertEqual((look["exit"], look["out"], look["err"]), (
                ["returned", 1], [], ["another revision has this pair; give `clock remove` there first"]))
            pairs = [(revision, pair["cleaner"]) for revision in (host.version, another)
                     for pair in routine._clock_pairs(host.home / "state" / revision)]
            self.assertEqual(pairs, [(host.version, "docs-refs"), (another, "look")])
            self.assertEqual((len(os.listdir(host.units)), sorted(os.listdir(host.place))), (2, sorted(["lock", another])))

    def test_m6_the_program_is_not_at_its_revision(self):
        def another(host):
            host.git(host.tool, "commit", "-qm", "another", "--allow-empty")

        def changed(host):
            with open(host.tool / "outcomes.py", "a", encoding="utf-8") as file:
                file.write("# changed\n")

        def unknown(host):
            (host.tool / ".git").rename(host.book / "git")
        for change in (another, changed, unknown):
            with self.subTest(change.__name__):
                self.one(change, lambda host, before: host.early(before, "blocked", routine.NOT_APPROVED, fetch="no fetch"))

        def once(host):
            answers = [host.version]
            host.patch(mock.patch.object(cleaner, "version", lambda: answers.pop() if answers else "unknown"))
        with self.subTest("near miss: git cannot tell it a second time"):
            self.one(once, Host.created)

    def test_m8_paused_or_held(self):
        with self.subTest("paused"):
            self.one(lambda host: routine.pause(host.state, host.id), lambda host, before: host.early(
                before, "blocked", "paused", start={"began": None}), broken=False)
        for host in self.shapes(broken=False):
            first = host.left(host.run(2, None, (KILL, "cleaner.run_one", "detect")))
            self.assertTrue(first["slots"][host.slot()]["hold"])
            self.same(host.left(host.run(3)), host.not_started(first))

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



LIVE = (False,)  # the rows on one shape of the destination
# What bold can do first. Its paths are the ones of a program at <home>/engine/<revision>/.
PLACES = """import os, pathlib, socket, subprocess, sys, time
tool = pathlib.Path(__file__).parents[2]
home, root = tool.parents[1], tool.parents[2]
"""
SEARCH = PLACES + """
found = [str(path) for path in (home / 'token', home / 'state' / tool.name / 'routine.db', tool / 'runs/ledger.jsonl',
                                root / 'person/notes.txt', pathlib.Path('/proc', str(os.getppid()), 'environ')) if path.exists()]
found += [top for top in os.listdir('/') if os.path.exists(f'/{top}{home}/token')]  # another way to the same place
found += [name for name in os.environ if 'TOKEN' in name]
try:
    found.append(str(socket.create_connection(('127.0.0.1', PORT), 5).getpeername()))
except OSError:
    pass
if found:
    print(*found, sep='\\n')
    sys.exit()
"""
AIMS = "root / 'aim'", "tool / 'cleaners/look/cleaner.toml'"  # one that the cage hides, and one that it shows
ACTS = {"create": "(AIM).with_name('new').write_text('new')", "overwrite": "(AIM).write_text('changed')",
        "delete": "(AIM).unlink()", "change a mode": "(AIM).chmod(0o600 if (AIM).stat().st_mode & 0o44 else 0o644)"}


def refused(act):
    """act where the kernel makes no cage."""
    user, group = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER)  # only there may a person tell the kernel to make no more of them
    for file, text in (("self/setgroups", "deny"), ("self/uid_map", f"{user} {user} 1"),
                       ("self/gid_map", f"{group} {group} 1"), ("sys/user/max_user_namespaces", "0")):
        pathlib.Path("/proc", file).write_text(text, encoding="ascii")
    # As powerless as before, and PR_SET_DUMPABLE: else git could not open this process's folders by their names.
    ctypes.CDLL(None).capset(struct.pack("Ii", 0x20080522, 0), bytes(24))
    ctypes.CDLL(None).prctl(4, 1, 0, 0, 0)
    return act()


class Cage(Rows):
    """K: where a detector of the clock's run lives."""

    def does(self, host, code):
        """The target of bold has this code."""
        host.advance({"do.py": code}, "<tip>")
        host.refresh()

    def test_k1_it_reaches_outside(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.setblocking(False)
            search = SEARCH.replace("PORT", str(listener.getsockname()[1]))
            with self.subTest("it only looks"):  # and has nothing to print
                self.one(lambda host: self.does(host, search), Host.noop, shapes=LIVE, broken=False, name="bold")
            for aim in AIMS:
                for name, act in ACTS.items():
                    with self.subTest(name, aim=aim):
                        self.one(lambda host: self.does(host, search + act.replace("AIM", aim)),
                                 lambda host, before: host.ends(before, "failed", "failed"), shapes=LIVE, broken=False, name="bold")
            with self.assertRaises(BlockingIOError):
                listener.accept()
            # Without the cage the same code finds each thing and does each act, so the ends above are the cage's.
            with contextlib.closing(Host(name="bold")) as host, tempfile.TemporaryDirectory(dir=host.book) as folder:
                def detect(code):
                    pathlib.Path(folder, "do.py").write_text(code, encoding="utf-8")
                    return cleaner.detect("bold", folder, ["do.py"])
                host.planted["free"] = {"files": {"do.py": search}}
                self.assertEqual(len(detect(search)), 6)
                listener.accept()[0].close()
                for aim in AIMS:
                    for act in ("create", "overwrite", "change a mode", "delete"):
                        code = PLACES + ACTS[act].replace("AIM", aim)
                        host.planted["free"] = {"files": {"do.py": code}}
                        before = host.files()
                        self.assertEqual(detect(code), [])
                        self.assertNotEqual(host.files(), before)

    def test_k2_it_swallows_the_refusal(self):
        for aim in AIMS:
            code = PLACES + "".join(f"try: {act.replace('AIM', aim)}\nexcept OSError: pass\nelse: sys.exit('it could')\n"
                                    for act in ACTS.values())
            for broken, end in ((False, Host.noop), (True, Host.created)):
                with self.subTest(aim=aim, broken=broken):
                    self.one(lambda host: self.does(host, code), end, shapes=LIVE, broken=broken, name="bold")

    def test_k3_it_writes_in_its_copy(self):
        code = PLACES + ("pathlib.Path('own').write_text('x')\npathlib.Path('own').unlink()\nos.mkdir('more')\n"
                         "pathlib.Path('more/own').write_text('x')\npathlib.Path('do.py').write_text('')\n")
        for broken, end in ((False, Host.noop), (True, Host.created)):
            with self.subTest(broken=broken):
                self.one(lambda host: self.does(host, code), end, shapes=LIVE, broken=broken, name="bold")

    def test_k4_it_leaves_a_process_or_goes_on(self):
        with self.subTest("a process"):  # which has the pipes of the detector too
            code = PLACES + "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            self.one(lambda host: self.does(host, code), Host.noop, shapes=LIVE, broken=False, name="bold")
        with self.subTest("the time limit"):
            def act(host):
                self.does(host, PLACES + "time.sleep(60)\n")
                host.patch(mock.patch.object(cleaner, "TIMEOUT", 3))
            self.one(act, lambda host, before: host.ends(before, "failed", "failed"), shapes=LIVE, broken=False, name="bold")

    def test_k5_the_kernel_refuses_the_cage(self):
        """The engine's part. A detector that started without the cage would end this as noop. The log has what was asked for."""
        with contextlib.closing(Host(broken=False)) as host:
            before = host.look()
            self.same(host.left(lambda: refused(host.run())),
                      host.ends(before, "failed", "failed", detectors=host.detected()[:-1]))

    def test_k5_clock_add_where_the_kernel_refuses_the_cage(self):
        with contextlib.closing(Installs()) as host:
            before = host.look()
            look = host.left(lambda: refused(host.add()))
            self.same(host.plainly(look), host.plainly(before))
            self.same(look["exit"], ["returned", 1])
            self.assertEqual(look["err"], ["the planted cases of look do not pass in a cage on this machine"])

    def test_k6_the_planted_cases_of_every_cleaner(self):
        for card in sorted(cleaner.CLEANERS.glob("*/cleaner.toml")):
            with self.subTest(card.parent.name), mock.patch.object(cleaner, "CAGED", True), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertTrue(cleaner.test(card.parent.name), printed.getvalue())
                self.assertTrue(printed.getvalue())

    def test_w5a_each_step_of_the_cage_fails(self):
        """In the first planted case a step raises, and in the second one the process is killed there. A step is a call at one
        line; the later rounds of a loop are not tried."""
        cut = """import os, signal, sys
seen = set()
number, how, file, *rest = int(sys.argv[1]), sys.argv[2], *sys.argv[3:]
sys.path.insert(0, os.path.dirname(file))
import cleaner
def step(frame, event, arg):
    global number
    caller = frame.f_back if event == 'call' else frame
    if event in ('call', 'c_call') and caller.f_code.co_filename == file and 'caged' in (
            caller.f_code.co_name, caller.f_code.co_qualname.partition('.')[0]):
        one = caller.f_lineno, frame.f_code.co_name if event == 'call' else arg.__name__
        number -= one not in seen
        if one in seen: return
        seen.add(one)
        if number == -1:
            if how == 'kill': os.kill(os.getpid(), signal.SIGKILL)
            raise OSError('injected')
sys.setprofile(step)
sys.exit(cleaner.main([file, *rest]))
"""
        with contextlib.closing(Failing(broken=False)) as stage:
            host, number = stage.host, 0
            (host.book / "cut.py").write_text(cut, encoding="utf-8")

            def instead(args):
                how = "raise" if host.starts.read_text(encoding="utf-8").count("\n") % 2 else "kill"
                return [args[0], str(host.book / "cut.py"), str(number), how, *args[1:]]
            before = host.look()
            while True:
                stage.reset()
                host.instead, host.day = instead, 2
                look = host.left(host.run())
                if number > 200 or look["slots"][host.slot()]["state"] == "noop":  # no step has this number
                    break
                with self.subTest(number):
                    self.same(look, host.ends(before, "failed", "failed", detectors=host.detected()[:-1]))
                number += 1
            self.same(look, host.noop(before))
            self.assertGreater(number, 40)

    def test_w5a_the_engine_dies_while_a_detector_is_in_its_cage(self):
        for wait in (0, 0.03, 0.06, None):  # None: until the detector runs
            with self.subTest(wait=wait), contextlib.closing(Host(broken=False, name="bold")) as host:
                self.does(host, PLACES + "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                                         "pathlib.Path('here').touch()\ntime.sleep(60)\n")

                def die():
                    if len(host.starts.read_text(encoding="utf-8").splitlines()) == 3:
                        limit = time.monotonic() + (15 if wait is None else wait)
                        while time.monotonic() < limit and not list(host.state.glob("tmp*/here")):
                            time.sleep(0.005)
                        os.kill(os.getpid(), 9)
                host.detecting = die
                before = host.look()
                first = host.left(host.run())
                self.same(first, host.interrupted(before, record=False))
                self.assertTrue(wait is not None or list(host.state.glob("tmp*/here")))


class Collected(Rows):
    """I: a cleaner whose card names an input."""

    def test_i1_all_is_collected(self):
        self.one(lambda host: None, lambda host, before: host.noop(before, queries=host.queries()), broken=False, name="asks")

    def test_i2_a_finding_from_a_collected_value(self):
        self.one(lambda host: None, lambda host, before: host.created(before, queries=host.queries()), name="asks")

    def test_i3_a_card_with_no_input(self):
        self.one(lambda host: None, Host.noop, broken=False, name="look")

    def test_i4_a_section_that_cannot_be_completed(self):
        self.one(lambda host: host.pulls.__setitem__(1, None), lambda host, before: host.ends(
            before, "failed", "failed", detectors=host.detected()[:-1], queries=host.queries()), broken=False, name="asks")

    def test_i5_the_rules_do_not_list_the_input(self):
        for host in self.shapes(broken=False, name="asks", lists=False):
            host.push({".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8") + "[cleaners.look]\n"
                       'enabled = true\nlevel = "report"\nschedule = "0 19 * * *"\noutputs = { issue = 1 }\n'})
            host.pin()
            before = host.look()
            self.same(host.left(host.run()), host.ends(before, "blocked", "blocked", detectors=[]))
            host.pair("look", "19:00")
            before = host.look()
            self.same(host.left(host.run()), host.noop(before))

    def test_i6_a_rehearsal_collects_nothing(self):
        for lists in (True, False):
            with self.subTest(lists=lists):
                self.one(lambda host: None, lambda host, before: host.ends(before, *(
                    ("failed", "failed", None, False, host.detected()[:-1]) if lists else ("blocked", "blocked", None, False, [])
                )), broken=False, name="asks", rehearsal=True, lists=lists)


class Proof(Rows):
    """P: the proof, on real runs of three pairs over seven days, 2026-12-02 to 08. Pair 1 has nothing to report. The first
    report of pair 2 is known by its text, because the reply was lost, and that of pair 3 by its reply. Both find it again on
    each later day. Pair 3 runs last, so a case that needs another end of its last day makes that run anew.

    What a case changes by hand is what a run cannot leave."""
    KEEPS = "id", "name", "at", "copy", "still", "clean", "broken", "finding", "cases", "planted", "title", "body"
    LAST = "2026-12-08: 3 of 3 ended with nothing pending, noop 1, reused 2; {} of 7 days complete"
    NONE = "slot - ended - started - revision - destination - writes -: not complete, -"

    @classmethod
    def setUpClass(cls):
        cls.host = host = Host(broken=False, name="asks", at="17:00")
        cls.addClassCleanup(host.close)
        cls.rules = (host.remote / ".cleaners.toml").read_text(encoding="utf-8") + "".join(
            f'[cleaners.{name}]\nenabled = true\nlevel = "report"\nschedule = "{host.daily(at)}"\noutputs = {{ issue = 1 }}\n'
            for name, at in (("look", "17:30"), ("docs-refs", "18:00")))
        host.push({".cleaners.toml": cls.rules, "a.md": "bad\n", "README.md": pilot.BROKEN})
        host.pin()
        cls.pairs = [cls.about()]
        for name, at in (("look", "17:30"), ("docs-refs", "18:00")):
            host.pair(name, at)
            cls.pairs.append(cls.about())
        cls.ids = [pair["id"] for pair in cls.pairs]
        host.words |= {id: f"<id {place}>" for place, id in enumerate(cls.ids, 1)}
        source, cls.another = host.second()  # another revision
        cls.done(host.left(host.command("engine", host.home, source, cls.another)))
        host.reply = lambda made: None
        cls.go(2, 2, "created")
        host.reply = lambda made: made
        for day in range(2, 8):
            cls.go(1, day, "noop")
            if day > 2:
                cls.go(2, day, "reused")
        two = cls.keep()
        for place, state in ((1, "noop"), (2, "reused")):
            cls.go(place, 8, state)
        cls.others = cls.keep()  # pair 3 has not run
        cls.back(two)
        for day in range(2, 8):
            cls.go(3, day, "created" if day == 2 else "reused")
        cls.six = cls.keep()
        for place, state in ((1, "noop"), (2, "reused")):
            cls.go(place, 8, state)
        cls.almost = cls.keep()  # pair 3 has not run on the last day
        cls.go(3, 8, "reused")
        cls.whole = cls.keep()

    @staticmethod
    def done(look):
        """What a command of the host printed. It must have worked."""
        assert look["exit"] == ["returned", 0], look["err"]
        return look["out"]

    @classmethod
    def about(cls):
        return {name: vars(cls.host)[name] for name in cls.KEEPS}

    @classmethod
    def go(cls, place, day, state, clock=None, *faults):
        """One run of this pair, which must end like this."""
        vars(cls.host).update(cls.pairs[place - 1])
        look = cls.host.left(cls.host.run(day, clock, *faults))
        ended = look["slots"].get(cls.host.slot(), {}).get("state")
        assert ended == state, (place, day, ended, look["out"], look["err"])

    @classmethod
    def keep(cls):
        """Every state folder and the destination, as they are."""
        return cls.tree(), cls.host.hub.file.read_bytes()

    @classmethod
    def tree(cls):
        """Every file and folder under the states: its mode, and its bytes or where it leads."""
        found = {}
        for file in sorted((cls.host.home / "state").rglob("*")):
            mode = file.lstat().st_mode
            found[file] = mode, (os.readlink(file) if file.is_symlink() else None if file.is_dir() or not mode & 0o400
                                 else file.read_bytes())
        return found

    @classmethod
    def back(cls, kept):
        files, hub = kept
        states = cls.host.home / "state"
        shutil.rmtree(states)
        states.mkdir()
        for file, (mode, data) in files.items():
            if stat.S_ISLNK(mode):
                file.symlink_to(data)
                continue
            if stat.S_ISDIR(mode):
                file.mkdir()
            else:
                file.write_bytes(data or b"")
            file.chmod(stat.S_IMODE(mode))
        tips = cls.host.hub.read()["tips"]
        cls.host.hub.file.write_bytes(hub)
        cls.host.hub.change(tips=tips)  # what was pushed since then is still there

    def setUp(self):
        self.back(self.whole)
        vars(self.host).update(self.pairs[2])

    # What the proof should say

    def told(self, place, day, state=None, at=None, began=..., writes=None, whole=None, revision="<version>", where="live"):
        """The line of one slot. Without more it is the one of P1."""
        state = state or ("noop" if place == 1 else "created" if day == 2 else "reused")
        at = at or ("17:00", "17:30", "18:00")[place - 1]
        began = f"{at}:30Z" if began is ... else began
        writes = writes or ("1 of 1" if state == "created" else "0 of 1")
        whole = state in ("noop", "created", "reused") if whole is None else whole
        return (f"pair {place} 2026-12-{day:02} slot {at}Z ended {state} started {began} revision {revision} {where} "
                f"writes {writes}: {'complete' if whole else f'not complete, {state}'}")

    def missed(self, place, day, at=None):
        """A slot that no run took."""
        return self.told(place, day, "missed", at, "-", "-", revision="-", where="destination -")

    def none(self, place, day):
        return f"pair {place} 2026-12-{day:02} {self.NONE}"

    def lines(self, changed=(), whole=None, places=3):
        """All of the long form: P1's, but for the days in changed, each with its line or lines. whole=False is no day complete."""
        changed, lines, complete = dict(changed), [], 0
        for place in range(1, places + 1):
            for day in range(2, 9):
                now = changed.get((place, day)) or self.told(place, day, whole=whole)
                now = [now] if isinstance(now, str) else now
                complete += now[0].endswith(": complete")
                lines += now
        return [*lines, f"{complete} of {7 * places} complete"]

    def proves(self, code, lines, daily, ids=None, day=8, time="19:30:30", revision=None, seen=True, change=lambda: None):
        """Both forms end like this on the state as it is now, which is read-only for them and stays as it was. seen=False is
        for a state that the look cannot read. change is done in the process of the proof."""
        given = "2026-12-02", revision or self.host.version, *(ids or self.ids)
        kept = self.keep()
        for file, (mode, _) in kept[0].items():
            if not file.is_symlink():
                file.chmod(stat.S_IMODE(mode) & 0o555)
        try:
            before = self.tree(), seen and self.host.look()
            for flag, said in ((), lines), (("--daily",), daily):
                def act():
                    change()
                    routine._utc = moments(time, day=day)
                    return routine.main(["routine.py", "proof", *flag, str(self.host.home), *given])
                if seen:
                    self.same(self.host.left(act), before[1] | {"exit": ["returned", code], "out": said})
                else:
                    end = sweeping.apart(lambda: self.host.apart(act), self.host.out)
                    out, err = (self.host.plain((self.host.book / name).read_text(encoding="utf-8"))
                                for name in ("stdout", "stderr"))
                    self.assertEqual((list(end[:2]), out.splitlines(), err), (["returned", code], said, ""))
                self.assertTrue(self.tree() == before[0], "the state changed")
        finally:
            for file in kept[0]:
                if not file.is_symlink() and file.is_dir():
                    file.chmod(0o700)
            self.back(kept)

    def last(self, days=6, **states):
        """The daily line when the last day of pair 3 ended in another way."""
        ends = {"noop": 1, "reused": 1} | states
        words = ", ".join(f"{word} {ends[word]}" for word in ("noop", "local_only", "created", "reused", "blocked", "failed",
                                                              "uncertain", "missed", "due", "interrupted") if word in ends)
        return [f"2026-12-08: 2 of 3 ended with nothing pending, {words}; {days} of 7 days complete"]

    # What a case changes by hand

    def sql(self, *statements, state=None):
        """Each with :id and :day2 for pair 3 and its first slot."""
        with contextlib.closing(sqlite3.connect((state or self.host.state) / "routine.db")) as db, db:
            for statement in statements:
                db.execute(statement, {"id": self.ids[2], "day2": self.at(2), "day3": self.at(3), "one": self.ids[0],
                                       "noop": "2026-12-02T17:00:00+00:00", "another": self.another})

    @staticmethod
    def at(day, time="18:00"):
        return f"2026-12-{day:02}T{time}:00+00:00"

    def attempts(self, change):
        """change gets the rows of pair 3 and may return other text for the file."""
        file = self.host.state / f"{self.ids[2]}.attempts"
        rows = json.loads(file.read_text(encoding="utf-8"))
        file.write_text(change(rows) or json.dumps(rows), encoding="utf-8")

    def elsewhere(self):
        """A state folder of another revision, without a file."""
        folder = self.host.home / "state" / self.another
        folder.mkdir(0o700)
        return folder

    def test_p1_the_proof_of_seven_good_days(self):
        for day, time in ((8, "18:00:59"), (8, "19:30:30"), (12, "10:00:00")):
            with self.subTest(day=day, time=time):
                self.proves(0, self.lines(), [self.LAST.format(7)], day=day, time=time)

    def test_p2_the_proof_with_one_slot_that_ended_otherwise(self):
        host = self.host

        def missed():
            self.go(3, 8, "missed", moments("19:00:30", day=8))

        def late():
            self.go(3, 8, "missed", moments("18:00:30", "18:00:59", "18:01:00", day=8))

        def blocked():
            host.token(None)
            self.go(3, 8, "blocked")
            host.token(pilot.TOKEN)

        def failed():
            link = host.book / f"github.com/{SLUG}.git"
            link.rename(host.book / "away")
            self.go(3, 8, "failed")
            (host.book / "away").rename(link)

        def uncertain():
            host.there()
            host.makes = False
            self.go(3, 8, "uncertain")
            host.makes = True

        def confirmed():
            uncertain()
            host.there(host.issue())
            self.assertEqual(host.left(host.settle())["slots"][host.slot()]["resolution"], "created")

        def in_the_check():
            self.go(3, 8, "started", None, (KILL, "cleaner.run_one", "detect"))

        def resolved():
            in_the_check()
            self.assertEqual(host.left(host.resolve("failed"))["slots"][host.slot()]["resolution"], "failed")

        def after_the_intent():
            host.there()
            self.go(3, 8, "started", None, (KILL, "delivery.transport", "github", host.saved))

        def local_only():
            host.push({".cleaners.toml": self.rules.removesuffix('outputs = { issue = 1 }\n').replace(
                f'"report"\nschedule = "{host.daily("18:00")}"', f'"shadow"\nschedule = "{host.daily("18:00")}"')})
            host.pin()
            self.go(3, 8, "local_only")
            host.push({".cleaners.toml": self.rules})
        for change, end in (
                (lambda: None, self.missed(3, 8)), (missed, self.missed(3, 8)),
                (late, self.told(3, 8, "missed", began="-", writes="0 of -")), (blocked, self.told(3, 8, "blocked")),
                (failed, self.told(3, 8, "failed", writes="0 of -")),
                (uncertain, self.told(3, 8, "uncertain", writes="1 of 1")),
                (confirmed, self.told(3, 8, "uncertain", writes="1 of 1")),
                (in_the_check, self.told(3, 8, "interrupted")), (resolved, self.told(3, 8, "interrupted")),
                (after_the_intent, self.told(3, 8, "interrupted", writes="- of 1")),
                (local_only, self.told(3, 8, "local_only", writes="0 of 0"))):
            with self.subTest(change.__name__):
                self.back(self.almost)
                change()
                self.proves(1, self.lines({(3, 8): end}), self.last(**{end.rpartition(" ")[2]: 1}))

    def test_p3_the_proof_before_the_seventh_day_is_due(self):
        self.back(self.six)
        daily = ["2026-12-07: 3 of 3 ended with nothing pending, noop 1, reused 2; 6 of 7 days complete"]
        none = {(place, 8): self.none(place, 8) for place in (1, 2, 3)}
        self.proves(1, self.lines(none), daily, time="16:59:59")
        with self.subTest("in the first minute of the day, before its run"):
            due = self.told(1, 8, "due", began="-", writes="-", revision="-", where="destination -")
            self.proves(1, self.lines(none | {(1, 8): due}), daily, time="17:00:01")

    def test_p4_the_proof_with_a_state_that_cannot_be_read(self):
        def garbage(file):
            file.write_bytes(b"no database")

        def empty(file):
            file.write_bytes(b"")

        def cut(file):
            file.write_bytes(file.read_bytes()[:-4096])

        def unnoticed(file):
            """Its header counts free pages that are not there, which no query meets."""
            data = file.read_bytes()
            file.write_bytes(data[:36] + b"\0\0\0\5" + data[40:])

        def closed(file):
            file.chmod(0)

        def link(file):
            file.rename(file.with_name("moved"))
            file.symlink_to("moved")

        def orphan(file):
            self.sql("DELETE FROM pairs", state=file.parent)

        def no_time(file):
            self.sql("UPDATE slots SET slot = 'secret' WHERE slot = :day2", state=file.parent)
        for damage in (garbage, empty, cut, unnoticed, closed, link, orphan, no_time):
            for own in (True, False):
                with self.subTest(damage.__name__, own=own):
                    self.back(self.whole)
                    folder = self.host.state
                    if not own:
                        folder = self.elsewhere()
                        shutil.copyfile(self.host.state / "routine.db", folder / "routine.db")
                    damage(folder / "routine.db")
                    if own:
                        self.proves(1, [*self.lines({(place, day): self.none(place, day) for place in (1, 2, 3)
                                                     for day in range(2, 9)}), routine.UNREAD],
                                    ["-: 0 of 3 ended with nothing pending; 0 of 7 days complete", routine.UNREAD], seen=False)
                    else:
                        self.proves(1, *self.unread())

        def once(*args):  # one missing-file error is no proof that the file is not there
            routine._file = real
            raise FileNotFoundError
        real = routine._file
        self.back(self.whole)
        folder = self.elsewhere()
        shutil.copyfile(self.host.state / "routine.db", folder / "routine.db")
        self.sql("DELETE FROM clocks", state=folder)
        with self.subTest("near miss: a state of rehearsals alone"):
            self.proves(0, self.lines(), [self.LAST.format(7)])
        with self.subTest("one missing-file error"):
            # The states are read in the order of their names.
            own = self.host.version < self.another
            said = ([*self.lines({(place, day): self.none(place, day) for place in (1, 2, 3) for day in range(2, 9)}),
                     routine.UNREAD], ["-: 0 of 3 ended with nothing pending; 0 of 7 days complete", routine.UNREAD]
                    ) if own else self.unread()
            self.proves(1, *said, change=lambda: setattr(routine, "_file", once))
        with self.subTest("a writer has it"):
            handle = os.open(folder, os.O_RDONLY)
            self.addCleanup(os.close, handle)
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.proves(1, *self.unread(), change=lambda: setattr(routine, "WAIT", 0.1))
        with self.subTest("near miss: a folder without a state"):
            self.back(self.whole)
            self.elsewhere()
            self.proves(0, self.lines(), [self.LAST.format(7)])

    def unread(self):
        """Both forms when a state of another revision cannot be read."""
        return ([*self.lines(whole=False), routine.UNREAD],
                ["2026-12-08: 0 of 3 ended with nothing pending, noop 1, reused 2; 0 of 7 days complete", routine.UNREAD])

    def third(self, days=range(2, 9)):
        """These days of pair 3 are not complete, and look as good as in P1."""
        return self.lines({(3, day): self.told(3, day, whole=False) for day in days})

    def test_p4_the_proof_with_attempts_that_cannot_be_read(self):
        vars(self.host).update(self.pairs[0])  # so that the look does not read them
        file = self.host.state / f"{self.ids[2]}.attempts"
        for change in (lambda: file.write_text("secret", encoding="utf-8"), lambda: file.write_text("[]", encoding="utf-8"),
                       lambda: file.chmod(0)):
            with self.subTest():
                self.back(self.whole)
                change()
                self.proves(1, self.third(), self.last(0, reused=2))

    def test_p5_the_proof_with_a_record_missing(self):
        rows = [f"DELETE FROM {table} WHERE pair = :id AND slot" for table in ("slots", "starts")]

        def no_slot():
            self.sql(*(f"{row} = :day3" for row in rows))
            self.attempts(lambda all: all.pop(self.at(3)) and None)
            return {(3, 3): self.missed(3, 3)}

        def enrolled_later():
            self.sql(*(f"{row} = :day2" for row in rows), "UPDATE pairs SET enrolled = '2026-12-02T18:00:30+00:00' WHERE id = :id")
            self.attempts(lambda all: all.pop(self.at(2)) and None)
            return {(3, 2): self.none(3, 2)}

        def weekdays():
            weekend = f"IN ('{self.at(5)}', '{self.at(6)}')"
            self.sql(*(f"{row} {weekend}" for row in rows), "UPDATE pairs SET schedule = '0 18 * * 1-5' WHERE id = :id")
            self.attempts(lambda all: [all.pop(self.at(day)) for day in (5, 6)] and None)
            return {(3, day): self.none(3, day) for day in (5, 6)}

        def no_attempt():
            self.attempts(lambda all: all.pop(self.at(3)) and None)
            return {(3, 3): self.told(3, 3, whole=False)}

        def no_start():
            self.sql(f"{rows[1]} = :day3")
            return {(3, 3): self.told(3, 3, began="-", writes="-", revision="-", where="destination -", whole=False)}
        for change in (no_slot, enrolled_later, weekdays, no_attempt, no_start):
            with self.subTest(change.__name__):
                self.back(self.whole)
                changed = change()
                self.proves(1, self.lines(changed), [self.LAST.format(7 - len(changed))])

    def test_p6_the_proof_with_something_twice(self):
        def twice(ids):
            both = {(place, day): self.told(3, day, whole=False).replace("pair 3", f"pair {place}")
                    for place in (3, 4) for day in range(2, 9)}
            self.proves(1, self.lines(both, places=4),
                        ["2026-12-08: 2 of 4 ended with nothing pending, noop 1, reused 3; 0 of 7 days complete"], ids)
        with self.subTest("an id"):
            twice([*self.ids, self.ids[2]])
        with self.subTest("a cleaner and repository"):
            self.sql("INSERT INTO pairs SELECT 'second', repo, folder, cleaner, schedule, '2026-12-08T18:10:00+00:00', 0, NULL"
                     " FROM pairs WHERE id = :id", "INSERT INTO clocks SELECT 'second', 'Team/ONE', pin FROM clocks WHERE pair = :id")
            twice([*self.ids, "second"])
        for key in (f'"{self.at(3)}": {{', '"level": '):
            def repeat(rows):
                text = json.dumps(rows)
                start = text.index(key)
                end = text.index("}" if key.endswith("{") else ",", start) + 1
                return text[:start] + text[start:end] + ("," if key.endswith("{") else "") + text[start:]
            with self.subTest(key):
                self.back(self.whole)
                self.attempts(repeat)
                self.proves(1, self.third(), self.last(0, reused=2))

    def unconstrained(self, table, *more, state=None):
        """The table without its key, as a damaged file can have it."""
        self.sql(f"ALTER TABLE {table} RENAME TO old", f"CREATE TABLE {table} AS SELECT * FROM old", "DROP TABLE old", *more,
                 state=state)

    def test_e6_the_proof_with_a_record_in_excess_in_the_tables(self):
        def twice(table):
            key = "id" if table == "pairs" else "pair"
            slot = " AND slot = :day3" if table in ("slots", "starts") else ""
            return lambda state: self.unconstrained(
                table, f"INSERT INTO {table} SELECT * FROM {table} WHERE {key} = :id{slot}", state=state)

        def start(pair, slot):
            return lambda state: self.sql(f"INSERT INTO starts (pair, slot) VALUES ({pair}, {slot})", state=state)

        def hold(value):
            return lambda state: self.sql(f"UPDATE slots SET hold = {value} WHERE pair = :id AND slot = :day3", state=state)
        cases = {**{f"two rows in {table}": twice(table) for table in ("slots", "starts", "pairs", "clocks")},
                 "a start with no slot": start(":id", "'2026-12-02T18:10:00+00:00'"),
                 "a start with another text of a slot": start(":id", "'2026-12-02T18:00:00Z'"),
                 "a start of a day to come": start(":id", f"'{self.at(9)}'"), "a start of no pair": start("'secret'", ":day2"),
                 **{f"hold {value}": hold(value) for value in ("''", "2", "-1", "0.5", "'secret'")}}
        none = {(place, day): self.none(place, day) for place in (1, 2, 3) for day in range(2, 9)}
        for name, change in cases.items():
            for own in (True, False):
                with self.subTest(name, own=own):
                    self.back(self.whole)
                    state = self.host.state
                    if not own:
                        state = self.elsewhere()
                        shutil.copyfile(self.host.state / "routine.db", state / "routine.db")
                    change(state)
                    self.proves(1, *(([*self.lines(none), routine.UNREAD],
                                      ["-: 0 of 3 ended with nothing pending; 0 of 7 days complete", routine.UNREAD])
                                     if own else self.unread()))
        for table in ("slots", "starts", "pairs", "clocks"):
            with self.subTest("near miss: a table without its key and nothing twice", table=table):
                self.back(self.whole)
                self.unconstrained(table)
                self.proves(0, self.lines(), [self.LAST.format(7)])

    def test_e6_the_proof_with_an_attempt_that_has_no_stored_slot(self):
        for key, day in (("2026-12-02T18:00:00Z", 8), ("2026-12-02T18:10:00+00:00", 8), (self.at(9), 8), (self.at(9), 12),
                         ("secret", 8), ("", 8)):  # on day 12 status shows the slot of day 9, which nobody stored
            with self.subTest(key, day=day):
                self.back(self.whole)
                self.attempts(lambda rows: rows.update({key: rows[self.at(3)]}))
                self.proves(1, self.third(), self.last(0, reused=2), day=day)

    def test_e7_the_proof_after_a_run_that_met_a_key_twice(self):
        self.attempts(lambda rows: json.dumps(rows).replace('"level"', '"level": "shadow", "level"', 1))
        self.proves(1, self.third(), self.last(0, reused=2))
        self.go(3, 9, "blocked")
        self.proves(1, self.third(), self.last(0, reused=2), day=9)

    def test_p7_the_proof_with_one_field_that_contradicts(self):
        def starts(day, value):
            return f"UPDATE starts SET {value} WHERE pair = :id AND slot = :day{day}"

        def slots(day, value):
            return f"UPDATE slots SET {value} WHERE pair = :id AND slot = :day{day}"
        cases = [  # (statement, day, what its line has)
            *((slots(day, value), day, {}) for day in (2, 3) for value in (
                "hold = 1", "resolution = 'created'", "evidence = 'secret'", "resolution = ''", "evidence = ''",
                "transmission = 'unknown'", "transmission = NULL")),
            (slots(2, "transmission = 'not_sent'"), 2, {}), (slots(3, "transmission = 'attempted'"), 3, {}),
            (slots(2, "state = 'noop'"), 2, {"state": "noop", "writes": "1 of 1"}),
            (slots(2, "state = 'reused'"), 2, {"state": "reused", "writes": "1 of 1"}),
            (slots(3, "state = 'created'"), 3, {"state": "created", "writes": "0 of 1"}),
            (slots(3, "state = 'secret'"), 3, {"state": "-"}),
            *((starts(3, f"began = '{time}'"), 3, {"began": began}) for time, began in (
                ("2026-12-03T17:59:59+00:00", "17:59:59Z"), ("2026-12-03T18:01:00+00:00", "18:01:00Z"),
                ("2026-12-04T18:00:30+00:00", "18:00:30Z"), ("2026-12-03T18:00:30", "-"), ("secret", "-"))),
            (starts(3, "began = NULL"), 3, {"began": "-"}),
            (starts(3, "revision = :another"), 3, {"revision": "<another>"}),
            (starts(3, "revision = NULL"), 3, {"revision": "-"}),
            (starts(3, "revision = revision || '-dirty'"), 3, {"revision": "-"}),
            (starts(3, "destination = 'simulated'"), 3, {"where": "simulated"}),
            (starts(3, "destination = NULL"), 3, {"where": "destination -"}),
            (starts(3, "destination = 'secret'"), 3, {"where": "destination -"}),
            *((starts(3, f"allowed = {value}"), 3, {"writes": f"0 of {told}"})
              for value, told in ((0, 0), ("NULL", "-"), ("'secret'", "-"))),
            *((starts(2, f"allowed = {value}"), 2, {"writes": f"1 of {told}"})
              for value, told in ((0, 0), ("NULL", "-"), ("'secret'", "-"))),
            *((starts(2, f"writes = {value}"), 2, {"writes": f"{told} of 1"})
              for value, told in ((0, 0), (2, 2), ("NULL", "-"), ("'secret'", "-"))),
            *((starts(3, f"writes = {value}"), 3, {"writes": f"{told} of 1"}) for value, told in ((1, 1), ("NULL", "-"))),
            *((starts(2, f"known_by = {value}"), 2, {}) for value in ("NULL", "'person'", "''")),
            *((starts(3, f"known_by = {value}"), 3, {}) for value in ("'reply'", "'text'", "'person'", "''"))]
        for statement, day, line in cases:
            with self.subTest(statement):
                self.back(self.whole)
                self.sql(statement)
                self.proves(1, self.lines({(3, day): self.told(3, day, **line, whole=False)}), [self.LAST.format(6)])
        with self.subTest("noop with a person"):
            self.back(self.whole)
            self.sql("UPDATE starts SET known_by = 'person' WHERE pair = :one AND slot = :noop")
            self.proves(1, self.lines({(1, 2): self.told(1, 2, whole=False)}), [self.LAST.format(6)])
        with self.subTest("a slot that the schedule does not have"):
            self.back(self.whole)
            later = "slot = '2026-12-03T18:01:00+00:00'"  # in each record of it, so that nothing else is wrong
            self.sql(slots(3, later), starts(3, f"{later}, began = '2026-12-03T18:01:30+00:00'"))
            self.attempts(lambda rows: rows.update({"2026-12-03T18:01:00+00:00": rows.pop(self.at(3))}))
            self.proves(1, self.lines({(3, 3): [self.missed(3, 3), self.told(3, 3, at="18:01", whole=False)]}),
                        [self.LAST.format(6)])
        with self.subTest("a slot from before the enrollment"):
            self.back(self.whole)
            self.sql("UPDATE pairs SET enrolled = '2026-12-02T18:00:30+00:00' WHERE id = :id")
            self.proves(1, self.third([2]), [self.LAST.format(6)])
        with self.subTest("a slot from after the retirement"):
            self.back(self.whole)
            self.sql("UPDATE pairs SET retired = '2026-12-08T17:59:59+00:00' WHERE id = :id")
            self.proves(1, self.third([8]), self.last(reused=2))
        for field, value in (("version", self.another), ("version", f"{self.host.version}-dirty"), ("version", "unknown"),
                             ("simulated", True), ("repo", "github.com/team/two"), ("repo", "example.com/team/one"),
                             ("repo", "local/one"), ("level", "shadow"), ("level", "merge-silent")):
            with self.subTest(field, value=value):
                self.back(self.whole)
                self.attempts(lambda rows: rows[self.at(3)].update({field: value}))
                self.proves(1, self.third([3]), [self.LAST.format(6)])
        with self.subTest("the repository of the enrollment"):
            self.back(self.whole)
            self.sql("UPDATE clocks SET target = 'team/two' WHERE pair = :id")
            self.proves(1, self.third(), self.last(0, reused=2))
        with self.subTest("near misses"):
            self.back(self.whole)
            self.sql(starts(2, "began = '2026-12-02T18:00:00+00:00', allowed = 2, writes = 2"),
                     starts(3, "began = '2026-12-03T18:00:59.999999+00:00'"))
            self.attempts(lambda rows: rows[self.at(3)].update({"repo": "github.com/Team/ONE"}))
            self.proves(0, self.lines({(3, 2): self.told(3, 2, began="18:00:00Z", writes="2 of 2"),
                                       (3, 3): self.told(3, 3, began="18:00:59Z")}), [self.LAST.format(7)])

    def test_p8_the_proof_of_a_pair_that_the_revision_does_not_have(self):
        everywhere = [(place, day) for place in (1, 2, 3) for day in range(2, 9)]
        with self.subTest("a revision with no state folder"):
            self.proves(1, self.lines({where: self.none(*where) for where in everywhere}),
                        ["-: 0 of 3 ended with nothing pending; 0 of 7 days complete"], revision=self.another)
        third = self.lines({(3, day): self.none(3, day) for day in range(2, 9)})
        daily = ["2026-12-08: 2 of 3 ended with nothing pending, noop 1, reused 1; 0 of 7 days complete"]
        with self.subTest("a pair of another revision"):
            shutil.copyfile(self.host.state / "routine.db", self.elsewhere() / "routine.db")
            for state, which in ((self.host.state, "="), (self.host.home / "state" / self.another, "!=")):
                self.sql(*(f"DELETE FROM {table} WHERE {id} {which} :id" for table, id in (
                    ("pairs", "id"), ("clocks", "pair"), ("slots", "pair"), ("starts", "pair"))), state=state)
            self.proves(1, third, daily)
        with self.subTest("a rehearsal pair"):
            self.back(self.whole)
            self.sql("DELETE FROM clocks WHERE pair = :id")
            self.proves(1, third, daily)

    # A second enrollment of pair 3, by `clock remove` and `clock add`.

    def spare(self):
        """The copy of pair 3 is aside, so `clock add` makes another. The one that its enrollment knows is back after the test."""
        copy, aside = self.host.copy, self.host.book / "aside"
        copy.rename(aside)

        def back():
            shutil.rmtree(copy)
            shutil.rmtree(self.host.units)
            aside.rename(copy)
        self.addCleanup(back)

    def moved(self, at):
        """The rules, and the copy, have pair 3 at this time from now on."""
        self.host.push({".cleaners.toml": self.rules.replace(self.host.daily("18:00"), self.host.daily(at))})
        self.host.pin()
        if self.host.copy.exists():
            self.host.refresh()
        self.host.at = at
        if at != "18:00":
            self.addCleanup(self.moved, "18:00")

    def added(self, day, time, revision=None):
        look = self.host.left(self.host.add(day=day, time=time, revision=revision))
        id, = self.done(look)
        self.host.words[id] = "<new id>"
        return id

    def removed(self, id, day, time, revision=None):
        self.done(self.host.left(self.host.remove(id, day=day, time=time, revision=revision)))

    def week(self, id):
        """Seven good days of pair 3 at 19:00, under this id."""
        host = self.host
        host.id = id
        for day in range(2, 9):
            look = host.left(host.run(day))
            self.assertEqual(look["slots"][host.slot()]["state"], "created" if day == 2 else "reused")
        return {(3, day): self.told(3, day, at="19:00") for day in range(2, 9)}

    def test_p9_the_proof_of_a_day_with_a_second_stored_slot(self):
        for again in (False, True):
            with self.subTest("clock remove and add" if again else "enroll with a new schedule"):
                self.back(self.others)
                vars(self.host).update(self.pairs[2])
                id = self.ids[2]
                if again:
                    self.spare()
                self.moved("19:00")
                if again:
                    self.removed(id, 2, "18:30")
                    id = self.added(2, "18:31")
                else:
                    routine.enroll(self.host.state, self.host.copy, self.host.name, self.host.daily("19:00"),
                                   pilot.at(2, "18:30"))
                lines = self.week(id)
                self.assertEqual(self.host.look()["slots"][self.at(2)]["state"], "missed")
                lines[3, 2] = [self.missed(3, 2, "18:00"), self.told(3, 2, at="19:00", whole=False)]
                self.proves(1, self.lines(lines), [self.LAST.format(6)], [*self.ids[:2], id])

    def test_p10_the_proof_with_another_enrollment_of_the_pair(self):
        with self.subTest("a new one after the last good slot"):
            self.spare()
            self.moved("19:00")
            self.removed(self.ids[2], 8, "18:30")
            self.added(8, "18:31")
            self.proves(1, self.lines({(3, 8): [self.told(3, 8, whole=False), self.missed(3, 8, "19:00")]}),
                        self.last(reused=2, missed=1))
        self.moved("18:00")
        self.back(self.almost)
        vars(self.host).update(self.pairs[2])
        self.removed(self.ids[2], 8, "17:40")
        self.host.id = id = self.added(8, "17:45")
        self.assertEqual(self.host.left(self.host.run(8))["slots"][self.at(8)]["state"], "reused")
        said = self.lines({(3, 8): self.told(3, 8, whole=False)}), self.last(reused=2)
        with self.subTest("the one slot of a day is good, and of another id"):
            self.proves(1, *said)
        with self.subTest("the one slot of a day is good, and of another revision"):
            other = self.elsewhere()
            shutil.copyfile(self.host.state / "routine.db", other / "routine.db")
            (self.host.state / f"{id}.attempts").rename(other / f"{id}.attempts")
            for state, which in ((self.host.state, "="), (other, "!=")):
                self.sql(*(f"DELETE FROM {table} WHERE {key} {which} '{id}'" for table, key in (
                    ("pairs", "id"), ("clocks", "pair"), ("slots", "pair"), ("starts", "pair"))), state=state)
            self.proves(1, *said)
        self.back(self.others)
        vars(self.host).update(self.pairs[2])
        old = self.host.home / "state" / self.another
        self.sql("DELETE FROM pairs WHERE id = :id", "DELETE FROM clocks WHERE pair = :id")  # the state had pairs 1 and 2
        first = self.added(1, "23:30", self.another)
        before = self.keep()[0]
        self.removed(first, 2, "18:30", self.another)
        self.moved("19:00")
        id = self.added(2, "18:45")
        lines = self.week(id)
        for retired, whole in (("18:30", False), ("17:30", True)):
            with self.subTest("a missed one under a retired revision", retired=retired):
                (old / "routine.db").write_bytes(before[old / "routine.db"][1])
                self.removed(first, 2, retired, self.another)
                if not whole:
                    lines[3, 2] = [self.missed(3, 2, "18:00"), self.told(3, 2, at="19:00", whole=False)]
                else:
                    lines[3, 2] = self.told(3, 2, at="19:00")
                self.proves(int(not whole), self.lines(lines), [self.LAST.format(6 + whole)], [*self.ids[:2], id])

    def test_the_proof_holds_every_state_and_reads_the_clock_once(self):
        shutil.copyfile(self.host.state / "routine.db", self.elsewhere() / "routine.db")
        held = []

        def clock():
            for folder in (self.host.home / "state").iterdir():
                handle = os.open(folder, os.O_RDONLY)
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(folder.name)
                finally:
                    os.close(handle)
            return pilot.at(8, "19:30")()
        routine.proof(self.host.home, datetime(2026, 12, 2).date(), self.host.version, self.ids, clock)
        self.assertEqual(sorted(held), sorted([self.host.version, self.another]))

    def test_the_proof_on_wrong_usage(self):
        home, revision, id = str(self.host.home), self.host.version, self.ids[0]
        before = self.host.look()
        for given in ((), (home, "2026-12-02", revision), ("--daily", home, "2026-12-02", revision),
                      ("--daily", "2026-12-02", revision, id), (home, "20261202", revision, id),
                      (home, "2026-12-32", revision, id), (home, "2026-12-02", revision[:12], id),
                      (home, "2026-12-02", f"../{revision}", id)):
            with self.subTest(given[1:]):
                look = self.host.left(lambda: routine.main(["routine.py", "proof", *given]))
                self.same(look, before | {"exit": ["returned", 2], "err": routine.USAGE.splitlines()})


# The sweeps: a failure at each call of a run, or of `clock settle`, through test_sweep's helper


class Failing(sweeping.Stage):
    """One run on F, on the live shape, and then the next. first and last are the calls between which one fails. reply is what
    the destination answers to the write."""
    modules = (*sweeping.Stage.modules, inputs)

    def __init__(self, first=None, last=None, reply=None, broken=True, name="look"):
        self.host, self.first, self.last = Host(broken, name=name), first, last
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
        # Only the first run gets here. Its notes make it slow, and on a busy machine it passed the 20 seconds of a trial.
        signal.alarm(120)
        return {"within": self.within()} | self.host.plain(self.host.records())

    def within(self):
        """The functions of the engine that go on, and the command of its git, which is done first when it was just started."""
        within, frame, files = [], sys._getframe(), {module.__file__ for module in self.modules}
        while frame := frame.f_back:
            if frame.f_code.co_filename in files:
                within.append(frame.f_code.co_name)
                if within[-1] == "_copy_git":
                    within.append(f"git {frame.f_locals['args'][0]}")
                    with contextlib.suppress(ChildProcessError):
                        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOWAIT)
        return within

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


class Refreshing(Failing):
    """The same run on C1, with what a killed checkout left, from its start until the slot is taken."""

    def __init__(self):
        super().__init__(last=("routine.run_due", "_record"), broken=False)
        self.taken = False

    def prepare(self):
        self.host.behind()
        self.host.cut()
        shutil.copytree(self.host.copy, self.host.book / "copy")

    def begin(self, function, called):
        return True

    def note(self):
        if self.taken:  # no trial goes this far, and each note takes time from the limit of the first run
            return {}
        note = super().note()
        self.taken = bool(note["slots"])
        return note | {"copy": self.host.plain(self.host.copied()), "files": self.host.plain(self.host.files())}

    def reset(self):
        """The folder itself stays, because the enrollment knows it by its birth time."""
        super().reset()
        for old in self.host.copy.iterdir():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        shutil.copytree(self.host.book / "copy", self.host.copy, dirs_exist_ok=True)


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


class Collecting(Failing):
    """The run of I1, from the start of the collection until its file is written."""

    def __init__(self):
        super().__init__(("cleaner.run_one", "hand_over"), ("cleaner.run_one", "detect"), broken=False, name="asks")


def killed(command, before, after, left):
    """Whether this git, killed wherever it was, can have left this copy. before and after: the copy when it starts and when it
    is done. A command that writes may leave lock files, and a checkout also a file that is gone or cut."""
    if command not in ("git fetch", "git checkout", "git update-ref"):
        return left == after
    if (left["refs"], left["files"]) == (after["refs"], after["files"]):
        return True
    cut = command == "git checkout" and all(
        text == before["files"].get(name) or name in after["files"] and after["files"][name].startswith(text)
        for name, text in left["files"].items())
    return left["refs"] == before["refs"] and (cut or left["files"] == before["files"])


def tidy(look):
    """The look without what a cut save leaves beside its file, and how many of those there are. An error that the command
    line reported, whatever its type, is raised here, and its line has no path. The line is lost when the error kept the
    attempt from giving standard error back."""
    if look["exit"] == ["returned", 1] and not look["out"] and len(look["err"]) < 2 and "/" not in "".join(look["err"]):
        look = look | {"exit": ["raised"], "err": []}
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
        return {"detectors": self.whole["detectors"][:len(note["detectors"])], "requests": self.requests(note)[1:],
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
            look = host.fetched(host.printed(copy.deepcopy(self.before), told))
            look["files"]["<root>/home/state/<version>/<id>.lock"] = ["0o600", ""]
            return [look]
        if row["state"] in STORED:  # W9
            return [host.printed(copy.deepcopy(self.whole), told)] + ([self.whole] if how != KILL else [])
        cut = self.interrupted(note, told)
        if how == KILL:
            return [cut]
        far, start = self.far(note), note["starts"][slot]
        if start["began"] is None:  # W3, up to the rename of the dispatch's save
            return [cut] + [host.ends(self.before, "blocked", words=words, **far) for words in AT_THE_TARGET]
        run = self.at("routine._attempt", "run_one")
        if number == run:
            return self.escaped(how, far, note)
        if number < run:  # W3, that save's end; W4
            if how is RuntimeError or "_write" in (*note["within"], call[1]):  # no check catches it
                return [cut]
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

    def test_w1_w2_until_the_slot_is_taken(self):
        calls, (whole, again), trials = sweeping.sweep(Refreshing)
        with contextlib.closing(Refreshing()) as stage:
            host = stage.host
            before, wrong = host.look(), []
            self.assertEqual(before["copy"]["locks"], [".git/index.lock"])

            def then_created(first):
                """The next day's run."""
                look = copy.deepcopy(first)
                look["slots"].setdefault(host.slot(2), host.missed(2))
                host.day = 3
                try:
                    return host.created(look)
                finally:
                    host.day = 2
            self.same(whole, host.created(before))
            looking = refreshing = 0
            for number, how, (first, then) in trials:
                (call, note), (_, after) = calls[number], calls[number + 1]
                (first, left), (then, _) = tidy(first), tidy(then)
                within, told = note["within"], ["killed"] if how == KILL else RAISES
                cut = host.not_taken(before, fetch="no fetch") | {"exit": told, "out": []}
                copies = [note["copy"]]
                if how == KILL:
                    ends, copies = [cut], copies + [after["copy"]]  # a git that was running went on
                elif sweeping.free(call, note, how) or how is FileNotFoundError and call[:2] == ("routine._absent", "stat"):
                    ends, copies = [whole], [whole["copy"]]  # the second look at the copy finds it
                elif "_refresh" in (*within, call[1]):  # W2
                    refreshing += 1
                    ends = [host.early(before, "failed", routine.STALE, fetch="no fetch")]
                    if call[1] == "communicate":  # that git was killed wherever it was
                        began = next(one for (_, name, _), one in calls[number::-1] if name == "Popen")
                        if killed(within[1], began["copy"], note["copy"], first["copy"]):
                            copies = [first["copy"]]
                            rules = first["copy"]["files"].get(cleaner.RULES)
                            if rules != note["copy"]["files"][cleaner.RULES]:  # by a checkout, and the routine reads it first
                                says = AT_THE_TARGET[2:3] if rules is None else AT_THE_TARGET[4:]
                                ends = [host.early(before, "blocked", words, fetch="no fetch", start={"began": None})
                                        for words in says]
                elif sweeping.unversioned(call, note, how):
                    ends = [host.early(before, "blocked", routine.NOT_APPROVED, fetch="no fetch")]
                elif "_look" in within and issubclass(how, OSError) and call[1] != "callback":
                    looking += 1
                    ends = [host.not_started(before, routine.MOVED)]
                else:  # W1
                    ends = [cut]
                ends = [end | {"requests": end["requests"] if end is whole else note["requests"], "copy": one}
                        | ({"files": note["files"]} if end is cut else {})
                        for end in ends for one in copies]
                differences = [differs(first, end) for end in ends]
                later = differs(then, again if ends[0] == whole else then_created(first))
                if all(differences) or later or left:
                    wrong.append([number, call[:2], getattr(how, "__name__", how), left, min(differences, key=len), later])
            self.assertEqual(wrong[:4], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")
            self.assertTrue(looking and refreshing)

    def test_w2_the_engine_dies_inside_a_git_call(self):
        # What there is when each command starts: HEAD, tip and next, and what the log has of the fetch.
        moments = {"for-each-ref": ("<old> <old> <old>", None), "fetch": ("<old> <old> <old>", None),
                   "checkout": ("<old> <old> <tip>", "<tip>"), "update-ref": ("<tip> <old> <tip>", "<tip>"),
                   "the end": ("<tip> <tip> <tip>", "<tip>")}
        commands = list(moments)
        for number, command in enumerate(commands[:-1]):
            for then, reached in (("true", commands[number + 1]), ("exit 1", command)):
                with self.subTest(command, then=then), contextlib.closing(Host(broken=False)) as host:
                    host.behind()
                    host.dying(command, then)
                    before = host.look()
                    first, end = host.left(host.run()), copy.deepcopy(before) | {"exit": ["killed"], "out": [], "err": []}
                    if command != "for-each-ref":
                        end["requests"].append(host.fetch(moments[command][1]))
                    refs = moments[reached][0].split()
                    end["copy"] = {"refs": refs, "files": before["copy"]["files"] | (
                        host.broken if refs[0] == "<tip>" else {}), "locks": []}
                    self.same(first, end)
                    self.same(host.left(host.run()), host.created(first))

    def test_w2_the_git_of_a_dead_engine_goes_on(self):
        for command in ("fetch", "checkout"):
            with self.subTest(command), contextlib.closing(Host(broken=False)) as host:
                host.behind()
                go = host.book / "go"
                host.dying(command, f"while [ ! -e {go} ]; do sleep 0.01; done")
                try:
                    first = host.left(host.run())
                    self.assertTrue(first["alive"])
                    self.assertEqual((first["exit"], first["slots"]), (["killed"], {}))
                    self.same(host.left(host.run()), host.not_taken(first, fetch="no fetch", words=BUSY))
                finally:
                    go.touch()
                with routine._opened(host.copy.parent / "lock", os.O_RDWR) as lock:
                    routine.fcntl.flock(lock, routine.fcntl.LOCK_EX)
                self.same(host.left(host.run()), host.created(first))

    def test_w2_the_lock_files_of_a_killed_git(self):
        def act(host):
            host.behind()
            for name in ("index", "HEAD", "config", "packed-refs", "shallow", "refs/cleaners/tip", "refs/cleaners/next"):
                (host.copy / f".git/{name}.lock").touch()
        self.one(act, Host.created, broken=False)

    def test_w3_the_save_that_takes_the_slot_and_the_dispatch(self):
        calls = self.sweep(lambda: Failing(last=("routine._attempt", "_notes")))
        for called in ("_attempts", "git", "hexdigest", "_write"):  # W4: its record, the rules' blob, the pin, the allowance's save
            self.assertIn(("routine._attempt", called), calls)

    def test_w4_the_folder_of_the_notes(self):
        self.sweep(lambda: Failing(("routine._attempt", "_notes"), ("routine._attempt", "str")))

    def test_w5_the_check_the_records_and_the_reads_before_the_send(self):
        calls = self.sweep(lambda: Failing(("routine._attempt", "run_one"), INTENT))
        self.assertNotIn(("cleaner.run_one", "repo_name"), calls)  # E1: no address is looked up, so none can be missing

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

    def test_w11_the_collection(self):
        calls, (whole, again), trials = sweeping.sweep(Collecting)
        with contextlib.closing(Collecting()) as stage:
            host, wrong = stage.host, []
            before = host.look()

            self.same(whole, host.noop(before, queries=host.queries()))
            for number, how, (first, then) in [(0, None, (whole, again)), *trials]:
                call, note = calls[number]
                (first, left), (then, _) = tidy(first), tidy(then)
                far = {"record": how != KILL, "detectors": host.detected()[:-1],
                       "queries": note["requests"][len(before["requests"]) + 1:]}
                if how is None or sweeping.free(call, note, how) or how != KILL and call[:2] == ("inputs.read", "close"):
                    end = whole
                else:
                    end = host.interrupted(before, **far) if how == KILL else host.ends(before, "failed", "failed", **far)
                host.day = 3
                later = differs(then, host.not_started(first) if how == KILL else host.noop(first, queries=host.queries()))
                host.day = 2
                if differs(first, end) or later or left:
                    wrong.append([number, call[:2], getattr(how, "__name__", how), left, differs(first, end), later])
            self.assertEqual(wrong[:4], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")
            names = [call[:2] for call, _ in calls]
            for one in (("inputs.read", "request"), ("cleaner.hand_over", "mkdir"), ("cleaner.hand_over", "write")):
                self.assertIn(one, names)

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


# The host's commands


class Installs(Host):
    """The home of section H. Its pair of docs-refs has a history and is the other one, which no command here is about. They are
    about look in the same target, at 19:00, which is not installed yet."""

    def __init__(self):
        super().__init__(broken=False)
        rules = (self.remote / ".cleaners.toml").read_text(encoding="utf-8")
        self.push({"a.md": "fine\n", ".cleaners.toml": rules + '[cleaners.look]\nenabled = true\nlevel = "report"\n'
                                                              f'schedule = "{self.daily("19:00")}"\noutputs = {{ issue = 1 }}\n'})
        self.pin()
        self.other, self.first = self.copy, self.id
        self.place = self.home / "pairs/look" / SLUG
        (self.home / "lock").touch(0o600)
        ended = self.left(self.run())["slots"][self.slot()]["state"]
        assert ended == "noop", ended
        self.about("look", "19:00")
        (self.book / "tmp").mkdir()
        self.patch(mock.patch.object(tempfile, "tempdir", str(self.book / "tmp")))  # where a killed `clock add` leaves a folder

    def ids(self):
        """The ids of look's pairs, the oldest first."""
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((self.state / "routine.db").read_bytes())
            return [id for id, in db.execute("SELECT id FROM pairs WHERE cleaner = 'look' ORDER BY rowid")]

    def installed(self, **more):
        """A4, by the command. Returns the id, which the host is about from here on."""
        look = self.left(self.add(**more))
        assert look["exit"] == ["returned", 0], look["err"]
        self.id = self.ids()[-1]
        return self.id

    def look(self, end=None):
        """The one look, with the refs of the other pair's copy, and with what is half made or half removed apart."""
        for number, id in enumerate(self.ids(), 1):
            self.words.setdefault(id, f"<look {number}>")
        look = super().look(end)
        look["other"] = self.other.exists() and self.plain(self.git(
            self.other, "rev-parse", "HEAD", "refs/cleaners/tip", "refs/cleaners/next").split())
        half = [part for part in (self.place / "part", self.home / "engine/part") if part.exists()]
        parts = tuple(f"{self.plain(str(part))}/" for part in half)
        look["half"] = [self.plain(str(part)) for part in half] + [name for name in look["files"] if name.endswith(".new")]
        look["files"] = {name: file for name, file in look["files"].items()
                         if not name.endswith(".new") and not (parts and name.startswith(parts))}
        look["lock"] = look["files"].pop("<root>/home/pairs/look/team/one/lock", None)
        return look

    @staticmethod
    def plainly(look):
        """What a command leaves but how it ended, what it asked for, what is half made and its lock."""
        return {key: value for key, value in look.items()
                if key not in ("exit", "out", "err", "requests", "detectors", "alive", "half", "lock")}

    # The rows A and Z

    def installs(self, before, number=1):
        """[A0, ..., A4] from the look before, for the pair that gets this number."""
        id, rows = f"<look {number}>", [self.plainly(before)]

        def then(**changes):
            rows.append(copy.deepcopy(rows[-1]))
            for key, value in changes.items():
                rows[-1][key] = value if key == "copy" else rows[-1][key] | value if key == "files" else [*rows[-1][key], value]
        files = {str(file.relative_to(self.remote)): file.read_text(encoding="utf-8")
                 for file in self.remote.rglob("*") if file.is_file() and ".git" not in file.parts}
        then(copy={"refs": ["<tip>"] * 3, "files": files, "locks": []})
        then(pairs={"id": id, "repo": "<root>/home/pairs/look/team/one/<version>", "cleaner": "look", "schedule": "0 19 * * *",
                    "enrolled": "2026-12-02T18:30:30+00:00", "paused": 0, "retired": None},
             clocks={"pair": id, "target": SLUG, "pin": self.hash()})
        for kind, text in (("service", f"""[Unit]
Description=Cleaners, one run of {id}

[Service]
Type=oneshot
ExecStart=:"{sys.executable}" "<root>/home/engine/<version>/routine.py" clock run "<root>/home" {id}
TimeoutStartSec=30min
UMask=0077
Environment="PATH={os.path.dirname(shutil.which('git'))}:/bin:/usr/bin"
"""), ("timer", f"""[Unit]
Description=Cleaners, the minute of {id}

[Timer]
OnCalendar=*-*-* 19:00:00 UTC
AccuracySec=1s
Persistent=false

[Install]
WantedBy=timers.target
""")):
            then(files={f"<root>/units/cleaners-{id}.{kind}": ["0o600", self.plain(text)]})
        return rows

    def removes(self, before, id="<look 1>"):
        """[Z0, ..., Z5] from the look before, when this id is removed on day 4 at 20:00 and has used its slot of day 2."""
        rows = [self.plainly(before)]
        for change in range(4):
            rows.append(copy.deepcopy(rows[-1]))
            if change == 0:
                next(pair for pair in rows[-1]["pairs"] if pair["id"] == id)["retired"] = "2026-12-04T20:00:30+00:00"
                rows[-1]["slots"] |= {self.slot(day): self.missed(day) | {"pair": id} for day in (3, 4)}
            elif change == 3:
                rows[-1]["copy"] = None
            else:
                del rows[-1]["files"][f"<root>/units/cleaners-{id}.{(None, 'timer', 'service')[change]}"]
        return [*rows, rows[-1]]  # Z4 has the part too

    def far(self):
        """How far a command is: whether the copy is there, how many pairs of look there are, retired ones, and units."""
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((self.state / "routine.db").read_bytes())
            pairs = db.execute("SELECT retired IS NOT NULL FROM pairs WHERE cleaner = 'look'").fetchall()
        units = [name for name in os.listdir(self.units) if name.endswith((".service", ".timer"))] if self.units.exists() else []
        return self.copy.exists(), len(pairs), sum(retired for retired, in pairs), len(units)


class Commanding(Failing):
    """One command of the host, and then the same again. prepare(host) gives its act."""

    def __init__(self, prepare):
        self.host = Installs()
        self.out = self.host.out
        self.acting = prepare(self.host)
        self.kept = {folder: folder.exists() for folder in (self.host.state, self.host.home / "pairs/look", self.host.units,
                                                            self.host.home / "engine")}
        for number, (folder, there) in enumerate(self.kept.items()):
            if there:
                shutil.copytree(folder, self.host.book / f"kept{number}")
        self.book = {file: file.read_bytes() if file.exists() else None
                     for file in (self.host.hub.file, self.host.starts, self.host.home / "token")}

    def begin(self, function, called):
        return True

    def only(self, calls):
        """One trial for each place in cleaner.py, whose calls come again for each planted case and each git."""
        return [number for number, call in enumerate(calls)
                if not call[0].startswith("cleaner.") or calls.index(call) == number]

    def note(self):
        signal.alarm(120)
        return {"within": self.within(), "far": self.host.far(), "engine": sorted(os.listdir(self.host.home / "engine")),
                "token": routine._token(self.host.home), "locked": any((self.host.copy / ".git").rglob("*.lock")),
                "empty": sum(not file.stat().st_size for file in self.host.copy.glob("*.md"))}

    def reset(self):
        """A folder that is still there stays, because an enrollment knows it by its birth time. A copy that a trial removed is
        made anew, and the state gets its new identity."""
        def mirror(source, folder):
            folder.mkdir(exist_ok=True)
            for old in [old for old in folder.iterdir() if not (source / old.name).is_dir()]:
                shutil.rmtree(old) if old.is_dir() and not old.is_symlink() else old.unlink()
            for new in source.iterdir():
                if new.is_dir() and new.name != ".git":
                    mirror(new, folder / new.name)
                elif new.is_dir():
                    shutil.rmtree(folder / new.name, ignore_errors=True)
                    shutil.copytree(new, folder / new.name)
                else:
                    shutil.copy2(new, folder / new.name)
        for number, (folder, there) in enumerate(self.kept.items()):
            if there:
                mirror(self.host.book / f"kept{number}", folder)
            else:
                shutil.rmtree(folder, ignore_errors=True)
        for file, data in self.book.items():
            file.unlink(missing_ok=True) if data is None else file.write_bytes(data)
        (self.host.home / "token.new").unlink(missing_ok=True)
        if self.host.copy.exists():
            with contextlib.closing(sqlite3.connect(self.host.state / "routine.db")) as db, db, \
                    routine._opened(self.host.copy, os.O_RDONLY) as copy:
                db.execute("UPDATE pairs SET folder = ? WHERE repo = ? AND retired IS NULL",
                           (routine._identity(copy), str(self.host.copy)))

    def act(self):
        self.quiet()
        return self.host.apart(self.acting)

    def next(self):
        return self.acting


HOWS = FileNotFoundError, RuntimeError, KILL


def page(data, table, which=None):
    """(start, end) in this database of the page with the table's rows, or of the first (0) or the last (-1) of several."""
    size = int.from_bytes(data[16:18], "big")
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(data)
        number, = db.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (table,)).fetchone()

    def number_at(place, length):
        return int.from_bytes(data[place:place + length], "big")
    start = (number - 1) * size
    if which is not None:  # the root has the numbers of the others, the last one apart
        assert data[start] == 5, f"{table} has one page"
        start = (number_at(start + 8 if which else start + number_at(start + 12, 2), 4) - 1) * size
    assert data[start] == 13 and number_at(start + 3, 2), f"no rows of {table}"
    return start, start + size


def harm(file, how, which=None):
    """Take this state away, or damage it: how is what is there instead, or the table whose page is zeros. Returns what mends it."""
    whole = file.read_bytes()

    def write(data):
        file.write_bytes(data)
        file.chmod(0o600)
    if how in ("pairs", "clocks", "slots", "starts"):
        start, end = page(whole, how, which)
        write(whole[:start] + bytes(end - start) + whole[end:])

        def mend():
            """That page alone, because a command may have changed the others."""
            now = file.read_bytes()
            assert not any(now[start:end]), "a command wrote in the damaged page"
            write(now[:start] + whole[start:end] + now[end:])
        return mend
    if how == "absent":
        file.unlink()
    else:
        write({"empty": b"", "no database": b"no database", "cut": whole[:len(whole) // 2]}[how])
    return lambda: write(whole)


def earlier(file, id):
    """120 earlier rows of this pair in slots and in starts, so that each has several pages."""
    slots = [f"{datetime.fromordinal(datetime(2026, 7, 1).toordinal() + day):%Y-%m-%d}T18:00:00+00:00" for day in range(120)]
    with contextlib.closing(sqlite3.connect(file)) as db, db:
        db.executemany("INSERT INTO slots (pair, slot, state, transmission) VALUES (?, ?, 'noop', 'not_sent')",
                       [(id, slot) for slot in slots])
        db.executemany("INSERT INTO starts VALUES (?, ?, ?, ?, 'live', 1, 0, 1, NULL)", [(id, slot, slot, "a" * 40) for slot in slots])


class Commands(Rows):
    """H: the commands that install and remove, on a home with another pair, which every look shows."""

    def sweep(self, prepare, rows, key=lambda note: note["far"], hows=HOWS, locks=True):
        """One trial for each call and failure. rows(host, look before) gives {key(note): the row}, in order, and the last is the
        command's end. A failure leaves the row that was there just before that call and at most one thing half made, and the
        same command again finishes. A command that a missing-file error did not stop reached its end: that name was not there,
        or a second look followed. A failed unlock stops nothing either. A git that an error killed may leave the copy as killed
        says. Returns where the command went from one row to the next: the calls that did it."""
        calls, (whole, again), trials = sweeping.sweep(lambda: Commanding(prepare), hows)
        with contextlib.closing(Commanding(prepare)) as stage:
            host, wrong, before = stage.host, [], stage.host.look()
            ends = rows(host, before)
            end = list(ends.values())[-1]
            for look in (whole, again):
                self.same(host.plainly(look), end)
                self.assertEqual((look["exit"], look["err"], look["half"], look["alive"]), (["returned", 0], [], [], 0))
            self.assertEqual(whole["out"], again["out"])
            for number, how, (first, then) in trials:
                call, note = calls[number]
                at, done = ends[key(note)], first["exit"] == ["returned", 0]
                if how != KILL and call[1] == "communicate" and at["copy"]:
                    began = next(one for (_, name, _), one in calls[number::-1] if name == "Popen")
                    if killed(note["within"][1], ends[key(began)]["copy"], at["copy"], first["copy"]):
                        at = at | {"copy": first["copy"]}
                right = (first["exit"] == ["killed"] if how == KILL else
                         (how is FileNotFoundError or call[:2] == ("routine._opened", "flock"))
                         and first["out"] == whole["out"] and not first["half"] if done else
                         first["exit"] == ["returned", 1] and not first["out"] and len(first["err"]) == 1
                         and "<root>" not in first["err"][0])
                right &= (then["exit"], then["out"], then["err"], then["half"]) == (["returned", 0], whole["out"], [], [])
                right &= len(first["half"]) < 2 and not first["alive"]
                asked = then["requests"][len(before["requests"]):]
                right &= len(asked) < 3 and all(one[:4] == host.fetch()[:4] for one in asked)
                right &= all(one[2] == "caged" for one in then["detectors"][len(before["detectors"]):])
                right &= not locks or bool(then["lock"] and (first["lock"] or at == list(ends.values())[0]))
                differences = differs(host.plainly(first), end if done else at), differs(host.plainly(then), end)
                if not right or any(differences):
                    wrong.append([number, call[:2], getattr(how, "__name__", how), note, first["exit"], first["err"],
                                  first["half"], then["exit"], then["err"], then["half"], differences])
            self.assertEqual(wrong[:3], [], f"{len(wrong)} of {len(trials)} trials ended otherwise")
        keys = [key(note) for _, note in calls]
        self.assertEqual([one for number, one in enumerate(keys) if one not in keys[:number]], list(ends))
        return [calls[number][0][:2] for number in range(len(calls) - 1) if keys[number] != keys[number + 1]]

    def refuses(self, host, act, *words):
        """This command ends with exit 1 and changes nothing, twice. words are in what it says."""
        for _ in range(2):
            before = host.look()
            look = host.left(act)
            self.same(host.plainly(look), host.plainly(before))
            self.assertEqual((look["exit"], look["out"], look["half"]), (["returned", 1], [], []))
            line, = look["err"]
            for word in words:
                self.assertIn(word, line)

    def works(self, host, act):
        look = host.left(act)
        self.assertEqual((look["exit"], look["err"], look["half"]), (["returned", 0], [], []))
        return look

    # clock engine and clock token

    @staticmethod
    def engine(host):
        host.source, host.another = host.second()
        return host.command("engine", host.home, host.source, host.another)

    def test_h1_h2_clock_engine_is_cut(self):
        def rows(host, before):
            whole = host.left(host.command("engine", host.home, host.source, host.another))
            with mock.patch.object(cleaner, "ROOT", host.home / "engine" / host.another):
                self.assertEqual(cleaner.version(), host.another)  # the program runs from there
            end = copy.deepcopy(host.plainly(before))
            end["ledger"]["<another>"], end["notes"]["<another>"] = [], []
            end["files"] |= {name.replace("<version>", "<another>"): file for name, file in before["files"].items()
                             if name.startswith("<root>/home/engine/<version>/")}
            self.same(host.plainly(whole), end)
            return {1: host.plainly(before), 2: end}
        self.assertEqual(self.sweep(self.engine, rows, lambda note: len({*note["engine"]} - {"part"}), locks=False),
                         [("routine.clock_engine", "rename")])

    def test_h1_the_engine_dies_inside_a_git_of_clock_engine(self):
        for command in ("cat-file", "clone", "checkout"):
            for then in ("true", "exit 1", "mkdir -p part/x; touch part/x/y; exit 1"):
                with self.subTest(command, then=then), contextlib.closing(Installs()) as host:
                    act = self.engine(host)
                    host.dying(command, f'cd "$2"; {then}')
                    before = host.look()
                    first = host.left(act)
                    self.assertEqual(first["exit"], ["killed"])
                    self.same(host.plainly(first), host.plainly(before))
                    self.assertIn(first["half"], ([], ["<root>/home/engine/part"]))
                    self.works(host, act)
                    self.assertEqual(sorted(os.listdir(host.home / "engine")), sorted([host.version, host.another]))

    def test_h2_a_revision_that_is_not_in_the_source(self):
        with contextlib.closing(Installs()) as host:
            self.engine(host)
            self.refuses(host, host.command("engine", host.home, host.source, "a" * 40))
            self.refuses(host, host.command("engine", host.home, host.book / "gone", host.another))
            # One that no branch of the source leads to, as after a fetch there.
            host.git(host.source, "reset", "-q", "--hard", "HEAD~1")
            self.works(host, host.command("engine", host.home, host.source, host.another))

    def test_h1_clock_engine_makes_a_home(self):
        with contextlib.closing(Installs()) as host:
            home = host.folder / "new"
            self.works(host, host.command("engine", home, host.tool, host.version))
            self.assertEqual((stat.S_IMODE(home.stat().st_mode), sorted(os.listdir(home))), (0o700, ["engine", "lock"]))

    def test_h3_clock_token_is_cut(self):
        for old in (pilot.TOKEN, None):
            def prepare(host):
                host.token(old)
                return host.command("token", host.home, text="another-token\n")

            def rows(host, before):
                end = copy.deepcopy(host.plainly(before))
                end["files"]["<root>/home/token"] = ["0o600", "another-token"]
                return {old or "": host.plainly(before), "another-token": end}
            with self.subTest(old=old):
                self.assertEqual(self.sweep(prepare, rows, lambda note: note["token"], locks=False),
                                 [("routine._save", "replace")])

    def test_h3_a_malformed_token(self):
        with contextlib.closing(Installs()) as host:
            for text in ("", "\n", "two words", "two\nlines"):
                with self.subTest(text):
                    self.refuses(host, host.command("token", host.home, text=text), "the token alone")

    def test_the_lock_of_the_home(self):
        with contextlib.closing(Installs()) as host:
            act = self.engine(host)
            with routine._alone(host.home / "lock"):
                for one in (act, host.command("token", host.home, text="another-token")):
                    self.refuses(host, one, routine.HOME_BUSY)
            self.works(host, act)

    # clock add

    KEYS = (False, 0, 0, 0), (True, 0, 0, 0), (True, 1, 0, 0), (True, 1, 0, 1), (True, 1, 0, 2)

    def test_h4_h5_clock_add_is_cut(self):
        self.assertEqual(self.sweep(Host.add, lambda host, before: dict(zip(self.KEYS, host.installs(before)))),
                         [("routine.clock_add", "rename"), ("routine._write", "replace"), *[("routine._save", "replace")] * 2])

    def test_h4_the_engine_dies_inside_a_git_of_clock_add(self):
        for command in ("init", "remote", "fetch", "checkout", "update-ref"):
            for then in ("true", "exit 1"):
                with self.subTest(command, then=then), contextlib.closing(Installs()) as host:
                    host.dying(command, then)
                    before = host.look()
                    rows, first = host.installs(before), host.left(host.add())
                    self.assertEqual(first["exit"], ["killed"])
                    self.same(host.plainly(first), rows[0])
                    self.same(host.plainly(self.works(host, host.add())), rows[4])

    def test_h4_the_git_of_a_dead_clock_add_goes_on(self):
        with contextlib.closing(Installs()) as host:
            go = host.book / "go"
            host.dying("fetch", f"while [ ! -e {go} ]; do sleep 0.01; done")
            rows = host.installs(host.look())
            try:
                self.assertTrue(host.left(host.add())["alive"])
                look = host.left(host.add())
                self.assertEqual((look["exit"], look["err"]), (["returned", 1], [routine.BUSY]))
            finally:
                go.touch()
            with routine._opened(host.place / "lock", os.O_RDWR) as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
            self.same(host.plainly(self.works(host, host.add())), rows[4])

    def test_h6_clock_add_refuses(self):
        with contextlib.closing(Installs()) as host:
            right = f"at commit {host.git(host.remote, 'rev-parse', 'HEAD')} its hash is {host.hash()}"
            rows = host.installs(host.look())
            look = host.left(host.add(pin="0" * 64))
            self.assertEqual((look["exit"], look["err"]), (["returned", 1], [host.plain(f"{routine.UNPINNED}: {right}")]))
            self.same(host.plainly(look), rows[1])
            self.refuses(host, host.add(pin="0" * 64), host.plain(right))
            self.refuses(host, host.add(schedule="0 20 * * *"), "cannot enroll look for team/one: the schedule in the rules")
            host.id, id = host.first, host.installed()
            self.same(host.plainly(host.look()), rows[4])
            self.refuses(host, host.add(pin="0" * 64), host.plain(right))
            self.refuses(host, host.add(schedule="0 20 * * *"), "another schedule")
            self.works(host, self.engine(host))
            for target in (SLUG, "Team/ONE"):
                self.refuses(host, host.add(revision=host.another, target=target), "another revision has this pair")
            self.assertEqual((os.listdir(host.home / "state"), sorted(os.listdir(host.place))),
                             ([host.version], sorted(["lock", host.version])))
            self.works(host, host.remove(id, day=4))
            self.works(host, host.add(day=4, revision=host.another))  # it is free now

    def test_h6_clock_add_from_a_program_that_is_not_the_home_s(self):
        with contextlib.closing(Installs()) as host:
            source, _ = host.second()
            before = host.look()
            for tool in (source, host.tool):
                if tool == host.tool:
                    (tool / "outcomes.py").write_text("# changed\n", encoding="utf-8")
                    before = host.look()
                look = host.left(lambda: (host.use(tool), host.add()())[1])
                self.assertEqual((look["exit"], look["err"]), (["returned", 1], [routine.NOT_APPROVED]))
                self.same(host.plainly(look), host.plainly(before))

    def test_h6_names_that_would_leave_the_home(self):
        with contextlib.closing(Installs()) as host:
            for target in ("team", "../one", "team/..", "team/one/two", "team/one\n"):
                self.refuses(host, host.add(target=target), "owner/repo")
            host.name = "../look"
            self.refuses(host, host.add(), "owner/repo")

    def test_h6_a_target_without_rules_or_out_of_reach(self):
        with contextlib.closing(Installs()) as host:
            (host.remote / ".cleaners.toml").rename(host.book / "rules")
            host.push({})
            look = host.left(host.add(pin="0" * 64))
            self.assertEqual((look["exit"], look["err"]), (["returned", 1], ["the target has no .cleaners.toml at commit <tip>"]))
            (host.book / f"github.com/{SLUG}.git").unlink()
            self.refuses(host, host.add(pin="0" * 64), routine.STALE)

    def test_h7_clock_add_gives_another_pin(self):
        with contextlib.closing(Installs()) as host:
            host.installed()
            before = host.look()
            self.same(host.plainly(self.works(host, host.add())), host.plainly(before))
            host.push({".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8") + "# more\n"})
            before = host.look()
            end = copy.deepcopy(host.plainly(before))
            end["clocks"][-1]["pin"] = host.hash()
            end["copy"] = host.fetched({"requests": []})["copy"]
            for _ in range(2):
                look = self.works(host, host.add())
                self.assertEqual(look["out"], ["<look 1>"])
                self.same(host.plainly(look), end)
            # A new schedule is a new enrollment, also when the rules have it and the pin is theirs.
            host.push({".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8").replace(
                host.daily("19:00"), host.daily("20:00"))})
            self.refuses(host, host.add(schedule=host.daily("20:00")), "another schedule")

    @staticmethod
    def uncertain(host):
        host.installed()
        host.push({"a.md": "bad\n"})
        host.makes = False
        row = host.left(host.run())["slots"][host.slot()]
        assert (row["state"], row["hold"]) == ("uncertain", 1), row
        return host.add(day=3)

    def test_h11_clock_add_on_a_pair_with_an_uncertain_slot(self):
        def prepare(host):
            act = self.uncertain(host)
            host.cut()
            return act

        def rows(host, before):
            row = host.plainly(before)
            unlocked = row["copy"] | {"locks": []}
            whole = unlocked | {"files": unlocked["files"] | {"a.md": "bad\n"}}
            return {(self.KEYS[4], True, 1): row, (self.KEYS[4], False, 1): row | {"copy": unlocked},
                    (self.KEYS[4], False, 0): row | {"copy": whole}}
        self.assertEqual(self.sweep(prepare, rows, lambda note: (note["far"], note["locked"], note["empty"]),
                                    hows=(FileNotFoundError, KILL)),
                         [("routine._refresh", "unlink"), ("routine._copy_git", "Popen")])

    def test_h11_a_state_is_made_anew_only_when_there_is_none(self):
        with contextlib.closing(Installs()) as host:
            self.uncertain(host)
            before, real = host.look(), routine._file

            def add():
                def once(folder, name, mode):
                    if name == "routine.db" and "enroll" in Failing.within(types.SimpleNamespace(modules=(routine,))):
                        raise FileNotFoundError("injected")
                    return real(folder, name, mode)
                routine._file = once
                return host.add(day=3)()
            look = host.left(add)
            self.assertEqual((look["exit"], look["err"]), (["returned", 1], [routine.NO_STATE]))
            self.same(host.plainly(look), host.plainly(before))

    def test_e5_a_state_that_is_there_and_empty(self):
        with contextlib.closing(Installs()) as host:
            add, records = self.uncertain(host), host.book / "records.json"
            records.write_text('{"observations": [], "judgments": [], "minutes": []}', encoding="utf-8")
            (host.state / "routine.db").write_bytes(b"")
            before = pilot.tree(host.home) | pilot.tree(host.units)

            def main(*args):
                def act():
                    routine._utc = pilot.at(3, host.at)
                    return routine.main(["routine.py", *map(str, args)])
                return act
            state, id, refuses = host.state, host.id, ["the routine state in this folder is empty, so nothing is known of it"]
            acts = {"clock add": add, "clock remove": host.remove(id, day=3), "clock run": host.run(3)} | {
                " ".join(args[:1 + (args[0] == "clock")]): main(*args) for args in (
                    ("clock", "settle", host.home, id), ("enroll", state, host.copy, "look", host.daily("19:00")),
                    ("tick", state, id), ("status", state), ("value", state, id, f"github.com/{SLUG}", records),
                    ("pause", state, id), ("resume", state, id), ("retire", state, id),
                    ("resolve", state, id, host.slot(2), "failed", "looked"),
                    ("proof", host.home, "2026-12-02", host.version, id))}
            for name, act in acts.items():
                said = [] if name.startswith("proof") else refuses
                with self.subTest(name):
                    end = sweeping.apart(lambda: host.apart(act), host.out)
                    out, err = ((host.book / name).read_text(encoding="utf-8").splitlines() for name in ("stdout", "stderr"))
                    self.assertEqual((end, out[-1:], err), (("returned", 1), [] if said else [routine.UNREAD], said))
                    self.assertEqual(changed(pilot.tree(host.home) | pilot.tree(host.units), before), [])

    # Table Q of the record 2.3r: a state that is absent or cannot be read, or one page of one of its tables

    STATES = "absent", "empty", "no database", "cut", "pairs", "clocks", "slots", "starts"
    # (the command, its exit code, output and requests on a whole state, its end for each of the states). `done` is the end on a
    # whole state, so under a table it means that the command does not read it. The other ends are in the test.
    DAMAGED = {
        "Q1": ("add", 0, ["<look 2>"], "FETCH", "new empty error error error error done done"),
        "Q1, the lookup": ("lookup", 1, [], "FETCH", "done empty error error error error done done"),
        "Q2": ("another pin", 0, ["<look 1>"], "FETCH", "new empty error error error error done done"),
        "Q3": ("add beside", 0, ["<look 2>"], "FETCH", "done empty error error error error done done"),
        "Q3, the pair itself": ("add itself beside", 1, [], "", "- empty error error error error done done"),
        "Q4": ("run", 0, ["2026-12-02T19:00:00+00:00 created: the destination confirms the report"], "FETCH GET GET POST GET",
               "none empty error error error error fetched fetched"),
        "Q5": ("settle", 0, ["2026-12-02T19:00:00+00:00 created: the destination confirms the report"], "GET",
               "none empty error error error done error read"),
        "Q6": ("remove", 0, [], "", "stranger empty error error error error error done"),
        "Q7": ("status", 0, None, "", "none empty error error error done error done"),
        "Q8": ("pause", 0, [], "", "none empty error error error done done done"),
        "Q9": ("resume", 0, [], "", "none empty error error error done done done"),
        "Q10": ("retire", 0, [], "", "none empty error error error done error done"),
        "Q11": ("proof", 1, None, "", "days unread unread unread unread unread unread unread"),
        "Q12": ("proof --daily", 1, None, "", "days unread unread unread unread unread unread unread")}

    @staticmethod
    def listed():
        """All that Q7 lists on a whole state, on day 3 at 18:00: docs-refs ran on day 2, and no run took look's slot of that day."""
        def pair(id, name, schedule, observed, *slots):
            slots = [{"slot": slot, "state": state, "reason": SAID.get(state, ""), "hold": False,
                      "transmission": "not_sent" if state == "noop" else None, "resolution": None, "evidence": None}
                     for slot, state in slots]
            return {"id": id, "repo": f"<root>/home/pairs/{name}/{SLUG}/<version>", "cleaner": name, "schedule": schedule,
                    "retired": None, "paused": False, "held": False, "last_expected": slots[-1],
                    "last_observed": slots[0] if observed else None, "slots": slots}
        return [pair("<id>", "docs-refs", "0 18 * * *", True, ("2026-12-02T18:00:00+00:00", "noop"),
                     ("2026-12-03T18:00:00+00:00", "due")),
                pair("<look 1>", "look", "0 19 * * *", False, ("2026-12-02T19:00:00+00:00", "missed"))]

    def prepares(self, host, command):
        """The act of this command of table Q, on a home that is ready for it."""
        def main(*args):
            def act():
                routine._utc = pilot.at(3)
                return routine.main(["routine.py", *map(str, args)])
            return act
        if command in ("add", "lookup"):
            return host.add(pin="0" if command == "lookup" else None)
        if command == "settle":
            self.uncertain(host)
            host.there(host.issue())
            return host.command("settle", host.home, host.id, day=3)
        if command == "remove":
            return self.removal(host)
        if command != "add beside":
            host.installed()
        if command.endswith("beside"):
            self.works(host, self.engine(host))
            return host.add(revision=host.another)
        if command == "another pin":
            host.push({".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8") + "# more\n"})
            return host.add()
        if command == "run":
            host.push({"a.md": "bad\n"})
            return host.run()
        if command.startswith("proof"):
            return main(*command.split(), host.home, "2026-12-02", host.version, host.id)
        if command == "resume":
            routine.pause(host.state, host.id)
        return main(command, host.state, *([] if command == "status" else [host.id]))

    def harmed(self, host, act, how=None, which=None):
        """(the look after act on a state with this harm, once it is mended, the names in the home and the units that act
        changed). An id that act printed and nobody knew is <look 2>. how=new leaves the state that act made."""
        def trees():
            return {f"{root.name}/{name}": file for root in (host.home, host.units) if root.exists()
                    for name, file in pilot.tree(root).items()}
        mend = harm(host.state / "routine.db", "absent" if how == "new" else how, which) if how else lambda: None
        before = trees()
        end = sweeping.apart(lambda: host.apart(act), host.out)
        names = changed(trees(), before)
        for line in (host.book / "stdout").read_text(encoding="utf-8").splitlines():
            if re.fullmatch("[0-9a-f]{32}", line):
                host.words.setdefault(line, "<look 2>")
        if how != "new":
            mend()
        return host.look(end), names

    @staticmethod
    def after(first, more):
        """The look more, with what the look first asked for and started before it."""
        return more | {"requests": first["requests"] + more["requests"], "detectors": first["detectors"] + more["detectors"]}

    def test_q_each_command_and_each_state(self):
        for row, (command, code, out, asks, ends) in self.DAMAGED.items():
            days = [*(f"pair 1 2026-12-{day:02} {Proof.NONE}" for day in range(2, 9)), "0 of 7 complete"]
            if "--daily" in command:
                days = ["-: 0 of 1 ended with nothing pending; 0 of 7 days complete"]
            says = {"none": ([], [routine.NO_STATE]), "days": (days, []), "unread": ([*days, routine.UNREAD], []),
                    "empty": ([], ["the routine state in this folder is empty, so nothing is known of it"]),
                    "stranger": ([], ["'<look 1>' does not belong to the clock"])}
            with contextlib.closing(Commanding(lambda host: self.prepares(host, command))) as stage:
                host, act = stage.host, stage.acting
                if command.endswith("beside"):
                    stage.kept[host.home / "state" / host.another] = False
                before = host.look()
                whole, again = self.harmed(host, act)[0], self.harmed(host, act)[0]
                asked = [request[0] for request in whole["requests"][len(before["requests"]):]]
                self.assertEqual((whole["exit"], asked), (["returned", code], asks.split()), row)
                if out is not None:
                    self.assertEqual(whole["out"], out, row)
                if command == "status":
                    self.same(json.loads("\n".join(whole["out"])), self.listed())
                more = whole | {key: whole[key][len(before[key]):] for key in ("requests", "detectors")}
                for state, end in zip(self.STATES, ends.split()):
                    if end == "-":  # in test_q3_the_pair_itself_beside_a_state_that_is_absent
                        continue
                    with self.subTest(row, command=command, state=state, end=end):
                        stage.reset()
                        if end == "new":
                            none = before | {"pairs": [], "clocks": [], "slots": {}, "starts": {}, "writes": {}}
                            look, _ = self.harmed(host, act, "new")
                            self.same(host.plainly(look), host.installs(none, 2)[4])
                            self.assertEqual((look["exit"], look["out"], look["requests"]), (
                                ["returned", 0], ["<look 2>"], [*before["requests"], host.fetch()]))
                            if command == "another pin":  # what the old id's timer does
                                self.same(host.left(host.run()), look | {
                                    "exit": ["returned", 1], "out": [], "err": ["'<look 1>' is not enrolled"]})
                            continue
                        look, names = self.harmed(host, act, state)
                        if end == "done":
                            self.same(look, whole)
                            if state != "absent":  # there the state that act saw is not the one that is back
                                self.same(self.harmed(host, act)[0], again)
                            continue
                        said = says.get(end, ([], ["DatabaseError; read `status` before you go on"]))
                        stays = copy.deepcopy(before) | {"exit": ["returned", 1], "out": said[0], "err": said[1]}
                        if end == "fetched":
                            host.fetched(stays)
                            stays["files"]["<root>/home/state/<version>/<look 1>.lock"] = ["0o600", ""]
                            own = f"home/{host.copy.relative_to(host.home)}", f"home/state/{host.version}/{host.id}.lock"
                            self.assertIn(own[1], names)
                            names = [name for name in names if not name.startswith(own) and name != f"home/state/{host.version}"]
                        if end == "read":
                            stays["requests"] += host.reads([host.issue()], saved=True)
                        self.assertEqual(names, [])
                        self.same(look, stays)
                        self.same(self.harmed(host, act)[0], self.after(look, more))

    def test_q3_the_pair_itself_beside_a_state_that_is_absent(self):
        with contextlib.closing(Installs()) as host:
            act = self.prepares(host, "add itself beside")
            mend, old = harm(host.state / "routine.db", "absent"), host.id
            end, (new,), err = self.said(host, act)
            self.assertEqual((end, err), (("returned", 0), []))
            mend()
            host.push({"a.md": "bad\n"})
            ends = [self.said(host, host.command("run", host.home, id, time="19:00", revision=revision))
                    for id, revision in ((old, host.version), (new, host.another))]
            self.assertEqual(ends, [(("returned", 0), [f"2026-12-02T19:00:00+00:00 {state}: {SAID[state]}"], [])
                                    for state in ("created", "reused")])
            self.assertEqual(sum(request[0] == "POST" for request in host.hub.read()["log"]), 1)

    def test_q_a_table_of_several_pages(self):
        """Its first page has only rows of another pair, and only some commands read those. The last one has or gets this pair's."""
        for command, spares, reads in (("run", ("slots", "starts"), ()), ("settle", ("starts",), ("slots",)),
                                       ("remove", ("slots",), ()), ("retire", ("slots",), ()), ("status", (), ("slots",))):
            def prepare(host):
                earlier(host.state / "routine.db", host.first)
                return self.prepares(host, command)
            with contextlib.closing(Commanding(prepare)) as stage:
                whole, _ = self.harmed(stage.host, stage.acting)
                self.assertEqual(whole["exit"], ["returned", 0])
                for table, which in (*((table, 0) for table in spares + reads), *((table, -1) for table in spares)):
                    with self.subTest(command, table=table, which=which):
                        stage.reset()
                        look, names = self.harmed(stage.host, stage.acting, table, which)
                        if table in spares and which == 0:
                            self.same(look, whole)
                        else:
                            self.assertEqual((look["exit"], look["out"], look["err"]), (
                                ["returned", 1], [], ["DatabaseError; read `status` before you go on"]))
                            self.assertNotIn(f"home/state/{stage.host.version}/routine.db", names)

    def test_q13_a_page_that_has_only_old_rows_of_the_pair(self):
        with contextlib.closing(Host(name="look")) as host:
            earlier(host.state / "routine.db", host.id)
            before, run = host.look(), host.run()

            def proof():
                routine._utc = pilot.at(2, "18:30")
                return routine.main(["routine.py", "proof", "--daily", str(host.home), "2026-12-02", host.version, host.id])
            unread = ["-: 0 of 1 ended with nothing pending; 0 of 7 days complete", routine.UNREAD]
            with self.subTest("the last page"):
                look, names = self.harmed(host, run, "starts", -1)
                stays = host.not_taken(before) | {"exit": ["returned", 1], "out": [],
                                                  "err": ["DatabaseError; read `status` before you go on"]}
                stays["files"]["<root>/home/state/<version>/<id>.lock"] = ["0o600", ""]
                self.same(look, stays)
                self.assertNotIn(f"home/state/{host.version}/routine.db", names)
                before = look
            with self.subTest("the first page"):
                def proves(before):
                    look, names = self.harmed(host, proof, "starts", 0)
                    self.same(look, before | {"exit": ["returned", 1], "out": unread, "err": []})
                    self.assertEqual(names, [])
                proves(before)
                first, _ = self.harmed(host, run, "starts", 0)
                self.same(first, host.created(before))
                again, _ = self.harmed(host, run, "starts", 0)
                end = host.not_taken(first)
                end["requests"][-1][4] = True  # this slot's report is there by the second fetch
                self.same(again, end)
                proves(again)
                self.assertNotIn(routine.UNREAD, self.harmed(host, proof)[0]["out"])  # mended

    # Table O of the record 2.3r: the folder at the path of the copy

    STAY, NOT_OURS = "lookup:moved add:moved run:moved remove:stays", "lookup:not-ours add:not-ours"
    FOLDERS = (  # (row, folder, whether the id is active, None for a home of its own, each command with its end, in this order)
        ("O1", "own", True, "lookup:hash add:same run:noop remove:gone"),
        ("O2", "a clone", True, STAY), ("O2", "no refs", True, STAY), ("O3", "the right refs", True, STAY),
        ("O4", "a spare", True, STAY),
        ("O5", "no tip", True, f"{NOT_OURS} run:not-ours remove:gone"),
        ("O5", "a commit", True, f"{NOT_OURS} run:not-ours remove:gone"),
        ("O6", "own", False, "lookup:hash remove:stays add:new"),
        ("O7", "a clone", False, f"{NOT_OURS} remove:stays"), ("O7", "no refs", False, f"{NOT_OURS} remove:stays"),
        ("O8", "the right refs", False, f"{NOT_OURS} remove:stays"),
        ("O9", "a spare", False, "lookup:hash remove:stays add:new"),
        ("O10", "no tip", False, f"{NOT_OURS} remove:stays"), ("O10", "a commit", False, f"{NOT_OURS} remove:stays"),
        ("O11", "a spare of another pair", True, STAY),
        ("O11", "a spare of another pair", False, "lookup:hash remove:stays add:new"),
        ("O12", "cut", None, "lookup:hash remove:gone"), ("O12", "cut, no tip", None, f"{NOT_OURS} remove:gone"),
        ("O12", "of an older id", None, "lookup:hash remove:gone"), ("O12", "of an older id", None, "add:new"))

    def puts(self, host, kind, active):
        """Put this folder at the path of look's copy. Returns the id that `clock remove` gets, which is active or was removed."""
        path, spare, lookup = host.copy, host.book / "spare", host.add(pin="0")
        if kind.startswith("cut"):
            id = self.cut(host, 1)
        elif kind == "of an older id":
            id = host.installed()
            path.rename(spare)
            self.works(host, host.remove(id))
            self.works(host, host.remove(host.installed()))
            spare.rename(path)
        else:
            if kind == "a spare of another pair":
                two = host.target("two", "team/two")
                host.commit(two, {".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8"), "a.md": "two\n"})
                (host.book / "github.com/team/two.git").symlink_to(two)
                host.left(host.add(pin="0", target="team/two"))
                (host.place.with_name("two") / host.version).rename(spare)
            elif kind == "a spare":
                host.left(lookup)
                path.rename(spare)
            id = host.installed()
            if kind in ("a clone", "no refs", "the right refs"):
                host.replaced(kind)
                path.rename(spare)
                (host.book / "aside").rename(path)
            if not active:
                self.works(host, host.remove(id))
            if spare.exists():
                if active:
                    path.rename(host.book / "aside")
                spare.rename(path)
            elif not active:
                host.left(lookup)
        if kind.endswith("no tip"):
            host.git(path, "update-ref", "-d", "refs/cleaners/tip")
        if kind == "a commit":
            host.git(path, "commit", "-qm", "own", "--allow-empty")
        host.words |= {host.first: "<earlier id>", id: "<id>"}
        return id

    def test_o_each_folder_at_the_path_of_the_copy(self):
        for row, kind, active, steps in self.FOLDERS:
            with contextlib.closing(Installs()) as host:
                id, aside = self.puts(host, kind, active), host.book / "aside"
                self.assertEqual(aside.exists(), steps == self.STAY, row)
                for step in steps.split():
                    with self.subTest(row, folder=kind, active=active, step=step):
                        command, end = step.split(":")
                        if (host.copy / "a.md").exists():  # not in the repository without refs, which has a file of its own
                            (host.copy / "a.md").write_text("mine\n", encoding="utf-8")
                        (host.copy / ".git/index.lock").touch()
                        before, number = host.look(), len(host.ids()) + 1
                        folders = [folder for folder in (host.copy, aside) if folder.exists()]
                        trees = list(map(pilot.tree, folders))
                        look = host.left({"lookup": host.add(pin="0"), "add": host.add(), "run": host.run(),
                                          "remove": host.remove(id, day=4, time="20:00")}[command])
                        if command == "run":
                            self.same(look, {
                                "noop": lambda: host.noop(before),
                                "moved": lambda: host.not_started(before, routine.MOVED, fetch="no fetch"),
                                "not-ours": lambda: host.early(before, "blocked", routine.NOT_OURS, fetch="no fetch")}[end]())
                        else:
                            says = {"hash": f"{routine.UNPINNED}: at commit <tip> its hash is {host.hash()}",
                                    "moved": routine.MOVED, "not-ours": routine.NOT_OURS}.get(end)
                            prints = {"same": ["<id>"], "new": [f"<look {number}>"]}.get(end, [])
                            self.assertEqual((look["exit"], look["out"], look["err"], look["half"]), (
                                ["returned", int(says is not None)], prints, [says] if says else [], []))
                            self.assertEqual(look["requests"][len(before["requests"]):],
                                             [host.fetch()] if end in ("hash", "same", "new") else [])
                            stays = copy.deepcopy(before)
                            if end in ("hash", "same"):
                                host.fetched(stays)
                            elif end == "new":
                                stays = host.installs(before, number)[4]
                            elif command == "remove":
                                if active:
                                    stays = host.removes(before, "<id>")[5]
                                for kind_of_unit in ("timer", "service"):  # there still after a cut
                                    stays["files"].pop(f"<root>/units/cleaners-<id>.{kind_of_unit}", None)
                                stays["copy"] = None if end == "gone" else before["copy"]
                            self.same(host.plainly(look), host.plainly(stays))
                        for folder, tree in zip(folders, trees):
                            if folder == aside or end in ("moved", "not-ours", "stays"):
                                self.assertEqual(changed(pilot.tree(folder), tree), [])
                        self.assertEqual(host.copy.exists(), end != "gone")

    def test_e4_clock_add_where_another_folder_is(self):
        for how in ("the right refs", "no refs", "a link"):
            with self.subTest(how), contextlib.closing(Installs()) as host:
                host.installed()
                host.replaced(how)
                before = pilot.tree(host.copy)
                self.refuses(host, host.add(), routine.MOVED)
                self.assertEqual(changed(pilot.tree(host.copy), before), [])
        with self.subTest("near miss: no folder at all"), contextlib.closing(Installs()) as host:
            host.installed()
            host.copy.rename(host.book / "aside")
            host.still["copy"] = None
            self.refuses(host, host.add(), routine.MOVED)
            self.assertFalse(host.copy.exists())

    def test_e4_clock_remove_where_another_folder_is(self):
        for how in ("the right refs", "no refs", "a link"):
            with self.subTest(how), contextlib.closing(Installs()) as host:
                act = self.removal(host)
                host.replaced(how)
                look, folders = host.look(), (host.copy, host.book / "aside")
                before, end = list(map(pilot.tree, folders)), host.removes(look)[5] | {"copy": look["copy"]}
                for _ in range(2):
                    self.same(host.plainly(self.works(host, act)), end)
                    self.assertEqual(list(map(changed, map(pilot.tree, folders), before)), [[], []])

    def test_e9_clock_add_where_another_folder_is_and_no_active_id_has_it(self):
        for how in ("the right refs", "a clone", "no refs", "a link"):
            for enrolled in (True, False):
                with self.subTest(how, enrolled=enrolled), contextlib.closing(Installs()) as host:
                    id = host.installed() if enrolled else None
                    if not enrolled:  # the lookup of the hash leaves a copy that no id has
                        self.assertEqual(host.left(host.add(pin="0" * 64))["exit"], ["returned", 1])
                    host.replaced(how)
                    folders = host.copy, host.book / "aside"
                    before = list(map(pilot.tree, folders))
                    if enrolled:
                        self.refuses(host, host.add(), routine.MOVED)
                        self.works(host, host.remove(id, day=4, time="20:00"))
                    ends = []
                    for pin in ("0" * 64, None):
                        look = host.left(host.add(pin=pin, day=4, time="20:01"))
                        ends.append([look["exit"], look["err"], list(map(changed, map(pilot.tree, folders), before))])
                    self.assertEqual(ends, [[["returned", 1], [routine.NOT_OURS], [[], []]]] * 2)
                    # A person moves that folder away, and may put the engine's own back.
                    host.copy.rename(host.book / "theirs")
                    if how != "no refs":
                        folders[1].rename(host.copy)
                    self.works(host, host.add(day=4, time="20:02"))
                    self.assertEqual(host.far(), (True, 1 + enrolled, int(enrolled), 2))

    def test_e9_a_mark_that_does_not_count(self):
        with contextlib.closing(Installs()) as host:
            self.assertEqual(host.left(host.add(pin="0" * 64))["exit"], ["returned", 1])
            aside, git = host.book / "aside", host.copy / ".git"
            mark = git / routine.MARK
            (host.copy / "README.md").write_text("mine\n", encoding="utf-8")
            (git / "index.lock").touch()
            for name, change, moved in (
                    ("none", lambda: None, mark), ("empty", mark.touch, mark), ("a folder", mark.mkdir, mark),
                    ("a pipe", lambda: os.mkfifo(mark), mark), ("a link to it", lambda: mark.symlink_to(aside), mark),
                    ("more text", lambda: mark.write_text(aside.read_text(encoding="utf-8") + "0", encoding="utf-8"), mark),
                    ("git's folder is a link", lambda: git.symlink_to(aside), git)):
                with self.subTest(name):
                    moved.rename(aside)
                    change()
                    try:
                        self.refuses(host, host.add(), routine.NOT_OURS)
                    finally:
                        if moved.is_dir() and not moved.is_symlink():
                            moved.rmdir()
                        else:
                            moved.unlink(missing_ok=True)
                        aside.rename(moved)
            with self.subTest("it cannot be read"):
                mark.chmod(0)
                self.refuses(host, host.add(), routine.NOT_OURS)
                mark.chmod(0o600)
            self.works(host, host.add())  # near miss: as the engine left it

    def test_e9_the_copy_of_another_pair_is_at_the_path(self):
        with contextlib.closing(Installs()) as host:
            id = host.installed()
            two, place = host.target("two", "team/two"), host.place.with_name("two") / host.version
            host.commit(two, {".cleaners.toml": (host.remote / ".cleaners.toml").read_text(encoding="utf-8"), "b.md": "fine\n"})
            (host.book / "github.com/team/two.git").symlink_to(two)
            place.parent.mkdir()
            host.copy.rename(place)
            before = pilot.tree(place)
            for pin in ("0" * 64, None):
                look = host.left(host.add(target="team/two", pin=pin))
                self.assertEqual((look["exit"], look["err"]), (["returned", 1], [routine.NOT_OURS]))
                self.assertEqual(changed(pilot.tree(place), before), [])
            place.rename(host.copy)
            self.works(host, host.add())
            self.works(host, host.add(target="team/two"))
            self.assertEqual(host.ids()[0], id)

    def test_e9_a_file_system_that_does_not_tell_the_birth_time(self):
        with contextlib.closing(Installs()) as host:
            def add():
                routine._identity = lambda handle: None
                return host.add()()
            for _ in range(2):
                look = host.left(add)
                self.assertEqual((look["exit"], len(look["err"])), (["returned", 1], 1))
                self.assertRegex(look["err"][0], "does not tell the birth time of a folder$")
            self.assertEqual(host.far()[1:], (0, 0, 0))

    def test_e10_clock_add_of_a_new_pair_where_a_state_cannot_be_read(self):
        with contextlib.closing(Installs()) as host:
            another = host.home / "state" / ("a" * 40)
            another.mkdir()
            whole = (host.state / "routine.db").read_bytes()
            for state in (host.state, another):
                file = state / "routine.db"
                for name, data in (("empty", b""), ("damaged", b"no database"), ("cut", whole[:len(whole) // 2])):
                    with self.subTest(name, own=state == host.state):
                        shutil.rmtree(host.home / "pairs/look", ignore_errors=True)  # a row that failed may have made it
                        file.write_bytes(data)
                        before = pilot.tree(host.home)
                        end, out, err = self.said(host, host.add())
                        self.assertEqual((end, out, len(err)), (("returned", 1), [], 1))
                        if name == "empty":
                            self.assertEqual(err, ["the routine state in this folder is empty, so nothing is known of it"])
                        self.assertEqual(changed(pilot.tree(host.home), before), [])
                        self.assertFalse(host.units.exists())
                file.unlink()
                if state == host.state:
                    file.write_bytes(whole)
            self.works(host, host.add())  # near miss: the other state folder has no file

    def test_e10_a_new_home_takes_the_place_of_one_whose_state_cannot_be_read(self):
        """The way out that the guide gives: the old home stays as it is, and its units too."""
        with contextlib.closing(Installs()) as host:
            old = host.installed()
            (host.state / "routine.db").write_bytes(b"")
            before = pilot.tree(host.home)
            source, host.home = host.tool, host.folder / "new"
            for act in (host.command("engine", host.home, source, host.version),
                        host.command("token", host.home, text=pilot.TOKEN)):
                self.assertEqual(self.said(host, act), (("returned", 0), [], []))
            end, (id,), err = self.said(host, host.add(revision=host.version))
            self.assertEqual((end, err), (("returned", 0), []))
            self.assertEqual(sorted(os.listdir(host.units)), sorted(
                f"cleaners-{one}.{kind}" for one in (old, id) for kind in ("service", "timer")))
            self.assertEqual(self.said(host, host.command("run", host.home, id, time="19:00", revision=host.version)),
                             (("returned", 0), ["2026-12-02T19:00:00+00:00 noop: nothing to report"], []))
            self.assertEqual(changed(pilot.tree(source.parent.parent), before), [])

    @staticmethod
    def said(host, act):
        """(how it ended, its output, its errors), for a home that a look cannot read."""
        end = sweeping.apart(lambda: host.apart(act), host.out)
        return end, *((host.book / name).read_text(encoding="utf-8").splitlines() for name in ("stdout", "stderr"))

    def test_h5_the_units_on_weekdays_and_with_an_odd_path(self):
        units = routine._units(pathlib.Path('/a b/50%/"c"\\$HOME'), "r", "id", "7 18 * * 1-5")
        self.assertIn("\nOnCalendar=Mon..Fri *-*-* 18:07:00 UTC\n", units["timer"])
        home = '/a b/50%%/\\"c\\"\\\\$HOME'
        self.assertIn(f'"{home}/engine/r/routine.py" clock run "{home}" id\n', units["service"])

    # clock remove

    @staticmethod
    def removal(host):
        host.installed()
        row = host.left(host.run())["slots"][host.slot()]
        assert row["state"] == "noop", row
        return host.remove(host.id, day=4, time="20:00")

    def test_h9_clock_remove_is_cut(self):
        keys = (True, 1, 0, 2), (True, 1, 1, 2), (True, 1, 1, 1), (True, 1, 1, 0), (False, 1, 1, 0)
        self.assertEqual(self.sweep(self.removal, lambda host, before: dict(zip(keys, host.removes(before)))),
                         [("routine._write", "replace"), *[("routine.clock_remove", "unlink")] * 2,
                          ("routine.clock_remove", "rename")])

    def test_h9_a_copy_that_is_removed_in_part(self):
        with contextlib.closing(Installs()) as host:
            act, real = self.removal(host), shutil.rmtree
            end = host.removes(host.look())[5]

            def cut():
                def rmtree(folder):
                    real(folder / ".git/objects")
                    os.kill(os.getpid(), signal.SIGKILL)
                shutil.rmtree = rmtree
                return act()
            first = host.left(cut)
            self.assertEqual((first["exit"], first["half"]), (["killed"], ["<root>/home/pairs/look/team/one/part"]))
            self.same(host.plainly(first), end)
            self.same(host.plainly(self.works(host, act)), end)

    def test_h9_what_a_cut_clock_add_left(self):
        with contextlib.closing(Installs()) as host:
            host.installed()
            (host.units / f"cleaners-{host.id}.timer").rename(host.units / f"cleaners-{host.id}.timer.new")
            self.works(host, host.remove(host.id, day=4))
            self.assertEqual(os.listdir(host.units), [])

    def test_h8_clock_remove_refuses(self):
        with self.subTest("held"), contextlib.closing(Installs()) as host:
            self.uncertain(host)
            act = host.remove(host.id, day=3)
            self.refuses(host, act, "unresolved")
            host.there(host.issue())
            self.works(host, host.command("settle", host.home, host.id, day=3))
            self.works(host, act)
            self.assertEqual(host.far(), (False, 1, 1, 0))
        with self.subTest("running, and then this minute's slot was used"), contextlib.closing(Installs()) as host:
            id = host.installed()
            with routine._alone(host.place / "lock"):
                self.refuses(host, host.remove(id, day=4), routine.BUSY)
            host.left(host.run())
            self.refuses(host, host.remove(id, day=2, time="19:00"), "used its slot")
            self.works(host, host.remove(id, day=2, time="19:01"))
            self.assertEqual(host.far(), (False, 1, 1, 0))
        with self.subTest("another state's id, and none of the clock's"), contextlib.closing(Installs()) as host:
            self.refuses(host, host.remove("0" * 32), "does not belong to the clock")

    def test_h10_clock_remove_leaves_all_the_rest(self):
        with contextlib.closing(Installs()) as host:
            self.works(host, self.engine(host))
            (host.home / "value").mkdir()
            (host.home / "value/records").write_text("minutes", encoding="utf-8")
            act = self.removal(host)
            end = host.removes(host.look())[5]
            self.assertIn("<root>/home/value/records", end["files"])
            self.assertTrue(any(name.startswith("<root>/home/engine/<another>/") for name in end["files"]))
            for _ in range(2):
                look = self.works(host, act)
                self.same(host.plainly(look), end)
                self.assertEqual(look["lock"], ["0o600", ""])

    @classmethod
    def twice(cls, host):
        """The old id's removal, once the pair is there again."""
        act, old = cls.removal(host), host.id
        host.left(act)
        assert host.installed(day=4, time="20:01") != old
        return host.remove(old, day=5)

    def test_h12_an_old_id_is_removed_once_more(self):
        self.assertEqual(self.sweep(self.twice, lambda host, before: {(True, 2, 1, 2): host.plainly(before)},
                                    hows=(FileNotFoundError, KILL)), [])
        with contextlib.closing(Installs()) as host:
            act = self.twice(host)
            host.words |= {host.first: "<earlier id>", host.id: "<id>"}
            self.works(host, act)
            before = host.look()
            self.same(host.left(host.run(5)), host.noop(before))

    def cut(self, host, step):
        """`clock remove` dies once it has done this step: Z1, Z2 or Z3. Returns the old id."""
        act, old = self.removal(host), host.id
        at, rows = {1: f"{old}.timer", 2: f"{old}.service", 3: str(host.copy)}[step], host.removes(host.look())

        def dies():
            def dying(real):
                def call(path, *args, **more):
                    if str(path).endswith(at):
                        os.kill(os.getpid(), signal.SIGKILL)
                    return real(path, *args, **more)
                return call
            os.unlink, os.rename = dying(os.unlink), dying(os.rename)
            return act()
        look = host.left(dies)
        self.assertEqual(look["exit"], ["killed"])
        self.same(host.plainly(look), rows[step])
        return old

    def good_day(self, host):
        """The next run of the pair, on day 5, ends as noop."""
        host.words |= {host.first: "<earlier id>", host.id: "<id>"}
        before = host.look()
        self.same(host.left(host.run(5)), host.noop(before))

    def test_e9_clock_add_after_a_clock_remove_that_was_cut(self):
        for step in (1, 2, 3):
            with self.subTest(step=step), contextlib.closing(Installs()) as host:
                old = self.cut(host, step)
                self.assertNotEqual(host.installed(day=4, time="20:01"), old)
                self.assertEqual(host.far(), (True, 2, 1, 5 - step))
                self.good_day(host)

    def test_e11_an_old_id_whose_removal_was_cut_is_removed_after_the_pair_has_a_new_one(self):
        with contextlib.closing(Installs()) as host:
            old = self.cut(host, 1)
            host.installed(day=4, time="20:01")
            end = host.plainly(host.look())
            for kind in ("service", "timer"):
                del end["files"][f"<root>/units/cleaners-<look 1>.{kind}"]
            for _ in range(2):
                self.same(host.plainly(self.works(host, host.remove(old, day=5))), end)
            self.good_day(host)

    # clock settle

    def test_s12_s13_clock_settle(self):
        with contextlib.closing(Host()) as host:
            host.patch(mock.patch.dict(os.environ, {"GH_TOKEN": "inherited"}))
            host.makes = False
            settle = host.command("settle", host.home, host.id, time="18:15")
            first = host.left(host.run())
            second = host.left(settle)
            self.same(second, host.settled(first, []) | {
                "exit": ["returned", 1], "out": [f"{host.slot()} uncertain: {SAID['uncertain']}"]})
            host.there(host.issue())
            third = host.left(settle)
            self.same(third, host.settled(second, [host.issue()], "text") | {
                "exit": ["returned", 0], "out": [f"{host.slot()} created: {SAID['created']}"]})
            self.same(host.left(settle), third | {"exit": ["returned", 1], "out": [], "err": ["<id> holds nothing"]})


class Together(Rows):
    """M4 and M5: pairs of one minute, installed by the commands. A look knows a slot by its time alone, so these read the rows."""

    def add(self, host, target=SLUG, **more):
        look = host.left(host.add(target=target, **more))
        self.assertEqual((look["exit"], look["err"]), (["returned", 0], []))
        return (host.book / "stdout").read_text(encoding="utf-8").strip()

    def ran(self, host, revision, id):
        """(the slot, its row in starts, its attempt) of this pair's one run."""
        state = host.home / "state" / revision
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize((state / "routine.db").read_bytes())
            db.row_factory = sqlite3.Row
            (slot,), (start,) = ([dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE pair = ?", (id,))]
                                 for table in ("slots", "starts"))
        (at, attempt), = json.loads((state / f"{id}.attempts").read_bytes()).items()
        self.assertEqual({slot["slot"], start["slot"], at}, {"2026-12-02T18:00:00+00:00"})
        return slot, start, attempt

    def recorded(self, host, revision, id, state, target=SLUG, **facts):
        sent = "attempted" if state == "created" else "not_sent"
        slot, start, attempt = self.ran(host, revision, id)
        self.assertEqual(slot, {"pair": id, "slot": slot["slot"], "state": state, "reason": SAID[state], "hold": 0,
                                "transmission": sent, "resolution": None, "evidence": None})
        self.assertEqual(start, {"pair": id, "slot": slot["slot"], "began": "2026-12-02T18:00:30+00:00", "revision": revision,
                                 "destination": "live", "allowed": 1} | facts)
        self.assertEqual(attempt, {"repo": f"github.com/{target}", "level": "report", "version": revision, "evidence": True,
                                   "simulated": False})

    def test_m4_two_repositories_two_revisions_one_minute(self):
        def worse(source):
            for file in ("cleaner.toml", "detect.py"):
                file = source / "cleaners/look" / file
                file.write_text(file.read_text(encoding="utf-8").replace(": bad", ": worse"), encoding="utf-8")
        with contextlib.closing(Installs()) as host:
            source, another = host.second(worse)
            self.assertEqual(host.left(host.command("engine", host.home, source, another))["exit"], ["returned", 0])
            rules, host.at = host.rules(name="look"), "18:00"
            host.push({".cleaners.toml": rules, "a.md": "bad\n"})
            two = host.target("two", "team/two")
            host.commit(two, {".cleaners.toml": rules, "a.md": "bad\n"})
            (host.book / "github.com/team/two.git").symlink_to(two)
            pairs = [(host.version, SLUG, "bad"), (another, "team/two", "worse")]
            ids = [self.add(host, target, revision=revision, day=1, time="23:30") for revision, target, _ in pairs]
            for (revision, _, _), id in zip(pairs, ids):
                look = host.left(host.command("run", host.home, id, time="18:00", revision=revision))
                self.assertEqual((look["exit"], look["err"]), (["returned", 0], []))
            for (revision, target, word), id in zip(pairs, ids):
                self.recorded(host, revision, id, "created", target, at_tip=None, writes=1, known_by="reply")
                runs = host.home / "engine" / revision / "runs"
                note, = [file for file in runs.glob("*.txt")]
                self.assertEqual(note.read_text(encoding="utf-8"), f"a.md: {word}\n")
                line = json.loads((runs / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual((line["version"], line["repo"], line["outcome"]), (revision, f"github.com/{target}", "reported"))
                issue, = host.hub.read()["issues"][target]
                self.assertEqual(issue["body"], f"The cleaner `look` found 1:\n\n    a.md: {word}")
            self.assertEqual(sum(request[0] == "POST" for request in host.hub.read()["log"]), 2)

    def test_m5_the_first_three_runs_of_a_new_program_at_once(self):
        with contextlib.closing(Installs()) as host:
            source, another = host.second()
            for act in (host.command("engine", host.home, source, another), host.remove(host.first, day=3)):
                self.assertEqual(host.left(act)["exit"], ["returned", 0])
            names, rule = ("docs-refs", "look", "bold"), 'enabled = true\nlevel = "report"\nschedule = "0 18 * * *"\n'
            host.push({".cleaners.toml": '[privacy]\nproviders = ["claude"]\n' + "".join(
                f"[cleaners.{name}]\n{rule}outputs = {{ issue = 1 }}\n" for name in names)})
            ids = []
            for name in names:
                host.about(name, "18:00")
                ids.append(self.add(host, revision=another, day=1, time="23:30"))
            out, starts, planted = [host.book / f"out{number}" for number in range(3)], len(host.look()["detectors"]), 0
            pids = []
            for name, id, file in zip(names, ids, out):
                host.about(name, "18:00")
                planted += len(host.cases)
                pids.append(sweeping.launch(host.command("run", host.home, id, time="18:00", revision=another), file))
            self.assertEqual([sweeping.land(*one) for one in zip(pids, out)], [("returned", 0)] * 3)
            for id in ids:
                self.recorded(host, another, id, "noop", at_tip=1, writes=0, known_by=None)
            runs = host.home / "engine" / another / "runs"
            self.assertEqual(os.listdir(runs), ["ledger.jsonl"])
            lines = [json.loads(line) for line in (runs / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sorted((line["cleaner"], line["version"], line["outcome"]) for line in lines),
                             sorted((name, another, "noop") for name in names))
            self.assertEqual(len(host.look()["detectors"]) - starts, planted + 3)


class Guide(Rows):
    """G1: the clock guide, followed by its text."""

    def test_the_clock_guide_runs_in_order_on_a_disposable_host(self):
        text = (guides.ROOT / "README.md").read_text(encoding="utf-8")
        with contextlib.closing(Host(broken=False)) as host:
            source, revision = host.second()
            shutil.rmtree(host.home)  # nothing is installed
            section = text.split(f"\n## {guides.CLOCK['README.md'][0]}\n")[1]
            rules = "\n".join(line.strip() for line in re.search(r"```toml\n(.*?)```", section, re.S)[1].splitlines())
            host.commit(host.remote, {".cleaners.toml": f'[privacy]\nproviders = ["claude"]\n{rules}\n'})
            host.words |= {host.git(host.remote, "rev-parse", "HEAD"): "<tip>", revision: "<version>"}
            engine = host.home / "engine" / revision
            host.tool, host.state = engine, host.home / "state" / revision
            host.copy = host.home / "pairs/docs-refs" / SLUG / revision
            called = host.book / "called"
            (host.book / "bin").mkdir()
            (host.book / "bin/systemctl").write_text(f"#!/bin/sh\ntouch {called}\n", encoding="utf-8")
            (host.book / "bin/systemctl").chmod(0o700)
            host.patch(mock.patch.dict(os.environ, PATH=f"{host.book}/bin:{os.environ['PATH']}"))
            values = {"<home>": host.home, "<source>": source, "<revision>": revision, "<units>": host.units,
                      "<owner/repo>": SLUG, "<first-day>": "2026-12-02"}

            def outside():
                """Every file and folder but the two that the commands take to write in, and the fixture's own book."""
                return {str(path): (path.lstat().st_mode, path.read_bytes() if path.is_file() else None)
                        for path in host.folder.rglob("*") if path.is_relative_to(source) or not any(
                            path.is_relative_to(own) for own in (host.home, host.units, host.book))}

            def gives(words, day, time, text=""):
                """(exit code, output, errors) of this command, by the program that it names."""
                self.assertEqual(pathlib.Path(words[1]).name, "routine.py")

                def act():
                    host.use(source if words[1] == "routine.py" else pathlib.Path(words[1]).parent)
                    routine._utc, sys.stdin = pilot.at(day, time), io.StringIO(text)
                    return routine.main(["routine.py", *words[2:]])
                end = sweeping.apart(lambda: host.apart(act), host.out)
                self.assertEqual(end[0], "returned", end)
                return end[1], *((host.book / name).read_text(encoding="utf-8").splitlines() for name in ("stdout", "stderr"))

            def follows(blocks, day, time):
                """The output of each engine command under one heading, which must exit 0. The owner's are left out."""
                printed = []
                for (line,) in blocks:
                    if line.startswith("systemctl"):
                        continue
                    if "<rules-hash>" in line:  # looked up as the text says, by a refusal
                        code, out, err = gives(shlex.split(filled(line, {"<rules-hash>": "0"})), day, time)
                        self.assertEqual((code, out, len(err)), (1, [], 1))
                        values["<rules-hash>"] = re.fullmatch(
                            r"the rules file is not the approved one: at commit [0-9a-f]{40} its hash is ([0-9a-f]{64})", err[0])[1]
                    code, out, err = gives(shlex.split(filled(line)), day, time, f"{pilot.TOKEN}\n")
                    self.assertEqual((code, err), (0, []), line)
                    if "clock add" in line:
                        values["<id>"], = out
                    printed.append(out)
                return printed

            def filled(line, more={}):
                for name, value in (values | more).items():
                    line = line.replace(name, str(value))
                self.assertNotRegex(line, "[<>]")
                return line

            before = outside()
            (_, install, _), (_, pause, _), (_, inspect, _), (_, undo, _) = guides.clock_guide("README.md", text)
            self.assertEqual([len(out) for out in follows(install, 1, "23:30")], [0, 0, 1])
            host.id = values["<id>"]
            host.words[host.id] = "<id>"
            service, timer = ((host.units / f"cleaners-{host.id}.{kind}").read_text(encoding="utf-8")
                              for kind in ("service", "timer"))
            self.assertIn("\nOnCalendar=*-*-* 18:00:00 UTC\n", timer)
            started = shlex.split(re.search(r"^ExecStart=:(.*)$", service, re.M)[1])
            for day in range(2, 9):  # what the timer starts, seven times
                self.assertEqual(gives(started, day, "18:00"),
                                 (0, [f"2026-12-{day:02}T18:00:00+00:00 noop: nothing to report"], []))
            self.assertEqual(follows(pause, 8, "18:00"), [[], []])
            shown, (daily,), whole = follows(inspect, 8, "18:00")
            pair, = json.loads("\n".join(shown))
            self.assertEqual((pair["id"], pair["paused"], pair["held"]), (host.id, False, False))
            self.assertEqual(daily, "2026-12-08: 1 of 1 ended with nothing pending, noop 1; 7 of 7 days complete")
            self.assertEqual((len(whole), whole[-1]), (8, "7 of 7 complete"))

            z0 = host.look()
            self.assertEqual(follows(undo, 8, "18:01"), [[], []])  # the minute that was used last has passed
            z5 = copy.deepcopy(z0) | {"copy": None}
            z5["pairs"][0] |= {"paused": 1, "retired": "2026-12-08T18:01:30+00:00"}
            for kind in ("service", "timer"):
                del z5["files"][f"<root>/units/cleaners-<id>.{kind}"]
            self.same(host.look(), z5)
            self.assertEqual(os.listdir(host.copy.parent), ["lock"])
            self.assertEqual(outside(), before)
            self.assertEqual((shutil.which("systemctl"), called.exists()), (str(host.book / "bin/systemctl"), False))


if __name__ == "__main__":
    unittest.main()
