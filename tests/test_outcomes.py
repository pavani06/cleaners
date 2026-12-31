import contextlib
import copy
import io
import json
import pathlib
import random
import sys
import unittest
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import outcomes  # noqa: E402
import routine  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
try:
    import test_value as values  # noqa: E402
except unittest.SkipTest:  # Python 3.11 has not what its homes need; only ReasonCommands uses them
    values = None

PAIR = {"cleaner": "docs-refs", "repo": "github.com/example/one"}
OTHER = PAIR | {"repo": "github.com/example/two"}
V1, V2 = "1" * 40, "2" * 40
AUDIT = {"on": False, "events": []}


def _audit(event, args):
    if AUDIT["on"]:
        AUDIT["events"].append(event)


sys.addaudithook(_audit)  # Python has no way to remove one, so the flag turns it on for one call


def seen(case, pair=PAIR):
    return pair | {"case": case}


def judge(number, false=False, case=None, pair=PAIR):
    return pair | {"case": case or f"c{number}", "ts": f"2026-12-01T10:{number:02}:00+00:00", "false": false}


def at(case, ts, false=False):
    return PAIR | {"case": case, "ts": ts, "false": false}


def spend(kind, minutes, id="t1", pair=PAIR):
    return pair | {"id": id, "kind": kind, "minutes": minutes}


def attempt(id, disposition="noop", level="shadow", version=V1, evidence=True, pair=PAIR):
    return pair | {"id": id, "level": level, "version": version, "disposition": disposition, "evidence": evidence}


def summary(observations=(), judgments=(), minutes=(), attempts=(), pair=PAIR):
    return outcomes.summarize(pair["cleaner"], pair["repo"], observations, judgments, minutes, attempts)


def judged(verdicts):
    """The findings part after one judgment per verdict, in order."""
    return summary([seen(f"c{n}") for n in range(len(verdicts))],
                   [judge(n, false) for n, false in enumerate(verdicts)])["findings"]


COSTS = [spend("setup", 8), spend("triage", 5), spend("recovery", 0), spend("upkeep", 2)]


