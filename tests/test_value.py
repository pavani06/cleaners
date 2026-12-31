"""What the owner records of one pair of the clock and the pair's summary: judge, minutes and value, given as typed.

A lab tool on synthetic data, on the home of test_live: here the clock's own commands made it, and each run is `clock run`. A
row compares all that a command left, through Host.left and byte by byte, with the look before it and what the row changes.
"""
import contextlib
import fcntl
import hashlib
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_live as live  # noqa: E402  needs Python 3.12, and skips this file before it
import test_guides as guides  # noqa: E402
import test_pilot as pilot  # noqa: E402
import test_propose as propose  # noqa: E402
import test_sweep as sweeping  # noqa: E402
import cleaner  # noqa: E402
import outcomes  # noqa: E402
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


def summary(judged=0, false=0, left=0, goal=None, minutes=(), balance="unknown", groups=(), without="none", person=0):
    """What value prints. goal is (word, false, judged) once more than ten are judged. groups are (attempts, support, apart),
    and then the revision when it is not the home's."""
    goal, false_last, last = goal or ("insufficient", false, judged)
    minutes = dict(minutes)
    lines = [f"findings: {judged} judged, {false} false, {left} still to judge",
             f"goal 2: {goal}, {false_last} false in the last {last} judged, of the 10 it needs",
             "minutes: " + ", ".join(f"{kind} {minutes.get(kind, 'unknown')}"
                                     for kind in ("saved", "setup", "triage", "recovery", "upkeep")),
             f"goal 1: balance {balance}"]
    for attempts, support, apart, *revision in groups:
        lines += [f"level report, revision {revision[0] if revision else '<version>'}: {attempts} attempts",
                  f"  support: {support}", f"  apart: {apart}"]
    return [*lines, f"slots without an attempt: {without}", f"settled by a person: {person}"]


