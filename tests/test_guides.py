import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Guides(unittest.TestCase):
    def test_both_guides_give_the_same_commands_and_files(self):
        blocks = [re.findall(r"^ *```\w+\n.*?^ *```$", (ROOT / name).read_text(encoding="utf-8"), re.M | re.S)
                  for name in ("README.md", "README.pt-BR.md")]
        self.assertTrue(blocks[0])
        self.assertEqual(*blocks)


if __name__ == "__main__":
    unittest.main()