class Findings(unittest.TestCase):
    def test_c01_five_sightings_count_once_and_targets_stay_separate(self):
        observations = [seen("a")] * 5 + [seen("a", OTHER), seen("b", OTHER)]
        judgments = [judge(1, True, "a", OTHER)]
        one, two = (summary(observations, judgments, pair=pair)["findings"] for pair in (PAIR, OTHER))
        self.assertEqual((one["pending"], one["judged"], one["false"]), (1, 0, 0))
        self.assertEqual((two["pending"], two["judged"], two["false"]), (1, 1, 1))

    def test_c01_a_revision_replaces_the_earlier_judgment_in_any_input_order(self):
        first, revised = judge(1, True, "a"), judge(2, False, "a")
        for judgments in ([first, revised], [revised, first], [first, first, revised]):
            with self.subTest(judgments):
                found = summary([seen("a")], judgments)["findings"]
                self.assertEqual((found["pending"], found["judged"], found["false"]), (0, 1, 0))

    def test_c01_a_revision_moves_its_case_to_the_time_of_the_revision(self):
        # Eleven cases, c2 and c3 false, and the oldest revised to false last: it enters the last ten and c1 leaves.
        observations = [seen(f"c{n}") for n in range(11)]
        judgments = [judge(n, n in (2, 3)) for n in range(11)]
        self.assertEqual(summary(observations, judgments)["findings"], {
            "pending": 0, "judged": 11, "false": 2, "last": {"judged": 10, "false": 2}, "goal": "met"})
        judgments.append(judge(30, True, "c0"))
        shuffled = random.Random(12).sample(judgments, len(judgments))
        for name, records in [("in order", judgments), ("reversed", judgments[::-1]), ("shuffled", shuffled),
                              ("repeated", shuffled + judgments)]:
            with self.subTest(name):
                self.assertEqual(summary(observations, records)["findings"], {
                    "pending": 0, "judged": 11, "false": 3, "last": {"judged": 10, "false": 3}, "goal": "missed"})

    def test_c01_contradictory_or_missing_identifiers_are_refused(self):
        no_case = {k: v for k, v in seen("a").items() if k != "case"}
        same_instant = judge(1, True, "a") | {"ts": "2026-12-01T07:01:00-03:00"}
        cases = {
            "missing case": (dict(observations=[no_case]), "exactly the fields"),
            "empty case": (dict(observations=[seen("")]), "case is missing or invalid"),
            "blank around case": (dict(observations=[seen("a ")]), "case is missing or invalid"),
            "null case": (dict(observations=[seen(None)]), "case is missing or invalid"),
            "bad repo": (dict(observations=[seen("a", PAIR | {"repo": "one"})]), "repo is missing or invalid"),
            "bad cleaner": (dict(observations=[seen("a", PAIR | {"cleaner": ""})]), "cleaner is missing or invalid"),
            "bad pair asked": (dict(pair=PAIR | {"repo": ""}), "cleaner or repo"),
            "time without offset": (dict(observations=[seen("a")], judgments=[judge(1, case="a") | {"ts": "2026-12-01"}]),
                                    "ts is missing or invalid"),
            "two verdicts at one instant": (dict(observations=[seen("a")], judgments=[judge(1, case="a"), same_instant]),
                                            "contradicts"),
            "judgment of an unseen case": (dict(judgments=[judge(1)]), "no observation"),
            "judgment of a case seen elsewhere": (dict(observations=[seen("a", OTHER)], judgments=[judge(1, case="a")]),
                                                  "no observation"),
            "attempt without id": (dict(attempts=[attempt("")]), "id is missing or invalid"),
            "one attempt, two results": (dict(attempts=[attempt("s1"), attempt("s1", "failed")]), "contradicts"),
        }
        for name, (records, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, reason):
                summary(**records)

    def test_c01_one_instant_written_with_two_offsets_is_one_judgment(self):
        utc = judge(1, True, "a")
        local = utc | {"ts": "2026-12-01T07:01:00-03:00"}
        for judgments in ([utc, local], [local, utc]):
            with self.subTest(judgments):
                found = summary([seen("a")], judgments)["findings"]
                self.assertEqual((found["pending"], found["judged"], found["false"]), (0, 1, 1))
                with self.assertRaisesRegex(ValueError, "contradicts"):
                    summary([seen("a")], [judgments[0], judgments[1] | {"false": False}])

    def test_c01_judgments_a_microsecond_apart_keep_their_order(self):
        # c0 is judged again just after c1, so c1 is the case that leaves the last ten.
        observations = [seen(f"c{n}") for n in range(11)]
        later = [judge(n, n in (2, 3)) for n in range(2, 11)]
        for first, second, third in [(".000001", ".000002", ".000003"), (".000003", ".00001", ".1"),
                                     (",000001", ",000002", ",000003"), (".0000010", ".000002000", ".000003")]:
            for clock, offset in [("10", "+00:00"), ("10", "Z"), ("07", "-03:00")]:
                close = [at(case, f"2026-12-01T{clock}:00:00{fraction}{offset}", false)
                         for case, fraction, false in [("c0", first, True), ("c1", second, False), ("c0", third, True)]]
                for judgments in (close + later, (close + later)[::-1]):
                    with self.subTest(judgments[0]["ts"], first=first):
                        self.assertEqual(summary(observations, judgments)["findings"], {
                            "pending": 0, "judged": 11, "false": 3, "last": {"judged": 10, "false": 3}, "goal": "missed"})

    def test_c01_one_instant_with_fractions_of_different_length_is_one_judgment(self):
        spellings = ["2026-12-01T10:00:00.1+00:00", "2026-12-01T10:00:00.100000Z", "2026-12-01T07:00:00,1000000-03:00"]
        self.assertEqual(summary([seen("a")], [at("a", ts, True) for ts in spellings])["findings"]["judged"], 1)
        for ts in spellings[1:]:
            with self.subTest(ts), self.assertRaisesRegex(ValueError, "judgment 2: contradicts"):
                summary([seen("a")], [at("a", spellings[0], True), at("a", ts, False)])

    def test_c01_a_time_that_python_would_cut_is_refused(self):
        exact = "judgment 1: ts has a fraction that cannot be kept exactly"
        # Cut to microseconds, these three are one instant and the revision of c0 is lost: goal met instead of missed.
        close = [at(case, f"2026-12-01T10:00:00.000000{digit}Z", false)
                 for case, digit, false in [("c0", 1, True), ("c1", 2, False), ("c0", 3, True)]]
        with self.subTest("eleven cases"), self.assertRaisesRegex(ValueError, f"^{exact}$"):
            summary([seen(f"c{n}") for n in range(11)], close + [judge(n, n in (2, 3)) for n in range(2, 11)])
        for ts in ("10:00:00.0000001+00:00", "10:00:00.0000001Z", "10:00:00,0000001+00:00", "07:00:00.1234567-03:00",
                   "10:00:00.12345600000001+00:00", "100000.1234567+0000", "10:00:00.123456x+00:00",
                   "10:00:00+00:00:00.0000001", "10:00:00-03:00:00,1234567", "10:00:00.5+01:00:00.1234567"):
            with self.subTest(ts), self.assertRaisesRegex(ValueError, f"^{exact}$"):
                summary([seen("a")], [at("a", f"2026-12-01T{ts}")])

    def test_c01_a_fraction_in_the_offset_counts_or_is_refused(self):
        # Python 3.11 and 3.12 drop the fraction of an offset below one second; later versions keep it.
        plain, shifted = "2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00+00:00:00.000001"
        judgments = [at("a", shifted, True), at("a", plain, False)]
        if datetime.fromisoformat(shifted) == datetime.fromisoformat(plain):
            with self.assertRaisesRegex(ValueError, "judgment 1: ts has a fraction"):
                summary([seen("a")], judgments)
        else:  # the shifted one is the earlier instant, so the plain one revises it
            self.assertEqual(summary([seen("a")], judgments)["findings"]["false"], 0)

    def test_c01_a_verdict_is_only_true_or_false(self):
        for value in (2, 1, 0, "false", None):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "judgment 1: false is missing or invalid"):
                summary([seen("a")], [judge(1, value, "a")])

    def test_c02_the_goal_needs_ten_judgments_and_at_most_two_false(self):
        cases = [([], 0, 0, "insufficient"), ([False] * 9, 9, 0, "insufficient"), ([True] * 9, 9, 9, "insufficient"),
                 ([False] * 8 + [True] * 2, 10, 2, "met"), ([False] * 7 + [True] * 3, 10, 3, "missed")]
        for verdicts, count, false, goal in cases:
            with self.subTest(count=count, false=false):
                self.assertEqual(judged(verdicts), {"pending": 0, "judged": count, "false": false,
                                                    "last": {"judged": count, "false": false}, "goal": goal})

    def test_c02_the_eleventh_judgment_pushes_out_the_first(self):
        self.assertEqual(judged([True] * 3 + [False] * 8),
                         {"pending": 0, "judged": 11, "false": 3, "last": {"judged": 10, "false": 2}, "goal": "met"})
        self.assertEqual(judged([False] * 8 + [True] * 3),
                         {"pending": 0, "judged": 11, "false": 3, "last": {"judged": 10, "false": 3}, "goal": "missed"})

    def test_c02_pending_findings_and_clean_runs_are_not_judgments(self):
        found = summary([seen(f"c{n}") for n in range(12)], [judge(n) for n in range(9)],
                        attempts=[attempt(f"s{n}") for n in range(20)])["findings"]
        self.assertEqual(found, {"pending": 3, "judged": 9, "false": 0, "last": {"judged": 9, "false": 0},
                                 "goal": "insufficient"})


