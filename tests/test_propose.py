"""A run of the clock at `propose`, from the pin to the confirming read: how each slot ends, and all that it leaves.

A lab tool on synthetic data: real detectors, fixers, commits and processes, the make-believe GitHub of test_delivery and a
given clock. No request leaves the machine.
"""
import base64
import contextlib
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_delivery as hub  # noqa: E402
import test_pilot as pilot  # noqa: E402
import test_routine as routines  # noqa: E402
try:
    import test_sweep as sweeping  # noqa: E402
except unittest.SkipTest:
    sweeping = None
import cleaner  # noqa: E402
import fix  # noqa: E402
import proposal  # noqa: E402
import routine  # noqa: E402
import suspension  # noqa: E402

KILL = "kill"
SLUG, NAME, HOMES, OWN = "Team/One", "look", "token-of-the-home", "token-of-the-pair"
MODULES = ("fix.py", "suspension.py", "proposal.py", "inputs.py")
CARD = '''problem = "x"
ceiling = "propose"
[cases.a]
expected = ["src/a.py: bad"]
files = { "src/a.py" = "bad\\n" }
[cases.b]
expected = []
files = { "src/a.py" = "fine\\n" }
[fixes.one]
files = { "src/a.py" = "bad\\n" }
finding = "src/a.py: bad"
allow = ["src/**"]
expected_files = { "src/a.py" = "fine\\n" }
[fixes.left]
files = { "src/a.py" = "bad abstain\\n" }
finding = "src/a.py: bad"
allow = ["src/**"]
abstains = true
'''
DETECT = """import pathlib, sys
for path in sys.stdin.read().splitlines():
    if path.startswith('src/') and pathlib.Path(path).is_file():
        text = pathlib.Path(path).read_text()
        if 'bad' in text: print(path + ': bad')
        if 'numbered' in text: print(path + ':1: bad')
        if 'refuse' in text: sys.exit('private words')
"""
# The word after `bad` in a file says what the fixer does with it.
FIX = """import json, os, pathlib, sys
asked = json.load(sys.stdin)
path = asked['finding'].split(': ')[0]
word = (pathlib.Path(path).read_text().split() + [''])[1]
if word == 'abstain': print(json.dumps({'abstain': 'private: two candidates'}))
elif word == 'forbidden': print(json.dumps({'files': {'docs/a.md': 'x'}}))
elif word == 'exit': sys.exit('private words of the fixer')
elif word == 'same': print(json.dumps({'files': {path: pathlib.Path(path).read_text()}}))
elif word == 'look':
    seen = [f'{k}={v}' for k, v in os.environ.items()]
    # The whole of what a cage shows, but the system's programs. Out of a cage, which has no /proc, the folder above the home.
    for folder, below, names in os.walk('/' if not os.path.exists('/proc/self') else pathlib.Path.cwd().parents[3]):
        if folder == '/': below[:] = [name for name in below if name not in ('usr', 'nix', 'lib', 'lib64', 'bin')]
        for name in names:
            seen.append(os.path.join(folder, name))
            try: seen.append(open(os.path.join(folder, name), errors='replace').read())
            except OSError: pass
    found = any(word in ' '.join(seen) for word in ('token' + '-of', 'tokens' + '/'))
    print(json.dumps({'abstain': 'it found a token' if found else 'it found none in %s' % (len(seen) > 5)}))
else: print(json.dumps({'files': {path: 'fine\\n'}}))
"""


def branch(line="src/a.py: bad", n=1):
    return f"cleaners/{NAME}/{proposal.key(NAME, 'github.com/' + SLUG, line)}-{n}"


