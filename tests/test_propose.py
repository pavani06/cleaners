"""A run of the clock at `propose`, from the pin to the confirming read: how each slot ends, and all that it leaves.

A lab tool on synthetic data: real detectors, fixers, commits and processes, the make-believe GitHub of test_delivery and a
given clock. No request leaves the machine.
"""
import base64
import contextlib
import datetime
import hashlib
import io
import itertools
import json
import multiprocessing
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_cleaner as cleaners  # noqa: E402
import test_delivery as hub  # noqa: E402
import test_fix as fixing  # noqa: E402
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
REFUSES = CARD + '[cases.c]\nrefuses = true\nfiles = { "src/a.py" = "refuse\\n" }\n'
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
CAGE_ERRORS = "OSError", "RuntimeError", "EOFError", "cleaner.Refused"
WRITES = hub.WRITES
SAID = routine.REASONS
OPENED = []  # every open of a file in <home>/tokens/ while a test runs
sys.addaudithook(lambda event, args: OPENED.append(str(args[0])) if event == "open" and "/tokens/" in str(args[0]) else None)
FORBIDDEN, UNDECIDED = suspension.REASONS["forbidden"], suspension.REASONS["undecided"]


class Slot(Base):
    def test_a_the_ends_of_a_run(self):
        home = self.home()
        look = self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)
        self.assertEqual((look["ledger"][-1]["pr"], *(look["start"][key] for key in ("writes", "known_by", "allowed"))),
                         (1, 5, "reply", None))
        self.assertEqual(look["saved"]["step"], "pull")
        self.ends(home, "reused", "a proposal of this cleaner is open: pull request 1", day=3, note=NOTE, tokens=True)
        pulls = home.read()["pulls"]
        home.change(pulls=[pulls[0] | {"state": "closed"}])
        self.ends(home, "local_only", proposal.REFUSED, day=4, note=NOTE, tokens=True)
        home.change(pulls=[pulls[0] | {"state": "closed", "merged_at": "2026-01-01T00:00:00Z"}])
        self.ends(home, "created", "a later read shows the pull request: pull request 2", day=5, note=NOTE, writes=WRITES)
        self.assertIn(branch(n=2), home.read()["refs"])
        home.push({"src/a.py": "fine\n"})
        OPENED.clear()
        look = self.ends(home, "noop", SAID["noop"], day=6, tokens=False)
        self.assertEqual((OPENED, look["start"]["at_tip"], look["start"]["writes"]), ([], 1, 0))
        with self.subTest("an earlier proposal that a kill left"):
            if not sweeping:
                self.skipTest("needs Python 3.12")
            home = self.home()
            with mock.patch.object(proposal, "agrees", lambda *_: os.kill(os.getpid(), signal.SIGKILL)):
                self.assertEqual(sweeping.apart(lambda: home.run(2), home.out), ("killed",))
            self.assertEqual(home.look()["pulls"], 1)
            home.release(2)
            home.push({"src/a.py": "fine\n"})
            OPENED.clear()
            look = self.ends(home, "noop", SAID["noop"], day=3, tokens=False)
            self.assertEqual((OPENED, look["start"]["at_tip"], look["start"]["writes"]), ([], 1, 0))

    def refused(self, home, reason, day=2, state="blocked", **more):
        """A gate refused: one fetch and nothing else, not even a look at the credential."""
        OPENED.clear()
        with mock.patch.object(cleaner, "detect", side_effect=AssertionError("a detector started")), \
                mock.patch.object(cleaner, "collect", side_effect=AssertionError("a collection")):
            look = self.ends(home, state, reason, day=day, tokens=False, **more)
        self.assertEqual(OPENED, [])
        return look

    def test_b_a_refused_gate_starts_nothing_and_opens_no_credential(self):
        home = self.home()
        for day, (outputs, state) in enumerate((
                ("", "no key"), ("{}", "absent"), ("{ pr = 0 }", "zero"), ("{ issue = 1 }", "issue")), 2):
            with self.subTest(state):
                home.level(outputs=outputs)
                self.refused(home, routine.NO_ALLOWANCE, day)
        home.level(outputs="{ pr = 3 }")
        self.ends(home, "created", CREATED, day=6, note=NOTE, writes=WRITES)
        home.change(pulls=[], refs={"main": home.base})
        for day, more in enumerate(({"allow": None}, {"allow": "[]"}, {"allow": '["src/[ab].py"]'},
                                     {"allow": '["src/**"]\nprotected = ["!x"]'}), 7):
            with self.subTest(more):
                home.level(**more)
                self.refused(home, routine.GATED, day, words="paths")
        old = home.hash()
        parsed = {"privacy": {}, "paths": {"allow": ["src/**"]}, "cleaners": {NAME: {"level": "propose"}}}
        cards = (CARD.replace('"propose"', '"report"'), CARD.split("[fixes")[0], 'inputs = ["github.pulls"]\n' + CARD, CARD)
        for text, paths in [(text, parsed["paths"]) for text in cards] + [(CARD, paths) for paths in (
                {}, {"allow": []}, {"allow": ["src/[ab].py"]}, {"allow": ["src/**"], "protected": ["!x"]})]:
            home.tool.joinpath("cleaners/look/cleaner.toml").write_text(text)
            loaded = cleaner.tomllib.loads(text) | {"inputs": ["github.pulls"] if "inputs" in text else []}
            with self.subTest("one gate, asked in two places", paths=paths), \
                    mock.patch.object(cleaner, "load_card", lambda _: loaded), \
                    mock.patch.object(cleaner, "copy_commit", side_effect=RuntimeError("past the gates")):
                rules, said = parsed | {"paths": paths}, routine._gate(NAME, parsed | {"paths": paths})
                with self.assertRaises(fix.Blocked if said else RuntimeError) as raised:
                    fix.opened(NAME, rules, home.repo, "HEAD").__enter__()
                self.assertEqual(f"{raised.exception}", said or "past the gates")
        home.tool.joinpath("cleaners/look/cleaner.toml").write_text(CARD)
        home.level(pinned=False)
        self.refused(home, routine.UNPINNED, 11, line=None, level="no attempt")
        home.pin()
        card = home.tool / "cleaners/look/cleaner.toml"
        for day, (why, text, state, reason) in enumerate((
                ("ceiling", CARD.replace('"propose"', '"report"'), "blocked", routine.GATED),
                ("ceiling", CARD.replace('ceiling = "propose"\n', ""), "blocked", routine.GATED),
                ("inputs", 'inputs = ["github.pulls"]\n' + CARD, "blocked", routine.GATED),
                ("`ceiling` is one of", CARD.replace('"propose"', '"shadow"'), "failed", SAID["failed"])), 12):
            with self.subTest(why), mock.patch.object(cleaner, "version", lambda: home.revision):
                card.write_text(text)
                self.refused(home, reason, day, state, words=why)
        card.write_text(CARD.split("[fixes")[0])
        (home.tool / "cleaners/look/fix.py").unlink()
        with mock.patch.object(cleaner, "version", lambda: home.revision):
            self.refused(home, routine.GATED, 16, words="has no fixer")

    def test_c_a_planted_case_that_fails(self):
        home = self.home(planted=True)
        with mock.patch.object(cleaner, "version", lambda: home.revision):
            (home.tool / "cleaners/look/cleaner.toml").write_text(CARD.replace('"bad abstain\\n"', '"bad\\n"'))
            OPENED.clear()
            self.ends(home, "failed", SAID["failed"], words="it fails its own cases (fixes.left)", tokens=False)
            self.assertEqual(OPENED, [])

    @contextlib.contextmanager
    def starting(self, number, act):
        """The detector's start with this number is act(real, command, options)."""
        real, count = cleaner.run_detector, []

        def run(command, **options):
            if "cwd" in options:
                count.append(command)
                if len(count) == number:
                    return act(real, command, options)
            return real(command, **options)
        with cleaners.one_way(), mock.patch.object(cleaner, "run_detector", run):
            yield

    def no_cage(self, name, how="OSError", when="True"):
        """An act for `starting`: while the cage is made, this call raises, each time or when its arguments `a` are these."""
        code = (f"import os, sys\nsys.path.insert(0, sys.argv.pop(1))\nimport cleaner\nreal = os.{name}\ndef fails(*a, **more):\n"
                f"    if {when}: raise {how}('no {name}')\n    return real(*a, **more)\n"
                f"os.{name} = fails\nsys.exit(cleaner.main(sys.argv))")
        return lambda real, command, options: real(
            [sys.executable, "-c", code, str(cleaner.ROOT), "caged", NAME], **options)

    def test_r_no_error_passes_for_what_a_planted_case_expects(self):
        """The detector never runs for that case, whose name the second note has. Near miss: it runs, and refuses."""
        def planted(card, *stand, caged=False, fails=None):
            home = self.home(planted=True)
            real = home.run
            home.run = lambda day: real(day, caged=caged)
            (home.tool / "cleaners/look/cleaner.toml").write_text(card)
            with mock.patch.object(cleaner, "version", lambda: home.revision), \
                    self.starting(*stand) if stand else contextlib.nullcontext():
                if fails:
                    self.ends(home, "failed", SAID["failed"], words=f"it fails its own cases ({fails})", tokens=False)
                else:
                    self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)

        def raising(how, words):
            def act(*_):
                raise how(words)
            return act

        for how in (cleaner.Refused, cleaner.Occupied):
            with self.subTest("an abstention", how=how):  # the fifth start is the first look of fixes.left
                planted(CARD, 5, raising(how, "an abstention"), fails="fixes.left")
        with tempfile.TemporaryDirectory() as folder:
            self.home(planted=True)
            pathlib.Path(folder, "src").mkdir()
            pathlib.Path(folder, "src/a.py").write_text("refuse\n")
            with self.assertRaises(cleaner.Refused) as real:
                cleaner.detect(NAME, folder, ["src/a.py"])
        for name, how, words in (("the class of a real one alone", type(real.exception), "injected"),
                                 ("the text alone", cleaner.Refused, "a refusal")):
            with self.subTest("a refusal", by=name):
                planted(REFUSES, 3, raising(how, words), fails="c")
        for name, how in itertools.product(("fork", "execv"), CAGE_ERRORS):
            with self.subTest("a refusal", by="a cage that failed", call=name, how=how):
                planted(REFUSES, 3, self.no_cage(name, how), caged=True, fails="c")
        for how in ("OSError", "FileNotFoundError", "ValueError"):  # the detector would not refuse, so any refusal is the cage's
            with self.subTest("a refusal", by="a look at the cleaners' folder that failed", how=how):
                planted(REFUSES.replace("refuse\\n", "fine\\n"), 3,
                        self.no_cage("stat", how, "a[0] == str(cleaner.CLEANERS)"), caged=True, fails="c")

    def test_r_a_real_refusal_counts_whatever_its_code(self):
        """In the cage and out of it, at each level, and for `clock add`, which has a cage alone."""
        for code, caged in itertools.product((1, 125, 126), (False, True)):
            with self.subTest(code=code, caged=caged):
                home = self.home(planted=True)
                real = home.run
                home.run = lambda day: real(day, caged=caged)
                folder = home.tool / "cleaners/look"
                (folder / "cleaner.toml").write_text(REFUSES)
                (folder / "detect.py").write_text(DETECT.replace(
                    "sys.exit('private words')", f"sys.exit(print('private words', file=sys.stderr) or {code})"))
                with mock.patch.object(cleaner, "version", lambda: home.revision):
                    if caged:
                        with self.subTest("clock add", code=code):
                            try:
                                added = routine.clock_add(home.home, home.folder / "units", SLUG, NAME, "0 18 * * *",
                                                          home.hash(), pilot.at(1, "23:40"))
                            except routine.Refused as error:
                                added = error
                            self.assertEqual(added, home.id)
                    self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)
                    home.push({"src/a.py": "fine\n"})
                    for day, level in ((3, "report"), (4, "shadow")):
                        home.level(level)
                        self.ends(home, "noop", SAID["noop"], day=day, level=level)

    def test_r_a_cage_that_fails_is_no_finding(self):
        """At the first look at the target, whatever the class of the error. Near miss: the last day, without one."""
        for case, path in (("a file with a cancelled command's word", "Cancelled."), ("an open proposal", "src/a.py")):
            home = self.home({path: "original\n"})
            if path == "Cancelled.":
                home.level(allow='["Cancelled."]')
            else:
                home.change(pulls=[hub.remote_pull(1, branch())])
            real = home.run
            home.run = lambda day: real(day, caged=True)
            for day, (name, how) in enumerate(itertools.product(("fork", "execv"), CAGE_ERRORS), 2):
                with self.subTest(case, call=name, how=how), self.starting(1, self.no_cage(name, how)):
                    OPENED.clear()
                    self.ends(home, "failed", SAID["failed"], day=day, words=f"no {name}", tokens=False)
                    self.assertEqual(OPENED, [])
            self.ends(home, "noop", SAID["noop"], day=20, tokens=False)

    def test_t_a_detector_whose_end_nobody_knows(self):
        """Somebody else collects it, at each start of one in a run. It refused, which Python's own wait then hides."""
        def lost(real, command, options):
            pathlib.Path(options["cwd"], "src/a.py").write_text("refuse\n")
            with fixing.stolen():
                return real(command, **options)
        popen = subprocess.Popen
        # Two planted cases and the first look; at propose also both looks of fixes.one, the one of fixes.left and the second.
        for (level, starts), caged in itertools.product((("report", 3), ("propose", 7)), (False, True)):
            for number in range(1, starts + 1):
                with self.subTest(level, caged=caged, start=number):
                    home = self.home(planted=True)
                    home.level(level)
                    real, second = home.run, number == 7
                    home.run = lambda day: real(day, caged=caged)
                    words = "(fixes.one)" if number == 4 else "No child processes"  # a fix case tells its name alone
                    with self.starting(number, lost):
                        look = self.ends(home, "failed", SAID["failed"], level=level, note=NOTE if second else None,
                                         words=words if level == "propose" else None, tokens=second)
                    self.assertIsNone(look["suspended"])
                    self.assertIs(subprocess.Popen, popen)

    def test_t_a_parent_that_ignores_the_end_of_its_children(self):
        """What it starts ignores them too, until `clock` says otherwise. Each end is the one without such a parent."""
        def apart(act):
            """act in a process of its own, started by one that ignores SIGCHLD or not. Returns its exit code."""
            before = signal.signal(signal.SIGCHLD, signal.SIG_IGN if ignores else signal.SIG_DFL)
            try:
                process = multiprocessing.get_context("fork").Process(target=lambda: sys.exit(act()))
                process.start()
            finally:
                signal.signal(signal.SIGCHLD, before)
            process.join()
            return process.exitcode

        def says(home, day, *args):
            """routine.py's own command, with no word on the screen of whoever runs the tests."""
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err, \
                    mock.patch.object(routine, "_utc", pilot.at(day)):
                code = routine.main(["routine.py", "clock", args[0], *map(str, (home.home, *args[1:]))])
            (home.folder / "said").write_text(err.getvalue())
            return code

        @contextlib.contextmanager
        def at_home(name, *files, card=CARD, fixer=FIX, **more):
            """A home whose runs are those of the command. Closed after its case, or its patches would hold in the next one."""
            with self.subTest(name, ignores=ignores, **more), contextlib.closing(Home(*files, planted=card != CARD)) as home, \
                    mock.patch.object(cleaner, "version", lambda: home.revision):
                home.cleaner_in(home.tool, NAME, card, fixer)
                home.run = lambda day: (apart(lambda: says(home, day, "run", home.id)), home.look(day)["slot"])[1]
                yield home
        broken = CARD.replace('"fine\\n" }\n[fixes.one]', '"refuse\\n" }\n[fixes.one]')  # it refuses where nothing is due
        for ignores in (False, True):
            for level in ("report", "propose"):
                said = {"level": level, "tokens": False}
                with at_home("the first look", {"src/a.py": "refuse\n"}, level=level) as home:
                    home.level(level)
                    self.ends(home, "failed", SAID["failed"], words="private words" if level == "propose" else None, **said)
                with at_home("a planted case", {"src/a.py": "fine\n"}, card=broken, level=level) as home:
                    home.level(level)
                    self.ends(home, "failed", SAID["failed"], **said,
                              words="it fails its own cases (b)" if level == "propose" else None)
            with at_home("the second look", fixer=FIX.replace("'fine\\n'", "'refuse\\n'")) as home:
                self.ends(home, "failed", SAID["failed"], note=NOTE, words="private words", tokens=True)
            with at_home("clock add", card=broken) as home:
                self.assertEqual(apart(lambda: says(home, 1, "add", home.folder / "units", SLUG, NAME, "0 18 * * *",
                                                    home.hash())), 1)
                self.assertEqual((home.folder / "said").read_text(),
                                 f"the planted cases of {NAME} do not pass in a cage on this machine\n")

    def test_t_a_callers_own_way_with_its_children(self):
        """`clock` changes the signal only where it is ignored: a caller's handler stays, and another thread may call it."""
        home = self.home()

        def says(codes):
            with mock.patch.object(sys, "stdin", io.StringIO(HOMES)), contextlib.redirect_stderr(io.StringIO()):
                codes.append(routine.main(["routine.py", "clock", "token", str(home.home)]))

        def handler(*_):
            pass
        self.addCleanup(signal.signal, signal.SIGCHLD, signal.getsignal(signal.SIGCHLD))
        for thread in (False, True):
            with self.subTest(thread=thread):
                signal.signal(signal.SIGCHLD, handler)
                codes = []
                if thread:
                    other = threading.Thread(target=says, args=(codes,))
                    other.start()
                    other.join()
                else:
                    says(codes)
                self.assertEqual((codes, signal.getsignal(signal.SIGCHLD)), ([0], handler))

    def test_d_what_the_detector_and_the_fixer_say(self):
        for text, state, reason, words in (
                ("numbered", "failed", SAID["failed"], "line number"), ("refuse", "failed", SAID["failed"], "private words"),
                ("bad abstain", "local_only", SAID["local_only"], ABSTAINED),
                ("bad exit", "failed", SAID["failed"], "private words of the fixer"),
                ("bad same", "failed", SAID["failed"], "already has"),
                ("bad forbidden", "blocked", FORBIDDEN, None)):
            with self.subTest(text):
                home = self.home({"src/a.py": text + "\n"})
                look = self.ends(home, state, reason, note=NOTE if text.startswith("bad") else None, words=words,
                                 tokens=text.startswith("bad"))
                self.assertEqual(look["suspended"] is not None, text == "bad forbidden")
                self.assertEqual(look["saved"], None)
        home = self.home({"src/a.py": "bad abstain\n", "src/b.py": "bad\n"})
        self.ends(home, "created", CREATED, note=BOTH, words=ABSTAINED, writes=WRITES)

    def test_e_the_history_and_the_send(self):
        home = self.home()
        two = [hub.remote_pull(n, branch(f"x{n}")) for n in (1, 2)]
        home.start(*two)
        self.ends(home, "failed", proposal.HISTORY, note=NOTE, words="two proposals of this cleaner are open", tokens=True)
        home.start(refs={branch(): "9" * 40})
        reason = f"the branch {branch()} holds another commit; delete it to go on"
        self.ends(home, "blocked", reason, day=3, note=NOTE, tokens=True)
        moved = {"object": {"type": "commit", "sha": "8" * 40}}
        home.start(twist=hub.replying("/git/ref/heads/main", lambda data: data | moved))
        self.ends(home, "blocked", proposal.MOVED, day=4, note=NOTE, tokens=True)
        home.start(twist=hub.replying("/git/trees", (422, {})))
        self.ends(home, "failed", proposal.CONTENT, day=5, note=NOTE, words="GitHub answered POST with status 422",
                  writes=WRITES[:2])
        home.start(twist=hub.replying("/pulls", (None, {})))
        look = self.ends(home, "uncertain", proposal.PULL, day=6, note=NOTE,
                         words="no usable answer from GitHub to POST (TimeoutError)", writes=WRITES, hold=True)
        self.assertEqual((look["saved"]["step"], look["start"]["writes"]), ("branch", 5))
        # Held: nothing settles it but a person, and never as proposed.
        for call in (lambda: routine.clock_settle(home.home, home.id, pilot.at(6, "18:15")),
                     *(lambda one=one: home.release(6, one) for one in ("created", "reused", "noop", "local_only"))):
            with self.assertRaisesRegex(routine.Refused, "never settled as proposed"):
                call()
        with contextlib.redirect_stderr(io.StringIO()):
            asked = ["routine.py", "resolve", str(home.state_folder), home.id, pilot.slot(6), "created", "x"]
            self.assertEqual(routine.main(asked), 1)
        self.ends(home, "blocked", "an earlier slot is unresolved", day=7, line=None, level="no attempt", tokens=False)
        home.release(6)
        self.ends(home, "reused", f"{proposal.OPEN}: pull request 1", day=8, note=NOTE, tokens=True)

    def test_f_no_slot_of_a_proposal_is_a_good_day_of_the_proof(self):
        home = self.home()
        self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)
        home.push({"src/a.py": "fine\n"})
        self.ends(home, "noop", SAID["noop"], day=3)
        lines, whole = routine.proof(home.home, datetime.date(2026, 12, 2), home.revision, [home.id], pilot.at(3, "18:05"))
        self.assertFalse(whole)
        self.assertIn("0 of 7 complete", lines[-1])
        self.assertIn("writes 5 of -: not complete, created", lines[0])
        lines = routine.worth(home.home, SLUG, NAME, pilot.at(3, "18:05"))
        self.assertIn(f"level propose, revision {home.revision}: 2 attempts", lines)
        self.assertIn("  support: created 1, noop 1", lines)
        listed = routine.judge(home.home, SLUG, NAME, pilot.at(3, "18:05"))
        self.assertEqual(listed[-1], "0 still to judge")  # ends() took the note away
        home.push({"src/a.py": "bad abstain\n"})
        self.ends(home, "reused", f"{proposal.OPEN}: pull request 1", day=4, note=NOTE, tokens=True)
        listed = routine.judge(home.home, SLUG, NAME, pilot.at(4, "18:05"))
        self.assertEqual((len(listed), listed[0][12:]), (2, " - src/a.py: bad"))

    def test_h_what_is_known_stays_when_the_copy_or_the_ledger_fails_after_it(self):
        real, opens, how = fix.opened, open, OSError

        @contextlib.contextmanager
        def opened(*args):
            with real(*args) as run:
                yield run
            raise how("the copy stays")

        def broken(path, mode="r", *args, **more):
            if mode == "a":
                raise OSError("no ledger")
            return opens(path, mode, *args, **more)
        for text, state, reason, writes, without in (
                ("bad", "created", CREATED, WRITES, "created"),
                ("bad forbidden", "blocked", FORBIDDEN, (), "blocked"), ("fine", "noop", SAID["noop"], (), "failed"),
                ("bad abstain", "local_only", SAID["local_only"], (), "failed")):
            words = ABSTAINED if state == "local_only" else None
            for how in HOWS:
                with self.subTest(text, how=how), mock.patch.object(fix, "opened", opened):
                    home = self.home({"src/a.py": text + "\n"})
                    self.ends(home, state, reason, note=NOTE if "bad" in text else None, writes=writes, tokens="bad" in text,
                              words=words)
            with self.subTest(text, ledger="fails"), mock.patch.object(routine, "open", broken, create=True):
                home = self.home({"src/a.py": text + "\n"})
                self.ends(home, without, reason if without == state else SAID["failed"], line=None,
                          note=NOTE if "bad" in text else None, writes=writes, tokens="bad" in text, words=words)

        for how in HOWS:  # J4: what look said stays too
            with self.subTest("reused", how=how), mock.patch.object(fix, "opened", opened):
                home = self.home()
                home.start(hub.remote_pull(7, branch("x")))
                self.ends(home, "reused", f"{proposal.OPEN}: pull request 7", note=NOTE, tokens=True)
        with self.subTest("reused", ledger="fails"), mock.patch.object(routine, "open", broken, create=True):
            home = self.home()
            home.start(hub.remote_pull(7, branch("x")))
            self.ends(home, "failed", SAID["failed"], line=None, note=NOTE, tokens=True)

    def test_i_no_class_of_an_error_passes_for_a_gate(self):
        for how in HOWS:
            for where, note, tokens in (
                    ((suspension, "admit"), None, False), ((routine, "_gate"), None, False), ((fix, "opened"), None, False),
                    ((cleaner, "copy_commit"), None, False), ((fix, "look"), None, False), ((routine, "_token"), NOTE, False),
                    ((proposal, "look"), NOTE, False), ((fix, "propose"), NOTE, True)):
                home = self.home()
                with self.subTest(where[1], how=how), mock.patch.object(routine, "_credential", lambda home: HOMES), \
                        mock.patch.object(*where, side_effect=how("private words")):
                    self.ends(home, "failed", SAID["failed"], note=note, words="private words", tokens=tokens)

    def test_j_the_second_notes_name_is_taken(self):
        real = open

        def taken(path, mode="r", *args, **more):
            if mode == "x" and str(path).endswith(".abstained.txt"):
                raise FileExistsError
            return real(path, mode, *args, **more)
        both = {"src/a.py": "bad abstain\n", "src/b.py": "bad\n"}
        with mock.patch.object(routine, "open", taken, create=True):
            for name, files, state, reason, tokens in (
                    ("a change after an abstention", both, "blocked", routine.TAKEN, True),
                    ("only abstentions", {"src/a.py": "bad abstain\n"}, "blocked", routine.TAKEN, True),
                    ("the fixer failed", {"src/a.py": "bad exit\n"}, "blocked", routine.TAKEN, True),
                    ("a forbidden answer after an abstention", both | {"src/b.py": "bad forbidden\n"}, "blocked", FORBIDDEN,
                     True),
                    ("the detector refused", {"src/a.py": "refuse\n"}, "blocked", routine.TAKEN, False)):
                with self.subTest(name):
                    home = self.home(files)
                    note = "".join(f"{path}: bad\n" for path in files) if tokens else None
                    look = self.ends(home, state, reason, note=note, tokens=tokens)
                    self.assertEqual(look["suspended"] is not None, reason == FORBIDDEN)
            with self.subTest("a gate"):
                home = self.home()
                home.level(allow=None)
                self.ends(home, "blocked", routine.TAKEN, tokens=False)
            with self.subTest("an unknown history"):
                home = self.home()
                home.start(*[hub.remote_pull(n, branch(f"x{n}")) for n in (1, 2)])
                self.ends(home, "blocked", routine.TAKEN, note=NOTE, tokens=True)
            with self.subTest("only after the send"):  # the end is known, and its words are lost
                home = self.home()
                home.start(twist=hub.replying("/pulls", (None, {})))
                self.ends(home, "uncertain", proposal.PULL, note=NOTE, writes=WRITES, hold=True)

        def broken(path, mode="r", *args, **more):
            if mode == "x" and str(path).endswith(".abstained.txt"):
                raise OSError
            return real(path, mode, *args, **more)
        with mock.patch.object(routine, "open", broken, create=True):
            home = self.home(both | {"src/b.py": "bad forbidden\n"})
            look = self.ends(home, "blocked", FORBIDDEN, note=BOTH, tokens=True)
            self.assertEqual(look["suspended"]["cause"], "forbidden")
            self.ends(self.home(both), "failed", SAID["failed"], note=BOTH, tokens=True)
            self.ends(self.home({"src/a.py": "bad abstain\n"}), "failed", SAID["failed"], note=NOTE, tokens=True)
            home = self.home()
            home.level(allow=None)
            self.ends(home, "blocked", routine.GATED, tokens=False)  # a gate's refusal stays once known

    def resolves(self, home, day=2):
        """No caller settles this slot as sent, whatever it claims."""
        for one in ("created", "reused", "noop", "local_only"):
            for known_by in ("person", "reply", "text"):
                with self.subTest(one, known_by=known_by), \
                        self.assertRaisesRegex(routine.Refused, "never settled as proposed"):
                    routine.resolve(home.state_folder, home.id, pilot.slot(day), one, "manual", known_by)
        self.assertTrue(home.look(day)["slot"]["hold"])
        home.release(day)
        if home.look(day)["slot"]["level"] != routine.NO_RECORD:
            lines = routine.worth(home.home, SLUG, NAME, pilot.at(day, "18:05"))
            self.assertIn("settled by a person: 1", lines)
            self.assertFalse([line for line in lines if line.startswith("  support: ") and line != "  support: none"])

    @unittest.skipUnless(sweeping, "needs Python 3.12")
    def test_k_a_held_slot_ends_as_created_by_nobody(self):
        for where, reply in (("/pulls/1", lambda data: data | {"number": 2}), ("/pulls", (None, {}))):
            with self.subTest(where):
                home = self.home()
                home.start(twist=hub.replying(where, reply))
                self.ends(home, "uncertain", proposal.PULL, note=NOTE, words="GitHub", writes=WRITES, hold=True)
                self.resolves(home)
        save = routine._save

        def dies(folder, name, *args):
            if name.endswith(".attempts"):
                os.kill(os.getpid(), signal.SIGKILL)
            save(folder, name, *args)
        with self.subTest("killed before the attempt's row"):
            home = self.home()
            with mock.patch.object(routine, "_save", dies):
                self.assertEqual(sweeping.apart(lambda: home.run(2), home.out), ("killed",))
            self.assertEqual((home.look()["slot"]["state"], home.look()["slot"]["level"]), ("interrupted", "no attempt"))
            self.resolves(home)
        # The near miss, a slot at report that a kill leaves: with its own saved report it is released as today, whatever the
        # record of the attempt says.
        for left, text in (("no attempt", None), ("unreadable", "{"), ("propose twice", '"propose", "level": "report"'),
                           ("whole", "")):
            for report in ({"slot": pilot.slot(2), "expected": {}}, {"slot": pilot.slot(1), "expected": {}},
                           {"slot": pilot.slot(2), "proposal": {}}, None):
                with self.subTest(left, report=report):
                    home = self.home()
                    home.level("report")
                    with mock.patch.object(cleaner, "detect", lambda *_: os.kill(os.getpid(), signal.SIGKILL)):
                        sweeping.apart(lambda: home.run(2), home.out)
                    row = {"repo": f"github.com/{SLUG}", "level": "report", "version": home.revision, "evidence": True,
                           "simulated": False}
                    whole, file = json.dumps({pilot.slot(2): row}), home.state_folder / f"{home.id}.attempts"
                    if text is not None:
                        file.write_text(text if text == "{" else whole.replace('"report"', text or '"report"'))
                    if report:
                        (home.state_folder / f"{home.id}.report").write_text(json.dumps(report))
                    if left == "whole" or report and "expected" in report and report["slot"] == pilot.slot(2):
                        home.release(2, "created")
                    else:
                        self.resolves(home)

        with self.subTest("whole, and a report that is there and cannot be read"):
            home = self.home()
            home.level("report")
            with mock.patch.object(cleaner, "open_issue", lambda *_: os.kill(os.getpid(), signal.SIGKILL)):
                sweeping.apart(lambda: home.run(2), home.out)
            self.assertEqual(home.look()["slot"]["level"], "report")
            (home.state_folder / f"{home.id}.report").write_text("{")
            with self.assertRaisesRegex(routine.Refused, "never settled as proposed"):
                home.release(2, "created")
            home.release(2)

    @unittest.skipUnless(sweeping, "needs Python 3.12")
    def test_l_what_is_on_the_disk_decides_what_a_cut_leaves(self):
        save = routine._save

        def cut(ending, act):
            def call(folder, name, *args):
                save(folder, name, *args)
                if name.endswith(ending):
                    act()
            return mock.patch.object(routine, "_save", call)

        def flush():
            raise OSError("flush")
        with self.subTest("T23, an error after the rename"):
            home = self.home()
            with cut(".attempts", flush):
                self.ends(home, "failed", SAID["failed"], line=None, words="flush", tokens=False)
        with self.subTest("T25, a kill after the intent's rename"):
            home = self.home()
            with cut(".report", lambda: os.kill(os.getpid(), signal.SIGKILL)):
                self.assertEqual(sweeping.apart(lambda: home.run(2), home.out), ("killed",))
            home.release(2)
            self.assertIsNone(home.look()["start"]["writes"])
            self.ends(home, "created", CREATED, day=3, note=NOTE, writes=WRITES)
        with self.subTest("T26, the branch's request does not arrive; G1 again"):
            home, real = self.home(), hub.Connection.request

            def lost(connection, method, path, *args):
                if path.endswith("/git/refs"):
                    raise ConnectionError
                return real(connection, method, path, *args)
            with mock.patch.object(hub.Connection, "request", lost):
                look = self.ends(home, "uncertain", proposal.BRANCH, note=NOTE, words="GitHub", writes=WRITES[:3], hold=True)
            home.release(2)
            look = self.ends(home, "created", CREATED, day=3, note=NOTE, writes=WRITES)
            self.assertEqual(look["start"]["writes"], 5)
        with self.subTest("T26, the branch's reply is lost; G2"):
            home = self.home()
            home.start(twist=hub.replying("/git/refs", (None, {})))
            self.ends(home, "uncertain", proposal.BRANCH, note=NOTE, words="GitHub", writes=WRITES[:4], hold=True)
            home.release(2)
            home.twist = lambda rest, status, data: (status, data)
            look = self.ends(home, "created", CREATED, day=3, note=NOTE, writes=["/pulls"])
            self.assertEqual(look["start"]["writes"], 1)
        with self.subTest("T29, an error in closing the notes"):
            home, real = self.home(), routine._propose

            def then(*args):
                done = real(*args)
                self.enterContext(mock.patch.object(routine, "os", routines.Cut("close", "after", OSError)))
                return done
            with mock.patch.object(routine, "_propose", then):
                self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)

    def test_m_what_fails_between_the_gates_and_the_intent(self):
        home = self.home()
        home.level(more='inputs = ["github.pulls"]\n')
        with mock.patch.object(cleaner, "version", lambda: home.revision):
            (home.tool / "cleaners/look/cleaner.toml").write_text('inputs = ["github.pulls"]\n' + CARD)
            OPENED.clear()
            with mock.patch.object(cleaner, "collect", side_effect=OSError("private")):
                self.ends(home, "failed", SAID["failed"], words="could not be collected", tokens=False)
            (home.tool / "cleaners/look/cleaner.toml").write_text(CARD)
            with mock.patch.object(cleaner, "copy_commit", side_effect=OSError("private")):
                self.ends(home, "failed", SAID["failed"], day=3, words="private", tokens=False)
        self.assertEqual(OPENED, [])
        for day, (where, reply, words) in enumerate((
                ("", (404, {}), "status 404"), ("", (200, []), None),
                (f"/git/matching-refs/heads/{branch()}", (200, {}), "list of branches"),
                ("/git/ref/heads/main", (500, {}), "status 500")), 4):
            with self.subTest(where, reply=reply):
                home.start(twist=hub.replying(where, reply))
                self.ends(home, "failed", proposal.PREPARING, day=day, note=NOTE, words=words, tokens=True)
        home.start()
        for day, how in enumerate((OSError, cleaner.Undelivered), 8):
            with self.subTest(how=how), mock.patch.object(proposal, "prepare", side_effect=how("src/a.py: bad")):
                self.ends(home, "failed", proposal.PREPARING, day=day, note=NOTE, tokens=True,
                          words="src/a.py" if how != OSError else None)

    def test_n_no_word_of_a_local_error_is_in_the_slot(self):
        save = routine._save
        for number, (reason, state, writes) in enumerate((
                (proposal.UNSAVED, "blocked", ()), (proposal.BRANCH, "uncertain", WRITES[:4]),
                (proposal.PULL, "uncertain", WRITES)), 1):
            for how in (cleaner.Undelivered, OSError, RuntimeError):
                for files in ({"src/a.py": "bad\n"}, {"src/a.py": "bad abstain\n", "src/b.py": "bad\n"}):
                    count = []

                    def fails(folder, name, *args):
                        save(folder, name, *args)
                        if name.endswith(".report"):
                            count.append(name)
                            if len(count) == number:
                                raise how("src/a.py: bad")
                    with self.subTest(reason, how=how, files=len(files)), mock.patch.object(routine, "_save", fails):
                        home = self.home(files)
                        two = len(files) > 1
                        look = self.ends(home, state, reason, note=BOTH if two else NOTE, writes=writes, tokens=True,
                                         words=(ABSTAINED if two else "") + "src/a.py: bad\n", hold=state == "uncertain")
                        self.assertEqual(look["saved"] is None, number == 1)

        def before(folder, name, *args):
            if name.endswith(".report"):
                raise OSError("src/a.py: bad")
            save(folder, name, *args)
        with self.subTest("the intent, before its rename"), mock.patch.object(routine, "_save", before):
            self.ends(self.home(), "blocked", proposal.UNSAVED, note=NOTE, words="src/a.py: bad\n", tokens=True)
        with self.subTest("an error in cutting the reason"), mock.patch.object(routine, "QUOTE", ""):  # no separator raises
            home = self.home()
            home.start(twist=hub.replying("/pulls", (None, {})))
            self.ends(home, "uncertain", SAID["uncertain"], note=NOTE, writes=WRITES, hold=True)

    @unittest.skipUnless(sweeping, "needs Python 3.12")
    def test_o_a_kill_leaves_the_targets_text_in_a_temporary_folder_alone(self):
        home = self.home()
        with mock.patch.object(fix, "_start", lambda *_: os.kill(os.getpid(), signal.SIGKILL)):
            self.assertEqual(sweeping.apart(lambda: home.run(2), home.out), ("killed",))
        holds = {file.relative_to(home.state_folder).parts[0][:3] for file in home.state_folder.rglob("*")
                 if file.is_file() and b"bad" in file.read_bytes()}
        self.assertEqual(holds, {"tmp"})
        self.assertNotIn("src/", json.dumps([home.look()["slot"], home.look()["ledger"], home.look()["saved"]]))

    def test_p_a_protected_path_a_higher_ceiling_and_both_kinds_of_no(self):
        home = self.home()
        home.level(allow='["src/**"]\nprotected = ["SRC/a.py"]')
        self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)
        self.assertIn("This repository protects these of them:\n\n    src/a.py", home.read()["pulls"][0]["body"])
        for ceiling in ("merge-delayed", "merge-silent"):
            with self.subTest(ceiling):
                home = self.home()
                with mock.patch.object(cleaner, "version", lambda: home.revision):
                    (home.tool / "cleaners/look/cleaner.toml").write_text(CARD.replace('"propose"', f'"{ceiling}"'))
                    self.ends(home, "created", CREATED, note=NOTE, writes=WRITES)
        home = self.home({"src/a.py": "bad\n", "src/b.py": "bad abstain\n"})
        home.start(hub.remote_pull(1, branch(), "closed"))
        self.ends(home, "local_only", SAID["local_only"], note=BOTH, tokens=True,
                  words="src/b.py: bad\n    private: two candidates\n")

    def test_q_an_attempt_with_its_level_twice_is_credited_to_no_level(self):
        for text, state in (("bad", "created"), ("fine", "noop")):
            home = self.home({"src/a.py": text + "\n"})
            self.assertEqual(home.run(2)["state"], state)
            file = home.state_folder / f"{home.id}.attempts"
            whole = file.read_text()
            self.assertIn(f"  support: {state} 1", routine.worth(home.home, SLUG, NAME, pilot.at(2, "18:05")))
            for level in ("report", "shadow"):
                with self.subTest(state, level=level):
                    file.write_text(whole.replace('"level": "propose"', f'"level": "propose", "level": "{level}"'))
                    with self.assertRaises(routine.Refused) as refused:
                        routine.worth(home.home, SLUG, NAME, pilot.at(2, "18:05"))
                    self.assertEqual(f"{refused.exception}", routine.NO_RECORD)

    def test_g_the_notes_name_is_taken(self):
        home = self.home()
        real = open

        def taken(path, mode="r", *args, **more):
            if mode == "x":
                raise FileExistsError
            return real(path, mode, *args, **more)
        with mock.patch.object(routine, "open", taken, create=True):
            self.ends(home, "blocked", routine.TAKEN, tokens=False)
        # Before the exclusive open the same error says nothing about the name.
        real = routine._propose

        class Named(str):
            count = 0

            def replace(self, *args):  # called only for a note's name
                Named.count += 1
                if Named.count == number:
                    raise FileExistsError("injected")
                return str.replace(self, *args)

        def named(folder, id, root, name, slot, rules, clocked, *more):
            return real(folder, id, root, name, slot, rules, (*clocked[:2], Named(clocked[2])), *more)
        for number, note, words, tokens in ((1, None, "injected\n", False), (2, BOTH, None, True)):
            Named.count = 0
            with self.subTest("an error in the making of the name", note=number), mock.patch.object(routine, "_propose", named):
                home = self.home({"src/a.py": "bad abstain\n", "src/b.py": "bad\n"})
                self.ends(home, "failed", SAID["failed"], note=note, words=words, tokens=tokens)