class ExactInstants(unittest.TestCase):
    """P4: a judgment time is one exact instant on every Python, or it is refused before any score."""
    MISSED = {"pending": 0, "judged": 11, "false": 3, "last": {"judged": 10, "false": 3}, "goal": "missed"}
    MALFORMED = "ts is missing or invalid"
    CUT = "ts has a fraction that cannot be kept exactly"

    def history(self, first, second, third):
        """c0 false, c1 not false, c0 false again, then c2 to c10 with only c2 and c3 false."""
        return [at("c0", f"2026-12-01T{first}", True), at("c1", f"2026-12-01T{second}"),
                at("c0", f"2026-12-01T{third}", True), *(judge(n, n in (2, 3)) for n in range(2, 11))]

    def score(self, judgments):
        return summary([seen(f"c{n}") for n in range(11)], judgments)["findings"]

    def assert_refused(self, reason, ts, date="2026-12-01T"):
        with self.assertRaisesRegex(ValueError, f"^judgment 1: {reason}$") as caught:
            summary([seen("a")], [at("a", date + ts)])
        self.assertIsNone(caught.exception.__context__)

    def test_p4_ordered_instants_miss_the_goal_in_any_spelling_and_input_order(self):
        for times in [
                ("09:29:00Z", "09:30:10Z", "09:30:30Z"),
                ("09:29:00+00:00", "06:30:10-03:00", "15:00:30+05:30"),
                ("09:29:00.000Z", "09:30:10,0000000000Z", "09:30:30.00000000-00:00"),
                ("10:00:00Z", "10:00:00.000001Z", "10:00:00.0000020Z"),
                ("10:00:00+00:00:03", "10:00:00+00:00:02", "10:00:00+00:00:01"),
                ("09:00:00-01:00:00.000001", "09:00:00-01:00:00,000002", "09:00:00-01:00:00.0000030"),
                ("10:00:00.5+01:00:00.500003", "10:00:00.5+01:00:00.500002", "10:00:00.5+01:00:00.500001")]:
            records = self.history(*times)
            for name, judgments in [("in order", records), ("reversed", records[::-1]),
                                    ("shuffled", random.Random(4).sample(records, len(records)))]:
                with self.subTest(times, order=name):
                    self.assertEqual(self.score(judgments), self.MISSED)

    def test_p4_histories_that_pythons_read_differently_are_refused_before_scoring(self):
        for times, position in [
                (("10:00:00-00:00:00:000001", "10:00:00-00:00:00:000002", "10:00:00-00:00:00:000003"), 1),
                (("09:29:00Z", "09:30:10Z", "09:30.5Z"), 3),
                (("09:29:00Z", "09:30:10Z", "09:30,5+00:00"), 3),
                (("09:29:00Z", "09:30:10Z", "09.5Z"), 3)]:
            records = self.history(*times)
            for order, judgments, number in [("in order", records, position), ("reversed", records[::-1], 10)]:
                with (self.subTest(times, order=order),
                      self.assertRaisesRegex(ValueError, f"^judgment {number}: {self.MALFORMED}$")):
                    self.score(judgments)

    def test_p4_a_fraction_of_an_offset_under_a_second_counts_exactly_or_is_refused(self):
        records = self.history("10:00:00-00:00:00.000001", "10:00:00-00:00:00.000002", "10:00:00-00:00:00.000003")
        if sys.version_info >= (3, 13):
            self.assertEqual(self.score(records), self.MISSED)
            self.assertEqual(self.score(records[::-1]), self.MISSED)
        else:  # the runtime reads all three as one instant
            for judgments, number in [(records, 1), (records[::-1], 10)]:
                with self.assertRaisesRegex(ValueError, f"^judgment {number}: {self.CUT}$"):
                    self.score(judgments)

    def test_p4_forms_outside_the_grammar_are_refused(self):
        for ts in ("10:00Z", "10Z", "10:00.5Z", "10:00,5Z", "10:00.000030Z", "100000Z", "10:0000Z", "10:00:0Z",
                   "10:00:00", "10:00:00z", "10:00:00.Z", "10:00:00:5Z", "10:00:00 Z", " 10:00:00Z", "10:00:00Z\n",
                   "10:00:00+01", "10:00:00+0100", "10:00:00+01:0", "10:00:00+01:00:0", "10:00:00+01:00:00.",
                   "10:00:00+01:00.5", "10:00:00+01.5", "10:00:00+01:00:00:00", "10:00:00+01:00:00:5",
                   "10:00:00 +01:00", "10:00:00+01:00Z", "10:00:00+-1:00", "10:00:00\u221201:00", "1\u0660:00:00Z",
                   "24:00:00Z", "10:60:00Z", "10:00:60Z", "10:00:00+24:00", "10:00:00+01:60", "10:00:00+01:00:60"):
            with self.subTest(ts):
                self.assert_refused(self.MALFORMED, ts)
        for date in ("2026-12-01 ", "2026-12-01t", "2026-12-01", "20261201T", "2026-1201T", "2026-335T", "2026-W49-2T",
                     "26-12-01T", "+2026-12-01T", "2026-02-29T", "2026-13-01T", "2026-12-32T", "0000-12-01T"):
            with self.subTest(date):
                self.assert_refused(self.MALFORMED, "10:00:00Z", date)
        for ts in (None, 0, b"2026-12-01T10:00:00Z", datetime(2026, 12, 1), ""):
            with self.subTest(ts), self.assertRaisesRegex(ValueError, f"^judgment 1: {self.MALFORMED}$"):
                summary([seen("a")], [at("a", ts)])

    def test_p4_only_a_real_time_with_digits_that_would_be_lost_is_refused_for_its_fraction(self):
        for ts in ("2026-12-01T10:00:00.0000001Z", "2026-12-01T10:00:00,1234567-03:00", "2028-02-29T23:59:59.1234567Z",
                   "2026-12-01T10:00:00.0000000+01:00:00.0000001", "2026-12-01T10:00:00.1234567+23:59:59.5",
                   "20261201T100000,1234567Z", "2026-12-01T10:00:00+010000.1234567", "2026-12-01T10:00:00.000000xZ"):
            with self.subTest(ts):
                self.assert_refused(self.CUT, ts, "")
        for ts in (
                # no real date
                "2026-13-01T10:00:00.1234567Z", "2026-02-29T10:00:00.1234567Z", "0000-12-01T10:00:00.1234567Z",
                "2026-12-32T10:00:00+01:00:00.1234567", "2026-1201T10:00:00.1234567Z", "26-12-01T10:00:00.1234567Z",
                # no real clock
                "2026-12-01T10:00:0000001Z", "2026-12-01T10:00:00:1234567Z", "2026-12-01T10:0000.1234567Z",
                "2026-12-01T10:00.1234567Z", "2026-12-01T10.1234567Z", "2026-12-01T24:00:00.1234567Z",
                "2026-12-01T10:60:00.1234567Z", "2026-12-01T10:00:60.1234567Z", "2026-12-01 10:00:00.1234567Z",
                "2026-12-01T10:00:00.12345x7Z",
                # no real zone
                "2026-12-01T10:00:00.000000z", "2026-12-01T10:00:00.1234567z", "2026-12-01T10:00:00.1234567",
                "2026-12-01T10:00:00.1234567Zx", "2026-12-01T10:00:00.1234567+1:00", "2026-12-01T10:00:00.1234567+24:00",
                "2026-12-01T10:00:00.1234567+01:60", "2026-12-01T10:00:00.1234567+01:00x",
                "2026-12-01T10:00:00+01:00.1234567", "2026-12-01T10:00:00+01:00:0000001",
                "2026-12-01T10:00:00+01:00:00:1234567", "2026-12-01T10:00:00+01:00:60.1234567",
                "2026-12-01T10:00:00+01:00:00.123456x", "2026-12-01T10:00:00+01:00:00.1234567Z",
                # no time at all
                "hello.1234567 there", "hello.1234567Z", ".1234567", "10:00:00.1234567Z", "2026-12-01.1234567Z",
                # nothing would be lost
                "20261201T100000.1234560Z", "2026-12-01T100000.123456Z"):
            with self.subTest(ts):
                self.assert_refused(self.MALFORMED, ts, "")
        for ts in ("2026-12-01T10:00:00.000000Z", "2026-12-01T10:00:00.1234560+01:00:00.1234560"):
            with self.subTest(ts):
                self.assertEqual(summary([seen("a")], [at("a", ts)])["findings"]["judged"], 1)

    def test_p4_text_that_python_cannot_read_is_not_blamed_on_its_fraction(self):
        # fromisoformat skips other text after the sixth digit of a clock, but reads no text with half a surrogate pair.
        for mark, digits, zone in [(".", "000000", "Z"), (",", "000000", "Z"), (".", "123456", "+00:00"),
                                   (",", "1234567", "-03:00"), (".", "0000000", "+01:00:00.1234567")]:
            clock = f"10:00:00{mark}{digits}"
            for half in ("\ud800", "\udbff", "\udc00", "\udc80", "\udfff", "\ud83d\ude00"):
                for text in (half, f"x{half}", f"{half}x", f"1 {half}\U0001f600", half * 2):
                    with self.subTest(clock=clock, text=text, zone=zone):
                        self.assert_refused(self.MALFORMED, clock + text + zone)
            for text in ("x", "\ud7ff", "\ue000", "\U0001f600", "\U0010ffff", "\0", "\n"):
                with self.subTest(clock=clock, text=text, zone=zone):
                    self.assert_refused(self.CUT, clock + text + zone)

    def test_p4_an_instant_outside_the_utc_calendar_is_refused_and_its_neighbor_counts(self):
        for outside, inside in [("0001-01-01T00:59:59.999999+01:00", "0001-01-01T01:00:00+01:00"),
                                ("9999-12-31T23:00:00-01:00", "9999-12-31T22:59:59.999999-01:00")]:
            with self.subTest(outside):
                self.assert_refused(self.MALFORMED, outside, "")
                self.assertEqual(summary([seen("a")], [at("a", inside)])["findings"]["judged"], 1)

    def test_p4_supported_forms_at_their_limits_are_the_same_instant(self):
        same = ["2028-02-29T00:00:00Z", "2028-02-28T00:00:01-23:59:59", "2028-02-29T23:59:59+23:59:59",
                "2028-02-29T00:00:00.000000000-00:00", "2028-02-29T01:00:00,25+01:00:00.250000000"]
        for ts in same[1:]:
            with self.subTest(ts):
                self.assertEqual(summary([seen("a")], [at("a", same[0]), at("a", ts)])["findings"]["judged"], 1)
                with self.assertRaisesRegex(ValueError, "^judgment 2: contradicts"):
                    summary([seen("a")], [at("a", same[0]), at("a", ts, True)])

    def test_p4_cases_tied_at_one_instant_keep_the_input_order(self):
        # Of the two tied oldest cases, the one given first leaves the last ten.
        later = [judge(n, n in (2, 3)) for n in range(2, 11)]
        for one, two in [("10:00:00Z", "10:00:00Z"), ("10:00:00.10Z", "07:00:00,1000000-03:00"),
                         ("10:00:00Z", "11:00:01.5+01:00:01.5")]:
            c0, c1 = at("c0", f"2026-12-01T{one}", True), at("c1", f"2026-12-01T{two}")
            for tied, false, goal in [([c0, c1], 2, "met"), ([c1, c0], 3, "missed")]:
                for judgments in (tied + later, later[::-1] + tied):
                    with self.subTest(judgments[0]["ts"], two=two, goal=goal):
                        self.assertEqual(self.score(judgments), self.MISSED | {
                            "last": {"judged": 10, "false": false}, "goal": goal})


