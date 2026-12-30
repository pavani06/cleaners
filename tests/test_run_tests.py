import pathlib
import shutil
import subprocess
import sys
import tempfile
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
        shutil.copy(SCRIPT, self.root / "scripts")

    def run_tests(self, *beginnings, **files):
        for name, text in files.items():
            (self.root / "tests" / f"{name}.py").write_text(text, encoding="utf-8")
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

    def test_only_the_beginnings_given(self):
        self.assertEqual(self.run_tests("test_good", test_good=GOOD, test_bad=BAD),
                         (0, "2 tests: 1 passed, 1 skipped, 0 failed\n"))
        self.assertEqual(self.run_tests("test_none"), (1, "0 tests: 0 passed, 0 skipped, 0 failed\n"))


if __name__ == "__main__":
    unittest.main()
