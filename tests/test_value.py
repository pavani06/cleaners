"""What the owner records of one pair of the clock: judge and minutes, given as typed.

A lab tool on synthetic data, on the home of test_live: here the clock's own commands made it, and each run is `clock run`. A
row compares all that a command left, through Host.left and byte by byte, with the look before it and what the row changes.
"""
import fcntl
import hashlib
import json
import os
import pathlib
import shutil
import signal
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_live as live  # noqa: E402  needs Python 3.12, and skips this file before it
import test_pilot as pilot  # noqa: E402
import test_sweep as sweeping  # noqa: E402
import cleaner  # noqa: E402
import routine  # noqa: E402

KILL, SLUG = sweeping.KILL, live.SLUG
PAIR, FILE = (SLUG, "docs-refs"), "value/docs-refs,team,one.json"
FIVE = {"setup": 8, "triage": 5, "recovery": 0, "upkeep": 2, "saved": 30}


def code(text):
    """The code of a finding. text is its line, with a line end in place of its line number."""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


GONE = code("README.md\nlink to 'gone.md' names no tracked file")  # of pilot.FINDING


def words(kinds):
    return [f"{kind}={number}" for kind, number in kinds.items()]


def stamp(day=2, clock="21:00"):
    return f"2026-12-{day:02}T{clock}:30+00:00"


def entries(judgments=(), minutes=()):
    return {"judgments": dict(judgments), "minutes": dict(minutes)}


class Home(live.Host):
    """A home that `clock engine` and `clock add` made, with one pair in team/one from day 1 on. target is how it was typed."""

    def __init__(self, broken=True, name="docs-refs", target=SLUG):
        super().__init__(broken, name=name)
        self.source, self.version = self.second()
        self.words[self.version] = "<version>"
        shutil.rmtree(self.home)
        self.use(self.source)
        self.good(self.command("engine", self.home, self.source, self.version))
        self.moves(self.version)
        self.token(pilot.TOKEN)
        self.id = self.installs("<id>", target, self.reached(target, self.remote))

    def moves(self, revision):
        """From here on the host is about this revision, whose program gives the commands."""
        self.version, self.tool, self.state = revision, self.home / "engine" / revision, self.home / "state" / revision
        self.copy = self.home / "pairs" / self.name / SLUG / revision
        self.use(self.tool)

    def says(self, act):
        """(exit code, output, errors), for what is no row."""
        end = sweeping.apart(lambda: self.apart(act), self.out)
        assert end[0] == "returned", end
        return end[1], *(self.plain((self.book / name).read_text(encoding="utf-8").splitlines()) for name in ("stdout", "stderr"))

    def good(self, act):
        """The output of a command that must exit 0."""
        end, out, err = self.says(act)
        assert (end, err) == (0, []), (end, out, err)
        return out

    def reached(self, target, repo):
        """repo, which GitHub has under this name from here on."""
        link = self.book / f"github.com/{target}.git"
        link.parent.mkdir(exist_ok=True)
        if not link.exists():
            link.symlink_to(repo)
        self.hub.change(tips=self.hub.read()["tips"] | {target: self.git(repo, "rev-parse", "HEAD")})
        return repo

    def installs(self, word, target=SLUG, repo=None, name=None, day=1):
        """`clock add` of a pair at 18:00. word is what plain writes for its id, which this returns."""
        rules = (repo or self.remote) / cleaner.RULES
        id, = self.good(self.command("add", self.home, self.units, target, name or self.name, self.daily("18:00"),
                                     hashlib.sha256(rules.read_bytes()).hexdigest(), day=day, time="23:30"))
        self.words[id] = word
        return id

    def beside(self, target, files, name="docs-refs"):
        """Another pair of this home, installed on day 1. Returns its id."""
        repo = self.target("two", target)
        self.commit(repo, {cleaner.RULES: self.rules(name=name)} | files)
        return self.installs("<other id>", target, self.reached(target, repo), name)

    def runs(self, *days, ends, id=None):
        """`clock run` at the minute of each of these days, which must end so."""
        for day in days:
            self.day = day
            _, out, err = self.says(self.command("run", self.home, id or self.id, day=day, time="18:00"))
            assert (out, err) == ([f"{self.slot()} {ends}: {live.SAID[ends]}"], []), (out, err)

    def owner(self, command, *more, day=None, clock="21:00", pair=PAIR, home=None):
        """The act of one of the owner's commands, on the day of the last run unless told."""
        day = day or self.day

        def act():
            routine._utc = pilot.at(day, clock)
            return routine.main(["routine.py", command, str(home or self.home), *pair, *more])
        return act

    def three(self, code, **more):
        """Each command, judge with and without a verdict."""
        return [self.owner(*typed, **more) for typed in (("judge",), ("judge", "true", code), ("minutes", "saved=1"))]

    def bytes(self):
        """Every entry of the home, as pilot.tree has it, but the temporary folder of a run that goes on."""
        return {name: entry for name, entry in pilot.tree(self.home).items() if "/tmp" not in name}