class Minutes(unittest.TestCase):
    def test_c03_saved_minutes(self):
        self.assertEqual(summary(minutes=[spend("avoided", 30), *COSTS])["minutes"],
                         {"avoided": 30, "setup": 8, "triage": 5, "recovery": 0, "upkeep": 2, "saved": 15,
                          "result": "saving"})
        for avoided, saved in [(15, 0), (5, -10)]:
            with self.subTest(avoided):
                got = summary(minutes=[spend("avoided", avoided), *COSTS])["minutes"]
                self.assertEqual((got["saved"], got["result"]), (saved, "no saving"))

    def test_c03_a_missing_or_unknown_input_makes_the_saving_unknown(self):
        full = [spend("avoided", 30), *COSTS]
        for index, record in enumerate(full):
            for change, records in [("missing", full[:index] + full[index + 1:]),
                                    ("unknown", full[:index] + [record | {"minutes": None}] + full[index + 1:])]:
                with self.subTest(kind=record["kind"], change=change):
                    got = summary(minutes=records)["minutes"]
                    self.assertEqual((got[record["kind"]], got["saved"], got["result"]), (None, None, "unknown"))

    def test_c03_a_rerun_earns_no_second_credit_and_setup_counts_once(self):
        records = [spend("avoided", 30), *COSTS]
        self.assertEqual(summary(minutes=records * 3)["minutes"]["saved"], 15)
        self.assertEqual(summary(minutes=records + [spend("setup", 8, pair=OTHER)])["minutes"]["saved"], 15)
        self.assertEqual(summary(minutes=records + [spend("avoided", 10, "t2")])["minutes"]["saved"], 25)
        for extra in (spend("avoided", 31), spend("setup", 8, "t2")):
            with self.subTest(extra), self.assertRaisesRegex(ValueError, "contradicts"):
                summary(minutes=records + [extra])

    def test_c03_only_whole_minutes_from_zero_up(self):
        for value in (-1, True, 1.5, float("nan"), "30"):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "minutes is missing or invalid"):
                summary(minutes=[spend("avoided", value)])


