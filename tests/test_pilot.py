"""One scheduled attempt end to end, offline: real detector, commits and processes, a fake destination and a given clock."""
import builtins
import contextlib
import copy
import errno
import io
import json
import os
import pathlib
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cleaner  # noqa: E402
import delivery  # noqa: E402
import routine  # noqa: E402

DAILY = "0 18 * * *"
LATER = "0 19 * * *"
TOKEN = "inert-token-text"
TOOL = (".gitignore", "cleaner.py", "routine.py", "delivery.py", "outcomes.py", "schema/validate.py", "scripts/check_docs.py",
        "cleaners/docs-refs/cleaner.toml", "cleaners/docs-refs/detect.py", "tests/test_pilot.py")
CLEAN, BROKEN, WORSE = "# One\n", "# One\n[a](gone.md)\n", "# One\n[a](gone.md)\n[b](lost.md)\n"
FINDING = "README.md:2: link to 'gone.md' names no tracked file"
TITLE = "Cleaner docs-refs: findings"
BODY = f"The cleaner `docs-refs` found 1:\n\n    {FINDING}"
NO_REPORT = "no saved report for this slot; look at the destination before you acknowledge it"

# Where a stop hits `routine.py tick`: the first line of routine.py with this text, and how many lines further.
STOPS = {"lock taken": ("if not alone.acquire(", 2), "redirecting": ("os.dup2(nothing.fileno(), 2)", 0),
         "restoring": ("os.dup2(errors, 2)", 0), "releasing": ("alone.release()", 0)}

# A second cleaner, whose detector can also break, or tell all that it was given.
CARD = 'problem = "x"\n[cases.a]\nexpected = ["a.md: bad"]\nfiles = {"a.md" = "bad"}\n' \
       '[cases.b]\nexpected = []\nfiles = {"a.md" = "fine"}\n'
LOOK = """import os, pathlib, sys
for path in sorted(str(p) for p in pathlib.Path('.').rglob('*.md')):
    text = open(path).read()
    if 'bad' in text: print(path + ': bad')
    if 'crash' in text: sys.exit('private words of the detector')
    if 'dump' in text:
        print('env', dict(os.environ))
        for file in sorted(p for p in pathlib.Path('.').rglob('*') if p.is_file()): print(str(file), repr(file.read_text()))
"""


def slot(day, hour=18):
    return f"2026-12-{day:02}T{hour}:00:00+00:00"


def at(day, clock="18:00"):
    return lambda: datetime.fromisoformat(f"2026-12-{day:02}T{clock}:30+00:00")