class SlotSuspended(Base):
    """Table S in the real run."""

    def cut(self, name, side, how, number=1):
        return mock.patch.object(suspension, "os", routines.Cut(name, side, how, number))

    def killed(self, home, *patches, day=2):
        """The run dies there: held, nothing sent."""
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            self.assertEqual(sweeping.apart(lambda: home.run(day), home.out), ("killed",))
        look = home.look(day)
        self.assertEqual((look["slot"]["state"], look["slot"]["hold"], look["slot"]["level"], look["writes"], look["ledger"]),
                         ("interrupted", True, look["slot"]["level"], [], []))
        with self.assertRaises(routine.Refused):
            home.release(day, "created")
        with self.assertRaises(routine.Refused):
            routine.clock_settle(home.home, home.id, pilot.at(day, "18:15"))
        home.release(day)
        self.assertEqual(home.look(day)["start"]["writes"], 0)
        return look["suspended"] and look["suspended"]["cause"]

    def suspended(self, home, reason, day):
        """Blocked under the same rules, and lifted at report, at shadow."""
        self.ends(home, "blocked", reason, day=day, tokens=False)
        home.level("shadow")
        self.ends(home, "local_only", SAID["local_only"], day=day + 1, level="shadow", note=NOTE)
        self.assertIsNone(home.look(day + 1)["suspended"])

    def test_s1_to_s9(self):
        home = self.home({"src/a.py": "bad forbidden\n"})
        self.ends(home, "blocked", FORBIDDEN, note=NOTE, tokens=True)
        file, = (home.home / "suspended").iterdir()
        self.assertEqual((file.name, file.stat().st_mode & 0o777, file.parent.stat().st_mode & 0o777),
                         ("look,team,one.json", 0o600, 0o700))
        self.assertEqual(json.loads(file.read_text()), {"cause": "forbidden", "level": "propose", "time": pilot.slot(2),
                                                        "revision": home.revision, "rules": home.hash()})
        self.ends(home, "blocked", FORBIDDEN, day=3, tokens=False)
        home.level("report", pinned=False)
        self.ends(home, "blocked", routine.UNPINNED, day=4, line=None, level="no attempt", tokens=False)
        home.level("report", outputs="{ issue = 1, pr = 1 }")
        self.ends(home, "blocked", "invalid rules file", day=5, line=None, level="no attempt", tokens=False)
        home.level(outputs="{ pr = 2 }")
        self.ends(home, "blocked", FORBIDDEN, day=6, tokens=False)
        home.level("report")
        home.level()
        self.ends(home, "blocked", FORBIDDEN, day=7, tokens=False)
        home.level("shadow")
        self.ends(home, "local_only", SAID["local_only"], day=8, level="shadow", note=NOTE)
        home.level()
        home.push({"src/a.py": "bad\n"})
        self.ends(home, "created", CREATED, day=9, note=NOTE, writes=WRITES)
        file.write_text("{")
        for day, level in ((10, "propose"), (11, "shadow")):
            home.level(level)
            self.ends(home, "blocked", suspension.REASONS["unreadable"], day=day, level=level, tokens=False)

    def test_s10_s11_s13(self):
        home = self.home({"src/a.py": "bad forbidden\n"})
        self.ends(home, "blocked", FORBIDDEN, note=NOTE, tokens=True)
        routine.pause(home.state_folder, home.id)
        routine.resume(home.state_folder, home.id)
        self.ends(home, "blocked", FORBIDDEN, day=3, tokens=False)
        with self.cut("open", "before", FileNotFoundError):
            self.assertEqual(home.run(4)["reason"], FORBIDDEN)
        before = pilot.tree(home.home / "suspended"), pilot.tree(home.home / "tokens")
        routine.clock_remove(home.home, home.folder / "units", home.id, pilot.at(4, "19:00"))
        self.assertEqual((pilot.tree(home.home / "suspended"), pilot.tree(home.home / "tokens")), before)
        home.install(day=4)
        self.ends(home, "blocked", FORBIDDEN, day=5, tokens=False)
        routine.clock_remove(home.home, home.folder / "units", home.id, pilot.at(5, "19:00"))
        home.another()
        (home.folder / "github.com/team").mkdir()
        (home.folder / "github.com/team/ONE.git").symlink_to(home.repo)
        home.install(day=5, slug="team/ONE")
        self.ends(home, "blocked", FORBIDDEN, day=6, tokens=False)

    def test_two_pairs_each_with_its_own_credential_and_one_suspended(self):
        home = self.home({"src/a.py": "bad\n"}, names=("wide",))
        first = home.id
        home.push({}, home.rules() + home.rules(name="wide").partition("allow")[2].partition("\n")[2])
        home.pin()
        home.install(name="wide")
        home.credential("token-of-wide", name="wide")
        home.run(2)
        self.assertEqual({*home.requests.read_text().split()}, {"token-of-wide"})
        home.requests.write_text("")
        wide, home.id = home.id, first
        home.push({"src/a.py": "bad forbidden\n"})
        self.assertEqual(home.run(2)["state"], "blocked")
        self.assertEqual({*home.requests.read_text().split()}, {OWN})
        home.id = wide
        self.assertEqual((home.run(3)["state"], home.look(3)["suspended"]), ("reused", None))
        home.id = first
        self.assertEqual(home.run(3)["reason"], FORBIDDEN)

    def test_a_private_repository_is_fetched_with_the_homes_credential_and_then_a_gate_refuses(self):
        home, real, asked = self.home(), routine._copy_git, []

        def git(copy, lock, *args, **more):
            if args[0] == "fetch":
                asked.append(base64.b64decode(more["env"]["GIT_CONFIG_VALUE_0"].rpartition(" ")[2]).decode())
            return real(copy, lock, *args, **more)
        home.level(outputs="{}")
        OPENED.clear()
        with mock.patch.object(routine, "_copy_git", git):
            self.ends(home, "blocked", routine.NO_ALLOWANCE, tokens=False)
        self.assertEqual((asked, OPENED), ([f"x-access-token:{HOMES}"], []))

    def test_s15_s22_errors_around_the_mark(self):
        home = self.home()
        for day, (name, side) in enumerate((
                ("mkdir", "before"), ("mkdir", "after"), ("replace", "before"), ("replace", "after")), 2):
            with self.subTest(name, side=side), self.cut(name, side, OSError), \
                    mock.patch.object(fix, "_start", side_effect=AssertionError("a fixer")):
                look = self.ends(home, "failed", SAID["failed"], day=day, note=NOTE, words="injected", tokens=True)
                self.assertIsNone(look["suspended"])
        with self.cut("unlink", "before", OSError):
            self.assertIsNone(self.ends(home, "created", CREATED, day=6, note=NOTE, writes=WRITES)["suspended"])

    def test_a_pair_whose_record_would_have_too_long_a_name(self):
        """255 bytes is the longest that a file's name may have. The record has another name from there on, in every reader."""
        fits, long = "a" * 241, "a" * 242
        self.assertEqual(suspension.place("", fits, SLUG).name, f"{fits},team,one.json")
        home = self.home({"src/a.py": "fine\n"}, names=(long,))
        home.push({}, home.rules("shadow", name=long))
        home.install(name=long)
        (home.home / "suspended").mkdir()
        for day, level in enumerate(("shadow", "report"), 2):
            with self.subTest(level):
                home.push({}, home.rules(level, name=long))
                home.pin()
                self.ends(home, "noop", SAID["noop"], day=day, level=level)
        with self.subTest("a record of it"):
            file = suspension.place(home.home, long, SLUG)
            self.assertNotIn(file, (suspension.place(home.home, long + "a", SLUG), suspension.place(home.home, long, SLUG + "a")))
            suspension.mark(file, {"level": "report", "time": pilot.slot(3), "revision": home.revision, "rules": home.hash()})
            self.assertEqual(home.look(3)["suspended"]["cause"], "undecided")
            self.ends(home, "blocked", UNDECIDED, day=4, level="report")

    @unittest.skipUnless(sweeping, "needs Python 3.12")
    def test_s16_to_s19_s24_kills(self):
        def dies(*_):
            os.kill(os.getpid(), signal.SIGKILL)
        rows = {"s16": (("replace", "before", KILL), "bad", None), "s17 saved": (("replace", "after", KILL), "bad", UNDECIDED),
                "s17 allowed": (("unlink", "before", KILL), "bad", UNDECIDED),
                "s18": (("replace", "before", KILL, 2), "bad forbidden", UNDECIDED),
                "s19": (("replace", "after", KILL, 2), "bad forbidden", FORBIDDEN)}
        for row, (cut, text, reason) in rows.items():
            with self.subTest(row):
                home = self.home({"src/a.py": text + "\n"})
                cause = self.killed(home, self.cut(*cut))
                self.assertEqual(cause and suspension.REASONS[cause], reason)
                if reason:
                    self.suspended(home, reason, 3)
                else:
                    self.ends(home, "created", CREATED, day=3, note=NOTE, writes=WRITES)
        with self.subTest("s17, while the fixer runs"):
            home = self.home()
            self.assertEqual(self.killed(home, mock.patch.object(fix, "_start", dies)), "undecided")
            self.suspended(home, UNDECIDED, 3)
        with self.subTest("s24"):
            home, real, count = self.home({"src/a.py": "bad abstain\n", "src/b.py": "bad\n"}), fix._start, []
            self.assertEqual(self.killed(home, mock.patch.object(
                fix, "_start", lambda *args: count.append(1) or (dies() if len(count) == 2 else real(*args)))), "undecided")
            self.ends(home, "blocked", UNDECIDED, day=3, tokens=False)

    def test_s20_s21_s29(self):
        for side, reason in (("before", UNDECIDED), ("after", FORBIDDEN)):
            home = self.home({"src/a.py": "bad forbidden\n"})
            with self.cut("replace", side, OSError, 2):
                self.ends(home, "blocked", FORBIDDEN, note=NOTE, tokens=True)
            self.suspended(home, reason, 3)
        for how in (OSError, RuntimeError, fix.Failed, fix.Blocked, cleaner.Occupied):
            with self.subTest(how=how):
                home = self.home()
                with mock.patch.object(fix, "_answer", side_effect=how("private")):
                    look = self.ends(home, "failed", SAID["failed"], note=NOTE, words="private", tokens=True)
                self.assertEqual(look["suspended"]["cause"], "undecided")
        self.suspended(home, UNDECIDED, 3)

    @unittest.skipUnless(sweeping, "needs Python 3.12")
    def test_s25_to_s28_closing(self):
        for level in ("report", "shadow"):
            for side, how in (("before", OSError), ("after", OSError), ("before", RuntimeError), ("before", KILL),
                              ("after", KILL)):
                with self.subTest(level, side=side, how=how):
                    home = self.home({"src/a.py": "bad forbidden\n"})
                    self.ends(home, "blocked", FORBIDDEN, note=NOTE, tokens=True)
                    home.push({"src/a.py": "fine\n"})
                    home.level(level)
                    with self.cut("unlink", side, how), \
                            mock.patch.object(cleaner, "detect", side_effect=AssertionError("a detector")):
                        if how == KILL:
                            self.assertEqual(sweeping.apart(lambda: home.run(3), home.out), ("killed",))
                            self.assertEqual(home.look(3)["slot"]["state"], "interrupted")
                            closed = home.look(3)["suspended"] is None
                            home.release(3)
                        else:
                            home.run(3)
                            self.assertEqual((home.look(3)["slot"]["state"], home.look(3)["slot"]["hold"]), ("failed", False))
                            closed = home.look(3)["suspended"] is None
                    self.assertEqual(closed, side == "after")
                    self.ends(home, "noop", SAID["noop"], day=4, level=level)
                    self.assertIsNone(home.look(4)["suspended"])