class History(unittest.TestCase):
    def test_c04_only_identified_successes_support_a_level(self):
        attempts = [attempt("s1"), attempt("s1"), attempt("s2", "local_only"), attempt("s3", "blocked"),
                    attempt("s4", "failed"), attempt("s5", "failed", evidence=False), attempt("s6", "uncertain"),
                    attempt("s7", evidence=False)]
        self.assertEqual(summary(attempts=attempts)["history"], [
            {"level": "shadow", "version": V1, "attempts": 7, "supporting": {"noop": 1, "local_only": 1},
             "excluded": {"blocked": 1, "failed": 2, "uncertain": 1, "unidentifiable": 1}}])

    def test_c04_evidence_needs_a_commit_and_a_repo_with_its_host(self):
        local = PAIR | {"repo": "local/one"}
        for record in (attempt("s1", version="unknown"), attempt("s1", version=V1 + "-dirty"), attempt("s1", pair=local)):
            with self.subTest(record):
                group, = summary(attempts=[record], pair=record)["history"]
                self.assertEqual((group["attempts"], group["supporting"], group["excluded"]),
                                 (1, {}, {"unidentifiable": 1}))

    def test_c04_evidence_is_only_true_or_false(self):
        for value in ("false", "true", 1, 0, None):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "attempt 1: evidence is missing or invalid"):
                summary(attempts=[attempt("s1", evidence=value)])

    def test_c04_targets_levels_and_versions_are_never_pooled(self):
        attempts = [attempt("s1"), attempt("s2", version=V2), attempt("s3", "created", "report", V2),
                    attempt("s4", "reused", "report", V2), attempt("s1", pair=OTHER), attempt("s2", pair=OTHER)]
        self.assertEqual(
            [(g["level"], g["version"], g["attempts"], g["supporting"]) for g in summary(attempts=attempts)["history"]],
            [("shadow", V1, 1, {"noop": 1}), ("shadow", V2, 1, {"noop": 1}),
             ("report", V2, 2, {"created": 1, "reused": 1})])
        self.assertEqual([g["attempts"] for g in summary(attempts=attempts, pair=OTHER)["history"]], [2])