class Destination:
    """github.com in a file: its issues and every request. A process can stop at one point, to be killed there."""

    def __init__(self, file, point=None, reached=None):
        self.file, self.point, self.reached = pathlib.Path(file), point, reached
        self.posted, self.on_get = False, None

    def read(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def change(self, **fields):
        new = self.file.with_suffix(f".{os.getpid()}")
        new.write_text(json.dumps(self.read() | fields), encoding="utf-8")
        new.replace(self.file)

    def hold(self, *_, **__):
        pathlib.Path(self.reached).write_text("here", encoding="utf-8")
        time.sleep(60)
        os._exit(98)

    def stop(self, point):
        if self.point == point:
            self.hold()

    def count(self, method=None):
        return sum(method in (None, request[0]) for request in self.read()["requests"])

    def add(self, slug, title, body, labels=()):
        issues = self.read()["issues"]
        number = len(issues.setdefault(slug, [])) + 1
        api = f"https://api.github.com/repos/{slug}"
        made = {"id": 1000 + number, "node_id": f"I_abc{number}", "number": number, "title": title, "body": body,
                "state": "open", "labels": [{"name": name} for name in labels], "url": f"{api}/issues/{number}",
                "repository_url": api, "html_url": f"https://github.com/{slug}/issues/{number}"}
        issues[slug].append(made)
        self.change(issues=issues)
        return made

    def tip(self, repo):
        """The commit that the default branch is at, which routine.tick asks for without a request."""
        return self.read()["tips"].get(repo.removeprefix("github.com/"))

    def __call__(self, method, path, token, payload=None):
        assert token == TOKEN, "another token"
        data, (path, _, query) = self.read(), path.partition("?")
        self.change(requests=data["requests"] + [[method, path]])
        parts = path.split("/")
        slug, rest = "/".join(parts[2:4]), parts[4:]
        if method == "POST":
            self.posted = True
            self.stop("POST")
            made = self.add(slug, payload["title"], payload["body"], payload.get("labels", ()))
            self.stop("stored")
            if data["reply"] == "lost":
                raise cleaner.Undelivered("private words of the destination")
            return made | (data["reply"] or {})
        self.stop("confirm" if self.posted else "first GET")
        if self.on_get:
            self.on_get()
        if rest == ["commits"]:
            return [{"sha": data["tips"][slug]}]
        if rest == ["issues"]:
            page = 1 if data["repeat"] else int(query.rpartition("page=")[2])
            return data["issues"].get(slug, [])[::-1][(page - 1) * 100:page * 100]
        if not rest:
            return {"permissions": {"push": data["push"]}}
        return {"name": rest[1], "archived_at": None}


def before_line(point, call):
    """Call this when the process is about to run that line of routine.py."""
    text, further = STOPS[point]
    lines = pathlib.Path(routine.__file__).read_text(encoding="utf-8").splitlines()
    line = next(number for number, code in enumerate(lines, 1) if text in code) + further

    def trace(frame, event, _):
        if frame.f_code.co_filename != routine.__file__:
            return None
        if event == "line" and frame.f_lineno == line:
            call()
        return trace
    sys.settrace(trace)


def child(spec):
    """One call in a process of its own, which knows only what is on disk."""
    socket.socket.connect = lambda *_: os._exit(99)
    clock = lambda: datetime.fromisoformat(spec["at"])  # noqa: E731
    hub = Destination(spec["hub"], spec["point"], spec["reached"])
    where = (spec["name"], hub) if spec["name"] else None
    if spec["point"] == "start":
        delivery.recording = hub.hold
    if spec["point"] == "detect":
        cleaner.detect = hub.hold
    if spec["cached"]:
        tempfile.tempdir = spec["cached"]
    if spec["op"] == "main":
        real = routine.tick
        routine._utc, routine.tick = clock, lambda state, id, now: real(state, id, now, where)
        if spec["point"] in STOPS:
            signal.signal(signal.SIGINT, signal.default_int_handler)  # a shell's background job starts with it ignored
            before_line(spec["point"], hub.hold)
        return routine.main(["routine.py", *spec["argv"]])
    try:
        result = getattr(routine, spec["op"])(spec["state"], spec["id"], clock, where)
    except routine.Refused as error:
        result = {"refused": str(error)}
    hub.stop("settled")
    print(json.dumps(result))


def tree(root):
    """Every entry under root: its mode, its time when it is a folder, since a probe file leaves only that, and its bytes."""
    found = {}
    for path in [root, *sorted(root.rglob("*"))]:
        info = path.lstat()
        found[str(path.relative_to(root))] = (info.st_mode, info.st_mtime_ns, None if path.is_dir() and not path.is_symlink()
                                              else os.readlink(path) if path.is_symlink() else path.read_bytes())
    return found


_opens = None  # while a list, every open that could write goes in it; an audit hook cannot be removed


def _audit(event, args):
    if _opens is not None and event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        _opens.append((os.fsdecode(args[0]) if not isinstance(args[0], int) else "", args[2]))


sys.addaudithook(_audit)


@contextlib.contextmanager
def opens():
    """Every (path, flags) that this process opens or tries to open in a way that could write."""
    global _opens
    _opens = seen = []
    try:
        yield seen
    finally:
        _opens = None


@contextlib.contextmanager
def failing(*saves, keep=()):
    """Make the given saves, each (file name, moment, which one), and removals of keep fail.

    The moment is "before" or "after" the rename, or "stopped" for a Ctrl+C right after it.
    """
    real_replace, real_fsync, real_unlink, seen, armed = os.replace, os.fsync, os.unlink, [], []

    def replace(src, dst, **more):
        seen.append(dst)
        moments = [when for name, when, number in saves if name == dst and seen.count(dst) == number]
        if "before" in moments:
            raise OSError(errno.ENOSPC, "no space")
        real_replace(src, dst, **more)
        armed.extend(moments)

    def fsync(file):
        real_fsync(file)
        if armed and stat.S_ISDIR(os.fstat(file).st_mode):
            raise KeyboardInterrupt if armed.pop() == "stopped" else OSError(errno.EIO, "not flushed")

    def unlink(path, **more):
        if path in keep:
            raise OSError(errno.EIO, "not removed")
        real_unlink(path, **more)

    with mock.patch.multiple(os, replace=replace, fsync=fsync, unlink=unlink):
        yield


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.state, self.processes = self.folder / "state", 0
        self.tool = self.copy_tool(self.folder / "tool")
        self.hub = Destination(self.folder / "hub.json")
        self.hub.file.write_text(json.dumps(
            {"tips": {}, "issues": {}, "requests": [], "push": True, "reply": None, "repeat": False}), encoding="utf-8")
        self.live = []
        self.patch(mock.patch.dict(os.environ, GH_TOKEN=TOKEN, GITHUB_TOKEN=""))
        self.patch(mock.patch.object(socket.socket, "connect", lambda *args: self.live.append(args)))
        self.patch(mock.patch.object(cleaner, "github", lambda *args: self.live.append(args)))
        self.addCleanup(lambda: self.assertEqual(self.live, [], "a real connection was tried"))
        self.use(self.tool)
        self.repo = self.target("one", "team/one")

    def patch(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def use(self, tool):
        self.patch(mock.patch.multiple(cleaner, ROOT=tool, RUNS=tool / "runs", CLEANERS=tool / "cleaners"))

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def copy_tool(self, tool):
        for name in TOOL:
            (tool / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, tool / name)
        look = tool / "cleaners/look"
        look.mkdir()
        (look / "cleaner.toml").write_text(CARD, encoding="utf-8")
        (look / "detect.py").write_text(LOOK, encoding="utf-8")
        self.git(self.folder, "init", "-q", str(tool))
        self.git(tool, "add", "-A")
        self.git(tool, "commit", "-qm", "tool")
        self.version = self.git(tool, "rev-parse", "HEAD")
        return tool

    def target(self, name, slug=None, readme=CLEAN, **rules):
        repo = self.folder / name
        repo.mkdir()
        self.git(repo, "init", "-q")
        if slug:
            self.git(repo, "remote", "add", "origin", f"https://github.com/{slug}.git")
        self.commit(repo, {"README.md": readme, ".cleaners.toml": self.rules(**rules)})
        return repo

    def rules(self, level="report", enabled="true", schedule=DAILY, name="docs-refs", never=(), more=None):
        more = ("outputs = { issue = 1 }\n" if level == "report" else "") if more is None else more
        return (f'[privacy]\nproviders = ["claude"]\nnever_read = {json.dumps(list(never))}\n[cleaners.{name}]\n'
                f'enabled = {enabled}\nlevel = "{level}"\nschedule = "{schedule}"\n{more}')

    def commit(self, repo, files):
        for path, text in files.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text, encoding="utf-8")
        self.git(repo, "add", "-A", "-f")
        self.git(repo, "commit", "-qm", "x", "--allow-empty")
        with contextlib.suppress(subprocess.CalledProcessError):
            slug = self.git(repo, "remote", "get-url", "origin").removeprefix("https://github.com/").removesuffix(".git")
            self.hub.change(tips=self.hub.read()["tips"] | {slug: self.git(repo, "rev-parse", "HEAD")})

    def enroll(self, repo=None, name="docs-refs", schedule=DAILY):
        return routine.enroll(self.state, repo or self.repo, name, schedule, at(1, "00:00"))

    def tick(self, id, day, clock="18:00", where="lab"):
        return routine.tick(self.state, id, at(day, clock), (where, self.hub) if where else None)

    def reconcile(self, id, day=1, where="lab"):
        return routine.reconcile(self.state, id, at(day, "18:05"), (where, self.hub))

    def refused(self, words, call, *args, **more):
        with self.assertRaises(routine.Refused) as caught:
            call(*args, **more)
        self.assertIn(words, str(caught.exception))

    def slots(self, id, day=1, clock="18:05"):
        pair, = (pair for pair in routine.status(self.state, at(day, clock)) if pair["id"] == id)
        return {row["slot"]: row for row in pair["slots"]}

    def ended(self, id, day=1):
        """(state, hold, transmission, resolution) of the slot of this day."""
        row = self.slots(id, day)[slot(day)]
        return row["state"], row["hold"], row["transmission"], row["resolution"]

    def attempts(self, id):
        file = self.state / f"{id}.attempts"
        return json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}

    def ledger(self, tool=None):
        file = (tool or self.tool) / "runs/ledger.jsonl"
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []

    def value(self, id, day=1, repo="github.com/team/one", records=None):
        records = records or {"observations": [], "judgments": [], "minutes": []}
        return routine.value(self.state, id, at(day, "18:05"), repo, records)

    def history(self, *args, **more):
        """What the attempts support and exclude, over all levels and versions."""
        groups = self.value(*args, **more)["summary"]["history"]
        return [(group["supporting"], group["excluded"]) for group in groups]

    # Processes

    def start(self, op, id, day, clock="18:00", point=None, name="lab", argv=(), cached=None, tool=None, **env):
        self.processes += 1
        reached = self.folder / f"reached{self.processes}"
        spec = {"op": op, "state": str(self.state), "id": id, "at": at(day, clock)().isoformat(), "point": point,
                "hub": str(self.hub.file), "reached": str(reached), "name": name, "argv": list(argv), "cached": cached}
        process = subprocess.Popen(
            [sys.executable, "-B", str((tool or self.tool) / "tests/test_pilot.py"), "child", json.dumps(spec)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.folder, env=os.environ | env)
        self.addCleanup(lambda: (process.kill(), process.communicate()))
        if point:
            deadline = time.monotonic() + 30
            while not reached.exists():
                self.assertIsNone(process.poll(), "it ended before the point")
                self.assertLess(time.monotonic(), deadline, "it never reached the point")
                time.sleep(0.01)
        return process

    def end(self, process):
        out, err = process.communicate(timeout=60)
        self.assertEqual((process.returncode, err), (0, ""))
        return json.loads(out)

    def kill(self, process):
        process.kill()
        process.communicate()
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def apart(self, *args, **more):
        """One call in its own process, to its end."""
        return self.end(self.start(*args, **more))

    def command(self, *argv, id=None, day=1, clock="18:00", name=None, **more):
        """(exit code, output, errors) of the command line."""
        process = self.start("main", id, day, clock, name=name, argv=[str(arg) for arg in argv], **more)
        out, err = process.communicate(timeout=60)
        return process.returncode, out, err


class D01(Base):
    def test_d01_a_quiet_slot_then_a_broken_link_in_a_new_commit(self):
        id = self.enroll()
        self.assertIsNone(self.tick(id, 1, "17:59"))
        self.assertEqual((self.attempts(id), self.ledger()), ({}, []))
        self.assertEqual(self.tick(id, 1), {"slot": slot(1), "state": "noop", "reason": "simulated: nothing to report",
                                            "simulated": True})
        self.assertEqual((self.hub.count(), len(self.ledger())), (0, 1))
        self.assertIsNone(self.tick(id, 1))  # the slot is taken
        self.commit(self.repo, {"README.md": BROKEN})
        before = tree(self.repo)
        self.assertEqual(self.tick(id, 2)["state"], "created")
        self.assertEqual((self.hub.count("GET"), self.hub.count("POST"), len(self.ledger())), (3, 1, 2))
        issue, = self.hub.read()["issues"]["team/one"]
        self.assertEqual((issue["title"], issue["body"]), (TITLE, BODY))
        self.assertEqual(self.ended(id, 2), ("created", False, "attempted", None))
        self.assertEqual(self.attempts(id), {slot(day): {"repo": "github.com/team/one", "level": "report",
                                                         "version": self.version, "evidence": True, "simulated": True}
                                             for day in (1, 2)})
        self.assertEqual([line["outcome"] for line in self.ledger()], ["noop", "reported"])
        self.assertEqual(tree(self.repo), before)
        self.assertEqual({file.name: stat.S_IMODE(file.stat().st_mode) for file in self.state.iterdir()},
                         dict.fromkeys(("routine.db", f"{id}.lock", f"{id}.attempts", f"{id}.report"), 0o600))
        # The same finding at the next slot
        self.assertEqual(self.tick(id, 3)["state"], "reused")
        self.assertEqual((self.hub.count("GET"), self.hub.count("POST")), (5, 1))
        self.assertEqual(self.history(id, 3), [({"noop": 1, "created": 1, "reused": 1}, {})])

    def test_d01_the_command_line_runs_a_shadow_check_from_enrollment_to_retirement(self):
        self.commit(self.repo, {".cleaners.toml": self.rules("shadow"), "README.md": BROKEN})
        code, out, err = self.command("enroll", self.state, self.repo, "docs-refs", DAILY, clock="00:00")
        id = out.strip()
        self.assertEqual((code, len(id), err), (0, 32, ""))
        self.assertEqual(self.command("tick", self.state, id, clock="12:00"), (0, "nothing was due\n", ""))
        self.assertEqual(self.command("tick", self.state, id),
                         (0, f"{slot(1)} local_only: the findings are in the local notes\n", ""))
        code, out, err = self.command("status", self.state, clock="18:05")
        self.assertEqual((code, err, json.loads(out)[0]["slots"][0]["state"]), (0, "", "local_only"))
        records = self.folder / "records.json"
        records.write_text('{"observations": [], "judgments": [], "minutes": []}', encoding="utf-8")
        code, out, err = self.command("value", self.state, id, "github.com/team/one", records, clock="18:05")
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(out)
        self.assertEqual(summary["summary"]["history"], [{"level": "shadow", "version": self.version, "attempts": 1,
                                                          "supporting": {"local_only": 1}, "excluded": {}}])
        self.assertEqual({key: value for key, value in summary.items() if key != "summary"},
                         {"cleaner": "docs-refs", "repo": "github.com/team/one", "simulated": False,
                          "other_repositories": 0, "without_attempt": {}})
        self.assertEqual(self.command("pause", self.state, id), (0, "", ""))
        self.assertEqual(self.command("tick", self.state, id, day=2), (1, f"{slot(2)} blocked: paused\n", ""))
        self.assertEqual(self.command("resume", self.state, id), (0, "", ""))
        self.assertEqual(self.command("retire", self.state, id, day=2, clock="18:05"), (0, "", ""))
        self.assertEqual(self.command("tick", self.state, id, day=3), (1, "", f"{id} is retired\n"))
        for wrong in ((), ("tick", self.state), ("reconcile", self.state, id), ("tick", self.state, id, "lab")):
            code, out, err = self.command(*wrong)
            self.assertEqual((code, out, "routine.py tick" in err), (2, "", True))

    def test_d01_an_error_that_is_no_refusal_shows_its_type_alone(self):
        id = self.enroll()
        records = self.folder / "records.json"
        records.write_text('{"private": ', encoding="utf-8")
        code, out, err = self.command("value", self.state, id, "github.com/team/one", records)
        self.assertEqual((code, out, err), (1, "", "JSONDecodeError; read `status` before you go on\n"))

    def test_d01_the_records_file_has_exactly_three_lists(self):
        id = self.enroll()
        for records in ([], {"observations": [], "judgments": []},
                        {"observations": [], "judgments": [], "minutes": [], "attempts": []}):
            self.refused("exactly", routine.value, self.state, id, at(1), "github.com/team/one", records)
        self.assertEqual(self.value(id)["summary"]["history"], [])


class D02(Base):
    def test_d02_a_second_enabled_cleaner_never_runs(self):
        self.commit(self.repo, {"README.md": "bad\n[a](gone.md)\n", ".cleaners.toml": self.rules()
                                + '[cleaners.look]\nenabled = true\nlevel = "report"\noutputs = { issue = 1 }\n'
                                + f'schedule = "{LATER}"\n'})
        first = self.enroll()
        ran, real = [], cleaner.detect
        self.patch(mock.patch.object(cleaner, "detect", lambda name, *args: ran.append(name) or real(name, *args)))
        for enrolled, day in ((False, 1), (True, 2)):
            second = self.enroll(name="look", schedule=LATER) if enrolled else None
            self.tick(first, day)
            self.assertEqual(set(ran), {"docs-refs"})
            self.assertEqual({line["cleaner"] for line in self.ledger()}, {"docs-refs"})
            self.assertEqual([issue["title"] for issue in self.hub.read()["issues"]["team/one"]], [TITLE])
            self.assertFalse(list((self.tool / "runs").glob("*look*")))
        self.assertIsNone(self.tick(second, 2))
        self.assertEqual(set(ran), {"docs-refs"})
        self.assertEqual(self.tick(second, 2, "19:00")["state"], "created")  # control: at its own slot it does
        self.assertIn("look", ran)

    def test_d02_revoked_rules_block_the_slot_and_the_old_one_is_not_replayed(self):
        id, day = self.enroll(), 0
        self.commit(self.repo, {"README.md": BROKEN})
        for rules in (self.rules(enabled="false"), '[privacy]\nproviders = ["claude"]\n', "not = [toml",
                      self.rules(more=""), self.rules(more="outputs = { issue = 1 }\ntypo = 1\n"), self.rules("propose")):
            for read_before in (True, False):  # by the routine before the start, then by the callback alone
                with self.subTest(rules, read_before=read_before):
                    day += 1
                    self.commit(self.repo, {".cleaners.toml": rules})
                    before, lines = self.hub.count(), len(self.ledger())
                    with contextlib.nullcontext() if read_before else mock.patch.object(routine, "_refusal", return_value=""):
                        self.assertEqual(self.tick(id, day)["state"], "blocked")
                    self.assertEqual(self.ended(id, day), ("blocked", False, "not_sent", None))
                    self.assertEqual((self.hub.count() - before, len(self.ledger()) - lines), (0, 0))
        self.commit(self.repo, {".cleaners.toml": self.rules()})
        self.assertIsNone(self.tick(id, day, "18:01"))
        self.assertEqual(self.tick(id, day + 1)["state"], "created")
        self.assertEqual(self.hub.count("POST"), 1)
        self.assertEqual(self.value(id, day + 1)["without_attempt"], {"blocked": day})

    def test_d02_report_changed_to_shadow_stays_local(self):
        id = self.enroll()
        self.commit(self.repo, {"README.md": BROKEN, ".cleaners.toml": self.rules("shadow")})
        self.assertEqual(self.tick(id, 1)["state"], "local_only")
        self.assertEqual((self.hub.count(), self.ended(id)), (0, ("local_only", False, "not_sent", None)))
        self.assertFalse((self.state / f"{id}.report").exists())
        self.commit(self.repo, {".cleaners.toml": self.rules()})
        self.assertEqual(self.tick(id, 2)["state"], "created")

    def test_d02_no_push_access_or_no_destination_refuses_before_the_send(self):
        id = self.enroll()
        self.commit(self.repo, {"README.md": BROKEN, ".cleaners.toml": self.rules(
            more='outputs = { issue = 1, label = 1 }\nissue_label = "upkeep"\n')})
        self.hub.change(push=False)
        self.assertEqual(self.tick(id, 1)["state"], "blocked")
        self.assertEqual(self.tick(id, 2, where=None)["state"], "blocked")
        self.assertEqual([self.ended(id, day) for day in (1, 2)], [("blocked", False, "not_sent", None)] * 2)
        self.assertEqual(self.hub.count("POST"), 0)
        self.assertEqual([row["simulated"] for row in self.attempts(id).values()], [True, False])
        self.hub.change(push=True)
        self.assertEqual(self.tick(id, 3)["state"], "created")
        self.assertEqual(self.hub.read()["issues"]["team/one"][0]["labels"], [{"name": "upkeep"}])
        self.assertEqual(self.tick(id, 4)["state"], "reused")

    def test_d02_a_full_page_that_repeats_ends_the_search(self):
        id = self.enroll()
        self.commit(self.repo, {"README.md": BROKEN})
        for number in range(130):
            self.hub.add("team/one", f"Other {number}", "x")
        self.hub.change(repeat=True)
        self.assertEqual(self.tick(id, 1)["state"], "failed")
        self.assertEqual((self.ended(id), self.hub.count("POST")), (("failed", False, "not_sent", None), 0))
        self.hub.change(repeat=False)
        self.assertEqual((self.tick(id, 2)["state"], self.hub.count("POST")), ("created", 1))

    def test_d02_the_origin_changed_between_slots(self):
        id = self.enroll()
        self.tick(id, 1)
        self.git(self.repo, "remote", "set-url", "origin", "https://github.com/team/renamed.git")
        self.tick(id, 2)
        self.tick(id, 3)
        for repo, count in (("github.com/team/one", 1), ("github.com/team/renamed", 2), ("github.com/team/none", 0)):
            got = self.value(id, 3, repo=repo)
            self.assertEqual([group["attempts"] for group in got["summary"]["history"]], [count] if count else [])
            self.assertEqual((got["other_repositories"], got["simulated"]), (3 - count, count > 0))

    def test_d02_a_target_without_a_remote_is_named_by_its_path(self):
        repo = self.target("no remote", readme=BROKEN, level="shadow")
        id = self.enroll(repo)
        self.assertEqual(self.tick(id, 1)["state"], "local_only")
        self.assertEqual(self.ledger()[0]["repo"], "local/no-remote")
        self.assertEqual(self.history(id, repo="local/no-remote"), [({}, {"unidentifiable": 1})])

    def test_d02_everything_is_read_from_the_enrolled_folder_wherever_the_path_leads(self):
        for number, level in enumerate(("report", "shadow"), 1):
            with self.subTest(level):
                repo = self.target(f"real{number}", f"team/real{number}", BROKEN, level=level)
                other = self.target(f"other{number}", f"team/other{number}", WORSE, enabled="false")
                self.commit(other, {".cleaners.toml": self.rules(level)})
                mine, theirs = self.enroll(repo), self.enroll(other)
                self.hub.change(reply="lost", issues={})
                held = self.start("tick", theirs, 1, point="detect")
                self.kill(held)
                before, moved, real = self.ended(theirs), self.folder / f"moved{number}", routine.run_due

                def redirect(state, id, clock, callback, mark):
                    def moving(pair, when):
                        repo.rename(moved)
                        repo.symlink_to(other)
                        return callback(pair, when)
                    return real(state, id, clock, moving, mark)

                self.hub.change(reply=None)
                contents = tree(other)
                with mock.patch.object(routine, "run_due", redirect):
                    self.assertEqual(self.tick(mine, 1)["state"], "created" if level == "report" else "local_only")
                self.assertEqual(self.ledger()[-1]["repo"], f"github.com/team/real{number}")
                notes = max((self.tool / "runs").glob("*.txt"))
                self.assertEqual(notes.read_text(encoding="utf-8"), FINDING + "\n")
                self.assertEqual(self.hub.read()["issues"].keys(), {"team/real1"} if level == "report" else set())
                self.assertEqual((self.ended(theirs), before[:2]), (before, ("interrupted", True)))
                self.assertEqual(tree(other), contents)

    def test_d02_a_scheduled_run_copies_no_link(self):
        outside = self.folder / "outside"
        outside.mkdir()
        (outside / "a.md").write_text(BROKEN, encoding="utf-8")
        self.commit(self.repo, {".cleaners.toml": self.rules("shadow"), "linked.md": CLEAN, "sub/a.md": CLEAN})
        id = self.enroll()
        (self.repo / "linked.md").unlink()
        (self.repo / "linked.md").symlink_to(outside / "a.md")
        shutil.rmtree(self.repo / "sub")
        (self.repo / "sub").symlink_to(outside)
        self.assertEqual(self.tick(id, 1)["state"], "noop")
        (self.repo / "linked.md").unlink()
        shutil.copyfile(outside / "a.md", self.repo / "linked.md")
        self.assertEqual(self.tick(id, 2)["state"], "local_only")  # control: an ordinary file is copied
        note, = (self.tool / "runs").glob("*.txt")
        self.assertEqual(note.read_text(encoding="utf-8"), FINDING.replace("README", "linked") + "\n")

    def test_d02_a_manual_run_refuses_a_root_that_became_a_link(self):
        self.commit(self.repo, {".cleaners.toml": self.rules("shadow"), "README.md": BROKEN})
        real = cleaner.run_one

        def swap(*args):
            self.repo.rename(self.folder / "moved")
            self.repo.symlink_to(self.folder / "moved")
            return real(*args)

        out = io.StringIO()
        with mock.patch.object(cleaner, "run_one", swap), contextlib.redirect_stdout(out):
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 1)
        self.assertEqual(out.getvalue(), "docs-refs: FAILED, the repo has no tracked file it may read\n")

    def test_d02_a_manual_run_prints_and_writes_what_it_did_before(self):
        # The texts and files are those of cleaner.py at a3c26dd.
        self.commit(self.repo, {".cleaners.toml": self.rules("shadow")})
        for readme, enabled, code, says in (
                (CLEAN, "true", 0, "docs-refs: nothing to do\n"),
                (BROKEN, "true", 0, "docs-refs: would report 1, noted in {note}\n  " + FINDING + "\n"),
                (BROKEN, "false", 0, "No cleaner is enabled in .cleaners.toml.\n")):
            self.commit(self.repo, {"README.md": readme, ".cleaners.toml": self.rules("shadow", enabled)})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), code)
            note = next((self.tool / "runs").glob("*.txt"), "")
            self.assertEqual(out.getvalue(), says.format(note=note))
        self.assertEqual([line["outcome"] for line in self.ledger()], ["noop", "reported"])
        self.assertEqual(self.state.exists(), False)
        self.commit(self.repo, {".cleaners.toml": self.rules()})
        out = io.StringIO()
        with mock.patch.object(cleaner, "github", self.hub), contextlib.redirect_stdout(out):
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 0)
            self.hub.change(tips={"team/one": "f" * 40})
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 1)
        self.assertIn("docs-refs: opened https://github.com/team/one/issues/1\n", out.getvalue())
        self.assertIn("docs-refs: BLOCKED, check out the current default branch", out.getvalue())

    def test_d02_the_tool_inside_another_enrolled_target_runs_nothing(self):
        self.commit(self.repo, {"README.md": BROKEN})
        outer = self.target("outer", "team/outer")
        inner = self.copy_tool(outer / "tools")
        id, _ = self.enroll(), self.enroll(outer)
        before = tree(outer)
        got = self.apart("tick", id, 1, tool=inner)
        self.assertEqual((got["state"], got["reason"]),
                         ("blocked", "simulated: the notes of this tool could land in an enrolled target"))
        self.assertEqual(tree(outer), before)
        self.assertEqual((self.ended(id), self.attempts(id), self.hub.count()), (("blocked", False, "not_sent", None), {}, 0))
        records = self.folder / "records.json"
        records.write_text('{"observations": [], "judgments": [], "minutes": []}', encoding="utf-8")
        for command in (["status", self.state], ["value", self.state, id, "github.com/team/one", records]):
            subprocess.run([sys.executable, str(inner / "routine.py"), *map(str, command)], check=True, capture_output=True,
                           env={name: text for name, text in os.environ.items() if not name.startswith("PYTHON")})
        self.assertEqual(tree(outer), before)  # not even compiled code
        self.assertEqual(self.apart("tick", id, 2)["state"], "created")  # control: the tool outside every target

    def test_d02_notes_go_only_where_no_active_enrolled_target_is(self):
        self.commit(self.repo, {"README.md": BROKEN, ".cleaners.toml": self.rules("shadow")})
        other = self.target("other", "team/other")
        self.commit(other, {"notes/keep.md": "x"})
        id, _ = self.enroll(), self.enroll(other)
        runs, ledger = self.tool / "runs", self.tool / "runs/ledger.jsonl"
        outside = self.folder / "outside"
        outside.mkdir()
        inside = []

        def enrolled():
            inside.append(self.enroll(self.target("tool/runs", "team/runs")))

        def linked(target, make=os.symlink):
            runs.mkdir()
            make(target, ledger)

        cases = (("missing", lambda: None, True),
                 ("ordinary", runs.mkdir, True),
                 ("a link to a folder outside every target", lambda: runs.symlink_to(outside), True),
                 ("a link into a target", lambda: runs.symlink_to(other / "notes"), False),
                 ("a link to a target", lambda: runs.symlink_to(other), False),
                 ("itself a target", enrolled, False),
                 ("a dangling link", lambda: runs.symlink_to(other / "absent"), False),
                 ("the ledger is a link into a target", lambda: linked(other / "README.md"), False),
                 ("the ledger is a link to a file outside", lambda: linked(self.folder / "elsewhere"), False),
                 ("the ledger is a second name of a target's file", lambda: linked(other / "README.md", os.link), False))
        real, ran = cleaner.run_one, []
        self.patch(mock.patch.object(cleaner, "run_one", lambda *args, **more: ran.append(1) or real(*args, **more)))
        for day, (name, make, runs_it) in zip(range(1, 30, 2), cases):
            with self.subTest(name):
                make()
                before, rows = (tree(self.tool), tree(other)), len(self.attempts(id))
                ran.clear()
                got = self.tick(id, day)
                self.assertEqual(got["state"], "local_only" if runs_it else "blocked")
                self.assertEqual(self.ended(id, day), (got["state"], False, "not_sent", None))
                self.assertEqual((len(ran), len(self.attempts(id)) - rows), (runs_it, runs_it))
                self.assertEqual((tree(self.tool) == before[0], tree(other)), (not runs_it or runs.is_symlink(), before[1]))
                if runs_it:
                    self.assertEqual((len(list(runs.glob("*.txt"))), len(self.ledger())), (1, 1))
                else:
                    self.assertIn("the notes of this tool could land in an enrolled target", got["reason"])
            for one in inside:
                routine.retire(self.state, one, at(day, "20:00"))
                self.assertEqual(self.tick(id, day + 1)["state"], "local_only")  # control: a retired target holds nothing back
                inside.clear()
            if runs.is_symlink():
                runs.unlink()
            elif runs.exists():
                shutil.rmtree(runs)
        # A manual run follows the link, as before.
        runs.symlink_to(other / "notes")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 0)
        self.assertTrue((other / "notes/ledger.jsonl").exists())

    # What was there before never decides where a scheduled write lands

    def kinds(self, file, other):
        """(name, how to occupy a path) for each kind of entry, the first ones leading into a target."""
        def fifo(path):
            os.mkfifo(path)
            self.addCleanup(os.close, os.open(path, os.O_RDWR))  # so that a writer would not wait
        return (("a symbolic link into a target", lambda path: path.symlink_to(file)),
                ("a hard link of a target's file", lambda path: os.link(file, path)),
                ("a dangling link into a target", lambda path: path.symlink_to(other / "absent")),
                ("a folder", lambda path: path.mkdir()),
                ("a pipe", fifo))

    def test_d02_an_occupied_note_name_is_refused_and_never_opened_to_write(self):
        self.commit(self.repo, {"README.md": BROKEN})
        other = self.target("other", "team/other")
        id, _ = self.enroll(), self.enroll(other)
        runs = self.tool / "runs"
        when = datetime.fromisoformat("2026-12-01T18:00:30.123456+00:00")
        note = runs / f"{when.astimezone():%Y%m%dT%H%M%S%f}-team-one-docs-refs.txt"
        runs.mkdir()
        (runs / "ledger.jsonl").write_text('{"outcome": "earlier"}\n', encoding="utf-8")
        clock = self.enterContext(mock.patch.object(cleaner, "datetime", wraps=datetime))
        clock.now.return_value = when
        for day, (kind, occupy) in enumerate((*self.kinds(other / "README.md", other),
                                              ("an ordinary file", lambda path: path.write_text("mine", encoding="utf-8"))), 1):
            with self.subTest(kind):
                occupy(note)
                before, entry, listed = tree(other), note.lstat(), sorted(runs.iterdir())
                handles = len(os.listdir("/proc/self/fd"))
                with opens() as seen:
                    got = self.tick(id, day)
                self.assertEqual((got["state"], got["reason"]), ("blocked", "simulated: the name of the next note is taken"))
                self.assertEqual(self.ended(id, day), ("blocked", False, "not_sent", None))
                tried = [flags for path, flags in seen if os.path.basename(path) == note.name]
                self.assertTrue(tried)
                self.assertTrue(all(flags & os.O_EXCL for flags in tried), "opened a name that was taken")
                self.assertEqual((tree(other), self.hub.count()), (before, 0))
                self.assertEqual([line["outcome"] for line in self.ledger()], ["earlier"])
                self.assertEqual((sorted(runs.iterdir()), len(os.listdir("/proc/self/fd"))), (listed, handles))
                self.assertEqual((note.lstat().st_ino, note.lstat().st_mtime_ns), (entry.st_ino, entry.st_mtime_ns))
            note.rmdir() if note.is_dir() else note.unlink()
        self.assertEqual(self.history(id, day), [({}, {"blocked": day})])
        # Control: the name is free
        self.assertEqual((self.tick(id, day + 1)["state"], self.hub.count("POST")), ("created", 1))
        self.assertEqual(note.read_text(encoding="utf-8"), FINDING + "\n")
        self.assertEqual([line["outcome"] for line in self.ledger()], ["earlier", "reported"])
        # A manual run writes through a link of that name, as before.
        self.commit(self.repo, {".cleaners.toml": self.rules("shadow")})
        note.unlink()
        note.symlink_to(self.folder / "elsewhere")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), 0)
        self.assertEqual((self.folder / "elsewhere").read_text(encoding="utf-8"), FINDING + "\n")

    def test_d02_a_ledger_that_is_no_ordinary_file_runs_nothing(self):
        self.commit(self.repo, {"README.md": BROKEN})
        other = self.target("other", "team/other")
        id, _ = self.enroll(), self.enroll(other)
        runs = self.tool / "runs"
        runs.mkdir()
        for day, (kind, occupy) in enumerate(self.kinds(other / "README.md", other), 1):
            with self.subTest(kind):
                before = tree(other)
                occupy(runs / "ledger.jsonl")
                with opens() as seen:
                    self.assertEqual(self.tick(id, day)["state"], "blocked")
                self.assertEqual(self.ended(id, day), ("blocked", False, "not_sent", None))
                self.assertEqual([path for path, _ in seen if path.endswith("ledger.jsonl")], [])
                self.assertEqual((tree(other), self.hub.count(), len(list(runs.iterdir()))), (before, 0, 1))
            (runs / "ledger.jsonl").rmdir() if (runs / "ledger.jsonl").is_dir() else (runs / "ledger.jsonl").unlink()
        for number in (1, 2):  # control: a new ledger, then a line added to it
            self.assertIn(self.tick(id, day + number)["state"], ("created", "reused"))
            self.assertEqual(len(self.ledger()), number)

    def test_d02_what_is_swapped_during_the_run_gets_nothing(self):
        self.commit(self.repo, {"README.md": BROKEN})
        other = self.target("other", "team/other")
        self.commit(other, {"notes/keep.md": "x"})
        id, _ = self.enroll(), self.enroll(other)
        runs, kept, real = self.tool / "runs", self.tool / "kept", cleaner.detect
        ledger = runs / "ledger.jsonl"

        def folder():
            runs.rename(kept)
            runs.symlink_to(other / "notes")

        def swapped(occupy):
            def swap():
                ledger.unlink()
                occupy(ledger)
            return swap

        def waited(*_):
            waits.append(1)
            raise OSError("it waits for a reader")

        waits = []
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, waited))
        kinds = (*self.kinds(other / "README.md", other), ("a pipe nobody reads", os.mkfifo))
        for day, (kind, swap, lines) in enumerate((("nothing", lambda: None, 2), ("the folder", folder, 2),
                                                   *((kind, swapped(occupy), 0) for kind, occupy in kinds)), 1):
            with self.subTest(kind):
                runs.mkdir()
                ledger.write_text('{"outcome": "earlier"}\n', encoding="utf-8")
                self.hub.change(issues={}, requests=[])
                left, before = [swap], tree(other)

                def detect(*args):
                    if left:
                        left.pop()()
                    return real(*args)

                signal.alarm(20)
                with mock.patch.object(cleaner, "detect", detect):
                    self.assertEqual(self.tick(id, day)["state"], "created")  # it was sent once and confirmed
                signal.alarm(0)
                self.assertEqual(waits, [])
                self.assertEqual((tree(other), self.hub.count("POST")), (before, 1))
                own = kept if kept.exists() else runs
                self.assertEqual([file.read_text(encoding="utf-8") for file in own.glob("*.txt")], [FINDING + "\n"])
                if lines:
                    self.assertEqual(len((own / "ledger.jsonl").read_text(encoding="utf-8").splitlines()), lines)
            runs.unlink() if runs.is_symlink() else shutil.rmtree(runs)
            shutil.rmtree(kept, ignore_errors=True)

    def test_d02_a_leftover_of_a_private_file_is_never_written_through(self):
        other = self.target("other", "team/other")
        self.enroll(other)
        for number, kind in enumerate(("attempts", "report")):
            for more, (what, occupy) in enumerate((*self.kinds(other / "README.md", other)[:3],
                                                   ("an ordinary file", lambda path: path.write_text("{", encoding="utf-8")))):
                with self.subTest(kind, leftover=what):
                    slug = f"team/left{number}{more}"
                    id, before = self.enroll(self.target(f"left{number}{more}", slug, BROKEN)), tree(other)
                    file = self.state / f"{id}.{kind}"
                    occupy(self.state / f"{file.name}.new")
                    self.assertEqual((self.tick(id, 1)["state"], len(self.hub.read()["issues"].get(slug, []))), ("created", 1))
                    self.assertEqual(tree(other), before)
                    self.assertEqual((file.stat().st_nlink, list(self.state.glob(f"{id}*.new"))), (1, []))
                    self.assertIn(slot(1), self.attempts(id))
        # It comes back right after it was removed
        id, before, real = self.enroll(self.target("again", "team/again", BROKEN)), tree(other), os.unlink

        def unlink(path, **more):
            with contextlib.suppress(FileNotFoundError):
                real(path, **more)
            if path == f"{id}.report.new":
                os.link(other / "README.md", self.state / path)

        with mock.patch.object(os, "unlink", unlink):
            self.assertEqual(self.tick(id, 1)["state"], "blocked")
        self.assertEqual((tree(other), self.ended(id)), (before, ("blocked", False, "not_sent", None)))
        self.assertNotIn("team/again", self.hub.read()["issues"])

    # One tick at a time in a process

    def process(self):
        return tempfile.tempdir, sys.stdout, os.readlink("/proc/self/fd/2")

    def test_d02_a_second_tick_in_the_process_is_refused_and_changes_nothing(self):
        self.commit(self.repo, {"README.md": BROKEN})
        first = self.enroll()
        second = self.enroll(self.target("second", "team/second", BROKEN, level="shadow"))
        seen, day = [], 0

        def attempt():
            before = self.process()
            try:
                seen.append(self.tick(second, day)["state"])
            except routine.Refused as error:
                seen.append(str(error))
            seen.append(self.process() == before)

        def apart():
            thread = threading.Thread(target=attempt)
            thread.start()
            thread.join(30)

        def hook(call):
            def once(*_):
                self.hub.on_get = None
                call()
            return once

        for where, call in (("inside the first", attempt), ("another thread", apart)):
            for moment in ("the clock", "a request"):
                with self.subTest(where, moment=moment):
                    day += 1
                    seen.clear()
                    self.hub.change(issues={}, requests=[])
                    outside, clock = self.process(), at(day)

                    def once():
                        if not seen:
                            call()
                        return clock()

                    self.hub.on_get = hook(call) if moment == "a request" else None
                    got = routine.tick(self.state, first, once if moment == "the clock" else clock, ("lab", self.hub))
                    self.assertEqual(seen, ["this process is already in a tick", True])
                    self.assertEqual((got["state"], self.hub.count("GET"), self.hub.count("POST")), ("created", 3, 1))
                    self.assertEqual(self.process(), outside)
                    self.assertEqual(self.slots(second, day, "18:00")[slot(day)]["state"], "due")  # it used no slot
                    self.assertEqual(self.tick(second, day)["state"], "local_only")  # control: alone, in the same minute
                    self.assertEqual(self.process(), outside)

    def test_d02_overlapping_ticks_put_the_process_back(self):
        first = self.enroll()
        second = self.enroll(self.target("second", "team/second", level="shadow"))
        inside, over, ended, real = threading.Event(), threading.Event(), [], routine._attempt

        def ordered(folder, id, *args):
            """The first goes on once the second is inside or refused, and the second once the first is over."""
            if id == first:
                inside.set()
                self.assertTrue(entered.wait(30))
            else:
                entered.set()
                self.assertTrue(over.wait(30))
            return real(folder, id, *args)

        def run():
            ended.append(self.tick(first, 1)["state"])
            over.set()

        entered, before = threading.Event(), self.process()
        errors, temp, out = os.dup(2), tempfile.tempdir, sys.stdout
        thread = threading.Thread(target=run)
        try:
            with mock.patch.object(routine, "_attempt", ordered):
                thread.start()
                self.assertTrue(inside.wait(30))
                with contextlib.suppress(routine.Refused):
                    self.tick(second, 1)
                entered.set()
                thread.join(30)
            after = self.process()
        finally:
            tempfile.tempdir, sys.stdout = temp, out
            os.dup2(errors, 2)
            os.close(errors)
        self.assertEqual((ended, after), (["noop"], before))

    def test_d02_a_child_forked_during_a_tick_can_tick(self):
        self.commit(self.repo, {"README.md": BROKEN})
        first = self.enroll()
        second = self.enroll(self.target("second", "team/second", BROKEN, level="shadow"))
        codes = []

        def fork():
            self.hub.on_get = None
            if child := os.fork():
                codes.append(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))
                return
            code = 1
            try:
                code = 0 if self.tick(second, 1)["state"] == "local_only" else 2
            finally:
                os._exit(code)

        self.hub.on_get = fork
        self.assertEqual(self.tick(first, 1)["state"], "created")
        self.assertEqual((codes, self.ended(second)[0]), ([0], "local_only"))

    # What was simulated says so

    def test_d02_every_answer_of_a_tick_with_a_destination_says_it_was_simulated(self):
        self.commit(self.repo, {"README.md": BROKEN})
        late = at(5), at(5, "18:01")
        for where in ("lab", None):
            id = self.enroll(self.target(f"for {where}", "team/one", BROKEN))
            repo = self.folder / f"for {where}"
            self.hub.change(issues={}, tips={"team/one": self.git(repo, "rev-parse", "HEAD")})
            answers = [self.tick(id, 1, where=where)]
            routine.pause(self.state, id)
            answers.append(self.tick(id, 2, where=where))  # refused by the routine, before the callback
            routine.resume(self.state, id)
            rows = self.state / f"{id}.attempts"
            kept = rows.read_text(encoding="utf-8")
            rows.write_text("[]", encoding="utf-8")
            answers.append(self.tick(id, 3, where=where))  # refused by the callback
            rows.write_text(kept, encoding="utf-8")
            self.commit(repo, {"README.md": CLEAN})
            answers.append(self.tick(id, 4, where=where))
            clock = iter(late)
            answers.append(routine.tick(self.state, id, lambda: next(clock)(), (where, self.hub) if where else None))
            with failing(("routine.db", "before", 2)), self.assertRaises(OSError):
                self.tick(id, 6, where=where)
            answers.append(self.tick(id, 7, where=where))  # refused because of the held one
            stored = self.slots(id, 7)
            with self.subTest(where):
                self.assertEqual([answer["state"] for answer in answers],
                                 ["created" if where else "blocked", "blocked", "blocked", "noop", "missed", "blocked"])
                for answer in answers:
                    self.assertEqual(answer.get("simulated", False), where is not None)
                    self.assertEqual(answer["reason"].startswith("simulated: "), where is not None, answer)
                    self.assertGreater(len(answer["reason"].removeprefix("simulated: ")), 5)
                    self.assertEqual(stored[answer["slot"]]["reason"], answer["reason"])
                if not where:
                    self.assertNotIn("simulated: ", json.dumps([answers, stored]))

    def test_d02_the_machine_s_temporary_folder_inside_another_target_is_never_used(self):
        other = self.target("other", "team/other")
        self.enroll(other)
        before = tree(self.repo), tree(other)
        temp = str(other)
        for number, more in enumerate(({"TMPDIR": temp}, {"cached": temp}, {"TMPDIR": temp, "cached": temp},
                                       {"TMPDIR": str(self.folder)}), 1):
            with self.subTest(more):
                id = self.enroll()
                self.kill(self.start("tick", id, number, point="detect", **more))
                self.assertEqual((tree(self.repo), tree(other)), before)
                self.assertEqual(len(list(self.state.glob("tmp*"))), number)  # what a killed run leaves
                routine.resolve(self.state, id, slot(number), "failed", "it was killed")
        self.assertEqual(self.apart("tick", id, 5, TMPDIR=temp)["state"], "noop")
        self.assertEqual((tree(self.repo), tree(other)), before)
        self.assertEqual(len(list(self.state.glob("tmp*"))), number)

    def test_d02_the_temporary_folder_and_the_error_output_are_put_back(self):
        id = self.enroll()
        errors = os.dup(2)
        self.addCleanup(lambda: (os.dup2(errors, 2), os.close(errors)))
        with open(self.folder / "errors", "wb") as file:
            os.dup2(file.fileno(), 2)
        for fails in (False, True):
            with mock.patch.object(tempfile, "tempdir", "/before"), \
                    mock.patch.object(delivery, "settle", side_effect=KeyboardInterrupt) if fails else contextlib.nullcontext():
                with self.assertRaises(KeyboardInterrupt) if fails else contextlib.nullcontext():
                    self.tick(id, 1 + fails)
                self.assertEqual((tempfile.tempdir, os.readlink("/proc/self/fd/2")), ("/before", str(self.folder / "errors")))

    def test_d02_excluded_content_and_tokens_reach_nothing(self):
        secret = "content-nobody-reads"
        self.commit(self.repo, {"README.md": "dump", "keys/.env": secret, "sub/private.md": f"bad {secret}",
                                ".cleaners.toml": self.rules(name="look", never=[".env*", "private.md"])})
        id = self.enroll(name="look")
        code, out, err = self.command("tick", self.state, id, name="lab")
        self.assertEqual((code, out, err), (0, f"{slot(1)} created: simulated: the destination confirms the report\n", ""))
        issue, = self.hub.read()["issues"]["team/one"]
        self.assertIn("README.md 'dump'", issue["body"])  # the detector told all that it had
        self.assertIn("env {'PATH'", issue["body"])
        written = [path.read_bytes() for folder in (self.state, self.tool / "runs") for path in folder.iterdir()]
        self.assertGreater(len(written), 5)
        for text in (json.dumps(issue), out, *(data.decode("utf-8", "replace") for data in written)):
            self.assertNotIn(secret, text)
            self.assertNotIn(TOKEN, text)
        self.assertIn(secret, (self.repo / "keys/.env").read_text(encoding="utf-8"))

    def test_d02_the_output_has_only_the_slot_the_state_and_a_fixed_reason(self):
        self.commit(self.repo, {"README.md": "bad", ".cleaners.toml": self.rules(name="look")})
        id = self.enroll(name="look")
        failed = "failed: simulated: the check or the delivery failed and nothing was sent"
        held = "uncertain: simulated: the report may exist; the slot is held until that is known"
        for day, readme, reply, code, says in ((1, "bad", None, 0, "created: simulated: the destination confirms the report"),
                                               (2, "crash", None, 1, failed),
                                               (3, "bad\ndump", {"node_id": "I_other"}, 1, held)):
            with self.subTest(says):
                self.commit(self.repo, {"README.md": readme})
                self.hub.change(reply=reply)
                self.assertEqual(self.command("tick", self.state, id, day=day, name="lab"), (code, f"{slot(day)} {says}\n", ""))
        routine.resolve(self.state, id, slot(3), "failed", "looked at the destination")
        # Git itself speaks of a damaged object on the error output its parent gave it.
        self.commit(self.repo, {"README.md": "bad again"})
        blob = self.git(self.repo, "rev-parse", "HEAD:README.md")
        damaged = self.repo / ".git/objects" / blob[:2] / blob[2:]
        damaged.chmod(0o600)
        damaged.write_bytes(b"damaged")
        self.assertEqual(self.command("tick", self.state, id, day=4, name="lab"), (1, f"{slot(4)} {failed}\n", ""))

    def test_d02_the_resolve_command_only_acknowledges(self):
        for number, level in enumerate(("shadow", "report")):
            repo = self.target(level, f"team/{level}", BROKEN, level=level)
            id = self.enroll(repo)
            self.kill(self.start("tick", id, 1, point="start"))
            for disposition in ("created", "reused", "noop", "local_only", "uncertain", "sent"):
                code, out, err = self.command("resolve", self.state, id, slot(1), disposition, "I saw it")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("only acknowledges", err)
                self.assertEqual(self.ended(id), ("interrupted", True, None, None))
            self.assertEqual(self.command("resolve", self.state, id, slot(1), ("failed", "blocked")[number], "no report there"),
                             (0, "", ""))
            self.assertEqual(self.ended(id), ("interrupted", False, None, ("failed", "blocked")[number]))

    def test_d02_a_read_only_state_folder_still_answers(self):
        id = self.enroll()
        self.tick(id, 1)
        expected = routine.status(self.state, at(1, "18:05")), self.value(id)
        self.state.chmod(0o500)
        self.addCleanup(self.state.chmod, 0o700)
        before = tree(self.state)
        self.assertEqual((routine.status(self.state, at(1, "18:05")), self.value(id)), expected)
        self.assertEqual(tree(self.state), before)

    def test_d02_an_unreadable_attempts_file_runs_nothing(self):
        id = self.enroll()
        self.commit(self.repo, {"README.md": BROKEN})
        file = self.state / f"{id}.attempts"
        for day, text in enumerate(("", "[]", '{"x": 1}', '{"x": {"repo": "github.com/team/one"}}', "[" * 200000), 1):
            with self.subTest(text[:9]):
                file.write_text(text, encoding="utf-8")
                got = self.tick(id, day)
                self.assertEqual((got["state"], got["reason"]), ("blocked", "simulated: the record of the attempts is unreadable"))
                self.assertEqual((self.ended(id, day)[:3], self.hub.count(), self.ledger()), (("blocked", False, "not_sent"), 0, []))
                self.refused("unreadable", self.value, id, day)
                self.assertEqual(file.read_text(encoding="utf-8"), text)
        file.unlink()
        self.assertEqual(self.tick(id, day + 1)["state"], "created")


