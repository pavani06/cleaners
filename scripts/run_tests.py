"""Run the tests side by side: each test in a process of its own, a few processes at a time.

It runs what `python3 -m unittest discover -s tests` finds. Run from anywhere:
python3 scripts/run_tests.py             every test
python3 scripts/run_tests.py test_live   the tests whose id begins with test_live; more than one beginning is fine

It is for tests as this project writes them: methods of a TestCase class that the loader finds by itself, in the same order each
time. A failure may not show in a load_tests that gives tests in no fixed order, a FunctionTestCase, a TestSuite with a run() of
its own, or a module that forks while it is imported. Nor, as with the serial command, when a module ends the process there.

One run of every test goes on at a time for one user of a computer, from whatever folder, and the next one waits for its turn,
because one alone keeps the whole computer busy. A run of a part does not wait.

The temporary files of the tests go to memory where the computer has a folder for that, because they are many and forced to the
disk one by one. They are gone at the end, but for those of a run that was killed outright or whose terminal was closed.

Prints the output of each test that did not pass, then a count. Exits 0 only when every test ran and passed or was skipped.
"""

import fcntl
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# A quarter of the cores: test_sweep starts up to 16 processes itself, and some tests give a child a few seconds to answer.
JOBS = max(1, (os.cpu_count() or 1) // 4)
LOCK = f"/tmp/cleaners-tests-{os.getuid()}.lock"  # not in TMPDIR, which each session can have for itself
MEMORY = "/dev/shm"
ONE = "--one"  # how the script starts itself for one test


def find():
    """[(id, test), ...] of what the serial command finds, in its order, with its folder and its import path."""
    os.chdir(ROOT)
    sys.path[0] = str(ROOT)  # not scripts/, where a test could import what the serial command does not see

    def leaves(suite):
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from leaves(test)
            else:  # not test.id(): a class of test_routine has an id of its own. A module that cannot be imported gives its name.
                yield re.sub(r"^unittest\.loader\.\w+\.", "", unittest.TestCase.id(test)), test
    return list(leaves(unittest.defaultTestLoader.discover("tests")))


def one(number, name, ending):
    """In a process of its own: run the test with that place and that id, and write how it ended when it is over."""
    found, test = find()[int(number)]
    assert found == name, f"{found} is in the place of {name}"
    me = os.getpid()
    result = unittest.TextTestRunner(warnings="default").run(unittest.TestSuite([test]))
    # A child that the test forked, and that came back from it, gets here too.
    if os.getpid() == me and result.wasSuccessful() and (result.testsRun or result.skipped):
        Path(ending).write_text("skipped" if result.skipped else "passed", encoding="utf-8")


def run(number, name):
    """What one test ended as (passed, skipped or failed), and what it printed. Only its process says that it did not fail."""
    with tempfile.TemporaryDirectory() as folder:
        ending, out = Path(folder, "ending"), Path(folder, "out")
        with out.open("wb") as file:
            code = subprocess.run([sys.executable, __file__, ONE, str(number), name, str(ending)],
                                  stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT).returncode
        told = ending.read_text(encoding="utf-8") if code == 0 and ending.exists() else "failed"
        return told, out.read_text(encoding="utf-8", errors="replace")


def turn():
    """Wait until no other run of every test goes on. The turn ends with this process, however it ends, and no test inherits it."""
    try:
        lock = os.open(LOCK, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        return print(f"without a turn, so another run of every test may go on too: {error}", flush=True)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("waiting for its turn: another run of every test is going on", flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)


def main(beginnings):
    if not beginnings:
        turn()
    interrupt = signal.getsignal(signal.SIGINT)
    if interrupt is signal.default_int_handler:  # unittest takes a KeyboardInterrupt for a module that cannot be imported
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    tests = [(number, name) for number, (name, _) in enumerate(find()) if name.startswith(tuple(beginnings) or "")]
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # it ends as with Ctrl-C, so that nothing stays in memory
    # Some tests run a program from their folder.
    memory = os.access(MEMORY, os.W_OK) and not os.statvfs(MEMORY).f_flag & os.ST_NOEXEC
    with tempfile.TemporaryDirectory(prefix="cleaners-tests-", dir=MEMORY if memory else None) as folder:
        os.environ["TMPDIR"] = tempfile.tempdir = folder
        return run_all(tests)


def run_all(tests):
    counts = {"passed": 0, "skipped": 0, "failed": 0}
    with ThreadPoolExecutor(JOBS) as pool:
        running = {pool.submit(run, *test): test[1] for test in tests}
        try:
            for done in as_completed(running):
                ending, out = done.result()
                counts[ending] += 1
                if ending == "failed":
                    print(f"FAILED {running[done]}\n{out}", flush=True)
        except KeyboardInterrupt:
            pool.shutdown(cancel_futures=True)
            raise
    print(f"{len(tests)} tests:", ", ".join(f"{count} {ending}" for ending, count in counts.items()))
    return 0 if tests and not counts["failed"] else 1


if __name__ == "__main__":
    sys.exit(one(*sys.argv[2:]) if sys.argv[1:2] == [ONE] else main(sys.argv[1:]))