class Credit(unittest.TestCase):
    """Table C of the record of item 2.4, on given slots: what an attempt counts as, and whether a person settled its slot."""
    GIVEN = {  # {row: [(state, hold, resolution, known_by, level, what it counts as, by a person), ...]}
        "C1 held": [(state, True, None, None, "report", "uncertain", False) for state in ("interrupted", "uncertain", "running")],
        "C2 interrupted, then confirmed by a read": [
            ("interrupted", False, "created", known, "report", "confirmed", False) for known in ("reply", "text")],
        "C3 created at once, named by the reply": [("created", False, None, "reply", "report", "created", False)],
        "C4 uncertain, then a read, named by the reply": [("uncertain", False, "created", "reply", "report", "created", False)],
        "C5 C6 created, named by no reply": [("created", False, None, "text", "report", "unnamed", False),
                                             ("uncertain", False, "created", "text", "report", "unnamed", False)],
        "C8 a person says an end that would support": [
            (state, False, end, "person", "report", "resolved", True)
            for end in ("noop", "local_only", "created", "reused") for state in ("interrupted", "uncertain")],
        "C9 a person acknowledges": [
            (state, False, end, "person", "report", end, True)
            for state, end in (("interrupted", "failed"), ("interrupted", "blocked"), ("failed", "failed"),
                               ("blocked", "blocked"))],
        "C10 at shadow, a person says a report": [
            ("interrupted", False, end, "person", "shadow", "uncertain", True) for end in ("created", "reused")],
        "C10 created, with nothing on how it was known": [("created", False, None, None, "report", "unnamed", False)],
        "C10 resolved, with nothing on how it was known": [
            ("interrupted", False, "created", None, "report", "resolved", True)],
        "any other counts as its own end": [
            (end, False, None, None, level, end, False) for end, level in (
                ("noop", "report"), ("reused", "report"), ("local_only", "shadow"), ("blocked", "report"), ("failed", "report"))]}

    def test_c1_to_c10_an_end_counts_as_support_only_when_the_run_itself_reached_it(self):
        for row, slots in self.GIVEN.items():
            for state, hold, resolution, known_by, level, word, person in slots:
                with self.subTest(row, state=state, resolution=resolution, known_by=known_by):
                    slot = {"state": state, "hold": hold, "resolution": resolution, "known_by": known_by}
                    self.assertEqual((outcomes.counts_as(slot, level), outcomes.by_person(slot)), (word, person))
                    group, = summary(attempts=[attempt("s1", word, level)])["history"]
                    self.assertEqual((group["supporting"], group["excluded"]),
                                     ({word: 1}, {}) if word in ("noop", "local_only", "created", "reused") else ({}, {word: 1}))

    def test_c7_an_unnamed_issue_and_then_a_named_one(self):
        ends = [outcomes.counts_as({"state": "created", "hold": False, "resolution": None, "known_by": known}, "report")
                for known in ("text", "reply")]
        group, = summary(attempts=[attempt(f"s{number}", end, "report") for number, end in enumerate(ends)])["history"]
        self.assertEqual((group["supporting"], group["excluded"]), ({"created": 1}, {"unnamed": 1}))


class Privacy(unittest.TestCase):
    SECRET = "private-Zq7"

    def test_c05_the_summary_holds_no_private_content(self):
        pair = {"cleaner": "zq7-cleaner", "repo": f"github.com/{self.SECRET}/{self.SECRET}"}
        got = summary([seen(self.SECRET, pair)], [judge(1, case=self.SECRET, pair=pair)],
                      [spend("avoided", 30, self.SECRET, pair)], [attempt(self.SECRET, pair=pair)], pair)
        self.assertEqual(got, {
            "findings": {"pending": 0, "judged": 1, "false": 0, "last": {"judged": 1, "false": 0}, "goal": "insufficient"},
            "minutes": {"avoided": 30, "setup": None, "triage": None, "recovery": None, "upkeep": None, "saved": None,
                        "result": "unknown"},
            "history": [{"level": "shadow", "version": V1, "attempts": 1, "supporting": {"noop": 1}, "excluded": {}}]})
        self.assertNotIn("zq7", json.dumps(got).lower())

    def test_c05_private_content_in_a_wrong_place_is_refused_and_not_quoted(self):
        records = [dict(observations=[seen("a") | {self.SECRET: "x"}]), dict(observations=[seen("a") | {"text": self.SECRET}]),
                   dict(observations=[self.SECRET]), dict(judgments=[judge(1, case=self.SECRET)]),
                   dict(judgments=[judge(1) | {"ts": self.SECRET}]), dict(minutes=[spend(self.SECRET, 1)]),
                   dict(attempts=[attempt("s1", self.SECRET)]), dict(attempts=[attempt("s1", level=self.SECRET)]),
                   dict(attempts=[attempt("s1", version=self.SECRET)]), dict(pair=PAIR | {"repo": self.SECRET})]
        for record in records:
            with self.subTest(record), self.assertRaises(ValueError) as caught:
                summary(**record)
            self.assertNotIn(self.SECRET, str(caught.exception))
            self.assertIsNone(caught.exception.__context__)

    def test_c05_measuring_touches_no_file_network_or_input(self):
        records = [[seen("a")], [judge(1, case="a")], [spend("avoided", 30), *COSTS], [attempt("s1")]]
        before = copy.deepcopy(records)
        AUDIT["events"].clear()
        AUDIT["on"] = True
        try:
            summary(*records)
            measured = list(AUDIT["events"])
            (ROOT / "schema" / "example.ledger.jsonl").read_bytes()  # the hook does see a file being opened
        finally:
            AUDIT["on"] = False
        self.assertEqual(measured, [])
        self.assertIn("open", AUDIT["events"])
        self.assertEqual(records, before)


WRONG, NOTHING, OTHER_FIX, GOOD = "wrong detection", "right, nothing to do", "right, wrong fix", "right, good fix"
REASONS = [(WRONG, True), (NOTHING, False), (OTHER_FIX, False), (GOOD, False)]  # each with whether the finding is false