class Home(hub.Lab):
    """A home with one pair of the clock at `propose`, whose GitHub is the one of test_delivery."""

    def __init__(self, files=None, planted=False, names=()):
        super().__init__()
        self.home, self.requests = self.folder / "home", self.folder / "tokens-used"
        self.requests.touch()
        tool = self.folder / "tool"
        for name in (*pilot.TOOL, *MODULES):
            (tool / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pilot.ROOT / name, tool / name)
        for name in (NAME, *names):
            self.cleaner_in(tool, name)
        self.git(self.folder, "init", "-q", str(tool))
        self.revision = self.commits(tool)
        self.tool = self.home / "engine" / self.revision
        self.tool.parent.mkdir(parents=True)
        tool.rename(self.tool)
        (self.tool / "runs").mkdir()
        (self.tool / "runs/ledger.jsonl").touch()
        for patch in (mock.patch.multiple(cleaner, ROOT=self.tool, RUNS=self.tool / "runs", CLEANERS=self.tool / "cleaners"),
                      mock.patch.object(routine, "HOST", f"file://{self.folder}/github.com"),
                      mock.patch.object(cleaner, "CAGED", False)):
            self.stack.enter_context(patch)
        if not planted:
            self.stack.enter_context(mock.patch.object(cleaner, "run_cases", lambda name: []))
            self.stack.enter_context(mock.patch.object(fix, "planted", lambda name: []))
        (self.folder / "github.com/Team").mkdir(parents=True)
        (self.folder / f"github.com/{SLUG}.git").symlink_to(self.repo)
        (self.home / "token").write_text(HOMES)
        self.credential(OWN)
        self.push(files or {"src/a.py": "bad\n"}, start=True)
        self.install()

    @staticmethod
    def git(repo, *args):
        return hub.git(repo, "-c", "maintenance.auto=false", *args).decode().strip()

    def commits(self, repo):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "x", "--allow-empty")
        return self.git(repo, "rev-parse", "HEAD")

    @staticmethod
    def cleaner_in(tool, name, card=CARD, fixer=FIX):
        folder = tool / "cleaners" / name
        folder.mkdir(parents=True, exist_ok=True)
        for file, text in (("cleaner.toml", card), ("detect.py", DETECT), ("fix.py", fixer)):
            if text:
                (folder / file).write_text(text)

    def rules(self, level="propose", outputs=None, allow='["src/**"]', more="", schedule="0 18 * * *", name=NAME):
        outputs = {"propose": "{ pr = 1 }", "report": "{ issue = 1 }", "shadow": "{}"}[level] if outputs is None else outputs
        return (f'[privacy]\nproviders = ["claude"]\n' + (f"[paths]\nallow = {allow}\n" if allow else "") +
                f'[cleaners.{name}]\nenabled = true\nlevel = "{level}"\nschedule = "{schedule}"\n'
                + (f"outputs = {outputs}\n" if outputs else "") + more)

    def push(self, files, rules=None, start=False):
        """A commit on the default branch, with these files, and the rules when given."""
        if start:
            for old in ("src/a.py", "src/b.py"):
                (self.repo / old).write_text("fine\n")
        for path, text in ({cleaner.RULES: rules or self.rules()} if start or rules else {}).items():
            (self.repo / path).write_text(text)
        for path, text in files.items():
            (self.repo / path).write_text(text)
        tip = self.commits(self.repo)
        self.git(self.bare, "fetch", "-q", str(self.repo), "HEAD")
        self.tips = [tip, tip]
        if start:
            self.start()
        else:
            self.base = tip
            self.change(refs=self.read()["refs"] | {"main": tip})
        return tip

    def level(self, level="propose", pinned=True, **more):
        self.push({}, self.rules(level, **more))
        if pinned:
            self.pin()

    def hash(self):
        return hashlib.sha256((self.repo / cleaner.RULES).read_bytes()).hexdigest()

    def pin(self):
        with routine._state(self.state_folder) as folder, routine._write(folder) as db:
            db.execute("UPDATE clocks SET pin = ? WHERE pair = ?", (self.hash(), self.id))

    def install(self, day=1, slug=SLUG, name=NAME):
        """`clock add`, without its test of the cage."""
        self.state_folder = self.home / "state" / self.revision
        with mock.patch.object(cleaner, "run_cases", lambda name: []):
            self.id = routine.clock_add(self.home, self.folder / "units", slug, name, "0 18 * * *", self.hash(),
                                        pilot.at(day, "23:30"))
        cleaner.CAGED = False
        self.copy = self.home / "pairs" / name / slug.lower() / self.revision

    def another(self):
        """Another approved revision of the program, from here on."""
        tool = self.folder / "tool"
        shutil.copytree(self.tool, tool)
        self.revision = self.commits(tool)
        self.tool = self.home / "engine" / self.revision
        tool.rename(self.tool)
        self.stack.enter_context(mock.patch.multiple(cleaner, ROOT=self.tool, RUNS=self.tool / "runs",
                                                     CLEANERS=self.tool / "cleaners"))

    def own(self, slug=SLUG, name=NAME):
        return self.home / routine._of_pair(name, slug)

    def credential(self, text, slug=SLUG, name=NAME):
        self.own(slug, name).parent.mkdir(exist_ok=True)
        self.own(slug, name).unlink(missing_ok=True)
        if text is not None:
            self.own(slug, name).write_text(text)

    def saved(self):
        with contextlib.suppress(FileNotFoundError, AttributeError):
            return json.loads((self.state_folder / f"{self.id}.report").read_bytes()).get("proposal")

    def connection(self, host, timeout):
        real, used = super().connection(host, timeout), self.requests

        class Tokened:
            def request(self, method, path, body, headers):
                with open(used, "a") as log:
                    log.write(headers["Authorization"].removeprefix("Bearer ") + "\n")
                real.request(method, path, body, headers)
            getresponse, close = real.getresponse, real.close
        return Tokened()

    def run(self, day=2, caged=False):
        """`clock run` in the minute of this day, in this process."""
        real = cleaner.detect, fix._start

        def uncaged(function):
            def call(*args):
                cleaner.CAGED = caged
                return function(*args)
            return call
        with mock.patch.object(cleaner, "detect", uncaged(real[0])), mock.patch.object(fix, "_start", uncaged(real[1])):
            return routine.clock_run(self.home, self.id, pilot.at(day))

    def look(self, day=2):
        """What the slot of this day, the notes, the ledger, the attempt and the destination hold."""
        db = {pair["id"]: pair for pair in routine.overview(self.state_folder, pilot.at(day, "18:05"))}[self.id]
        slot = next(row for row in db["slots"] if row["slot"] == pilot.slot(day))
        runs = self.tool / "runs"
        with routine._state(self.state_folder) as folder, contextlib.closing(routine._load(folder)) as rows:
            start = rows.execute("SELECT * FROM starts WHERE pair = ? AND slot = ?", (self.id, slot["slot"])).fetchone()
        return {"slot": slot, "suspended": db["suspended"], "start": dict(start or {}),
                "notes": {re.sub(r"^\d+T\d+-", "", file.name): file.read_text() for file in sorted(runs.glob("*.txt"))},
                "ledger": [json.loads(line) for line in (runs / "ledger.jsonl").read_text().splitlines()],
                "writes": self.writes(), "pulls": len(self.read()["pulls"]),
                "tokens": self.requests.read_text().split(), "saved": self.saved()}

    def release(self, day, disposition="failed"):
        routine.resolve(self.state_folder, self.id, pilot.slot(day), disposition, "a person looked")


