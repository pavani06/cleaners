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
            "repo text": (first.replace("example/target", "a repo"), "line 1.repo"),
            "extra key": (first.replace('"cost_usd"', '"diff": "x", "cost_usd"'), "line 1.diff: unknown key"),
        }
        for name, (text, fault) in cases.items():
            with self.subTest(name):
                errors = validate.check_ledger(text)
                self.assertTrue(any(fault in error for error in errors), errors)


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
