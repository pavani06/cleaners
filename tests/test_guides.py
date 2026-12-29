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

    def test_both_guides_say_what_a_detector_and_the_engine_owe(self):
        guides = {
            "README.md": ("Make your own cleaner", ("**What the engine owes:**", "**What the detector owes:**"), (
                "reads those sections from GitHub, changing nothing there", "A section that is there is complete",
                "the run is recorded as `failed`", "never gets the token", "the file is not in the list it receives",
                "named `.cleaners-input` is refused", "passes only when the detector refuses",
                "opens no network and asks no clock", "refuses a `schema` it does not know and a missing section it needs",
                "where a test case does show it")),
            "README.pt-BR.md": ("Criar o seu cleaner", ("**O que o motor deve:**", "**O que o detector deve:**"), (
                "lê essas seções no GitHub, sem mudar nada lá", "Uma seção que está lá está completa",
                "a rodada é registrada como `failed`", "nunca recebe o token", "o arquivo não aparece na lista que ele recebe",
                "chamada `.cleaners-input` é recusado", "só passa quando o detector recusa",
                "não abre a rede nem consulta o relógio",
                "recusa um `schema` que não conhece e a falta de uma seção de que precisa", "onde um caso de teste o mostra"))}
        spans = []
        for name, (title, bold, owed) in guides.items():
            section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {title}\n")[1].split("\n## ")[0]
            paragraph, = (text for text in section.split("\n\n") if all(phrase in text for phrase in bold))
            lacks = lambda text: [phrase for phrase in owed if phrase not in text]
            self.assertEqual(lacks(paragraph), [])
            for phrase in owed:  # a guide that leaves one out is caught, by that phrase
                self.assertEqual(lacks(paragraph.replace(phrase, "")), [phrase])
            spans.append(set(re.findall(r"`[^`]+`", paragraph)))
        self.assertEqual(*spans)

    def test_both_guides_name_the_inputs_rules_key(self):
        for name, title in (("README.md", "Make your own cleaner"), ("README.pt-BR.md", "Criar o seu cleaner")):
            with self.subTest(name):
                section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {title}\n")[1].split("\n## ")[0]
                named = [text for text in section.split("\n\n") if "`cleaners.<id>.inputs`" in text]
                self.assertEqual(len(named), 1)
                for phrase in ("`.cleaners.toml`", '`inputs = ["github.pulls"]`', "`blocked`"):
                    self.assertIn(phrase, named[0])


if __name__ == "__main__":
    unittest.main()
