import collections
import contextlib
import errno
import io
import itertools
import json
import multiprocessing
import os
import pathlib
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import traceback
import types
import typing
import unittest
import warnings
from datetime import datetime, timedelta, timezone
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cleaner  # noqa: E402
import inputs  # noqa: E402

RULES = '[privacy]\nproviders = ["claude"]\nnever_read = {never}\n[cleaners.{name}]\nenabled = true\nlevel = "{level}"\n'
CARD = 'problem = "x"\n[cases.a]\nexpected = ["README.md"]\nfiles = {"README.md" = "x"}\n' \
       '[cases.b]\nexpected = []\nfiles = {"b.txt" = "x"}\n'

# A detector that names each file it was given whose text is a secret.
LEAK = "import pathlib\nfor p in pathlib.Path('.').rglob('*'):\n    if p.is_file() and 'secret' in p.read_text(): print(p)"


# Put before a detector under test: it passes CARD's cases, whose folders have no rules file, and leaves the target to it.
PASSES = "import os, sys\nif not os.path.exists('.cleaners.toml'):\n" \
         "    print('README.md' * os.path.exists('README.md'), end='')\n    sys.exit()\n"


# git commit starts git's maintenance and does not wait for it. When it finds work it repacks .git, while a test may be comparing
# it. Two loose objects whose names start with 17 are work enough, and the name of a commit depends on the clock.
QUIET = "-c", "maintenance.auto=false"


@contextlib.contextmanager
def one_way(starts=cleaner.run_detector.__code__):
    """A detector that starts any other way than through cleaner.run_detector is refused, and fails the test at the end too: what
    a test puts in the place of that function does not see it."""
    strays, real = [], subprocess.Popen

    class Popen(real):
        def __init__(self, args, *more, **options):
            if args[0] == sys.executable and ("caged" in args or str(args[-1]).endswith("detect.py")):
                frame = sys._getframe(1)
                while frame and frame.f_code is not starts:
                    frame = frame.f_back
                if not frame:
                    strays.append(args[-1])
                    raise AssertionError("a detector started past run_detector")
            super().__init__(args, *more, **options)
    with mock.patch.object(subprocess, "Popen", Popen):
        yield
    if strays:
        raise AssertionError(f"started past run_detector: {strays}")


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.repo = self.folder / "target"
        self.repo.mkdir()
        self.git("init", "-q")
        for name in ("CLEANERS", "RUNS"):
            patch = mock.patch.object(cleaner, name, self.folder / name.lower())
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *QUIET, *args], check=True, capture_output=True,
                              text=True).stdout

    def add(self, files):
        for path, text in files.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
        self.git("add", "-A", "-f")

    def make(self, name, detector, card=CARD):
        folder = cleaner.CLEANERS / name
        folder.mkdir(parents=True)
        (folder / "detect.py").write_text(detector, encoding="utf-8")
        (folder / "cleaner.toml").write_text(card, encoding="utf-8")

    def call(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cleaner.main(["cleaner.py", *map(str, args)])
        return code, out.getvalue()

    def rules(self, name="look", level="shadow", never=()):
        self.add({".cleaners.toml": RULES.format(name=name, level=level, never=json.dumps(list(never)))})

    def ledger(self):
        file = cleaner.RUNS / "ledger.jsonl"
        text = file.read_text(encoding="utf-8") if file.exists() else ""
        self.assertEqual(cleaner.validate.check_ledger(text), [])
        return [json.loads(line) for line in text.splitlines()]


class Factory(Base):
    def test_new_makes_a_cleaner_that_does_not_pass_until_filled(self):
        self.assertEqual(self.call("new", "todo-list")[0], 0)
        code, out = self.call("test", "todo-list")
        self.assertEqual(code, 1)
        self.assertIn("write the problem", out)

    def test_new_refuses_a_bad_id_and_an_existing_one(self):
        self.assertEqual(self.call("new", "../out")[0], 1)
        self.call("new", "one")
        self.assertIn("already exists", self.call("new", "one")[1])

    def test_a_wrong_detector_fails_its_cases(self):
        self.make("silent", "")
        code, out = self.call("test", "silent")
        self.assertEqual(code, 1)
        self.assertIn("silent / a: FAILED", out)
        self.assertIn("silent / b: ok", out)

    def test_a_detector_starts_with_many_files_open(self):
        """More than 1024, which is all that select.select can take."""
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, limits)
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(limits[0], 2048), limits[1]))
        self.make("prints", "print('a line')")
        self.make("refuses", "raise SystemExit('no idea')")
        for _ in range(1030):
            self.addCleanup(os.close, os.open(os.devnull, os.O_RDONLY))
        self.assertEqual(cleaner.detect("prints", self.folder, []), ["a line"])
        with self.assertRaisesRegex(cleaner.Refused, "could not check: no idea"):
            cleaner.detect("refuses", self.folder, [])

    def test_no_error_leaves_a_detector_running(self):
        """Not the time limit, also after its streams are closed, and not an error in the engine's own wait or in its kill."""
        self.make("open", "import time; time.sleep(4)")
        self.make("closed", "import os, time; os.close(1); os.close(2); time.sleep(4)")
        from test_fix import once
        late, injected = (cleaner.Refused, "more than 0.5 seconds"), (OSError, "injected")
        for name, limit, (error, words), place in (
                ("open", 0.5, late, contextlib.nullcontext()), ("closed", 0.5, late, contextlib.nullcontext()),
                ("closed", 60, injected, mock.patch.object(time, "sleep", side_effect=OSError("injected"))),
                ("open", 0.5, injected, mock.patch.object(subprocess.Popen, "kill", once(subprocess.Popen.kill)))):
            with self.subTest(name, words=words), mock.patch.object(cleaner, "TIMEOUT", limit):
                begun = time.monotonic()
                with place, self.assertRaisesRegex(error, words):
                    cleaner.detect(name, self.folder, [])
                self.assertLess(time.monotonic() - begun, 3)
        with self.subTest("no time is left"), subprocess.Popen(["sleep", "4"]) as process:
            self.addCleanup(process.kill)
            with self.assertRaises(subprocess.TimeoutExpired):
                cleaner.surely(process).wait(-1)
            process.kill()

    def test_a_detector_that_ends_after_its_limit_is_late(self):
        """The clock is the test's own. The engine asks for the last time when no time is left, and not after it."""
        self.make("closed", "import os; os.close(1); os.close(2)")
        real = os.waitpid
        for ends, late in ((0, False), (0.13, False), (0.14, True), (9, True)):
            now = [0]

            def sleep(seconds):
                self.assertTrue(0 < seconds <= 0.05, seconds)
                now[0] += seconds

            def waitpid(pid, options):
                return (0, 0) if options and now[0] < ends else real(pid, 0)
            clock = {"monotonic": lambda: now[0], "sleep": sleep}
            with self.subTest(ends=ends), mock.patch.multiple(time, **clock), mock.patch.object(os, "waitpid", waitpid), \
                    mock.patch.object(subprocess, "_time", clock["monotonic"]), mock.patch.object(cleaner, "TIMEOUT", 0.13):
                if late:
                    with self.assertRaisesRegex(cleaner.Refused, "more than 0.13 seconds"):
                        cleaner.detect("closed", self.folder, [])
                else:
                    self.assertEqual(cleaner.detect("closed", self.folder, []), [])
                self.assertAlmostEqual(now[0], min(ends, 0.13))

    def test_an_error_at_each_call_from_the_start_of_a_detector(self):
        """It leaves, and no detector is left running or uncollected, and no file open. The calls of the cleanup are among them."""
        import test_sweep  # it skips where Python cannot name each call
        for name, code, limit in (("prints", "print('a line')", 60), ("refuses", "raise SystemExit('no idea')", 60),
                                  ("slow", "import os, time; os.close(1); os.close(2); time.sleep(0.3); os._exit(3)", 60),
                                  ("open", "import time; time.sleep(6)", 0.2),
                                  ("closed", "import os, time; os.close(1); os.close(2); time.sleep(6)", 0.2)):
            self.make(name, code)

            def trial(chosen):
                """How it ends, and the calls in their order, each once before the cleanup and once in it. The chosen one raises."""
                seen, started = [], []

                def reach(function, called, place):
                    if started or called == "Popen":
                        call = bool({"kill", "__exit__"} & {one[1] for one in seen}), called, function, place
                        if call not in seen:
                            seen.append(call)
                            if call == chosen:
                                raise OSError("injected")

                class Popen(subprocess.Popen):
                    def __init__(self, *args, **more):
                        super().__init__(*args, **more)
                        started.append(self)
                files, begun = os.listdir("/dev/fd"), time.monotonic()
                with mock.patch.object(cleaner, "TIMEOUT", limit), mock.patch.object(subprocess, "Popen", Popen):
                    try:
                        end = test_sweep.listen(lambda: cleaner.detect(name, self.folder, []), (cleaner,), reach)
                    except (OSError, cleaner.Refused) as error:
                        end = str(error)
                self.assertEqual(os.listdir("/dev/fd"), files)
                for process in started:
                    with self.assertRaises(ChildProcessError):  # the system knows it no more
                        os.waitpid(process.pid, os.WNOHANG)
                self.assertLess(time.monotonic() - begun, 4)
                return end, seen
            for call in trial(None)[1]:
                with self.subTest(name, cleanup=call[0], call=call[1:]):
                    end, seen = trial(call)
                    self.assertTrue(end == "injected" or call not in seen, end)  # a quick one may end before the first pause

    def test_a_case_without_a_problem_is_required(self):
        self.make("one-case", "", CARD.split("[cases.b]")[0])
        self.assertIn("a case without one", self.call("test", "one-case")[1])

    def test_a_card_filled_in_wrongly_is_refused_with_its_case(self):
        good = 'expected = ["README.md"]\nfiles = {"README.md" = "x"}'
        for number, bad in enumerate((
                'expected = ["README.md"]\nfiles = {"README.md" = 42}', 'expected = [1]\nfiles = {"README.md" = "x"}',
                'expected = [" "]\nfiles = {"README.md" = "x"}', 'expected = ["a\\nb"]\nfiles = {"README.md" = "x"}',
                'expected = "x"\nfiles = {}', 'expected = ["x"]', 'expected = ["x"]\nfiles = {"../out.md" = "x"}',
                'expected = ["x"]\nfiles = {"/out.md" = "x"}', 'expected = ["x"]\nfiles = {"a\\u0000" = "x"}')):
            with self.subTest(bad):
                self.assertIn(good, CARD)
                self.make(f"bad{number}", "", CARD.replace(good, bad))
                code, out = self.call("test", f"bad{number}")
                self.assertEqual(code, 1)
                self.assertIn("case a needs", out)
        self.make("blank", "", CARD.replace('"x"', '" "', 1))
        self.assertIn("write the problem", self.call("test", "blank")[1])
        self.make("clash", "", CARD.replace('{"README.md" = "x"}', '{"a" = "x", "a/b" = "x"}'))
        self.assertEqual(self.call("test", "clash")[0], 1)


