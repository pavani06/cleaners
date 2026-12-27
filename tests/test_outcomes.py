import copy
import json
import pathlib
import random
import sys
import unittest
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import outcomes  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
