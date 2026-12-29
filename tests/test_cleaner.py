import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cleaner  # noqa: E402

RULES = '[privacy]\nproviders = ["claude"]\nnever_read = {never}\n[cleaners.{name}]\nenabled = true\nlevel = "{level}"\n'
CARD = 'problem = "x"\n[cases.a]\nexpected = ["README.md"]\nfiles = {"README.md" = "x"}\n' \
       '[cases.b]\nexpected = []\nfiles = {"b.txt" = "x"}\n'

# A detector that names each file it was given whose text is a secret.
LEAK = "import pathlib\nfor p in pathlib.Path('.').rglob('*'):\n    if p.is_file() and 'secret' in p.read_text(): print(p)"


# Put before a detector under test: it passes CARD's cases, whose folders have no rules file, and leaves the target to it.
PASSES = "import os, sys\nif not os.path.exists('.cleaners.toml'):\n" \
         "    print('README.md' * os.path.exists('README.md'), end='')\n    sys.exit()\n"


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
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True).stdout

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
                self.make(f"bad-{number}", "", CARD.replace(good, bad))
                code, out = self.call("test", f"bad-{number}")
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
        git = ["git", "-C", str(tool), "-c", "user.name=t", "-c", "user.email=t@example.com"]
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


class Inputs(Base):
    """Each test is named after its rows in the case table of issue #42."""

    # Planted cases

    def planted(self, detector, card):
        """What `test` says of a cleaner with this card."""
        folder = cleaner.CLEANERS / "look"
        if folder.exists():
            shutil.rmtree(folder)
        self.make("look", detector, card)
        return self.call("test", "look")

    REFUSES = 'problem = "x"\n[cases.refused]\nrefuses = true\nfiles = {"no.txt" = "x"}\n' + CARD.split("\n", 1)[1]

    def test_a4_an_unknown_input_is_refused_with_the_known_names(self):
        for bad in ('["github.checks"]', '"github.pulls"', "[1]", '[["github.pulls"]]', '["github.pull"]', '["pulls"]',
                    '["GitHub.pulls"]', '["github.pulls", "github.checks"]'):
            with self.subTest(bad):
                code, out = self.planted(PASSES, f"inputs = {bad}\n{CARD}")
                self.assertEqual(code, 1)
                for name in ("github.pulls", "github.issues", "github.milestones", "github.branches"):
                    self.assertIn(name, out)

    def test_b1_b2_b4_a_refusal_case_passes_only_with_a_refusal(self):
        for ending, verdict in (
                ("sys.exit('no data')", "ok"),
                ("print('a line')", "FAILED"), ("print('a line'); sys.exit('no data')", "FAILED"), ("", "FAILED"),
                ("raise ValueError('no data')", "FAILED"), ("sys.exit(1)", "FAILED"), ("sys.exit('two\\nlines')", "FAILED"),
                ("import time; time.sleep(60)", "FAILED")):
            detector = f"import os, sys\nif os.path.exists('no.txt'):\n    {ending or 'pass'}\n" \
                       "elif os.path.exists('README.md'): print('README.md')\n"
            limit = 1 if "sleep" in ending else cleaner.TIMEOUT
            with self.subTest(ending), mock.patch.object(cleaner, "TIMEOUT", limit):
                code, out = self.planted(detector, self.REFUSES)
                self.assertIn(f"look / refused: {verdict}", out)
                self.assertIn("look / a: ok", out)
                self.assertIn("look / b: ok", out)
                self.assertEqual(code, 0 if verdict == "ok" else 1)

    def test_b6_a_refusal_where_lines_are_due_fails_that_case_alone(self):
        code, out = self.planted("import os, sys\nif os.path.exists('README.md'): sys.exit('no idea')", CARD)
        self.assertEqual(code, 1)
        self.assertIn("look / a: FAILED", out)
        self.assertIn("no idea", out)
        self.assertIn("look / b: ok", out)

    def test_b7_a_refusal_in_one_cleaner_does_not_stop_the_next(self):
        self.make("first", "raise SystemExit('no idea')")
        self.make("second", PASSES)
        code, out = self.call("test")
        self.assertEqual(code, 1)
        self.assertIn("first / a: FAILED", out)
        self.assertIn("second / a: ok", out)
        self.assertIn("second / b: ok", out)

    def test_b8_a_case_has_expected_lines_or_a_refusal(self):
        good = 'expected = ["README.md"]\n'
        self.assertIn(good, CARD)
        for bad in ("refuses = false\n", 'refuses = "yes"\n', "refuses = 1\n", good + "refuses = true\n",
                    good + "refuses = false\n", ""):
            with self.subTest(bad):
                code, out = self.planted(PASSES, CARD.replace(good, bad))
                self.assertEqual(code, 1)
                self.assertIn("case a needs", out)

    def test_b9_a_refusal_case_is_not_the_case_without_a_problem(self):
        code, out = self.planted(PASSES, self.REFUSES.split("[cases.b]")[0])
        self.assertEqual(code, 1)
        self.assertIn("a case without one", out)

    def test_b10_a_cleaner_that_fails_its_refusal_case_does_not_run(self):
        started = self.folder / "started"
        self.make("look", PASSES + f"open({str(started)!r}, 'w')", self.REFUSES)
        self.rules()
        code, out = self.call("run", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("fails its own cases (refused)", out)
        self.assertEqual(self.ledger()[0]["outcome"], "failed")
        self.assertFalse(started.exists())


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


class Shipped(unittest.TestCase):
    def test_every_cleaner_passes_its_cases(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cleaner.main(["cleaner.py", "test"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("docs-refs", out.getvalue())


if __name__ == "__main__":
    unittest.main()