class ReasonRecords(unittest.TestCase):
    """J on the records that summarize takes."""

    def test_j2_j3_a_reason_only_with_its_verdict_and_only_in_a_judgment(self):
        for reason in [reason for reason, _ in REASONS] + ["Wrong detection", "wrong", "", None, True, [WRONG]]:
            for false in (True, False):
                with self.subTest(reason=reason, false=false):
                    records = [seen("a")], [judge(1, false, "a") | {"reason": reason}]
                    if (reason, false) in REASONS:
                        self.assertEqual(summary(*records)["findings"], judged([false]))
                    else:
                        with self.assertRaisesRegex(ValueError, "^judgment 1: reason is invalid or belongs to the other"):
                            summary(*records)
        for records in (dict(observations=[seen("a") | {"reason": GOOD}]), dict(minutes=[spend("setup", 1) | {"reason": GOOD}]),
                        dict(attempts=[attempt("s1") | {"reason": GOOD}])):
            with self.subTest(records):
                with self.assertRaises(Exception) as caught:
                    summary(**records)
                self.assertRegex(repr(caught.exception), "^ValueError.*exactly the fields")

    def test_j7_the_count_is_the_same_with_and_without_reasons(self):
        for wrong, goal in ((2, "met"), (3, "missed")):
            observations = [seen(f"c{n}") for n in range(12)]
            plain = [judge(n, n < wrong) for n in range(10)] + [judge(20, True, "c9"), judge(21, False, "c9")]
            reasons = [record | {"reason": WRONG if record["false"] else REASONS[1 + n % 3][0]} for n, record in enumerate(plain)]
            got = summary(observations, plain)
            self.assertEqual((got["findings"]["pending"], got["findings"]["false"], got["findings"]["goal"]), (2, wrong, goal))
            for records in (reasons, plain[:5] + reasons[5:]):
                self.assertEqual(summary(observations, records), got)