class Base(unittest.TestCase):
    maxDiff = None

    def home(self, files=None, **more):
        home = Home(files, **more)
        self.addCleanup(home.close)
        return home

    def ends(self, home, state, reason, day=2, line=..., note=None, words=None, writes=(), tokens=None, level="propose",
             hold=False, run=True):
        """The slot of this day ends so, and the rest is as said. Returns the look."""
        lines = len((home.tool / "runs/ledger.jsonl").read_text().splitlines())
        wrote, used = len(home.writes()), len(home.requests.read_text().split())
        for old in (home.tool / "runs").glob("*.txt"):
            old.unlink()
        done = home.run(day) if run else None
        look = home.look(day)
        self.assertEqual((look["slot"]["state"], look["slot"]["reason"], look["slot"]["hold"], look["slot"]["level"]),
                         (state, reason, hold, level), look)
        if run:
            self.assertEqual((done["state"], done["reason"]), (state, reason))
        outcome = {"noop": "noop", "local_only": "reported", "reused": "reported", "created": "proposed", "blocked": "blocked",
                   "failed": "failed", "uncertain": "failed"}[state] if line is ... else line
        self.assertEqual([entry["outcome"] for entry in look["ledger"][lines:]], [outcome] if outcome else [])
        self.assertEqual(cleaner.validate.check_ledger("\n".join(map(json.dumps, look["ledger"]))), [])
        self.assertEqual(look["notes"].get("Team-One-look.txt"), note)
        got = look["notes"].get("Team-One-look.abstained.txt")
        self.assertTrue(got == words if words is None or got is None else words in got, (got, words))
        self.assertEqual(look["writes"][wrote:], list(writes))
        self.assertLessEqual(set(look["tokens"][used:]), {OWN})
        self.assertEqual(len(look["tokens"]) > used, bool(writes) if tokens is None else tokens)
        text = json.dumps([look["slot"], look["ledger"], look["start"]])
        self.assertNotIn("src/", text)
        self.assertNotIn("private", text)
        self.assertNotIn(OWN, text)
        return look


NOTE, BOTH = "src/a.py: bad\n", "src/a.py: bad\nsrc/b.py: bad\n"
ABSTAINED = "src/a.py: bad\n    private: two candidates\n"  # what the second note says of it
CREATED = f"{proposal.CREATED}: pull request 1"
HOWS = (OSError, RuntimeError, FileExistsError, fix.Blocked, fix.Failed, cleaner.Occupied, cleaner.Undelivered,
        routine.Refused)