class Wired(sweeping.Stage if sweeping else object):
    """One run at `propose` from where _attempt calls _propose, and then the next day's."""
    modules = (routine,)

    def __init__(self, files):
        self.home = Home(files)
        self.out = self.home.out
        self.kept = {file: file.read_bytes() for folder in (self.home.state_folder, self.home.tool / "runs")
                     for file in folder.iterdir()} | {self.home.file: self.home.file.read_bytes()}

    def begin(self, function, called):
        return (function, called) == ("routine._attempt", "_propose")

    def note(self):
        return self.home.writes(), any(path.endswith("/pulls/1") for _, path, _ in self.home.read()["log"]), self.stored()

    def stored(self):
        """Whether the slot's own end is saved."""
        with routine._state(self.home.state_folder) as folder, contextlib.closing(routine._load(folder)) as db:
            return bool(db.execute("SELECT 1 FROM slots WHERE slot = ? AND state != 'started'", (pilot.slot(2),)).fetchone())

    def reset(self):
        for folder in (self.home.state_folder, self.home.tool / "runs"):
            for file in folder.iterdir():
                shutil.rmtree(file) if file.is_dir() else file.unlink()
        shutil.rmtree(self.home.home / "suspended", ignore_errors=True)
        for file, data in self.kept.items():
            file.write_bytes(data)
            file.chmod(0o600)

    def act(self):
        return self.home.run(2)

    def facts(self, end):
        first = self.home.look(2) | {"read": self.note()[1]}
        if first["slot"]["hold"]:
            self.home.release(2)
        cause = first["suspended"] and first["suspended"]["cause"]
        then = sweeping.apart(lambda: self.home.run(3), self.home.folder / "out2")
        return end[0], first, cause, then, self.home.look(3)

    def close(self):
        self.home.close()


