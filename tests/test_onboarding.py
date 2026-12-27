import base64
import contextlib
import io
import json
import os
import tomllib
import unittest
from unittest import mock

import cleaner
import onboarding


def repo(name, owner="team", **overrides):
    return {"owner": {"login": owner}, "full_name": f"{owner}/{name}", "default_branch": "trunk",
            "archived": False, "disabled": False, "permissions": {"push": True}, **overrides}


BRANCH = {"commit": {"sha": "abc", "commit": {"tree": {"sha": "tree"}}}}
TREE = {"truncated": False, "tree": [{"path": "a.md", "mode": "100644"}]}


class Onboard(unittest.TestCase):
    def call(self, responses, answers=(), args=("onboard", "--owner", "Team")):
        out = io.StringIO()
        with mock.patch("onboarding.request", side_effect=responses) as api, \
                mock.patch("builtins.input", side_effect=answers), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cleaner.main(["cleaner.py", *args])
        return code, out.getvalue(), [call for call in api.call_args_list if call.args[0] != "GET"]

    def test_only_approved_repositories_get_a_config_pr(self):
        repos = [repo("old", archived=True), repo("x", "other"), repo("read", permissions={"push": False}),
                 repo("done"), repo("no-docs"), repo("skip"), repo("wrong"), repo("one"), repo("two")]
        configured = {"truncated": False, "tree": [{"path": ".cleaners.toml", "mode": "120000"}]}
        no_docs = {"truncated": False, "tree": [{"path": "a.md", "mode": "120000"}]}
        responses = [repos, BRANCH, configured, BRANCH, no_docs, BRANCH, TREE, BRANCH, TREE]
        for n in (1, 2):
            responses.extend([BRANCH, TREE, {}, {}, {"html_url": f"https://github.com/team/r/pull/{n}"}])
        code, out, writes = self.call(responses, ["", "both", "yes", "codex", "team/one", "claude", "team/two"])
        self.assertEqual(code, 0, out)
        self.assertIn("already has", out)
        self.assertIn("no tracked .md", out)
        self.assertEqual(len(writes), 6)
        for (name, provider), (ref, put, pr) in zip([("one", "codex"), ("two", "claude")], [writes[:3], writes[3:]]):
            root = f"/repos/team/{name}"
            self.assertEqual(ref, mock.call("POST", root + "/git/refs", ref="refs/heads/task/cleaners-init", sha="abc"))
            self.assertEqual(put.args, ("PUT", root + "/contents/.cleaners.toml"))
            self.assertNotIn("sha", put.kwargs)
            self.assertEqual(put.kwargs["branch"], onboarding.BRANCH)
            rules = tomllib.loads(base64.b64decode(put.kwargs["content"]).decode())
            self.assertEqual(cleaner.validate.check_rules(rules), [])
            self.assertEqual(rules["privacy"]["providers"], [provider])
            self.assertEqual(rules["cleaners"], {"docs-refs": {"enabled": True, "level": "shadow"}})
            self.assertEqual(pr.args, ("POST", root + "/pulls"))
            self.assertEqual((pr.kwargs["base"], pr.kwargs["head"]), ("trunk", onboarding.BRANCH))

    def test_failure_does_not_replace_a_branch_or_stop_the_batch(self):
        responses = [[repo("a"), repo("b"), repo("c")], BRANCH, dict(TREE, truncated=True),
                     BRANCH, TREE, OSError("HTTP 422"), BRANCH, TREE, {}, {}, {"html_url": "pr-created"}]
        code, out, writes = self.call(responses, ["both", "team/b", "claude", "team/c"])
        self.assertEqual(code, 1)
        self.assertIn("incomplete", out)
        self.assertIn("HTTP 422", out)
        self.assertIn("pr-created", out)
        self.assertEqual(len(writes), 4)
        self.assertEqual(writes[1].args[1], "/repos/team/c/git/refs")

    def test_a_single_origin_uses_the_remote_tree_and_needs_confirmation(self):
        with mock.patch("cleaner.target_repo"), mock.patch("cleaner.repo_name", return_value="github.com/team/project"):
            code, out, writes = self.call([repo("project"), BRANCH, TREE], ["claude", EOFError()],
                                          ("init", "target", "--pr"))
        self.assertEqual(code, 0, out)
        self.assertIn("Cancelled", out)
        self.assertEqual(writes, [])

    def test_failed_file_creation_never_opens_a_pr(self):
        responses = [[repo("a")], BRANCH, TREE, {}, OSError("HTTP 409")]
        code, out, writes = self.call(responses, ["claude", "team/a"])
        self.assertEqual(code, 1)
        self.assertEqual(len(writes), 2)
        self.assertIn("review that branch", out)
        self.assertIn("HTTP 409", out)

    def test_invalid_config_is_not_published(self):
        with mock.patch.object(cleaner.validate, "check_rules", return_value=["bad rules"]):
            code, out, writes = self.call([[repo("a")], BRANCH, TREE], ["both"])
        self.assertEqual(code, 1)
        self.assertIn("bad rules", out)
        self.assertEqual(writes, [])

    def test_pages_and_redirects(self):
        with mock.patch("onboarding.request", side_effect=[[repo("x", archived=True)] * 100, [repo("second")]]) as api:
            self.assertEqual(list(onboarding.repositories("team")), [repo("second")])
            self.assertIn("&page=2&", api.call_args.args[1])
        with mock.patch.dict(os.environ, {"GH_TOKEN": "private"}, clear=True), \
                mock.patch("http.client.HTTPSConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 302
            with self.assertRaisesRegex(OSError, "HTTP 302") as error:
                onboarding.request("GET", "/user/repos")
            self.assertNotIn("private", str(error.exception))
            connect.assert_called_once_with("api.github.com", timeout=30)
            response.status = 201
            response.read.return_value = b'{"ok":true}'
            self.assertEqual(onboarding.request("POST", "/example", title="test"), {"ok": True})
            self.assertEqual(json.loads(conn.request.call_args.args[2]), {"title": "test"})

    def test_missing_credentials_or_bad_owner_make_no_requests(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("http.client.HTTPSConnection") as connect:
            for owner in ("team", "a/b"):
                with self.assertRaises(OSError):
                    list(onboarding.repositories(owner))
            connect.assert_not_called()
