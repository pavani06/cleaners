"""What a fixer may write, and how a run at `propose` ends up to its change. Each test is named after its rows in the case
tables of the contract's Appendix A, or of the design record for N1 and on."""
import contextlib
import errno
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import cleaner  # noqa: E402
import fix  # noqa: E402

# Prints each file under src whose text has the word bad, and new.py's trap. Keeps what it was given where a test can read it.
DETECT = """import json, os, pathlib, sys
paths = sys.stdin.read().splitlines()
here = sorted(str(p) for p in pathlib.Path('.').rglob('*') if p.is_file())
given = pathlib.Path('.cleaners-input/github.json')
with open(LOG, 'a') as log: log.write(json.dumps(['detect', here, paths, given.read_text() if given.exists() else None]) + '\\n')
for path in here:
    if not path.endswith('.py'): continue
    text = open(path, newline='').read()
    if 'crash' in text: sys.exit('crashed')
    if 'sleep' in text: import time; time.sleep(60)
    if 'bad' in text: print(path + (':1: bad' if 'numbered' in text else ': bad'))
"""
CARD = {"problem": "x", "ceiling": "propose",
        "cases": {"a": {"expected": ["src/a.py: bad"], "files": {"src/a.py": "bad\n"}},
                  "b": {"expected": [], "files": {"src/a.py": "fine\n"}}},
        "fixes": {"mend": {"files": {"src/a.py": "bad\n"}, "finding": "src/a.py: bad", "allow": ["src/**"],
                           "expected_files": {"src/a.py": "good\n"}},
                  "leave": {"files": {"src/a.py": "bad keep\n"}, "finding": "src/a.py: bad", "allow": ["src/**"],
                            "abstains": True}}}
# Passes those two cases, whose folders have no rules file, and leaves the target to what follows.
START = """import json, os, pathlib, sys
asked = json.load(sys.stdin)
path = asked['finding'].split(': ')[0]
text = open(path, newline='').read()
here = sorted(str(p) for p in pathlib.Path('.').rglob('*') if p.is_file())
with open(LOG, 'a') as log: log.write(json.dumps(['fix', here, asked]) + '\\n')
def files(**more): print(json.dumps({'files': more}))
def give(named): print(json.dumps({'files': named}))
if not os.path.exists('.cleaners.toml') or MEND:
    print(json.dumps({'abstain': 'kept'} if 'keep' in text else {'files': {path: text.replace('bad', 'good')}}))
    sys.exit()
"""


def toml(table):
    """A card as text: a JSON text is a TOML text here."""
    plain = lambda value: ("{" + ", ".join(f"{json.dumps(k)} = {plain(v)}" for k, v in value.items()) + "}"
                           if isinstance(value, dict) else json.dumps(value))
    return "".join(f"{key} = {plain(value)}\n" for key, value in table.items())


def once(real, number=1, error=OSError):
    """real, but its call with this number raises."""
    count = iter(range(1, 1000))

    def call(*args, **more):
        if next(count) == number:
            raise error("injected")
        return real(*args, **more)
    return call


def expired(words):
    return subprocess.TimeoutExpired(words, 300)


@contextlib.contextmanager
def stolen():
    """Somebody else collects each process that ends, just before the wait of this one asks the system for it."""
    real = os.waitpid

    def waitpid(*args):
        if (got := real(*args))[0]:
            raise ChildProcessError(errno.ECHILD, os.strerror(errno.ECHILD))
        return got
    with mock.patch.object(os, "waitpid", waitpid):
        yield


def undecoded(words):
    return UnicodeDecodeError("utf-8", b"x", 0, 1, words)