# The functions whose errors _propose takes itself, so none of them leaves the slot without an end.
OWN_CALLS = ("_propose", "note", "request", "record", "begun", "_home", "_of_pair", "_token", "github", "_save")


def right(good, call, before, how, first):
    """Whether this slot ended as T23 to T29 say. good is how it ends without a failure, and before what note told of it."""
    (writes, read, stored), slot, state = before, first["slot"], first["slot"]["state"]
    function = call[0].removeprefix("routine.")
    if state == "created" and not first["read"] or slot["reason"] == proposal.UNSAVED and first["saved"]:
        return False
    if how == KILL:
        return state == good if stored else state == good or state == "interrupted" and slot["hold"]
    if state == "interrupted":
        return slot["hold"] and function not in OWN_CALLS
    if (function, call[1], how) == ("_save", "unlink", FileNotFoundError) and state == good:
        return True  # it only says that no leftover is there
    if good == "blocked":  # a forbidden answer: blocked once it is judged, and before that nothing was tried
        return state == "failed" or state == "blocked" and first["suspended"]
    if not writes:
        return state in ("failed", good) or state == "blocked" and slot["reason"] == proposal.UNSAVED
    if "/git/refs" not in writes:  # from the call of the branch's request on, nobody knows
        return state == "failed" or writes[-1] == "/git/commits" and state == "uncertain" and slot["hold"]
    return state == "uncertain" and slot["hold"] or read and state == good


