import pathlib
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "schema"))
import validate  # noqa: E402

EXAMPLE = (ROOT / "schema" / "example.cleaners.toml").read_text(encoding="utf-8")
LEDGER = (ROOT / "schema" / "example.ledger.jsonl").read_text(encoding="utf-8")


def rules(text):
    return validate.check_rules(tomllib.loads(text))


class Rules(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(rules(EXAMPLE), [])

    def test_issue_metadata_needs_report_and_explicit_budgets(self):
        base = '[privacy]\nproviders=["claude"]\n[cleaners.a]\nenabled=true\nlevel="report"\n'
        note = 'issue_note = "Maintenance"\n'
        label = 'issue_label = "maintenance"\n'
        self.assertEqual(rules(base + note + 'outputs={issue=1}'), [])
        self.assertEqual(rules(base + label + 'outputs={issue=1,label=1}'), [])
        for settings, reason in [(note, "outputs.issue"), (label + 'outputs={issue=0,label=1}', "outputs.issue"),
                                 (label + 'outputs={issue=1}', "outputs.label"),
                                 (label + 'outputs={issue=1,label=0}', "outputs.label"),
                                 (label + 'outputs={issue=1,label=true}', ".outputs: must be")]:
            with self.subTest(settings):
                self.assertIn(reason, str(rules(base + settings)))
        for level in ("shadow", "propose", "merge-delayed", "merge-silent"):
            with self.subTest(level):
                self.assertIn("only in report", str(rules(base.replace("report", level) + note)))
        for key, values in [("issue_note", ['" "', 'false', '"a\\u0000b"']),
                            ("issue_label", ['""', '["one"]', '"a/b"', '"a,b"', '".."'])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertIn(key + ": must be", str(rules(base + f"{key}={value}\noutputs={{issue=1,label=1}}")))

    def test_faults(self):
        cases = {
            "unknown level": (EXAMPLE.replace('"report"', '"boss"'), "cleaners.docs-refs.level"),
            "unknown key": (EXAMPLE.replace("schedule =", "schedulle ="), "cleaners.docs-refs.schedulle: unknown key"),
            "no privacy": ("[cleaners.a]\nenabled = true\nlevel = 'shadow'\n", "rules.privacy: missing"),
            "no providers": ("[privacy]\nnever_read = []\n", "privacy.providers: missing"),
            "unknown provider": ("[privacy]\nproviders = ['other']\n", "privacy.providers"),
            "no level": ("[privacy]\nproviders = ['claude']\n[cleaners.a]\nenabled = true\n", "cleaners.a.level: missing"),
            "bad id": ("[privacy]\nproviders = ['claude']\n[cleaners.Docs_Refs]\nenabled = true\nlevel = 'shadow'\n",
                       "cleaners.Docs_Refs: the id"),
            "shadow writes": (EXAMPLE.replace('"report"', '"shadow"'), "a shadow cleaner writes nothing"),
            "report opens a pr": (EXAMPLE.replace("issue = 1", "pr = 1"), "a report cleaner opens no pr"),
            "negative count": (EXAMPLE.replace("issue = 1", "issue = -1"), "cleaners.docs-refs.outputs"),
            "a never_read pattern the runner refuses": (EXAMPLE.replace(".env*", "[.]env"), "never_read: does not take '[.]env'"),
            "paths not a list": (EXAMPLE.replace('allow = ["docs/**"]', 'allow = "docs/**"'), "paths.allow"),
        }
        for name, (text, fault) in cases.items():
            with self.subTest(name):
                self.assertTrue(any(fault in error for error in rules(text)), rules(text))


class Ledger(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(validate.check_ledger(LEDGER), [])

    def test_faults(self):
        first = LEDGER.splitlines()[0]
        cases = {
            "not json": ("nope", "line 1: not JSON"),
            "unknown outcome": (first.replace('"noop"', '"fine"'), "line 1.outcome"),
            "no offset": (first.replace("-03:00", ""), "line 1.ts"),
            "missing cost": (first.replace(', "cost_usd": 0', ""), "line 1.cost_usd: missing"),
            "repo text": (first.replace("github.com/example/target", "a repo"), "line 1.repo"),
            "version text": (first.replace("0" * 40, "docs/x.md"), "line 1.version"),
            "short version": (first.replace("0" * 40, "0" * 7), "line 1.version"),
            "endless cost": (first.replace('"cost_usd": 0', '"cost_usd": Infinity'), "line 1.cost_usd"),
            "cost not a number": (first.replace('"cost_usd": 0', '"cost_usd": NaN'), "line 1.cost_usd"),
            "repo without its host": (first.replace("github.com/", ""), "line 1.repo"),
            "no evidence key": (first.replace(', "evidence": true', ""), "line 1.evidence: missing"),
            "evidence of changed code": (first.replace("0" * 40, "0" * 40 + "-dirty"), "line 1.evidence"),
            "evidence of a local repo": (first.replace("github.com/example/target", "local/target"), "line 1.evidence"),
            "report merges": (first.replace('"noop"', '"merged", "pr": 1'), "line 1.outcome: a report cleaner"),
            "propose merges": (first.replace('"noop"', '"merged", "pr": 1').replace('"report"', '"propose"'), "line 1.outcome"),
            "shadow proposes": (first.replace('"noop"', '"proposed", "pr": 1').replace('"report"', '"shadow"'), "line 1.outcome"),
            "proposed without its pr": (first.replace('"noop"', '"proposed"').replace('"report"', '"propose"'), "line 1.pr"),
            "nothing done with a pr": (first.replace('"noop"', '"noop", "pr": 1').replace('"report"', '"propose"'), "line 1.pr"),
            "extra key": (first.replace('"cost_usd"', '"diff": "x", "cost_usd"'), "line 1.diff: unknown key"),
        }
        for name, (text, fault) in cases.items():
            with self.subTest(name):
                errors = validate.check_ledger(text)
                self.assertTrue(any(fault in error for error in errors), errors)


    def test_what_each_level_may_do_is_valid(self):
        first = LEDGER.splitlines()[0]
        for level, outcome in (("shadow", "reported"), ("shadow", "failed"), ("report", "blocked"), ("propose", '"proposed", "pr": 1'),
                               ("merge-delayed", '"merged", "pr": 1'), ("merge-silent", '"proposed", "pr": 1'),
                               ("merge-silent", '"blocked", "pr": 1')):
            outcome = outcome if '"' in outcome else f'"{outcome}"'
            with self.subTest(level=level, outcome=outcome):
                line = first.replace('"report"', f'"{level}"').replace('"noop"', outcome)
                self.assertEqual(validate.check_ledger(line), [])


class CommandLine(unittest.TestCase):
    def run_on(self, kind, text):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            return subprocess.run([sys.executable, str(ROOT / "schema" / "validate.py"), kind, handle.name],
                                  capture_output=True, text=True)

    def test_accepts_the_example_in_silence(self):
        done = self.run_on("rules", EXAMPLE)
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_refuses_an_invalid_file(self):
        done = self.run_on("rules", EXAMPLE.replace('"report"', '"boss"'))
        self.assertEqual(done.returncode, 1)
        self.assertIn("cleaners.docs-refs.level", done.stdout)

    def test_refuses_broken_toml(self):
        self.assertEqual(self.run_on("rules", "[privacy").returncode, 1)


if __name__ == "__main__":
    unittest.main()