WRITES = hub.WRITES
SAID = routine.REASONS
OPENED = []  # every open of a file in <home>/tokens/ while a test runs
sys.addaudithook(lambda event, args: OPENED.append(str(args[0])) if event == "open" and "/tokens/" in str(args[0]) else None)
FORBIDDEN, UNDECIDED = suspension.REASONS["forbidden"], suspension.REASONS["undecided"]


class ByHand(Base):
    def test_a_run_by_hand_never_proposes(self):
        home = self.home()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(cleaner.run(home.repo))
        self.assertIn("look: REFUSED, this version runs only the levels shadow and report, not propose", out.getvalue())
        with self.assertRaisesRegex(routine.Refused, "unsupported level"):
            routine.enroll(home.folder / "rehearsal", home.repo, NAME, "0 18 * * *", pilot.at(1))
        home.level("report")
        id = routine.enroll(home.folder / "rehearsal", home.repo, NAME, "0 18 * * *", pilot.at(1))
        home.level("propose")
        done = routine.tick(home.folder / "rehearsal", id, pilot.at(2), ("lab", lambda *_: self.fail("a request")))
        self.assertEqual((done["state"], done["reason"]), ("blocked", "simulated: unsupported level"))
        with self.assertRaisesRegex(routine.Refused, "belongs to the clock"):
            routine.tick(home.state_folder, home.id, pilot.at(2))
        for day, level in enumerate(("merge-delayed", "merge-silent"), 2):
            home.push({}, home.rules().replace('"propose"', f'"{level}"'))
            home.pin()
            self.ends(home, "blocked", "unsupported level", day=day, line=None, level="no attempt", tokens=False)
        self.assertEqual((home.writes(), home.look(3)["tokens"]), ([], []))


class Credential(Base):
    def test_e_no_name_is_the_temporary_one_of_another_pair(self):
        slugs = ["Team/one" + end for end in ("", ".new", ".token", ".token.new", ".json", ".json.new", ".abstained", ".txt")]
        for name in (lambda slug: routine._of_pair(NAME, slug), lambda slug: str(suspension.place("", NAME, slug))):
            names = [name(slug) for slug in slugs]
            self.assertEqual(len({*names, *(f"{one}.new" for one in names)}), 2 * len(slugs))
        home, one, new = self.home(), "Team/one", "Team/one.new"
        routine.clock_credential(home.home, new, NAME, "token-of-new")
        kept = lambda: routine._token(home.home, routine._of_pair(NAME, new))
        routine.clock_credential(home.home, one, NAME, OWN)
        self.assertEqual(kept(), "token-of-new")
        with mock.patch.object(routine, "os", routines.Cut("replace", "before", OSError)), self.assertRaises(OSError):
            routine.clock_credential(home.home, one, NAME, "another")
        self.assertEqual((kept(), routine._token(home.home, routine._of_pair(NAME, one))), ("token-of-new", OWN))
        routine.clock_credential(home.home, one, NAME)
        self.assertEqual((kept(), os.listdir(home.own().parent)), ("token-of-new", ["look,team,one.new.token"]))

    def test_d_the_command(self):
        home = self.home()
        home.credential(None)
        home.own().parent.rmdir()

        def main(*args, text=""):
            err = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(text)), contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(err):
                return routine.main(["routine.py", "clock", "token", *map(str, args)]), err.getvalue()
        self.assertEqual(main(home.home, "team/ONE", NAME, text=OWN + "\n"), (0, ""))
        self.assertEqual((home.own().read_text(), home.own().stat().st_mode & 0o777, home.own().parent.stat().st_mode & 0o777),
                         (OWN, 0o600, 0o700))
        self.assertEqual(home.own().relative_to(home.home), pathlib.Path("tokens/look,team,one.token"))
        for args, text in (((home.home, SLUG, NAME), ""), ((home.home, SLUG, NAME), "a b"), ((home.home, SLUG, "../x"), OWN),
                           ((home.home, "x", NAME), OWN)):
            self.assertEqual(main(*args, text=text)[0], 1)
        self.assertEqual(home.own().read_text(), OWN)
        self.assertEqual((home.home / "token").read_text(), HOMES)
        home.own().with_name(home.own().name + ".new").write_text(OWN)
        for number in (1, 2):  # one missing-file error does not pass for a token that is gone
            with mock.patch.object(routine, "os", routines.Cut("unlink", "before", FileNotFoundError, number)):
                self.assertEqual(main("--remove", home.home, SLUG, NAME)[0], 1)
            self.assertTrue(home.own().exists())
            home.own().with_name(home.own().name + ".new").write_text(OWN)
        for _ in "again":
            self.assertEqual(main("--remove", home.home, SLUG, NAME), (0, ""))
        self.assertEqual(list(home.own().parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