class Run(Base):
    def make(self, name, detector, card=CARD):
        super().make(name, PASSES + detector, card)

    def test_a_cleaner_that_fails_its_own_cases_does_not_run(self):
        Base.make(self, "look", "")
        self.rules()
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("fails its own cases (a)", out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")

    def test_a_file_name_with_a_line_break_is_a_failure_and_not_silence(self):
        self.make("look", "")
        for name in ("two\nlines.md", "two\rlines.md", "two\u2028lines.md"):
            with self.subTest(ascii(name)):
                self.add({name: "x"})
                self.rules()
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1)
                self.assertIn("line break in its name", out)
                self.assertEqual(self.ledger()[-1]["outcome"], "failed")
                (self.repo / name).unlink()
                self.git("add", "-A")

    def test_repos_of_one_name_on_two_hosts_differ(self):
        cases = {
            "https://github.com/o/r.git": "github.com/o/r", "git@github.com:o/r.git": "github.com/o/r",
            "ssh://git@GitHub.com/o/r/": "github.com/o/r", "https://me:token@gitlab.com/group/sub/r": "gitlab.com/group/sub/r",
            "me@example.org:/srv/git/r.git": "example.org/srv/git/r",
            # Not one repository for sure: a folder, an ssh alias, a port, a server with no owner in the path.
            "/home/me/o/r.git": "local/target", "../o/r": "local/target", "file:///srv/a.b/o/r": "local/target",
            "work:o/r.git": "local/target", "ssh://git@example.org:2222/o/r": "local/target",
            "https://example.org/r.git": "local/target",
        }
        self.assertEqual(cleaner.repo_name(self.repo), "local/target")
        self.git("remote", "add", "origin", "x")
        for url, name in cases.items():
            with self.subTest(url):
                self.git("remote", "set-url", "origin", url)
                self.assertEqual(cleaner.repo_name(self.repo), name)

    def test_a_long_address_does_not_stop_the_notes(self):
        self.make("look", "print('found it')")
        self.rules()
        self.git("remote", "add", "origin", "https://git.example.org/" + "grupo-\u00e9/" * 60 + "r.git")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        self.assertIn("found it", out)
        self.assertTrue(self.ledger()[0]["repo"].endswith("/r"))
        note, = cleaner.RUNS.glob("*.txt")
        self.assertEqual(note.name.split("-", 1)[1], "grupo-\u00e9-r-look.txt")

    def test_only_a_committed_cleaner_in_a_repo_with_a_host_is_evidence(self):
        commit, host = "a" * 40, "github.com/o/r"
        for args, evidence in ((("docs-refs", host, commit), True), (("docs-refs", "local/r", commit), False),
                               (("docs-refs", host, commit + "-dirty"), False), (("docs-refs", host, "unknown"), False),
                               (("not-in-git", host, commit), False)):
            with self.subTest(args):
                self.assertEqual(cleaner.is_evidence(*args), evidence)
        self.make("look", "")
        self.rules()
        self.assertIn("a test run", self.call("run", self.repo)[1])
        self.assertIs(self.ledger()[0]["evidence"], False)

    def test_notes_what_it_would_report_and_leaves_the_repo_as_it_was(self):
        self.make("look", "print('found it'); open('new.txt', 'w').write('x')")
        self.rules()
        before = self.git("status", "--porcelain", "--ignored")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.git("status", "--porcelain", "--ignored"), before)
        entry, = self.ledger()
        self.assertEqual((entry["outcome"], entry["level"], entry["repo"]), ("reported", "shadow", "local/target"))
        self.assertEqual([p.read_text() for p in cleaner.RUNS.glob("*.txt")], ["found it\n"])
        self.assertNotIn("found it", (cleaner.RUNS / "ledger.jsonl").read_text())

    def test_nothing_to_do(self):
        self.make("look", "")
        self.rules()
        self.assertEqual(self.call("run", self.repo)[0], 0)
        self.assertEqual(self.ledger()[0]["outcome"], "noop")

    def test_a_detector_that_breaks_is_a_failure_and_not_silence(self):
        self.make("look", "print('half'); raise SystemExit('no idea')")
        self.rules()
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("no idea", out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")

    def test_never_read_files_do_not_reach_the_detector(self):
        self.make("look", "import pathlib\nfor p in pathlib.Path('.').rglob('*'):\n    if p.is_file(): print(p.as_posix())")
        secret = [".env", "app/.ENV.local", "keys/a.pem", "a.pem", "private/deep/x.md", "app/private/y.md"]
        self.add({path: "secret" for path in secret} | {"README.md": "x"})
        (self.repo / "alias.md").symlink_to(self.repo / ".env")
        self.rules(never=[".env*", "**/*.pem", "private/"])
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        note, = cleaner.RUNS.glob("*.txt")
        self.assertEqual(sorted(note.read_text().split()), [".cleaners.toml", "README.md"])

    def test_a_folder_swapped_for_a_symlink_does_not_leak(self):
        self.make("look", LEAK)
        self.add({"docs/x.md": "x", "private/x.md": "secret"})
        self.rules(never=["private"])
        shutil.rmtree(self.repo / "docs")
        (self.repo / "docs").symlink_to("private")
        self.assertEqual(self.call("run", self.repo)[0], 0)
        self.assertEqual(self.ledger()[0]["outcome"], "noop")

    def test_never_read_patterns(self):
        cases = [
            (".env*", [".env", "a/.ENV.local", ".envs/x"], ["env", "a.env"]),
            ("**/*.pem", ["a.pem", "a/b/c.PEM"], ["a.pem.txt"]),
            ("private/", ["private/a/b.md", "a/private/c.md"], ["private.md", "my-private/x"]),
            ("/docs/*.md", ["docs/a.md", "x/docs/a.md"], ["docs/a/b.md"]),
            ("docs/**/x.md", ["docs/x.md", "docs/a/b/x.md"], ["docs/ax.md"]),
            ("./keys/**", ["keys/a/b"], ["key/a"]),
            ("a.b", ["a.b"], ["axb"]),
            ("senhas-\u00e9.txt", ["SENHAS-\u00c9.txt", "senhas-e\u0301.txt"], ["senhas-a.txt"]),
            ("senhas-e\u0301.txt", ["senhas-\u00e9.txt"], ["senhas-e.txt"]),
            ("cart?o.txt", ["cart\u00e3o.txt", "carta\u0303o.txt"], ["carto.txt"]),
            # Greek with its final sigma, and Turkish with its dotted and dotless i.
            ("\u03a0\u0395\u039b\u0391\u03a4\u0395\u03a3.*", ["\u03a0\u0395\u039b\u0391\u03a4\u0395\u03a3.csv"], ["a.csv"]),
            ("\u03c0\u03b5\u03bb\u03b1\u03c4\u03b5\u03c2.csv", ["\u03a0\u0395\u039b\u0391\u03a4\u0395\u03a3.csv"], ["a.csv"]),
            ("isim.txt", ["\u0130S\u0130M.txt", "\u0131s\u0131m.txt"], ["asim.txt"]),
            ("?sim.txt", ["\u0130S\u0130M.txt"], ["sim.txt"]),
            # German: the capital of \u00df is SS.
            ("Stra\u00dfenliste.csv", ["STRASSENLISTE.csv", "stra\u00dfenliste.csv"], ["strasenliste.csv"]),
            ("masse/", ["Ma\u00dfe/a.csv", "MA\u1e9eE/a.csv"], ["mase/a.csv"]),
            ("stra?e", ["stra\u00dfe"], ["strae"]),
            ("copia (1).txt", ["copia (1).txt"], ["copia 1.txt"]),
            ("docs/\u65e5\u672c", ["docs/\u65e5\u672c/a.md"], ["docs/a.md", "README.md"]),
        ]
        for glob, hidden, seen in cases:
            hides = cleaner.never_read_filter([glob])
            for path in hidden + seen:
                with self.subTest(ascii((glob, path))):
                    self.assertEqual(bool(hides(path)), path in hidden)

    def test_a_never_read_pattern_it_does_not_know_is_refused(self):
        self.make("look", LEAK)
        self.add({".env": "secret"})
        for glob in ("[.]env", "{.env,x}", "!.env", "\\.env", "/", ".", "*.@(env|key)", "+(.env)", "?(.env)", ".env|x"):
            self.rules(never=[glob])
            code, out = self.call("run", self.repo)
            self.assertEqual(code, 1, glob)
            self.assertIn("never_read", out)
        self.assertEqual(self.ledger(), [])

    def test_a_run_with_no_file_to_read_is_a_failure(self):
        self.make("look", "")
        self.rules(never=["*"])
        self.assertEqual(self.call("run", self.repo)[0], 1)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")

    def test_a_folder_it_may_not_open_is_a_failure(self):
        self.make("look", "")
        self.add({"docs/a.md": "x"})
        self.rules()
        (self.repo / "docs").chmod(0)
        self.addCleanup((self.repo / "docs").chmod, 0o755)
        self.assertEqual(self.call("run", self.repo)[0], 1)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")

    def test_git_settings_of_the_shell_do_not_switch_never_read_off(self):
        self.make("look", LEAK)
        self.add({".env": "secret"})
        self.rules(never=[".env*"])
        with mock.patch.dict("os.environ", GIT_LITERAL_PATHSPECS="1"):
            self.assertIn("nothing to do", self.call("run", self.repo)[1])

    def test_an_unreadable_file_is_a_recorded_failure(self):
        self.make("look", "")
        self.rules()
        with mock.patch.object(cleaner.shutil, "copyfile", side_effect=PermissionError("denied")):
            code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("denied", out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")

    def test_git_dying_without_a_word_is_a_failure(self):
        dead = subprocess.CompletedProcess([], -9, "", "")
        with mock.patch.object(cleaner.subprocess, "run", return_value=dead):
            with self.assertRaisesRegex(cleaner.Refused, "-9"):
                cleaner.git(self.repo, "ls-files")

    def test_refuses_a_target_that_holds_this_tool(self):
        self.rules()
        with mock.patch.object(cleaner, "ROOT", self.repo / "tools" / "cleaners"):
            code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("outside", out)

    def test_a_temp_folder_inside_the_target_is_refused_before_any_write(self):
        self.make("look", "print('ran')")
        self.rules()
        inside = self.repo / "tmp"
        inside.mkdir()
        link = self.folder / "link"
        link.symlink_to(inside)
        for name, value in (("TMPDIR", inside), ("TEMP", inside), ("TMP", self.repo), ("TMPDIR", link)):
            clean = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "TEMP", "TMP")}
            before = [(p, p.stat().st_mtime_ns) for p in (self.repo, inside)]
            with self.subTest(name=name, value=value), mock.patch.object(tempfile, "tempdir", None), \
                    mock.patch.dict("os.environ", clean | {name: str(value)}, clear=True):
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1, out)
                self.assertIn(name, out)
            self.assertEqual([(p, p.stat().st_mtime_ns) for p in (self.repo, inside)], before)
        self.assertEqual(self.ledger(), [])

    def test_the_current_folder_is_never_the_temp_folder_of_last_resort(self):
        self.make("look", "")
        self.rules()
        tried = []
        with mock.patch.object(tempfile, "tempdir", None), contextlib.chdir(self.repo), \
                mock.patch.object(tempfile, "gettempdir", side_effect=lambda: tried.append(os.getcwd()) or "/tmp"):
            self.call("run", ".")
        self.assertEqual(tried[0], str(cleaner.ROOT))

    def test_a_relative_temp_folder_never_means_the_target(self):
        self.make("look", "import os; print(os.getcwd())")
        self.rules()
        for name in ("TMPDIR", "TEMP", "TMP"):
            clean = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "TEMP", "TMP")}
            with self.subTest(name), mock.patch.object(tempfile, "tempdir", None), contextlib.chdir(self.repo), \
                    mock.patch.dict("os.environ", clean | {name: "."}, clear=True):
                before = self.repo.stat().st_mtime_ns
                code, out = self.call("run", ".")
                self.assertEqual(code, 0, out)
                self.assertNotIn(str(self.repo.resolve()) + os.sep, out)
                self.assertEqual(self.repo.stat().st_mtime_ns, before)

    def test_a_run_writes_only_to_runs_in_the_tool_s_folder(self):
        tool = self.folder / "tool"
        for name in (".gitignore", "cleaner.py", "schema", "scripts", "cleaners"):
            source = ROOT / name
            if source.is_dir():
                shutil.copytree(source, tool / name, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                tool.mkdir(exist_ok=True)
                shutil.copyfile(source, tool / name)
        git = ["git", "-C", str(tool), *QUIET, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run(git + args, check=True, capture_output=True)
        os.utime(tool / "cleaner.py", (1, 1))  # git would refresh its index for this
        self.rules(name="docs-refs")
        self.git("remote", "add", "origin", "https://github.com/o/r.git")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        files = lambda: {p.relative_to(tool).as_posix(): p.read_bytes() for p in tool.rglob("*") if p.is_file()}
        before = files()
        done = subprocess.run([sys.executable, str(tool / "cleaner.py"), "run", str(self.repo)], env=env,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        after = files()
        self.assertEqual({p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}, {"runs/ledger.jsonl"})
        commit = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        ledger = tool / "runs" / "ledger.jsonl"
        self.assertEqual(json.loads(ledger.read_text())["version"], commit)
        self.assertIs(json.loads(ledger.read_text())["evidence"], True)
        run = lambda: subprocess.run([sys.executable, str(tool / "cleaner.py"), "run", str(self.repo)], env=env,
                                     capture_output=True)
        version = lambda: json.loads(ledger.read_text().splitlines()[-1])["version"]
        fresh = tool / "cleaners" / "fresh"  # a cleaner not yet in git runs code no commit holds
        fresh.mkdir()
        (fresh / "detect.py").write_text("")
        subprocess.run(git + ["config", "status.showUntrackedFiles", "no"], check=True)  # a setting of the person's
        run()
        self.assertEqual(version(), commit + "-dirty")
        shutil.rmtree(fresh)
        run()
        self.assertEqual(version(), commit)  # runs/ itself, ignored by git, does not count
        with open(tool / "cleaner.py", "a") as handle:
            handle.write("# changed\n")
        subprocess.run([sys.executable, str(tool / "cleaner.py"), "run", str(self.repo)], env=env, capture_output=True)
        self.assertEqual(json.loads(ledger.read_text().splitlines()[-1])["version"], commit + "-dirty")

    def test_the_environment_does_not_reach_the_detector(self):
        self.make("look", "import os; print(os.environ.get('MY_TOKEN', 'absent'))")
        self.rules()
        with mock.patch.dict("os.environ", MY_TOKEN="secret"):
            self.assertIn("absent", self.call("run", self.repo)[1])

    def test_refusals_run_nothing(self):
        self.make("look", "print('ran')")
        self.assertIn("no .cleaners.toml", self.call("run", self.repo)[1])
        self.rules(level="report")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("outputs.issue", out)
        self.rules(level="propose")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("propose", out)
        self.rules(level="boss")
        self.assertIn("is invalid", self.call("run", self.repo)[1])
        self.assertEqual(self.ledger(), [])

    def test_an_unknown_cleaner_fails(self):
        self.rules(name="missing")
        self.assertEqual(self.call("run", self.repo)[0], 1)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")


TOKEN, WORDS, SLUG = "inert-token-text", "private words of GitHub", "team/project"
SECTIONS = ("pulls", "issues", "milestones", "branches")
NEEDS = [f"github.{section}" for section in SECTIONS]


def pull(number, **more):
    return {"id": f"PR_{number}", "number": number, "isDraft": False, "createdAt": "2026-11-01T10:00:00Z",
            "updatedAt": "2026-12-28T10:00:00Z", "headRefName": f"task/{number}", "headRefOid": f"{number:040x}",
            "baseRefName": "main", "mergeable": "MERGEABLE", "reviewDecision": None, "milestone": None, "labels": []} | more


def issue(number, **more):
    return {"id": f"I_{number}", "number": number, "createdAt": "2026-11-02T10:00:00Z", "updatedAt": "2026-12-02T10:00:00Z",
            "milestone": None, "labels": [], "assignedActors": [], "blockedBy": []} | more


def milestone(number, state="OPEN", due=None, open=0, closed=0, **more):
    return {"number": number, "state": state, "dueOn": due, "createdAt": "2026-10-01T10:00:00Z",
            "updatedAt": "2026-12-03T10:00:00Z", "closedAt": None if state == "OPEN" else "2026-12-03T10:00:00Z",
            "open": {"totalCount": open}, "closed": {"totalCount": closed}} | more


def branch(name, sha="a" * 40, **more):
    return {"id": f"REF_{name}", "name": name, "target": {"oid": sha, "committedDate": "2026-12-04T10:00:00Z"},
            "compare": {"aheadBy": 0, "behindBy": 0}, "branchProtectionRule": None, "refUpdateRule": None,
            "rules": {"totalCount": 0}, "associatedPullRequests": []} | more


def came(number, state, head="b" * 40, **more):
    return {"number": number, "state": state, "headRefOid": head, "baseRefName": "main",
            "mergedAt": "2026-12-05T10:00:00Z" if state == "MERGED" else None, "isCrossRepository": False,
            "headRepository": {"nameWithOwner": SLUG}} | more


def named(*names):
    return [{"name": name} for name in names]


CONNECTIONS = {"pulls": "pullRequests", "issues": "issues", "milestones": "milestones", "branches": "refs"}


# Every request of a clean collection of the full target, as asked says it.
ASKS = {"pulls": ["PULLS", "PULLS cursor 2", "AGAIN PR_1", "PullRequest labels PR_1 cursor 2"],
        "issues": ["ISSUES", "ISSUES cursor 2", "Issue labels I_4 cursor 2", "Issue assignedActors I_4 cursor 2",
                   "Issue blockedBy I_4 cursor 2"],
        "milestones": ["MILESTONES", "MILESTONES cursor 2"],
        "branches": ["BRANCHES", "BRANCHES cursor 2", "Ref associatedPullRequests REF_task/done cursor 2"]}
FIRST = ["START", *ASKS["pulls"]]  # those of a first turn that needs pulls
DOCUMENTS = {getattr(inputs, name): name for name in ("START", "AGAIN", *map(str.upper, SECTIONS))} \
    | {document: " ".join(kind) for kind, document in inputs.MORE.items()}


def asked(method, path, body):
    """A request in words. Of a query, its document and what tells one of its pages from another."""
    if path != "/graphql":
        return f"{method} {path}"
    query = json.loads(body)
    more = query["variables"]
    return " ".join([DOCUMENTS[query["query"]], *more.get("ids", ()), *filter(None, map(more.get, ("id", "after")))])


def selected(document):
    """What a query asks for, as {name in the answer: (field, its arguments, what is asked of it in the same form)}.

    What it asks of one type counts as asked of any. An empty block raises, as GitHub refuses it.
    """
    tokens = re.findall(r"\.\.\. on \w+|[{}]|(?:\w+: )?\w+(?:\([^()]*\))?", document.split(")", 1)[1])[::-1]

    def block():
        tokens.pop()
        asked = {}
        while (token := tokens.pop()) != "}":
            if token.startswith("..."):
                asked |= block()
            else:
                name, field, arguments = re.fullmatch(r"(?:(\w+): )?(\w+)(?:\((.*)\))?", token).groups()
                asked[name or field] = field, arguments or "", block() if tokens[-1] == "{" else {}
        if not asked:
            raise ValueError(f"an empty block in {document}")
        return asked
    return block()


class Hub:
    """A make-believe GitHub with one repository. It stands in for http.client.HTTPSConnection and records every request.

    Like GitHub, it goes by the document: a list has the states, the cursor and the size asked for, and every object of every
    answer has the fields asked for and no other.
    """

    def __init__(self):
        self.pulls = [
            pull(1, updatedAt="2026-11-16T10:00:00Z", mergeable="UNKNOWN", milestone={"number": 1}, labels=named("a", "b", "c")),
            pull(2, isDraft=True, reviewDecision="APPROVED"),
            pull(3, baseRefName="release", reviewDecision="REVIEW_REQUIRED", labels=named("a")), pull(12, state="MERGED")]
        self.issues = [
            issue(4, labels=named("x", "y", "z"), assignedActors=[{"login": name} for name in ("ana", "bot", "caio")],
                  blockedBy=[{"number": 5, "state": "OPEN", "repository": {"nameWithOwner": SLUG}},
                             {"number": 5, "state": "CLOSED", "repository": {"nameWithOwner": "other/place"}},
                             {"number": 6, "state": "OPEN", "repository": {"nameWithOwner": SLUG}}]),
            issue(5, milestone={"number": 1}), issue(6), issue(8, state="CLOSED")]
        self.milestones = [milestone(1, due="2026-12-01T08:00:00Z", open=1), milestone(2, "CLOSED", closed=4),
                           milestone(3, closed=2)]
        self.branches = [
            branch("main"), branch("release", branchProtectionRule={"id": "RULE"}),
            branch("task/done", "b" * 40, compare={"aheadBy": 9, "behindBy": 3}, associatedPullRequests=[
                came(9, "CLOSED"), came(10, "CLOSED"), came(12, "MERGED")])]
        self.again = {"PR_1": "CONFLICTING"}
        self.default, self.size, self.inner = "main", 2, 2  # the pages here are shorter than the ones asked for
        self.head = None  # the commit of the default branch, for the report
        self.token = TOKEN  # what every request must carry
        self.sent, self.wrong, self.tries = [], [], 0
        self.fail, self.tamper, self.before = {}, lambda document, variables, data: None, lambda number: None
        self.note = lambda *what: None

    def __call__(self, host, timeout=None):
        if (host, timeout) != ("api.github.com", 30):  # the seconds GitHub may stay silent
            self.wrong.append((host, timeout))
        self.tries += 1
        self.before(self.tries)
        return Connection(self, self.fail.get(self.tries))

    def graphql(self):
        return [call for call in self.sent if call[1] == "/graphql"]

    def documents(self):
        return [json.loads(call[2])["query"] for call in self.graphql()]

    def variables(self, document):
        return [json.loads(body)["variables"] for _, _, body in self.graphql() if json.loads(body)["query"] == document]

    def page(self, nodes, arguments, after, size):
        if states := re.search(r"\bstates: (\w+|\[[^]]*\])", arguments):
            others = {"OPEN", "CLOSED", "MERGED"} - set(re.findall(r"\w+", states[1]))
            nodes = [node for node in nodes if node.get("state", "OPEN") not in others]
        start = int(after.removeprefix("cursor ")) if after and "after: $after" in arguments else 0
        end = min(len(nodes), start + min(size, int(re.search(r"\bfirst: (\d+)", arguments)[1])))
        return {"nodes": nodes[start:end],
                "pageInfo": {"hasNextPage": end < len(nodes), "endCursor": f"cursor {end}" if end > start else None}}

    def shown(self, value, asked, after):
        """The part of value that this asks for. A list is a connection, except under `nodes`."""
        field, arguments, inner = asked
        if field == "nodes":
            return [self.shown(node, ("", "", inner), after) for node in value]
        if isinstance(value, list):
            value = self.page(value, arguments, after, self.size if field in CONNECTIONS.values() else self.inner)
        if isinstance(value, dict) != bool(inner) and value is not None:
            raise ValueError(f"GitHub refuses {field} with these fields: {list(inner)}")
        return {name: self.shown(value[name], one, after) for name, one in inner.items()} if value and inner else value

    def answer(self, document, variables):
        head, body = document.split(") {", 1)
        if not set(re.findall(r"\$(\w+):", head)) == set(re.findall(r"\$(\w+)", body)) == set(variables):
            self.wrong.append(f"the variables declared, used and sent differ in {document}")
        return self.shown(self.whole(document, variables), ("", "", selected(document)), variables.get("after"))

    def whole(self, document, variables):
        """Everything known of what a document names, before its fields are looked at."""
        if document == inputs.AGAIN:
            return {"nodes": [{"id": id, "mergeable": self.again.get(id, "UNKNOWN")} for id in variables["ids"]]}
        for (kind, name), more in inputs.MORE.items():
            if document == more:
                owner, = (entry for entry in self.pulls + self.issues + self.branches if entry["id"] == variables["id"])
                self.wrong += [] if owner["id"].startswith({"PullRequest": "PR_", "Issue": "I_", "Ref": "REF_"}[kind]) else [kind]
                return {"node": {"page": owner[name]}}
        if (variables["owner"] + "/" + variables["name"]).lower() != SLUG:
            self.wrong.append(variables)
        if document == inputs.START:
            return {"repository": {"nameWithOwner": SLUG, "defaultBranchRef": {"name": self.default}}}
        section, = (name for name in SECTIONS if document == getattr(inputs, name.upper()))
        if section == "branches" and variables["base"] != self.default:
            self.wrong.append(variables)
        return {"repository": {"page": getattr(self, section)}}

    def reply(self, method, path, body):
        """(status, body) of an answer in which nothing goes wrong."""
        if (method, path) == ("POST", "/graphql"):
            query = json.loads(body)
            data = self.answer(query["query"], query["variables"])
            self.tamper(query["query"], query["variables"], data)
            return 200, json.dumps({"data": data}).encode()
        if method == "POST":
            return 201, b'{"number": 7}'
        return 200, json.dumps([{"sha": self.head}] if "/commits?" in path else []).encode()


def collected():
    """What a collection of the full target gives, key by key."""
    times = {"created_at": "2026-11-01T10:00:00Z", "updated_at": "2026-12-28T10:00:00Z"}
    dates = {"created_at": "2026-11-02T10:00:00Z", "updated_at": "2026-12-02T10:00:00Z"}
    ages = {"created_at": "2026-10-01T10:00:00Z", "updated_at": "2026-12-03T10:00:00Z"}
    here, main = "github.com/Team/project", {"committed_at": "2026-12-04T10:00:00Z", "ahead": 0, "behind": 0}
    return {
        "schema": "cleaners.github/1", "repo": here, "collected_at": "2026-12-29T03:00:00Z", "default_branch": "main",
        "pulls": [
            {"number": 1, "draft": False, **times, "updated_at": "2026-11-16T10:00:00Z", "head_ref": "task/1",
             "head_sha": f"{1:040x}", "base_ref": "main", "mergeable": "conflicting", "review_decision": "none",
             "labels": ["a", "b", "c"], "milestone": 1},
            {"number": 2, "draft": True, **times, "head_ref": "task/2", "head_sha": f"{2:040x}", "base_ref": "main",
             "mergeable": "mergeable", "review_decision": "approved", "labels": [], "milestone": None},
            {"number": 3, "draft": False, **times, "head_ref": "task/3", "head_sha": f"{3:040x}", "base_ref": "release",
             "mergeable": "mergeable", "review_decision": "review_required", "labels": ["a"], "milestone": None}],
        "issues": [
            {"number": 4, **dates, "labels": ["x", "y", "z"], "assignees": ["ana", "bot", "caio"], "milestone": None,
             "blocked_by": [{"repo": here, "number": 5, "state": "open"},
                            {"repo": "github.com/other/place", "number": 5, "state": "closed"},
                            {"repo": here, "number": 6, "state": "open"}]},
            {"number": 5, **dates, "labels": [], "assignees": [], "milestone": 1, "blocked_by": []},
            {"number": 6, **dates, "labels": [], "assignees": [], "milestone": None, "blocked_by": []}],
        "milestones": [
            {"number": 1, "state": "open", "due_on": "2026-12-01T08:00:00Z", **ages, "closed_at": None, "open_issues": 1,
             "closed_issues": 0},
            {"number": 2, "state": "closed", "due_on": None, **ages, "closed_at": "2026-12-03T10:00:00Z", "open_issues": 0,
             "closed_issues": 4},
            {"number": 3, "state": "open", "due_on": None, **ages, "closed_at": None, "open_issues": 0, "closed_issues": 2}],
        "branches": [
            {"name": "main", "sha": "a" * 40, **main, "protected": False, "pulls": []},
            {"name": "release", "sha": "a" * 40, **main, "protected": True, "pulls": []},
            {"name": "task/done", "sha": "b" * 40, **main, "ahead": 3, "behind": 9, "protected": False, "pulls": [
                {"number": 9, "state": "closed", "head_sha": "b" * 40, "base_ref": "main", "merged_at": None},
                {"number": 10, "state": "closed", "head_sha": "b" * 40, "base_ref": "main", "merged_at": None},
                {"number": 12, "state": "merged", "head_sha": "b" * 40, "base_ref": "main",
                 "merged_at": "2026-12-05T10:00:00Z"}]}]}


class Connection:
    """One request. fail is (where, what): an error raised there, a status, or a function that changes the good body."""

    def __init__(self, hub, fail):
        self.hub, self.fail = hub, fail or ("", None)
        self.reached("connect")

    def reached(self, where):
        if self.fail[0] == where:
            raise self.fail[1](f"{WORDS} {TOKEN}")

    def request(self, method, path, body=None, headers=None):
        self.hub.sent.append((method, path, body))
        words = asked(method, path, body)
        if headers["Authorization"] != f"Bearer {self.hub.token}":
            words += " with another token"
            self.hub.wrong.append(words)
        self.hub.note(words, *([json.loads(body)] if body and path != "/graphql" else []))
        self.sent = method, path, body
        self.reached("send")

    def getresponse(self):
        self.reached("answer")
        try:
            self.status, self.body = self.hub.reply(*self.sent)
        except Exception as error:  # the collector would take it for a failed request
            self.hub.wrong.append(repr(error))
            raise
        if self.fail[0] == "status":
            # The data is there as well, so only the status tells.
            self.status, self.body = self.fail[1], json.dumps(json.loads(self.body) | {"message": f"{WORDS} {TOKEN}"}).encode()
        elif self.fail[0] == "body":
            self.body = self.fail[1](self.body)
        return self

    def read(self):
        self.reached("read")
        return self.body

    def close(self):
        self.reached("close")


class Clock:
    """What inputs.py knows of time. It moves only when told, and jumps at one look when asked."""

    def __init__(self):
        self.now, self.looks, self.jump, self.waits = 1000.0, 0, None, []

    def monotonic(self):
        self.looks += 1
        if self.looks == self.jump:
            self.now += 301
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    def gmtime(self):
        return time.gmtime(1798513200.9 + self.now - 1000)  # 2026-12-29T03:00:00.9Z

    strftime = staticmethod(time.strftime)


def beside(errors):
    return lambda body: json.dumps(json.loads(body) | {"errors": errors}).encode()


# Each way a request can fail, and the reason it leaves.
UNUSABLE, REFUSED = "no usable answer from GitHub ({})", "GitHub answered with an error or without data"
FAILURES = [((where, error), UNUSABLE.format(error.__name__))
            for where in ("connect", "send", "answer", "read") for error in (OSError, RuntimeError)] \
    + [(("status", status), f"GitHub answered with status {status}") for status in (301, 401, 403, 404, 500, 502)] \
    + [(("body", lambda _, body=body: body.encode()), why) for body, why in (
        (WORDS, UNUSABLE.format("JSONDecodeError")), ("", UNUSABLE.format("JSONDecodeError")), (f'["{WORDS}"]', REFUSED),
        ("null", REFUSED), (f'{{"message": "{WORDS}"}}', REFUSED), ('{"data": null}', REFUSED))] \
    + [(("body", beside(errors)), REFUSED) for errors in ([{"message": f"{WORDS} {TOKEN}"}], [], None)]


class Turn(typing.NamedTuple):
    """What one cleaner's turn leaves: its outcome, or None when it was cut before its record; its collector's requests; the
    sections in its detector's file, [] without a file, or None when it did not start on the target; what it found; and the reason
    of its FAILED or BLOCKED line. What was found goes to the issue at report, unless there is such a line."""
    name: str
    end: str | None
    asks: list = []
    gets: list | None = None
    found: str = ""
    why: str = ""


class Inputs(Base):
    """Each test is named after its rows in the case table of issue #42, or of issue #43 for K1 to K9."""

    def setUp(self):
        super().setUp()
        self.folder = self.folder.resolve()
        self.enterContext(one_way())
        self.targets, self.noted, self.found, self.started, self.real_run = 0, 0, None, [], cleaner.run_detector
        self.patch(mock.patch.object(cleaner, "run_detector", self.running))
        (self.folder / "temp").mkdir()
        self.patch(mock.patch.object(tempfile, "tempdir", str(self.folder / "temp")))
        self.git("remote", "add", "origin", "git@github.com:Team/project.git")
        self.patch(mock.patch.dict(os.environ, GH_TOKEN=TOKEN, GITHUB_TOKEN=""))
        self.fresh()
        self.enable()
        self.addCleanup(lambda: self.assertEqual(self.hub.wrong, []))

    def assertEqual(self, first, second, msg=None):
        """Also tells true from 1, at any depth, as the JSON text that a detector reads does."""
        super().assertEqual(first, second, msg)
        plain = lambda other: sorted(map(repr, other)) if isinstance(other, (set, frozenset)) else repr(other)
        super().assertEqual(*(json.dumps(value, sort_keys=True, default=plain) for value in (first, second)), msg)

    def patch(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def fresh(self):
        """A full target on a GitHub nobody has asked yet, a clock at its start and no run so far."""
        if hasattr(self, "hub"):
            self.assertEqual(self.hub.wrong, [])
        self.hub, self.clock, self.whole = Hub(), Clock(), collected()
        self.hub.note = self.note
        self.patch(mock.patch("http.client.HTTPSConnection", self.hub))
        self.patch(mock.patch.object(inputs, "time", self.clock))
        shutil.rmtree(cleaner.RUNS, ignore_errors=True)
        return self.hub

    def fresh_repo(self):
        self.targets += 1
        self.repo = self.folder / f"target{self.targets}"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("remote", "add", "origin", "git@github.com:Team/project.git")
        return self.fresh()

    def look(self, name, needs=None, code="", card=CARD):
        self.make(name, PASSES + code, ("" if needs is None else f"inputs = {json.dumps(needs)}\n") + card)

    def commit(self):
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x", "--allow-empty")
        self.hub.head = self.git("rev-parse", "HEAD").strip()

    def enable(self, *names, level="shadow", never=(), more="", lists={}, off=()):
        """The rules list all four inputs for each name, or what lists has for it, None for no key. Those in off are disabled."""
        outputs = "outputs = { issue = 1 }\n" if level == "report" else ""
        self.add({"README.md": "x", ".cleaners.toml": f'[privacy]\nproviders = ["claude"]\nnever_read = {json.dumps(never)}\n'
                  + "".join(f'[cleaners.{name}]\nenabled = {json.dumps(name not in off)}\nlevel = "{level}"\n{outputs}'
                            + (f"inputs = {json.dumps(listed)}\n" if (listed := lists.get(name, NEEDS)) is not None else "")
                            for name in names) + more})
        self.commit()

    def note(self, *what):
        """Add a line to the log of a run, with the turn it fell in: how many the ledger had before. A killed run leaves it too."""
        self.noted += 1
        ledger = cleaner.RUNS / "ledger.jsonl"
        turn = ledger.read_bytes().count(b"\n") if ledger.exists() else 0
        with open(cleaner.RUNS.parent / "log", "a") as log:
            log.write(json.dumps([turn, *what]) + "\n")

    def running(self, command, *args, **more):
        """cleaner.run_detector, but a detector that starts on the target is noted, with its file, whole, or None without one.

        started has every detector, on a planted case too, with its stdin.
        When the test has set found, each detector's answer is given here, and no process starts for it.
        """
        if not str(command[-1]).endswith("detect.py") or "cwd" not in more:
            return self.real_run(command, *args, **more)
        folder, answer = pathlib.Path(more["cwd"]), self.found
        self.started.append([pathlib.Path(command[-1]).parent.name, more["input"]])
        if (folder / ".cleaners.toml").exists():
            file = folder / ".cleaners-input/github.json"
            self.note("detector", pathlib.Path(command[-1]).parent.name, json.loads(file.read_text()) if file.exists() else None)
        elif answer is not None:
            answer = "README.md\n" if (folder / "README.md").exists() else ""
        if answer is None:
            return self.real_run(command, *args, **more)
        return subprocess.CompletedProcess(command, 0, answer, "")

    def command(self):
        return cleaner.main(["cleaner.py", "run", str(self.repo)])

    def left(self, run):
        """All that one run leaves: how it ended (the exit code, or the error that left the command), the lines it printed, on
        each of the two streams, the ledger, the log, the other files in runs/, what is new in the temporary folder, and what
        changed in the target's folder, .git included. In a printed line a note is NOTE only when its file is there.

        The log has, in one order and each with its turn, every request, reads and the destination's too, with a word when its
        token is not the hub's, and every detector that started on the target, with its whole file. Not looked at here:
        - the time and the version in the ledger, and a note's whole name: they change from run to run and are not this item's;
        - a request's time and its other headers, and a connection nothing was sent through: L5 has the time, T1 the last;
        - what a detector gets on stdin and as its environment: G7 and T3;
        - a scheduled run's own state and what it prints, which the routine drops: S3 reads the slot;
        - what a killed run leaves in the temporary folder, which is not promised to go.
        """
        def state():
            return {path: (info.st_mode, info.st_size, info.st_mtime_ns) for folder, folders, files in os.walk(self.repo)
                    for path in (folder, *(os.path.join(folder, name) for name in folders + files))
                    for info in (os.lstat(path),)}
        here, before, temporary = cleaner.RUNS.parent, state(), {*os.listdir(tempfile.gettempdir())}
        (here / "log").write_text("")
        self.noted = 0
        with open(here / "printed", "w", buffering=1) as out, open(here / "told", "w", buffering=1) as err, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                ended = run()
            except AssertionError:  # run's own check, whose words say what was wrong
                raise
            except Exception as error:
                ended = type(error)
        printed = re.sub(re.escape(str(cleaner.RUNS)) + r"/\S+\.txt", lambda path: "NOTE" if os.path.isfile(path[0]) else path[0],
                         (here / "printed").read_text())
        files = sorted(cleaner.RUNS.iterdir()) if cleaner.RUNS.exists() else []
        after = state()
        return {"ended": ended, "printed": printed.splitlines(), "told": (here / "told").read_text().splitlines(),
                "ledger": [{key: entry[key] for key in entry if key not in ("ts", "version")} for entry in self.ledger()],
                "log": [json.loads(line) for line in (here / "log").read_text().splitlines()],
                "notes": [[file.stem.split("-")[-1], file.read_text()] for file in files if file.name != "ledger.jsonl"],
                "temporary": [] if ended == -signal.SIGKILL else sorted({*os.listdir(tempfile.gettempdir())} - temporary),
                "target": sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))}

    maxDiff = None

    def assertLeft(self, *turns, level="shadow", ended=None, printed=(), told=(), run=None,
                   start="2026-12-29T03:00:00Z", repo="github.com/Team/project"):
        """The run, `cleaner.py run` when none is given, leaves all that these turns leave, and nothing else.

        ended is 0, or 1 when a turn failed or was blocked, unless given. printed is what follows the turns' own lines, or None for a run
        whose lines are dropped, and told is what goes to stderr. start is the time of START, which every file has, whatever its
        turn. The values of a file are those of self.whole.
        """
        lines, ledger, log, notes = [], [], [], []
        for turn in turns:
            tell = lambda *what: log.append([len(ledger), *what])
            for ask in turn.asks:
                tell(ask)
            if turn.gets is not None:
                tell("detector", turn.name, self.handed(*turn.gets) | {"collected_at": start} if turn.gets else None)
            if turn.end is None:  # the turn was cut before its record
                continue
            if turn.found:
                notes.append([turn.name, turn.found + "\n"])
                lines += [f"{turn.name}: {'would report' if level == 'shadow' else 'found'} 1, noted in NOTE", f"  {turn.found}"]
            if turn.why:
                lines.append(f"{turn.name}: {turn.end.upper()}, {turn.why}")
            elif not turn.found:
                lines.append(f"{turn.name}: nothing to do")
            elif level == "report":
                tell("GET /repos/Team/project/commits?per_page=1")
                tell("GET /repos/Team/project/issues?state=open&per_page=100&page=1")
                tell("POST /repos/Team/project/issues", {
                    "title": f"Cleaner {turn.name}: findings",
                    "body": f"The cleaner `{turn.name}` found 1:\n\n    {turn.found}"})
                lines.append(f"{turn.name}: opened https://github.com/Team/project/issues/7")
            lines.append(f"{turn.name}: {'a test run, ' if level == 'shadow' else ''}no evidence for a higher level: that takes a "
                         "committed cleaner, with nothing changed or new in this folder, and a repo with a remote address")
            ledger.append({"cleaner": turn.name, "repo": repo, "level": level, "outcome": turn.end,
                           "cost_usd": 0, "evidence": False})
        if ended is None:
            ended = int(any(turn.end in ("failed", "blocked") for turn in turns))
        left = self.left(run or self.command)
        self.assertEqual(left, {
            "ended": ended, "printed": [] if printed is None else lines + [*printed], "told": [*told], "ledger": ledger,
            "log": log, "notes": notes, "temporary": [], "target": []})
        self.assertEqual(self.hub.wrong, [])
        return left

    @contextlib.contextmanager
    def folders(self):
        """The temporary folders that are made meanwhile. None is left at the end."""
        made, real = [], tempfile.mkdtemp

        def making(*args, **more):
            made.append(real(*args, **more))
            return made[-1]
        with mock.patch.object(tempfile, "mkdtemp", making):
            yield made
        self.assertEqual([path for path in made if os.path.lexists(path)], [])

    def assertEverything(self, *turns, planted=(), **more):
        """assertLeft, and what it does not look at: every start of a detector, how many temporary folders were made, the bytes of
        the target's files, that no connection was opened without a request, the version in the ledger and the notes' whole names.

        A detector that got its file also ran on its two planted cases, and so did those in planted, which got no further than
        the copy. Returns all of it but the time, so that two runs can be compared.
        """
        held = lambda: {path: path.read_bytes() for path in self.repo.rglob("*") if path.is_file()}
        before, first, starts = held(), len(self.started), []
        for name, gets in ((turn.name, turn.gets) for turn in turns if turn.gets is not None or turn.name in planted):
            starts += [[name, None]] * 2 + ([] if gets is None else [[name, sorted(gets) or None]])
        given, real = [], self.running

        def running(command, *args, **options):
            if str(command[-1]).endswith("detect.py") and "cwd" in options:  # the look for evidence names that file too
                file = pathlib.Path(options["cwd"], ".cleaners-input/github.json")
                given.append([pathlib.Path(command[-1]).parent.name,
                              sorted({*json.loads(file.read_text())} & {*SECTIONS}) if file.exists() else None])
            return real(command, *args, **options)
        with self.folders() as made, mock.patch.object(cleaner, "run_detector", running):
            left = self.assertLeft(*turns, **more)
        self.assertEqual(given, starts)
        self.assertEqual(len(made), 3 * len({name for name, _ in starts}))
        self.assertEqual(held() == before, True)
        self.assertEqual(self.hub.tries, len(self.hub.sent))
        self.assertEqual([entry["version"] for entry in self.ledger()], [cleaner.version()] * len(left["ledger"]))
        names = [file.name for file in sorted(cleaner.RUNS.glob("*.txt"))]
        for name, (owner, _) in zip(names, left["notes"], strict=True):
            self.assertRegex(name, rf"^\d{{8}}T\d{{12}}-Team-project-{owner}\.txt$")
        return left | {"given": given, "started": self.started[first:], "sent": self.hub.sent, "folders": len(made)}

    def copied(self, name="copy"):
        """Code of a detector that keeps its file where the test can read it, and that place."""
        file = self.folder / name
        file.unlink(missing_ok=True)
        return f"import shutil; shutil.copy('.cleaners-input/github.json', {str(file)!r})\n", file

    def handed(self, *sections):
        """The file of a cleaner that needs these sections, and what a collection of them gives."""
        return {key: value for key, value in self.whole.items() if key not in SECTIONS or key in sections}

    def assertHolds(self, file, *sections):
        """A real detector read, whole, the file of a cleaner that needs these sections."""
        self.assertEqual(json.loads(file.read_text()), self.handed(*sections))

    @contextlib.contextmanager
    def failing(self, error, owner, name, wanted=lambda *args: True, number=1):
        """The given call of owner.name whose arguments are wanted raises an error that says nothing, and no other does."""
        real, calls, raised = getattr(owner, name), itertools.count(1), []

        def call(*args, **more):
            if wanted(*args) and next(calls) == number:
                raised.append(number)
                raise error()
            return real(*args, **more)
        with mock.patch.object(owner, name, call):
            yield
        self.assertEqual(raised, [number])

    def collect(self, *sections):
        """A collection. Whatever becomes of it, it prints nothing and leaves no file in runs/, each of its requests is a query:
        answer knows no document but the constants, and the file a detector gets of it holds what this returns."""
        out, before = io.StringIO(), sorted(cleaner.RUNS.rglob("*"))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            collected = cleaner.collect(self.repo, [f"github.{section}" for section in sections or SECTIONS], {})
            if there := [f"github.{section}" for section in SECTIONS if section in collected[0]]:
                with tempfile.TemporaryDirectory() as folder:
                    cleaner.hand_over(folder, self.repo, there, dict(zip(("snapshot", "missing"), collected)))
                    file = pathlib.Path(folder, ".cleaners-input/github.json").read_text()
                self.assertEqual(json.loads(file), collected[0])
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(sorted(cleaner.RUNS.rglob("*")), before)
        self.assertEqual({call[:2] for call in self.hub.sent} - {("POST", "/graphql")}, set())
        return collected

    def requests(self):
        """Every request so far, in order and in words."""
        return [asked(*call) for call in self.hub.sent]

    def assertMissing(self, collected, *sections, asked=SECTIONS):
        """These sections, and no other, have a reason and no value, the others are whole, and a cleaner that needs one of these
        ends failed."""
        snapshot, missing = collected
        self.assertEqual(sorted(missing), sorted(sections))
        there = {*asked} - {*sections}
        self.assertEqual(snapshot, self.handed(*there) if there or snapshot else {})  # {} when START failed
        self.assertNotIn(WORDS, repr(collected))
        self.assertNotIn(TOKEN, repr(collected))
        for section in sections:
            self.assertTrue(missing[section].strip())
            if not (cleaner.CLEANERS / f"needs-{section}").exists():
                self.look(f"needs-{section}", [f"github.{section}"])
        shutil.rmtree(cleaner.RUNS, ignore_errors=True)
        with mock.patch.multiple(cleaner, run_cases=lambda name: [], version=lambda: "unknown", detect=None):
            self.assertLeft(*(Turn(f"needs-{section}", "failed", why=f"github.{section} was not collected: {missing[section]}")
                              for section in sections), ended=["failed"] * len(sections), run=lambda: [cleaner.run_one(
                f"needs-{section}", self.repo, lambda path: False, {"level": "shadow", "inputs": NEEDS}, "",
                {"snapshot": snapshot, "missing": missing})[0]["outcome"] for section in sections])

    # Planted cases

    def assertTested(self, detector, card, *printed, told=()):
        """`test` of a cleaner with this card prints these lines and no other, exits as they say, and leaves nothing."""
        shutil.rmtree(cleaner.CLEANERS / "look", ignore_errors=True)
        self.make("look", detector, card)
        self.assertLeft(ended=int(bool(told) or "FAILED" in str(printed)), printed=printed, told=told,
                        run=lambda: cleaner.main(["cleaner.py", "test", "look"]))

    REFUSES = 'problem = "x"\n[cases.refused]\nrefuses = true\nfiles = {"no.txt" = "x"}\n' + CARD.split("\n", 1)[1]

    def test_a4_an_unknown_input_is_refused_with_the_known_names(self):
        for bad in ('["github.checks"]', '"github.pulls"', "[1]", '[["github.pulls"]]', '["github.pull"]', '["pulls"]',
                    '["GitHub.pulls"]', '["github.pulls", "github.checks"]'):
            with self.subTest(bad):
                self.assertTested(PASSES, f"inputs = {bad}\n{CARD}", told=[
                    "cleaner.toml: `inputs` is a list that takes only github.pulls, github.issues, github.milestones, "
                    "github.branches"])

    def test_b1_b2_b4_a_refusal_case_passes_only_with_a_refusal(self):
        checked, place = "the detector could not check: ", cleaner.CLEANERS / "look/detect.py"
        for ending, found in (
                ("sys.exit('no data')", None),
                ("print('a line')", "['a line']"), ("print('a line'); sys.exit('no data')", checked + "no data"), ("", "[]"),
                ("raise ValueError('no data')", f"{checked}Traceback (most recent call last):\n"
                 f'  File "{place}", line 3, in <module>\n    raise ValueError(\'no data\')\nValueError: no data'),
                ("sys.exit(1)", checked), ("sys.exit('two\\nlines')", checked + "two\nlines"),
                ("import time; time.sleep(60)", "the detector took more than 300 seconds")):
            detector = f"import os, sys\nif os.path.exists('no.txt'):\n    {ending or 'pass'}\n" \
                       "elif os.path.exists('README.md'): print('README.md')\n"
            # Only the sleeper gets a short time: on a busy machine another detector may need more to start.
            hasty = lambda command, *, timeout, real=cleaner.run_detector, **more: real(
                command, timeout=1 if "sleep" in ending and more["input"] == "no.txt" else timeout, **more)
            verdict = ["look / refused: ok"] if found is None else \
                ["look / refused: FAILED", "  expected: a refusal", *f"  found:    {found}".splitlines()]
            with self.subTest(ending), mock.patch.object(cleaner, "run_detector", hasty):
                self.assertTested(detector, self.REFUSES, *verdict, "look / a: ok", "look / b: ok")

    def test_b6_a_refusal_where_lines_are_due_fails_that_case_alone(self):
        self.assertTested("import os, sys\nif os.path.exists('README.md'): sys.exit('no idea')", CARD, "look / a: FAILED",
                          "  expected: ['README.md']", "  found:    the detector could not check: no idea", "look / b: ok")

    def test_b7_a_refusal_in_one_cleaner_does_not_stop_the_next(self):
        self.make("first", "raise SystemExit('no idea')")
        self.make("second", PASSES)
        found = "  found:    the detector could not check: no idea"
        self.assertLeft(ended=1, run=lambda: cleaner.main(["cleaner.py", "test"]), printed=[
            "first / a: FAILED", "  expected: ['README.md']", found, "first / b: FAILED", "  expected: []", found,
            "second / a: ok", "second / b: ok"])
        self.assertEqual(self.started, [["first", "README.md"], ["first", "b.txt"], ["second", "README.md"], ["second", "b.txt"]])

    def test_b8_a_case_has_expected_lines_or_a_refusal(self):
        good = 'expected = ["README.md"]\n'
        self.assertIn(good, CARD)
        for bad in ("refuses = false\n", 'refuses = "yes"\n', "refuses = 1\n", good + "refuses = true\n",
                    good + "refuses = false\n", ""):
            with self.subTest(bad):
                self.assertTested(PASSES, CARD.replace(good, bad), told=[
                    "cleaner.toml: case a needs `expected`, a list of lines of text, or `refuses = true`, and `files`, a table "
                    "from each file's path inside the case to its text"])

    def test_b9_a_refusal_case_is_not_the_case_without_a_problem(self):
        self.assertTested(PASSES, self.REFUSES.split("[cases.b]")[0],
                          told=["cleaner.toml: needs a case with a problem and a case without one"])

    def test_b10_a_cleaner_that_fails_its_refusal_case_does_not_run(self):
        self.look("look", card=self.REFUSES)
        for level in ("shadow", "report"):
            self.fresh()
            self.enable("look", level=level)
            with self.subTest(level), mock.patch.object(cleaner, "tracked") as listing, \
                    mock.patch.object(cleaner, "copy_readable") as folder, mock.patch.object(cleaner, "copy_commit") as commit:
                self.assertLeft(Turn("look", "failed", why="it fails its own cases (refused); see: python3 cleaner.py test look"),
                                level=level)
                self.assertEqual([read.called for read in (listing, folder, commit)], [False] * 3)
                self.assertEqual(self.hub.tries, 0)

    # The collection: values

    def test_c1_the_full_target_key_by_key(self):
        snapshot, missing = self.collect()
        self.assertEqual(missing, {})
        self.assertEqual(snapshot, self.whole)

    def test_c2_the_review_decisions(self):
        words = [None, "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"]
        self.hub.pulls = [pull(n, reviewDecision=word) for n, word in enumerate(words, 1)]
        self.assertEqual([entry["review_decision"] for entry in self.collect("pulls")[0]["pulls"]],
                         ["none", "approved", "changes_requested", "review_required"])

    def merges(self, *states):
        self.hub.pulls = [pull(n, mergeable=state) for n, state in enumerate(states, 1)]
        return [entry["mergeable"] for entry in self.collect("pulls")[0]["pulls"]]

    def test_c3_c4_c5_a_merge_state_still_unknown_is_read_once_more(self):
        self.hub.again = {"PR_1": "CONFLICTING", "PR_3": "MERGEABLE"}
        self.hub.tamper = lambda document, variables, data: document == inputs.AGAIN and data["nodes"].reverse()
        self.assertEqual(self.merges("UNKNOWN", "CONFLICTING", "UNKNOWN"), ["conflicting", "conflicting", "mergeable"])
        self.assertEqual(self.clock.waits, [10])
        self.assertEqual(self.requests(), ["START", "PULLS", "PULLS cursor 2", "AGAIN PR_1 PR_3"])
        self.fresh().again = {}
        self.assertEqual(self.merges("UNKNOWN", "MERGEABLE"), ["unknown", "mergeable"])
        self.assertEqual((self.clock.waits, self.requests()), ([10], ["START", "PULLS", "AGAIN PR_1"]))
        self.fresh()
        self.assertEqual(self.merges("CONFLICTING", "MERGEABLE"), ["conflicting", "mergeable"])
        self.assertEqual((self.clock.waits, self.requests()), ([], ["START", "PULLS"]))

    def test_c6_the_second_read_asks_for_50_at_a_time(self):
        self.hub.size, ids = 50, [f"PR_{n}" for n in range(1, 52)]
        self.hub.again = dict.fromkeys(ids, "MERGEABLE")
        self.assertEqual(self.merges(*["UNKNOWN"] * 51), ["mergeable"] * 51)
        self.assertEqual(self.clock.waits, [10])
        self.assertEqual(self.requests(), ["START", "PULLS", "PULLS cursor 50", " ".join(["AGAIN", *ids[:50]]), "AGAIN PR_51"])

    def test_c23_a_second_read_that_lacks_a_pull_request(self):
        first = {"id": "PR_1", "mergeable": "MERGEABLE"}
        for nodes in ([first], [first, first], [first, None], None):
            with self.subTest(nodes):
                self.fresh().pulls = [pull(1, mergeable="UNKNOWN"), pull(2, mergeable="UNKNOWN")]
                self.hub.tamper = lambda document, _, data: document == inputs.AGAIN and data.update(nodes=nodes)
                self.assertMissing(self.collect(), "pulls")

    def test_c7_c8_the_counters_and_dates_of_a_milestone(self):
        self.hub.milestones = [milestone(1, open=1, due="2026-12-01T08:00:00Z"), milestone(2), milestone(3, "CLOSED", closed=2),
                               milestone(4, "CLOSED", due="2026-12-02T08:00:00Z")]
        self.hub.pulls = [pull(5, milestone={"number": 1}), pull(6, milestone={"number": 2})]  # they count nowhere
        rows = self.collect("pulls", "milestones")[0]["milestones"]
        self.assertEqual([(row["state"], row["due_on"], row["closed_at"], row["open_issues"], row["closed_issues"]) for row in rows],
                         [("open", "2026-12-01T08:00:00Z", None, 1, 0), ("open", None, None, 0, 0),
                          ("closed", None, "2026-12-03T10:00:00Z", 0, 2),
                          ("closed", "2026-12-02T08:00:00Z", "2026-12-03T10:00:00Z", 0, 0)])
        # The only counters asked for are those of issues.
        self.assertEqual(re.findall(r"(\w+): (\w+)\(states: (\w+), first: 1\) { totalCount }", inputs.MILESTONES),
                         [("open", "issues", "OPEN"), ("closed", "issues", "CLOSED")])
        self.assertEqual(len(re.findall(r"count|progress|pullRequests", inputs.MILESTONES, re.I)), 2)

    def test_c9_c10_blockers_and_assignees(self):
        blockers = [{"number": 5, "state": state, "repository": {"nameWithOwner": name}}
                    for state, name in (("OPEN", SLUG), ("CLOSED", "other/place"))]
        self.hub.issues = [issue(1, blockedBy=blockers), issue(2, assignedActors=[{"login": "ana"}]),
                           issue(3, assignedActors=[{"login": "robot[bot]"}])]
        snapshot = self.collect("issues")[0]
        self.assertEqual(snapshot["issues"][0]["blocked_by"], [
            {"repo": snapshot["repo"], "number": 5, "state": "open"},
            {"repo": "github.com/other/place", "number": 5, "state": "closed"}])
        self.assertEqual(snapshot["repo"], "github.com/Team/project")
        self.assertEqual([entry["assignees"] for entry in snapshot["issues"]], [[], ["ana"], ["robot[bot]"]])

    def test_c11_c12_c13_a_branch_beside_the_default_one(self):
        self.hub.branches = [
            branch("a", compare={"aheadBy": 9, "behindBy": 3}), branch("b", compare=None), branch("c"),
            branch("d", branchProtectionRule={"id": "x"}), branch("e", refUpdateRule={"pattern": "e"}),
            branch("f", rules={"totalCount": 1})]
        rows = self.collect("branches")[0]["branches"]
        self.assertEqual([(row["ahead"], row["behind"]) for row in rows[:3]], [(3, 9), (None, None), (0, 0)])
        self.assertEqual([row["protected"] for row in rows], [False, False, False, True, True, True])

    def test_c14_rules_github_does_not_show_are_not_zero(self):
        self.hub.branches[0]["rules"] = None
        self.assertMissing(self.collect(), "branches")

    def test_c15_c16_the_pull_requests_of_a_branch(self):
        fork = {"isCrossRepository": True, "headRepository": {"nameWithOwner": "someone/project"}}
        self.hub.branches = [branch("a", associatedPullRequests=[
            came(1, "OPEN"), came(2, "MERGED", **fork), came(3, "CLOSED"), came(4, "MERGED"),
            came(5, "OPEN", isCrossRepository=True, headRepository=None)])]
        row = {"head_sha": "b" * 40, "base_ref": "main", "merged_at": None}
        self.assertEqual(self.collect("branches")[0]["branches"][0]["pulls"], [
            {"number": 1, "state": "open", **row}, {"number": 3, "state": "closed", **row},
            {"number": 4, "state": "merged", **row, "merged_at": "2026-12-05T10:00:00Z"}])
        self.fresh().branches[2]["associatedPullRequests"][0]["isCrossRepository"] = True
        self.assertMissing(self.collect(), "branches")

    def test_c17_names_are_kept_as_given(self):
        name = "a\u0085b c dé�"
        self.hub.branches[0]["name"] = self.hub.pulls[0]["baseRefName"] = name
        self.hub.pulls[0]["labels"] = named(*[name] * 3)
        self.whole["branches"][0]["name"] = self.whole["pulls"][0]["base_ref"] = name
        self.whole["pulls"][0]["labels"] = [name] * 3
        code, file = self.copied()
        self.look("look", NEEDS, code)
        self.enable("look")
        self.assertLeft(Turn("look", "noop", ["START", *itertools.chain(*ASKS.values())], SECTIONS))
        raw = file.read_bytes()
        self.assertTrue(raw.isascii())
        self.assertEqual(len(raw.splitlines()), 1)
        self.assertHolds(file, *SECTIONS)

    def test_c18_c21_a_value_out_of_shape_leaves_its_section_out(self):
        odd = "a\ud800"
        null = lambda wanted, change: lambda hub: setattr(
            hub, "tamper", lambda document, _, data: document == wanted and change(data["repository"]["page"]))
        for section, change in (
                ("branches", lambda hub: hub.branches[0].update(name=odd)),
                ("pulls", lambda hub: hub.pulls[0].update(baseRefName=odd)),
                ("pulls", lambda hub: hub.pulls[0].update(labels=named(odd))),
                ("issues", lambda hub: hub.issues[0].update(labels=named(odd))),
                ("pulls", lambda hub: hub.pulls[1].update(mergeable="NEW")),
                ("pulls", lambda hub: hub.pulls[1].update(reviewDecision="NEW")),
                ("milestones", lambda hub: hub.milestones[0].update(state="NEW")),
                ("branches", lambda hub: hub.branches[2]["associatedPullRequests"][0].update(state="NEW")),
                ("issues", lambda hub: hub.issues[0]["blockedBy"][0].update(state="NEW")),
                ("pulls", lambda hub: hub.pulls[0].update(number=True)),
                ("milestones", lambda hub: hub.milestones[0]["open"].update(totalCount=True)),
                ("branches", lambda hub: hub.branches[0]["rules"].update(totalCount=False)),
                ("branches", lambda hub: hub.branches[0]["compare"].update(aheadBy="3")),
                ("pulls", lambda hub: hub.pulls[0].update(isDraft=None)),
                ("branches", lambda hub: hub.branches[2]["associatedPullRequests"][0].update(isCrossRepository=0)),
                ("pulls", lambda hub: hub.pulls[0].update(updatedAt="2026-12-28T10:00:00+00:00")),
                ("issues", lambda hub: hub.issues[0].update(createdAt="2026-12-28")),
                ("milestones", lambda hub: hub.milestones[0].update(dueOn="")),
                ("branches", lambda hub: hub.branches[2]["associatedPullRequests"][2].update(mergedAt=None)),
                ("branches", lambda hub: hub.branches[0].update(name="")),
                ("pulls", lambda hub: hub.pulls[0].update(headRefOid="")),
                ("issues", lambda hub: hub.issues[0]["assignedActors"].insert(0, {"login": None})),
                ("issues", null(inputs.ISSUES, lambda page: page["nodes"][0].update(milestone={}))),
                ("pulls", null(inputs.PULLS, lambda page: page["nodes"].append(None))),
                ("issues", null(inputs.ISSUES, lambda page: page["nodes"][0]["labels"]["nodes"].append(None))),
                ("pulls", null(inputs.PULLS, lambda page: page.update(nodes=None))),
                ("issues", null(inputs.ISSUES, lambda page: page["nodes"][0]["blockedBy"].update(nodes=None))),
                ("milestones", null(inputs.MILESTONES, lambda page: page.update(nodes={})))):
            with self.subTest(section, line=change.__code__.co_firstlineno):
                change(self.fresh())
                self.assertMissing(self.collect(), section)

    def test_c19_the_clock_of_the_file_is_from_before_the_first_request(self):
        self.hub.before = lambda number: self.clock.sleep(7)
        self.assertEqual(self.collect()[0]["collected_at"], "2026-12-29T03:00:00Z")

    def test_c20_the_catalog_reads_the_full_target(self):
        code, file = self.copied()
        self.look("look", NEEDS, code)
        self.enable("look")
        self.assertLeft(Turn("look", "noop", ["START", *itertools.chain(*ASKS.values())], SECTIONS))
        folder = self.folder / "work"
        (folder / ".cleaners-input").mkdir(parents=True)
        file.rename(folder / ".cleaners-input/github.json")
        with mock.patch.object(cleaner, "CLEANERS", ROOT / "cleaners"):
            found = {name: cleaner.detect(name, folder, []) for name in
                     ("orphan-branches", "pr-conflicts", "stale-pr", "milestone-health")}
        self.assertEqual(found, {
            "orphan-branches": ["branch task/done: landed in main by pr#12, no commit since"],
            "pr-conflicts": ["pr#1: conflicts with main"], "stale-pr": ["pr#1: no update since 2026-11-16"],
            "milestone-health": ["milestone#1: past its due date 2026-12-01 with open issues",
                                 "milestone#3: every issue closed, milestone still open"]})

    def test_c22_a_section_with_nothing_in_it_is_there(self):
        self.hub.pulls = self.hub.issues = self.hub.milestones = []
        snapshot, missing = self.collect("pulls", "issues", "milestones")
        self.assertEqual((snapshot["pulls"], snapshot["issues"], snapshot["milestones"], missing), ([], [], [], {}))

    # The collection: pages and limits

    def test_p1_every_page_of_a_section_once(self):
        for count, requests in ((50, 1), (51, 2)):
            with self.subTest(count):
                self.fresh().size = 50
                self.hub.pulls = [pull(n) for n in range(1, count + 1)]
                self.assertEqual([entry["number"] for entry in self.collect("pulls")[0]["pulls"]], list(range(1, count + 1)))
                self.assertEqual(self.requests(), ["START", "PULLS", "PULLS cursor 50"][:1 + requests])
                self.assertEqual([sent["after"] for sent in self.hub.variables(inputs.PULLS)], [None, "cursor 50"][:requests])

    def test_p2_a_list_inside_an_entry_is_read_to_its_end(self):
        blocker = lambda n: {"number": n, "state": "OPEN", "repository": {"nameWithOwner": SLUG}}
        came_in = lambda n: came(n, ("OPEN", "CLOSED", "MERGED")[n % 3])  # number 101, on the next page, is merged
        for document in (inputs.BRANCHES, inputs.MORE["Ref", "associatedPullRequests"]):
            self.assertIn("states: [OPEN, CLOSED, MERGED]", document)
        for count, requests in ((100, 0), (101, 1), (201, 2)):
            for section, kind, field, value, key, read in (
                    ("pulls", "PullRequest", "labels", lambda n: {"name": str(n)}, "labels", str),
                    ("issues", "Issue", "labels", lambda n: {"name": str(n)}, "labels", str),
                    ("issues", "Issue", "assignedActors", lambda n: {"login": str(n)}, "assignees", str),
                    ("issues", "Issue", "blockedBy", blocker, "blocked_by",
                     lambda n: {"repo": "github.com/Team/project", "number": n, "state": "open"}),
                    ("branches", "Ref", "associatedPullRequests", came_in, "pulls", lambda n: {
                        "number": n, "state": ("open", "closed", "merged")[n % 3], "head_sha": "b" * 40, "base_ref": "main",
                        "merged_at": "2026-12-05T10:00:00Z" if n % 3 == 2 else None})):
                with self.subTest(count=count, section=section, field=field):
                    self.fresh().inner = 100
                    entry = {"pulls": pull, "issues": issue, "branches": branch}[section](
                        1, **{field: [value(n) for n in range(1, count + 1)]})
                    if section == "branches":
                        entry["name"] = "a"
                    setattr(self.hub, section, [entry])
                    self.assertEqual(self.collect(section)[0][section][0][key], [read(n) for n in range(1, count + 1)])
                    self.assertEqual(self.hub.variables(inputs.MORE[kind, field]),
                                     [{"id": entry["id"], "after": f"cursor {n}00"} for n in range(1, requests + 1)])
                    self.assertEqual(self.hub.tries, 2 + requests)

    def test_p3_a_cursor_that_never_moves(self):
        def stuck(document, _, data):
            if document == inputs.ISSUES:
                data["repository"]["page"]["pageInfo"] = {"hasNextPage": True, "endCursor": "cursor 0"}
        self.hub.tamper = stuck
        self.hub.issues = [issue(1)]
        self.assertMissing(self.collect(), "issues")
        self.assertEqual(self.hub.documents().count(inputs.ISSUES), 100)

    def test_p4_a_page_that_does_not_say_how_it_goes_on(self):
        inner = lambda data: data["repository"]["page"]["nodes"][0]["labels"]
        for place, pick, wanted in (("section", lambda data: data["repository"]["page"], inputs.ISSUES),
                                    ("list", inner, inputs.ISSUES),
                                    ("list's next page", lambda data: data["node"]["page"], inputs.MORE["Issue", "labels"])):
            for info in ("absent", None, {"endCursor": "cursor 2"}, {"hasNextPage": None, "endCursor": "cursor 2"},
                         {"hasNextPage": True}, {"hasNextPage": True, "endCursor": None}, {"hasNextPage": True, "endCursor": ""}):
                def change(document, _, data):
                    if document == wanted:
                        page = pick(data)
                        page.pop("pageInfo") if info == "absent" else page.update(pageInfo=info)
                with self.subTest(place, info=info):
                    self.fresh().tamper = change
                    self.assertMissing(self.collect(), "issues")

    def test_p5_an_empty_last_page(self):
        def change(document, variables, data):
            if document == inputs.ISSUES:
                last = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
                first = {"pageInfo": {"hasNextPage": True, "endCursor": "cursor 2"}}
                data["repository"]["page"].update(last if variables["after"] else first)
        self.hub.tamper = change
        self.hub.issues = [issue(1), issue(2)]
        snapshot, missing = self.collect("issues")
        self.assertEqual(([entry["number"] for entry in snapshot["issues"]], missing), ([1, 2], {}))

    def section_of(self, number):
        """The section whose collection sends this request of the full target, or None for START."""
        documents = {**{getattr(inputs, name.upper()): name for name in SECTIONS}, inputs.AGAIN: "pulls", inputs.START: None}
        documents |= {more: {"PullRequest": "pulls", "Issue": "issues", "Ref": "branches"}[kind]
                      for (kind, _), more in inputs.MORE.items()}
        return documents[self.clean[number - 1]]

    def test_e1_e8_w1_each_failure_of_each_request(self):
        self.enable("nobody")
        whole = self.collect()
        self.assertEqual(whole[1], {})
        self.clean = self.hub.documents()
        self.assertGreater(len(self.clean), 12)
        self.assertEqual({self.section_of(number) for number in range(1, len(self.clean) + 1)}, {None, *SECTIONS})
        asked = set()
        for number in range(1, len(self.clean) + 1):
            for failure, why in FAILURES:
                with self.subTest(number=number, failure=failure):
                    self.fresh().fail = {number: failure}
                    collected, section = self.collect(), self.section_of(number)
                    self.assertMissing(collected, *([section] if section else SECTIONS))
                    self.assertEqual({*collected[1].values()}, {why})
                    if section:
                        self.assertEqual(collected[0], {key: value for key, value in whole[0].items() if key != section})
                    else:
                        self.assertEqual(self.hub.tries, 1)
                        self.assertEqual(self.requests(), [] if failure[0] == "connect" else ["START"])
                    asked |= set(self.hub.documents())
        self.assertEqual(asked, set(self.clean))
        constants = {inputs.START, inputs.AGAIN, *inputs.MORE.values(), *(getattr(inputs, name.upper()) for name in SECTIONS)}
        self.assertEqual(asked, constants)
        for document in constants:
            self.assertRegex(document, r"^query\(")
            self.assertEqual(re.findall(r"\b(?:query|mutation|subscription|fragment)\b", document), ["query"])

    def test_e6_an_error_while_closing_takes_back_no_answer(self):
        whole = self.collect()
        self.fresh().fail = {number: ("close", error) for number, error in zip(range(1, 99), [OSError, RuntimeError] * 50)}
        self.assertEqual(self.collect(), whole)
        self.assertEqual(whole[1], {})

    def test_e7_a_repository_or_default_branch_that_is_not_there(self):
        for change in ({"repository": None}, {"repository": {"nameWithOwner": SLUG, "defaultBranchRef": None}}):
            with self.subTest(change):
                self.fresh().tamper = lambda _, __, data: data.update(change)
                self.assertMissing(self.collect(), *SECTIONS)
                self.assertEqual(self.hub.tries, 1)
                self.assertEqual(self.requests(), ["START"])

    def test_e8_no_text_of_github_and_no_token_in_what_a_run_leaves(self):
        code, file = self.copied()
        self.look("issues", ["github.issues"], code)
        self.look("pulls", ["github.pulls"])
        self.enable("pulls", "issues", level="report")
        for failure, why in FAILURES:
            with self.subTest(failure):
                self.fresh().fail = {2: failure}
                self.commit()
                self.assertLeft(Turn("pulls", "failed", ["START"] if failure[0] == "connect" else ["START", "PULLS"],
                                     why=f"github.pulls was not collected: {why}"),
                                Turn("issues", "noop", ASKS["issues"], ["issues"]), level="report")
                self.assertHolds(file, "issues")

    def test_l1_l2_each_section_has_100_requests(self):
        self.hub.size = 1
        self.hub.pulls = [pull(n) for n in range(1, 102)]
        self.hub.issues = [issue(n) for n in range(1, 101)]
        self.whole["issues"] = [self.whole["issues"][2] | {"number": n} for n in range(1, 101)]
        collected = self.collect("pulls", "issues")
        self.assertMissing(collected, "pulls", asked=("pulls", "issues"))
        self.assertIn("limit", collected[1]["pulls"])
        self.assertEqual([self.hub.documents().count(document) for document in (inputs.PULLS, inputs.ISSUES)], [100, 100])

    def test_l3_the_time_runs_out_before_or_during_a_request(self):
        self.collect()
        self.clean = self.hub.documents()
        for number in range(1, len(self.clean) + 1):
            for during in (False, True):
                with self.subTest(number=number, during=during):
                    self.fresh()
                    self.clock.jump = 2 * number + during  # one look at the start, then one before and one after each
                    collected, section = self.collect(), self.section_of(number)
                    self.assertMissing(collected, *(SECTIONS[SECTIONS.index(section):] if section else SECTIONS))
                    self.assertIn("limit", collected[1]["branches"])
                    self.assertEqual(self.hub.tries, number - 1 + during)
                    self.assertEqual(self.hub.documents(), self.clean[:number - 1 + during])

    def test_l4_the_wait_can_use_up_the_time(self):
        self.hub.pulls = [pull(1, mergeable="UNKNOWN")]
        self.hub.before = lambda number: number == 2 and self.clock.sleep(295)
        self.assertMissing(self.collect(), *SECTIONS)
        self.assertEqual(self.hub.variables(inputs.AGAIN), [])
        self.fresh().pulls = [pull(1, mergeable="UNKNOWN")]  # near miss
        self.hub.before = lambda number: number == 2 and self.clock.sleep(289)
        self.assertEqual(self.collect("pulls")[1], {})

    def test_t4_a_target_that_is_not_on_github(self):
        self.look("look", ["github.pulls"])
        self.enable("look")
        why = "the repo's origin is not a github.com repository"
        for url, repo in (("https://gitlab.com/team/project", "gitlab.com/team/project"),
                          ("https://github.com/a/b/c", "github.com/a/b/c"), ("https://github.com/a_b!/c", "local/target"),
                          (None, "local/target")):
            with self.subTest(url):
                self.fresh()
                self.git("remote", *(("set-url", "origin", url) if url else ("remove", "origin")))
                self.assertLeft(Turn("look", "failed", why=f"github.pulls was not collected: {why}"), repo=repo)
                self.assertEqual(self.collect(), ({}, dict.fromkeys(SECTIONS, why)))
                self.assertEqual(self.hub.tries, 0)

    def test_w2_only_a_query_is_sent(self):
        for document in ("mutation($id: ID!) { x }", "{ viewer { login } }", " query($id: ID!) { x }", ""):
            with self.subTest(document), self.assertRaises(Exception):
                inputs.read(document, {}, TOKEN)
        self.assertEqual(self.hub.tries, 0)

    def test_w3_a_name_never_becomes_part_of_a_document(self):
        text = '"}) { mutation'
        self.hub.answer = lambda document, variables: {}
        for document, variables in ((inputs.START, {"owner": text, "name": "project"}),
                                    (inputs.PULLS, {"owner": "team", "name": "project", "after": text}),
                                    (inputs.BRANCHES, {"owner": "team", "name": "project", "after": None, "base": text})):
            inputs.read(document, dict(variables), TOKEN)  # a copy, so that a change to it shows
            self.assertEqual(json.loads(self.hub.sent[-1][2]), {"query": document, "variables": variables})

    # Runs

    PLANTED = "import json, sys\n" \
              "if '.cleaners-input/github.json' not in sys.stdin.read().splitlines():\n    sys.exit('not listed')\n" \
              "for entry in json.load(open('.cleaners-input/github.json'))['pulls']: print(entry)"

    def test_a1_a_planted_case_holds_the_file(self):
        file = lambda pulls: f"""files = {{".cleaners-input/github.json" = '{{"pulls": {pulls}}}'}}\n"""
        self.assertTested(self.PLANTED, 'problem = "x"\ninputs = ["github.pulls"]\n[cases.a]\nexpected = ["7"]\n'
                          + file([7]) + "[cases.b]\nexpected = []\n" + file([]), "look / a: ok", "look / b: ok")
        self.assertEqual(self.hub.tries, 0)

    def test_a2_a_card_without_inputs_runs_as_before(self):
        self.look("absent", None, "import os; print(os.path.lexists('.cleaners-input'))")
        self.look("empty", [], "import os; print(os.path.lexists('.cleaners-input'))")
        self.enable("absent", "empty")
        with mock.patch.dict(sys.modules):
            del sys.modules["inputs"]
            self.assertLeft(*(Turn(name, "reported", gets=[], found="False") for name in ("absent", "empty")))
            self.assertNotIn("inputs", sys.modules)
        self.assertEqual(self.hub.tries, 0)

    def test_a4_a_run_with_an_unknown_input_fails(self):
        for number, bad in enumerate((["github.checks"], "github.pulls", [1], [["github.pulls"]], ["github.pull"], ["pulls"],
                                      ["GitHub.pulls"])):
            with self.subTest(bad):
                self.fresh()
                self.look(f"bad{number}", bad)
                self.enable(f"bad{number}")
                self.assertLeft(Turn(f"bad{number}", "failed",
                                     why=f"cleaner.toml: `inputs` is a list that takes only {', '.join(NEEDS)}"))

    def test_a6_a_name_given_twice_counts_once(self):
        code, file = self.copied()
        self.look("look", ["github.pulls", "github.pulls"], code)
        self.enable("look")
        self.assertLeft(Turn("look", "noop", FIRST, ["pulls"]))
        self.assertHolds(file, "pulls")

    def test_a7_a_run_that_collected_nothing_fails(self):
        self.look("look", ["github.pulls"])
        self.enable("look")

        def fails(why):
            self.fresh()
            self.assertLeft(Turn("look", "failed", why=why), ended="failed", run=lambda: cleaner.run_one(
                "look", self.repo, lambda path: False, {"level": "shadow", "inputs": NEEDS}, "")[0]["outcome"])
            self.assertEqual(self.hub.tries, 0)
        fails("this run collects no inputs")
        card = lambda path, **_: path.name == "cleaner.toml"
        for error in (OSError, RuntimeError):
            for place in ((cleaner.shutil, "copyfile"), (pathlib.Path, "read_text", card), (pathlib.Path, "read_text", card, 2)):
                with self.subTest(error=error, place=place[1], number=place[3:]), self.failing(error, *place):
                    fails(error.__name__)

    def test_a8_any_error_before_the_detector_is_a_failure(self):
        """Each step of a run that names inputs, from its card to its detector, breaks once without a word."""
        self.look("look", ["github.pulls"])
        self.look("next", ["github.pulls"])
        mine = lambda name: name == "look"
        card = lambda path: path.parent.name == "look" and path.name == "cleaner.toml"
        on_target = lambda *words: lambda repo, *args: repo == self.repo and args[:len(words)] == words
        both = [(pathlib.Path, "read_text", card, number) for number in (1, 2)]
        both += [(cleaner, "load_card", mine, number) for number in (1, 2)]
        both += [(cleaner, name) for name in ("run_cases", "load_cases", "has_reserved", "hand_over")]
        # The first two are of the planted cases, the third is of the target.
        both += [(owner, name, lambda *args: True, number) for number in (1, 2, 3)
                 for owner, name in ((cleaner.tempfile, "TemporaryDirectory"), (cleaner, "detect"))]
        alone = {
            "shadow": [(cleaner, "tracked"), (cleaner, "git", on_target("ls-files")), (cleaner, "copy_readable"),
                       (cleaner, "is_plain_file"), (cleaner.shutil, "copyfile")],
            "report": [(cleaner, "git", on_target("rev-parse", "HEAD")), (cleaner, "git", on_target("show")),
                       (pathlib.Path, "is_symlink", lambda path: path == self.repo / ".cleaners.toml"), (cleaner, "copy_commit"),
                       (cleaner, "git", on_target("ls-tree", "-rz")), (pathlib.Path, "write_bytes"), (cleaner, "committed_names"),
                       (cleaner.subprocess, "Popen", lambda command, **_: "cat-file" in command)]}
        for level, more in alone.items():
            self.enable("look", "next", level=level)
            for place in both + more:
                for error in (OSError, RuntimeError):
                    with self.subTest(level=level, place=place[1], number=place[3:], error=error):
                        self.fresh().head = self.git("rev-parse", "HEAD").strip()
                        guard = place[1] in ("has_reserved", "committed_names")
                        asks = [FIRST, []] if place[1::2] == ("detect", 3) else [[], FIRST]  # the third call has the target's file
                        with self.failing(error, *place):
                            self.assertLeft(Turn("look", "failed", asks[0], why="the reserved name could not be checked "
                                                 f"({error.__name__})" if guard else error.__name__),
                                            Turn("next", "noop", asks[1], ["pulls"]), level=level)

    def test_a8_what_stays_as_it_was(self):
        """A cleaner without inputs meets an error as it did before them. N3 has the errors before any cleaner's turn."""
        self.look("plain")
        self.enable("plain")
        for error in (OSError, RuntimeError):
            self.fresh()
            leaves = error is RuntimeError
            with self.failing(error, cleaner.shutil, "copyfile"):
                self.assertLeft(Turn("plain", None if leaves else "noop"), ended=RuntimeError if leaves else 0)

    def test_e9_the_collector_itself_cannot_be_loaded(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")
        self.enable("needs", "plain")
        plain, fixed = Turn("plain", "noop", gets=[]), "the inputs could not be collected or written ({})"
        with mock.patch.dict(sys.modules, inputs=None):
            self.assertLeft(Turn("needs", "failed", why=fixed.format("ModuleNotFoundError")), plain)
        self.assertEqual(self.hub.tries, 0)
        self.look("other", ["github.pulls"])
        self.enable("needs", "other", "plain")
        for error in (OSError, RuntimeError):
            told = fixed.format(error.__name__)
            # The token is not read before cleaner.collect is called, and from there on no error's text is shown.
            for owner, name, text, reason in ((cleaner, "hand_over", "some words", "some words"), (cleaner, "collect", TOKEN, told),
                                              (inputs, "collect", TOKEN, told), (cleaner, "repo_name", TOKEN, told)):
                with self.subTest(error=error, place=(owner.__name__, name)):
                    self.fresh()
                    with self.failing(lambda: error(text), owner, name):
                        self.assertLeft(Turn("needs", "failed", why=reason), Turn("other", "noop", FIRST, ["pulls"]), plain)

    def test_e9_an_error_that_holds_the_token_is_told_by_its_type(self):
        self.look("needs", ["github.pulls"])
        self.look("other", ["github.issues"])
        listing = (subprocess, "run", lambda command, **_: "ls-files" in command)
        reading = (subprocess, "Popen", lambda command, **_: "cat-file" in command)
        both = [(cleaner.Refused, inputs, "collect"),
                (inputs.Incomplete, inputs, "read", lambda document, *_: document == inputs.PULLS)]
        for level, places in (("shadow", [(OSError, *listing), (RuntimeError, *listing), *both]),
                              ("report", [(OSError, *reading), (RuntimeError, *reading), *both])):
            self.enable("needs", "other", level=level)
            for variable, (error, *place) in itertools.product(("GH_TOKEN", "GITHUB_TOKEN"), places):
                with self.subTest(level=level, variable=variable, error=error, place=place[1]), \
                        mock.patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""} | {variable: TOKEN}):
                    self.fresh().head = self.git("rev-parse", "HEAD").strip()
                    # What read raises reaches the turn as the reason of a missing section, inside a Refused.
                    begun, told = (["START"], "Refused") if error is inputs.Incomplete else ([], error.__name__)
                    with self.failing(lambda: error(f"with {TOKEN} in it"), *place):
                        self.assertLeft(Turn("needs", "failed", begun, why=told), level=level, *[
                            Turn("other", "noop", [*([] if begun else ["START"]), *ASKS["issues"]], ["issues"])])
        # Near miss: without inputs the text stays as before them.
        self.look("plain")
        for level, place in (("shadow", listing), ("report", reading)):
            with self.subTest("plain", level=level):
                self.fresh()
                self.enable("plain", level=level)
                with self.failing(lambda: OSError(f"with {TOKEN} in it"), *place):
                    self.assertLeft(Turn("plain", "failed", why=f"with {TOKEN} in it"), level=level)

    def test_t1_t2_the_token(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")
        self.enable("needs", "plain")
        for first, second, sent in ((None, None, None), ("", "", None), ("a\nb", "", None), ("", "a\nb", None), ("a b", "", None),
                                    ("a\n", "", None), ("", "a\n", None),
                                    ("one", "two", "one"), ("", "two", "two"), (None, "two", "two")):
            with self.subTest(first=first, second=second), mock.patch.dict(os.environ):
                for name, value in (("GH_TOKEN", first), ("GITHUB_TOKEN", second)):
                    os.environ.pop(name)
                    if value is not None:
                        os.environ[name] = value
                self.fresh().token = sent
                self.assertLeft(Turn("needs", "noop", FIRST, ["pulls"]) if sent else
                                Turn("needs", "failed", why="github.pulls was not collected: set GH_TOKEN or GITHUB_TOKEN"),
                                Turn("plain", "noop", gets=[]))
                if not sent:
                    self.assertEqual(self.hub.tries, 0)

    def test_t3_the_detector_gets_no_token(self):
        kept = self.folder / "kept"  # and not a finding, which a failure of the comparison would print
        self.look("look", ["github.pulls"], f"import pathlib\nkept = open({str(kept)!r}, 'w')\nprint(dict(os.environ), file=kept)\n"
                  "for p in pathlib.Path('.').rglob('*'):\n    if p.is_file(): print(p, p.read_text(), file=kept)")
        self.enable("look")
        seen, real = [], cleaner.run_detector

        def spy(command, **more):
            if command[0] == sys.executable:
                seen.append(more["env"])
            return real(command, **more)
        with mock.patch.dict(os.environ, ANOTHER="private-value"), mock.patch.object(cleaner, "run_detector", spy):
            self.assertLeft(Turn("look", "noop", FIRST, ["pulls"]))
        # A failure here must not print the environment of whoever runs the tests, so only a verdict is compared.
        exact = {"PATH": os.environ["PATH"], "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        self.assertEqual([env == exact for env in seen], [True] * 3)
        text = kept.read_text()
        self.assertTrue("cleaners.github/1" in text)
        self.assertEqual([private in text for private in (TOKEN, "ANOTHER", "private-value")], [False] * 3)

    def three(self):
        """R1's cleaners."""
        self.look("first", ["github.pulls"])
        self.look("second", ["github.pulls", "github.branches"])
        self.look("third", None, "print(os.path.lexists('.cleaners-input'))")
        self.enable("first", "second", "third")

    def test_r1_one_collection_and_a_file_for_each(self):
        self.three()
        self.assertLeft(Turn("first", "noop", FIRST, ["pulls"]),
                        Turn("second", "noop", ASKS["branches"], ["pulls", "branches"]),
                        Turn("third", "reported", gets=[], found="False"))

    def test_r2_a_section_that_is_missing_fails_only_who_needs_it(self):
        self.three()
        self.hub.branches[0]["rules"] = None  # seen once both pages of branches are there
        self.assertLeft(Turn("first", "noop", FIRST, ["pulls"]),
                        Turn("second", "failed", ASKS["branches"][:2],
                             why="github.branches was not collected: no usable answer from GitHub (TypeError)"),
                        Turn("third", "reported", gets=[], found="False"))

    def test_r3_a_cleaner_that_will_not_run_asks_for_nothing(self):
        for name in ("off", "high", "mute"):
            self.look(name, ["github.issues"])
        self.look("look", ["github.pulls"])
        more = '[cleaners.off]\nenabled = false\nlevel = "shadow"\n[cleaners.high]\nenabled = true\nlevel = "propose"\n' \
               '[cleaners.mute]\nenabled = true\nlevel = "report"\n'
        self.enable("look", more=more)
        refused = ["high: REFUSED, this version runs only the levels shadow and report, not propose",
                   "mute: REFUSED, the level report needs outputs.issue of 1 or more in .cleaners.toml"]
        self.assertLeft(Turn("look", "noop", FIRST, ["pulls"]), ended=1, printed=refused)
        self.fresh()
        self.enable(more=more)
        self.assertLeft(ended=1, printed=refused)
        self.assertEqual(self.hub.tries, 0)

    def test_r4_a_detector_cannot_change_what_the_next_one_reads(self):
        spoil = "open('.cleaners-input/github.json', 'w').write('{}'); os.unlink('.cleaners-input/github.json')"
        self.look("first", ["github.pulls"], spoil)
        code, file = self.copied()
        self.look("second", ["github.pulls"], code)
        self.enable("first", "second")
        self.assertLeft(Turn("first", "noop", FIRST, ["pulls"]), Turn("second", "noop", gets=["pulls"]))
        self.assertHolds(file, "pulls")

    def test_r5_a_card_that_cannot_be_read_stops_nobody_else(self):
        self.look("look", ["github.pulls"])
        look = Turn("look", "noop", FIRST, ["pulls"])
        (cleaner.CLEANERS / "folder/cleaner.toml").mkdir(parents=True)
        with self.assertRaises(IsADirectoryError) as folder:
            (cleaner.CLEANERS / "folder/cleaner.toml").read_text()
        self.look("broken", card="= no TOML")
        with self.assertRaises(ValueError) as broken:
            tomllib.loads("= no TOML")
        self.look("wrong", ["github.pulls", "github.checks"])
        why = {"absent": "cleaners/absent/cleaner.toml does not exist", "folder": str(folder.exception),
               "broken": f"cleaner.toml is not TOML: {broken.exception}",
               "wrong": f"cleaner.toml: `inputs` is a list that takes only {', '.join(NEEDS)}"}
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.fresh()
                self.enable(*why, "look", level=level)
                self.assertLeft(*(Turn(name, "failed", why=reason) for name, reason in why.items()), look, level=level)
            # One error at a reading of a card that never tells the kind of its cleaner. The second gives nothing but the kind.
            for name, number, error in itertools.product(why, (1, 2), self.ERRORS):
                with self.subTest(name, level=level, number=number, error=error()):
                    self.fresh()
                    self.enable(name, "look", level=level)
                    leaves = number == 1 and isinstance(error(), RuntimeError)
                    reason = why[name] if number == 2 else str(error()) or "OSError"
                    with self.failing(error, pathlib.Path, "read_text", lambda path, **_: path.parent.name == name, number):
                        self.assertLeft(*([Turn(name, None)] if leaves else [Turn(name, "failed", why=reason), look]), level=level,
                                        ended=RuntimeError if leaves else 1)
        self.look("plain")
        card = lambda path, **_: path.parent.name == "plain"
        for number, level, (error, ended, *turns) in itertools.product((1, 2), ("shadow", "report"), (
                (lambda: OSError("disk unavailable"), 1, Turn("plain", "failed", why="disk unavailable"), look),
                (OSError, 0, Turn("plain", "noop"), look), (RuntimeError, RuntimeError, Turn("plain", None)))):
            with self.subTest(number=number, level=level, ended=ended):
                self.fresh()
                self.enable("plain", "look", level=level)
                with self.failing(error, pathlib.Path, "read_text", card, number):
                    self.assertLeft(*turns, level=level, ended=ended)

    def test_r9_a_card_the_parser_gives_up_on_ends_the_command_as_before(self):
        self.look("first", ["github.pulls"])
        self.look("deep", card=f"x = {'[' * 1500}{']' * 1500}\n{CARD}")
        self.look("last", code="print('found it')")
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.fresh()
                self.enable("first", "deep", "last", level=level)
                self.assertLeft(Turn("first", "noop", FIRST, ["pulls"]), Turn("deep", None), level=level, ended=RecursionError)

    def test_n4_an_error_that_says_a_file_is_not_there(self):
        """At the look for a tracked file such an error is the answer that the file is gone, as before."""
        code = "print('found it') if os.path.exists('gone.txt') else None"
        self.add({"gone.txt": "x"})
        gone = lambda path: path == self.repo / "gone.txt"
        card = lambda path, **_: path.name == "cleaner.toml"
        for name, needs, *had in (("needs", ["github.pulls"], FIRST, ["pulls"]), ("plain", None, [], [])):
            self.look(name, needs, "import os\n" + code)
            self.enable(name)
            there, left_out = Turn(name, "reported", *had, "found it"), Turn(name, "noop", *had)
            no_card = Turn(name, "failed", why=f"cleaners/{name}/cleaner.toml does not exist")
            self.fresh()
            self.assertLeft(there)
            for error, end, *place in ((FileNotFoundError, left_out, "lstat", gone), (NotADirectoryError, left_out, "lstat", gone),
                                       (lambda: PermissionError("closed"), Turn(name, "failed", why="closed"), "lstat", gone),
                                       (FileNotFoundError, no_card, "read_text", card),
                                       (FileNotFoundError, no_card, "read_text", card, 2)):
                with self.subTest(name, error=error, place=place[0], number=place[2:]):
                    self.fresh()
                    with self.failing(error, pathlib.Path, *place):
                        self.assertLeft(end)
            (self.repo / "gone.txt").unlink()  # near miss: it is really gone
            self.fresh()
            self.assertLeft(left_out)
            (self.repo / "gone.txt").write_text("x")

    def test_n4_an_origin_that_git_does_not_tell(self):
        self.look("first", ["github.pulls"])
        self.look("second", ["github.pulls"])
        origin = lambda repo, *args: args == ("remote", "get-url", "origin")
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.fresh()
                self.enable("first", "second", level=level)
                with self.failing(cleaner.Refused, cleaner, "git", origin):
                    self.assertLeft(Turn("first", "failed", why="github.pulls was not collected: the repo's origin is not a "
                                         "github.com repository"), Turn("second", "noop", FIRST, ["pulls"]), level=level)

    def test_l5_at_most_four_turns_ask(self):
        """One error at any call that inputs.collect makes, from the first turn on, in five turns whose requests take 299 s."""
        needs = {"first": ["pulls"], "second": ["pulls"], "third": ["issues"], "fourth": ["milestones"], "fifth": ["branches"]}
        self.cards(needs)
        self.enable(*needs)
        self.quick(found="")
        turns = {}

        def ask(_):
            turns.setdefault(len(self.ledger()), []).append(self.clock.now)
            self.clock.sleep(299)

        def go(*fault):
            """One such run. START and pulls share a turn, so the answer to pulls comes after that turn's time."""
            turns.clear()
            self.fresh().before = ask
            self.hub.pulls = self.hub.issues = self.hub.milestones = self.hub.branches = []
            self.whole |= dict.fromkeys(SECTIONS, [])
            self.assertTurns(needs, places, *fault, asks={section: [section.upper()] for section in SECTIONS},
                             late=inputs.LIMIT)
            self.assertLessEqual(len(turns), 4)
            self.assertTrue(all(start - starts[0] <= 300 for starts in turns.values() for start in starts))
        places = {}
        go()
        self.assertEqual(len(turns), 4)
        mine = [place for place in places if place[1:3] == ("inputs", "collect")]
        self.assertReaches(mine, ("collect", "attempt"), ("collect", "strftime"))
        for place in mine:
            with self.subTest(place):
                go(place, RuntimeError)

    def test_r7_r8_l5_one_memory_for_the_run(self):
        """What a turn asked for, good or failed, is not asked for again, and no clock runs while a detector works."""
        needs = {"a": ["pulls"], "b": ["pulls", "issues"], "plain": [], "c": ["issues"], "d": ["pulls"]}
        self.cards(needs)
        self.enable(*needs)
        pulls, issues = ASKS["pulls"], ASKS["issues"]
        usual = [Turn("a", "noop", ["START", *pulls], ["pulls"]), Turn("b", "noop", issues, ["pulls", "issues"]),
                 Turn("plain", "noop", gets=[]), Turn("c", "noop", gets=["issues"]), Turn("d", "noop", gets=["pulls"])]
        self.assertLeft(*usual)

        def without_pulls(reason, asks):
            why = f"github.pulls was not collected: {reason}"
            self.assertLeft(Turn("a", "failed", ["START", *asks], why=why), Turn("b", "failed", issues, why=why),
                            *usual[2:4], Turn("d", "failed", why=why))
        self.fresh().fail = {2: ("status", 500)}  # pulls, in the turn of a
        without_pulls("GitHub answered with status 500", pulls[:1])
        self.fresh().fail = {1: ("status", 500)}  # START
        why = {section: f"github.{section} was not collected: GitHub answered with status 500" for section in SECTIONS}
        self.assertLeft(Turn("a", "failed", ["START"], why=why["pulls"]), Turn("b", "failed", why=why["pulls"]), usual[2],
                        Turn("c", "failed", why=why["issues"]), Turn("d", "failed", why=why["pulls"]))
        self.fresh()
        real = cleaner.detect

        def slow(name, folder, paths):
            self.clock.now += 299
            return real(name, folder, paths)
        with mock.patch.object(cleaner, "detect", slow):
            self.assertLeft(*usual, start="2026-12-29T03:09:58Z")  # after the two planted cases of a
        self.fresh()
        self.hub.before = lambda number: number == 2 and self.clock.sleep(301)
        without_pulls(inputs.LIMIT, pulls[:1])

    def test_a9_a_planted_refusal_keeps_its_reason_in_a_run(self):
        Base.make(self, "plain", "import sys; sys.exit('no idea')")
        self.enable("plain")
        self.assertLeft(Turn("plain", "failed", why="the detector could not check: no idea"))
        self.fresh()
        Base.make(self, "wrong", "print('other')")
        self.enable("wrong")
        self.assertLeft(Turn("wrong", "failed", why="it fails its own cases (a, b); see: python3 cleaner.py test wrong"))

    def test_r6_w5_the_file_reaches_a_real_detector_at_both_levels(self):
        code, file = self.copied()
        self.look("look", ["github.pulls"], code + "print('found it')")
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.fresh()
                self.enable("look", level=level)
                self.assertLeft(Turn("look", "reported", FIRST, ["pulls"], "found it"), level=level)
                self.assertHolds(file, "pulls")

    def test_w6_a_missing_section_sends_no_report(self):
        self.look("look", ["github.issues"], "print('found it')")
        self.enable("look", level="report")
        self.hub.fail = {2: ("status", 500)}
        self.assertLeft(Turn("look", "failed", ["START", "ISSUES"], why="github.issues was not collected: GitHub answered with "
                             "status 500"), level="report")

    def test_w4_a_collection_is_not_the_send_of_a_report(self):
        import delivery
        self.look("look", ["github.pulls"])
        self.enable("look", level="report")
        through = []
        transport = delivery.recording(lambda *args: through.append(args), through.append)
        rules = (self.repo / ".cleaners.toml").read_text()
        rule = tomllib.loads(rules)["cleaners"]["look"]

        def run():
            entry, url = cleaner.run_one("look", self.repo, lambda path: False, rule, rules, {}, transport)
            return entry["outcome"], url, transport.transmission, through
        self.assertLeft(Turn("look", "noop", FIRST, ["pulls"]), level="report", ended=("noop", None, "not_sent", []), run=run)

    def test_f1_the_file_cannot_be_written(self):
        self.look("first", ["github.pulls"])
        self.look("second", ["github.pulls"])
        self.enable("first", "second")
        for where in ("mkdir", "open", "write", "half", "close"):
            for error in (OSError, RuntimeError):
                hits = []

                def reached(place):
                    if place == where and not hits:
                        hits.append(place)
                        raise error(WORDS)

                class File:
                    def __init__(self, *args, **more):
                        self.real = open(*args, **more)

                    def __enter__(self):
                        return self

                    def write(self, text):
                        reached("write")
                        if where == "half" and not hits:
                            self.real.write(text[:len(text) // 2])
                        reached("half")
                        return self.real.write(text)

                    def __exit__(self, *_):
                        self.real.close()
                        reached("close")

                def opening(path, *args, **more):
                    if not str(path).endswith("github.json"):
                        return open(path, *args, **more)
                    reached("open")
                    return File(path, *args, **more)

                def making(path, *args, real=os.mkdir, **more):
                    if str(path).endswith(".cleaners-input"):
                        reached("mkdir")
                    return real(path, *args, **more)

                with self.subTest(where, error=error):
                    self.fresh()
                    with mock.patch.object(cleaner, "open", opening, create=True), mock.patch.object(os, "mkdir", making):
                        self.assertLeft(Turn("first", "failed", FIRST, why="the inputs could not be collected or written "
                                             f"({error.__name__})"), Turn("second", "noop", gets=["pulls"]))
                    self.assertEqual(hits, [where])

    def stuck(self, error):
        """The temporary folder of the target's copy is removed, and then says it was not."""
        class Stuck(tempfile.TemporaryDirectory):
            def __exit__(self, *args):
                mine = os.path.exists(os.path.join(self.name, ".cleaners.toml"))
                super().__exit__(*args)
                if mine:
                    raise error
        return mock.patch.object(tempfile, "TemporaryDirectory", Stuck)

    def test_f2_the_temporary_folder_cannot_be_removed(self):
        self.look("look", ["github.pulls"])
        self.enable("look")
        with self.stuck(OSError("it is still there")):
            self.assertLeft(Turn("look", "failed", FIRST, ["pulls"], why="it is still there"))

    def test_f2_a_check_that_failed_after_its_findings_sends_nothing(self):
        self.look("needs", ["github.pulls"], "print('found it')")
        self.look("quiet", ["github.pulls"])
        self.look("plain", None, "print('found it')")
        for level, name in itertools.product(("shadow", "report"), ("needs", "quiet")):
            self.enable(name, level=level)
            for error in (OSError("it is still there"), RuntimeError("it is still there"), OSError(), RuntimeError(),
                          cleaner.Refused()):
                with self.subTest(name, level=level, error=error), self.stuck(error):
                    self.fresh().head = self.git("rev-parse", "HEAD").strip()
                    self.assertLeft(Turn(name, "failed", FIRST, ["pulls"], "found it" if name == "needs" else "",
                                         str(error) or type(error).__name__), level=level)
        # Near miss: without inputs it ends as before them, by the kind of the error and by what was found.
        self.look("clean")
        for name, found in (("plain", "found it"), ("clean", "")):
            for level in ("shadow", "report"):
                self.enable(name, level=level)
                for error in (OSError("it is still there"), OSError(), RuntimeError("it is still there"), RuntimeError()):
                    with self.subTest(name, level=level, error=error), self.stuck(error):
                        self.fresh().head = self.git("rev-parse", "HEAD").strip()
                        if isinstance(error, RuntimeError):
                            self.assertLeft(Turn(name, None, gets=[]), level=level, ended=RuntimeError)
                            continue
                        end = "failed" if str(error) else "reported" if found else "noop"
                        self.assertLeft(Turn(name, end, gets=[], found=found, why="" if found else str(error)), level=level)

    HUNG = 600  # seconds, far above what a busy machine needs for one run

    def killed(self, wanted):
        """The exit code of a run in a process of its own, killed when it reaches the wanted request or, with None, the detector.
        Words instead when the run does not end."""
        def child():
            detect, reply = cleaner.detect, self.hub.reply

            def dying(name, folder, paths):
                if wanted is None and os.path.exists(os.path.join(folder, ".cleaners-input/github.json")):
                    os.kill(os.getpid(), signal.SIGKILL)
                return detect(name, folder, paths)

            def noted(method, path, body):
                if asked(method, path, body) == wanted:  # GitHub has the request, and the run waits for the answer
                    os.kill(os.getpid(), signal.SIGKILL)
                return reply(method, path, body)
            cleaner.detect, self.hub.reply = dying, noted
            tempfile.tempdir, os.environ["TMPDIR"] = None, str(self.folder / "temp")
            self.command()
        process = multiprocessing.get_context("fork").Process(target=child)
        process.start()
        process.join(self.HUNG)
        if process.exitcode is None:
            process.kill()
            process.join()
            return f"still going after {self.HUNG} seconds"
        return process.exitcode

    def test_f3_a_killed_run_leaves_no_word(self):
        self.look("look", ["github.pulls"], "print('found it')")
        self.enable("look", level="report")
        asks = FIRST
        self.assertLeft(Turn("look", "reported", asks, ["pulls"], "found it"), level="report")
        for number, wanted in enumerate([*asks, None], 1):
            with self.subTest(wanted):
                self.fresh()
                self.commit()
                self.assertLeft(Turn("look", None, asks[:number]), level="report", ended=-signal.SIGKILL,
                                run=lambda: self.killed(wanted))

    def test_f3_killed_in_the_second_turn(self):
        self.look("first", ["github.pulls"], "print('found it')")
        self.look("second", ["github.issues"], "print('found it')")
        self.enable("first", "second", level="report")
        self.assertLeft(Turn("first", "reported", FIRST, ["pulls"], "found it"), Turn("second", None, ["ISSUES"]),
                        level="report", ended=-signal.SIGKILL, run=lambda: self.killed("ISSUES"))

    # The reserved name

    def reserve(self, level, commit, never=()):
        """A new target whose git holds what commit put there, for a cleaner with inputs and for one without."""
        self.fresh_repo()
        self.enable("needs", "plain", level=level, never=never)
        commit()
        self.commit()

    def assertReserved(self, level):
        why = "the target tracks something named .cleaners-input, a name reserved for the collected inputs"
        self.assertLeft(Turn("needs", "failed", why=why), Turn("plain", "failed", why=why), level=level)
        self.assertEqual(self.hub.tries, 0)

    def test_g1_g2_a_target_that_tracks_the_reserved_name(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")
        name = ".cleaners-input"

        def link():
            (self.repo / name).symlink_to("README.md")
            self.git("add", "-A")

        def submodule():
            self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{name}")

        def gone():
            self.add({f"{name}/github.json": "{}"})
            shutil.rmtree(self.repo / name)
        shapes = [(path, lambda path=path: self.add({path: "{}"}), ()) for path in (
            f"{name}/github.json", name, ".Cleaners-Input/x", ".CLEANERS-INPUT", f"docs/{name}/x", ".cleanerſ-input")]
        shapes += [("link", link, ()), ("submodule", submodule, ()), ("gone", gone, ()),
                   ("hidden", lambda: self.add({f"{name}/x": "{}"}), [name])]
        self.assertEqual(".cleanerſ-input".casefold(), name)
        for level in ("shadow", "report"):
            for shape, commit, never in shapes:
                with self.subTest(ascii(shape), level=level):
                    self.reserve(level, commit, never)
                    self.assertReserved(level)

    def test_g1_an_empty_folder_in_a_commit(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")

        def tree(text):
            done = subprocess.run(["git", "-C", str(self.repo), "mktree"], input=text, capture_output=True, text=True, check=True)
            return done.stdout.strip()

        def empty():
            top = tree(self.git("ls-tree", "HEAD") + f"040000 tree {tree('')}\t.cleaners-input\n")
            commit = self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit-tree", top, "-m", "x").strip()
            self.git("update-ref", "HEAD", commit)
            self.commit = lambda: setattr(self.hub, "head", commit)
        self.addCleanup(lambda: self.__dict__.pop("commit", None))
        self.reserve("report", empty)
        self.assertReserved("report")

    def test_g1_the_names_cannot_be_checked(self):
        """The listing, the look at the names and what each calls break once without a word, for either cleaner."""
        self.look("needs", ["github.pulls"])
        self.look("plain")
        both = [(cleaner, "has_reserved"), (cleaner, "fold")]
        listed = [(cleaner, "committed_names"), (cleaner, "git", lambda repo, *args: "-rtz" in args)]
        for level, places in (("shadow", both), ("report", both + listed)):
            for name, other in (("needs", "plain"), ("plain", "needs")):
                self.enable(name, other, level=level)
                for place, error in itertools.product(places, (OSError, RuntimeError, cleaner.Refused)):
                    with self.subTest(level=level, name=name, place=place[1], error=error):
                        self.fresh().head = self.git("rev-parse", "HEAD").strip()
                        usual = {"needs": Turn("needs", "noop", FIRST, ["pulls"]),
                                 "plain": Turn("plain", "noop", gets=[])}
                        with self.failing(error, *place):
                            self.assertLeft(Turn(name, "failed", why=f"the reserved name could not be checked ({error.__name__})"),
                                            usual[other], level=level)

    def test_g3_g5_names_that_only_look_alike(self):
        code, file = self.copied()
        self.look("needs", ["github.pulls"], code)
        self.look("plain")
        names = (".cleaners-input.md", "cleaners-input/x", ".cleaners-inputs/x", ".cleaners-input-old", "docs/x.cleaners-input")

        def untracked():
            (self.repo / ".cleaners-input").mkdir()
            (self.repo / ".cleaners-input/github.json").write_text("mine")
            self.commit()
        for level in ("shadow", "report"):
            for shape, commit in (("alike", lambda: self.add(dict.fromkeys(names, "x"))), ("untracked", untracked)):
                with self.subTest(shape, level=level):
                    self.reserve(level, commit)
                    self.assertLeft(Turn("needs", "noop", FIRST, ["pulls"]), Turn("plain", "noop", gets=[]), level=level)
                    self.assertHolds(file, "pulls")

    def test_g7_the_file_is_not_listed(self):
        listed = self.folder / "listed"
        self.look("needs", ["github.pulls"], f"open({str(listed)!r}, 'w').write(sys.stdin.read())")
        self.look("plain")

        def more():
            self.add({"docs/deep/a.md": "x", "b.md": "x"})
            (self.repo / "link").symlink_to("docs")
            self.git("add", "-A")
            self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.reserve(level, more)
                self.assertLeft(Turn("needs", "noop", FIRST, ["pulls"]), Turn("plain", "noop", gets=[]), level=level)
                self.assertEqual(sorted(listed.read_text().splitlines()),
                                 [".cleaners.toml", "README.md", "b.md", "docs/deep/a.md", "link", "module"])

    def schedule(self, *names, **more):
        """The names are in the rules with a schedule, and the days of their slots start anew."""
        self.enable(*names, **more)
        rules = self.repo / ".cleaners.toml"
        rules.write_text(rules.read_text().replace('level = "shadow"\n', 'level = "shadow"\nschedule = "0 18 * * *"\n'))
        self.days = {}

    def assertTicked(self, end, act=lambda tick: tick()):
        """The next day's turn of a cleaner leaves this end, with its slot failed or as the ledger says. Nothing is printed."""
        import routine
        at = lambda day: lambda: datetime(2026, 12, 27, 18, 0, 30, tzinfo=timezone.utc) + timedelta(days=day)
        self.fresh()
        cleaner.RUNS.mkdir()
        state = cleaner.RUNS.parent / f"state-{end.name}"
        if state not in self.days:
            self.days[state] = routine.enroll(state, self.repo, end.name, "0 18 * * *", at(0)), itertools.count(1)
        id, days = self.days[state]
        now = at(next(days))

        def run():
            ended = act(lambda: routine.tick(state, id, now))
            pair, = routine.status(state, now)
            row = pair["slots"][-1]
            slot = now().replace(second=0).isoformat()
            self.assertEqual((row["state"], row["slot"], ended["slot"]), (ended["state"], slot, slot))
            return row["state"], bool(row["hold"]), row["transmission"]
        self.assertLeft(end, run=run, ended=(end.end or "failed", False, "not_sent"), printed=None)

    def test_s1_s2_a_scheduled_run_collects_nothing(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")
        self.schedule("needs", "plain")
        for end in (Turn("needs", "failed"), Turn("plain", "noop", gets=[])):
            with self.subTest(end.name):
                self.assertTicked(end)
                self.assertEqual(self.hub.tries, 0)

    # One error at each call (N1, N2, N3, S3)

    ERRORS = [lambda: OSError(WORDS), OSError, lambda: RuntimeError(WORDS), RuntimeError]

    @contextlib.contextmanager
    def watched(self, reached):
        """reached((turn, module, function, place in it, what it calls, "before" or "after")) at each call that cleaner.py and
        inputs.py make in the stretch: from the start of run's loop, or of a scheduled turn, to the removal of the last copy.

        A call of the loop itself has the number of turns done as its turn. The profiler tells of functions, and of a
        generator at its first step; sys.monitoring, new in Python 3.12, tells of types.
        """
        ours = {module.__file__: module.__name__ for module in (cleaner, inputs)}
        profiled = types.FunctionType, types.MethodType, types.BuiltinFunctionType, types.MethodDescriptorType
        monitoring, turn, done = getattr(sys, "monitoring", None), None, 0

        def reach(code, offset, name, moment):
            nonlocal turn
            if code.co_filename not in ours or name == "__del__":  # the interpreter's own doing
                return
            if code is cleaner.run.__code__ and name == "items" and turn is None:
                turn = 0
            if turn is not None:
                reached((turn, ours[code.co_filename], code.co_qualname, offset, name, moment))
            if (code, name, moment) == (cleaner.run_one.__code__, "__exit__", "after"):
                turn = None

        def profile(frame, event, function):
            nonlocal turn, done
            if event in ("call", "return"):
                ran, back = frame.f_code is cleaner.run_one.__code__, frame.f_back
                if ran and event == "return":
                    turn = done = done + 1
                if back:
                    reach(back.f_code, back.f_lasti, frame.f_code.co_name, "before" if event == "call" else "after")
                if ran and event == "call":
                    turn = frame.f_locals["name"]
            elif event in ("c_call", "c_return"):
                reach(frame.f_code, frame.f_lasti, function.__name__, "before" if event == "c_call" else "after")

        def unprofiled(moment):
            def see(code, offset, function, _):
                if not isinstance(function, profiled):
                    reach(code, offset, getattr(function, "__name__", type(function).__name__), moment)
            return see
        if monitoring:
            tool, events = monitoring.PROFILER_ID, monitoring.events
            monitoring.use_tool_id(tool, "inputs")
            monitoring.register_callback(tool, events.CALL, unprofiled("before"))
            monitoring.register_callback(tool, events.C_RETURN, unprofiled("after"))
            monitoring.set_events(tool, events.CALL)
        sys.setprofile(profile)
        try:
            yield
        finally:
            sys.setprofile(None)
            if monitoring:
                monitoring.set_events(tool, 0)
                monitoring.free_tool_id(tool)

    def swept(self, run, places, meant=None, error=None):
        """What run returns, or the error that left it. places gets each place it reached, with how many lines the log had then.

        At the place that was meant it raises error instead. A place counts once in each turn, at its first call.
        """
        fired = []

        def reached(place):
            if meant is None:
                places.setdefault(place, self.noted)
            elif place == meant and not fired:
                fired.append(place)
                raise error()
        with self.watched(reached):
            try:
                ended = run()
            except (OSError, RuntimeError) as left:
                ended = type(left)
        self.assertEqual(fired, [meant] if meant else [])
        return ended

    def assertReaches(self, places, *calls):
        """The list holds these calls, before and after. The profiler of Python 3.11 says nothing of a type."""
        listed = {(function.split(".")[0], name, moment) for _, _, function, _, name, moment in places}
        for function, name, *of_a_type in calls:
            if hasattr(sys, "monitoring") or not of_a_type:
                self.assertLessEqual({(function, name, "before"), (function, name, "after")}, listed)

    def quick(self, found):
        """Answer for the detectors, with a small environment and without what comes after the stretch."""
        self.found = found
        self.patch(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "GH_TOKEN": TOKEN}, clear=True))
        self.patch(mock.patch.multiple(cleaner, version=lambda: "unknown", is_evidence=lambda *_: False))

    def cards(self, needs):
        for name, sections in needs.items():
            self.look(name, [f"github.{section}" for section in sections] or None)

    def spread(self, check, cases):
        """check(*case) for each case, in up to eight processes, each with a folder of its own for what a run leaves."""
        def child(mine, answer):
            warnings.simplefilter("ignore", ResourceWarning)  # an error before a file is closed leaves that to the interpreter
            own = self.folder / f"child-{os.getpid()}"
            (own / "temp").mkdir(parents=True)
            cleaner.RUNS, tempfile.tempdir, os.environ["TMPDIR"], wrong = own / "runs", None, str(own / "temp"), []
            for case in mine:
                try:
                    check(*case)
                except Exception:
                    wrong.append(f"{case}\n{traceback.format_exc(limit=-2)}")
            answer.send((len(mine), wrong))
        fork, count, children = multiprocessing.get_context("fork"), min(8, os.cpu_count() or 1), []
        for number in range(count):
            here, there = fork.Pipe(duplex=False)
            children.append((fork.Process(target=child, args=(cases[number::count], there)), here))
            children[-1][0].start()
            there.close()
        answers = [here.recv() for _, here in children]
        for process, _ in children:
            process.join()
        self.assertEqual(sum(ran for ran, _ in answers), len(cases))
        wrong = [text for _, texts in answers for text in texts]
        self.assertEqual(len(wrong), 0, "\n".join(wrong[:5]))

    def assertTurns(self, needs, places, place=None, error=OSError, level="shadow", asks=ASKS, late=""):
        """A run of cleaners with these needs, {name: sections}, leaves what section 1 of the record gives for one error at place.

        Without a place nothing goes wrong, and places, {}, is filled with the calls of that run. late is why a section that is
        asked for in START's turn is missing.
        """
        at, turns, memory = [*places].index(place) if place else None, [], {}  # {section settled: why it is missing, or ""}
        kind, says, leaves = type(error()).__name__, str(error()), isinstance(error(), RuntimeError)
        found = self.found.strip()

        def step(function, name, moment="before"):
            return next(index for index, (turn, _, code, _, called, when) in enumerate(places)
                        if (turn, code.split(".")[0], called, when) == (place[0], function, name, moment))

        def why():
            section = next(filter(memory.get, needs[name]), None)
            return section and f"github.{section} was not collected: {memory[section]}"
        for name in [*needs][:place[0]] if place and type(place[0]) is int else needs:  # P1 stops at the turns done
            lacks = [section for section in needs[name] if section not in memory]
            if not place or place[0] != name or (place[2], place[4]) == ("read", "close"):
                asked = ["START"] if lacks and not memory else []
                memory |= dict.fromkeys(lacks, late if asked else "")
                asked += [ask for section in lacks for ask in asks[section]]
                turns.append(Turn(name, "failed", asked, why=why()) if why() else
                             Turn(name, "reported" if found else "noop", asked, needs[name], found))
                continue
            # The turn of the error: what the clean run had noted in it by then, and no more.
            log = [line for line in self.clean[:places[place]] if line[0] == len(turns)]
            asked, gets = [line[1] for line in log if line[1] != "detector"], needs[name] if "detector" in str(log) else None
            leaving = at >= step("run_one", "__exit__")
            first = step("run_one", "committed_names" if level == "report" else "has_reserved")
            if first <= at <= step("run_one", "has_reserved", "after"):  # P3
                turns.append(Turn(name, "failed", asked, why=f"the reserved name could not be checked ({kind})"))
            elif not needs[name]:  # P2 and P4 without inputs
                end = None if leaves else "failed" if says else "reported" if leaving and found else "noop"
                kept = found if leaving and end else ""
                turns.append(Turn(name, end, gets=gets, found=kept, why="" if kept else says))
                if leaves:
                    break
            else:
                caught = False
                for number, one in enumerate(steps := ([] if memory else ["start"]) + lacks):
                    begun, done = step("collect", one), step("collect", one, "after")
                    if at < begun - 1:  # not even the call of attempt was reached
                        break
                    # attempt returns some calls later when it has a reason to tell; its place is listed for the first section only.
                    if at > next((index for index, place in enumerate(places) if index > done
                                  and (place[0], place[2], *place[4:]) == (name, "collect", "attempt", "after")), done):
                        memory |= {} if one == "start" else {one: late if "start" in steps else ""}
                        continue
                    caught = begun <= at <= done
                    reason = f"no usable answer from GitHub ({kind})" if caught else inputs.CUT
                    memory |= dict.fromkeys(SECTIONS if one == "start" else [one], reason)
                    if caught and one != "start":  # each section is on its own
                        memory |= dict.fromkeys(steps[number + 1:], "")
                        asked += [ask for section in steps[number + 1:] for ask in asks[section]]
                    break
                inside = step("hand_over", "collect") <= at < step("run_one", "hand_over", "after")
                turns.append(Turn(name, "failed", asked, gets, found if leaving else "", why() if caught else
                                  f"the inputs could not be collected or written ({kind})" if inside else says or kind))
        ended, told = None, []
        if place and type(place[0]) is int:  # P1
            ended, told = (RuntimeError, []) if leaves else (1, [says])
        elif turns[-1].end is None:
            ended = RuntimeError
        self.assertLeft(*turns, level=level, ended=ended, told=told,
                        run=lambda: self.swept(self.command, places, place, error))
        if not place:
            self.clean = [json.loads(line) for line in (cleaner.RUNS.parent / "log").read_text().splitlines()]

    CARDS = {"needs": ["pulls"], "plain": [], "both": ["pulls", "issues"], "other": [], "few": ["issues"]}
    ORDERS = ("needs", "plain", "both"), ("plain", "needs", "other"), ("both", "few")

    def test_n1_n2_one_error_at_each_call_of_a_run(self):
        self.quick(found="found it\n")
        self.cards(self.CARDS)
        runs, cases, some, seen = {}, [], itertools.cycle(range(4)), collections.defaultdict(set)
        for where in itertools.product(("shadow", "report"), self.ORDERS):
            level, order = where
            needs = {name: self.CARDS[name] for name in order}
            self.fresh_repo()
            self.enable(*order, level=level)
            head = self.hub.head
            for _ in range(2):  # the first run of a process makes a few calls of its own
                self.fresh().head, places = head, {}
                self.assertTurns(needs, places, level=level)
            runs[where] = self.repo, head, needs, places, self.clean
            if len(order) == 3:
                self.assertReaches(places, ("run", "run_one"), ("load_card", "read_text"), ("is_case", "map", type),
                                   ("run_cases", "detect"), ("run_one", "list", type), ("has_reserved", "fold"),
                                   ("hand_over", "collect"), ("hand_over", "mkdir"), ("read", "request"), ("_is", "type", type),
                                   ("run_one", "__exit__"),
                                   ("is_plain_file", "lstat") if level == "shadow" else ("copy_commit", "int", type))
            # The third order is there for what one turn's collection leaves to the next.
            for place in places if len(order) == 3 else [place for place in places if place[1] == "inputs"]:
                # All four errors where a call first shows for this level and kind of cleaner, or is the loop's; then one in turn.
                call = level, place[0] if type(place[0]) is int else bool(needs[place[0]]), place[1:]
                errors = [next(some)] if call in seen and type(place[0]) is not int else range(4)
                seen[call] |= {*errors}
                cases += [(where, place, number) for number in errors]
        self.assertEqual({frozenset(errors) for errors in seen.values()}, {frozenset(range(4))})

        def check(where, place, number):
            self.repo, head, needs, places, self.clean = runs[where]
            self.fresh().head = head
            self.assertTurns(needs, places, place, self.ERRORS[number], where[0])
        self.spread(check, cases)

    def test_n2_nothing_found(self):
        self.quick(found="")
        self.cards(self.CARDS)
        for level, order in itertools.product(("shadow", "report"), self.ORDERS):
            with self.subTest(level=level, order=order):
                self.fresh()
                self.enable(*order, level=level)
                self.assertTurns({name: self.CARDS[name] for name in order}, {}, level=level)

    def test_x1_one_error_while_a_failure_gets_its_reason(self):
        """A planted case comes out wrong, which is no error, and then any call of that turn fails with the token in its text."""
        self.quick(found="")
        self.look("needs", ["github.pulls"], card=self.REFUSES)
        self.look("plain")
        self.enable("needs", "plain")
        after = Turn("plain", "noop", gets=[])
        own, places = "it fails its own cases (refused); see: python3 cleaner.py test needs", {}
        for _ in range(2):
            places.clear()
            self.fresh()
            self.assertLeft(Turn("needs", "failed", why=own), after, run=lambda: self.swept(self.command, places))
        mine = [place for place in places if place[0] == "needs"]
        # The turn goes on to its record, which is not in the stretch.
        mine = mine[:next(index for index, place in enumerate(mine) if (place[2], place[4]) == ("run_one", "now"))]
        self.assertReaches(mine, ("run_cases", "detect"), ("run_one", "get"), ("run_one", "map", type))
        for place, error in itertools.product(mine, (OSError, RuntimeError)):
            with self.subTest(place, error=error), warnings.catch_warnings(action="ignore", category=ResourceWarning):
                self.fresh()
                self.assertLeft(Turn("needs", "failed", why=error.__name__), after,
                                run=lambda: self.swept(self.command, {}, place, lambda: error(f"with {TOKEN} in it")))

    def test_n3_an_error_before_the_first_turn(self):
        self.look("needs", ["github.pulls"])
        self.look("plain")
        self.enable("needs", "plain")
        for error in self.ERRORS:
            leaves = isinstance(error(), RuntimeError)
            with self.failing(error, pathlib.Path, "read_text", lambda path, **_: path == self.repo / ".cleaners.toml"):
                self.assertLeft(ended=RuntimeError if leaves else 1, told=[] if leaves else [str(error())])
            self.assertEqual((self.hub.tries, self.started), (0, []))

    def test_s3_one_error_at_each_call_of_a_scheduled_turn(self):
        self.quick(found="")
        self.look("needs", ["github.pulls"])
        self.look("plain")
        self.schedule("needs", "plain")
        turn = lambda places, end, *fault: self.assertTicked(end, lambda tick: self.swept(tick, places, *fault))
        cases = []
        for clean, last in ((Turn("needs", "failed"), "hand_over"), (Turn("plain", "noop", gets=[]), "detect")):
            for _ in range(2):
                places = {}
                turn(places, clean)
            places = {place: noted for place, noted in places.items() if place[0] == clean.name}
            self.assertReaches(places, ("load_card", "read_text"), ("is_case", "map", type), ("run_one", "list", type),
                               ("is_plain_file", "lstat"), ("has_reserved", "fold"), ("run_one", "__exit__"), ("run_one", last))
            calls = [place[2:3] + place[4:] for place in places]
            guard = range(calls.index(("run_one", "has_reserved", "before")), calls.index(("run_one", "has_reserved", "after")) + 1)
            for index, (place, noted) in enumerate(places.items()):
                for number, error in enumerate(self.ERRORS):
                    leaves = clean.name == "plain" and isinstance(error(), RuntimeError) and index not in guard
                    cases.append((Turn(clean.name, None if leaves else "failed", gets=[] if noted else None), place, number))
        self.spread(lambda end, place, number: turn({}, end, place, self.ERRORS[number]), cases)

    # What the rules list (K1 to K9)

    PAIR = ["github.pulls", "github.issues"]

    def refusal(self, name, *lacks):
        return Turn(name, "blocked", why=f".cleaners.toml does not list {', '.join(lacks)} in cleaners.{name}.inputs")

    def test_k1_a_refusal_changes_nothing_for_the_others(self):
        self.look("first", ["github.pulls"], "print('found it')")
        self.look("second", ["github.pulls"])
        self.look("plain", None, "print('found it')")
        self.look("refused", self.PAIR, "print('found it')")
        others = {"first": Turn("first", "reported", FIRST, ["pulls"], "found it"), "second": Turn("second", "noop", gets=["pulls"]),
                  "plain": Turn("plain", "reported", gets=[], found="found it")}
        refused = self.refusal("refused", *self.PAIR)
        lists = {"first": ["github.pulls"], "second": ["github.pulls"], "plain": None, "refused": None}
        for level, position in itertools.product(("shadow", "report"), range(4)):
            with self.subTest(level=level, position=position):
                order = [*others]
                order.insert(position, "refused")
                self.fresh()
                self.enable(*order, level=level, lists=lists, off=["refused"])
                without = self.assertEverything(*others.values(), level=level)
                self.fresh()
                self.enable(*order, level=level, lists=lists)
                turns = [*others.values()]
                turns.insert(position, refused)
                run = self.assertEverything(*turns, level=level)
                self.assertEqual((without.pop("ended"), run.pop("ended")), (0, 1))
                own = [line for line in run["printed"] if line.startswith("refused: ")]
                self.assertEqual((len(own), own[0]), (2, f"refused: BLOCKED, {refused.why}"))
                run["printed"] = [line for line in run["printed"] if line not in own]
                self.assertEqual(run["ledger"].pop(position)["cleaner"], "refused")
                for one in (without, run):  # a line of the log starts with how many the ledger had
                    one["log"] = [line[1:] for line in one["log"]]
                self.assertEqual(run, without)

    def test_k2_each_name_that_is_missing_is_told(self):
        self.look("two", self.PAIR)
        self.look("four", NEEDS)
        cases = [("two", ["github.pulls"], ["github.issues"]), ("two", ["github.issues"], ["github.pulls"]),
                 ("two", ["github.milestones", "github.branches"], self.PAIR)]
        cases += [("four", [need for need in NEEDS if need != lack], [lack]) for lack in NEEDS]
        for level, (name, listed, lacks) in itertools.product(("shadow", "report"), cases):
            with self.subTest(name, level=level, listed=listed):
                self.fresh()
                self.enable(name, level=level, lists={name: listed})
                self.assertEverything(self.refusal(name, *lacks), level=level)

    def test_k3_no_key_and_an_empty_list_allow_nothing(self):
        self.look("two", self.PAIR)
        for level, listed in itertools.product(("shadow", "report"), (None, [])):
            with self.subTest(level=level, listed=listed):
                self.fresh()
                self.enable("two", level=level, lists={"two": listed})
                self.assertEverything(self.refusal("two", *self.PAIR), level=level)

    def test_k4_a_longer_list_gives_nothing_more(self):
        self.look("one", ["github.pulls"], "print('found it')")
        self.look("none")
        self.look("empty", [])
        turns = (Turn("one", "reported", FIRST, ["pulls"], "found it"), Turn("none", "noop", gets=[]), Turn("empty", "noop", gets=[]))
        for level in ("shadow", "report"):
            with self.subTest(level):
                runs = []
                for lists in ({"one": ["github.pulls"], "none": None, "empty": []}, {"empty": ["github.issues"]}):
                    self.fresh()
                    self.enable("one", "none", "empty", level=level, lists=lists)
                    runs.append(self.assertEverything(*turns, level=level))
                self.assertEqual(*runs)

    def test_k5_which_refusal_wins(self):
        self.look("look", ["github.pulls"])
        Base.make(self, "wrong", "print('other')", 'inputs = ["github.pulls"]\n' + CARD)
        for level, (name, token, files) in itertools.product(("shadow", "report"), (
                ("wrong", TOKEN, {}), ("look", "", {}), ("look", TOKEN, {".cleaners-input/x": "{}"}))):
            with self.subTest(name, level=level, token=bool(token), files=files), mock.patch.dict(os.environ, GH_TOKEN=token):
                self.fresh_repo()
                self.add(files)
                self.enable(name, level=level, lists={name: None})
                self.assertEverything(self.refusal(name, "github.pulls"), level=level)
        self.fresh_repo()
        self.look("broken", card="= no TOML")
        with self.assertRaises(ValueError) as broken:
            tomllib.loads("= no TOML")
        self.look("unknown", ["github.pulls", "github.checks"])
        why = {"absent": "cleaners/absent/cleaner.toml does not exist", "broken": f"cleaner.toml is not TOML: {broken.exception}",
               "unknown": f"cleaner.toml: `inputs` is a list that takes only {', '.join(NEEDS)}"}
        for level, (name, reason), listed in itertools.product(("shadow", "report"), why.items(), (None, NEEDS)):
            with self.subTest(name, level=level, listed=listed):
                self.fresh()
                self.enable(name, level=level, lists={name: listed})
                self.assertEverything(Turn(name, "failed", why=reason), level=level)
        for level, reason in (("propose", "this version runs only the levels shadow and report, not propose"),
                              ("report", "the level report needs outputs.issue of 1 or more in .cleaners.toml")):
            with self.subTest(level, reason=reason):
                self.fresh()
                self.enable(more=f'[cleaners.look]\nenabled = true\nlevel = "{level}"\n')
                self.assertEverything(ended=1, printed=[f"look: REFUSED, {reason}"])

    def test_k6_a_key_that_is_not_committed_does_not_count_at_report(self):
        self.look("look", ["github.pulls"], "print('found it')")
        self.enable("look", level="report", lists={"look": None})
        with open(self.repo / ".cleaners.toml", "a") as rules:
            rules.write('inputs = ["github.pulls"]\n')
        self.assertEverything(Turn("look", "failed", why="report needs the committed .cleaners.toml"), level="report",
                              planted=["look"])

    FAULT = "cleaners.look.inputs: must be a list from ('github.pulls', 'github.issues', 'github.milestones', 'github.branches')"

    def test_k7_a_wrong_key_stops_every_cleaner(self):
        self.look("look", ["github.pulls"])
        self.look("other")
        for listed in (["github.checks"], "github.pulls", ["github.pulls", "github.checks"]):
            with self.subTest(listed):
                self.fresh()
                self.enable("other", "look", lists={"look": listed})
                self.assertEverything(ended=1, told=[".cleaners.toml is invalid:", f"  {self.FAULT}"])

    def test_k8_scheduled_slots_in_a_row(self):
        import routine
        self.look("look", ["github.pulls"])
        now = datetime(2026, 12, 27, 18, 0, 30, tzinfo=timezone.utc)
        self.patch(mock.patch.object(routine, "_utc", lambda: now))
        state, id = self.folder / "state", None
        refused, general = self.refusal("look", "github.pulls"), "the report was refused before anything was sent"
        for listed, end, reason, turns, planted in (
                (None, "blocked", general, [refused], []),
                (NEEDS, "failed", "the check or the delivery failed and nothing was sent", [Turn("look", "failed")], ["look"]),
                ([], "blocked", general, [refused], []), (["github.checks"], "blocked", "invalid rules file", [], []),
                (NEEDS, "failed", "the check or the delivery failed and nothing was sent", [Turn("look", "failed")], ["look"])):
            with self.subTest(listed=listed):
                self.fresh()
                self.schedule("look", lists={"look": listed})
                cleaner.RUNS.mkdir()
                id = id or routine.enroll(state, self.repo, "look", "0 18 * * *", lambda: now)
                now += timedelta(days=1)

                def run():
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = routine.main(["routine.py", "tick", str(state), id])
                    pair, = routine.status(state, lambda: now)
                    row = pair["slots"][-1]
                    return code, out.getvalue(), row["slot"], row["state"], row["transmission"], row["hold"], pair["held"]
                slot = now.replace(second=0).isoformat()
                self.assertEverything(*turns, planted=planted, run=run, printed=None, ended=(
                    1, f"{slot} {end}: {reason}\n", slot, end, "not_sent", False, False))

    def test_k9_one_error_at_each_call_of_a_refused_turn(self):
        """This row looks at less: the end, the outcomes, the requests and whose turn made them, the detectors, the temporary
        folders, whose the notes are."""
        self.found = "found it\n"
        self.patch(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "GH_TOKEN": TOKEN}, clear=True))
        self.look("refused", self.PAIR)
        self.look("next", ["github.pulls"])
        report = ["GET /repos/Team/project/commits?per_page=1", "GET /repos/Team/project/issues?state=open&per_page=100&page=1",
                  "POST /repos/Team/project/issues"]
        runs, cases = {}, []

        def go(level, head, places, ended, outcomes, *fault):
            self.fresh().head = head
            first = len(self.started)
            with self.folders() as made:
                left = self.left(lambda: self.swept(self.command, places, *fault))
            goes_on = len(outcomes) == 2  # the next cleaner had its turn
            self.assertEqual(
                (left["ended"], [(entry["cleaner"], entry["outcome"]) for entry in left["ledger"]], self.requests(),
                 [name for name, _ in self.started[first:]], len(made), [name for name, _ in left["notes"]]),
                (ended, [*zip(("refused", "next"), outcomes)], (FIRST + report * (level == "report")) * goes_on,
                 ["next"] * 3 * goes_on, 3 * goes_on, ["next"] * goes_on))
            self.assertEqual({line[0] for line in left["log"]}, {1} if goes_on else set())  # nothing in the refused turn
        for level in ("shadow", "report"):
            self.fresh_repo()
            self.enable("refused", "next", level=level, lists={"refused": None})
            head = self.hub.head
            for _ in range(2):  # the first run of a process makes a few calls of its own
                places = {}
                go(level, head, places, 1, ["blocked", "reported"])
            mine = [place for place in places if place[0] == "refused"]
            self.assertReaches(mine, ("run_one", "load_card"), ("run_one", "unlisted"), ("run_one", "Refused", type),
                               ("run_one", "get"), ("run_one", "now"), ("run_one", "repo_name"), ("run_one", "version"),
                               ("run_one", "print"), ("run_one", "write"))
            runs[level] = self.repo, head
            calls = [(place[2], *place[4:]) for place in mine]
            compared, recording, written = (calls.index(("run_one", *call)) for call in (
                ("unlisted", "after"), ("now", "before"), ("write", "after")))
            for (index, place), (number, error) in itertools.product(enumerate(mine), enumerate(self.ERRORS)):
                if index < recording:
                    end = 1, ["failed" if index <= compared else "blocked", "reported"]
                else:
                    end = RuntimeError if isinstance(error(), RuntimeError) else 1, ["blocked"] * (index >= written)
                cases.append((level, place, number, *end))

        def check(level, place, number, ended, outcomes):
            self.repo, head = runs[level]
            go(level, head, {}, ended, outcomes, place, self.ERRORS[number])
        self.spread(check, cases)


class Init(Base):
    def init(self, answer="claude"):
        with mock.patch("builtins.input", side_effect=[answer]) as asked:
            code, out = self.call("init", self.repo)
        self.asked = asked.called
        return code, out

    def config(self):
        return self.repo / ".cleaners.toml"

    def test_the_rules_it_writes_work_in_a_run(self):
        broken = "[x](gone.md)"
        self.add({"README.md": broken, "secrets/a.md": broken, "docs/.ENV.md": broken})
        code, out = self.init(" Both ")
        self.assertEqual(code, 0, out)
        text = self.config().read_text(encoding="utf-8")
        self.assertIn(text, out)
        rules = tomllib.loads(text)
        self.assertEqual(cleaner.validate.check_rules(rules), [])
        self.assertEqual(rules["privacy"]["providers"], ["claude", "codex"])
        self.assertEqual(rules["cleaners"], {"docs-refs": {"enabled": True, "level": "shadow"}})
        with mock.patch.object(cleaner, "CLEANERS", ROOT / "cleaners"):
            code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        self.assertIn("would report 1,", out)
        self.assertIn("README.md:1: link to 'gone.md'", out)

    def test_private_files_are_covered(self):
        hidden = cleaner.never_read_filter(cleaner.NEVER_READ)
        for path in (".env", "app/.env.local", "a.pem", "tls/site.KEY", "home/id_rsa", "id_ed25519", "x/secrets/deep/a.md"):
            with self.subTest(path):
                self.assertTrue(hidden(path))
        self.assertFalse(hidden("docs/secrets.md"))

    def test_the_summary_comes_from_names(self):
        out = cleaner.summarize(["README.md", "docs/a.md", "a.py", "b.py", "c.ts", ".markdownlint.json", ".env", "x.pem"])
        self.assertEqual(out.splitlines(), ["Markdown files: 2", "Languages: Python (2), TypeScript (1)",
                                            "Docs checks: markdownlint", "Excluded files: 2, matched by .env*, *.pem"])

    def test_no_or_wrong_answer_writes_nothing(self):
        self.add({"README.md": "x"})
        for answer, code in (("", 0), ("  ", 0), (EOFError(), 0), (KeyboardInterrupt(), 0), ("gemini", 1), ("yes", 1)):
            with self.subTest(repr(answer)):
                got, out = self.init(answer)
                self.assertEqual(got, code, out)
                self.assertIn("providers must be" if code else "Cancelled", out)
                self.assertTrue(self.asked)
                self.assertFalse(self.config().exists())

    def test_a_repo_without_readable_markdown_is_refused_before_the_question(self):
        self.add({"a.py": "x", "secrets/a.md": "x", "gone.md": "x"})
        (self.repo / "gone.md").unlink()
        (self.repo / "link.md").symlink_to("secrets/a.md")
        self.git("add", "link.md")
        (self.repo / "untracked.md").write_text("x")
        code, out = self.init()
        self.assertEqual(code, 1)
        self.assertIn("no tracked .md", out)
        self.assertFalse(self.asked)
        self.assertFalse(self.config().exists())

    def test_it_never_replaces_a_rules_file(self):
        self.add({"README.md": "x"})
        self.assertEqual(self.init()[0], 0)
        before = self.config().read_bytes()
        code, out = self.init("codex")
        self.assertEqual((code, self.asked), (1, False))
        self.assertIn("already has", out)
        self.assertEqual(self.config().read_bytes(), before)
        self.git("add", "-A")
        self.config().unlink()  # tracked, and deleted from the folder only
        self.assertEqual((self.init()[0], self.asked), (1, False))
        self.assertFalse(self.config().exists())

    def test_root_with_a_line_break_never_selects_a_sibling(self):
        self.add({"README.md": "x"})
        other = self.repo
        for suffix in ("\n", "\r", "\r\n"):
            self.repo = self.folder / ("target" + suffix)
            self.repo.mkdir()
            self.git("init", "-q")
            self.add({"README.md": "x"})
            self.assertEqual(self.init()[0], 1)
            self.assertFalse((other / ".cleaners.toml").exists())

    def test_replacing_the_repo_during_the_prompt_cannot_redirect_the_write(self):
        self.add({"README.md": "x"})
        outside = self.folder / "outside"
        outside.mkdir()

        def switch(_):
            self.repo.rename(self.folder / "moved")
            self.repo.symlink_to(outside, target_is_directory=True)
            return "codex"

        with mock.patch("builtins.input", side_effect=switch):
            self.assertEqual(self.call("init", self.repo)[0], 1)
        self.assertFalse((outside / ".cleaners.toml").exists())

    def test_init_respects_file_access_and_skips_hidden_folders(self):
        self.add({"README.md": "x", "secrets/note.md": "x"})
        for name in ("README.md", "secrets"):
            path = self.repo / name
            path.chmod(0)
            self.addCleanup(path.chmod, 0o755)
        self.assertIn("cannot read", self.init()[1])
        (self.repo / "README.md").chmod(0o644)
        self.assertEqual(self.init()[0], 0)

    def test_it_follows_no_link(self):
        self.add({"README.md": "x"})
        outside = self.folder / "outside.toml"
        self.config().symlink_to(outside)  # leads nowhere yet
        self.assertEqual((self.init()[0], self.asked), (1, False))
        self.assertFalse(outside.exists())
        outside.write_text("mine")
        self.assertEqual((self.init()[0], self.asked), (1, False))
        self.assertEqual(outside.read_text(), "mine")

    def test_a_link_made_during_the_question_is_not_followed(self):
        self.add({"README.md": "x"})
        outside = self.folder / "outside.toml"
        with mock.patch("builtins.input", side_effect=lambda _: self.config().symlink_to(outside) or "claude"):
            code, out = self.call("init", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("appeared meanwhile", out)
        self.assertFalse(outside.exists())


class Report(Base):
    def setUp(self):
        super().setUp()
        self.git("remote", "add", "origin", "git@github.com:team/project.git")
        rules = RULES.format(name="look", level="report", never='[".env*"]')
        self.add({".cleaners.toml": rules + "outputs = { issue = 1 }\n", ".env": "private", "README.md": "published"})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "rules")
        self.head = self.git("rev-parse", "HEAD").strip()
        auth = mock.patch.dict(os.environ, GH_TOKEN="test-token", GITHUB_TOKEN="")
        auth.start()
        self.addCleanup(auth.stop)
        patch = mock.patch("http.client.HTTPSConnection")
        self.connect = patch.start()
        self.addCleanup(patch.stop)
        self.http = self.connect.return_value

    def findings(self):
        self.make("look", PASSES + "print('README.md:2: missing')\nprint('``` @someone')")

    def replies(self, *replies):
        responses = []
        for status, data in [(200, [{"sha": self.head}]), *replies]:
            response = mock.Mock(status=status)
            response.read.return_value = json.dumps(data).encode()
            responses.append(response)
        self.http.getresponse.side_effect = responses

    def test_report_groups_findings_on_origin_and_reuses_the_open_issue(self):
        self.findings()
        before = self.git("status", "--porcelain", "--ignored")
        self.replies((200, []), (201, {"number": 7}))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        self.assertIn("https://github.com/team/project/issues/7", out)
        self.assertEqual(self.connect.call_args.args[0], "api.github.com")
        check, get, post = self.http.request.call_args_list
        self.assertEqual(check.args, ("GET", "/repos/team/project/commits?per_page=1"))
        self.assertEqual(post.kwargs["headers"]["Authorization"], "Bearer test-token")
        self.assertEqual(get.args[0], "GET")
        self.assertIn("state=open", get.args[1])
        self.assertEqual(post.args[:2], ("POST", "/repos/team/project/issues"))
        body = json.loads(post.kwargs["body"] if "body" in post.kwargs else post.args[2])
        self.assertEqual(set(body), {"title", "body"})
        self.assertIn("look", body["title"])
        self.assertIn("    README.md:2: missing", body["body"])
        self.assertIn("    ``` @someone", body["body"])
        self.assertNotIn("test-token", str(body) + out)
        self.assertEqual(self.git("status", "--porcelain", "--ignored"), before)
        entry, = self.ledger()
        self.assertEqual((entry["level"], entry["outcome"]), ("report", "reported"))
        self.assertNotIn("README.md", str(entry))
        self.assertNotIn("issues/7", str(entry))
        self.assertEqual(len(list(cleaner.RUNS.glob("*.txt"))), 1)

        self.http.request.reset_mock()
        issue = dict(body, number=7)
        self.replies((200, [dict(issue, number=8, pull_request={})] * 100), (200, [issue]))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        self.assertIn("https://github.com/team/project/issues/7", out)
        _, first, second = self.http.request.call_args_list
        self.assertEqual([first.args[0], second.args[0]], ["GET", "GET"])
        self.assertIn("page=2", second.args[1])
        self.assertEqual(len(self.ledger()), 2)

    def configure_report(self, metadata, outputs="issue = 1, label = 1"):
        rules = RULES.format(name="look", level="report", never='[".env*"]')
        self.add({".cleaners.toml": rules + f"outputs = {{ {outputs} }}\n" + metadata})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "metadata")
        self.head = self.git("rev-parse", "HEAD").strip()
        self.findings()

    def test_issue_note_and_one_existing_label_on_creation_only(self):
        self.configure_report('issue_note = """Maintenance\nDone when: links work."""\nissue_label = "maintenance"')
        label = {"name": "maintenance"}
        self.replies((200, []), (200, {"permissions": {"push": True}}), (200, label),
                     (201, {"number": 7, "labels": [label]}))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        _, _, repo, lookup, post = self.http.request.call_args_list
        self.assertEqual(repo.args, ("GET", "/repos/team/project"))
        self.assertEqual(lookup.args, ("GET", "/repos/team/project/labels/maintenance"))
        self.assertEqual(post.args, ("POST", "/repos/team/project/issues"))
        payload = json.loads(post.kwargs["body"])
        self.assertEqual(payload["labels"], ["maintenance"])
        self.assertTrue(payload["body"].startswith("Maintenance\nDone when: links work.\n\n"))
        self.assertIn("    README.md:2: missing", payload["body"])
        self.assertEqual(self.ledger()[0]["outcome"], "reported")
        self.assertNotIn("Maintenance", str(self.ledger()))
        issue = dict(payload, number=7, labels=[label], body=payload["body"].replace("\n", "\r\n"))
        for existing, expected in [(issue, 0), (dict(issue, labels=[]), 1),
                                   (dict(issue, body=issue["body"].split("\r\n\r\n", 1)[1]), 1),
                                   (dict(issue, body=issue["body"].replace("Maintenance", "Old note")), 1)]:
            with self.subTest(existing):
                self.http.request.reset_mock()
                self.replies((200, [existing]), (200, {"permissions": {"push": True}}), (200, label),
                             (201, {"number": 8, "labels": [label]}))
                code, out = self.call("run", self.repo)
                self.assertEqual(code, expected, out)
                self.assertIn("issues/7", out)
                self.assertEqual([c.args[0] for c in self.http.request.call_args_list], ["GET", "GET"])

    def test_label_requires_permission_and_an_existing_name_and_confirmation(self):
        self.configure_report('issue_label = "maintenance"')
        allowed = (200, {"permissions": {"push": True}})
        label = (200, {"name": "maintenance"})
        for replies in [[(200, {"permissions": {"push": False}})], [(200, {})],
                        [allowed, (404, {})], [allowed, (200, {"name": "other"})],
                        [allowed, (200, {"name": "maintenance", "archived_at": "2025-01-01T00:00:00Z"})],
                        [allowed, label, (201, {"number": 7, "labels": []})]]:
            with self.subTest(replies):
                self.http.request.reset_mock()
                # A missed refusal would reach a successful creation, not an exhausted mock.
                success = [allowed, label, (201, {"number": 7, "labels": [label[1]]})]
                self.replies((200, []), *replies, *success[len(replies):])
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1, out)
                methods = [c.args[0] for c in self.http.request.call_args_list]
                if replies[-1][0] == 201:
                    self.assertEqual(methods, ["GET"] * 4 + ["POST"])
                    self.assertIn("issues/7", out)
                    self.assertEqual(self.ledger()[-1]["outcome"], "failed")
                else:
                    self.assertEqual(methods, ["GET"] * (2 + len(replies)))

    def test_note_only_needs_no_label_or_extra_requests_and_counts_toward_the_limit(self):
        self.configure_report('issue_note = "Documentation upkeep."', "issue = 1")
        self.replies((200, []), (201, {"number": 7}))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        payload = json.loads(self.http.request.call_args.kwargs["body"])
        self.assertEqual(set(payload), {"title", "body"})
        self.assertIn("Documentation upkeep.", payload["body"])
        self.assertEqual(self.http.request.call_count, 3)
        self.connect.reset_mock()
        with mock.patch.object(cleaner, "ISSUE_LIMIT", len(payload["body"]) - 1):
            code, out = self.call("run", self.repo)
            self.assertEqual(code, 1, out)
            self.assertIn("limit", out)
            self.connect.assert_not_called()

    def test_no_label_permission_stops_before_detection(self):
        self.configure_report('issue_label = "maintenance"', "issue = 1")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("outputs.label", out)
        self.connect.assert_not_called()
        self.assertEqual(self.ledger(), [])

    def test_no_network_for_clean_failed_disabled_or_shadow(self):
        self.make("look", PASSES + "assert 'GH_TOKEN' not in os.environ and not os.path.exists('.env')")
        self.assertEqual(self.call("run", self.repo)[0], 0)
        (cleaner.CLEANERS / "look" / "detect.py").write_text(PASSES + "raise SystemExit(1)")
        self.assertEqual(self.call("run", self.repo)[0], 1)
        self.add({".cleaners.toml": '[privacy]\nproviders=["codex"]\n[cleaners.look]\nenabled=false\nlevel="report"\n'})
        self.assertEqual(self.call("run", self.repo)[0], 0)
        self.rules()
        (cleaner.CLEANERS / "look" / "detect.py").write_text(PASSES + "print('found')")
        self.assertEqual(self.call("run", self.repo)[0], 0)
        self.assertEqual([(r["level"], r["outcome"]) for r in self.ledger()],
                         [("report", "noop"), ("report", "failed"), ("shadow", "reported")])
        self.connect.assert_not_called()

    def test_report_only_publishes_from_the_default_branch(self):
        self.make("look", PASSES + "print(open('README.md').read())")
        self.add({"README.md": "private draft"})
        self.replies((200, []), (201, {"number": 2}))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 0, out)
        payload = self.http.request.call_args.kwargs["body"]
        self.assertIn(b"published", payload)
        self.assertNotIn(b"private draft", payload)

        self.http.request.reset_mock()
        self.head = "0" * 40
        self.replies()
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertEqual(self.ledger()[-1]["outcome"], "blocked")
        self.assertEqual(self.http.request.call_count, 1)
        self.assertEqual(self.http.request.call_args.args[0], "GET")

        self.connect.reset_mock()
        self.add({".cleaners.toml": RULES.format(name="look", level="report", never="[]") + "outputs={issue=1}"})
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("committed", out)
        self.connect.assert_not_called()

    def test_report_does_not_fill_a_partial_clone(self):
        self.make("look", PASSES + "pass")
        self.add({"docs/other.md": "only on the server"})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "docs")
        self.git("config", "uploadpack.allowFilter", "true")
        partial = self.folder / "partial"
        self.git("clone", "-q", "--sparse", "--filter=blob:none", self.repo.as_uri(), str(partial))
        self.repo = partial
        before = self.git("count-objects", "-v")
        code, out = self.call("run", partial)
        self.assertEqual(self.git("count-objects", "-v"), before)
        self.assertEqual(code, 1, out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")
        self.connect.assert_not_called()

    def test_unreadable_issue_body_stops_before_post(self):
        self.findings()
        self.replies((200, [{"title": "Cleaner look: findings", "number": 4, "body": []}]), (201, {"number": 5}))
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")
        self.assertEqual([call.args[0] for call in self.http.request.call_args_list], ["GET", "GET"])

    def test_issue_limit_is_explicit(self):
        self.findings()
        for outputs in ("", "outputs = { issue = 0 }", "outputs = { comment = 1 }"):
            with self.subTest(outputs):
                self.add({".cleaners.toml": RULES.format(name="look", level="report", never="[]") + outputs})
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1, out)
                self.assertIn("outputs.issue", out)
        self.connect.assert_not_called()
        self.assertEqual(self.ledger(), [])

    def test_report_never_guesses_a_destination(self):
        self.findings()
        for url in ("../local", "https://github.com.example.org/org/r", "https://github.com/org/sub/r",
                    "https://github.com/../r", "https://github.com/org/.."):
            with self.subTest(url):
                self.git("remote", "set-url", "origin", url)
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1, out)
                self.assertEqual(self.ledger()[-1]["outcome"], "blocked")
        self.connect.assert_not_called()

    def test_report_never_claims_delivery_on_api_failure(self):
        self.findings()
        for responses in ([(403, {"message": "private detail"})], [(301, {})], [(200, {})], [(200, [{}])],
                          [(200, []), (500, {"message": "private detail"})], [(200, []), (201, {})]):
            with self.subTest(responses):
                self.replies(*responses)
                self.http.request.reset_mock()
                code, out = self.call("run", self.repo)
                self.assertEqual(code, 1, out)
                self.assertNotIn("private detail", out)
                self.assertNotIn("test-token", out)
                self.assertEqual(self.ledger()[-1]["outcome"], "failed")
                self.assertEqual(self.http.request.call_count, 3 if responses[0] == (200, []) else 2)
        self.connect.side_effect = TimeoutError("test-token")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertNotIn("test-token", out)
        self.assertEqual(self.ledger()[-1]["outcome"], "failed")

    def test_a_failure_to_close_the_connection_loses_no_answer(self):
        self.findings()
        for error in (OSError("test-token"), RuntimeError("test-token")):
            with self.subTest(type(error).__name__):
                self.http.close.side_effect = error
                self.replies((200, []), (201, {"number": 7}))
                code, out = self.call("run", self.repo)
                self.assertEqual((code, self.ledger()[-1]["outcome"]), (0, "reported"), out)
                self.assertIn("opened https://github.com/team/project/issues/7", out)
                # What went wrong before the close is what the run tells.
                self.replies((200, []), (500, {}))
                code, out = self.call("run", self.repo)
                self.assertEqual((code, self.ledger()[-1]["outcome"]), (1, "failed"), out)
                self.assertIn("status 500", out)
                self.assertNotIn("test-token", out)

    def test_too_large_for_one_issue_stays_local(self):
        self.make("look", PASSES + "print('x' * 65537)")
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("limit", out)
        self.assertEqual(self.ledger()[0]["outcome"], "blocked")
        self.connect.assert_not_called()

    def test_missing_token_keeps_findings_local(self):
        self.findings()
        with mock.patch.dict(os.environ, GH_TOKEN="", GITHUB_TOKEN=""):
            code, out = self.call("run", self.repo)
        self.assertEqual(code, 1, out)
        self.assertIn("TOKEN", out)
        self.assertEqual(self.ledger()[0]["outcome"], "blocked")
        self.assertIn("README.md:2", next(cleaner.RUNS.glob("*.txt")).read_text())
        self.connect.assert_not_called()


