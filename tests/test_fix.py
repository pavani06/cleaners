"""What a fixer may write. Each test is named after its rows in the case tables of the contract's Appendix A, or of the design
record for N1 and on."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import fix  # noqa: E402


class Permission(unittest.TestCase):
    """P."""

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


if __name__ == "__main__":
    unittest.main()