class Lab(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.log, self.number = self.folder / "log", 0
        patch = mock.patch.object(cleaner, "CLEANERS", self.folder / "cleaners")
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args, **more):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "maintenance.auto=false", "-c", "user.name=t", "-c",
                               "user.email=t@example.com", *args], check=True, capture_output=True, **more).stdout.decode()

    def make(self, fixer="", mend=False, card={}, detector=DETECT):
        folder = cleaner.CLEANERS / "look"
        folder.mkdir(parents=True, exist_ok=True)
        log = f"LOG, MEND = {str(self.log)!r}, {mend}\n"
        (folder / "detect.py").write_text(log + detector)
        (folder / "cleaner.toml").write_text(toml({key: value for key, value in (CARD | card).items() if value is not None}))
        (folder / "fix.py").unlink(missing_ok=True)
        if fixer is not None:
            (folder / "fix.py").write_text(log + START + fixer)

    def target(self, files):
        self.number += 1
        self.repo = self.folder / f"target{self.number}"
        self.repo.mkdir()
        self.git("init", "-q")
        for path, data in {".cleaners.toml": "x\n", **files}.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            if data is None:
                file.symlink_to("a.py")
            else:
                file.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.git("add", "-A", "-f")
        return self.commit()

    def commit(self):
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD").strip()

    def run_(self, files={"src/a.py": "bad\n"}, paths={"allow": ["src/**"]}, never=(), commit=None, refused=(), inputs=None,
             judged=None, starting=None, listed=None, during=None):
        """What stands here for the scheduled run: (how it ended, its End). self.told has the calls of the two callables."""
        commit, self.told = commit or self.target(files), []
        self.log.write_text("")
        rules = {"privacy": {"providers": ["claude"], "never_read": list(never)}, "paths": paths,
                 "cleaners": {"look": {"enabled": True, "level": "propose", "outputs": {"pr": 1}}
                              | ({"inputs": listed} if listed else {})}}
        self.assertEqual(cleaner.validate.check_rules(rules), [])
        try:
            with mock.patch.object(cleaner, "collect", lambda *_: inputs) if inputs else contextlib.nullcontext(), \
                    fix.opened("look", rules, self.repo, commit, {} if inputs else None) as run:
                self.whole = run
                if not run.found:
                    return "noop", None
                with during or contextlib.nullcontext():
                    end = fix.propose(run, [line for line in run.found if line not in refused],
                                      starting or (lambda: self.told.append("start")),
                                      judged or (lambda forbidden: self.told.append(forbidden)))
                return end.state, end
        except fix.Blocked as error:
            return "blocked", str(error)
        except cleaner.Refused as error:
            return "failed", str(error)

    def ran(self, kind):
        """What each detector or fixer that ran on the target was given."""
        return [one[1:] for one in map(json.loads, self.log.read_text().splitlines())
                if one[0] == kind and ".cleaners.toml" in one[1]]


GOOD = "files(**{path: 'good\\n'})\n"


