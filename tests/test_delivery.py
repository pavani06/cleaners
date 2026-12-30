import base64
import copy
import http.client
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
from contextlib import ExitStack
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_cleaner import PASSES, RULES, Base  # noqa: E402
import cleaner  # noqa: E402
import delivery  # noqa: E402
import proposal  # noqa: E402
import routine  # noqa: E402

try:
    import test_sweep as sweeps  # noqa: E402
except unittest.SkipTest:  # Python 3.11 cannot name each call; only ProposalSweep needs it
    sweeps = None

REPO = "/repos/team/project"
URL = "https://github.com/team/project/issues/"
NOTE = "Maintenance\nDone when: links work."
FINDINGS = "README.md:2: missing\n``` @someone\n"
BODY = f"{NOTE}\n\nThe cleaner `look` found 2:\n\n    README.md:2: missing\n    ``` @someone"
LISTS = [("GET", f"{REPO}/commits"), ("GET", f"{REPO}/issues")]
CREATES = [*LISTS, ("GET", REPO), ("GET", f"{REPO}/labels/maintenance"), ("POST", f"{REPO}/issues")]


def remote_issue(number, title="Cleaner look: findings", body=BODY, labels=("maintenance",), state="open"):
    """An issue of team/project with the fields GitHub gives for its state and place."""
    api = "https://api.github.com" + REPO
    return {"id": 1000 + number, "node_id": f"I_{number}", "number": number, "title": title, "body": body, "state": state,
            "labels": [{"name": name} for name in labels],
            "url": f"{api}/issues/{number}", "repository_url": api, "html_url": f"{URL}{number}"}


class FakeGitHub:
    """A destination with its own state. It stands in for http.client's connection, so cleaner.github really runs."""

    def __init__(self, tip):
        self.tip, self.push = tip, True
        self.labels = {"maintenance": {"name": "maintenance", "archived_at": None}}
        self.issues, self.requests = [], []
        self.on_post = None  # None, what goes wrong with a creation, or (number stored, changes to a reply that names #1)

    def __call__(self, host, timeout):
        assert host == "api.github.com", host
        return self

    def close(self):
        pass

    def request(self, method, path, body, headers):
        url = urlsplit(path)
        self.requests.append((method, url.path))
        self.answer = self.reply(method, url.path, parse_qs(url.query), json.loads(body) if body else None)

    def getresponse(self):
        status, data = self.answer
        if status is None:
            raise TimeoutError("no reply")
        return mock.Mock(status=status, read=lambda: json.dumps(data).encode())

    def add(self, title, body, labels=()):
        self.issues.append(remote_issue(len(self.issues) + 1, title, body, labels))
        return self.issues[-1]

    def reply(self, method, path, query, payload):
        if method == "POST" and path == f"{REPO}/issues":
            if self.on_post == "never arrives":
                return None, None
            labels = [] if self.on_post == "drops label" else payload.get("labels", [])
            made = self.add(payload["title"], payload["body"], labels)
            if isinstance(self.on_post, tuple):
                number, changes = self.on_post
                self.issues[:] = [remote_issue(number, payload["title"], payload["body"], labels)]
                return 201, [] if changes is None else made | changes
            # The reply below still claims the exact issue #1, whatever is stored.
            if self.on_post == "interrupted":
                raise KeyboardInterrupt
            if self.on_post == "stores nothing":
                self.issues.clear()
            elif self.on_post == "stores other text":
                self.issues[:] = [dict(made, body="Something else")]
            elif self.on_post == "stores no label":
                self.issues[:] = [dict(made, labels=[])]
            elif self.on_post == "stores another number":
                self.issues[:] = [remote_issue(7, payload["title"], payload["body"], labels)]
            faults = {"lost reply": (None, None), "server error": (502, {}), "no number": (201, {})}
            return faults.get(self.on_post, (201, made))
        if method != "GET":
            return 405, {}
        if path == f"{REPO}/commits":
            return 200, [{"sha": self.tip}]
        if path == f"{REPO}/issues":
            page, listed = int(query["page"][0]), [i for i in self.issues if i["state"] == query["state"][0]]
            return 200, listed[::-1][(page - 1) * 100:page * 100]
        if path == REPO:
            return 200, {"permissions": {"push": self.push}}
        label = self.labels.get(path.removeprefix(f"{REPO}/labels/"))
        return (200, label) if label else (404, {})