class Fixes(Base):
    """C: a card's ceiling and fix cases."""
    FIXER = ("import json, sys\nasked = json.load(sys.stdin)\ntext = open('README.md').read()\n"
             "print(json.dumps({'abstain': 'kept'} if 'keep' in text else {'files': {'README.md': 'good'}}))\n")
    DETECTOR = "import os\nif os.path.exists('README.md') and 'x' in open('README.md').read(): print('README.md')\n"
    MEND = '[fixes.mend]\nfiles = {"README.md" = "x"}\nfinding = "README.md"\nallow = ["*.md"]\n' \
           'expected_files = {"README.md" = "good"}\n'
    LEAVE = '[fixes.leave]\nfiles = {"README.md" = "x keep"}\nfinding = "README.md"\nallow = ["*.md"]\nabstains = true\n'

    def cleaner(self, more=MEND + LEAVE, ceiling="propose", fixer=FIXER, card=CARD, detector=DETECTOR):
        shutil.rmtree(cleaner.CLEANERS / "look", ignore_errors=True)
        self.make("look", detector, (f'ceiling = "{ceiling}"\n' if ceiling else "") + card + more)
        if fixer is not None:
            (cleaner.CLEANERS / "look/fix.py").write_text(fixer)

    def opened(self):
        """How the part of a run at propose that this card decides ends, and on how many targets a detector ran."""
        import fix
        self.add({"README.md": "x", ".cleaners.toml": "rules"})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x", "--allow-empty")
        rules = {"privacy": {"providers": ["claude"]}, "paths": {"allow": ["**"]},
                 "cleaners": {"look": {"enabled": True, "level": "propose", "outputs": {"pr": 1}}}}
        real, seen = cleaner.detect, []

        def detect(name, folder, paths):
            seen.append(".cleaners.toml" in paths)
            return real(name, folder, paths)
        with mock.patch.object(cleaner, "detect", detect):
            try:
                with fix.opened("look", rules, self.repo, self.git("rev-parse", "HEAD").strip()) as run:
                    return run.found, sum(seen)
            except fix.Blocked:
                return "blocked", sum(seen)
            except cleaner.Refused:
                return "failed", sum(seen)

    def test_every_case_passes_and_is_told(self):
        self.cleaner()
        self.assertEqual(self.call("test", "look"), (0, "".join(
            f"look / {case}: ok\n" for case in ("a", "b", "fixes.mend", "fixes.leave"))))
        self.assertEqual(self.opened(), (["README.md"], 1))

    def test_the_command_itself_runs_them(self):
        """In a process of its own, where cleaner.py is __main__ and fix imports a second copy of it."""
        tool = self.folder / "tool"
        for name in ("cleaner.py", "fix.py", "schema/validate.py"):
            (tool / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, tool / name)
        for more, code, word in ((self.MEND + self.LEAVE, 0, "look / fixes.leave: ok"), (self.MEND, 1, "needs a fix case")):
            self.cleaner(more)
            shutil.copytree(cleaner.CLEANERS, tool / "cleaners", dirs_exist_ok=True)
            done = subprocess.run([sys.executable, str(tool / "cleaner.py"), "test"], capture_output=True, text=True)
            self.assertEqual(done.returncode, code, done)
            self.assertIn(word, done.stdout + done.stderr)
            self.assertNotIn("Traceback", done.stderr)

    def test_c1_c2_a_card_that_does_not_reach_propose(self):
        for more, ceiling, fixer in (("", "propose", None), (self.MEND + self.LEAVE, None, self.FIXER),
                                     (self.MEND + self.LEAVE, "report", self.FIXER)):
            with self.subTest(ceiling=ceiling):
                self.cleaner(more, ceiling, fixer)
                self.assertEqual(self.opened(), ("blocked", 0))
                self.assertEqual(self.call("test", "look")[0], 0)

    def test_c3_c6_c7_c8_a_malformed_card(self):
        both = self.MEND + self.LEAVE
        numbered = CARD.replace('["README.md"]', '["src/a.py:12: x"]')
        for name, more in {
                "c3 no fixer": dict(more="", ceiling="shadow", fixer=None),
                "c3 shadow": dict(ceiling="shadow"), "c3 no level": dict(ceiling="high"),
                "c6 no fixing case": dict(more=self.LEAVE), "c6 no abstaining case": dict(more=self.MEND),
                "c6 no case": dict(more=""), "c6 no fix.py": dict(fixer=None),
                "c6 no case, no ceiling": dict(more="", ceiling=None), "c6 no fix.py, no ceiling": dict(ceiling=None, fixer=None),
                "c7 both": dict(more=both + 'expected_files = {"README.md" = "y"}\n'),
                "c7 neither": dict(more=both.replace("abstains = true\n", "")),
                "c7 another key": dict(more=both.replace("abstains = true", "abstain = true")),
                "c7 no finding": dict(more=both.replace('finding = "README.md"\n', "", 1)),
                "c7 false": dict(more=both.replace("abstains = true", "abstains = false")),
                "a typo": dict(more=both + "abstain = true\n"), "no allow": dict(more=both.replace('["*.md"]', "[]", 1)),
                "a glob": dict(more=both.replace("*.md", "[a].md", 1)), "nothing expected": dict(
                    more=both.replace('expected_files = {"README.md" = "good"}', "expected_files = {}")),
                "c8 a case": dict(card=numbered),
                "c8 a finding": dict(more=both.replace('finding = "README.md"', 'finding = "a:1: x"', 1))
        }.items():
            with self.subTest(name):
                self.cleaner(**more)
                code, out = self.call("test", "look")
                self.assertEqual((code, out.startswith("cleaner.toml: ")), (1, True), out)
                self.assertEqual(self.opened(), ("failed", 0))
                self.rules()
                self.assertIn("look: FAILED, cleaner.toml: ", self.call("run", self.repo)[1])
        self.cleaner("", "report", None, numbered, "import os\nif os.path.exists('README.md'): print('src/a.py:12: x')\n")
        self.assertEqual(self.call("test", "look")[0], 0)

    def test_c4_a_fix_case_that_fails(self):
        for name, more in {"another answer": dict(more=self.MEND.replace('"good"', '"better"') + self.LEAVE),
                           "a finding it does not print": dict(
                               more=self.MEND.replace('finding = "README.md"', 'finding = "other"') + self.LEAVE),
                           "it abstains": dict(fixer=self.FIXER.replace("'keep' in text", "True")),
                           "it is forbidden": dict(more=self.MEND.replace('"*.md"', '"src/**"') + self.LEAVE),
                           "it dies": dict(fixer="raise SystemExit(1)")}.items():
            with self.subTest(name):
                self.cleaner(**more)
                self.assertEqual(self.opened(), ("failed", 0))
                code, out = self.call("test", "look")
                self.assertEqual(code, 1)
                self.assertIn("fixes.mend: FAILED", out)
                for level in ("shadow", "report"):  # C5
                    self.assertEqual(len(self.starts(level)), 3)

    def starts(self, level):
        """The programs that one run at this level starts. It ends reported, with the requests of its level and no fixer."""
        import fix
        real, seen, asked = cleaner.run_detector, [], []

        def running(command, *args, **options):
            if "cwd" in options:
                seen.append(command[-1])
            return real(command, *args, **options)

        def github(method, path, token, payload=None):
            asked.append(method)
            return ([{"sha": self.git("rev-parse", "HEAD").strip()}] if "commits" in path else {"number": 7} if payload else [])
        self.git("config", "remote.origin.url", "https://github.com/o/r.git")
        with one_way(), mock.patch.object(cleaner, "run_detector", running), mock.patch.dict(os.environ, GH_TOKEN="inert"), \
                mock.patch.object(fix, "_start", None), contextlib.redirect_stdout(io.StringIO()):
            entry, _ = cleaner.run_one("look", self.repo, lambda path: False, {"level": level, "outputs": {"issue": 1}}, "rules",
                                       transport=github)
        self.assertEqual((entry["outcome"], asked), ("reported", ["GET", "GET", "POST"] if level == "report" else []))
        self.assertTrue(all(name.endswith("detect.py") for name in seen))
        return seen

    def test_c9_c10_a_line_number_on_the_target(self):
        self.cleaner(detector="import os\nif os.path.exists('.cleaners.toml'): print('src/a.py:12: x')\n"
                              "elif os.path.exists('README.md') and 'x' in open('README.md').read(): print('README.md')\n")
        self.assertEqual(self.opened(), ("failed", 1))
        self.assertEqual(len(self.starts("report")), 3)
        import fix
        for line, numbered in (("src/a.py:12: x", True), ("a b.py:1:2: x", True), ("a:b.py:3: x", True),
                               ("a.md: at 10:30: x", False), ("pr#16: x", False), ("a.py: 12: x", False),
                               ("branch x: 1", False), (":12: x", False), ("a.py:12 x", False)):
            with self.subTest(line):
                self.assertEqual(bool(fix.NUMBERED.match(line)), numbered)

    def test_n21_another_line_of_a_fix_case_has_a_number(self):
        self.cleaner(detector=self.DETECTOR + "if os.path.exists('README.md') and 'keep' in open('README.md').read(): "
                                              "print('src/a.py:12: second')\n")
        code, out = self.call("test", "look")
        self.assertEqual(code, 1)
        self.assertIn("fixes.mend: ok", out)
        self.assertIn("fixes.leave: FAILED", out)
        self.assertEqual(self.opened(), ("failed", 0))

    def test_n18_a_folder_that_nobody_may_list(self):
        """docs-refs, a card of today, ends as before when its folder can be read by name alone."""
        shutil.copytree(ROOT / "cleaners/docs-refs", cleaner.CLEANERS / "look")
        shutil.copytree(ROOT / "scripts", cleaner.CLEANERS.parent / "scripts")
        self.add({"README.md": "[x](gone.md)", ".cleaners.toml": "rules"})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
        os.chmod(cleaner.CLEANERS / "look", 0o111)
        self.addCleanup(os.chmod, cleaner.CLEANERS / "look", 0o755)
        with self.assertRaises(PermissionError):
            os.listdir(cleaner.CLEANERS / "look")
        for level in ("shadow", "report"):
            with self.subTest(level):
                self.starts(level)  # reported, with the requests of its level

    def test_n17_one_answer_to_whether_there_is_a_fixer(self):
        """A tool whose commit holds the card and the detector, and a fix.py that git was told to leave out."""
        self.cleaner()
        tool, host, asked = cleaner.CLEANERS.parent, "github.com/o/r", []
        git = lambda *args: subprocess.run(["git", "-C", str(tool), *QUIET, "-c", "user.name=t", "-c", "user.email=t@example.com",
                                            *args], check=True, capture_output=True)
        git("init", "-q")
        (tool / ".git/info/exclude").write_text("*\n")
        git("add", "-f", "cleaners/look/cleaner.toml", "cleaners/look/detect.py")
        git("commit", "-qm", "x")
        self.addCleanup(setattr, cleaner, "ROOT", cleaner.ROOT)
        cleaner.ROOT = tool
        commit = cleaner.version()
        self.assertTrue(cleaner.validate.COMMIT.fullmatch(commit), commit)
        self.assertFalse(cleaner.is_evidence("look", host, commit))

        def failing(real, error):
            def call(path, *args, **more):
                if str(path).endswith("fix.py"):
                    asked.append(path)
                    if len(asked) == 1:
                        raise OSError(error, "injected")  # of the type its number names
                return real(path, *args, **more)
            return call
        for error, (name, ask, due) in itertools.product((errno.ENOENT, errno.EACCES, errno.EIO), (
                ("evidence", lambda: cleaner.is_evidence("look", host, commit), False),
                ("card", lambda: cleaner.load_card("look")["ceiling"], "propose"))):
            asked.clear()
            with self.subTest(name, error=error), mock.patch.object(os, "lstat", failing(os.lstat, error)), \
                    mock.patch.object(os, "stat", failing(os.stat, error)):
                self.assertEqual((ask(), bool(asked)), (due, True))
            with self.subTest(name, error=error, at="the call"), \
                    mock.patch.object(os.path, "lexists", side_effect=OSError(error, "injected")), self.assertRaises(OSError):
                ask()
        (cleaner.CLEANERS / "look/fix.py").unlink()
        self.assertFalse(cleaner.has_fixer("look"))
        self.assertFalse(cleaner.has_fixer("nobody"))
        self.assertTrue(cleaner.is_evidence("look", host, commit))

    def test_a_fixer_outside_the_commit_is_no_evidence(self):
        commit, host = "a" * 40, "github.com/o/r"
        self.assertTrue(cleaner.is_evidence("docs-refs", host, commit))
        (cleaner.CLEANERS / "docs-refs").mkdir(parents=True)
        (cleaner.CLEANERS / "docs-refs/fix.py").touch()
        self.assertFalse(cleaner.is_evidence("docs-refs", host, commit))
        # And with all three in the commit.
        with mock.patch.object(cleaner, "git", lambda repo, *args: "\n".join(args[2:]) if args[0] == "ls-files" else 1 / 0):
            self.assertTrue(cleaner.is_evidence("docs-refs", host, commit))


class Shipped(unittest.TestCase):
    def test_every_cleaner_passes_its_cases(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cleaner.main(["cleaner.py", "test"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("docs-refs", out.getvalue())


if __name__ == "__main__":
    unittest.main()
