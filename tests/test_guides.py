import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
# The clock guide: its section in each guide with its headings, and the commands that belong under each of them, in order.
CLOCK = {"README.md": ("Run on a schedule", ["Install", "Pause", "Inspect", "Undo"]),
         "README.pt-BR.md": ("Rodar por agendamento", ["Instalar", "Pausar", "Conferir", "Desfazer"])}
STEPS = [["clock engine", "clock token", "clock add", "systemctl --user enable --now"], ["pause", "resume"],
         ["status", "proof --daily", "proof"], ["pause", "systemctl --user disable --now", "clock remove"]]


def clock_guide(name, text):
    """[(heading, its sh blocks as lists of lines, the other engine commands it names)] of the clock guide in this text."""
    section = text.split(f"\n## {CLOCK[name][0]}\n")[1].split("\n## ")[0]
    _, *parts = re.split(r"^### (.+)\n", section, flags=re.M)
    return [(heading, [[line.strip() for line in block.strip().splitlines()]
                       for block in re.findall(r"^ *```sh\n(.*?)^ *```$", part, re.M | re.S)],
             re.findall(r"`(python3 [^`\n]+)`", part)) for heading, part in zip(parts[::2], parts[1::2])]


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

    def holds_the_clock_guide(self, name, text):
        guide = clock_guide(name, text)
        self.assertEqual([heading for heading, _, _ in guide], CLOCK[name][1])
        for (_, blocks, _), steps in zip(guide, STEPS):
            self.assertEqual([len(block) for block in blocks], [1] * len(steps))  # so the owner's are in blocks of their own
            for (line,), step in zip(blocks, steps):
                self.assertRegex(line, rf"^(python3 (<home>/engine/<revision>/)?routine\.py )?{step} [^-]")

    def test_both_guides_hold_the_clock_guide(self):
        commands = []
        for name, (_, headings) in CLOCK.items():
            text = (ROOT / name).read_text(encoding="utf-8")
            self.holds_the_clock_guide(name, text)
            commands.append([part[1:] for part in clock_guide(name, text)])
            install, inspect = f"### {headings[0]}\n", f"### {headings[2]}\n"
            engine, token, add, owner, resume = (
                re.search(rf"^ *```sh\n[^\n]*{step} [^\n]*\n *```\n", text[text.index(install):], re.M)[0]
                for step in (*STEPS[0], "resume"))
            for wrong, near in {
                    "a step under another heading": text.replace(resume, "").replace(inspect, inspect + resume),
                    "a heading missing": text.replace(inspect, ""),
                    "two headings swapped": text.replace(install, "@").replace(inspect, install).replace("@", inspect),
                    "two steps swapped": text.replace(engine, "@").replace(token, engine).replace("@", token),
                    "a step missing": text.replace(engine, ""),
                    "the owner's line in the block of a step": text.replace(owner, "").replace(
                        add, "\n".join([*add.splitlines()[:2], *owner.splitlines()[1:]]) + "\n")}.items():
                with self.subTest(name, wrong=wrong):
                    self.assertNotEqual(near, text)
                    with self.assertRaises(AssertionError):
                        self.holds_the_clock_guide(name, near)
        self.assertEqual(*commands)

    def test_the_lab_page_lists_the_clock_s_tool_and_what_is_proved_about_inputs(self):
        def lacks(text):
            runner, = re.findall(r"^- runner tests · .*$", text, re.M)
            return [phrase for phrase in facts if phrase not in runner] + [command] * (command not in text)
        command = "`python3 -m unittest discover -s tests -p test_live.py -v`"
        facts = ("a cleaner whose card names inputs reads them from files that the engine collected",
                 "a missing one ends the run `failed`", "no request of the collector is a write or the report's send")
        text = (ROOT / "docs/lab.md").read_text(encoding="utf-8")
        self.assertEqual(lacks(text), [])
        for phrase in (*facts, command):  # a page that leaves one out is caught, by that phrase
            self.assertEqual(lacks(text.replace(phrase, "")), [phrase])


if __name__ == "__main__":
    unittest.main()