class Delivery(Base):
    def setUp(self):
        super().setUp()
        self.git("remote", "add", "origin", "git@github.com:team/project.git")
        self.make("look", PASSES + "print(open('README.md').read(), end='')")
        self.hub = FakeGitHub(None)
        self.configure()
        for patch in (mock.patch.dict(os.environ, GH_TOKEN="test-token", GITHUB_TOKEN=""),
                      mock.patch("http.client.HTTPSConnection", self.hub)):
            patch.start()
            self.addCleanup(patch.stop)

    def configure(self, findings=FINDINGS, level="report", extra=None):
        """Commit the target's rules and README, and make that commit the default branch tip."""
        if extra is None:
            extra = f'outputs = {{ issue = 1, label = 1 }}\nissue_note = """{NOTE}"""\nissue_label = "maintenance"\n'
        self.add({".cleaners.toml": RULES.format(name="look", level=level, never="[]") + extra, "README.md": findings})
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x", "--allow-empty")
        self.hub.tip = self.git("rev-parse", "HEAD").strip()

    def deliver(self, save=None):
        """Run the real command once. save, if given, gets the report before it counts as saved. Returns the run's receipt.

        self.called counts the calls to record, self.sent holds what it saved, and hub.requests every request.
        """
        self.called, self.sent, self.hub.requests, urls = 0, [], [], []
        self.label = None  # the label the rule asked open_issue for

        def record(expected):
            self.called += 1
            if save:
                save(expected)
            self.sent.append(expected)

        def spy(*args):
            self.label = args[-1].get("issue_label")
            url, is_new = publish(*args)
            urls.append(url)
            return url, is_new

        publish, before = cleaner.open_issue, len(self.ledger())
        self.transport = delivery.recording(cleaner.github, record)
        with mock.patch.object(cleaner, "open_issue", spy), mock.patch.object(cleaner, "github", self.transport):
            self.code, self.out = self.call("run", self.repo)
        entry, = self.ledger()[before:]
        self.url = urls[0] if urls else None
        return delivery.settle(entry, self.transport.transmission, self.url, simulated=True, read=self.transport.read,
                               label=self.label)

    def reconcile(self, expected=None):
        self.hub.requests = []
        get = lambda path: cleaner.github("GET", path, "test-token")
        # Through JSON, as after a restart from disk.
        return delivery.reconcile(json.loads(json.dumps(expected or self.sent[0])), get, claimed=self.transport.claimed,
                                  transmission=self.transport.transmission, simulated=True)

    def reconcile_pages(self, *pages):
        """Reconcile against scripted pages, all of which must be read."""
        pages = list(pages)
        got = delivery.reconcile(self.sent[0], lambda path: pages.pop(0), claimed=self.transport.claimed,
                                 transmission=self.transport.transmission, simulated=True)
        return got, len(pages)

    def assert_delivers(self, url):
        """One run writes once and stays uncertain, whatever its reply said, until one read confirms the issue."""
        self.assert_receipt(self.deliver(), "uncertain")
        self.assertEqual((self.code, self.url, len(self.sent)), (0, url, 1), self.out)
        self.assertEqual(self.hub.requests.count(CREATES[-1]), 1)
        run, before = self.hub.requests, copy.deepcopy(self.hub.issues)
        self.assert_receipt(self.reconcile(), "created", url)
        self.assertEqual(self.hub.requests, [LISTS[1]])
        self.assertEqual(self.hub.issues, before)
        self.hub.requests = run

    def listing(self, *pages):
        """Serve these pages as the destination's open issues, whatever state each entry has. A tuple is a whole answer."""
        reply = self.hub.reply

        def scripted(method, path, query, payload):
            if (method, path) != LISTS[1]:
                return reply(method, path, query, payload)
            page = pages[int(query["page"][0]) - 1]
            return page if isinstance(page, tuple) else (200, page)
        return mock.patch.object(self.hub, "reply", scripted)

    def assert_reuse(self, *pages, valid, reads=None):
        """Two runs against these pages write nothing, and both name issue 1 or neither names any.

        Each reads every page once, or only the first `reads` pages.
        """
        with self.listing(*pages):
            for _ in range(2):
                self.assert_receipt(self.deliver(), *(("reused", URL + "1") if valid else ("failed",)))
                self.assertEqual((self.called, self.hub.issues), (0, []))
                self.assertEqual(self.hub.requests, [LISTS[0]] + [LISTS[1]] * (reads or len(pages)))

    def assert_receipt(self, got, disposition, url=None, transmission=None):
        """transmission defaults to what the disposition implies when the send was watched."""
        transmission = transmission or ("attempted" if disposition in ("created", "uncertain") else "not_sent")
        self.assertEqual((got["disposition"], got["url"], got["transmission"], got["simulated"]),
                         (disposition, url, transmission, True), got)
        self.assertEqual(got["reason"] is not None, disposition == "uncertain")

    def assert_no_write(self, before):
        self.assertEqual({method for method, _ in self.hub.requests} - {"GET"}, set())
        self.assertEqual(self.hub.issues, before)

    # B01

    def test_b01_the_remote_issue_holds_the_grouped_findings_the_note_and_the_label(self):
        self.assert_delivers(URL + "1")
        self.assertEqual(self.hub.requests, CREATES)
        self.assertEqual(self.hub.issues, [remote_issue(1)])
        self.assertEqual(self.sent, [{"path": f"{REPO}/issues", "title": "Cleaner look: findings", "body": BODY,
                                      "labels": ["maintenance"]}])

    def test_b01_a_success_reply_that_the_destination_contradicts_is_never_a_receipt(self):
        for fault, why in (("stores nothing", "0 open issues"), ("stores other text", "0 open issues"),
                           ("stores no label", "required label"), ("stores another number", "issues/7")):
            with self.subTest(fault):
                self.hub.issues, self.hub.on_post = [], fault
                self.assert_receipt(self.deliver(), "uncertain")
                self.assertEqual((self.code, self.url), (0, URL + "1"))  # the sender claims success
                self.assertEqual(self.hub.requests, CREATES)
                before = copy.deepcopy(self.hub.issues)
                got = self.reconcile()
                self.assert_receipt(got, "uncertain")
                self.assertIn(why, got["reason"])
                self.assertEqual(self.hub.requests, [LISTS[1]])
                self.assert_no_write(before)

    def test_b01_without_a_requested_label_none_is_sent_or_expected(self):
        self.configure(extra="outputs = { issue = 1 }\n")
        self.assert_delivers(URL + "1")
        self.assertEqual(self.hub.requests, [*LISTS, CREATES[-1]])
        self.assertEqual(self.hub.issues[0]["labels"], [])
        self.assert_receipt(self.deliver(), "reused", URL + "1")

    # B02

    def test_b02_identical_findings_reuse_the_issue_with_two_reads(self):
        self.deliver()
        self.hub.issues[0]["body"] = BODY.replace("\n", "\r\n")  # as GitHub's web editor saves it
        before = copy.deepcopy(self.hub.issues)
        for _ in range(2):
            self.assert_receipt(self.deliver(), "reused", URL + "1")
            self.assertEqual(self.hub.requests, LISTS)
            self.assertEqual(self.hub.issues, before)

    def test_b02_a_conflict_never_replaces_or_edits(self):
        def change(**fields):
            issue = {"title": "Cleaner look: findings", "body": BODY, "labels": ["maintenance"]} | fields
            return lambda: self.hub.add(**issue)

        # The refusal that must stop each one, and how many requests come before it.
        cases = {
            "note conflict": (change(body=BODY.replace("Maintenance", "Old note")), "blocked", "different note", 2),
            "issue without the label": (change(labels=[]), "failed", "could not confirm the required label", 2),
            "label missing": (lambda: self.hub.labels.clear(), "failed", "GET with status 404", 4),
            "label archived": (lambda: self.hub.labels["maintenance"].update(archived_at="2025-01-01T00:00:00Z"),
                               "blocked", "active issue label", 4),
            "permission absent": (lambda: setattr(self.hub, "push", False), "blocked", "push access", 3),
            "stale revision": (lambda: setattr(self.hub, "tip", "0" * 40), "blocked", "current default branch", 1),
        }
        fresh = copy.deepcopy(vars(self.hub))
        for name, (prepare, disposition, why, count) in cases.items():
            with self.subTest(name):
                vars(self.hub).update(copy.deepcopy(fresh))
                prepare()
                before = copy.deepcopy(self.hub.issues)
                self.assert_receipt(self.deliver(), disposition)
                self.assertIn(why, self.out)
                self.assertEqual(self.hub.requests, CREATES[:count])
                self.assert_no_write(before)

    def test_b02_a_reuse_needs_every_identity_field_of_the_issue_it_names(self):
        ours = remote_issue(1)
        self.assert_reuse([ours], valid=True)
        cased = {key: ours[key].replace("team/project", "Team/Project") for key in ("url", "repository_url", "html_url")}
        self.assert_reuse([ours | cased], valid=True)
        for key, values in {"id": (None, "1001", True, False, 1001.0, 0, -1), "node_id": (None, "", 1, False),
                            "url": (None, 1, URL + "1", ours["url"] + "0"), "html_url": (None, URL + "7", URL + "01"),
                            "repository_url": (None, "", "https://api.github.com/repos/team/other"),
                            "state": (None, "OPEN", "closed")}.items():
            for value in values:
                with self.subTest(key, value=value):
                    self.assert_reuse([ours | {key: value}], valid=False)
            with self.subTest(key, value="absent"):
                self.assert_reuse([{name: ours[name] for name in ours if name != key}], valid=False)

    def test_b02_a_reuse_needs_one_match_on_every_page(self):
        ours, others = remote_issue(1), [remote_issue(n, title="Other") for n in range(200, 300)]
        full, edited = [*others[1:], ours], dict(others[1], body="Edited")
        for name, pages in {"last page": (others, [ours]), "first page": (full, []), "moved": (full, [ours]),
                            "unrelated edit": (full, [edited]), "unrelated page": (full, others, [])}.items():
            with self.subTest(name):
                self.assert_reuse(*pages, valid=True)
        for name, pages in {
                "two": ([ours, remote_issue(7)],), "two, the other first": ([remote_issue(7), ours],),
                "three": ([ours, remote_issue(7), remote_issue(8)],), "second page": (full, [remote_issue(101)]),
                "third page": (full, others, [remote_issue(101)]), "other without the label": (full, [remote_issue(7, labels=())]),
                "unavailable page": (full, (503, {})), "lost page": (full, (None, None)), "malformed page": (full, (200, {})),
                "no number": (full, [ours | {"number": None}]), "unreadable body": (full, [others[0] | {"body": []}]),
                "same page, changed": ([ours, ours | {"body": "Edited"}],),
                "changed before": ([*others[1:], ours | {"body": "Edited"}], [ours])}.items():
            with self.subTest(name):
                self.assert_reuse(*pages, valid=False)
        for change in ({"body": "Edited"}, {"title": "Other"}, {"pull_request": {}}, {"labels": []}, {"state": "closed"},
                       {"id": 5}, {"node_id": "I_x"}, {"html_url": URL + "7"}):
            with self.subTest("moved and changed", change=change):
                self.assert_reuse(full, [ours | change], valid=False)

    def test_b02_an_address_alone_is_no_evidence_of_a_reuse(self):
        entry = {"outcome": "reported", "level": "report"}
        self.assert_receipt(delivery.settle(entry, "not_sent", URL + "1", simulated=True, label="maintenance"), "failed")
        # Nor is an address the list gives to something else, though another issue holds the same text.
        for listed in ([remote_issue(7)], [remote_issue(1) | {"pull_request": {}}, remote_issue(7)]):
            got = delivery.settle(entry, "not_sent", URL + "1", simulated=True, read=lambda path: listed, label="maintenance")
            self.assert_receipt(got, "failed")

    def test_b02_a_reuse_needs_the_asked_label_on_every_sighting_and_no_other(self):
        others = [remote_issue(n, title="Other") for n in range(200, 299)]
        ours, extra = remote_issue(1), {"name": "triage"}
        asked = ours["labels"]
        for name, first, second in (("the same", asked, asked), ("another goes", [*asked, extra], asked),
                                    ("another comes", asked, [extra, *asked]),
                                    ("another changes", [*asked, extra], [*asked, {"name": "bug"}]),
                                    ("another is malformed", [*asked, None, "triage", {}], asked)):
            with self.subTest(name):
                self.assert_reuse([*others, ours | {"labels": first}], [ours | {"labels": second}], valid=True)
        for name, labels in (("none", []), ("another", [extra]), ("another letter case", [{"name": "Maintenance"}]),
                             ("plain text", ["maintenance"]), ("null", None)):
            with self.subTest(name, sighting="second"):
                self.assert_reuse([*others, ours | {"labels": [*asked, extra]}], [ours | {"labels": labels}], valid=False)
            with self.subTest(name, sighting="first"):  # open_issue itself refuses this one
                self.assert_reuse([*others, ours | {"labels": labels}], [ours], valid=False, reads=1)

    def test_b02_with_no_label_asked_a_reuse_ignores_the_labels(self):
        self.configure(extra=f'outputs = {{ issue = 1 }}\nissue_note = """{NOTE}"""\n')
        others = [remote_issue(n, title="Other") for n in range(200, 299)]
        ours = remote_issue(1, labels=())
        absent = {key: ours[key] for key in ours if key != "labels"}
        self.assert_reuse([*others, ours], [ours], valid=True)
        for labels in ([{"name": "triage"}], None, ["triage"], [None], [{}], "triage", 1):
            for first, second in ((ours, ours | {"labels": labels}), (ours | {"labels": labels}, absent)):
                with self.subTest(labels=labels, first=first.get("labels")):
                    self.assert_reuse([*others, first], [second], valid=True)

    def test_b02_a_caller_that_does_not_say_which_label_was_asked_confirms_no_reuse(self):
        def settle(labels=("maintenance",), **said):
            return delivery.settle({"outcome": "reported", "level": "report"}, "not_sent", URL + "1", simulated=True,
                                   read=lambda path: [remote_issue(1, labels=labels)], **said)
        self.assert_receipt(settle(label="maintenance"), "reused", URL + "1")
        self.assert_receipt(settle(label=None), "reused", URL + "1")
        self.assert_receipt(settle(label=None, labels=()), "reused", URL + "1")
        self.assert_receipt(settle(), "failed")
        for label in ("other", "", False, 0, [], ["maintenance"], {}):
            with self.subTest(label=label):
                self.assert_receipt(settle(label=label), "failed")

    # B03

    def test_b03_a_lost_reply_is_reconciled_to_the_one_issue_by_reading(self):
        for fault in ("lost reply", "server error", "no number"):
            with self.subTest(fault):
                self.hub.issues, self.hub.on_post = [], fault
                self.assert_receipt(self.deliver(), "uncertain")
                self.assertEqual(self.hub.requests, CREATES)
                before = copy.deepcopy(self.hub.issues)
                self.assertEqual(len(before), 1)
                self.hub.tip = "0" * 40  # the default branch may move before the restart
                for _ in range(2):
                    self.assert_receipt(self.reconcile(), "created", URL + "1")
                    self.assertEqual(self.hub.requests, [LISTS[1]])
                    self.assert_no_write(before)
                self.hub.tip = self.git("rev-parse", "HEAD").strip()

    def test_b03_an_absent_issue_stays_on_hold_until_the_destination_shows_it(self):
        self.hub.on_post = "never arrives"
        self.assert_receipt(self.deliver(), "uncertain")
        got = self.reconcile()
        self.assert_receipt(got, "uncertain")
        self.assertIn("0 open issues", got["reason"])
        self.assertEqual(self.hub.requests, [LISTS[1]])
        self.assert_no_write([])
        self.hub.add(self.sent[0]["title"], self.sent[0]["body"].replace("\n", "\r\n"), self.sent[0]["labels"])
        self.assert_receipt(self.reconcile(), "created", URL + "1")

    def test_b03_unreachable_ambiguous_or_inconsistent_keeps_the_hold(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        issue, expected = copy.deepcopy(self.hub.issues[0]), self.sent[0]
        cases = {
            "two exact issues": ([issue, remote_issue(2)], "2 open issues"),
            "label lost": ([dict(issue, labels=[])], "required label"),
            "note edited": ([dict(issue, body=BODY.replace("Maintenance", "Edited"))], "0 open issues"),
            "title edited": ([dict(issue, title="Other")], "0 open issues"),
            "closed": ([dict(issue, state="closed")], "0 open issues"),
            "pull request": ([dict(issue, pull_request={})], "0 open issues"),
            "unreadable body": ([issue, dict(issue, number=2, body=[])], "unreadable"),
            "unreadable title": ([issue, dict(issue, number=2, title=None)], "unreadable"),
            "no number": ([issue, dict(issue, number=None)], "no number"),
        }
        for name, (issues, why) in cases.items():
            with self.subTest(name):
                self.hub.issues = copy.deepcopy(issues)
                got = self.reconcile(expected)
                self.assert_receipt(got, "uncertain")
                self.assertIn(why, got["reason"])
                self.assertEqual(self.hub.requests, [LISTS[1]])
                self.assert_no_write(issues)
        self.hub.issues = [issue]
        for answer, why in (((None, None), "no usable answer"), ((503, {}), "status 503"), ((200, {}), "malformed")):
            with self.subTest(answer), mock.patch.object(self.hub, "reply", return_value=answer):
                got = self.reconcile(expected)
                self.assert_receipt(got, "uncertain")
                self.assertIn(why, got["reason"])
                self.assertEqual(self.hub.requests, [LISTS[1]])

    def test_b03_any_other_error_while_reading_keeps_the_hold(self):
        def get(_):
            raise RuntimeError("from another copy of the runner")
        expected = {"path": f"{REPO}/issues", "title": "t", "body": "b"}
        for expected, get in ((expected, get), ({}, lambda path: [])):
            got = delivery.reconcile(expected, get, claimed={}, transmission="unknown", simulated=True)
            self.assert_receipt(got, "uncertain", transmission="unknown")

    def test_b03_an_issue_the_reply_named_limits_the_confirmation_even_when_the_run_refused_the_reply(self):
        gone = dict.fromkeys(delivery.IDENTITY)
        other = "https://github.com/team/other/issues/1"
        # What the reply says, whether the runner accepts it, and whether a stored #1 or #7 may then be confirmed.
        for name, changes, accepted, first, seventh in (
                ("complete", {}, True, True, False),
                ("empty labels", {"labels": []}, False, True, False),
                ("other label", {"labels": [{"name": "other"}]}, False, True, False),
                ("no labels field", {"labels": None}, False, True, False),
                ("no number, but its address", {"number": None}, False, True, False),
                ("only its page", gone | {"html_url": URL + "1"}, False, True, False),
                ("only its id", gone | {"id": 1001}, False, True, False),
                ("only its node id", gone | {"node_id": "I_1"}, False, True, False),
                ("only its API address", gone | {"url": f"https://api.github.com{REPO}/issues/1"}, False, True, False),
                ("only its number, no label", gone | {"number": 1, "labels": []}, False, True, False),
                ("impossible number", gone | {"number": 0}, False, False, False),
                ("number that is no number", gone | {"number": [1]}, False, False, False),
                ("page of another repository", {"html_url": other}, True, False, False),
                ("page of another repository, no label", {"html_url": other, "labels": []}, False, False, False),
                ("only another repository", gone | {"repository_url": "https://api.github.com/repos/a/b"},
                 False, False, False),
                ("another letter case of host and repository", {"html_url": "HTTPS://GitHub.com/TEAM/Project/issues/1"},
                 True, True, False),
                ("another letter case of the path", {"html_url": URL.upper() + "1"}, True, False, False),
                ("nothing that names an issue", gone, False, True, True),
                ("not an issue at all", None, False, True, True)):
            for stored, confirmed in ((1, first), (7, seventh)):
                with self.subTest(name, stored=stored):
                    self.hub.issues, self.hub.on_post = [], (stored, changes)
                    self.assert_receipt(self.deliver(), "uncertain")
                    self.assertEqual((self.code, self.url), (0, URL + "1") if accepted else (1, None), self.out)
                    self.assertEqual(self.hub.requests, CREATES)
                    self.assertEqual(self.hub.issues, [remote_issue(stored)])
                    for _ in range(2):
                        got = self.reconcile()
                        self.assert_receipt(got, *(("created", f"{URL}{stored}") if confirmed else ("uncertain",)))
                        self.assertEqual(self.hub.requests, [LISTS[1]])
                        self.assert_no_write([remote_issue(stored)])
                        if not confirmed:
                            self.assertIn(f"issues/{stored} holds this report", got["reason"])

    def test_b03_every_page_is_read_and_an_issue_that_moves_between_pages_counts_once(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        ours = self.hub.issues[0]
        others = [self.hub.add(f"Other {n}", None) for n in range(100)]
        self.assert_receipt(self.reconcile(), "created", URL + "1")
        self.assertEqual(self.hub.requests, [LISTS[1]] * 2)
        got, unread = self.reconcile_pages([*others[1:], ours], [ours])
        self.assert_receipt(got, "created", URL + "1")
        self.assertEqual(unread, 0)
        got, _ = self.reconcile_pages([*others[1:], ours], [remote_issue(200)])
        self.assert_receipt(got, "uncertain")
        self.assertIn("2 open issues", got["reason"])

    def test_b03_a_full_page_without_a_new_issue_ends_the_reading_in_doubt(self):
        self.hub.on_post = "lost reply"
        self.assert_receipt(self.deliver(), "uncertain")
        self.assertEqual(self.hub.requests, CREATES)
        sent, self.hub.issues, self.hub.on_post = self.sent, [], None
        ours, others = remote_issue(1), [remote_issue(n, title="Other") for n in range(200, 400)]
        full, next_page = [ours, *others[:99]], others[99:199]
        bad = [ours | {"id": False}, *others[:99]]
        # The pages, which start over until the ninth, and how many of them may be read. The tenth is empty, so every read ends.
        for name, pages, reads in (("the same page", [full], 2), ("another order", [full, full[::-1]], 2),
                                   ("another text", [full, [ours, *(dict(issue, body="Edited") for issue in others[:99])]], 2),
                                   ("alternating", [full, next_page], 3), ("back in another order", [full, next_page, full[::-1]], 3),
                                   ("half of each", [full, next_page, full[:50] + next_page[50:]], 3),
                                   ("malformed identity", [bad], 2)):
            pages = (pages * 9)[:9] + [[]]
            with self.subTest(name, by="reuse"):
                self.assert_reuse(*pages, valid=False, reads=reads)
            for transmission in ("attempted", "unknown"):
                with self.subTest(name, by="reconcile", was=transmission), self.listing(*pages):
                    self.transport.claimed, self.transport.transmission = {}, transmission
                    got = self.reconcile(sent[0])
                    self.assertEqual(self.hub.requests, [LISTS[1]] * reads)
                    self.assert_receipt(got, "uncertain", transmission=transmission)
                    self.assertIn("no new issue", got["reason"])
        # Pages may overlap as long as each full one brings something new, and the last may bring nothing.
        pages = full, [*full[1:], others[99]], [*full[2:], *others[99:101]], [ours]
        with self.subTest("overlap", by="reuse"):
            self.assert_reuse(*pages, valid=True)
        with self.subTest("overlap", by="reconcile"), self.listing(*pages):
            self.transport.transmission = "unknown"
            self.assert_receipt(self.reconcile(sent[0]), "created", URL + "1")
            self.assertEqual(self.hub.requests, [LISTS[1]] * 4)

    def test_b03_a_search_before_the_write_ends_too(self):
        others = [remote_issue(n, title="Other") for n in range(200, 400)]
        for name, pages, reads in (("the same page", [others[:100]], 2), ("alternating", [others[:100], others[100:]], 3)):
            with self.subTest(name), self.listing(*(pages * 9)[:9], []):
                got = self.deliver()
                self.assertEqual(self.hub.requests, [LISTS[0]] + [LISTS[1]] * reads)
                self.assert_receipt(got, "failed")
                self.assertIn("no new issue", self.out)
                self.assertEqual((self.called, self.hub.issues), (0, []))

    def test_b03_overlapping_pages_and_other_long_lists_do_not_stop_a_new_report(self):
        others, reply = [remote_issue(n, title="Other") for n in range(200, 301)], self.hub.reply

        def many_commits(method, path, query, payload):
            status, data = reply(method, path, query, payload)
            return status, data * 100 if path == LISTS[0][1] else data
        with mock.patch.object(self.hub, "reply", many_commits), self.listing(others[:100], others[1:], others[:1]):
            self.assert_receipt(self.deliver(), "uncertain")
        self.assertEqual(self.hub.requests, [LISTS[0]] + [LISTS[1]] * 3 + CREATES[2:])
        self.assertEqual(len(self.hub.issues), 1)

    def test_b03_an_unreadable_page_still_gets_the_refusal_of_the_search_itself(self):
        others = [remote_issue(n, title="Other") for n in range(200, 299)]
        for page, why in ((None, "malformed"), ({}, "malformed"), ([*others, None], "no number"),
                          ([*others, {"number": [1]}], "no number"), ([*others, {"number": True}], "no number")):
            with self.subTest(why, last=page[-1:] if isinstance(page, list) else page), self.listing((200, page)):
                self.assert_receipt(self.deliver(), "failed")
                self.assertIn(why, self.out)
                self.assertEqual((self.called, self.hub.requests), (0, LISTS))

    def test_b03_two_sightings_of_one_issue_that_disagree_keep_the_hold(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        ours = self.hub.issues[0]
        others = [remote_issue(n, title="Other") for n in range(2, 101)]
        for name, change, why in (("body", {"body": "Edited"}, "changed while"),
                                  ("title", {"title": "Other"}, "changed while"),
                                  ("pull request", {"pull_request": {}}, "changed while"),
                                  ("label", {"labels": []}, "label"),
                                  ("closed", {"state": "closed"}, "not open")):
            for first, second in ((ours, ours | change), (ours | change, ours)):
                with self.subTest(name, exact_first=first is ours):
                    got, _ = self.reconcile_pages([*others, first], [second])
                    self.assert_receipt(got, "uncertain")
                    self.assertIn(why, got["reason"])
        # Another issue may change meanwhile: that says nothing about ours.
        got, unread = self.reconcile_pages([*others, ours], [dict(others[0], body="Edited"), ours])
        self.assert_receipt(got, "created", URL + "1")
        self.assertEqual(unread, 0)

    def test_b03_one_identity_on_two_issue_numbers_confirms_neither(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        self.hub.issues, self.hub.on_post = [], None
        sent, ours = self.sent, remote_issue(1)
        others = [remote_issue(n, title="Other") for n in range(200, 299)]

        def check(change, valid, claims=({},)):
            for kind, other in (("title", remote_issue(7, title="Other")), ("body", remote_issue(7, body="Edited")),
                                ("pull request", remote_issue(7) | {"pull_request": {}})):
                other = other | change
                for place, pages in {"before": ([other, ours],), "after": ([ours, other],), "page before": ([*others, other], [ours]),
                                     "page after": ([*others, ours], [other]),
                                     "gone later": ([*others, other], [ours, remote_issue(7, title="Other")])}.items():
                    with self.subTest(change, kind=kind, place=place, by="reuse"):
                        self.assert_reuse(*pages, valid=valid)
                    self.sent = sent
                    for claimed in claims:
                        for transmission in ("attempted", "unknown"):
                            with self.subTest(change, kind=kind, place=place, by="reconcile", claimed=claimed, was=transmission):
                                self.transport.claimed, self.transport.transmission = claimed, transmission
                                for _ in range(2):
                                    got, unread = self.reconcile_pages(*pages)
                                    self.assertEqual(unread, 0)
                                    if valid:
                                        self.assert_receipt(got, "created", URL + "1")
                                    else:
                                        self.assert_receipt(got, "uncertain", transmission=transmission)
                                        self.assertIn("issues 1 and 7", got["reason"])

        for key in ("id", "node_id", "url", "html_url"):
            check({key: ours[key]}, False, ({}, {key: ours[key]}))
        for change in ({"id": "1001"}, {"id": 1001.0}, {"html_url": URL.replace("team", "TEAM") + "1"}):
            check(change, False)
        for change in ({}, {"id": 1007}, {"node_id": "i_1"}, {"id": None, "node_id": None}, {"body": "Edited again"}):
            check(change, True)

    def test_b03_a_closed_issue_or_one_of_another_repository_is_not_confirmed(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        ours, api = self.hub.issues[0], "https://api.github.com/repos/team/"
        for change, why in (({"state": "closed"}, "not open"), ({"state": None}, "not open"),
                            ({"url": api + "other/issues/1"}, "another place"),
                            ({"repository_url": api + "other"}, "another place"),
                            ({"html_url": "https://github.com/team/other/issues/1"}, "another place"),
                            ({"html_url": URL + "2"}, "another place"), ({"html_url": None}, "another place")):
            with self.subTest(change):
                got, _ = self.reconcile_pages([ours | change])
                self.assert_receipt(got, "uncertain")
                self.assertIn(why, got["reason"])
        # GitHub answers with the repository's own letter case, not the one in the origin.
        cased = {key: ours[key].replace("team/project", "Team/Project") for key in ("url", "repository_url", "html_url")}
        self.assert_receipt(self.reconcile_pages([ours | cased])[0], "created", URL + "1")

    # B04

    def test_b04_clean_shadow_and_failed_runs_contact_nobody_and_deliver_nothing(self):
        broken = PASSES + "raise SystemExit('no idea')"
        cases = (("noop", "report", None, "print(end='')"), ("local_only", "shadow", "", None),
                 ("failed", "report", None, broken))
        # A run that counts as evidence still delivers nothing by itself.
        with mock.patch.object(cleaner, "is_evidence", return_value=True), \
                mock.patch.object(cleaner, "version", return_value="a" * 40):
            for disposition, level, extra, detector in cases:
                with self.subTest(disposition):
                    self.configure(level=level, extra=extra)
                    if detector:
                        text = detector if detector is broken else PASSES + detector
                        with mock.patch.object(cleaner, "CLEANERS", self.folder / disposition):
                            self.make("look", text)
                            got = self.deliver()
                    else:
                        got = self.deliver()
                    self.assert_receipt(got, disposition)
                    self.assertIs(self.ledger()[-1]["evidence"], True)
                    self.assertEqual((self.hub.requests, self.sent, self.hub.issues), ([], [], []))

    def test_b04_disabled_or_unbudgeted_rules_contact_nobody(self):
        label = 'outputs = { issue = 1 }\nissue_label = "maintenance"\n'
        for name, extra, code, why in (("no budget", "", 1, "outputs.issue"),
                                       ("zero", "outputs = { issue = 0 }\n", 1, "outputs.issue"),
                                       ("label budget", label, 1, "outputs.label"),
                                       ("disabled", None, 0, "No cleaner is enabled")):
            with self.subTest(name):
                self.configure(extra=extra)
                if name == "disabled":
                    text = (self.repo / ".cleaners.toml").read_text()
                    self.add({".cleaners.toml": text.replace("enabled = true", "enabled = false")})
                got, out = self.call("run", self.repo)
                self.assertEqual(got, code, out)
                self.assertIn(why, out)
                self.assertEqual((self.hub.requests, self.hub.issues, self.ledger()), ([], [], []))

    # B05

    def test_b05_changed_findings_open_a_new_issue_and_a_retry_does_not(self):
        self.deliver()
        first = copy.deepcopy(self.hub.issues[0])
        self.assert_receipt(self.deliver(), "reused", URL + "1")
        self.configure(findings="README.md:9: other\n")
        self.assert_delivers(URL + "2")
        self.assertEqual(self.hub.requests, CREATES)
        self.assertEqual(self.hub.issues[0], first)
        self.assertIn("    README.md:9: other", self.hub.issues[1]["body"])
        self.assert_receipt(self.deliver(), "reused", URL + "2")
        self.assertEqual(self.hub.requests, LISTS)

    def test_b05_a_failure_before_the_write_is_failed_and_after_it_is_uncertain(self):
        with mock.patch.object(self.hub, "reply", return_value=(503, {})):
            self.assert_receipt(self.deliver(), "failed")
        self.assertEqual(self.hub.requests, LISTS[:1])
        self.hub.on_post = "drops label"
        self.assert_receipt(self.deliver(), "uncertain")
        self.assertEqual(self.ledger()[-1]["outcome"], "failed")  # the ledger alone cannot tell the two apart
        got = self.reconcile()
        self.assert_receipt(got, "uncertain")
        self.assertIn("required label", got["reason"])

    def test_b05_a_failed_save_blocks_before_the_write_and_a_finished_one_makes_a_lost_write_uncertain(self):
        self.assert_receipt(self.deliver(save=mock.Mock(side_effect=cleaner.Refused("no space left"))), "blocked")
        self.assertEqual((self.code, self.called, self.sent, self.transport.transmission), (1, 1, [], "not_sent"))
        self.assertIn("no space left", self.out)
        self.assertEqual(self.ledger()[-1]["outcome"], "blocked")
        self.assertEqual(self.hub.requests, CREATES[:-1])  # everything but the write
        self.assertEqual(self.hub.issues, [])

        self.hub.on_post = "never arrives"
        self.assert_receipt(self.deliver(), "uncertain")
        self.assertEqual((self.code, self.called, len(self.sent), self.transport.transmission), (1, 1, 1, "attempted"))
        self.assertEqual(self.hub.requests, CREATES)
        self.assertEqual(self.hub.issues, [])
        self.assert_receipt(self.reconcile(), "uncertain")

        self.hub.on_post = None
        self.assert_delivers(URL + "1")
        self.assert_receipt(self.deliver(), "reused", URL + "1")
        self.assertEqual((self.called, self.transport.transmission), (0, "not_sent"))

    def test_b05_a_reconciliation_never_turns_a_proven_refusal_into_a_send_or_a_success(self):
        kept = []

        def save(expected):  # the report reaches the disk, and only then does the save fail
            kept.append(expected)
            raise OSError("save failed")

        self.assert_receipt(self.deliver(save=save), "blocked")
        self.assertEqual((self.hub.requests, self.hub.issues), (CREATES[:-1], []))
        for issues in ([remote_issue(7)], [], [remote_issue(1), remote_issue(7)]):
            for transmission in ("not_sent", "unknown", "attempted"):
                with self.subTest(transmission, issues=len(issues)):
                    self.hub.issues, self.transport.transmission = copy.deepcopy(issues), transmission
                    for _ in range(2):
                        got = self.reconcile(kept[0])
                        self.assert_no_write(issues)
                        if transmission == "not_sent":
                            self.assert_receipt(got, "blocked")
                        elif len(issues) == 1:
                            self.assert_receipt(got, "created", URL + "7")
                        else:
                            self.assert_receipt(got, "uncertain", transmission=transmission)

    def test_b05_a_reported_run_without_an_issue_url_is_uncertain(self):
        entry = {"outcome": "reported", "level": "report"}
        self.assert_receipt(delivery.settle(entry, "not_sent", None, simulated=True), "uncertain", transmission="unknown")

    def test_b05_only_evidence_that_nothing_was_sent_ends_a_refusal(self):
        for outcome in ("blocked", "failed", "noop"):
            entry = {"outcome": outcome, "level": "report"}
            for transmission, disposition, shown in (("not_sent", outcome, "not_sent"), ("attempted", "uncertain", "attempted"),
                                                     ("unknown", "uncertain", "unknown"), (None, "uncertain", "unknown"),
                                                     (False, "uncertain", "unknown"), ("blocked", "uncertain", "unknown")):
                with self.subTest(outcome, transmission=transmission):
                    got = delivery.settle(entry, transmission, None, simulated=True)
                    self.assert_receipt(got, disposition, transmission=shown)

    # P3

    def test_p3_a_reply_naming_another_node_id_stays_uncertain_after_one_write(self):
        only = dict.fromkeys(delivery.IDENTITY)
        for stored, node_id, confirmed in ((7, "I_abc", False), (1, "I_abc", False), (1, "I_Abc", True)):
            with self.subTest(stored=stored, node_id=node_id):
                self.hub.issues, self.hub.on_post = [], (stored, only | {"node_id": "I_Abc"})
                self.assert_receipt(self.deliver(), "uncertain")
                self.assertEqual(self.hub.requests, CREATES)
                self.assertEqual(self.transport.claimed, {"node_id": "I_Abc"})  # kept though the runner refused the reply
                self.hub.issues[0]["node_id"] = node_id
                before = copy.deepcopy(self.hub.issues)
                for _ in range(2):
                    self.assert_receipt(self.reconcile(), *(("created", URL + "1") if confirmed else ("uncertain",)))
                    self.assertEqual(self.hub.requests, [LISTS[1]])
                    self.assert_no_write(before)

    def test_p3_each_claim_is_compared_by_its_own_type(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        api = "https://api.github.com" + REPO
        held = {
            "id": ("1001", 1001.0, True, 0, -1001, 1002, [1001], {}, ""),
            "number": ("1", 1.0, True, 0, -1, 7, [1]),
            "node_id": ("i_1", "I_1 ", " I_1", "", 1, True, ["I_1"], "I_\uff11"),
            "url": (f"{api}/issues/7", f"{api}/issues/01", f"{api}/issues/1/", f"{api}/issues/1?a=b", f"{api}/issues/1#a",
                    f"{api}/ISSUES/1", f"{api}/issues/1\n", f"{api}/issues/\u0661", f"{api}/pulls/1", api, URL + "1", "", 1,
                    "http://api.github.com/repos/team/project/issues/1", "https://api.github.com/REPOS/team/project/issues/1",
                    "https://api.github.com:443/repos/team/project/issues/1", "https://x@api.github.com/repos/team/project/issues/1",
                    "https://apixgithub.com/repos/team/project/issues/1", "http\u017f://api.github.com/repos/team/project/issues/1"),
            "repository_url": (api + "s", api + "/", api + "/issues/1", "https://api.github.com/repos/team/other", True),
            "html_url": (URL + "7", URL + "10", URL + "1#issuecomment-1", "https://github.com/team/project/Issues/1",
                         "https://github.com/team/project/pull/1", "https://github.com/team/other/issues/1", f"{api}/issues/1"),
            "title": ("Cleaner look: findings",),  # not an identity field: nothing says how to compare it
        }
        equal = {"id": (1001,), "number": (1,), "node_id": ("I_1",),
                 "url": (f"{api}/issues/1", "HTTPS://API.GITHUB.COM/repos/Team/PROJECT/issues/1"),
                 "repository_url": (api, "https://Api.GitHub.com/repos/TEAM/project"),
                 "html_url": (URL + "1", "https://GITHUB.com/Team/Project/issues/1")}
        for fields, disposition, url in ((held, "uncertain", None), (equal, "created", URL + "1")):
            for key, values in fields.items():
                for value in values:
                    with self.subTest(key, value=value):
                        self.transport.claimed = {key: value}
                        self.assert_receipt(self.reconcile(), disposition, url)
        for name, claims in (("one of many conflicts", {"id": 1001, "number": 1, "node_id": "I_2"}),
                             ("the reply could not be kept", None), ("not a table", ["I_1"])):
            with self.subTest(name):
                self.transport.claimed = claims
                self.assert_receipt(self.reconcile(), "uncertain")
        self.assert_no_write([remote_issue(1)])

    def test_p3_the_destination_must_name_itself_even_when_the_reply_was_lost(self):
        self.hub.on_post = "lost reply"
        self.deliver()
        for key, values in {"id": (None, "1001", True, 1001.0, 0), "node_id": (None, "", 1), "url": (None, 1, URL + "1"),
                            "repository_url": (None, ""), "html_url": (None, URL + "01"), "state": (None, "OPEN")}.items():
            for value in values:
                with self.subTest(key, value=value):
                    self.assert_receipt(self.reconcile_pages([remote_issue(1) | {key: value}])[0], "uncertain")
            absent = remote_issue(1)
            del absent[key]
            with self.subTest(key, value="absent"):
                self.assert_receipt(self.reconcile_pages([absent])[0], "uncertain")
        others = [remote_issue(n, title="Other") for n in range(2, 101)]
        got, _ = self.reconcile_pages([*others, remote_issue(1)], [remote_issue(1) | {"node_id": "I_x"}])
        self.assert_receipt(got, "uncertain")
        self.assertIn("changed while", got["reason"])

    def test_p3_any_refused_save_sends_nothing_and_an_open_intent_blocks_a_second_write(self):
        intent = self.folder / "intent.json"

        def save(expected):
            with open(intent, "x", encoding="utf-8") as handle:  # an open intent of this pair is never replaced
                json.dump(expected, handle)

        for error in (OSError(28, "No space left on device"), ValueError("bad state"), cleaner.Undelivered("x")):
            with self.subTest(type(error).__name__):
                self.assert_receipt(self.deliver(save=mock.Mock(side_effect=error)), "blocked")
                self.assertEqual((self.hub.requests, self.hub.issues), (CREATES[:-1], []))
        self.hub.on_post = "never arrives"
        self.assert_receipt(self.deliver(save=save), "uncertain")
        self.assertEqual(self.hub.requests, CREATES)
        saved = intent.read_bytes()
        self.hub.on_post = None
        self.assert_receipt(self.deliver(save=save), "blocked")  # this slot only: the first intent keeps the pair on hold
        self.assertEqual((self.hub.requests, self.hub.issues, intent.read_bytes()), (CREATES[:-1], [], saved))

    def test_a_reply_read_before_the_close_failed_keeps_its_say(self):
        def close():
            if self.hub.requests[-1][0] == "POST":
                raise OSError("not closed")

        for changes, disposition in (({"node_id": "I_other"}, "uncertain"), ({}, "created")):
            with self.subTest(disposition), mock.patch.object(self.hub, "close", close):
                self.hub.issues, self.hub.on_post = [], (1, changes)
                self.assert_receipt(self.deliver(), "uncertain")
                self.assertEqual(self.transport.claimed["node_id"], changes.get("node_id", "I_1"))
                self.assert_receipt(self.reconcile(), disposition, URL + "1" if disposition == "created" else None)

    def test_p3_an_interrupted_write_is_attempted_and_a_restart_only_reads(self):
        self.hub.on_post = "interrupted"
        with self.assertRaises(KeyboardInterrupt):
            self.deliver()
        self.assertEqual((self.transport.transmission, self.transport.claimed, self.ledger()), ("attempted", {}, []))
        self.assertEqual(self.hub.requests, CREATES)
        # No ledger line: the caller settles the run as failed, and the transmission decides.
        unfinished = {"outcome": "failed", "level": "report"}
        self.assert_receipt(delivery.settle(unfinished, self.transport.transmission, None, simulated=True), "uncertain")
        self.transport.transmission = "unknown"  # after a restart only the saved report is left
        self.assert_receipt(self.reconcile(), "created", URL + "1")
        self.hub.issues.clear()
        self.assert_receipt(self.reconcile(), "uncertain", transmission="unknown")

    def test_p3_one_recording_sends_at_most_once(self):
        github, saved = mock.Mock(return_value={"id": 1001}), []
        transport = delivery.recording(github, saved.append)
        transport("POST", f"{REPO}/issues", "t", {"title": "a", "body": "b"})
        with self.assertRaises(cleaner.Refused):
            transport("POST", f"{REPO}/issues", "t", {"title": "a", "body": "c"})
        self.assertEqual((github.call_count, len(saved), transport.claimed), (1, 1, {"id": 1001}))


# Proposals: proposal.py against a make-believe GitHub behind the real cleaner.github

SLUG = "Team/One"
TARGET = f"github.com/{SLUG}"
API, WEB = f"https://api.github.com/repos/{SLUG}", f"https://github.com/{SLUG}"
FIRST, SECOND = "src/a.py: import `os` is never used", "src/b.py: import `re` is never used"
REVISION = "e" * 40
WRITES = ["/git/blobs", "/git/trees", "/git/commits", "/git/refs", "/pulls"]  # one file's whole proposal, in order
File = namedtuple("File", "data mode protected")  # these two have the fields of fix.py's
Change = namedtuple("Change", "finding commit files before after")


def git(repo, *args, data=None, **env):
    """Dates are fixed, so that each lab has the same commits."""
    dates = {"GIT_AUTHOR_DATE": "1767225600 -0300", "GIT_COMMITTER_DATE": "1767225601 -0300"}
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                          input=data, capture_output=True, env=os.environ | dates | env).stdout


def branch(line=FIRST, n=1):
    return f"cleaners/look/{proposal.key('look', TARGET, line)}-{n}"


def remote_pull(number, name, state="open", repo=SLUG, sha="1" * 40, base="main"):
    """A pull request of Team/One with the fields GitHub gives. state may be merged; repo is None for a deleted fork's."""
    return {"number": number, "url": f"{API}/pulls/{number}", "html_url": f"{WEB}/pull/{number}",
            "state": "open" if state == "open" else "closed",
            "merged_at": "2026-01-01T00:00:00Z" if state == "merged" else None,
            "head": {"ref": name, "sha": sha, "repo": repo and {"full_name": repo}},
            "base": {"ref": base, "sha": "2" * 40, "repo": {"full_name": SLUG}}}


def less(answer, *fields):
    return {name: value for name, value in answer.items() if name not in fields}


def replying(where, reply):
    """A twist: the request to where gets this (status, data), or what reply, a function, makes of the data."""
    def twist(rest, status, data):
        if rest != where:
            return status, data
        return reply if isinstance(reply, tuple) else (status, reply(data))
    return twist


class Lab:
    """GitHub in a file: branches, pull requests, and the log of every request with whether the intent was saved before it.
    Real git computes each object, in a bare repository. twist(rest, status, data) may change any answer, once the request
    has done its work."""

    def __init__(self):
        self.stack = ExitStack()
        self.folder = pathlib.Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        # cleaner.git makes one call for each variable of the environment.
        self.stack.enter_context(mock.patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True))
        self.stack.enter_context(mock.patch.object(http.client, "HTTPSConnection", self.connection))
        self.file, self.out, self.state = self.folder / "hub.json", self.folder / "out", self.folder / "state"
        self.repo, self.bare = self.folder / "copy", self.folder / "bare"
        self.state.mkdir()
        git(self.folder, "init", "-q", "-b", "main", str(self.repo))
        for path, data in {"src/a.py": "import os\nprint(1)\n", "src/b.py": "import re\n", "src/sub/c.sh": "#!/bin/sh\n",
                           "src-x/a.py": "x\n", "docs/a.md": "x\n"}.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(data)
        (self.repo / "src/sub/c.sh").chmod(0o755)
        (self.repo / "src/link").symlink_to("a.py")
        self.tips = [self.commit(), self.commit()]  # the second is the default branch once it moved
        git(self.folder, "clone", "-q", "--bare", str(self.repo), str(self.bare))
        self.start()

    def close(self):
        self.stack.close()

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},src/mod")
        git(self.repo, "commit", "-qm", "x", "--allow-empty")
        return git(self.repo, "rev-parse", "HEAD").decode().strip()

    def start(self, *pulls, refs=None, twist=None):
        """A new GitHub with these pull requests, and with these branches beside its own two."""
        self.twist = twist or (lambda rest, status, data: (status, data))
        self.base = self.tips[0]
        self.file.write_text(json.dumps({
            "refs": {"main": self.base, "other": self.base} | (refs or {}), "pulls": pulls, "log": []}))
        (self.state / "x.proposal").unlink(missing_ok=True)

    def read(self):
        return json.loads(self.file.read_text())

    def change(self, **fields):
        self.file.write_text(json.dumps(self.read() | fields))

    def move(self):
        """The default branch goes on to another commit."""
        self.change(refs=self.read()["refs"] | {"main": self.tips[1]})

    def writes(self):
        return [path.removeprefix(f"/repos/{SLUG}") for method, path, _ in self.read()["log"] if method != "GET"]

    def connection(self, host, timeout):
        assert host == "api.github.com", host
        return Connection(self)

    def answer(self, method, path, body):
        url, data = urlsplit(path), self.read()
        self.change(log=data["log"] + [[method, path, self.saved() is not None]])
        rest, query = unquote(url.path.removeprefix(f"/repos/{SLUG}")), parse_qs(url.query)

        def ref(name):
            return {"ref": f"refs/heads/{name}", "url": f"{API}/git/refs/heads/{name}",
                    "object": {"type": "commit", "sha": data["refs"][name]}}

        if method == "POST":
            return self.made(rest, body, data, ref)
        if rest == "":
            return 200, {"full_name": SLUG, "url": API, "html_url": WEB, "default_branch": "main"}
        if rest.startswith("/git/matching-refs/heads/"):
            return 200, [ref(name) for name in sorted(data["refs"]) if name.startswith(rest[25:])]
        if rest.startswith("/git/ref/heads/"):
            return (200, ref(rest[15:])) if rest[15:] in data["refs"] else (404, {})
        if rest.startswith("/pulls/"):
            return next(((200, one) for one in data["pulls"] if one["number"] == int(rest[7:])), (404, {}))
        assert (rest, query.pop("state"), query.pop("sort")) == ("/pulls", ["all"], ["created"]), path
        if query == {"direction": ["desc"], "per_page": ["1"]}:
            return 200, data["pulls"][-1:]
        page = int(query.pop("page")[0])
        assert query == {"direction": ["asc"], "per_page": ["100"]}, path
        return 200, data["pulls"][(page - 1) * 100:page * 100]

    def made(self, rest, body, data, ref):
        if rest == "/git/blobs":
            sha = git(self.bare, "hash-object", "-w", "--stdin", data=base64.b64decode(body["content"])).decode().strip()
            return 201, {"sha": sha, "url": f"{API}/git/blobs/{sha}"}
        if rest == "/git/trees":
            index = {"GIT_INDEX_FILE": str(self.folder / "index")}
            git(self.bare, "read-tree", body["base_tree"], **index)
            for one in body["tree"]:
                git(self.bare, "update-index", "--add", "--cacheinfo", f"{one['mode']},{one['sha']},{one['path']}", **index)
            sha = git(self.bare, "write-tree", **index).decode().strip()
            return 201, {"sha": sha, "url": f"{API}/git/trees/{sha}"}
        if rest == "/git/commits":
            who = {f"GIT_{side}_{field}": body[side.lower()][field.lower()]
                   for side in ("AUTHOR", "COMMITTER") for field in ("NAME", "EMAIL", "DATE")}
            parents = [arg for parent in body["parents"] for arg in ("-p", parent)]
            sha = git(self.bare, "commit-tree", body["tree"], *parents, data=body["message"].encode(), **who).decode().strip()
            return 201, {"sha": sha, "url": f"{API}/git/commits/{sha}", "html_url": f"{WEB}/commit/{sha}",
                         "tree": {"sha": body["tree"]}, "parents": [{"sha": parent} for parent in body["parents"]]}
        if rest == "/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in data["refs"]:
                return 422, {}
            data["refs"][name] = body["sha"]
            self.change(refs=data["refs"])
            return 201, ref(name)
        assert rest == "/pulls", rest
        if any(one["state"] == "open" and one["head"]["ref"] == body["head"] and one["head"]["repo"] == {"full_name": SLUG}
               for one in data["pulls"]):
            return 422, {}
        number = max((one["number"] for one in data["pulls"]), default=0) + 1
        pull = remote_pull(number, body["head"], sha=data["refs"][body["head"]], base=body["base"])
        self.change(pulls=[*data["pulls"], pull | {"title": body["title"], "body": body["body"]}])
        return 201, pull

    def saved(self):
        try:
            return json.loads((self.state / "x.proposal").read_bytes())
        except FileNotFoundError:
            return None

    def record(self, data):
        folder = os.open(self.state, os.O_RDONLY)
        try:
            routine._save(folder, "x.proposal", data)
        finally:
            os.close(folder)

    def fix(self, line=FIRST, files=None):
        """The change of a fixer that answered these files."""
        return Change(line, self.base, {path: File(data, "100755" if path.endswith(".sh") else "100644", False)
                                        for path, data in (files or {"src/a.py": b"print(1)\n"}).items()},
                      [FIRST, SECOND], [SECOND])

    def proposed(self, line=FIRST):
        """The commit of that change's proposal, from where the default branch was at first."""
        return proposal.prepare(self.repo, "look", self.fix(line)._replace(commit=self.tips[0]))["commit"][0]

    def request(self, method, path, payload=None):
        return cleaner.github(method, path, "inert", payload)

    def run_once(self, found=(FIRST,), fix=None, version=REVISION):
        """What a run does from its history on, with a fixer that always answers: (the receipt, whether it started)."""
        end, left = proposal.look("look", TARGET, found, self.request)
        if end:
            assert left == {}, left
            return end, False
        line = next(iter(left))
        change = (fix or self.fix)(line)
        return proposal.send(self.repo, "look", TARGET, left[line], change, version, self.request, self.record), True


class Connection:
    """http.client's connection to the lab. A status of None is a reply that never comes."""

    def __init__(self, lab):
        self.lab = lab

    def request(self, method, path, body, headers):
        status, data = self.lab.answer(method, path, json.loads(body) if body else None)
        rest = ("newest" if "&direction=desc" in path else "page" if "&direction=asc" in path
                else path.removeprefix(f"/repos/{SLUG}"))
        self.status, self.data = self.lab.twist(rest, status, data)

    def getresponse(self):
        if self.status is None:
            raise TimeoutError("no reply")
        return self

    def read(self):
        return json.dumps(self.data).encode()

    def close(self):
        pass


def misplaced(number):
    """(what is wrong, a field, a value) for the addresses of pull request number of Team/One that are not its own."""
    for field, right in (("url", f"{API}/pulls/{number}"), ("html_url", f"{WEB}/pull/{number}")):
        yield f"{field} of another repository", {field: right.replace(SLUG, "Else/Where")}
        yield f"{field} of a longer name", {field: right.replace(SLUG, SLUG + "x")}
        yield f"{field} of another number", {field: right.removesuffix(str(number)) + "72"}
        yield f"{field} that only starts like the right one", {field: right + "2"}
        yield f"{field} null", {field: None}
        # In Unicode the long s is an s of another letter case.
        yield f"{field} with a letter of no address", {field: right.replace("https", "http" + chr(0x17F))}


class Proposing(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.addCleanup(self.lab.close)

    def ends(self, disposition, writes=(), fixer=True, **how):
        """One run ends so, after exactly these writes, and its fixer started or not."""
        before = len(self.lab.writes())
        got, started = self.lab.run_once(**how)
        self.assertEqual(
            (got["disposition"], got["transmission"], self.lab.writes()[before:], started, got["number"] is not None),
            (disposition, "attempted" if disposition in ("created", "uncertain") else "not_sent", list(writes), fixer,
             disposition in ("created", "reused")), got)
        return got

    def goes_on(self, name=None, **how):
        """The run ends as G1, on this branch."""
        self.ends("created", WRITES, **how)
        self.assertEqual({*self.lab.read()["refs"]}, {"main", "other", name or branch()})

    def pages(self, *pages, newest=None):
        """The history is these pages, each a list or a (status, data), and then empty ones. The newest is by default the
        highest number in them."""
        pages = [page if isinstance(page, tuple) else (200, page) for page in pages]
        held = [one for _, page in pages if isinstance(page, list) for one in page
                if isinstance(one, dict) and type(one.get("number")) is int]
        newest, left = newest or (200, sorted(held, key=lambda one: one["number"])[-1:]), iter(pages)
        self.lab.start(twist=lambda rest, status, data: (
            newest if rest == "newest" else next(left, (200, [])) if rest == "page" else (status, data)))


class Proposal(Proposing):
    ORDINARY = [remote_pull(n, f"p{n}", "closed") for n in range(1, 101)]  # a full page of a person's

    def test_k1_k2_a_key_is_of_one_cleaner_repository_and_line_and_ignores_only_the_repositorys_letter_case(self):
        self.assertEqual(proposal.key("look", TARGET, FIRST), proposal.key("look", TARGET.upper(), FIRST))
        others = [("look", TARGET, line) for line in (FIRST, SECOND, FIRST + " ", FIRST.upper(), "\udcff", "\xff")]
        keys = {proposal.key(*one) for one in [*others, ("look-2", TARGET, FIRST), ("look", TARGET + "x", FIRST)]}
        self.assertEqual(len(keys), 8)
        for one in keys:
            self.assertRegex(one, r"\A[0-9a-f]{32}\Z")

    def test_g01_with_nothing_there_the_content_the_branch_and_the_pull_request_go_out_in_order_and_a_read_confirms(self):
        got = self.ends("created", WRITES)
        data, objects = self.lab.read(), proposal.prepare(self.lab.repo, "look", self.lab.fix())
        self.assertEqual((got["number"], got["url"]), (1, "https://github.com/Team/One/pull/1"))
        self.assertEqual(data["refs"], {"main": self.lab.base, "other": self.lab.base, branch(): objects["commit"][0]})
        root, listed = "/repos/Team/One", "/repos/Team/One/pulls?state=all&sort=created&direction="
        reads = [f"{listed}desc&per_page=1", f"{listed}asc&per_page=100&page=1", root,
                 f"{root}/git/matching-refs/heads/{branch()}", f"{root}/git/ref/heads/main"]
        # From the first write on the intent is on disk.
        self.assertEqual(data["log"], [*(["GET", path, False] for path in reads),
                                       *(["POST", root + path, True] for path in WRITES), ["GET", f"{root}/pulls/1", True]])
        self.assertEqual(self.lab.saved(), {
            "repository": TARGET, "base": "main", "base_commit": self.lab.base, "branch": branch(),
            "tree": objects["tree"][0], "commit": objects["commit"][0], "step": "pull", "number": 1})
        self.lab.start()  # two files that get the same bytes: a request for each
        both = {"src/a.py": b"", "src/b.py": b""}
        self.ends("created", ["/git/blobs", *WRITES], fix=lambda line: self.lab.fix(line, both))
        odd = "rel/\xe9 #1"  # a default branch whose name needs its escapes in an address
        self.lab.start(refs={odd: self.lab.base}, twist=replying("", lambda data: data | {"default_branch": odd}))
        self.ends("created", WRITES)

    def test_g02_g03_a_branch_at_its_commit_is_used_and_one_at_another_commit_blocks_and_is_named(self):
        self.lab.start(refs={branch(): self.lab.proposed(), branch(n=12): self.lab.tips[1]})
        self.ends("created", ["/pulls"])
        self.lab.start(refs={branch(): self.lab.base})
        self.assertIn(branch(), self.ends("blocked")["reason"])

    def test_g04_g05_h8_an_open_proposal_of_the_pair_is_pointed_at_and_no_fixer_starts(self):
        for row, one, found in (("G4", remote_pull(3, branch()), [FIRST]),
                                ("G5", remote_pull(3, branch(SECOND)), [FIRST, SECOND]),
                                ("H8", remote_pull(3, branch(), repo="team/One"), [FIRST])):
            with self.subTest(row):
                self.lab.start(remote_pull(2, "p"), one)
                got = self.ends("reused", fixer=False, found=found)
                self.assertEqual((got["number"], got["url"]), (3, "https://github.com/Team/One/pull/3"))

    def test_g06_g07_h7_only_a_branch_of_this_cleaner_in_this_repository_is_its_proposal(self):
        for row, one in (("G6", remote_pull(3, "person")), ("G7", remote_pull(3, branch(), repo="fork/One")),
                         ("H7 another cleaner", remote_pull(3, branch().replace("/look/", "/look-2/"))),
                         ("H7 a deleted fork", remote_pull(3, branch(), repo=None)),
                         ("H7 a refusal in a fork", remote_pull(3, branch(), "closed", repo="fork/One"))):
            with self.subTest(row):
                self.lab.start(one)
                self.goes_on(found=[SECOND, FIRST])  # the first in sorted order is chosen

    def test_g08_g09_g10_h3_h9_h10_a_refused_finding_is_not_proposed_again_and_another_one_is(self):
        for row, one in (("G8", remote_pull(3, branch(), "closed")),
                         ("G9 base", remote_pull(3, branch(), "closed", base="old")),
                         ("G9 answer", remote_pull(3, branch(), "closed", sha="9" * 40))):
            for refs in ({branch(): one["head"]["sha"]}, {}):  # the branch is still there, or deleted
                with self.subTest(row, refs=refs):
                    self.lab.start(one, refs=refs)
                    self.ends("local_only", fixer=False)
        for row, *pulls in (("G10", *self.ORDINARY, remote_pull(101, branch(), "closed")),
                            ("H3", *self.ORDINARY[:99], remote_pull(100, branch(), "closed"))):
            with self.subTest(row):
                self.lab.start(*pulls)
                self.ends("local_only", fixer=False)
        refusals = remote_pull(3, branch(), "closed"), remote_pull(4, branch(SECOND), "closed")
        self.lab.start(refusals[0])
        with self.subTest("H9"):
            self.goes_on(branch(SECOND), found=[FIRST, SECOND])
        self.lab.start(*refusals)
        with self.subTest("H10"):
            self.ends("local_only", fixer=False, found=[FIRST, SECOND])

    def test_g11_h1_h2_h4_a_history_that_fails_repeats_goes_on_or_cannot_be_read_sends_nothing(self):
        full, one = self.ORDINARY, remote_pull(101, "p", "closed")
        head, base = one["head"], one["base"]
        for row, page in {
                "G11 fails": (500, {}), "G11 no reply": (None, None), "G11 repeats": full,
                "G11 no branch": [one | {"head": less(head, "ref")}],
                "G11 branch null": [one | {"head": head | {"ref": None}}],
                "G11 branch empty": [one | {"head": head | {"ref": ""}}],
                "G11 a fork's branch no text": [one | {"head": head | {"ref": 5, "repo": None}}],
                "G11 no state": [less(one, "state")], "G11 no number": [less(one, "number")],
                "H4 no list": {}, "H4 no object": ["x"], "H4 state odd": [one | {"state": "odd"}],
                "H4 no merged_at": [less(one, "merged_at")], "H4 number true": [less(full[0], "url", "html_url") | {"number": True}],
                "H4 number 0": [less(one, "url", "html_url") | {"number": 0}],
                "H4 another base repository": [one | {"base": base | {"repo": {"full_name": "x/y"}}}],
                "H4 open and merged": [one | {"state": "open", "merged_at": "2026-01-01T00:00:00Z"}]}.items():
            with self.subTest(row):
                self.pages(full, page, newest=(200, [full[-1]]))
                self.ends("failed", fixer=False)
        for row, page in (("H1 repeats", full[:3]), ("H1 brings others", [one])):
            with self.subTest(row):
                self.pages(full[:3], page)
                self.ends("failed", fixer=False)
        with self.subTest("G11 without words"), mock.patch.object(proposal, "because", side_effect=OSError):
            self.pages({})
            try:
                self.assertEqual(self.ends("failed", fixer=False)["reason"], proposal.HISTORY)
            except OSError:
                self.fail("look raised")
        with self.subTest("H2"):
            self.pages(full, [full[99]])
            self.goes_on()

    def test_g12_h5_h6_a_merged_proposal_raises_n_unless_a_later_one_was_refused_or_the_branch_is_taken(self):
        merged = remote_pull(3, branch(), "merged")
        self.lab.start(merged)
        with self.subTest("G12"):
            self.goes_on(branch(n=2))
        self.lab.start(merged, remote_pull(4, branch(n=2), "closed"))
        with self.subTest("H6"):
            self.ends("local_only", fixer=False)
        self.lab.start(remote_pull(3, branch(n=2), "merged"))
        with self.subTest("H5"):
            self.ends("failed", fixer=False)

    def test_g13_g14_two_open_proposals_or_one_number_in_two_states_send_nothing(self):
        for other in (branch(SECOND), branch(n=2)):
            with self.subTest("G13", other=other):
                self.lab.start(remote_pull(3, branch()), remote_pull(4, other))
                self.ends("failed", fixer=False)
        merged = remote_pull(3, branch(), "merged")
        for state in ("open", "closed"):
            with self.subTest("G14", state=state):
                self.lab.start(merged, remote_pull(3, branch(), state))
                self.ends("failed", fixer=False)
        self.lab.start(merged, merged)
        with self.subTest("G14 alike"):
            self.goes_on(branch(n=2))

    def test_g15_g16_the_default_branch_may_move_after_its_last_read_and_not_before(self):
        def moves(where):  # just after this request was answered
            def twist(rest, status, data):
                if rest == where:
                    self.lab.move()
                return status, data
            return twist

        with self.subTest("G15"):
            self.lab.start(twist=moves(f"/git/matching-refs/heads/{branch()}"))
            self.ends("blocked")
        for where in ("/git/ref/heads/main", *WRITES):
            with self.subTest("G16", where=where):
                self.lab.start(twist=moves(where))
                self.ends("created", WRITES)
                refs = self.lab.read()["refs"]
                parents = git(self.lab.bare, "rev-parse", f"{refs[branch()]}^@").decode().split()
                self.assertEqual((refs["main"], parents), (self.lab.tips[1], [self.lab.tips[0]]))

    def test_g17_g18_one_answer_gives_one_commit_and_another_answer_another_commit_on_the_same_branch(self):
        one, again, other = (proposal.prepare(self.lab.repo, "look", self.lab.fix(files={"src/a.py": data}))
                             for data in (b"print(1)\n", b"print(1)\n", b"\nprint(1)\n"))
        self.assertEqual(one, again)
        self.assertNotEqual(one["tree"][0], other["tree"][0])
        self.assertNotEqual(one["commit"][0], other["commit"][0])
        made = []
        for data, version in ((b"print(1)\n", REVISION), (b"print(1)\n", "f" * 40), (b"\nprint(1)\n", "f" * 40)):
            self.lab.start()
            self.ends("created", WRITES, fix=lambda line: self.lab.fix(line, {"src/a.py": data}), version=version)
            made.append(self.lab.read()["refs"][branch()])
        self.assertEqual(made, [one["commit"][0], one["commit"][0], other["commit"][0]])

    def test_g19_only_the_named_files_bytes_differ_and_a_path_that_is_no_regular_file_is_refused(self):
        (self.lab.repo / "many").mkdir()
        for n in range(3000):
            (self.lab.repo / f"many/f{n}").write_text(str(n))
        (self.lab.repo / "src/\xe9 x.py").write_bytes(b"import os\n")
        base = self.lab.commit()
        files = {"src/a.py": b"print(1)\r\n", "src/sub/c.sh": b"x", "many/f7": b"", "src/\xe9 x.py": b"y"}
        git(self.lab.bare, "fetch", "-q", str(self.lab.repo), "main")
        self.lab.start(refs={"main": base})
        self.lab.base = base
        self.ends("created", ["/git/blobs"] * 3 + WRITES, fix=lambda line: self.lab.fix(line, files))
        made = self.lab.read()["refs"][branch()]
        changed = git(self.lab.bare, "diff-tree", "-r", "--no-renames", "-z", base, made).decode().split("\0")[:-1]
        self.assertEqual({path: info.split()[:2] for info, path in zip(changed[::2], changed[1::2])},
                         {path: [":100755", "100755"] if path.endswith(".sh") else [":100644", "100644"] for path in files})
        for path, data in files.items():
            self.assertEqual(git(self.lab.bare, "cat-file", "blob", f"{made}:{path}"), data)
        # A submodule at a commit that is in the repository itself, and has src/a.py.
        git(self.lab.repo, "update-index", "--add", "--cacheinfo", f"160000,{base},src/own")
        git(self.lab.repo, "commit", "-qm", "x")
        self.lab.base = git(self.lab.repo, "rev-parse", "HEAD").decode().strip()
        for path, mode in (("src/link", "120000"), ("src/link", "100644"), ("src/mod", "100644"), ("src", "100644"),
                           ("no.py", "100644"), ("src/a.py/x", "100644"), ("src/a.py", "100755"),
                           ("src/own/src/a.py", "100644")):
            with self.subTest(path, mode=mode), self.assertRaises(cleaner.Refused):
                proposal.prepare(self.lab.repo, "look", self.lab.fix()._replace(files={path: File(b"x", mode, False)}))
        with self.assertRaisesRegex(cleaner.Refused, "SHA-1"):
            proposal.prepare(self.lab.repo, "look", self.lab.fix()._replace(commit="1" * 64))

    def test_g20_the_text_says_what_the_owner_needs_and_nothing_of_the_target_works_in_it(self):
        change = self.lab.fix("@someone [x](http://e.com) `a` <b>#1</b>‮\x1b[1m\udcff\n# x",
                              {"src/a.py": b"1", "src/@me #2.py": b"2"})
        change.files["src/a.py"] = File(b"1", "100644", True)
        title, body = proposal.text("look", change, "c" * 40, REVISION)
        self.assertEqual(title, "Cleaner look: correct one finding")
        self.assertEqual(body, f"""The cleaner `look` proposes a correction of one finding:

    @someone [x](http://e.com) `a` <b>#1</b>\\u202e\\x1b[1m\\udcff\\n# x

It changes these files and no other:

    src/a.py
    src/@me #2.py

This repository protects these of them:

    src/a.py

Before the change the cleaner's check printed 2 finding(s), this one among them. After it, on the same commit, the \
check printed 1: this one is gone and none is new. That does not show that the correction is right, and no test of this \
repository was run.

The engine's revision, the base commit and the proposed commit:

    {REVISION}
    {self.lab.base}
    {'c' * 40}

Merge it to accept the correction. Close it without merging to refuse it: this finding is then never proposed again.""")
        _, body = proposal.text("look", self.lab.fix(), "c" * 40, REVISION)
        self.assertIn("\n\nThis repository protects none of them.\n\nBefore", body)
        with self.assertRaises(cleaner.Refused):
            proposal.text("look", self.lab.fix("x" * 65536), "c" * 40, REVISION)
        got = self.ends("failed", fix=lambda line: self.lab.fix("x" * 65536))
        self.assertEqual(got["reason"], proposal.PREPARING)  # no error but GitHub's is quoted

    def test_g21_g22_the_later_read_takes_any_state_and_no_other_base_branch(self):
        for state in ("closed", "merged"):
            ended = less(remote_pull(1, "x", state), "head", "base")
            with self.subTest("G21", state=state):
                self.lab.start(twist=replying("/pulls/1", lambda data: data | ended))
                self.ends("created", WRITES)

        def other(data):
            return data | {"base": data["base"] | {"ref": "other"}}

        self.lab.start(twist=lambda rest, status, data: (status, other(data) if rest in ("/pulls", "/pulls/1") else data))
        self.ends("uncertain", WRITES)  # the reply and the read agree with each other, not with what was asked
        self.lab.start(twist=replying("/pulls/1", other))
        self.ends("uncertain", WRITES)

    def test_h11_h12_h14_the_reading_must_reach_the_newest_pull_request(self):
        full, no = self.ORDINARY, remote_pull(101, branch(), "closed")
        for row, page, newest in (("H11 a full page", full, no), ("H11 a short page", full[:99], no),
                                  ("H11 no page", [], full[0])):
            with self.subTest(row):
                self.pages(page, newest=(200, [newest]))
                self.ends("failed", fixer=False)
        for row, newest in {"500": (500, {}), "no reply": (None, None), "no list": (200, {}), "two entries": (200, full[1:3]),
                            "no object": (200, ["x"]), "no number": (200, [less(full[2], "number")]),
                            "empty": (200, [])}.items():
            with self.subTest("H12", newest=row):
                self.pages(full[:3], newest=newest)
                self.ends("failed", fixer=False)
        self.pages(newest=(200, {}))
        with self.subTest("H12", newest="no list, and no page"):
            self.ends("failed", fixer=False)
        self.lab.start()
        with self.subTest("H12 both empty"):
            self.goes_on()

        def then(*pulls):  # what a person does once the newest was read
            def twist(rest, status, data):
                if rest == "newest":
                    self.lab.change(pulls=pulls)
                return status, data
            return twist

        self.lab.start(full[0], twist=then(full[0], remote_pull(2, "p")))
        with self.subTest("H14 opens one"):
            self.goes_on()
            self.assertEqual(self.lab.read()["pulls"][-1]["number"], 3)
        self.lab.start(full[0], twist=then(full[0], remote_pull(2, branch())))
        with self.subTest("H14 the one that opens is read"):
            self.assertEqual(self.ends("reused", fixer=False)["number"], 2)
        self.lab.start(full[0], remote_pull(2, branch()), twist=then(full[0], remote_pull(2, branch(), "closed")))
        with self.subTest("H14 closes the newest"):
            self.ends("local_only", fixer=False)

    def test_h13_a_refusal_with_one_unreadable_field_is_no_other_persons_pull_request(self):
        no = remote_pull(3, branch(), "closed")

        def of(repo):
            return no | {"head": no["head"] | {"repo": repo}}

        for row, entry in {
                "name empty": of({"full_name": ""}), "name null": of({"full_name": None}), "no name": of({}),
                "name One": of({"full_name": "One"}), "name Team/One?": of({"full_name": "Team/One?"}), "repo []": of([]),
                **{f"merged_at {at!r}": no | {"merged_at": at} for at in (
                    False, "", 0, "x", "2026-01-01", "2026-13-01T00:00:00Z", "2026-1-1T0:0:0Z")}}.items():
            with self.subTest("H13", entry=row):
                self.pages([entry], newest=(200, [no]))
                self.ends("failed", fixer=False)
        self.pages([no])
        with self.subTest("H13 no field changed"):
            self.ends("local_only", fixer=False)
        for repo in (None, {"full_name": "a_b/x.y"}):
            with self.subTest("H13 a fork", repo=repo):
                self.pages([of(repo)])
                self.goes_on()

    def test_h15_an_entry_whose_address_names_another_place_sends_nothing(self):
        one = remote_pull(1, "p", "closed")
        for wrong, fields in misplaced(1):
            for row, page, newest in (("an entry", one | fields, one), ("the newest", one, one | fields)):
                with self.subTest(f"H15 {row}", wrong=wrong):
                    self.pages([page], newest=(200, [newest]))
                    self.ends("failed", fixer=False)


class ProposalSweepAnswers(Proposing):
    """The rows of the table of failures that need no failing call. -k ProposalSweep runs them too, on any Python."""

    def answers(self, row, where, reply, disposition, writes=(), refs=None):
        with self.subTest(row, where=where):
            self.lab.start(refs=refs, twist=replying(where, reply))
            return self.ends(disposition, writes)

    def step(self, step):
        """How far the saved intent says it came, and whether the confirming read went out."""
        self.assertEqual((self.lab.saved()["step"], "number" in self.lab.saved()), (step, step == "pull"))
        self.assertEqual(self.lab.read()["log"][-1][0], "GET" if step == "pull" else "POST")

    def test_x9_a_read_before_the_intent_that_fails_or_names_another_place_sends_nothing(self):
        def at(name, **fields):
            return {"ref": f"refs/heads/{name}", "object": {"type": "commit", "sha": self.lab.base}} | fields

        about = {"full_name": SLUG, "default_branch": "main"}
        for where, wrong in (
                ("", [[], {}, less(about, "full_name"), less(about, "default_branch"), about | {"full_name": "x/y"}]),
                (f"/git/matching-refs/heads/{branch()}", [{}, None, [{}], [at("x")]]),
                ("/git/ref/heads/main", [[], {}, less(at("main"), "ref"), less(at("main"), "object"), at("other")])):
            for reply in ((500, {}), (404, {}), (None, None), *((200, data) for data in wrong)):
                self.answers(f"X9 {reply}", where, reply, "failed")
                self.assertIsNone(self.lab.saved())

    def test_x10_content_that_github_names_otherwise_or_refuses_asks_for_no_branch(self):
        for number, where in enumerate(WRITES[:3], 1):
            for reply in ((201, {"sha": "9" * 40}), (201, {}), (201, []), (422, {}), (None, None)):
                self.answers(f"X10 {reply}", where, reply, "failed", WRITES[:number])
                self.step("intent")

    def test_x11_a_branch_that_github_names_otherwise_or_refuses_asks_for_no_pull_request(self):
        right = {"ref": f"refs/heads/{branch()}", "object": {"type": "commit", "sha": self.lab.proposed()}}
        for reply in ((201, right | {"ref": "refs/heads/x"}), (201, right | {"object": {"type": "commit", "sha": "9" * 40}}),
                      (201, {}), (201, []), (422, {}), (None, None)):
            self.answers(f"X11 {reply}", "/git/refs", reply, "uncertain", WRITES[:4])
            self.step("intent")

    def test_x12_x13_x14_x17_a_pull_request_that_the_reply_or_the_read_shows_otherwise_is_never_created(self):
        right = remote_pull(1, branch(), sha=self.lab.proposed())
        base, head = right["base"], right["head"]
        wrong = {"base branch": right | {"base": base | {"ref": "other"}},
                 "base repository": right | {"base": base | {"repo": {"full_name": "x/y"}}},
                 "branch": right | {"head": head | {"ref": "x"}}, "commit": right | {"head": head | {"sha": "9" * 40}},
                 "head repository": right | {"head": head | {"repo": {"full_name": "x/One"}}},
                 "head repository null": right | {"head": head | {"repo": None}},
                 "no number": less(right, "number"), "no head": less(right, "head"), "no object": ["x"]}
        for where, rows, bad, step in (("/pulls", ("X12", "X17"), 422, "branch"), ("/pulls/1", ("X14", "X17"), 404, "pull")):
            for what, reply in {**{what: (201 if where == "/pulls" else 200, data) for what, data in wrong.items()},
                                "refused": (bad, {}), "500": (500, {}), "no reply": (None, None)}.items():
                got = self.answers(f"{rows[0]} {what}", where, reply, "uncertain", WRITES)
                self.step(step)
                if what == "500":  # and nothing of what cleaner.github says of an issue
                    self.assertRegex(got["reason"], r"looks \(GitHub answered (GET|POST) with status 500\)$")
            for what, fields in misplaced(1):
                self.answers(f"{rows[1]} {what}", where, lambda data: data | fields, "uncertain", WRITES)
                self.step(step)
        another = remote_pull(2, branch(), sha=self.lab.proposed())
        self.answers("X13", "/pulls", (201, another), "uncertain", WRITES)
        self.step("pull")
        self.answers("X14 another number", "/pulls/1", (200, another), "uncertain", WRITES)

    def test_x9_x17_a_letter_that_only_unicode_takes_for_one_of_the_name_names_another_repository(self):
        name = "Team/Site-Kit"  # Team/One has no letter with such a twin

        def request(method, path, payload=None):
            answer = cleaner.github(method, path.replace(name, SLUG), "inert", payload)
            return json.loads(json.dumps(answer).replace(SLUG, name))

        self.enterContext(mock.patch.object(self.lab, "request", request))
        self.enterContext(mock.patch(f"{__name__}.TARGET", f"github.com/{name}"))
        self.ends("created", WRITES)
        dotless, kelvin = name.replace("i", chr(0x131)), name.replace("K", chr(0x212A))
        for where in ("/pulls", "/pulls/1"):
            self.answers("X17", where, lambda data: data | {"html_url": data["html_url"].replace(SLUG, dotless)},
                         "uncertain", WRITES)
        self.answers("X9", "", lambda data: data | {"full_name": kelvin}, "failed")

    def test_x18_a_commit_of_the_right_hash_and_another_tree_or_parent_asks_for_no_branch(self):
        base, other = {"sha": self.lab.base}, {"sha": "8" * 40}
        for fields in ({"tree": other}, {"tree": None}, {"parents": [other]}, {"parents": []}, {"parents": [base, other]}):
            self.answers(f"X18 {fields}", "/git/commits", lambda data: data | fields, "failed", WRITES[:3])

    def test_x19_an_answer_whose_url_names_another_repository_stops_the_send_there(self):
        away = {"url": "https://api.github.com/repos/Else/Where/git/x"}
        for where, disposition, writes in (
                ("", "failed", []), ("/git/ref/heads/main", "failed", []), ("/git/blobs", "failed", WRITES[:1]),
                ("/git/trees", "failed", WRITES[:2]), ("/git/commits", "failed", WRITES[:3]),
                ("/git/refs", "uncertain", WRITES[:4])):
            self.answers("X19", where, lambda data: data | away, disposition, writes)
        for name in (branch(), branch(n=12)):  # the exact entry, and one of a longer name
            self.answers(f"X19 {name}", f"/git/matching-refs/heads/{branch()}", lambda data: [data[0] | away], "failed",
                         refs={name: self.lab.proposed()})

    def test_x20_a_list_with_a_branch_not_asked_for_or_at_no_readable_commit_sends_nothing(self):
        def at(name, sha=self.lab.proposed(), kind="commit"):
            return {"ref": f"refs/heads/{name}", "object": {"type": kind, "sha": sha}}

        for row, listed in {"another": [at("other")], "another beside it": [at("other"), at(branch())],
                            "sha null": [at(branch(), None)], "39 digits": [at(branch(), "1" * 39)],
                            "a tag": [at(branch(), kind="tag")], "no object": ["x"], "no ref": [{}]}.items():
            self.answers(f"X20 {row}", f"/git/matching-refs/heads/{branch()}", (200, listed), "failed",
                         refs={branch(): self.lab.proposed()})
        self.answers("X20 request 3", "/git/ref/heads/main", (200, at("main", None)), "failed")

    def test_x21_absent_addresses_other_letter_case_and_a_longer_branch_are_no_contradiction(self):
        def bare(data):
            if isinstance(data, list):
                return [bare(one) for one in data]
            fields = less(data, "url", "html_url", "tree", "parents") if isinstance(data, dict) else None
            return data if fields is None else {name: bare(value) for name, value in fields.items()}

        def shouted(data):
            if isinstance(data, list):
                return [shouted(one) for one in data]
            return data | {field: data[field].replace(SLUG, SLUG.upper()).replace("https://", "HTTPS://")
                           for field in ("url", "html_url") if field in data}

        for row, change in (("absent", bare), ("other letter case", shouted)):
            with self.subTest("X21", addresses=row):
                self.lab.start(remote_pull(1, "p"), twist=lambda rest, status, data: (status, change(data)))
                self.ends("created", WRITES)
        self.lab.start(refs={branch(n=12): self.lab.tips[1]})
        with self.subTest("X21 -12 for -1"):
            self.ends("created", WRITES)

    def test_n1_to_n6_the_run_after_a_released_slot_goes_by_what_github_holds(self):
        def pull(state):
            return remote_pull(1, branch(), state, sha=self.lab.proposed())

        there = {branch(): self.lab.proposed()}
        for row, pulls, refs, stands, moved in (
                ("N1", [], {}, ("created", WRITES), ("created", WRITES)),
                ("N2", [], there, ("created", ["/pulls"]), ("blocked",)),
                ("N4", [pull("open")], there, ("reused", [], False), ("reused", [], False)),
                ("N5", [pull("closed")], there, ("local_only", [], False), ("local_only", [], False)),
                ("N6", [pull("merged")], there, ("created", WRITES), ("created", WRITES))):
            for tip, end in zip(self.lab.tips, (stands, moved)):
                with self.subTest(row, moved=tip != self.lab.tips[0]):
                    self.lab.start(*pulls, refs=refs | {"main": tip})
                    self.lab.base = tip
                    self.ends(*end)
                    if end == ("blocked",):
                        self.assertIn(branch(), self.ends(*end)["reason"])  # and so at each later run
                    self.assertEqual(branch(n=2) in self.lab.read()["refs"], row == "N6")
        with self.subTest("N1 content that no branch names"):
            self.lab.start(twist=replying("/git/commits", (None, None)))
            self.ends("failed", WRITES[:3])
            self.lab.twist = lambda rest, status, data: (status, data)
            self.ends("created", WRITES)
        with self.subTest("N3"):
            self.lab.start(refs=there)
            got = self.ends("blocked", fix=lambda line: self.lab.fix(line, {"src/a.py": b"another answer\n"}))
            self.assertIn(branch(), got["reason"])
            self.ends("created", WRITES, found=[SECOND])
            self.assertEqual(self.lab.read()["refs"][branch()], there[branch()])


class Send(sweeps.Stage if sweeps else object):
    """look and then send of a fixed change. shape changes the reply to request 8; there says that the branch exists."""
    modules = (proposal, cleaner, routine)

    def __init__(self, shape=None, there=False):
        self.lab, self.shape, self.there = Lab(), shape, there
        self.out = self.lab.out

    def reset(self):
        self.lab.start(refs={branch(): self.lab.proposed()} if self.there else None,
                       twist=self.shape and replying("/pulls", self.shape))

    def only(self, calls):
        """With an odd reply, only from request 8 on."""
        requests = [number for number, call in enumerate(calls) if call[:2] == ("proposal.send", "request")]
        return range(requests[7] if self.shape else 0, len(calls))

    def close(self):
        self.lab.close()

    def note(self):
        data = self.lab.read()
        return {"refs": data["refs"], "pulls": len(data["pulls"]), "writes": self.lab.writes()}

    def act(self):
        return self.lab.run_once()[0]

    def facts(self, end):
        """What is left, and two later runs with the default branch where it was, then two with it moved."""
        left, data, after = self.note(), self.lab.read(), []
        self.lab.twist = lambda rest, status, data: (status, data)
        for tip in self.lab.tips:
            self.lab.change(**data | {"refs": data["refs"] | {"main": tip}})
            self.lab.base = tip
            for _ in range(2):
                after.append((sweeps.apart(self.act, self.out), self.note()))
        return end, left, after


ENDS = {"X1": "failed", "X2": "blocked", "X3": "failed", **dict.fromkeys(("X4", "X5", "X6", "X7", "X8"), "uncertain")}


def rows(calls, there):
    """The row of each call, from the order of send's own calls and from what the destination has received."""
    row = "X1"
    for (function, called, _), note in calls:
        own = function == "proposal.send"
        asks = own and called == "request"
        if note["pulls"]:
            row = "X8" if row == "X8" or asks else "X7"
        elif "/git/refs" in note["writes"]:
            row = "X6" if row == "X6" or asks else "X5"
        elif row == "X1" and own and called == "record":
            row = "X2"
        elif row == "X2" and own:
            row = "X6" if there else "X3"
        elif row == "X3" and asks and note["writes"][-1:] == ["/git/commits"]:
            row = "X4"
        yield row


@unittest.skipUnless(sweeps, "sys.monitoring, which names each call, is new in Python 3.12")
class ProposalSweep(unittest.TestCase):
    """An error, and a kill, at each call of a run. After each trial four later runs show that nobody proposes it twice."""

    def sweep(self, held, last="created", **how):
        """held is the rows that the calls must cover, and last is how the run ends without a failure."""
        calls, (end, whole, _), trials = sweeps.sweep(lambda: Send(**how))
        self.assertEqual(end[1]["disposition"], last)
        row, wrong = list(rows(calls, how.get("there"))), []
        self.assertEqual({row[number] for number, _, _ in trials}, set(held.split()))
        for number, fault, (end, left, after) in trials:
            (function, called, _), note = calls[number]
            # Two errors change nothing: a connection that does not close, and a leftover that is not there.
            free = fault != sweeps.KILL and (called, fault if called == "unlink" else None) in (
                ("close", None), ("unlink", FileNotFoundError)) and function in ("cleaner.github", "routine._save")
            told = end[1]["disposition"] if end[0] == "returned" else end[0]
            good = "killed" if fault == sweeps.KILL else last if free else ENDS[row[number]]
            nexts = (["reused"] * 4 if left["pulls"] else  # table N: twice where the default branch was, twice once it moved
                     ["created", "reused", "blocked", "blocked"] if branch() in left["refs"] else ["created", "reused"] * 2)
            if ((told, left) != (good, whole if free else note)
                    or [run[0] == "returned" and run[1]["disposition"] for run, _ in after] != nexts
                    or any(look["pulls"] > 1 or look["refs"]["other"] != whole["refs"]["other"]
                           or {*look["refs"]} - {"main", "other", branch()} for _, look in after)):
                wrong.append((number, row[number], function, called, fault, (told, left), (good, note), after, nexts))
        self.assertEqual(wrong[:2], [], f"{len(wrong)} of {len(trials)} trials")

    def test_x1_to_x8_a_failure_at_any_call_ends_as_its_row_and_never_gives_a_second_pull_request(self):
        self.sweep("X1 X2 X3 X4 X5 X6 X7 X8")

    def test_x16_the_same_when_the_branch_was_there(self):
        self.sweep("X1 X2 X6 X7 X8", there=True)

    def test_x15_a_contradictory_reply_and_then_a_failure(self):
        self.sweep("X6 X7", "uncertain", shape=lambda made: made | {"base": made["base"] | {"ref": "other"}})

    def test_x15_a_reply_with_a_number_alone_and_then_a_failure(self):
        self.sweep("X6 X7", "uncertain", shape=lambda made: {"number": made["number"]})

    def test_x15_a_reply_that_is_no_object_and_then_a_failure(self):
        self.sweep("X6 X7", "uncertain", shape=lambda made: ["x"])


if __name__ == "__main__":
    unittest.main()