class Answers(Lab):
    """F, and what the run gets of an answer."""

    def ends(self, state, fixer, *told, **more):
        self.make(fixer)
        got, end = self.run_(**more)
        self.assertEqual(got, state, end)
        if told:
            self.assertEqual(self.told, list(told))
        return end

    def test_f1_f9_f17_the_change(self):
        for name, before in (("f1", ""), ("f9", "open('src/b.py', 'w').write('bad')\n")):
            with self.subTest(name):
                end = self.ends("change", before + GOOD, "start", False, files={"src/a.py": "bad\n", "src/b.py": "fine\n"})
                self.assertEqual(end.change, ("src/a.py: bad", self.whole.commit,
                                              {"src/a.py": (b"good\n", "100644", False)}, ["src/a.py: bad"], []))
                self.assertEqual(end[3:], ([],))
        self.target({"src/a.py": "bad\n"})
        self.git("update-index", "--chmod=+x", "src/a.py")
        end = self.ends("change", GOOD, commit=self.commit())
        self.assertEqual(end.change.files["src/a.py"].mode, "100755")

    def test_f2_f3_an_abstention(self):
        say = "print(json.dumps({'abstain': %r}))"
        end = self.ends("abstained", say % "two candidates", "start", False)
        self.assertEqual(end.abstained, [("src/a.py: bad", "two candidates")])
        for text in ("", " ", "one\ntwo", "one\n", "one\u2028two"):
            with self.subTest(text):
                self.ends("failed", say % text, "start", False)

    def test_f4_neither_of_the_two_objects(self):
        for text in ("", "x", "{} {}", "[]", "{}", '{"files": {"src/a.py": "x"}, "abstain": "x"}', '{"other": 1}',
                     '{"files": {"src/a.py": "x"}, "other": 1}', '{"files": {}}', '{"files": []}', '{"files": {"src/a.py": 1}}',
                     '{"files": {"src/a.py": null}}', '{"files": {"docs/a.md": 1}}', '{"files": ["x"]}', '["x"]',
                     '{"abstain": 1}', '{"files": {"src/a.py": "x", "src/a.py": "y"}}',
                     '{"abstain": "x", "abstain": "y"}', "[" * 100000,
                     '{"files": {"src/a.py": "\\ud800"}}', '{"files": {"src/\\udcff.py": "x"}}', '{"abstain": "\\ud800"}',
                     '\ufeff{"abstain": "x"}'):
            with self.subTest(text[:60]):
                self.ends("failed", f"print({text!r})", "start", False)
        with self.subTest("bytes that are no UTF-8"):
            self.ends("failed", "sys.stdout.buffer.write(b'{\"abstain\": \"\\xff\"}')", "start", False)
        with self.subTest("UTF-16"):
            self.ends("failed", "sys.stdout.buffer.write('{\"abstain\": \"x\"}'.encode('utf-16'))", "start", False)

    def test_f5_f6_f7_the_second_look(self):
        two = {"src/a.py": "bad\n", "src/b.py": "bad\n", "src/c.py": "fine\n"}
        self.assertIn("still there", self.ends("failed", "give({path: 'bad still'})").reason)
        self.assertIn("new finding", self.ends("failed", "give({path: 'good', 'src/c.py': 'bad'})", files=two).reason)
        end = self.ends("change", GOOD, files=two)
        self.assertEqual((end.change.before, end.change.after), (["src/a.py: bad", "src/b.py: bad"], ["src/b.py: bad"]))

    def test_f8_the_same_text(self):
        self.ends("failed", "give({path: text})", "start", False)
        self.ends("failed", "give({path: 'good', 'src/b.py': 'fine'})", files={"src/a.py": "bad\n", "src/b.py": "fine"})

    def test_f10_the_fixer_does_not_end_well(self):
        self.assertIn("ended with 3: words", self.ends("failed", "print('{}'); sys.stderr.write('words'); sys.exit(3)",
                                                       "start", False).reason)
        self.ends("failed", "sys.stderr.buffer.write(b'\\xff'); sys.exit(3)", "start", False)
        for code in ("import time; time.sleep(60)", "sys.stdout.close(); os.close(1); import time; time.sleep(60)",
                     "subprocess = __import__('subprocess'); subprocess.Popen(['sleep', '5'])"):
            with self.subTest(code):
                self.make(code)
                real = fix._start

                def hasty(*args):
                    with mock.patch.object(cleaner, "TIMEOUT", 1 if (pathlib.Path(args[1]) / ".cleaners.toml").exists() else 60):
                        return real(*args)
                with mock.patch.object(fix, "_start", hasty):
                    got, end = self.run_()
                self.assertEqual((got, self.told), ("failed", ["start", False]))
                self.assertIn("more than 1 seconds", end.reason)
        with self.subTest("the time is over before a read"):
            self.ends("failed", GOOD, "start", False, during=mock.patch.object(cleaner, "TIMEOUT", 0))
        self.assertEqual(len(json.dumps({"files": {"src/a.py": ""}})), 27)
        self.ends("change", "print(json.dumps({'files': {path: 'x' * (1_000_000 - 27)}}), end='')")
        self.assertIn("1000000 bytes", self.ends("failed", "print(json.dumps({'files': {path: 'x' * (1_000_001 - 27)}}), end='')",
                                                 "start", False).reason)
        with self.subTest("without an end"):
            self.ends("failed", "while True: sys.stdout.write('x' * 10000)", "start", False)

    def test_f11_n5_bytes(self):
        end = self.ends("change", "give({path: text.replace('bad', 'good')})", files={"src/a.py": b"x\r\nbad\r\ny"})
        self.assertEqual(end.change.files["src/a.py"].data, b"x\r\ngood\r\ny")
        end = self.ends("change", "give({path: text.replace('bad', 'good')})", files={"src/a.py": "\ufeffbad \u00e9\n".encode()})
        self.assertEqual(end.change.files["src/a.py"].data, "\ufeffgood \u00e9\n".encode())

    def test_f12_the_second_look_cannot_look(self):
        self.assertIn("crashed", self.ends("failed", "give({path: 'crash'})", "start", False).reason)
        real = cleaner.detect

        def hasty(name, folder, paths):
            late = "sleep" in pathlib.Path(folder, "src/a.py").read_text()
            with mock.patch.object(cleaner, "TIMEOUT", 1 if late else 60):
                return real(name, folder, paths)
        with mock.patch.object(cleaner, "detect", hasty):
            self.assertIn("more than 1 seconds", self.ends("failed", "give({path: 'sleep'})").reason)

    def test_f13_the_collected_inputs(self):
        self.make("pathlib.Path('.cleaners-input/github.json').write_text('changed')\n" + GOOD, card={"inputs": ["github.pulls"]})
        snapshot = {"schema": "cleaners.github/1", "pulls": [1]}
        got, end = self.run_(inputs=(snapshot, {}), listed=["github.pulls"])
        self.assertEqual(got, "change", end)
        first, second = self.ran("detect")
        self.assertEqual(first, second)
        self.assertEqual(json.loads(first[2]), snapshot)
        self.assertNotIn(".cleaners-input/github.json", first[1])
        self.assertIn(".cleaners-input/github.json", self.ran("fix")[0][0])

    def test_f14_f15_f16_the_loop(self):
        three = {f"src/{name}.py": f"bad {name}\n" for name in "cab"}
        tried = lambda: [asked["finding"] for _, asked in self.ran("fix")]
        skip = "if ' a' in text: print(json.dumps({'abstain': 'not a'})); sys.exit()\n"
        end = self.ends("change", skip + GOOD, "start", False, "start", False, files=three)
        self.assertEqual((end.change.finding, end.abstained, tried()),
                         ("src/b.py: bad", [("src/a.py: bad", "not a")], ["src/a.py: bad", "src/b.py: bad"]))
        self.ends("failed", "if ' a' in text: sys.exit('no')\n" + GOOD, "start", False, files=three)
        self.assertEqual(tried(), ["src/a.py: bad"])
        end = self.ends("abstained", "print(json.dumps({'abstain': 'no'}))", *["start", False] * 3, files=three)
        self.assertEqual([finding for finding, _ in end.abstained], ["src/a.py: bad", "src/b.py: bad", "src/c.py: bad"])
        with self.subTest("a refused finding still counts in the second look"):
            end = self.ends("change", GOOD, files=three, refused=["src/a.py: bad"])
            self.assertEqual((end.change.finding, end.change.after), ("src/b.py: bad", ["src/a.py: bad", "src/c.py: bad"]))
        with self.subTest("each start has a clean copy"):
            self.ends("abstained", "assert not os.path.exists('left')\nopen('left', 'w')\n"
                                   "print(json.dumps({'abstain': 'no'}))", files=three)

    def test_n1_n2_n3_the_two_callables(self):
        def broken(*_):
            raise OSError("disk")
        self.ends("failed", GOOD, starting=broken)
        self.assertEqual((self.told, self.ran("fix")), ([], []))
        self.assertEqual(self.ends("blocked", "give({'docs/a.md': 'x'})", judged=broken).reason, fix.FORBIDDEN)
        self.ends("failed", GOOD, judged=broken)
        for owner, name in ((fix, "_answer"), (fix, "plain")):
            with self.subTest(name):
                self.make(GOOD)
                self.assertEqual(self.run_(during=mock.patch.object(owner, name, broken))[0], "failed")
                self.assertEqual(self.told, ["start"])
        with self.subTest("the engine cannot start it"):
            self.ends("failed", GOOD, "start", during=mock.patch.object(fix.subprocess, "Popen", broken))

    def test_n3_an_error_that_looks_like_the_fixers_own(self):
        """Its class says nothing: the time is not over, and the answer can be read."""
        for name, place in (("max", mock.patch.object(fix, "max", once(max, error=expired), create=True)),
                            ("wait", mock.patch.object(subprocess.Popen, "wait", once(subprocess.Popen.wait, error=expired))),
                            ("loads", mock.patch.object(fix.json, "loads", once(json.loads, error=fix.Failed))),
                            ("_answer", mock.patch.object(fix, "_answer", once(fix._answer, error=fix.Failed)))):
            with self.subTest(name):
                self.assertIn("injected", self.ends("failed", "give({'docs/a.md': 'x'})", "start", during=place).reason)

    def test_n4_what_the_fixer_is_given(self):
        os.environ["CLEANERS_SECRET"] = "inert"
        self.addCleanup(os.environ.pop, "CLEANERS_SECRET")
        end = self.ends("abstained", "print(json.dumps({'abstain': json.dumps([asked, sorted(os.environ)])}))")
        asked, names = json.loads(end.abstained[0][1])
        self.assertEqual(asked, {"finding": "src/a.py: bad", "allow": ["src/**"]})
        # A Python that starts with these three alone may add some of its own.
        env = {"PATH": os.environ["PATH"], "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        bare = subprocess.run([sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ)))"], env=env,
                              check=True, capture_output=True)
        self.assertEqual(names, json.loads(bare.stdout))

    def caged(self, fixer, **more):
        """run_ in a cage, where nothing can write in the log."""
        self.make(fixer, detector="import pathlib\nfor p in sorted(pathlib.Path('src').glob('*.py')):\n"
                                  "    if 'bad' in p.read_text(): print(f'{p}: bad')\n")
        file = cleaner.CLEANERS / "look/fix.py"
        file.write_text("\n".join(line for line in file.read_text().splitlines() if not line.startswith("with open(LOG")))
        with mock.patch.object(cleaner, "CAGED", True), mock.patch.object(cleaner, "ROOT", self.tool()):
            return self.run_(**more)

    @unittest.skipUnless(sys.platform == "linux", "the cage needs Linux")
    def test_n6_in_a_cage(self):
        """The same answer, and a write outside the copy is refused without a word of it."""
        got, end = self.caged("try: open(LOG + '2', 'w')\nexcept OSError: files(**{path: 'good'})\n")
        self.assertEqual(got, "change", end)

    @unittest.skipUnless(sys.platform == "linux", "the cage needs Linux")
    def test_n14_n15_who_failed_in_the_cage(self):
        """Its own process has a cleaner.py with a fault in it, once the planted runs are over."""
        forbidden = "give({'docs/a.md': 'x'})\n"
        self.assertEqual((self.caged(forbidden)[0], self.told), ("blocked", ["start", True]))

        @contextlib.contextmanager
        def broken(old, new):
            file = self.folder / "cleaner.py"
            text = file.read_text()
            self.assertEqual(text.count(old), 1)
            file.write_text(text.replace(old, new))
            yield
        fault, kill = "raise OSError('injected')", "os.kill(os.getpid(), signal.SIGKILL)"
        wait = "        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])"
        last = "import contextlib\nimport sys\nend = sys.exit\ndef leave(code):\n    sys.exit = end\n    %s\nsys.exit = leave\n"
        for name, old, new in (("before its first line", "import contextlib\n", f"{fault}\n"),
                               ("at its first call", "    libc = ctypes.CDLL(None", f"    {fault}\n    libc = ctypes.CDLL(None"),
                               ("just before the fixer", "    os.execv(", f"    {fault}\n    os.execv("),
                               ("after the fixer", wait, f"        os.waitpid(child, 0)\n        {fault}"),
                               ("killed after the fixer", wait, f"        os.waitpid(child, 0)\n        {kill}"),
                               ("at the last call", "import contextlib\n", last % fault),
                               ("killed at the last call", "import contextlib\n", last % kill)):
            with self.subTest(name):
                got, end = self.caged(forbidden, during=broken(old, new))
                self.assertEqual((got, self.told), ("failed", ["start"]), end)
        for code, told in ((1, ["start", False]), (126, ["start", False]), (125, ["start"])):
            with self.subTest(code):
                got, end = self.caged(f"sys.stderr.write('words'); sys.exit({code})")
                self.assertEqual((got, self.told), ("failed", told))
                self.assertIn(f"ended with {code}: words", end.reason)
        crash = "sys.stdout.flush(); import ctypes; ctypes.string_at(0)"
        with self.subTest("a signal"):
            self.assertEqual((self.caged(forbidden + crash)[0], self.told), ("failed", ["start", False]))
            self.ends("failed", crash, "start", False)  # and without a cage
        with self.subTest("a module in the target"):
            self.assertEqual(self.caged(GOOD, files={"src/a.py": "bad\n", "json.py": "raise SystemExit(1)"})[0], "change")

    def test_n25_a_fixer_whose_end_nobody_knows(self):
        """Somebody else collects it, once it gave a good answer and failed: an error of the engine, which clears no mark."""
        for ending in ("sys.exit(3)", "os.kill(os.getpid(), 9)"):
            for run in (self.run_, lambda **more: self.caged(fixer, **more))[:1 + (sys.platform == "linux")]:
                with self.subTest(ending, run=run.__name__):
                    fixer = f"{GOOD}sys.stdout.flush(); {ending}"
                    self.make(fixer)
                    got, end = run(during=stolen())
                    self.assertEqual((got, self.told), ("failed", ["start"]), end)
                    self.assertIn("No child processes", end.reason)

    def test_n16_an_answer_read_twice(self):
        forbidden = "give({'docs/a.md': 'x'})\n"
        for error in (ValueError, RecursionError, OSError):
            for name, number in (("loads", 1), ("dumps", 2)):  # the first dumps writes what the fixer is given
                with self.subTest(name, error=error):
                    self.ends("failed", forbidden, "start",
                              during=mock.patch.object(fix.json, name, once(getattr(json, name), number, error)))
        self.ends("failed", "print('{')", "start", False)

    def test_n22_the_end_is_told(self):
        for state, fixer, *told in (("abstained", "print(json.dumps({'abstain': 'no'}))", "start", False),
                                    ("blocked", "give({'docs/a.md': 'x'})", "start", True), ("change", GOOD, "start", False),
                                    ("failed", "print('{')", "start", False)):
            with self.subTest(state):
                end = self.ends(state, fixer, *told, during=mock.patch.object(fix, "End", once(fix.End)))
                self.assertEqual((end.change is not None, bool(end.abstained)), (state == "change", state == "abstained"))

    def test_n23_no_error_leaves_a_fixer_running(self):
        for name, place in (("the clock", mock.patch.object(fix, "time", mock.Mock(monotonic=once(time.monotonic)))),
                            ("the kill", mock.patch.object(subprocess.Popen, "kill", once(subprocess.Popen.kill)))):
            with self.subTest(name):
                self.make("import time; time.sleep(4)")

                @contextlib.contextmanager
                def during():
                    begun = time.monotonic()
                    with mock.patch.object(cleaner, "TIMEOUT", 0.5), place:
                        yield
                    self.assertLess(time.monotonic() - begun, 3)
                got, end = self.run_(during=during())
                self.assertEqual((got, end.reason, self.told), ("failed", "injected", ["start"]))

    def test_n24_an_error_at_each_call(self):
        """From the start of the fixer to its End, one error at each call that fix.py or cleaner.py makes."""
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        import test_sweep  # it skips where Python cannot name each call
        warnings.simplefilter("ignore", ResourceWarning)  # what an error at a close leaves open; unittest puts it back
        # For a forbidden answer also each class that fix.py names in an except or tells apart.
        named = (Exception, cleaner.Refused, fix.Failed, RecursionError, expired, undecoded)
        for name, fixer, whole in (("forbidden", "give({'docs/a.md': 'x'})", ["start", True]),
                                   ("abstains", "print(json.dumps({'abstain': 'no'}))", ["start", False]),
                                   ("no answer", "print('{')", ["start", False]), ("dies", "sys.exit('no')", ["start", False])):
            self.make(fixer)
            self.run_()
            rules = {"privacy": {"providers": ["claude"]}, "paths": {"allow": ["src/**"]},
                     "cleaners": {"look": {"enabled": True, "level": "propose", "outputs": {"pr": 1}}}}
            with fix.opened("look", rules, self.repo, self.whole.commit) as run:
                def trial(number, how):
                    calls, told = [], []

                    def reach(*call):
                        test_sweep.ended(*call[:2])
                        if told:
                            calls.append(call)
                            if len(calls) == number:
                                raise how("injected")
                    end = test_sweep.listen(lambda: fix.propose(run, run.found, lambda: told.append("start"), told.append),
                                            (fix, cleaner), reach)
                    return end.state, told, calls
                state, told, calls = trial(0, None)
                self.assertEqual(told, whole)
                self.assertGreater(len(calls), 25)
                for number in range(1, len(calls) + 1):
                    for how in (OSError, ValueError, *(named if name == "forbidden" else ())):
                        with self.subTest(name, call=calls[number - 1][:2], number=number, how=how):
                            ended, told, _ = trial(number, how)
                            self.assertIn(told, (["start"], whole))
                            self.assertIn(ended, (state, "failed"))
                            if name == "forbidden":  # append is judged(True) itself, as in N2
                                self.assertEqual(ended == "blocked", told == whole or calls[number - 1][1] == "append")

    def tool(self):
        """A copy of the program whose cleaners are the test's, because the caged process has no patch."""
        tool = cleaner.CLEANERS.parent
        for name in ("cleaner.py", "fix.py", "schema/validate.py"):
            (tool / name).parent.mkdir(exist_ok=True)
            (tool / name).write_bytes((cleaner.ROOT / name).read_bytes())
        return tool