@unittest.skipUnless(sweeping, "the fault sweep needs Python 3.12")
class SlotSweep(unittest.TestCase):
    def test_an_error_or_a_kill_at_each_call_of_the_wiring(self):
        for good, files in (("created", {"src/a.py": "bad abstain\n", "src/b.py": "bad\n"}),
                            ("blocked", {"src/a.py": "bad forbidden\n"}), ("noop", {"src/a.py": "fine\n"}),
                            ("local_only", {"src/a.py": "bad abstain\n"})):
            with self.subTest(good):
                calls, whole, trials = sweeping.sweep(lambda: Wired(files))
                self.assertEqual(whole[1]["slot"]["state"], good)
                wrong = []
                for number, how, (_, first, cause, then, second) in trials:
                    call, before = calls[number]
                    fine = (right(good, call, before, how, first) and then[0] == "returned"
                            and max(first["pulls"], second["pulls"]) < 2)
                    if cause:  # the next run finds the mark or the record
                        fine = fine and second["slot"]["state"] == "blocked"
                    elif good == "created":
                        fine = fine and second["slot"]["state"] in ("created", "reused") and second["pulls"] == 1
                    if not fine:
                        wrong.append((number, call[:2], how, first["slot"], cause, before, second["slot"]["state"]))
                self.assertEqual("\n".join(map(str, wrong[:12])), "", len(wrong))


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
    def test_a_absent_empty_malformed(self):
        home = self.home()
        for day, text in enumerate((None, "", "two words", OWN + "\n", "x\0y"), 2):
            with self.subTest(text):
                home.credential(text)
                self.ends(home, "blocked", routine.NO_CREDENTIAL, day=day, note=NOTE, tokens=False)
        home.credential(None)
        home.own().mkdir()
        self.ends(home, "failed", SAID["failed"], day=7, note=NOTE, tokens=False, words="tokens")
        home.own().rmdir()
        home.credential(OWN)
        self.ends(home, "created", CREATED, day=8, note=NOTE, writes=WRITES)

    def test_b_a_pair_back_at_report_never_opens_it(self):
        home, sent = self.home(), []
        issue = {"number": 1, "id": 1, "node_id": "I", "state": "open", "title": "Cleaner look: findings",
                 "body": "The cleaner `look` found 1:\n\n    src/a.py: bad",
                 "url": f"https://api.github.com/repos/{SLUG}/issues/1",
                 "repository_url": f"https://api.github.com/repos/{SLUG}", "html_url": f"https://github.com/{SLUG}/issues/1"}

        def github(method, path, token, payload=None, went=None):
            sent.append((method, token))
            return [{"sha": home.base}] if "commits" in path else [issue]
        for day, level, state, asked in ((2, "report", "reused", [("GET", HOMES)] * 2), (3, "shadow", "local_only", [])):
            home.level(level)
            OPENED.clear()
            sent.clear()
            with self.subTest(level), mock.patch.object(cleaner, "github", github):
                self.ends(home, state, SAID[state], day=day, note=NOTE, level=level)
                self.assertEqual((OPENED, sent), ([], asked))
        self.assertTrue(home.own().exists())

    def test_c_neither_program_reaches_it_from_the_cage(self):
        home = self.home({"src/a.py": "bad look\n"})
        os.environ["GH_TOKEN"] = OWN
        real = home.run
        home.run = lambda day: real(day, caged=True)
        self.ends(home, "local_only", SAID["local_only"], note=NOTE, words="it found none in True", tokens=True)
        home = self.home({"src/a.py": "bad look\n"})  # the control: out of the cage it does find it
        self.ends(home, "local_only", SAID["local_only"], note=NOTE, words="it found a token", tokens=True)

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
        with routine._alone(home.home / "lock"):
            for args in ((home.home, SLUG, NAME), ("--remove", home.home, SLUG, NAME)):
                self.assertEqual(main(*args, text="another"), (1, f"{routine.HOME_BUSY}\n"))
        self.assertEqual(home.own().read_text(), OWN)
        for number in (1, 2):  # nor does one in a look, because the second look finds the file
            home.credential(OWN)
            home.own().with_name(home.own().name + ".new").write_text(OWN)
            with mock.patch.object(routine, "os", routines.Cut("stat", "before", FileNotFoundError, number)):
                self.assertEqual(main("--remove", home.home, SLUG, NAME), (0, ""))
            self.assertEqual(list(home.own().parent.iterdir()), [])
        home.credential(OWN)
        for _ in "again":
            self.assertEqual(main("--remove", home.home, SLUG, NAME), (0, ""))
        self.assertEqual(list(home.own().parent.iterdir()), [])


