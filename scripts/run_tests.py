"""Run the tests side by side: each test in a process of its own, a few processes at a time.

It runs what `python3 -m unittest discover -s tests` finds. Run from anywhere:
python3 scripts/run_tests.py             every test
python3 scripts/run_tests.py test_live   the tests whose id begins with test_live; more than one beginning is fine

Prints the output of each test that did not pass, then a count. Exits 0 only when every test ran and passed or was skipped.
"""

import glob
import os
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# A quarter of the cores: test_sweep starts up to 16 processes itself, and some tests give a child a few seconds to answer.
JOBS = max(1, (os.cpu_count() or 1) // 4)


def ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from ids(test)
        else:  # not test.id(): a class of test_routine has an id of its own. A module that cannot be imported gives its name.
            yield re.sub(r"^unittest\.loader\.\w+\.", "", unittest.TestCase.id(test))


def run(test):
    """What one test ended as (passed, skipped or failed), and what it printed."""
    module, _, rest = test.partition(".")  # the "*" makes -k compare the whole end of a name, not a part of it
    done = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", f"{module}.py",
                           *(["-k", f"*{glob.escape(test)}"] if rest else [])], cwd=ROOT, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    ending = re.search(r"^Ran 1 test in .*\n\n(OK.*)\n\Z", done.stdout, re.M)
    if done.returncode or not ending:
        return "failed", done.stdout
    return "skipped" if "skipped" in ending[1] else "passed", done.stdout


def main(beginnings):
    sys.path.insert(0, str(ROOT))  # as `python3 -m unittest` has it when it is run from the root
    tests = sorted(test for test in ids(unittest.defaultTestLoader.discover(str(ROOT / "tests")))
                   if test.startswith(tuple(beginnings) or ""))
    counts = {"passed": 0, "skipped": 0, "failed": 0}
    with ThreadPoolExecutor(JOBS) as pool:
        running = {pool.submit(run, test): test for test in tests}
        for one in as_completed(running):
            ending, out = one.result()
            counts[ending] += 1
            if ending == "failed":
                print(f"FAILED {running[one]}\n{out}", flush=True)
    print(f"{len(tests)} tests:", ", ".join(f"{count} {ending}" for ending, count in counts.items()))
    return 0 if tests and not counts["failed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
