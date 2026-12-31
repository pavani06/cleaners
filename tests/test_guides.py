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

    def test_both_guides_say_what_makes_a_day_of_the_clock_complete(self):
        """One phrase for each condition of the proof, for what its long form prints, and for a report that was not sent."""
        guides = {
            "README.md": (
                "one line for each slot of those days, or one for a day that has none", "exactly one slot, the scheduled one",
                "another install of the same cleaner in the same repository", "started inside that minute",
                "from the version you give", "against the real GitHub", "had the level `report` and allowed at least one issue",
                "ended as `noop`, `created` or `reused` by itself", "had to settle never completes a day",
                "The number of issues it asked GitHub to open is known", "none for `noop` and `reused`",
                "at least one and no more than the rules allow", "Every record of it is there, once, and none contradicts another",
                "A pair given twice has no complete day", "cannot be read, has something twice or has a run with no slot",
                "`a state of this home could not be read`", "or that its report was not sent"),
            "README.pt-BR.md": (
                "uma linha para cada horário desses dias, ou uma para o dia que não tem nenhum", "exatamente um horário, o marcado",
                "outra instalação do mesmo cleaner no mesmo repositório", "começou dentro desse minuto",
                "com a versão que você informa", "no GitHub de verdade", "tinham o nível `report` e permitiam pelo menos uma issue",
                "terminou sozinha como `noop`, `created` ou `reused`", "precisou resolver nunca completa um dia",
                "O número de issues que ela pediu ao GitHub para abrir é conhecido", "nenhuma em `noop` e `reused`",
                "pelo menos uma e no máximo as que as regras permitem",
                "Todos os registros dela estão lá, uma vez cada, e nenhum contradiz outro",
                "Uma dupla informada duas vezes não tem dia completo", "não pode ser lido, tem algo em dobro ou tem uma rodada sem horário",
                "`a state of this home could not be read`", "ou que o relatório dela não foi enviado")}
        for name, says in guides.items():
            text = (ROOT / name).read_text(encoding="utf-8")
            inspect = text.split(f"\n### {CLOCK[name][1][2]}\n")[1].split("\n### ")[0]
            with self.subTest(name):
                self.assertEqual([phrase for phrase in says if phrase not in inspect], [])

    def test_both_guides_say_what_the_clock_does_not_mend(self):
        """Another folder in the place of a copy, damaged records and a lost one, with what the owner does about each."""
        guides = {
            "README.md": (
                ("### Install", (
                    "It ends with exit code 1, because the seven days are not complete yet.", "another id than the one you kept")),
                ("### Undo", (
                    "`clock add` refuses until you move that folder away", "`clock add` can take that one again, also when it only looks "
                    "up the hash, and the changes made to its files are lost.")),
                ("What to know before you start:", (
                    "**When the clock's own records are damaged.**", "sends no report and changes no record",
                    "only `proof` reads all of these records", "with the `systemctl` line of Undo", "keep the folder",
                    "look on GitHub for a report that may have gone out", "install in a new `<home>`"))),
            "README.pt-BR.md": (
                ("### Instalar", (
                    "Ele termina com código de saída 1, porque os sete dias ainda não estão completos.",
                    "um id diferente do que você guardou")),
                ("### Desfazer", (
                    "o `clock add` recusa até você tirar essa pasta dali", "O `clock add` pode usar essa cópia de novo, mesmo quando só "
                    "procura o hash, e as mudanças feitas nos arquivos dela se perdem.")),
                ("O que saber antes de começar:", (
                    "**Quando os registros do próprio relógio estão danificados.**", "não envia relatório e não muda nenhum registro",
                    "só o `proof` lê todos esses registros", "com a linha do `systemctl` de Desfazer",
                    "guarde a pasta", "procure no GitHub um relatório que possa ter saído", "instale em um `<home>` novo")))}
        for name, says in guides.items():
            section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {CLOCK[name][0]}\n")[1].split("\n## ")[0]
            for start, phrases in says:
                with self.subTest(name, start=start):
                    part = section.split(f"\n{start}")[1].split("\n### ")[0]
                    self.assertEqual([phrase for phrase in phrases if phrase not in part], [])

    def test_both_guides_say_how_goal_1_is_measured(self):
        guides = {
            "README.md": ("What we expect from it", "How to measure this is still open", (
                "by your own estimate", "setup", "triage", "recovery", "upkeep", "minus those four costs", "`value` prints it",
                "also when it is negative", "`unknown`, never zero")),
            "README.pt-BR.md": ("O que esperamos dele", "Como medir isso ainda está em aberto", (
                "pela sua própria estimativa", "instalação", "triagem", "recuperação", "manutenção", "menos esses quatro custos",
                "o `value` o mostra", "também quando é negativo", "`unknown`, nunca zero"))}
        for name, (title, old, says) in guides.items():
            section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {title}\n")[1]
            goal, = re.findall(r"^1\. .*$", section, re.M)
            lacks = lambda text: [phrase for phrase in says if phrase not in text]
            with self.subTest(name):
                self.assertNotIn(old, goal)
                self.assertEqual(lacks(goal), [])
                for phrase in says:  # a guide that leaves one out is caught, by that phrase
                    self.assertEqual(lacks(goal.replace(phrase, "")), [phrase])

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

    def test_both_guides_say_how_propose_is_turned_on_what_suspends_a_pair_and_how_it_returns(self):
        guides = {
            "README.md": ("Let a cleaner propose a fix", (
                "a `ceiling` of `propose` or higher", "Only the clock proposes", "needs its timer turned on", "Protect the default branch", "for this repository only, with Contents read/write and Pull "
                "requests read/write, and nothing more", "Approve the new rules", "before each run at `propose` only",
                "never before a run at `shadow` or `report`", "never proposed again", "`clock settle` never settles a proposal",
                "failed \"<what-you-saw>\"", "a branch holds another commit, delete that branch",
                "you had refused each finding before, or the fixer left it alone",
                "names a file the rules do not let it write suspends", "a computer that stops while a fixer runs",
                "Merge rules that give the cleaner a lower level", "let one run happen under them", "Nothing else lifts it")),
            "README.pt-BR.md": ("Deixar um cleaner propor uma correção", (
                "um `ceiling` igual a `propose` ou mais alto", "Só o relógio propõe", "ligue também o timer dela", "Proteja a branch padrão", "só para este repositório, com leitura e escrita de Contents e de Pull "
                "requests, e nada mais", "Aprove as regras novas", "antes de cada rodada em `propose`, e só aí",
                "nunca antes de uma rodada em `shadow` ou `report`", "nunca mais é proposto", "O `clock settle` nunca resolve uma proposta",
                "failed \"<what-you-saw>\"", "uma branch está em outro commit (`holds another commit`), apague essa branch",
                "cada achado você já tinha recusado antes, ou o corretor deixou como estava",
                "cita um arquivo que as regras não o deixam escrever suspende", "o computador parar enquanto um corretor roda",
                "Faça o merge de regras que dão ao cleaner um nível mais baixo", "deixe uma rodada acontecer com elas",
                "Nada mais libera"))}
        for name, (title, says) in guides.items():
            section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {title}\n")[1].split("\n## ")[0]
            lacks = lambda text: [phrase for phrase in says if phrase not in text]
            with self.subTest(name):
                self.assertEqual(lacks(section), [])
                for phrase in says:  # a guide that leaves one out is caught, by that phrase
                    self.assertEqual(lacks(section.replace(phrase, "")), [phrase])

    def test_both_guides_give_the_reasons_of_a_judgment_and_the_minutes_of_a_proposal(self):
        guides = {
            "README.md": ("Judge and measure", "only with", (
                "a version from before the reasons refuses all that you recorded for that pair, and changes none of it",
                "with its reason in parentheses", '`true <code> "right, good fix"`', "Any other text is refused, and nothing is saved",
                "without a reason, it leaves none", "changes no count in the summary and nothing that a run does",
                "Merging or closing a pull request records no judgment",
                "- `triage`: reading and judging its findings, and reading or investigating a fix that it proposed.",
                "- `recovery`: settling a slot and putting right what went wrong, such as undoing a fix that it proposed.")),
            "README.pt-BR.md": ("Julgar e medir", "só com", (
                "uma versão anterior aos motivos recusa tudo o que você anotou daquela dupla, e não muda nada ali",
                "com o motivo entre parênteses", '`true <code> "right, good fix"`', "Qualquer outro texto é recusado, e nada é salvo",
                "sem motivo, não sobra nenhum", "não muda nenhuma conta do resumo nem nada do que uma rodada faz",
                "Fazer o merge de um pull request ou fechá-lo não registra nenhum julgamento",
                "- `triage`: ler e julgar os achados dela, e ler ou investigar uma correção que ela propôs.",
                "- `recovery`: resolver um horário preso e consertar o que deu errado, como desfazer uma correção que ela propôs."))}
        for name, (title, only, says) in guides.items():
            section = (ROOT / name).read_text(encoding="utf-8").split(f"\n## {title}\n")[1].split("\n## ")[0]
            lacks = lambda text: [phrase for phrase in says if phrase not in text]
            with self.subTest(name):
                self.assertEqual(re.findall(rf"^- `([^`]+)`[^:`]*{only} `(true|false)`: ", section, re.M), [
                    ("wrong detection", "false"), ("right, nothing to do", "true"), ("right, wrong fix", "true"),
                    ("right, good fix", "true")])
                self.assertEqual(lacks(section), [])
                for phrase in says:  # a guide that leaves one out is caught, by that phrase
                    self.assertEqual(lacks(section.replace(phrase, "")), [phrase])


if __name__ == "__main__":
    unittest.main()