class Case(live.Rows):
    def home(self, *args, **more):
        host = Home(*args, **more)
        self.addCleanup(host.close)
        return host

    def does(self, host, act, out=(), kept=None, code=0, err=(), looks=True, file=FILE):
        """This command prints exactly this and leaves these entries in file, kept None when it records nothing. Every other file,
        record, request and detector is as before. Without looks, for what Host.look cannot read, only its words, the bytes of the
        home, the requests and the detectors are compared."""
        def rest():
            return host.hub.read()["log"], host.starts.read_bytes()
        before, was, new = looks and host.look(), (host.bytes(), rest()), not (host.home / "value").exists()
        if looks:
            look, end = host.left(act), before | {"exit": ["returned", code], "out": list(out), "err": list(err)}
            if kept is not None:
                end["files"] = before["files"] | {f"<root>/home/{file}": ["0o600", json.dumps(kept)]}
            self.same(look, end)
        else:
            self.assertEqual(host.says(act), (code, list(out), list(err)))
        self.assertEqual((live.changed(host.bytes(), was[0]), rest()),
                         ([] if kept is None else ["."] * new + ["value", file], was[1]))
        if kept is not None:
            self.assertEqual((host.home / file).read_text(encoding="utf-8"), json.dumps(kept))
            self.assertEqual((host.home / "value").stat().st_mode & 0o777, 0o700)

    def refuses(self, host, act, text, **more):
        self.does(host, act, code=1, err=[text], **more)

    def usage(self, host, act):
        self.does(host, act, code=2, err=routine.USAGE.splitlines())