class D03(Base):
    def setUp(self):
        super().setUp()
        self.commit(self.repo, {"README.md": BROKEN})
        self.id = self.enroll()

    def posts(self):
        return self.hub.count("POST")

    # The table of crash points

    def test_d03_each_crash_point_with_a_real_kill_and_another_id_at_that_moment(self):
        for number, (point, saved, rows, issues, confirmed, spent) in enumerate((
                ("start", False, 0, 0, False, 0), ("first GET", False, 1, 0, False, 0), ("POST", True, 1, 0, False, 1),
                ("stored", True, 1, 1, True, 1), ("confirm", True, 1, 1, True, 1), ("settled", True, 1, 1, None, 0))):
            with self.subTest(point):
                slug = f"team/crash{number}"
                repo = self.target(f"crash{number}", slug, BROKEN)
                other = self.target(f"free{number}", f"team/free{number}")
                id, free = self.enroll(repo), self.enroll(other)
                process = self.start("tick", id, 1, point=point)
                self.assertEqual(self.apart("tick", free, 1)["state"], "noop")
                self.kill(process)
                self.assertEqual(len(self.hub.read()["issues"].get(slug, [])), issues)
                self.assertEqual(((self.state / f"{id}.report").exists(), len(self.attempts(id))), (saved, rows))
                if confirmed is None:
                    self.assertEqual(self.ended(id), ("created", False, "attempted", None))
                    self.assertIn("refused", self.apart("reconcile", id, 1, "18:05"))
                    continue
                self.assertEqual(self.ended(id), ("interrupted", True, None, None))
                repo_name = f"github.com/{slug}"
                self.assertEqual(self.history(id, repo=repo_name), [({}, {"uncertain": 1})] if rows else [])
                self.assertEqual(self.value(id, repo=repo_name)["without_attempt"], {} if rows else {"interrupted": 1})
                before = self.hub.count()
                self.assertEqual(self.apart("tick", id, 2)["state"], "blocked")  # a later slot of the same id
                self.assertEqual(self.hub.count(), before)
                for again in range(2):
                    before, writes = self.hub.count("GET"), self.posts()
                    got = self.apart("reconcile", id, 2, "18:05")
                    self.assertEqual((self.hub.count("GET") - before, self.posts()), (0 if confirmed and again else spent, writes))
                    if not saved:
                        self.assertEqual(got, {"refused": NO_REPORT})
                    elif not confirmed:
                        self.assertEqual(got["state"], "uncertain")
                    elif not again:
                        self.assertEqual((got["state"], got["url"]), ("created", f"https://github.com/{slug}/issues/1"))
                    else:
                        self.assertIn("refused", got)
                    self.assertEqual(self.slots(id, 2)[slot(1)]["hold"], not confirmed)
                if confirmed:
                    self.assertEqual(self.history(id, 2, repo=repo_name), [({}, {"confirmed": 1})])
                    continue
                self.assertEqual(self.command("resolve", self.state, id, slot(1), "failed", "no report there")[0], 0)
                self.assertEqual(self.history(id, 2, repo=repo_name), [({}, {"failed": 1})] if rows else [])
                self.assertEqual(self.apart("tick", id, 3)["state"], "created")

    def test_d03_a_stop_ends_the_command_and_a_new_process_goes_on(self):
        def run(*argv, **more):
            code, out, err = self.command(*argv, name="lab", **more)
            self.assertEqual(err, "")
            return code, out

        temp = self.folder / "temp"
        temp.mkdir()
        for number, (point, how) in enumerate((point, how) for point in STOPS for how in (signal.SIGINT, signal.SIGTERM)):
            with self.subTest(point, signal=how.name):
                slug = f"team/stop{number}"
                id = self.enroll(self.target(f"stop{number}", slug, BROKEN))
                other = self.target(f"free{number}", f"team/free{number}", level="shadow")
                free = self.enroll(other)
                self.hub.change(requests=[])
                process = self.start("main", id, 1, point=point, argv=["tick", str(self.state), id])
                process.send_signal(how)
                out, _ = process.communicate(timeout=60)
                self.assertEqual((process.returncode, out), (-how, ""))
                posts = {"lock taken": 0, "redirecting": 0, "restoring": 1, "releasing": 1}[point]
                self.assertEqual(self.posts(), posts)
                row = self.slots(id, 1, "18:00")[slot(1)]
                self.assertEqual((row["state"], row["hold"]), {"lock taken": ("due", False), "releasing": ("created", False)}
                                 .get(point, ("interrupted", True)))
                # New processes: a manual run, another id, then the stopped one
                left = sorted(self.state.glob("tmp*"))
                manual = subprocess.run([sys.executable, str(self.tool / "cleaner.py"), "run", str(other)], capture_output=True,
                                        text=True, env=os.environ | {"TMPDIR": str(temp)})
                self.assertEqual((manual.returncode, manual.stdout, manual.stderr), (0, "docs-refs: nothing to do\n", ""))
                self.assertEqual(run("tick", self.state, free), (0, f"{slot(1)} noop: simulated: nothing to report\n"))
                self.assertEqual((sorted(self.state.glob("tmp*")), list(temp.iterdir())), (left, []))
                again = run("tick", self.state, id)
                if point == "lock taken":  # the attempt had not started, so this is its first
                    self.assertEqual(again, (0, f"{slot(1)} created: simulated: the destination confirms the report\n"))
                else:
                    self.assertEqual(again, (0, "nothing was due\n"))
                if row["hold"]:
                    self.assertEqual(run("tick", self.state, id, day=2),
                                     (1, f"{slot(2)} blocked: simulated: an earlier slot is unresolved\n"))
                    got = self.apart("reconcile", id, 2)
                    self.assertEqual(got.get("state", got.get("refused")), "created" if posts else NO_REPORT)
                self.assertEqual(self.posts(), 0 if point == "redirecting" else 1)

    # Each failed save

    def test_d03_a_failed_save_of_the_attempts_row_sends_nothing(self):
        for day, moment in enumerate(("before", "after"), 1):
            with self.subTest(moment), failing((f"{self.id}.attempts", moment, 1)):
                self.assertEqual(self.tick(self.id, day)["state"], "failed")
            self.assertEqual(self.ended(self.id, day), ("failed", False, "not_sent", None))
            self.assertEqual((slot(day) in self.attempts(self.id), self.hub.count(), self.ledger()), (moment == "after", 0, []))
            self.assertFalse(list((self.tool / "runs").glob("*")))
        self.assertEqual(self.history(self.id, 2), [({}, {"failed": 1})])
        self.assertEqual(self.value(self.id, 2)["without_attempt"], {"failed": 1})
        self.assertEqual((self.tick(self.id, 3)["state"], self.posts()), ("created", 1))

    def test_d03_a_failed_save_of_the_report_sends_nothing_and_leaves_none(self):
        for day, moment in enumerate(("before", "after"), 1):
            with self.subTest(moment), failing((f"{self.id}.report", moment, 1)):
                self.assertEqual(self.tick(self.id, day)["state"], "blocked")
            self.assertEqual(self.ended(self.id, day), ("blocked", False, "not_sent", None))
            self.assertEqual((self.posts(), (self.state / f"{self.id}.report").exists()), (0, False))
        self.assertEqual((self.tick(self.id, 3)["state"], self.posts()), ("created", 1))

    def test_d03_a_refused_report_never_becomes_created_after_a_failed_settlement(self):
        for day, moment in enumerate(("before", "after"), 1):
            with self.subTest(moment):
                with failing((f"{self.id}.report", moment, 1), ("routine.db", "before", 2)), self.assertRaises(OSError):
                    self.tick(self.id, day)
                self.assertEqual(self.ended(self.id, day), ("interrupted", True, None, None))
                self.hub.add("team/one", TITLE, BODY)  # somebody else's issue with the very same text
                before = self.hub.count()
                self.refused(NO_REPORT, self.reconcile, self.id, day)
                self.assertEqual((self.hub.count(), self.posts()), (before, 0))
                self.hub.change(issues={})
                routine.resolve(self.state, self.id, slot(day), "failed", "nothing was sent")
        with failing(("routine.db", "before", 2)), self.assertRaises(OSError):  # control: this one was sent
            self.tick(self.id, 3)
        self.assertEqual(self.ended(self.id, 3), ("interrupted", True, None, None))
        self.assertEqual((self.reconcile(self.id, 3)["state"], self.posts()), ("created", 1))

    def test_d03_a_reply_that_could_be_neither_saved_nor_removed_keeps_its_veto(self):
        self.hub.change(reply={"node_id": "I_Abc1"})  # the destination keeps I_abc1
        report = f"{self.id}.report"
        with failing((report, "before", 2), keep=[report]):
            self.assertEqual(self.tick(self.id, 1)["state"], "uncertain")
        self.assertNotIn("claimed", json.loads((self.state / report).read_text(encoding="utf-8")))
        before = self.hub.count()
        for _ in range(3):
            self.refused("could not be kept", self.reconcile, self.id)
            self.assertEqual((self.ended(self.id), self.hub.count()), (("uncertain", True, "attempted", None), before))
        # Control: a death right after the send had no reply to keep.
        self.hub.change(reply=None, issues={})
        routine.resolve(self.state, self.id, slot(1), "failed", "looked at the destination")
        self.kill(self.start("tick", self.id, 2, point="stored"))
        self.assertEqual((self.reconcile(self.id, 2)["state"], self.posts()), ("created", 2))
        self.refused("holds nothing", self.reconcile, self.id, 2)

    def test_d03_a_reply_that_was_not_saved_is_removed_and_held(self):
        with failing((f"{self.id}.report", "before", 2)):
            self.assertEqual(self.tick(self.id, 1)["state"], "uncertain")
        self.assertEqual((self.ended(self.id), self.posts()), (("uncertain", True, "attempted", None), 1))
        self.assertFalse((self.state / f"{self.id}.report").exists())
        before = self.hub.count()
        self.refused(NO_REPORT, self.reconcile, self.id)
        self.assertEqual(self.hub.count(), before)

    def test_d03_a_reply_saved_before_a_late_error_is_kept(self):
        for day, (reply, state) in enumerate((({"node_id": "I_Abc1"}, "uncertain"), (None, "created")), 1):
            with self.subTest(state):
                self.hub.change(reply=reply, issues={}, requests=[])
                with failing((f"{self.id}.report", "after", 2)):
                    self.assertEqual(self.tick(self.id, day)["state"], "uncertain")
                self.assertEqual((self.hub.count("GET"), self.posts()), (2, 1))  # no confirmation was tried
                self.assertEqual(self.ended(self.id, day)[:2], ("uncertain", True))
                self.assertEqual(self.reconcile(self.id, day)["state"], state)
                self.assertEqual(self.ended(self.id, day)[1], state == "uncertain")
                if state == "uncertain":
                    self.assertEqual(self.reconcile(self.id, day)["state"], state)
                    routine.resolve(self.state, self.id, slot(day), "failed", "looked at the destination")
                self.assertEqual(self.posts(), 1)

    def test_d03_a_stop_while_the_report_is_saved_leaves_none(self):
        with failing((f"{self.id}.report", "stopped", 1)), self.assertRaises(KeyboardInterrupt):
            self.tick(self.id, 1)
        self.assertEqual((self.ended(self.id), self.posts()), (("interrupted", True, None, None), 0))
        self.hub.add("team/one", TITLE, BODY)
        self.refused(NO_REPORT, self.reconcile, self.id)

    def test_d03_a_stop_after_a_contradictory_reply_keeps_its_veto(self):
        self.hub.change(reply={"node_id": "I_Abc1"})
        with mock.patch.object(cleaner, "issue_number", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.tick(self.id, 1)
        self.assertEqual((self.ended(self.id), self.posts()), (("interrupted", True, None, None), 1))
        self.assertEqual(self.reconcile(self.id)["state"], "uncertain")
        self.assertTrue(self.ended(self.id)[1])

    def test_d03_a_failed_settlement_raises_and_status_tells_what_was_stored(self):
        for day, (moment, ended) in enumerate((("after", ("created", False, "attempted", None)),
                                               ("before", ("interrupted", True, None, None))), 1):
            self.hub.change(issues={}, requests=[])
            with self.subTest(moment), failing(("routine.db", moment, 2)), self.assertRaises(OSError):
                self.tick(self.id, day)
            self.assertEqual((self.ended(self.id, day), self.posts()), (ended, 1))
        self.assertEqual(self.reconcile(self.id, 2)["state"], "created")

    # A check that failed publishes nothing

    def fresh(self, name, **rules):
        """The id of a new target with one finding, and its slug, with an empty destination."""
        slug = f"team/{name}"
        self.hub.change(issues={}, requests=[], reply=None)
        return self.enroll(self.target(name, slug, BROKEN, **rules)), slug

    def breaking(self, left, owner, name, when=lambda *_: True, after=False):
        """Make the first such call raise what left holds, before or after its work. A builtin breaks in that module alone."""
        real = getattr(owner, name, None) or getattr(builtins, name)

        def call(*args, **more):
            hit = left and when(*args)
            if hit and not after:
                raise left.pop()
            done = real(*args, **more)
            if hit:
                raise left.pop()
            return done
        return mock.patch.object(owner, name, call, create=True)

    def stuck(self, left, target):
        """Make the removal of a temporary folder fail: the one with the target's copy, or the first of a planted case."""
        return self.breaking(left, tempfile.TemporaryDirectory, "cleanup", after=True,
                             when=lambda folder: (pathlib.Path(folder.name) / cleaner.RULES).exists() == target)

    def test_d03_a_check_that_failed_at_any_step_publishes_and_reuses_nothing(self):
        def of_target(name, folder, paths):
            return cleaner.RULES in paths

        def uncommitted(repo):
            with open(repo / cleaner.RULES, "a", encoding="utf-8") as file:
                file.write("# not committed")

        steps = {"nothing": lambda left: contextlib.nullcontext(),
                 "a planted case is wrong": lambda left: mock.patch.object(cleaner, "run_cases", lambda _: [("a", ["x"], [])]),
                 "a planted case cannot run": lambda left: self.breaking(left, cleaner, "load_cases"),
                 "the cleanup of a planted case": lambda left: self.stuck(left, target=False),
                 "the folder for the copy": lambda left: self.breaking(
                     left, tempfile, "TemporaryDirectory", when=lambda: not list(self.state.glob("tmp*")) and cases == [1]),
                 "the committed rules": lambda left: contextlib.nullcontext(),
                 "the copy": lambda left: self.breaking(left, cleaner, "copy_commit", after=True),
                 "the detector": lambda left: self.breaking(left, cleaner, "detect", when=of_target),
                 "the cleanup after the detector": lambda left: self.stuck(left, target=True)}
        errors = (OSError(errno.EACCES, "no access"), OSError(), cleaner.Refused("it could not check"), ValueError("other"))
        real, number = cleaner.run_cases, 0
        for step, broken in steps.items():
            injected = step not in ("nothing", "a planted case is wrong", "the committed rules")
            for error in errors if injected else errors[:1]:
                for level, identical in (("report", False), ("report", True), ("shadow", False)):
                    if level == "shadow" and step in ("the committed rules", "the copy"):
                        continue  # report alone has these steps
                    with self.subTest(step, error=repr(error), level=level, identical=identical):
                        number += 1
                        id, slug = self.fresh(f"step{number}", level=level)
                        if identical:
                            self.hub.add(slug, TITLE, BODY)
                        if step == "the committed rules":
                            uncommitted(self.folder / f"step{number}")
                        lines, left, cases = len(self.ledger()), [error], []

                        def run_cases(name):
                            yield from real(name)
                            cases.append(1)

                        with mock.patch.object(cleaner, "run_cases", run_cases), broken(left):
                            got = self.tick(id, 1)
                        added, repo = self.ledger()[lines:], f"github.com/{slug}"
                        if step == "nothing":  # control: the check succeeds
                            state = "local_only" if level == "shadow" else "reused" if identical else "created"
                            self.assertEqual((got["state"], self.posts()), (state, int(state == "created")))
                            self.assertEqual([line["outcome"] for line in added], ["reported"])
                            self.assertEqual(self.history(id, repo=repo), [({state: 1}, {})])
                            continue
                        self.assertEqual(left, [] if injected else [error])
                        self.assertEqual((got["state"], self.hub.count()), ("failed", 0))
                        self.assertEqual(self.ended(id), ("failed", False, "not_sent", None))
                        self.assertFalse((self.state / f"{id}.report").exists())
                        # An error that no check is known to raise ends the attempt before it is counted.
                        counted = not isinstance(error, ValueError)
                        self.assertEqual([line["outcome"] for line in added], ["failed"] * counted)
                        self.assertEqual(self.history(id, repo=repo), [({}, {"failed": 1})] * counted)
                        self.assertEqual(self.value(id, repo=repo)["without_attempt"], {} if counted else {"failed": 1})
                        self.refused("holds nothing", self.reconcile, id)

    def test_d03_a_failed_check_whose_note_name_is_taken_still_ends_blocked(self):
        when = datetime.fromisoformat("2026-12-01T18:00:30.123456+00:00")
        note = self.tool / f"runs/{when.astimezone():%Y%m%dT%H%M%S%f}-team-one-docs-refs.txt"
        note.parent.mkdir()
        note.write_text("mine", encoding="utf-8")
        with mock.patch.object(cleaner, "datetime", wraps=datetime) as clock, self.stuck([OSError("x")], target=True):
            clock.now.return_value = when
            self.assertEqual(self.tick(self.id, 1)["state"], "blocked")
        self.assertEqual((self.ended(self.id), self.hub.count()), (("blocked", False, "not_sent", None), 0))
        self.assertEqual(note.read_text(encoding="utf-8"), "mine")

    def test_d03_a_manual_run_whose_check_failed_does_what_it_did_before(self):
        # The texts, codes and requests are those of cleaner.py at a3c26dd.
        for error, code, outcome, posts in ((OSError("no access"), 1, "failed", 1), (OSError(), 0, "reported", 1)):
            self.hub.change(issues={}, requests=[])
            out = io.StringIO()
            with mock.patch.object(cleaner, "github", self.hub), self.stuck([error], target=True), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(cleaner.main(["cleaner.py", "run", str(self.repo)]), code)
            self.assertIn("docs-refs: opened https://github.com/team/one/issues/1\n", out.getvalue())
            self.assertEqual((self.ledger()[-1]["outcome"], self.posts()), (outcome, posts))

    # Nothing else that fails loses a reply

    def test_d03_no_error_after_the_reply_loses_it(self):
        def private(_, name, *__):
            return self.posts() and name == f"{id}.report"

        def sent(*_):
            return self.posts()

        def notes(handle):
            return self.posts() and os.readlink(f"/proc/self/fd/{handle}") == str(self.tool / "runs")

        def saved_errors(handle, *_):
            return self.posts() and handle == copies[-1]

        def dup(handle):
            copies.append(real_dup(handle))
            return copies[-1]

        save, back = (routine, "_save", private), (routine, "_saved", private)
        remove = (os, "unlink", lambda name: self.posts() and name == f"{id}.report")
        restore = (os, "dup2", saved_errors, True)
        # What breaks, how the slot of an agreeing reply ends, and what a new process then makes of it.
        steps = {"what the reply names is taken": ([(delivery, "isinstance", sent)], "uncertain", "uncertain"),
                 "the number is read": ([(cleaner, "issue_number", sent)], "created", None),
                 "the label is checked": ([(cleaner, "check_issue_label", sent)], "created", None),
                 "a line is printed": ([(cleaner, "print", sent)], "created", None),
                 "the ledger line is checked": ([(cleaner.validate, "check_ledger", sent)], "created", None),
                 "the ledger is opened": ([(cleaner, "own_ledger", sent)], "created", None),
                 "the reply is saved": ([save], "uncertain", NO_REPORT),
                 "and read back": ([save, back], "uncertain", NO_REPORT),
                 "and removed": ([save, remove], "uncertain", "could not be kept"),
                 "and removed, then the errors put back": ([save, remove, restore], "uncertain", "could not be kept"),
                 "the notes are closed": ([(os, "close", notes, True)], "created", None),
                 "the errors are put back": ([restore], "created", None),
                 "their copy is closed": ([(os, "close", saved_errors, True)], "created", None)}
        nothing_else = dict.fromkeys(("id", "number", "url", "repository_url", "html_url"))
        replies = {"contradictory": {"node_id": "I_Abc1"}, "partial, contradictory": {"node_id": "I_Abc1"} | nothing_else,
                   "agreeing": None, "partial, agreeing": nothing_else}
        real_dup, copies, number = os.dup, [], 0
        self.patch(mock.patch.object(tempfile, "tempdir", tempfile.tempdir))  # a stop below may leave another
        for step, (breaks, state, after) in steps.items():
            for kind in (OSError, MemoryError, KeyboardInterrupt):
                if kind is KeyboardInterrupt and save in breaks:
                    continue  # a stop before the reply is saved is an accepted limit
                for reply, fields in replies.items():
                    if kind is not OSError and reply.startswith("partial"):
                        continue
                    with self.subTest(step, error=kind.__name__, reply=reply), contextlib.ExitStack() as patches:
                        number += 1
                        id, slug = self.fresh(f"reply{number}")
                        self.hub.change(reply=fields)
                        patches.enter_context(mock.patch.object(os, "dup", dup))
                        lefts = []
                        for owner, name, when, *late in breaks:
                            lefts.append([kind("injected")])
                            patches.enter_context(self.breaking(lefts[-1], owner, name, when, *late))
                        try:
                            got = self.tick(id, 1)["state"]
                        except (Exception, KeyboardInterrupt) as error:
                            got = type(error).__name__
                        patches.pop_all().close()
                        self.assertEqual(self.posts(), 1)
                        if not reply.startswith("partial"):  # that one ends the run before some steps
                            self.assertEqual(lefts, [[]] * len(breaks))
                        good = reply.endswith("agreeing")
                        stopped = kind is KeyboardInterrupt
                        self.assertEqual(got, "KeyboardInterrupt" if stopped else state if good else "uncertain")
                        self.assertEqual(self.ended(id)[:2], ("interrupted", True) if stopped else (got, got != "created"))
                        if got != "created":
                            again = self.apart("reconcile", id, 1, "18:05")
                            confirmed = good and after is None
                            self.assertIn(after or ("created" if good else "uncertain"),
                                          again.get("state", again.get("refused")))
                            self.assertEqual(self.ended(id)[1], not confirmed)
                        credit = ({}, {"confirmed": 1}) if stopped else ({"created": 1}, {})
                        self.assertEqual(self.history(id, repo=f"github.com/{slug}"),
                                         [credit if good and after is None else ({}, {"uncertain": 1})])
                        self.assertEqual(self.posts(), 1)
        # Control: the reply was really lost, and one exact issue is there
        self.hub.change(reply=None, issues={}, requests=[])
        self.kill(self.start("tick", self.id, 1, point="stored"))
        self.assertEqual(self.apart("reconcile", self.id, 1, "18:05")["state"], "created")
        self.assertIn("holds nothing", self.apart("reconcile", self.id, 1, "18:05")["refused"])
        self.assertEqual((self.history(self.id), self.posts()), ([({}, {"confirmed": 1})], 1))

    def after_the_reply(self, id, fail_at=None):
        """Tick once. Returns how it ended and every call that routine, delivery and cleaner made from the reply to its save.

        The call with the number fail_at raises instead of running. The interpreter tells the calls, so none has to be listed.
        """
        calls, watching, ours = [], [], {module.__file__ for module in (routine, delivery, cleaner)}
        profiled = types.FunctionType, types.MethodType, types.BuiltinFunctionType, types.MethodDescriptorType
        monitoring = getattr(sys, "monitoring", None)  # new in Python 3.12; on 3.11 the calls of a type stay untried

        def github(method, *rest):
            answer = self.hub(method, *rest)
            if method == "POST":
                watching.append(True)
            return answer

        def reach(code, name):
            if watching and code.co_filename in ours:
                calls.append((code.co_name, name))
                if len(calls) - 1 == fail_at:
                    raise OSError("injected")

        def profile(frame, event, function):
            if event == "return" and frame.f_code is routine._save.__code__:
                watching.clear()
            if event == "c_call":
                reach(frame.f_code, function.__name__)
            elif event == "call" and frame.f_back:
                reach(frame.f_back.f_code, frame.f_code.co_name)

        def unprofiled(code, _, function, __):
            """The profiler says nothing of a call of a type, such as type(x), str(x) or an exception."""
            if not isinstance(function, profiled):
                reach(code, getattr(function, "__name__", type(function).__name__))

        if monitoring:
            monitoring.use_tool_id(monitoring.PROFILER_ID, "pilot")
            monitoring.register_callback(monitoring.PROFILER_ID, monitoring.events.CALL, unprofiled)
            monitoring.set_events(monitoring.PROFILER_ID, monitoring.events.CALL)
        sys.setprofile(profile)
        try:
            ended = routine.tick(self.state, id, at(1), ("lab", github))["state"]
        except OSError:
            ended = "raised"
        finally:
            sys.setprofile(None)
            if monitoring:
                monitoring.set_events(monitoring.PROFILER_ID, 0)
                monitoring.free_tool_id(monitoring.PROFILER_ID)
        return ended, calls

    def test_d03_an_error_at_any_call_between_the_reply_and_its_save_never_confirms_a_contradicted_report(self):
        self.assertEqual(self.tick(self.id, 1)["state"], "created")  # makes the ledger, so all runs below make the same calls
        only_the_node = dict.fromkeys(("id", "number", "url", "repository_url", "html_url"))
        for kind, fields in (("contradictory", {"node_id": "I_Abc1"}), ("partial", {"node_id": "I_Abc1"} | only_the_node),
                             ("agreeing", None), ("partial, agreeing", only_the_node)):
            good, name = kind.endswith("agreeing"), kind.replace(", ", "-")
            id, _ = self.fresh(f"{name}-whole")
            self.hub.change(reply=fields)
            ended, calls = self.after_the_reply(id)
            self.assertEqual(ended, "created" if good else "uncertain")  # control: no call failed
            self.assertIn(("transport", "isinstance"), calls)
            if hasattr(sys, "monitoring"):
                self.assertIn(("issue_number", "type"), calls)
            self.assertEqual(calls[-1], ("_save", "fsync"))
            for number, call in enumerate(calls):
                with self.subTest(kind, call=call, number=number):
                    id, slug = self.fresh(f"{name}-{number}")
                    self.hub.change(reply=fields)
                    ended, reached = self.after_the_reply(id, number)
                    self.assertEqual(reached[number], call)
                    if not good:
                        self.assertNotEqual(ended, "created")
                    self.assertEqual(self.ended(id)[1], ended != "created")
                    if ended != "created":
                        again = self.apart("reconcile", id, 1, "18:05").get("state")
                        if not good:
                            self.assertNotEqual(again, "created")
                        self.assertEqual(self.ended(id)[1], again != "created")
                        ended = again
                    credit = ({"created": 1}, {}) if ended == "created" else ({}, {"uncertain": 1})
                    self.assertEqual((self.history(id, repo=f"github.com/{slug}"), self.posts()), ([credit], 1))
        # Control: the reply was really lost, and so was the routine's own answer.
        self.hub.change(reply="lost", issues={}, requests=[])
        with failing(("routine.db", "before", 2)), self.assertRaises(OSError):
            self.tick(self.id, 2)
        self.assertEqual(self.apart("reconcile", self.id, 2, "18:05")["state"], "created")
        self.assertIn("holds nothing", self.apart("reconcile", self.id, 2, "18:05")["refused"])
        self.assertEqual((self.history(self.id, 2), self.posts()), ([({"created": 1}, {"confirmed": 1})], 1))

    def test_d03_a_reply_that_names_nothing_leaves_it_to_the_destination(self):
        for number, reply in enumerate((None, [], "words", {})):
            with self.subTest(reply=reply):
                id, _ = self.fresh(f"silent{number}")

                def github(method, *rest):
                    answer = self.hub(method, *rest)
                    return reply if method == "POST" else answer

                self.assertEqual(routine.tick(self.state, id, at(1), ("lab", github))["state"], "created")
                self.assertEqual(self.posts(), 1)

    # Doubt at the destination

    def test_d03_a_lost_reply_is_confirmed_only_by_one_exact_issue(self):
        id, day = self.id, 0
        mine = {"title": TITLE, "body": BODY}
        for name, reply, change in (
                ("none", "lost", lambda issue: []),
                ("two", "lost", lambda issue: [issue, issue | {"number": 9, "id": 9, "node_id": "I_9",
                                                               "url": issue["url"][:-1] + "9",
                                                               "html_url": issue["html_url"][:-1] + "9"}]),
                ("altered", "lost", lambda issue: [issue | {"body": "edited"}]),
                ("another", {"number": 7}, lambda issue: [issue])):
            with self.subTest(name):
                day += 1
                self.hub.change(reply=reply, issues={}, requests=[])
                real, hub = Destination.add, self.hub

                def add(*args):
                    made = real(*args)
                    hub.change(issues={"team/one": change(made)})
                    return made

                with mock.patch.object(Destination, "add", add):
                    self.assertEqual(self.tick(id, day)["state"], "uncertain")
                for _ in range(2):
                    self.assertEqual(self.reconcile(id, day), {
                        "slot": slot(day), "state": "uncertain", "url": None, "simulated": True,
                        "reason": "simulated: the report may exist; the slot is held until that is known"})
                    self.assertEqual(self.ended(id, day), ("uncertain", True, "attempted", None))
                self.assertEqual((self.hub.count("GET"), self.posts()), (5, 1))
                self.assertEqual(self.history(id, day)[0][0], {})
                routine.resolve(self.state, id, slot(day), "failed", "looked at the destination")
        self.hub.change(reply="lost", issues={}, requests=[])
        self.assertEqual((self.tick(id, day + 1)["state"], self.posts()), ("created", 1))
        self.assertEqual({key: self.hub.read()["issues"]["team/one"][0][key] for key in mine}, mine)

    def test_d03_reconcile_says_that_the_receipt_was_simulated(self):
        self.kill(self.start("tick", self.id, 1, point="stored"))
        issues = self.hub.read()["issues"]
        self.hub.change(issues={})
        got = self.reconcile(self.id)
        self.assertEqual((got["state"], got.get("simulated"), got["reason"][:11]), ("uncertain", True, "simulated: "))
        self.hub.change(issues=issues)
        got = self.reconcile(self.id)
        url = "https://github.com/team/one/issues/1"
        self.assertEqual(got, {"slot": slot(1), "state": "created", "url": url, "simulated": True,
                               "reason": "simulated: the destination confirms the report"})
        self.assertEqual(self.slots(self.id)[slot(1)]["evidence"], f"simulated: {url}")
        # Control: what a person records stays as given.
        self.kill(self.start("tick", self.id, 2, point="start"))
        routine.resolve(self.state, self.id, slot(2), "failed", "it was killed")
        self.assertEqual(self.slots(self.id, 2)[slot(2)]["evidence"], "it was killed")

    def test_d03_a_shadow_attempt_never_counts_as_a_report(self):
        day = 0
        for level, claimed, credit in (("shadow", "created", ({}, {"uncertain": 1})), ("shadow", "reused", ({}, {"uncertain": 1})),
                                       ("shadow", "local_only", ({}, {"resolved": 1})),  # controls from here on
                                       ("shadow", "failed", ({}, {"failed": 1})),
                                       ("report", "created", ({}, {"resolved": 1})), ("report", "reused", ({}, {"resolved": 1}))):
            with self.subTest(level, claimed=claimed):
                day += 1
                id = self.enroll(self.target(f"level{day}", f"team/level{day}", BROKEN, level=level))
                with failing(("routine.db", "before", 2)), self.assertRaises(OSError):
                    self.tick(id, 1)
                routine.resolve(self.state, id, slot(1), claimed, "a person says so")
                self.assertEqual(self.ended(id), ("interrupted", False, None, claimed))
                self.assertEqual(self.history(id, repo=f"github.com/team/level{day}"), [credit])

    def test_d03_reconcile_needs_the_same_destination(self):
        self.kill(self.start("tick", self.id, 1, point="stored"))
        before = self.hub.count()
        self.refused("another destination", self.reconcile, self.id, where="elsewhere")
        self.assertEqual((self.hub.count(), self.ended(self.id)), (before, ("interrupted", True, None, None)))
        self.assertEqual(self.reconcile(self.id)["state"], "created")

    def test_d03_reconcile_never_uses_the_report_of_another_slot(self):
        self.assertEqual(self.tick(self.id, 1)["state"], "created")
        self.kill(self.start("tick", self.id, 2, point="start"))  # before it saved anything
        before = self.hub.count()
        self.refused(NO_REPORT, self.reconcile, self.id, 2)
        self.assertEqual((self.hub.count(), self.ended(self.id, 2)), (before, ("interrupted", True, None, None)))
        for text in ("", "[]"):
            (self.state / f"{self.id}.report").write_text(text, encoding="utf-8")
            self.refused(NO_REPORT, self.reconcile, self.id, 2)
        self.refused("not enrolled", self.reconcile, "nobody")

    # Races

    def test_d03_reconcile_while_the_attempt_runs_is_refused(self):
        process = self.start("tick", self.id, 1, point="confirm")  # its reply is saved
        before = self.hub.count()
        self.refused("still running", self.reconcile, self.id)
        self.assertEqual((self.hub.count(), self.ended(self.id)), (before, ("running", True, None, None)))
        self.kill(process)
        self.assertEqual(self.reconcile(self.id)["state"], "created")  # control: the same slot, once it ended

    def test_d03_one_resolution_wins_over_the_other(self):
        self.kill(self.start("tick", self.id, 1, point="stored"))
        self.hub.on_get = lambda: routine.resolve(self.state, self.id, slot(1), "failed", "a person looked")
        self.refused("holds nothing", self.reconcile, self.id)
        row = self.slots(self.id)[slot(1)]
        self.assertEqual((row["resolution"], row["evidence"], row["hold"]), ("failed", "a person looked", False))
        self.assertEqual(self.posts(), 1)
        self.hub.on_get = None
        self.kill(self.start("tick", self.id, 2, point="start"))
        self.assertEqual(self.ended(self.id, 2), ("interrupted", True, None, None))

    def test_d03_two_ticks_on_one_slot_run_it_once(self):
        got = [self.end(process) for process in [self.start("tick", self.id, 1) for _ in range(2)]]
        self.assertEqual([one["state"] for one in got if one], ["created"])
        self.assertIn(None, got)
        self.assertEqual((self.posts(), len(self.ledger()), len(self.attempts(self.id))), (1, 1, 1))

    def test_d03_value_while_a_tick_runs_gives_no_credit(self):
        first = self.start("tick", self.id, 1, point="start")
        self.assertEqual((self.history(self.id), self.value(self.id)["without_attempt"]), ([], {"running": 1}))
        self.kill(first)
        routine.resolve(self.state, self.id, slot(1), "failed", "it was killed")
        second = self.start("tick", self.id, 2, point="confirm")
        self.assertEqual(self.history(self.id, 2), [({}, {"uncertain": 1})])
        self.assertEqual(self.value(self.id, 2)["without_attempt"], {"interrupted": 1})
        self.kill(second)
        self.reconcile(self.id, 2)
        self.assertEqual(self.history(self.id, 2), [({}, {"confirmed": 1})])

    def test_d03_value_leaves_out_a_slot_that_started_after_its_look(self):
        def then_run(real):
            """The attempt runs right after the first of the two looks, whichever that is."""
            def look(*args):
                got = real(*args)
                if not ran:
                    ran.append(1)
                    self.tick(self.id, 1)
                return got
            return look

        for clock in ("17:59", "18:00"):  # the slot is not expected yet, or due
            id = self.id = self.enroll(self.target(clock.replace(":", ""), "team/one", BROKEN))
            ran = []
            with mock.patch.multiple(routine, status=then_run(routine.status), _attempts=then_run(routine._attempts)):
                got = routine.value(self.state, id, at(1, clock), "github.com/team/one",
                                    {"observations": [], "judgments": [], "minutes": []})
            self.assertEqual((got["summary"]["history"], got["without_attempt"], got["other_repositories"]), ([], {}, 0))
            self.assertEqual(len(self.history(id)), 1)

    def test_d03_a_missed_slot_shows_without_a_ledger_line(self):
        self.assertEqual(self.slots(self.id, 1)[slot(1)]["state"], "missed")
        self.assertEqual((self.value(self.id)["without_attempt"], self.ledger()), ({"missed": 1}, []))


class D04(Base):
    def group(self, level, supporting, excluded):
        return [{"level": level, "version": self.version, "attempts": sum(supporting.values()) + sum(excluded.values()),
                 "supporting": supporting, "excluded": excluded}]

    def test_d04_seven_simulated_days_with_two_targets(self):
        a, b = self.repo, self.target("two", "team/two", BROKEN, level="shadow")
        ids = self.enroll(a), self.enroll(b)
        names = "github.com/team/one", "github.com/team/two"

        def of(repo, records):
            return [{"cleaner": "docs-refs", "repo": repo, **record} for record in records]

        cases = [f"case-{number}" for number in range(10)]
        minutes = {"avoided": 30, "setup": 8, "triage": 5, "recovery": 0, "upkeep": 2}
        records = {
            "observations": of(names[0], [{"case": case} for case in cases[:3]]) + of(names[1], [{"case": c} for c in cases]),
            "judgments": of(names[0], [{"case": case, "ts": "2026-12-07T20:00:00Z", "false": False} for case in cases[:3]])
            + of(names[1], [{"case": c, "ts": "2026-12-07T20:00:00Z", "false": c in cases[:2]} for c in cases]),
            "minutes": of(names[0], [{"id": kind, "kind": kind, "minutes": spent} for kind, spent in minutes.items()])
            + of(names[1], [{"id": kind, "kind": kind, "minutes": spent} for kind, spent in minutes.items()
                            if kind != "recovery"])}
        findings = ({"pending": 0, "judged": 3, "false": 0, "last": {"judged": 3, "false": 0}, "goal": "insufficient"},
                    {"pending": 0, "judged": 10, "false": 2, "last": {"judged": 10, "false": 2}, "goal": "met"})
        spent = ({"avoided": 30, "setup": 8, "triage": 5, "recovery": 0, "upkeep": 2, "saved": 15, "result": "saving"},
                 {"avoided": 30, "setup": 8, "triage": 5, "recovery": None, "upkeep": 2, "saved": None, "result": "unknown"})
        # Written by hand, one row per day: the slots of A and of B so far, the attempts of each that support and that do
        # not, the slots of each without an attempt, and the day's GETs and POSTs, all issues and ledger lines of each.
        days = {
            1: (["noop"], ["local_only"], ({"noop": 1}, {}), ({"local_only": 1}, {}), {}, {}, 0, 0, 0, 1, 1),
            2: (["noop", "created"], ["local_only"] * 2,
                ({"noop": 1, "created": 1}, {}), ({"local_only": 2}, {}), {}, {}, 3, 1, 1, 2, 2),
            3: (["noop", "created", "reused"], ["local_only", "local_only", "missed"],
                ({"noop": 1, "created": 1, "reused": 1}, {}), ({"local_only": 2}, {}), {}, {"missed": 1}, 2, 0, 1, 3, 2),
            4: (["noop", "created", "reused", "interrupted held"], ["local_only", "local_only", "missed", "noop"],
                ({"noop": 1, "created": 1, "reused": 1}, {"uncertain": 1}), ({"local_only": 2, "noop": 1}, {}),
                {}, {"missed": 1}, 2, 1, 2, 3, 3),
            5: (["noop", "created", "reused", "interrupted created", "blocked"],
                ["local_only", "local_only", "missed", "noop", "blocked"],
                ({"noop": 1, "created": 1, "reused": 1}, {"confirmed": 1}), ({"local_only": 2, "noop": 1}, {}),
                {"blocked": 1}, {"missed": 1, "blocked": 1}, 1, 0, 2, 3, 3),
            6: (["noop", "created", "reused", "interrupted created", "blocked", "blocked"],
                ["local_only", "local_only", "missed", "noop", "blocked", "noop"],
                ({"noop": 1, "created": 1, "reused": 1}, {"confirmed": 1}), ({"local_only": 2, "noop": 2}, {}),
                {"blocked": 2}, {"missed": 1, "blocked": 1}, 0, 0, 2, 3, 4),
            7: (["noop", "created", "reused", "interrupted created", "blocked", "blocked", "reused"],
                ["local_only", "local_only", "missed", "noop", "blocked", "noop", "local_only"],
                ({"noop": 1, "created": 1, "reused": 2}, {"confirmed": 1}), ({"local_only": 3, "noop": 2}, {}),
                {"blocked": 2}, {"missed": 1, "blocked": 1}, 2, 0, 2, 4, 5)}
        written = 0
        for day, (slots_a, slots_b, tried_a, tried_b, without_a, without_b, gets, posts, issues, lines_a, lines_b) \
                in days.items():
            if day == 2:
                self.commit(a, {"README.md": BROKEN})
            if day == 4:
                self.commit(a, {"README.md": WORSE})
                self.commit(b, {"README.md": CLEAN})
            if day == 5:
                routine.pause(self.state, ids[1])
            if day == 6:
                self.commit(a, {".cleaners.toml": self.rules(enabled="false")})
                routine.resume(self.state, ids[1])
            if day == 7:
                self.commit(a, {".cleaners.toml": self.rules()})
                self.commit(b, {"README.md": BROKEN})
            checkouts = tree(a), tree(b)
            self.hub.change(requests=[])
            if day == 4:
                self.kill(self.start("tick", ids[0], day, point="stored"))
            else:
                self.assertEqual(self.apart("tick", ids[0], day)["state"], slots_a[-1])
            if day == 5:
                self.assertEqual(self.hub.count(), 0)
                self.assertEqual(self.apart("reconcile", ids[0], day, "18:04")["state"], "created")
            if day != 3:
                self.assertEqual(self.apart("tick", ids[1], day)["state"], slots_b[-1])
            with self.subTest(day=day):
                for id, expected in zip(ids, (slots_a, slots_b)):
                    rows = self.slots(id, day)
                    self.assertEqual(list(rows), [slot(number) for number in range(1, day + 1)])
                    self.assertEqual([" ".join(filter(None, (row["state"], "held" * row["hold"], row["resolution"])))
                                      for row in rows.values()], expected)
                self.assertEqual((self.hub.count("GET"), self.hub.count("POST"), self.hub.count()), (gets, posts, gets + posts))
                self.assertTrue(all(path.startswith("/repos/team/one/") for _, path in self.hub.read()["requests"]))
                written += posts
                self.assertEqual((written, len(self.hub.read()["issues"].get("team/one", []))), (issues, issues))
                self.assertNotIn("team/two", self.hub.read()["issues"])
                self.assertEqual([sum(line["repo"] == name for line in self.ledger()) for name in names], [lines_a, lines_b])
                self.assertEqual((tree(a), tree(b)), checkouts)
                before = copy.deepcopy(records)
                for number, (level, tried, without) in enumerate((("report", tried_a, without_a),
                                                                  ("shadow", tried_b, without_b))):
                    self.assertEqual(self.value(ids[number], day, names[number], records), {
                        "cleaner": "docs-refs", "repo": names[number], "simulated": True, "other_repositories": 0,
                        "without_attempt": without, "summary": {"findings": findings[number], "minutes": spent[number],
                                                                "history": self.group(level, *tried)}})
                self.assertEqual(records, before)


if __name__ == "__main__":
    sys.exit(child(json.loads(sys.argv[2])) if sys.argv[1:2] == ["child"] else unittest.main())