@unittest.skipUnless(values, "the home of the clock needs Python 3.12")
class ReasonCommands(values.Case if values else unittest.TestCase):
    """J on the owner's commands, given as typed."""

    def seen(self):
        """A home whose pair has one finding."""
        host = self.home()
        host.runs(2, ends="created")
        return host

    def lists(self, host, said, left=0):
        self.does(host, host.owner("judge"), [f"{values.GONE} {said} {values.pilot.FINDING}", f"{left} still to judge"])

    def test_j1_a_judgment_without_a_reason_is_as_it_was(self):
        host = self.seen()
        for minute, verdict, was in ((0, "false", ""), (1, "true", ", was false")):
            clock = f"21:0{minute}"
            self.does(host, host.owner("judge", verdict, values.GONE, clock=clock), [f"{values.GONE} {verdict}{was}"],
                      values.entries({values.GONE: [values.stamp(clock=clock), verdict == "false"]}))
            self.lists(host, verdict)

    def test_j2_j4_each_reason_is_saved_whole_and_a_later_judgment_replaces_it_whole(self):
        host, was = self.seen(), ""
        for minute, (reason, false) in enumerate(REASONS):
            verdict = "false" if false else "true"
            for more, clock in (((reason,), f"21:{minute}0"), ((), f"21:{minute}1"), ((reason,), f"21:{minute}2")):
                with self.subTest(more, clock=clock):
                    said = " ".join([verdict, *(f"({one})" for one in more)])
                    self.does(host, host.owner("judge", verdict, values.GONE, *more, clock=clock), [f"{values.GONE} {said}{was}"],
                              values.entries({values.GONE: [values.stamp(clock=clock), false, *more]}))
                    self.lists(host, said)
                    was = f", was {said}"

    def test_j3_any_other_reason_is_refused_and_nothing_is_saved(self):
        host = self.seen()
        for there in (False, True):
            if there:
                host.good(host.owner("judge", "true", values.GONE, NOTHING))
            for reason, false in REASONS:
                with self.subTest(reason, there=there):
                    self.refuses(host, host.owner("judge", "true" if false else "false", values.GONE, reason),
                                 routine.OTHER_VERDICT)
            for wrong in (("Wrong detection",), ("wrong",), ("",), ("right,nothing to do",), ("right, good fix ",),
                          ("wrong", "detection"), (WRONG, WRONG)):
                for verdict in ("true", "false"):
                    with self.subTest(wrong, there=there, verdict=verdict):
                        self.usage(host, host.owner("judge", verdict, values.GONE, *wrong))
            self.lists(host, f"true ({NOTHING})" if there else "-", 1 - there)

    def test_j3_a_file_with_a_reason_that_no_command_writes_is_refused_and_left(self):
        host = self.seen()
        host.good(host.owner("judge", "true", values.GONE, GOOD))
        for more in ((WRONG,), ("lunch",), (None,), ([GOOD],), (GOOD, GOOD)):
            (host.home / values.FILE).write_text(json.dumps(values.entries({values.GONE: [values.stamp(), False, *more]})))
            for number, act in enumerate(host.four(values.GONE)):
                with self.subTest(more, command=number):
                    self.refuses(host, act, routine.NO_ENTRIES)

    def test_j3_a_call_in_python_takes_one_reason_and_no_empty_one(self):
        host = self.seen()
        host.good(host.owner("judge", "false", values.GONE, WRONG))
        kept = (host.home / values.FILE).read_bytes()
        for more, error in (((OTHER_FIX, GOOD), TypeError), ((GOOD, GOOD), TypeError), (("",), routine.Refused)):
            with self.subTest(more), values.mock.patch.object(routine, "_pair", wraps=routine._pair) as reads:
                with self.assertRaises(error):
                    routine.judge(host.home, *values.PAIR, values.pilot.at(2, "21:05"), "true", values.GONE, *more)
                reads.assert_not_called()  # it is the first to read
            self.assertEqual((host.home / values.FILE).read_bytes(), kept)

    def test_j5_a_finding_judged_under_two_revisions_has_the_later_judgment(self):
        home = values.propose.Home({"src/a.py": "bad\n"})
        self.addCleanup(home.close)
        code, first = values.code("src/a.py: bad"), home.revision
        home.run(2)
        self.assertEqual(values.typed(home, "judge", "false", code, WRONG), (0, [f"{code} false ({WRONG})"], ""))
        with contextlib.redirect_stdout(io.StringIO()):
            routine.clock_remove(home.home, home.folder / "units", home.id, values.pilot.at(2, "22:00"))
        home.another()
        home.install(day=2)
        home.run(3)
        self.assertNotEqual(home.revision, first)
        self.assertTrue(list((home.tool / "runs").glob("*.txt")))  # it was found under the second one too
        self.assertEqual(values.typed(home, "judge", "true", code, OTHER_FIX, day=3),
                         (0, [f"{code} true ({OTHER_FIX}), was false ({WRONG})"], ""))
        self.assertEqual(values.typed(home, "judge", day=3),
                         (0, [f"{code} true ({OTHER_FIX}) src/a.py: bad", "0 still to judge"], ""))
        self.assertEqual(json.loads((home.home / "value/look,team,one.json").read_text()),
                         values.entries({code: [values.stamp(3), False, OTHER_FIX]}))

    def test_j6_the_same_line_in_another_repository_has_its_own_judgment(self):
        host, other = self.seen(), ("team/two", "docs-refs")
        host.runs(2, ends="created", id=host.beside(other[0], {"README.md": values.pilot.BROKEN}))
        self.does(host, host.owner("judge", "true", values.GONE, GOOD), [f"{values.GONE} true ({GOOD})"],
                  values.entries({values.GONE: [values.stamp(), False, GOOD]}))
        self.does(host, host.owner("judge", pair=other), [f"{values.GONE} - {values.pilot.FINDING}", "1 still to judge"])
        self.does(host, host.owner("judge", "false", values.GONE, WRONG, pair=other), [f"{values.GONE} false ({WRONG})"],
                  values.entries({values.GONE: [values.stamp(), True, WRONG]}), file="value/docs-refs,team,two.json")
        self.lists(host, f"true ({GOOD})")

    def test_j6_the_same_line_from_another_cleaner_has_its_own_judgment(self):
        home = values.propose.Home({"src/a.py": "bad\n"}, names=("wide",))
        self.addCleanup(home.close)
        home.run(2)
        home.push({}, home.rules() + home.rules(name="wide").partition("allow")[2].partition("\n")[2])
        home.pin()
        home.install(name="wide")
        home.credential("token-of-wide", name="wide")
        home.run(2)
        code = values.code("src/a.py: bad")
        values.typed(home, "judge", "true", code, GOOD)
        self.assertEqual(values.typed(home, "judge", name="wide"), (0, [f"{code} - src/a.py: bad", "1 still to judge"], ""))
        values.typed(home, "judge", "false", code, WRONG, name="wide")
        for name, said in (("look", f"true ({GOOD})"), ("wide", f"false ({WRONG})")):
            self.assertEqual(values.typed(home, "judge", name=name),
                             (0, [f"{code} {said} src/a.py: bad", "0 still to judge"], ""))

    def test_j7_the_summary_shows_nothing_of_a_reason(self):
        host = self.seen()
        for reason, false in REASONS:
            for more in ((), (reason,)):
                with self.subTest(more, false=false):
                    host.good(host.owner("judge", "false" if false else "true", values.GONE, *more))
                    self.does(host, host.owner("value"), values.summary(1, int(false), groups=[(1, "created 1", "none")]))

    def test_j8_a_cut_at_each_call_leaves_the_earlier_judgment_or_the_new_one_whole(self):
        class Judging(values.Recording):
            def __init__(self):
                super().__init__("judge", True)
                self.host.good(self.host.owner("judge", "false", values.GONE, WRONG, clock="20:00"))
                self.kept, self.typed = self.file.read_bytes(), (*self.typed, GOOD)
        hows, name = (OSError, FileNotFoundError, values.KILL), f"<root>/home/{values.FILE}"
        old = values.entries({values.GONE: [values.stamp(clock="20:00"), True, WRONG]}, values.FIVE)
        new = values.entries({values.GONE: [values.stamp(clock="21:00"), False, GOOD]}, values.FIVE)
        again = values.entries({values.GONE: [values.stamp(clock="21:05"), False, GOOD]}, values.FIVE)
        said = f"{values.GONE} true ({GOOD}), was "
        calls, whole, trials = values.sweeping.sweep(Judging, hows)
        seen = set()
        for number, how, (first, second) in [(None, None, whole), *trials]:
            with self.subTest(call=how and calls[number][0], how=how):
                kept = json.loads(first["files"][name][1])
                self.assertIn(kept, (old, new))
                done = kept == new
                seen.add((how, done))
                if how != values.KILL:
                    self.assertIn(first["exit"], [["returned", 1], *[["returned", 0]] * done])
                self.assertEqual((second["exit"], second["out"], json.loads(second["files"][name][1])),
                                 (["returned", 0], [said + (f"true ({GOOD})" if done else f"false ({WRONG})")], again))
        self.assertEqual(seen, {(None, True), *((how, done) for how in hows for done in (False, True))})


if __name__ == "__main__":
    unittest.main()