class Judged(Case):
    """J: the list of findings, their codes and the verdicts."""

    def test_j1_a_finding_keeps_its_code_when_only_its_line_number_changes(self):
        host = self.home()
        host.runs(2, ends="created")
        host.runs(3, ends="reused")
        self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
        host.push({"README.md": "# One\n\nmore\n[a](gone.md)\n"})
        host.runs(4, ends="created")
        self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING.replace(':2:', ':4:')}", "1 still to judge"])

    def test_j1_j3_the_line_number_counts_where_the_name_of_the_file_has_a_colon_and_a_space(self):
        host = self.home(broken=False)
        lines = [f"topic:{place}: link to 'gone.md' names no tracked file" for place in (
            "1: more.md:2", "1: more.md:3", "2: more.md:3")]
        first, moved, other = map(code, lines)
        host.push({"topic:1: more.md": "# A\n[x](gone.md)\n"})
        host.runs(2, ends="created")
        self.does(host, host.owner("judge"), [f"{first} - {lines[0]}", "1 still to judge"])
        judgments = {first: [stamp(2), True]}
        self.does(host, host.owner("judge", "false", first), [f"{first} false"], entries(judgments))
        host.push({"topic:1: more.md": "# A\n\n[x](gone.md)\n"})  # its line moves
        host.runs(3, ends="created")
        self.does(host, host.owner("judge"), [f"{first} false {lines[0]}", f"{moved} - {lines[1]}", "1 still to judge"])
        judgments[moved] = [stamp(3), False]
        self.does(host, host.owner("judge", "true", moved), [f"{moved} true"], entries(judgments))
        host.push({"topic:2: more.md": "# A\n\n[x](gone.md)\n"})  # the same link on the same line of another file
        host.runs(4, ends="created")
        self.does(host, host.owner("judge"), [f"{first} false {lines[0]}", f"{moved} true {lines[1]}", f"{other} - {lines[2]}",
                                              "1 still to judge"])

    def test_j3_another_missing_file_is_another_finding_and_the_same_one_twice_in_a_page_is_one(self):
        host = self.home()
        host.runs(2, ends="created")
        host.push({"README.md": "# One\n[a](lost.md)\n[b](lost.md)\n"})
        host.runs(3, ends="created")
        lost = code("README.md\nlink to 'lost.md' names no tracked file")
        self.does(host, host.owner("judge"), [
            f"{GONE} - {pilot.FINDING}", f"{lost} - README.md:3: link to 'lost.md' names no tracked file", "2 still to judge"])

    def test_j3_two_files_are_two_findings_in_lines_without_a_number(self):
        host = self.home(name="look", broken=False)
        host.push({"topic:1: more.md": "bad\n", "topic:2: more.md": "bad\n"})
        host.runs(2, ends="created")
        lines = ["topic:1: more.md: bad", "topic:2: more.md: bad"]
        self.does(host, host.owner("judge", pair=(SLUG, "look")),
                  [*(f"{code(line)} - {line}" for line in lines), "2 still to judge"])

    def test_j4_another_pair_changes_nothing_in_this_one(self):
        """x-team/one, whose name ends as team/one does, has the same finding and one of its own."""
        host, other = self.home(), ("x-team/one", "docs-refs")
        id = host.beside(other[0], {"README.md": pilot.BROKEN + "[b](own.md)\n"})
        own = code("README.md\nlink to 'own.md' names no tracked file")
        line = "README.md:3: link to 'own.md' names no tracked file"
        file, judgments = "value/docs-refs,x-team,one.json", {GONE: [stamp(), True]}
        host.runs(2, ends="created")

        def unchanged():
            self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
        unchanged()
        host.runs(2, ends="created", id=id)
        unchanged()
        self.does(host, host.owner("judge", pair=other), [f"{GONE} - {pilot.FINDING}", f"{own} - {line}", "2 still to judge"])
        self.does(host, host.owner("judge", "false", GONE, pair=other), [f"{GONE} false"], entries(judgments), file=file)
        self.does(host, host.owner("minutes", "saved=9", pair=other), ["saved 9, was unknown"],
                  entries(judgments, {"saved": 9}), file=file)
        unchanged()
        self.does(host, host.owner("judge", "true", GONE), [f"{GONE} true"], entries({GONE: [stamp(), False]}))
        self.does(host, host.owner("judge", pair=other), [f"{GONE} false {pilot.FINDING}", f"{own} - {line}", "1 still to judge"])

    def test_j5_j9_the_last_verdict_counts_also_once_its_notes_are_gone(self):
        host = self.home()
        host.runs(2, ends="created")
        self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
        self.does(host, host.owner("judge", "false", GONE), [f"{GONE} false"], entries({GONE: [stamp(), True]}))
        self.does(host, host.owner("judge"), [f"{GONE} false {pilot.FINDING}", "0 still to judge"])
        self.does(host, host.owner("judge", "true", GONE, clock="21:01"), [f"{GONE} true, was false"],
                  entries({GONE: [stamp(clock="21:01"), False]}))
        self.does(host, host.owner("judge"), [f"{GONE} true {pilot.FINDING}", "0 still to judge"])
        for note in (host.tool / "runs").glob("*.txt"):
            note.unlink()
        self.does(host, host.owner("judge"), ["0 still to judge"])
        self.does(host, host.owner("judge", "false", GONE), [f"{GONE} false, was true"], entries({GONE: [stamp(), True]}))

    def test_j6_a_judgment_given_again_goes_to_the_end(self):
        host = self.home(broken=False)
        host.push({"README.md": "".join(f"[a](gone{number:02}.md)\n" for number in range(11))})
        host.runs(2, ends="created")
        codes = [code(f"README.md\nlink to 'gone{number:02}.md' names no tracked file") for number in range(11)]
        judgments = {}

        def judges(number, verdict, minute, was=""):
            judgments.pop(codes[number], None)
            judgments[codes[number]] = [stamp(clock=f"21:{minute:02}"), verdict == "false"]
            self.does(host, host.owner("judge", verdict, codes[number], clock=f"21:{minute:02}"),
                      [f"{codes[number]} {verdict}{was}"], entries(judgments))

        for number in range(9):
            judges(number, "false" if number < 2 else "true", number)
        judges(9, "true", 9)
        judges(9, "false", 10, ", was true")
        judges(10, "true", 11)
        judges(0, "true", 12, ", was false")

    def test_j7_j8_a_code_that_nobody_has_and_wrong_words(self):
        host = self.home()
        host.runs(2, ends="created")
        for wrong in ("0" * 12, GONE[:11], GONE + "0", "", GONE.upper()):
            with self.subTest(code=wrong):
                self.refuses(host, host.owner("judge", "true", wrong), routine.NO_FINDING)
        for wrong in (("yes", GONE), ("true",), ("true", GONE, "0" * 12)):
            with self.subTest(wrong):
                self.usage(host, host.owner("judge", *wrong))

    def test_j10_half_a_line_is_left_out_and_what_cannot_be_printed_is_escaped(self):
        host = self.home()
        host.runs(2, ends="created")
        note, = (host.tool / "runs").glob("*.txt")
        lines = [f"{GONE} - {pilot.FINDING}"]
        note.write_bytes(note.read_bytes() + b"b.md:1: hal")
        self.does(host, host.owner("judge"), [*lines, "1 still to judge"], looks=False)
        note.write_bytes(note.read_bytes() + b"f\n\x1b[2J\xff.md:7: x\n")
        escaped = hashlib.sha256(b"\x1b[2J\xff.md\nx").hexdigest()[:12]
        lines += [f"{code('b.md' + chr(10) + 'half')} - b.md:1: half", rf"{escaped} - \x1b[2J\udcff.md:7: x"]
        self.does(host, host.owner("judge"), [*lines, "3 still to judge"], looks=False)

    def test_j11_a_finding_of_a_run_that_ended_uncertain(self):
        host = self.home()
        host.breaks, host.makes = "before", False
        host.runs(2, ends="uncertain")
        self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])

    def test_j12_two_pairs_whose_notes_have_one_name_are_refused(self):
        for table, more in ((live.OWN, (pilot.CARD, pilot.LOOK)), (live.WORK, live.LOOK)):  # a cleaner named refs
            patch = mock.patch.dict(table, refs=more)
            patch.start()
            self.addCleanup(patch.stop)
        host, other = self.home(), ("team/one-docs", "refs")
        host.about("refs", "18:00")  # whose planted cases the next command runs
        host.beside(other[0], {}, "refs")
        host.about("docs-refs", "18:00")
        host.runs(2, ends="created")
        for pair in (PAIR, other):
            for number, act in enumerate(host.three(GONE, pair=pair)):
                with self.subTest(pair, command=number):
                    self.refuses(host, act, routine.SHARED)

    def test_j13_other_capital_letters_name_the_same_pair(self):
        for installed, typed in ((SLUG, "Team/ONE"), ("Team/ONE", SLUG)):
            with self.subTest(installed=installed, typed=typed):
                host = self.home(target=installed)
                host.runs(2, ends="created")
                judge, verdict, minutes = host.three(GONE, pair=(typed, "docs-refs"))
                judgments = {GONE: [stamp(), False]}
                self.does(host, judge, [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
                self.does(host, verdict, [f"{GONE} true"], entries(judgments))
                self.does(host, minutes, ["saved 1, was unknown"], entries(judgments, {"saved": 1}))


class Spent(Case):
    """M: the minutes, and the balance they give."""

    def test_m4_words_that_are_no_minutes_are_refused_and_nine_digits_are_taken(self):
        host = self.home(broken=False)
        for wrong in (("lunch=5",), (*words(FIVE), "lunch=5"), ("triage=1", "triage=1"), ("triage=-1",), ("triage=1.5",),
                      ("triage=x",), ("triage",), ("triage=",), ("avoided=3",), ("saved=1000000000",)):
            with self.subTest(wrong):
                self.refuses(host, host.owner("minutes", *wrong), routine.SPENT)
        self.usage(host, host.owner("minutes"))
        self.does(host, host.owner("minutes", "saved=999999999"), ["saved 999999999, was unknown"],
                  entries((), {"saved": 999999999}))

    def test_m5_a_pair_that_this_home_never_had(self):
        host = self.home()
        host.runs(2, ends="created")
        nowhere = host.folder / "nowhere"
        for more in ({"pair": ("team/two", "docs-refs")}, {"pair": (SLUG, "doc-refs")}, {"home": nowhere}):
            for number, act in enumerate(host.three(GONE, **more)):
                with self.subTest(more, command=number):
                    self.refuses(host, act, routine.NO_PAIR)
                    self.assertFalse(nowhere.exists())


class Meanwhile(Case):
    """R: beside a run, and beside another command of the owner."""

    def test_r2_another_command_holds_the_folder_past_the_limit(self):
        host = self.home(broken=False)
        host.runs(2, ends="noop")
        host.good(host.owner("minutes", "saved=2"))
        host.patch(mock.patch.object(routine, "WAIT", 1))
        folder = os.open(host.home / "value", os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            self.refuses(host, host.owner("minutes", "saved=1"), "the routine state stayed busy for 1 seconds")
        finally:
            os.close(folder)


class Recording(live.Failing):
    """W: one command that records, on a pair with entries or with none, and then the same again five minutes later."""

    def __init__(self, command, there):
        self.host = Home()
        self.host.runs(2, ends="created")
        self.out, self.typed = self.host.out, ("judge", "true", GONE) if command == "judge" else ("minutes", "triage=7")
        if there:
            self.host.good(self.host.owner("judge", "false", GONE, clock="20:00"))
            self.host.good(self.host.owner("minutes", *words(FIVE)))
        self.file = self.host.home / FILE
        self.kept = self.file.read_bytes() if there else None

    def begin(self, function, called):
        return True

    def only(self, calls):
        return range(len(calls))

    def note(self):
        signal.alarm(120)

    def reset(self):
        shutil.rmtree(self.file.parent, ignore_errors=True)
        if self.kept:
            self.file.parent.mkdir(0o700)
            self.file.touch(0o600)
            self.file.write_bytes(self.kept)

    def act(self):
        self.quiet()
        return self.host.apart(self.host.owner(*self.typed))

    def next(self):
        return self.host.owner(*self.typed, clock="21:05")


class Writes(Case):
    def test_w1_a_cut_at_each_call_leaves_the_old_record_or_the_new_one_and_the_command_goes_again(self):
        hows, name = (OSError, FileNotFoundError, KILL), f"<root>/home/{FILE}"
        for command, there in ((command, there) for command in ("minutes", "judge") for there in (True, False)):
            old = entries({GONE: [stamp(clock="20:00"), True]}, FIVE) if there else entries()

            def new(clock):
                if command == "minutes":
                    return old | {"minutes": old["minutes"] | {"triage": 7}}
                return old | {"judgments": {GONE: [stamp(clock=clock), False]}}

            def says(before):
                """How the command replaces what these entries have."""
                if command == "minutes":
                    return [f"triage 7, was {before['minutes'].get('triage', 'unknown')}"]
                was = [f", was {'false' if false else 'true'}" for _, false in before["judgments"].values()]
                return [f"{GONE} true{''.join(was)}"]
            stage = Recording(command, there)
            before = stage.host.look()
            stage.close()
            calls, whole, trials = sweeping.sweep(lambda: Recording(command, there), hows)
            seen = set()
            for number, how, (first, second) in [(None, None, whole), *trials]:
                with self.subTest(command, there=there, call=how and calls[number][0], how=how):
                    first["files"].pop(f"{name}.new", None)  # what a cut save leaves
                    done = first["files"].get(name) != before["files"].get(name)
                    kept = new("21:00") if done else old
                    seen.add((how, done))
                    end = {"files": before["files"] | ({name: ["0o600", json.dumps(kept)]} if done or there else {})}
                    if how is None:
                        end |= {"exit": ["returned", 0], "out": says(old)}
                    else:  # exit 0 only with the new record: some errors, such as one at the leftover's removal, change nothing
                        ends = [["killed"]] if how == KILL else [["returned", 1], *[["returned", 0]] * done]
                        self.assertIn(first["exit"], ends)
                        self.assertNotIn("/", "".join(first["err"]))
                        end |= {key: first[key] for key in ("exit", "out", "err")}
                    self.same(first, before | end)
                    self.same(second, before | {"exit": ["returned", 0], "out": says(kept), "files": before["files"] | {
                        name: ["0o600", json.dumps(new("21:05"))]}})
            self.assertEqual(seen, {(None, True), *((how, done) for how in hows for done in (False, True))})


class Damage(Case):
    """D: each record that a command meets, damaged or gone."""
    COMMANDS = ("list", "verdict", "minutes")
    ERROR = "{}; read `status` before you go on"
    EMPTY = "the routine state in this folder is empty, so nothing is known of it"

    def test_d_each_command_and_each_record(self):
        host = self.home()
        host.runs(2, ends="created")
        host.good(host.owner("minutes", *words(FIVE)))
        host.good(host.owner("judge", "true", GONE))
        state, attempts, kept = host.state / "routine.db", host.state / f"{host.id}.attempts", host.home / FILE
        note, = (host.tool / "runs").glob("*.txt")
        other = host.home / "state/other"
        acts = dict(zip(self.COMMANDS, (host.owner("judge"), host.owner("judge", "false", GONE, clock="21:05"),
                                        host.owner("minutes", "triage=9"))))
        judged = {GONE: [stamp(), False]}
        done = {"list": ([f"{GONE} true {pilot.FINDING}", "0 still to judge"], None),
                "verdict": ([f"{GONE} false, was true"], entries({GONE: [stamp(clock="21:05"), True]}, FIVE)),
                "minutes": (["triage 9, was 5"], entries(judged, FIVE | {"triage": 9}))}

        def text(file, data):
            return lambda: file.write_bytes(data.encode())

        def cut(file):
            return lambda: file.write_bytes(file.read_bytes()[:file.stat().st_size // 2])

        def judgment(*value, key=GONE):
            return json.dumps(entries({key: [*value]}))

        def number(value, kind="setup"):
            return json.dumps(entries((), {kind: value}))

        def another(data):
            def make():
                other.mkdir()
                if data is not None:
                    (other / "routine.db").write_bytes(data)
            return make

        def folder():
            note.unlink()
            note.mkdir()
        shapes = {
            "a list": "[]", "a number": "3", "a key missing": '{"judgments": {}}',
            "a key more": '{"judgments": {}, "minutes": {}, "x": {}}', "judgments as a list": '{"judgments": [], "minutes": {}}',
            "minutes as a list": '{"judgments": {}, "minutes": []}',
            "a path for a number": number("owner/private/path"), "a number below zero": number(-1),
            "ten digits": number(10 ** 9), "a part of a number": number(1.5), "true for a number": number(True),
            "nothing for a number": number(None), "another kind": number(5, "lunch"),
            "the kind of outcomes": number(5, "avoided"), "a path for a code": judgment(stamp(), False, key="private/path"),
            "a short code": judgment(stamp(), False, key=GONE[:8]),
            "a code in capitals": judgment(stamp(), False, key="ABCDEF012345"), "a time alone": judgment(stamp()),
            "one thing more": judgment(stamp(), False, 1), "a judgment that is no list": json.dumps(entries({GONE: True})),
            "a time that is none": judgment("yesterday", False), "a time without its offset": judgment(stamp()[:19], False),
            "a day that is none": judgment("2026-02-29T21:00:30+00:00", False), "a number for a verdict": judgment(stamp(), 1),
            "judgments twice": '{"judgments": {"private/path": ["x", true]}, "judgments": {}, "minutes": {}}',
            "minutes twice": '{"judgments": {}, "minutes": {"lunch": 5}, "minutes": {}}',
            "a kind twice": '{"judgments": {}, "minutes": {"setup": "owner/private/path", "setup": 3}}',
            "a code twice": '{"judgments": {"%s": ["private/path", true], "%s": ["%s", true]}, "minutes": {}}' % (
                GONE, GONE, stamp())}
        database, unread = self.ERROR.format("DatabaseError"), dict.fromkeys(self.COMMANDS, routine.NO_ENTRIES)
        table = {  # {the record: (what is done to it, {command: how it is refused, or what else it prints and keeps})}
            "the state empty": (lambda: live.harm(state, "empty"), dict.fromkeys(self.COMMANDS, self.EMPTY)),
            **{f"the state {how}": (lambda how=how: live.harm(state, how), dict.fromkeys(self.COMMANDS, database))
               for how in ("cut", "no database", "pairs", "clocks")},
            "another state empty": (another(b""), dict.fromkeys(self.COMMANDS, self.EMPTY)),
            **{f"its {how}": (lambda how=how: live.harm(state, how), {}) for how in ("slots", "starts")},
            "the attempts empty": (text(attempts, ""), {}), "the attempts cut": (cut(attempts), {}),
            "the state absent": (state.unlink, dict.fromkeys(self.COMMANDS, routine.NO_PAIR)),
            "another state without its file": (another(None), {}),
            "the entries empty": (text(kept, ""), unread), "the entries cut": (cut(kept), unread),
            **{f"the entries, {name}": (text(kept, shape), unread) for name, shape in shapes.items()},
            "the entries absent": (kept.unlink, {
                "list": ([f"{GONE} - {pilot.FINDING}", "1 still to judge"], None),
                "verdict": ([f"{GONE} false"], entries({GONE: [stamp(clock="21:05"), True]})),
                "minutes": (["triage 9, was unknown"], entries((), {"triage": 9}))}),
            "a folder for the note": (folder, dict.fromkeys(
                ("list", "verdict"), self.ERROR.format("IsADirectoryError"))),
            "the note absent": (note.unlink, {"list": (["0 still to judge"], None)}),
            "the attempts absent": (attempts.unlink, {})}
        files = {file: file.read_bytes() for file in (state, attempts, kept, note)}
        for name, (harm, ends) in table.items():
            for command, act in acts.items():
                with self.subTest(name, command=command):
                    if note.is_dir():
                        note.rmdir()
                    shutil.rmtree(other, ignore_errors=True)
                    for file, data in files.items():
                        file.write_bytes(data)
                        file.chmod(0o600)
                    harm()
                    end = ends.get(command, done[command])
                    if isinstance(end, str):
                        self.refuses(host, act, end, looks=False)
                    else:
                        self.does(host, act, *end, looks=False)


if __name__ == "__main__":
    unittest.main()