class Status(Base):
    def test_a_levels_and_a_suspended_pair(self):
        home = self.home({"src/a.py": "bad forbidden\n"})
        home.level("shadow")
        home.push({"src/a.py": "fine\n"})
        self.ends(home, "noop", SAID["noop"], day=2, level="shadow")
        home.push({"src/a.py": "bad forbidden\n"})
        home.level("propose")
        self.ends(home, "blocked", FORBIDDEN, day=3, note=NOTE, tokens=True)
        look = home.look(5)
        self.assertEqual(look["slot"]["level"], "no attempt")
        self.assertEqual({key: look["suspended"][key] for key in ("cause", "level", "time", "lifted_by", "reason")}, {
            "cause": "forbidden", "level": "propose", "time": pilot.slot(3), "reason": FORBIDDEN,
            "lifted_by": "a run under approved rules at the level shadow or report"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(routine, "_utc", pilot.at(5, "18:05")):
            self.assertEqual(routine.main(["routine.py", "status", os.path.relpath(home.state_folder)]), 0)
        pair, = json.loads(out.getvalue())
        self.assertEqual([slot["level"] for slot in pair["slots"]], ["shadow", "propose", "no attempt", "no attempt"])
        self.assertEqual(pair["suspended"]["cause"], "forbidden")
        file = suspension.place(home.home, NAME, SLUG)
        file.write_text("{")
        self.assertIn("you alone", home.look(5)["suspended"]["lifted_by"])
        (home.state_folder / f"{home.id}.attempts").write_text("{")
        self.assertEqual(home.look(5)["slot"]["level"], routine.NO_RECORD)

    def test_c_a_pair_whose_attempts_cannot_be_read_says_so_and_the_other_is_shown(self):
        home = self.home({"src/a.py": "fine\n"}, names=("wide",))
        first = home.id
        home.push({}, home.rules() + home.rules(name="wide").partition("allow")[2].partition("\n")[2])
        home.pin()
        home.install(name="wide")
        wide, home.id = home.id, first
        for id in (first, wide):
            home.id = id
            self.assertEqual(home.run(2)["state"], "noop")
        home.id = first
        file = home.state_folder / f"{first}.attempts"
        whole, real = file.read_text(), os.stat

        def levels():
            shown = routine.overview(home.state_folder, pilot.at(2, "18:05"))
            return {pair["id"]: pair["slots"][0]["level"] for pair in shown}
        self.assertEqual(levels(), {first: "propose", wide: "propose"})
        file.write_text(whole.replace('"level": "propose"', '"level": "propose", "level": "shadow"'))
        self.assertEqual(levels(), {first: routine.NO_RECORD, wide: "propose"})
        self.assertEqual(home.run(3)["reason"], routine.NO_RECORD)  # the run and `status` read it alike
        file.write_text("{")
        self.assertEqual((levels(), home.run(4)["reason"]), ({first: routine.NO_RECORD, wide: "propose"}, routine.NO_RECORD))
        file.write_text(whole)

        def failing(how):
            def stat(path, *args, **more):
                if path == file.name:
                    raise how("src/a.py: bad")
                return real(path, *args, **more)
            return mock.patch.object(os, "stat", stat)
        for day, how in enumerate((PermissionError, RuntimeError), 5):
            with self.subTest(how=how):
                with failing(how):
                    self.assertEqual(levels(), {first: routine.NO_RECORD, wide: "propose"})
                self.assertEqual(home.run(day)["state"], "noop")  # it says nothing about the next run
        with self.subTest("a refusal in the run itself"):
            with failing(routine.Refused):
                done = home.run(7)
            self.assertEqual((done["state"], done["reason"]), ("blocked", routine.NO_RECORD))
            self.ends(home, "blocked", routine.NO_RECORD, day=7, line=None, level="no attempt", tokens=False, run=False)
        for day, how in enumerate((PermissionError, RuntimeError), 8):
            with self.subTest("in the run itself", how=how):
                with failing(how), self.assertRaises(how):
                    home.run(day)
                look = home.look(day)
                self.assertEqual((look["slot"]["state"], look["slot"]["hold"], look["slot"]["level"], look["writes"]),
                                 ("interrupted", True, "no attempt", []))
                home.release(day)

    def test_b_a_live_run_is_no_suspension(self):
        home = self.home()
        seen, real = [], fix._start

        def start(*args):
            seen.append(routine.overview(home.state_folder, pilot.at(2, "18:01"))[0])
            return real(*args)
        with mock.patch.object(fix, "_start", start):
            home.run(2)
        slot = seen[0]["slots"][0]
        self.assertEqual((seen[0]["suspended"], slot["state"], slot["level"]), (None, "running", "propose"))
        with self.subTest("it began after the first look"):
            home, status = self.home(), routine.status
            looks = [status(home.state_folder, pilot.at(2, "18:01"))]
            with mock.patch.object(fix, "_start", start), \
                    mock.patch.object(routine, "status", lambda *args: looks.pop() if looks else status(*args)):
                home.run(2)
            self.assertEqual((seen[1]["suspended"], seen[1]["slots"][0]["state"]), (None, "running"))
        with self.subTest("of a pair that a record suspends"):
            home, admit = self.home({"src/a.py": "bad forbidden\n"}), suspension.admit
            home.run(2)

            def asked(*args):
                seen.append(routine.overview(home.state_folder, pilot.at(3, "18:01"))[0])
                return admit(*args)
            with mock.patch.object(suspension, "admit", asked):
                home.run(3)
            held = seen[2]["suspended"] or {}
            self.assertEqual((held.get("cause"), seen[2]["slots"][1]["state"]), ("forbidden", "running"))


if __name__ == "__main__":
    unittest.main()
