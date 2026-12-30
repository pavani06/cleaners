import fcntl
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "run_tests.py"
GOOD = """import os, unittest
class A(unittest.TestCase):
    def test_a(self): pass
    @unittest.skip("not here")
    def test_b(self): pass
"""
BAD = """import os, unittest
class B(unittest.TestCase):
    def test_a(self): pass
    def test_a_more(self): self.fail("told")
    def test_gone(self): os._exit(0)
"""


class RunTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        for name in ("scripts", "tests"):
            (self.root / name).mkdir()
        # A lock of its own: the run that this test is part of has the turn.
        text = SCRIPT.read_text(encoding="utf-8")
        for name in ("LOCK", "MEMORY"):
            text, found = re.subn(rf"(?m)^{name} = .*", f"{name} = {str(self.root / name.lower())!r}", text)
            self.assertEqual(found, 1)
        (self.root / "memory").mkdir()
        (self.root / "scripts" / "run_tests.py").write_text(text, encoding="utf-8")

    def run_tests(self, *beginnings, **files):
        for name, text in files.items():
            file = self.root / "tests" / f"{name.replace('__', '/')}.py"
            file.parent.mkdir(exist_ok=True)
            file.write_text(text, encoding="utf-8")
        done = subprocess.run([sys.executable, "-B", str(self.root / "scripts" / "run_tests.py"), *beginnings],
                              cwd=self.root / "tests", capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_all_of_them_pass(self):
        self.assertEqual(self.run_tests(test_good=GOOD), (0, "2 tests: 1 passed, 1 skipped, 0 failed\n"))

    def test_each_way_not_to_pass_is_a_failure(self):
        """It fails, its process ends with 0 before the end, or its module cannot be imported."""
        code, out = self.run_tests(test_good=GOOD, test_bad=BAD, test_broken="import nothing_by_this_name")
        self.assertEqual((code, out.splitlines()[-1]), (1, "6 tests: 2 passed, 1 skipped, 3 failed"))
        self.assertEqual(sorted(line for line in out.splitlines() if line.startswith("FAILED test")),
                         ["FAILED test_bad.B.test_a_more", "FAILED test_bad.B.test_gone", "FAILED test_broken"])
        self.assertIn("AssertionError: told", out)
        self.assertIn("nothing_by_this_name", out)

    def test_a_name_with_the_signs_of_a_pattern_runs_itself(self):
        odd = GOOD + "def fail(self): self.fail('told')\nfor sign in ('[a]', '*', '?'): setattr(A, 'test_' + sign, fail)\n"
        code, out = self.run_tests(test_odd=odd)
        self.assertEqual((code, out.splitlines()[-1]), (1, "5 tests: 1 passed, 1 skipped, 3 failed"))

    def test_a_test_is_found_wherever_the_serial_command_finds_it(self):
        """A class that its own module leaves out and another one imports, and a module in a package."""
        cases = BAD + "def load_tests(loader, tests, pattern): return unittest.TestSuite([B('test_a')])\n"
        code, out = self.run_tests(test_cases=cases, test_other="from test_cases import B")
        self.assertEqual((code, out.splitlines()[-1]), (1, "4 tests: 2 passed, 0 skipped, 2 failed"))
        for name in ("test_cases", "test_other"):
            (self.root / "tests" / f"{name}.py").unlink()
        (self.root / "tests" / "pkg").mkdir()
        (self.root / "tests" / "pkg" / "__init__.py").touch()
        self.assertEqual(self.run_tests(pkg__test_more=GOOD), (0, "2 tests: 1 passed, 1 skipped, 0 failed\n"))

    def test_an_import_that_only_the_folder_of_the_script_allows_fails(self):
        (self.root / "scripts" / "beside.py").touch()
        code, out = self.run_tests(test_good=GOOD, test_beside="import beside")
        self.assertEqual((code, out.splitlines()[-1]), (1, "3 tests: 1 passed, 1 skipped, 1 failed"))

    def test_what_a_test_prints_does_not_decide(self):
        """One prints and passes. One runs another test, which prints that it passed, and ends the process."""
        inner = "import os, unittest\nclass C(unittest.TestCase):\n    def test_c(self): print('hello')\n    def test_d(self):\n" \
                "        unittest.TextTestRunner().run(C('test_c'))\n        os._exit(0)\n"
        code, out = self.run_tests(test_inner=inner)
        self.assertEqual((code, out.splitlines()[-1]), (1, "2 tests: 1 passed, 0 skipped, 1 failed"))
        self.assertIn("FAILED test_inner.C.test_d", out)

    def test_a_forked_child_does_not_speak_for_its_test(self):
        """The child returns from the test, as if it had passed. Then its parent fails, or ends the process."""
        forks = "import os, unittest\nclass D(unittest.TestCase):\n" + "".join(
            f"    def test_{name}(self):\n        if pid := os.fork():\n            os.waitpid(pid, 0)\n            {end}\n"
            for name, end in (("fails", "self.fail('told')"), ("gone", "os._exit(0)"), ("passes", "pass")))
        code, out = self.run_tests(test_forks=forks)
        self.assertEqual((code, out.splitlines()[-1]), (1, "3 tests: 1 passed, 0 skipped, 2 failed"))

    def test_a_class_that_skips_itself_is_skipped(self):
        skips = "import unittest\nclass S(unittest.TestCase):\n    def test_s(self): pass\n    @classmethod\n" \
                "    def setUpClass(cls): raise unittest.SkipTest('not here')\n"
        self.assertEqual(self.run_tests(test_skips=skips), (0, "1 tests: 0 passed, 1 skipped, 0 failed\n"))

    def start(self):
        # A background job of a plain shell ignores SIGINT, and so would the process.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        process = subprocess.Popen([sys.executable, "-B", str(self.root / "scripts" / "run_tests.py")],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def test_a_run_of_every_test_waits_for_its_turn_and_a_part_does_not(self):
        self.run_tests(test_good=GOOD)
        with (self.root / "lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            process = self.start()
            self.assertIn("waiting for its turn", process.stdout.readline())
            self.assertEqual(self.run_tests("test_good"), (0, "2 tests: 1 passed, 1 skipped, 0 failed\n"))
            self.assertIsNone(process.poll())
        self.assertEqual((process.communicate(timeout=30)[0], process.returncode),
                         ("2 tests: 1 passed, 1 skipped, 0 failed\n", 0))

    def test_a_run_that_is_killed_frees_the_turn_though_its_test_goes_on(self):
        here, go = self.root / "here", self.root / "go"
        self.addCleanup(go.touch)
        (self.root / "tests" / "test_long.py").write_text(f"""import pathlib, time, unittest
class L(unittest.TestCase):
    def test_l(self):
        pathlib.Path({str(here)!r}).touch()
        limit = time.monotonic() + 60
        while not pathlib.Path({str(go)!r}).exists() and time.monotonic() < limit: time.sleep(0.01)
""", encoding="utf-8")
        first, limit = self.start(), time.monotonic() + 30
        while not here.exists():
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.01)
        second = self.start()
        self.assertIn("waiting for its turn", second.stdout.readline())
        here.unlink()
        first.kill()
        limit = time.monotonic() + 30
        while not here.exists():  # the test of the first run still waits for `go`, so this is the second one's
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.01)
        go.touch()
        self.assertEqual((second.communicate(timeout=30)[0], second.returncode), ("1 tests: 1 passed, 0 skipped, 0 failed\n", 0))

    def test_a_run_that_cannot_take_a_turn_says_so_and_goes_on(self):
        (self.root / "lock").symlink_to("elsewhere")  # as a /tmp that is read-only, or a file of somebody else
        code, out = self.run_tests(test_good=GOOD)
        self.assertEqual((code, out.splitlines()[-1]), (0, "2 tests: 1 passed, 1 skipped, 0 failed"))
        self.assertIn("without a turn", out.splitlines()[0])
        self.assertFalse((self.root / "elsewhere").exists())

    def test_the_files_of_the_tests_are_in_memory_and_gone_at_the_end(self):
        where = "import tempfile, unittest\nclass M(unittest.TestCase):\n    def test_m(self): self.fail(tempfile.mkdtemp())\n"
        memory = self.root / "memory"
        self.assertIn(f"AssertionError: {memory}/", self.run_tests(test_where=where)[1])
        self.assertEqual(list(memory.iterdir()), [])
        script = self.root / "scripts" / "run_tests.py"
        text = script.read_text(encoding="utf-8")
        for change in "no programs there", "none at all":
            if change == "none at all":
                script.write_text(text, encoding="utf-8")
                memory.rmdir()
            else:
                self.assertIn("os.statvfs(MEMORY).f_flag", text)
                script.write_text(text.replace("os.statvfs(MEMORY).f_flag", "os.ST_NOEXEC"), encoding="utf-8")
            with self.subTest(change):
                self.on_disk(where)

    def on_disk(self, where):
        code, out = self.run_tests(test_where=where)
        self.assertEqual((code, out.splitlines()[-1]), (1, "1 tests: 0 passed, 0 skipped, 1 failed"))
        self.assertIn(f"AssertionError: {tempfile.gettempdir()}/", out)
        self.assertNotIn(f"AssertionError: {self.root}/", out)

    def test_a_run_that_is_told_to_stop_starts_no_more_tests_and_leaves_nothing(self):
        for told in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(told):
                here = self.root / f"here{told}"
                here.mkdir()
                (self.root / "tests" / "test_many.py").write_text(f"""import pathlib, time, unittest
class N(unittest.TestCase): pass
def one(self):
    pathlib.Path({str(here)!r}, self.id()).touch()
    time.sleep(0.5)
for n in range(200): setattr(N, f"test_{{n}}", one)
""", encoding="utf-8")
                process, limit = self.start(), time.monotonic() + 30
                while not list(here.iterdir()):
                    self.assertLess(time.monotonic(), limit)
                    time.sleep(0.01)
                process.send_signal(told)
                process.communicate(timeout=30)
                self.assertNotEqual(process.returncode, 0)
                self.assertLess(len(list(here.iterdir())), 100)
                self.assertEqual(list((self.root / "memory").iterdir()), [])

    def test_a_run_that_is_told_to_stop_while_it_looks_for_the_tests_stops(self):
        for told in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(told):
                here = self.root / f"looks{told}"
                (self.root / "tests" / "test_slow.py").write_text(
                    f"import pathlib, time\npathlib.Path({str(here)!r}).touch()\ntime.sleep(5)\n" + GOOD, encoding="utf-8")
                process, limit = self.start(), time.monotonic() + 30
                while not here.exists():
                    self.assertLess(time.monotonic(), limit)
                    time.sleep(0.01)
                process.send_signal(told)
                self.assertEqual(process.communicate(timeout=30)[0], "")
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(list((self.root / "memory").iterdir()), [])

    def test_only_the_beginnings_given(self):
        self.assertEqual(self.run_tests("test_good", test_good=GOOD, test_bad=BAD),
                         (0, "2 tests: 1 passed, 1 skipped, 0 failed\n"))
        self.assertEqual(self.run_tests("test_none"), (1, "0 tests: 0 passed, 0 skipped, 0 failed\n"))


if __name__ == "__main__":
    unittest.main()