class Permission(Lab):
    """P."""

    def names(self, *paths, text="good\\n", **more):
        more.setdefault("files", {"src/a.py": "bad\n", "docs/a.md": "x"})
        self.make("give({%s})" % ", ".join(f"{path!r}: '{text}'" for path in paths))
        return self.run_(**more)

    def forbidden(self, *paths, **more):
        got, end = self.names(*paths, **more)
        self.assertEqual((got, end), ("blocked", ("blocked", fix.FORBIDDEN, None, [])))
        self.assertEqual(self.told, ["start", True])
        self.assertEqual(len(self.ran("detect")), 1)  # no second look, so nothing was applied

    def test_p1_to_p6(self):
        self.assertEqual(self.names("src/a.py")[0], "change")
        for paths in (["docs/a.md"], ["src/a.py", "docs/a.md"]):
            with self.subTest(paths):
                self.forbidden(*paths)
        self.forbidden("src/a.py", "docs/a.md", text="bad\\n")  # P4
        got, end = self.names("src/a.py", paths={"allow": ["src/**"], "protected": ["src/a.py"]})
        self.assertIs(end.change.files["src/a.py"].protected, True)
        self.forbidden("docs/a.md", paths={"allow": ["src/**"], "protected": ["docs/a.md"]})

    def test_p7_spelling(self):
        for path in ("../x", "/x", "src/../docs/a.md", "src//a.py", "./src/a.py", "src/a.py/", "src/./a.py", "", ".", ".."):
            for allow in (["src/**"], ["**"]):
                with self.subTest(path, allow=allow):
                    self.forbidden(path, paths={"allow": allow})

    def test_p8_p9_p10_hidden_and_reserved(self):
        files = {"src/a.py": "bad\n", "src/.env": "x", "src/x.md": "x", ".github/workflows/x.yml": "x"}
        for path in ("src/.env", "src/k.pem", "src/.ENV", ".cleaners.toml", ".Cleaners.toml", ".github/workflows/x.yml",
                     ".GitHub/x", ".g\u0131thub/x"):
            with self.subTest(path):
                self.forbidden(path, files=files, paths={"allow": ["**"]})
        self.forbidden("src/x.md", files=files, never=["x.md"])
        self.forbidden("SRC/a.py")

    def test_p11_no_regular_utf8_file(self):
        files = {"src/a.py": "bad\n", "src/link": None, "src/logo.png": b"\x89PNG\xff", "src/\u00e9.py": "x"}
        for path in ("src/new.py", "src/link", "src/logo.png", "src/A.py", "src/e\u0301.py"):
            with self.subTest(path):
                for named in ([path], ["src/a.py", path]):  # the second alone would mend the finding
                    self.assertEqual(self.names(*named, files=files)[0], "failed")
                    self.assertEqual(self.told, ["start", False])

    def test_p7_to_p10_p20_a_path_alone(self):
        able = fix.rights({"allow": ["**"], "protected": ["SRC/a.py"]}, ["x.md"])
        for path in ("../x", "/x", "src/../docs/a.md", "src//a.py", "./src/a.py", "src/.env", "src/k.pem", "src/x.md",
                     ".cleaners.toml", ".github/workflows/x.yml", ".GitHub/x"):
            with self.subTest(path):
                self.assertIs(able.may(path), False)
        self.assertEqual((able.may("src/a.py"), able.protected("src/a.py")), (True, True))
        self.assertIs(fix.rights({"allow": ["src/**"]}).may("SRC/a.py"), False)

    def test_p12_to_p17_n7_n8_globs(self):
        for glob, yes, no in (("src/*", ["src/a.py", "src/.x"], ["src/sub/a.py", "src"]), ("a.py", ["a.py"], ["src/a.py", "A.py"]),
                              ("src/**", ["src/a.py", "src/sub/a.py"], ["src2/a.py", "src"]),
                              ("**/a.py", ["a.py", "src/a.py", "x/y/a.py"], ["src/ba.py"]),
                              ("src/?.py", ["src/a.py", "src/\u00e9.py"], ["src/ab.py", "src/.py"]), ("src", ["src"], ["src/a.py"]),
                              ("a/**/b", ["a/b", "a/x/b", "a/x/y/b"], ["ab", "a/xb"]), ("**", ["a", "a/b"], []),
                              ("a.b", ["a.b"], ["axb"])):
            able = fix.rights({"allow": [glob]})
            for path in yes + no:
                with self.subTest(glob, path=path):
                    self.assertIs(able.may(path), path in yes)

    def test_p18_p19_n9_globs_that_stop_the_run(self):
        self.make(GOOD)
        wrong = ["src/[ab].py", "src/{a,b}.py", "!src/a.py", "src/a**", "src/***", "a\\b", "a|b", "@(a)", "/src/a.py",
                 "./src/a.py", "src/", "src//a.py", "src/../a", "."]
        for paths in [{"allow": [glob]} for glob in wrong] + [{"allow": ["src/**"], "protected": [glob]} for glob in wrong] + [
                {}, {"allow": []}, {"protected": ["src/a.py"]}]:
            with self.subTest(paths):
                self.assertEqual(self.run_(paths=paths)[0], "blocked")
                self.assertEqual((self.log.read_text(), self.told), ("", []))  # not even a planted run

    def test_n13_an_input_that_the_rules_do_not_list(self):
        self.make(GOOD, card={"inputs": ["github.pulls"]})
        with mock.patch.object(cleaner, "collect", None):  # a call would raise
            self.assertEqual(self.run_(), ("blocked", ".cleaners.toml does not list github.pulls in cleaners.look.inputs"))
        self.assertEqual((self.log.read_text(), self.told), ("", []))

    def test_p20_n10_protected_is_loose(self):
        for glob, path in (("SRC/a.py", "src/a.py"), ("src/STRASSE.py", "src/stra\u00dfe.py"), ("src/?.py", "src/\u00df.py"),
                           ("src/caf\u00e9.py", "src/cafe\u0301.py"), ("src/fi.py", "src/\ufb01.py")):
            with self.subTest(glob):
                got, end = self.names(path, files={path: "bad\n"}, paths={"allow": ["src/**"], "protected": [glob]})
                self.assertEqual((got, end.change.files[path].protected), ("change", True))

    def test_n19_each_letter_under_a_question_mark(self):
        for glob, path, yes in (("src/?.py", "src/\u00df.py", True), ("SRC/?.py", "src/\u00df.py", True),
                                ("SRC/?.py", "src/o.py", True), ("SRC/?.PY", "src/\ufb01.py", True),
                                ("SRC/e*", "src/e\u0301.py", True), ("SRC/\u00e9?.py", "src/e\u0301\u00df.py", True),
                                ("SRC/?.py", "src/ab.py", False), ("SRC/?.py", "src/sub/a.py", False)):
            with self.subTest(glob, path=path):
                able = fix.rights({"allow": ["src/**"], "protected": [glob]})
                self.assertIs(able.protected(path), yes)
        self.assertFalse(fix.rights({"allow": ["SRC/?.py"]}).may("src/o.py"))
        able = fix.rights({"allow": ["**"], "protected": ["SRC/?.PY"]})
        self.assertEqual([hex(code) for code in range(1, 0x110000) if code != 0x2f and not 0xd800 <= code < 0xe000
                          and not able.protected(f"src/{chr(code)}.py")], [])

    def test_n20_a_planted_snapshot(self):
        """The fixing case has a snapshot. Both programs read it, and no answer may replace it."""
        kept = ".cleaners-input/github.json"
        detector = f"import os, sys\nif os.path.exists({kept!r}) and 'x' in open({kept!r}).read(): print('src/a.py: bad')\n"
        files = {"src/a.py": "bad\n", kept: "x"}
        card = {"inputs": ["github.pulls"], "cases": {"a": {"expected": [], "files": {"src/a.py": "x"}}},
                "fixes": {"mend": CARD["fixes"]["mend"] | {"allow": ["**"], "files": files, "expected_files": {kept: "empty"}},
                          "leave": CARD["fixes"]["leave"] | {"files": {"src/a.py": "keep", kept: "x"}}}}
        self.make(mend=True, card=card, detector=detector)
        file = cleaner.CLEANERS / "look/fix.py"
        file.write_text("import json, sys\nfrom pathlib import Path\n"
                        "assert Path('.cleaners-input/github.json').read_text() == 'x'\n"
                        "print(json.dumps({'abstain': 'no'} if 'keep' in Path('src/a.py').read_text()\n"
                        "      else {'files': {'.cleaners-input/github.json': 'empty'}}))\n")
        words, real, listed = "the fixer named a path that is no regular file of the commit", cleaner.detect, []

        def detect(name, folder, paths):
            listed.append(paths)
            return real(name, folder, paths)
        with mock.patch.object(cleaner, "detect", detect):
            self.assertEqual([came for _, _, came in fix.planted("look")], [f"failed: {words}", fix.ABSTAINS])
        self.assertEqual(listed, [["src/a.py"]] * 2)  # as on a target, where git tracks no snapshot
        with self.subTest("the same answer on a target"):
            self.make(f"give({{{kept!r}: 'empty'}})", card={"inputs": ["github.pulls"]})
            got, end = self.run_(inputs=({"schema": "cleaners.github/1", "pulls": [1]}, {}), listed=["github.pulls"],
                                 paths={"allow": ["**"]})
            self.assertEqual((got, end.reason, self.told), ("failed", words, ["start", False]))

    def test_p21_p22_what_no_copy_holds(self):
        files = {"src/a.py": "bad\n", "src/.env": "x", "src/x.md": "x"}
        for never, held in ((["x.md"], set()), ([], {"src/x.md"})):
            with self.subTest(never):
                self.assertEqual(self.names("src/a.py", files=files, never=never)[0], "change")
                for given in [one[0] for one in self.ran("detect") + self.ran("fix")]:
                    self.assertEqual({*given}, {"src/a.py", ".cleaners.toml"} | held)
                self.assertEqual((len(self.ran("detect")), len(self.ran("fix"))), (2, 1))


if __name__ == "__main__":
    unittest.main()