def typed(home, command, *more, name=propose.NAME, day=2):
    """(exit code, lines, errors) of one of the owner's commands on a home of test_propose, at 21:00 of this day."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(routine, "_utc", pilot.at(day, "21:00")), contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(err):
        code = routine.main(["routine.py", command, str(home.home), propose.SLUG, name, *more])
    return code, out.getvalue().splitlines(), err.getvalue()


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

    def four(self, code, **more):
        """Each command, judge with and without a verdict."""
        return [self.owner(*typed, **more) for typed in (("judge",), ("judge", "true", code), ("minutes", "saved=1"), ("value",))]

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

    def test_j4_v4_another_pair_changes_nothing_in_this_one(self):
        """x-team/one, whose name ends as team/one does, has the same finding and one of its own."""
        host, other = self.home(), ("x-team/one", "docs-refs")
        id = host.beside(other[0], {"README.md": pilot.BROKEN + "[b](own.md)\n"})
        own = code("README.md\nlink to 'own.md' names no tracked file")
        line = "README.md:3: link to 'own.md' names no tracked file"
        file, judgments = "value/docs-refs,x-team,one.json", {GONE: [stamp(), True]}
        host.runs(2, ends="created")

        def unchanged():
            self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
            self.does(host, host.owner("value"), summary(left=1, groups=[(1, "created 1", "none")]))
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
        self.does(host, host.owner("value", pair=other),
                  summary(1, 1, 1, minutes={"saved": 9}, groups=[(1, "created 1", "none")]))

    def test_j5_j9_the_last_verdict_counts_also_once_its_notes_are_gone(self):
        host = self.home()
        host.runs(2, ends="created")
        groups = [(1, "created 1", "none")]
        self.does(host, host.owner("judge"), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
        self.does(host, host.owner("judge", "false", GONE), [f"{GONE} false"], entries({GONE: [stamp(), True]}))
        self.does(host, host.owner("judge"), [f"{GONE} false {pilot.FINDING}", "0 still to judge"])
        self.does(host, host.owner("value"), summary(1, 1, groups=groups))
        self.does(host, host.owner("judge", "true", GONE, clock="21:01"), [f"{GONE} true, was false"],
                  entries({GONE: [stamp(clock="21:01"), False]}))
        self.does(host, host.owner("judge"), [f"{GONE} true {pilot.FINDING}", "0 still to judge"])
        self.does(host, host.owner("value"), summary(1, 0, groups=groups))
        for note in (host.tool / "runs").glob("*.txt"):
            note.unlink()
        self.does(host, host.owner("judge"), ["0 still to judge"])
        self.does(host, host.owner("value"), summary(1, 0, groups=groups))
        self.does(host, host.owner("judge", "false", GONE), [f"{GONE} false, was true"], entries({GONE: [stamp(), True]}))

    def test_j6_the_goal_goes_by_the_ten_judged_last(self):
        host = self.home(broken=False)
        host.push({"README.md": "".join(f"[a](gone{number:02}.md)\n" for number in range(11))})
        host.runs(2, ends="created")
        codes = [code(f"README.md\nlink to 'gone{number:02}.md' names no tracked file") for number in range(11)]
        judgments, groups = {}, [(1, "created 1", "none")]

        def judges(number, verdict, minute, was=""):
            judgments.pop(codes[number], None)
            judgments[codes[number]] = [stamp(clock=f"21:{minute:02}"), verdict == "false"]
            self.does(host, host.owner("judge", verdict, codes[number], clock=f"21:{minute:02}"),
                      [f"{codes[number]} {verdict}{was}"], entries(judgments))

        def counts(judged, false, *goal):
            self.does(host, host.owner("value"), summary(judged, false, 11 - judged, goal, groups=groups))
        for number in range(9):
            judges(number, "false" if number < 2 else "true", number)
        counts(9, 2, "insufficient", 2, 9)
        judges(9, "true", 9)
        counts(10, 2, "met", 2, 10)
        judges(9, "false", 10, ", was true")
        counts(10, 3, "missed", 3, 10)
        judges(10, "true", 11)  # the first, a false one, leaves the last ten
        counts(11, 3, "met", 2, 10)
        judges(0, "true", 12, ", was false")  # it comes back, and the second, the next false one, leaves
        counts(11, 2, "met", 1, 10)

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
            for number, act in enumerate(host.four(GONE, pair=pair)):
                with self.subTest(pair, command=number):
                    self.refuses(host, act, routine.SHARED)

    def test_j13_other_capital_letters_name_the_same_pair(self):
        for installed, typed in ((SLUG, "Team/ONE"), ("Team/ONE", SLUG)):
            with self.subTest(installed=installed, typed=typed):
                host = self.home(target=installed)
                host.runs(2, ends="created")
                judge, verdict, minutes, value = host.four(GONE, pair=(typed, "docs-refs"))
                judgments = {GONE: [stamp(), False]}
                self.does(host, judge, [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
                self.does(host, verdict, [f"{GONE} true"], entries(judgments))
                self.does(host, minutes, ["saved 1, was unknown"], entries(judgments, {"saved": 1}))
                for act in (value, host.owner("value")):
                    self.does(host, act, summary(1, 0, minutes={"saved": 1}, groups=[(1, "created 1", "none")]))


class Spent(Case):
    """M: the minutes, and the balance they give."""

    def test_m1_m2_five_numbers_give_the_balance_with_a_finding_and_with_none(self):
        host = self.home(broken=False)
        given = [f"{kind} {number}" for kind, number in FIVE.items()]
        for left, ends in ((0, "noop"), (1, "created")):
            with self.subTest(findings=left):
                if left:
                    host.push({"README.md": pilot.BROKEN})
                    shutil.rmtree(host.home / "value")
                host.runs(2 + left, ends=ends)
                support = [(1, "noop 1", "none"), (2, "created 1, noop 1", "none")][left]
                typed = host.owner("minutes", *words(FIVE))
                self.does(host, typed, [f"{line}, was unknown" for line in given], entries((), FIVE))
                self.does(host, host.owner("value"), summary(left=left, minutes=FIVE, balance="15, saving", groups=[support]))
        self.does(host, typed, [f"{line}, was {line.split()[1]}" for line in given], entries((), FIVE))  # given again
        for saved, was, balance in ((5, 30, "-10, no saving"), (15, 5, "0, no saving")):
            five = FIVE | {"saved": saved}
            self.does(host, host.owner("minutes", f"saved={saved}"), [f"saved {saved}, was {was}"], entries((), five))
            self.does(host, host.owner("value"), summary(left=1, minutes=five, balance=balance, groups=[support]))
        none = dict.fromkeys(FIVE, 0)
        self.does(host, host.owner("minutes", *words(none)),
                  [f"{kind} 0, was {number}" for kind, number in (FIVE | {"saved": 15}).items()], entries((), none))
        self.does(host, host.owner("value"), summary(left=1, minutes=none, balance="0, no saving", groups=[support]))

    def test_m3_one_kind_missing_leaves_the_balance_unknown(self):
        host = self.home(broken=False)
        host.runs(2, ends="noop")
        for kind in FIVE:
            with self.subTest(missing=kind):
                shutil.rmtree(host.home / "value", ignore_errors=True)
                four = {other: number for other, number in FIVE.items() if other != kind}
                self.does(host, host.owner("minutes", *words(four)),
                          [f"{other} {number}, was unknown" for other, number in four.items()], entries((), four))
                self.does(host, host.owner("value"), summary(minutes=four, groups=[(1, "noop 1", "none")]))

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
            for number, act in enumerate(host.four(GONE, **more)):
                with self.subTest(more, command=number):
                    self.refuses(host, act, routine.NO_PAIR)
                    self.assertFalse(nowhere.exists())


class Summary(Case):
    """V: the whole of what value prints."""

    def test_v1_v2_nothing_recorded_is_unknown_and_seven_quiet_days_support(self):
        host = self.home(broken=False)
        for minutes, balance in ({}, "unknown"), (FIVE, "15, saving"):
            self.does(host, host.owner("value", day=1, clock="23:40"), summary(minutes=minutes, balance=balance))
            host.good(host.owner("minutes", *words(FIVE)))
        shutil.rmtree(host.home / "value")
        host.runs(*range(2, 9), ends="noop")
        groups = [(7, "noop 7", "none")]
        self.does(host, host.owner("value"), summary(groups=groups))
        host.good(host.owner("minutes", *words(FIVE)))
        self.does(host, host.owner("value"), summary(minutes=FIVE, balance="15, saving", groups=groups))

    def test_j2_v3_a_pair_installed_again_from_another_revision_keeps_what_was_recorded(self):
        host = self.home()
        host.runs(2, ends="created")
        old, kept = host.version, entries({GONE: [stamp(), False]}, FIVE)
        host.good(host.owner("judge", "true", GONE))
        host.good(host.owner("minutes", *words(FIVE)))
        host.good(host.command("remove", host.home, host.units, host.id, day=3, time="22:00"))  # with the slot of day 3 missed
        self.does(host, host.owner("value", day=3, clock="22:01"),
                  summary(1, minutes=FIVE, balance="15, saving", groups=[(1, "created 1", "none")], without="missed 1"))
        host.git(host.source, "commit", "-q", "--allow-empty", "-m", "next")
        new = host.git(host.source, "rev-parse", "HEAD")
        host.good(host.command("engine", host.home, host.source, new))
        host.words |= {old: "<old version>", new: "<version>", host.id: "<old id>"}
        host.moves(new)
        host.push({"README.md": "# One\n\n[a](gone.md)\n"})
        host.id = host.installs("<id>", day=3)
        host.runs(5, ends="created")  # and here that of day 4
        self.does(host, host.owner("judge"), [f"{GONE} true {pilot.FINDING.replace(':2:', ':3:')}", "0 still to judge"])
        self.does(host, host.owner("value"), summary(1, minutes=FIVE, balance="15, saving", groups=[
            (1, "created 1", "none", host.words[revision]) for revision in sorted((old, new))], without="missed 2"))
        self.assertEqual(json.loads((host.home / FILE).read_text(encoding="utf-8")), kept)

    def test_v5_the_old_form_of_value_goes_on(self):
        host = self.home()
        host.runs(2, ends="created")
        file = host.book / "records.json"
        file.write_text('{"observations": [], "judgments": [], "minutes": []}', encoding="utf-8")

        def old():
            routine._utc = pilot.at(2, "21:00")
            return routine.main(["routine.py", "value", str(host.state), host.id, f"github.com/{SLUG}", str(file)])
        self.does(host, old, json.dumps({
            "cleaner": "docs-refs", "repo": "github.com/team/one", "summary": {
                "findings": {"pending": 0, "judged": 0, "false": 0, "last": {"judged": 0, "false": 0}, "goal": "insufficient"},
                "minutes": {"avoided": None, "setup": None, "triage": None, "recovery": None, "upkeep": None, "saved": None,
                            "result": "unknown"},
                "history": [{"level": "report", "version": "<version>", "attempts": 1, "supporting": {"created": 1},
                             "excluded": {}}]},
            "simulated": False, "other_repositories": 0, "without_attempt": {}}, indent=2).splitlines())


class Credit(Case):
    """C on slots that the clock made. The rows on given slots are in test_outcomes.py."""

    def counts(self, host, support, apart, attempts=1, left=1, **more):
        self.does(host, host.owner("value"), summary(left=left, groups=[(attempts, support, apart)] * bool(attempts), **more))

    def settles(self, host):
        out = host.good(host.command("settle", host.home, host.id, day=host.day, time="18:15"))
        self.assertEqual(out, [f"{host.slot()} created: {live.SAID['created']}"])

    @staticmethod
    def last(host, table):
        return host.look()[table][host.slot()]

    def test_c1_c2_an_interrupted_attempt_never_supports_also_once_a_read_confirms_it(self):
        for lost in (False, True):
            for how in (OSError, KILL):
                with self.subTest(lost=lost, how=how):
                    host = self.home()
                    fault = (how, "routine.run_due", "_settle")  # the end of the attempt cannot be stored
                    if how == KILL and lost:  # before the reply is saved
                        fault = (how, "cleaner.open_issue", "issue_number", lambda: host.hub.read()["log"][-1][0] == "POST")
                    elif lost:
                        host.reply = lambda made: None
                    host.left(host.run(2, None, fault))
                    self.assertEqual((self.last(host, "slots")["state"], self.last(host, "slots")["hold"]), ("started", 1))
                    self.counts(host, "none", "uncertain 1")
                    self.settles(host)
                    self.assertEqual((self.last(host, "slots")["state"], self.last(host, "starts")["known_by"]),
                                     ("interrupted", "text" if lost else "reply"))
                    self.counts(host, "none", "confirmed 1")

    def test_c3_c6_created_at_once_supports_only_when_the_reply_names_the_issue(self):
        repository = {"repository_url": f"https://api.github.com{live.API}"}
        for reply, support, apart in (
                (lambda made: made, "created 1", "none"), (lambda made: {"number": made["number"]}, "created 1", "none"),
                (lambda made: None, "none", "unnamed 1"), (lambda made: {}, "none", "unnamed 1"),
                (lambda made: repository, "none", "unnamed 1")):
            with self.subTest(reply({"number": 1})):
                host = self.home()
                host.reply = reply
                host.runs(2, ends="created")
                self.counts(host, support, apart)

    def test_c1_c4_c5_uncertain_and_then_read(self):
        for named, support, apart in ((True, "created 1", "none"), (False, "none", "unnamed 1")):
            with self.subTest(named=named):
                host = self.home()
                if named:
                    host.then = host.there  # the list does not show the issue yet
                else:
                    host.makes, host.breaks = False, "before"  # nothing was sent
                host.runs(2, ends="uncertain")
                self.counts(host, "none", "uncertain 1")
                host.there(host.issue())
                self.settles(host)
                self.counts(host, support, apart)

    def test_c5_c7_somebody_elses_issue_and_then_the_pairs_next_report(self):
        host = self.home()
        host.makes, host.breaks, host.then = False, "before", lambda: host.there(host.issue())
        host.runs(2, ends="created")
        self.assertNotIn("POST", [request[0] for request in host.look()["requests"]])
        self.counts(host, "none", "unnamed 1")
        host.makes, host.breaks, host.then = True, None, lambda: None
        host.push({"README.md": pilot.BROKEN.replace("gone", "lost")})
        host.runs(3, ends="created")
        self.counts(host, "created 1", "unnamed 1", attempts=2, left=2)

    def test_c8_what_a_person_says_never_supports(self):
        for word in ("noop", "local_only", "created", "reused"):
            with self.subTest(word):
                host = self.home()
                host.then = host.there
                host.runs(2, ends="uncertain")
                evidence = f"https://github.com/{SLUG}/issues/1"
                host.says(lambda: routine.resolve(host.state, host.id, host.slot(), word, evidence))
                self.assertEqual(self.last(host, "slots")["resolution"], word)
                self.counts(host, "none", "resolved 1", person=1)

    def test_c9_a_person_acknowledges_a_failed_run_with_an_attempt_and_without_one(self):
        for attempts, function, called, without in (
                (1, "routine.run_due", "_settle", "none"), (0, "cleaner.run_one", "detect", "interrupted 1")):
            with self.subTest(attempts=attempts):
                host = self.home()
                host.left(host.run(2, None, (KILL, function, called)))
                self.counts(host, "none", "uncertain 1", attempts, attempts, without=without)
                host.good(lambda: routine.main(["routine.py", "resolve", str(host.state), host.id, host.slot(), "failed",
                                                "no report there"]))
                self.counts(host, "none", "failed 1", attempts, attempts, without=without, person=1)


class Meanwhile(Case):
    """R: beside a run, and beside another command of the owner."""

    def test_r1_each_command_while_a_run_is_in_its_detector(self):
        host = self.home()
        host.runs(2, ends="created")
        go, reached, out, printed = (host.book / name for name in ("go", "reached", "runner", "printed"))

        def waits():
            if '"the target"' in host.starts.read_text(encoding="utf-8").splitlines()[-1]:
                signal.alarm(120)
                reached.touch()
                while not go.exists():
                    time.sleep(0.01)

        def runs():
            with printed.open("w", encoding="utf-8") as file, contextlib.redirect_stdout(file):
                return act()
        host.detecting, act = waits, host.run(3)
        before = host.look()
        pid = sweeping.launch(runs, out)
        try:
            while not reached.exists():
                self.assertEqual(os.waitpid(pid, os.WNOHANG), (0, 0), "the run ended before its detector")
                time.sleep(0.01)
            kept, clock = entries({GONE: [stamp(3, "18:01"), False]}, FIVE), "18:01"
            self.does(host, host.owner("judge", clock=clock), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
            self.does(host, host.owner("judge", "true", GONE, clock=clock), [f"{GONE} true"], kept | {"minutes": {}})
            self.does(host, host.owner("minutes", *words(FIVE), clock=clock),
                      [f"{kind} {number}, was unknown" for kind, number in FIVE.items()], kept)
            self.does(host, host.owner("value", clock=clock), summary(
                1, minutes=FIVE, balance="15, saving", groups=[(1, "created 1", "none")], without="running 1"))
        finally:
            go.touch()
            end = sweeping.land(pid, out)
        self.assertEqual((end, printed.read_text(encoding="utf-8")),
                         (("returned", 0), f"{host.slot()} reused: {live.SAID['reused']}\n"))
        before["files"][f"<root>/home/{FILE}"] = ["0o600", json.dumps(kept)]
        self.same(host.look(), host.reused(before, host.issue()) | {"exit": None, "out": []})
        self.does(host, host.owner("value"), summary(
            1, minutes=FIVE, balance="15, saving", groups=[(2, "created 1, reused 1", "none")]))

    def test_r2_another_command_holds_the_folder_past_the_limit(self):
        host = self.home(broken=False)
        host.runs(2, ends="noop")
        host.good(host.owner("minutes", "saved=2"))
        host.patch(mock.patch.object(routine, "WAIT", 1))
        folder = os.open(host.home / "value", os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            self.refuses(host, host.owner("minutes", "saved=1"), "the routine state stayed busy for 1 seconds")
            self.does(host, host.owner("value"), summary(minutes={"saved": 2}, groups=[(1, "noop 1", "none")]))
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
    COMMANDS = ("list", "verdict", "minutes", "value")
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
                                        host.owner("minutes", "triage=9"), host.owner("value"))))
        judged, groups = {GONE: [stamp(), False]}, [(1, "created 1", "none")]
        done = {"list": ([f"{GONE} true {pilot.FINDING}", "0 still to judge"], None),
                "verdict": ([f"{GONE} false, was true"], entries({GONE: [stamp(clock="21:05"), True]}, FIVE)),
                "minutes": (["triage 9, was 5"], entries(judged, FIVE | {"triage": 9})),
                "value": (summary(1, minutes=FIVE, balance="15, saving", groups=groups), None)}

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
            **{f"its {how}": (lambda how=how: live.harm(state, how), {"value": database}) for how in ("slots", "starts")},
            "the attempts empty": (text(attempts, ""), {"value": routine.NO_RECORD}),
            "the attempts cut": (cut(attempts), {"value": routine.NO_RECORD}),
            "the state absent": (state.unlink, dict.fromkeys(self.COMMANDS, routine.NO_PAIR)),
            "another state without its file": (another(None), {}),
            "the entries empty": (text(kept, ""), unread), "the entries cut": (cut(kept), unread),
            **{f"the entries, {name}": (text(kept, shape), unread) for name, shape in shapes.items()},
            "the entries absent": (kept.unlink, {
                "list": ([f"{GONE} - {pilot.FINDING}", "1 still to judge"], None),
                "verdict": ([f"{GONE} false"], entries({GONE: [stamp(clock="21:05"), True]})),
                "minutes": (["triage 9, was unknown"], entries((), {"triage": 9})),
                "value": (summary(left=1, groups=groups), None)}),
            "a folder for the note": (folder, dict.fromkeys(
                ("list", "verdict", "value"), self.ERROR.format("IsADirectoryError"))),
            "the note absent": (note.unlink, {"list": (["0 still to judge"], None)}),
            "the attempts absent": (attempts.unlink, {
                "value": (summary(1, minutes=FIVE, balance="15, saving", without="created 1"), None)})}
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


class Guide(Case):
    def test_g1_the_four_commands_of_the_guide_run_in_order(self):
        section = (guides.ROOT / "README.md").read_text(encoding="utf-8").split("\n## Judge and measure\n")[1].split("\n## ")[0]
        listed, judged, spent, worth = re.findall(r"^```sh\n(.*)\n```$", section, re.M)
        host = self.home()
        host.runs(2, ends="created")

        def typed(line):
            for name, value in {"<home>": host.home, "<revision>": host.version, "<owner/repo>": SLUG, "<code>": GONE}.items():
                line = line.replace(name, str(value))
            self.assertNotRegex(line, "[<>]")
            python, program, *more = shlex.split(line)
            self.assertEqual((python, program), ("python3", str(host.tool / "routine.py")))

            def act():
                routine._utc = pilot.at(2, "21:00")
                return routine.main(["routine.py", *more])
            return act
        judgments = {GONE: [stamp(), True]}
        self.does(host, typed(listed), [f"{GONE} - {pilot.FINDING}", "1 still to judge"])
        self.does(host, typed(judged), [f"{GONE} false"], entries(judgments))
        self.does(host, typed(spent), [f"{kind} {number}, was unknown" for kind, number in FIVE.items()],
                  entries(judgments, FIVE))
        self.does(host, typed(worth), summary(1, 1, minutes=FIVE, balance="15, saving", groups=[(1, "created 1", "none")]))
        # The list once more, by the program itself. `env` first, or the fixture takes this for a detector.
        program = subprocess.run(["env", sys.executable, str(host.tool / "routine.py"), "judge", str(host.home), *PAIR],
                                 capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
        self.assertEqual((program.returncode, program.stdout, program.stderr),
                         (0, f"{GONE} false {pilot.FINDING}\n0 still to judge\n", ""))
        self.assertEqual(cleaner.version(), host.version)  # nothing new in the program's folder

    def test_g3_the_lab_page_lists_this_file(self):
        found = subprocess.run(["grep", "-n", "-F", "python3 -m unittest discover -s tests -p test_value.py -v", "docs/lab.md"],
                               cwd=guides.ROOT, capture_output=True, text=True)
        self.assertEqual((found.returncode, len(found.stdout.splitlines())), (0, 1))


# What the owner may have said of a finding before the next run: nothing, a verdict alone, and one with each reason.
SAID = [None, ("true",), ("false",), ("false", "wrong detection"), ("true", "right, nothing to do"),
        ("true", "right, wrong fix"), ("true", "right, good fix")]


class Precedent(Case):
    def test_j9_a_run_at_report_is_the_same_after_any_judgment(self):
        looks = []
        for said in SAID:
            host = self.home()
            host.runs(2, ends="created")
            if said:
                host.good(host.owner("judge", said[0], GONE, *said[1:]))
            host.push({"README.md": pilot.WORSE})
            host.runs(3, ends="created")
            host.runs(4, ends="reused")
            look = host.look()
            self.assertEqual(look["files"].pop(f"<root>/home/{FILE}", None) is None, said is None)
            looks.append(json.loads(re.sub(r"\b[0-9a-f]{40}\b", "<commit>", json.dumps(look))))
            with self.subTest(said):
                self.assertEqual([text.count(pilot.FINDING) for _, text in look["notes"]["<version>"]], [1, 1, 1])
                self.same(looks[-1], looks[0])


class PrecedentProposal(propose.Base):
    CODE = code("src/a.py: bad")

    def test_j9_a_run_at_propose_is_the_same_after_any_judgment(self):
        logs = []
        for said in SAID:
            with self.subTest(said):
                home = self.home({"src/a.py": "bad abstain\n"})
                self.ends(home, "local_only", propose.SAID["local_only"], note=propose.NOTE, words=propose.ABSTAINED, tokens=True)
                if said:
                    self.assertEqual(typed(home, "judge", said[0], self.CODE, *said[1:])[0], 0)
                home.push({"src/a.py": "bad\n"})
                self.ends(home, "created", propose.CREATED, day=3, note=propose.NOTE, writes=propose.WRITES)
                self.ends(home, "reused", "a proposal of this cleaner is open: pull request 1", day=4, note=propose.NOTE,
                          tokens=True)
                logs.append(re.sub(r"\b[0-9a-f]{40}\b", "<object>", json.dumps(home.read()["log"])))
                self.assertEqual(logs[-1], logs[0])

    def test_j10_a_proposal_closed_without_a_merge_is_no_judgment_and_its_finding_stays_in_the_notes(self):
        home = self.home()
        self.ends(home, "created", propose.CREATED, note=propose.NOTE, writes=propose.WRITES)
        home.change(pulls=[home.read()["pulls"][0] | {"state": "closed"}])
        self.ends(home, "local_only", propose.proposal.REFUSED, day=3, note=propose.NOTE, tokens=True)
        self.assertFalse((home.home / "value").exists())
        self.assertEqual(typed(home, "judge", day=3), (0, [f"{self.CODE} - src/a.py: bad", "1 still to judge"], ""))
        self.assertIn("findings: 0 judged, 0 false, 1 still to judge", typed(home, "value", day=3)[1])


class ProposalMinutes(Case):
    """Reading and investigating a proposal is triage, undoing one is recovery."""
    SPENT = {"avoided": [40, 20], "setup": [8], "triage": [5, 7], "recovery": [3, 11], "upkeep": [2]}

    def test_the_balance_is_what_was_saved_less_all_four_costs(self):
        pair = {"cleaner": "docs-refs", "repo": "github.com/team/one"}
        records = [pair | {"id": f"{kind} {number}", "kind": kind, "minutes": spent}
                   for kind, all in self.SPENT.items() for number, spent in enumerate(all)]
        self.assertEqual(outcomes.summarize(**pair, observations=[], judgments=[], minutes=records, attempts=[])["minutes"], {
            "avoided": 60, "setup": 8, "triage": 12, "recovery": 14, "upkeep": 2, "saved": 24, "result": "saving"})
        host = self.home(broken=False)
        host.runs(2, ends="noop")
        total = {"setup": 8, "triage": 12, "recovery": 14, "upkeep": 2, "saved": 60}
        host.good(host.owner("minutes", *words(total)))
        self.does(host, host.owner("value"), summary(minutes=total, balance="24, saving", groups=[(1, "noop 1", "none")]))


if __name__ == "__main__":
    unittest.main()
