"""Say what happened to a report: name a run's disposition and confirm a lost issue without writing.

cleaner.open_issue stays the only publisher. This module records what it is about to send and only reads afterwards.
A run that sent anything is uncertain, even when GitHub answered with success. Only reconcile can turn it into created.

A receipt is a dict: `disposition`, `transmission`, `url` (set only when the issue is confirmed), `reason` (set only when
uncertain) and `simulated`.
- disposition: noop, local_only, created, reused, blocked, failed, uncertain. Uncertain means the issue may exist: hold the
  pair, never run it again, and call reconcile.
- transmission: not_sent (the write never started), attempted (it started, whatever came back) or unknown (nobody saw).
  A blocked or failed receipt always has not_sent, so it ends only its own slot.

For the caller, one recording per pair and slot:
1. record saves the report durably as the pair's open intent and raises when it cannot, or when the pair already has one.
   Nothing is sent then, and the receipt is blocked. Drop what this slot saved, never the earlier intent, which still holds.
2. After the run, even one that raised, save `transmission` and `claimed` beside the intent before anything else. A run that
   raised has no ledger entry: settle it as {"outcome": "failed", "level": ...}.
3. After a restart, an intent without a saved transmission is unknown. Reconcile with the saved `claimed` exactly as it was:
   {} only when no reply was kept, None when one came but could not be kept, which holds the pair.
4. A run that found its report already open is reused only when every page confirms that one issue, so give settle the
   recording's `read` and, as `label`, the label its rule asked for or None. Otherwise the receipt is failed, although the
   run's own output names the issue. Its ledger entry says reported, with no number or address.
"""
import re

import cleaner

IDENTITY = ("id", "node_id", "number", "url", "repository_url", "html_url")  # how GitHub names one issue


def receipt(disposition, transmission, simulated, url=None, reason=None):
    return {"disposition": disposition, "transmission": transmission, "url": url, "reason": reason, "simulated": simulated}


def held(transmission, simulated, reason):
    """The receipt of a report that may have been sent. It never says not_sent."""
    return receipt("uncertain", "attempted" if transmission == "attempted" else "unknown", simulated, reason=reason)


def recording(github, record):
    """cleaner.github for one attempt, but record gets the exact report before the write. When record raises, nothing is sent.

    `transmission` on the result is not_sent until record has returned, and attempted from just before the write starts.
    `claimed` holds what the reply to the write said names the issue, kept before open_issue can refuse that reply. It is
    None from the start of the write until that is known, and {} when github raised or its reply names nothing.
    `read` gives settle the answer this attempt already got from a path, or GETs it now.
    open_issue reads its pages through here, so a list of issues that repeats ends its search too, before any write.
    """
    answers, used, seen = {}, None, set()

    def read(path):
        return answers[path] if path in answers else github("GET", path, used)

    def transport(method, path, token, payload=None):
        nonlocal used
        if method != "GET":
            if transport.transmission != "not_sent":
                raise cleaner.Refused("this attempt already sent a report; nothing more was sent")
            try:
                record({"path": path, **payload})
            except Exception as error:  # a full disk or a locked database is a refusal too, and the runner must see one
                raise cleaner.Refused(f"could not save the report first, so nothing was sent: {error}") from error
            # None from before the send, so that no error between the reply and its names can pass for a lost reply.
            transport.claimed, transport.transmission = None, "attempted"
            try:
                answer = github(method, path, token, payload)
            except BaseException:  # no reply came
                transport.claimed = {}
                raise
            transport.claimed = ({key: answer[key] for key in IDENTITY if answer.get(key) is not None}
                                 if isinstance(answer, dict) else {})
            return answer
        answer = github(method, path, token, payload)
        answers[path], used = answer, token
        if "/issues?" in path and isinstance(answer, list):
            check_progress(answer, seen)
        return answer
    transport.transmission, transport.claimed, transport.read = "not_sent", {}, read
    return transport


def settle(entry, transmission, url, *, simulated, read=None, label=...):
    """The receipt of a finished run: its ledger entry, its recording's transmission, and the URL open_issue returned.

    read is the recording's, and label is the one the run's rule asked for, None when it asked for none. Without both no
    reuse is confirmed: a caller that leaves label out has not said that none was asked.
    """
    outcome = entry["outcome"]
    if transmission == "not_sent":
        if outcome == "reported" and entry["level"] == "shadow":
            return receipt("local_only", transmission, simulated)
        if outcome == "reported" and url:
            try:
                return receipt("reused", transmission, simulated, reused(url, read, label))
            except Exception:  # nothing was sent, so any doubt ends this slot alone
                return receipt("failed", transmission, simulated)
        if outcome in ("noop", "blocked", "failed"):
            return receipt(outcome, transmission, simulated)
        transmission = "unknown"  # a report without a write or an issue contradicts itself
    return held(transmission, simulated, "the issue may exist, but no later read has confirmed it")


def reused(url, read, label):
    """url, once every page confirms the issue that open_issue stopped at. Raises on any doubt."""
    if label is not None and not label:  # it would turn the label check off; settle's default is no label's name
        raise cleaner.Undelivered("the caller did not say which label was asked")
    slug, number = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/issues/([0-9]+)", url).groups()
    path = f"/repos/{slug}/issues"
    issues = listed(path, read)
    # open_issue matched this issue's text, so it is what the report holds.
    found = next(issue for issue in issues if issue["number"] == int(number))
    expected = {"path": path, "title": found["title"], "body": text(found), "labels": [label] if label else []}
    return confirm(expected, issues, {"html_url": url})


def reconcile(expected, get, *, claimed, transmission, simulated):
    """Look for the report that recording saved. get(path) returns GitHub's JSON, so nothing here can write.

    claimed is that of the run's recording. It can only rule an issue out, never confirm one.
    open_issue cannot do this: it stops at the first match, needs the old default branch tip, and writes when none matches.
    An absent issue stays uncertain, because GitHub may list it later or someone may have closed it.
    A report that was not_sent stays blocked: an issue that holds the same text is not this report's.
    """
    if transmission == "not_sent":
        return receipt("blocked", transmission, simulated)
    try:
        url = confirm(expected, listed(expected["path"], get), claimed)
    except Exception as error:  # any doubt holds the pair; `python3 cleaner.py` also has its own copy of Refused
        return held(transmission, simulated, f"{type(error).__name__}: {error}")
    return receipt("created", "attempted", simulated, url)


def listed(path, get):
    """Every entry on every page of the open issues at path. Raises when one is unreadable or the pages repeat."""
    entries, page, seen = [], 1, set()
    while True:
        issues = get(f"{path}?state=open&per_page=100&page={page}")
        if not isinstance(issues, list):
            raise cleaner.Undelivered("GitHub's list of issues is malformed")
        for issue in issues:
            cleaner.issue_number(issue)
            if not isinstance(issue.get("title"), str) or not isinstance(issue.get("body", False), (str, type(None))):
                raise cleaner.Undelivered("GitHub returned an unreadable issue")
        entries += issues
        if len(issues) < 100:
            return entries
        check_progress(issues, seen)
        page += 1


def check_progress(issues, seen):
    """Add this page's issue numbers to seen. Raises when a full page has no new one: reading on might never end."""
    new = {issue["number"] for issue in issues if isinstance(issue, dict) and type(issue.get("number")) is int} - seen
    if len(issues) >= 100 and not new:
        raise cleaner.Undelivered("GitHub's list of issues repeats: a full page has no new issue")
    seen |= new


def text(issue):
    return (issue["body"] or "").replace("\r\n", "\n").strip()


def confirm(expected, issues, claimed):
    """The URL of the one issue in issues that is exactly the expected report. Raises on any doubt."""
    slug = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues", expected["path"])[1]
    seen = {}  # for each issue number, False or the ids of the issue that is exactly this report
    for issue in issues:
        number = issue["number"]
        exact = ("pull_request" not in issue and issue["title"] == expected["title"]
                 and text(issue) == expected["body"].strip()) and (issue.get("id"), issue.get("node_id"))
        # A new issue can push one already seen to the next page.
        if seen.setdefault(number, exact) != exact:
            raise cleaner.Undelivered(f"issue {number} changed while the list was read")
        if exact:
            check_identity(issue, claimed, slug)
            for label in expected.get("labels", []):
                cleaner.check_issue_label(issue, label, address(slug, number))
    matches = [number for number, exact in seen.items() if exact]
    if len(matches) != 1:
        raise cleaner.Undelivered(f"{len(matches)} open issues hold exactly this report, not one")
    match = next(issue for issue in issues if issue["number"] == matches[0])
    for issue in issues:
        if issue["number"] != match["number"] and any(same(key, issue.get(key), match[key])
                                                      for key in ("id", "node_id", "url", "html_url")):
            raise cleaner.Undelivered(f"issues {match['number']} and {issue['number']} share one identity")
    return address(slug, match["number"])


def same(key, value, other):
    """Whether two issues may share this field. Unlike names_it it is loose about type and letter case, as it only refuses."""
    return value == other or str(value) == str(other) or "url" in key and str(value).lower() == str(other).lower()


def address(slug, number):
    return f"https://github.com/{slug}/issues/{number}"


def check_identity(issue, claimed, slug):
    """Raise unless issue is open and in slug, and each field in it and in claimed names that same issue.

    id and number are positive integers and node_id is opaque text, all compared exactly. In an address GitHub ignores the
    letter case of the scheme, the host, the owner and the repository, so those alone may differ.
    """
    number, repo = issue["number"], f"(?i:{re.escape(slug)})"
    api = rf"(?i:https://api\.github\.com)/repos/{repo}"
    places = {"repository_url": api, "url": f"{api}/issues/{number}",
              "html_url": rf"(?i:https://github\.com)/{repo}/issues/{number}"}

    def names_it(key, value):
        if key in places:
            return isinstance(value, str) and re.fullmatch(places[key], value, re.ASCII) is not None
        if key == "node_id":
            return isinstance(value, str) and value != "" and value == issue[key]
        return type(value) is int and value > 0 and value == issue[key]  # True is an int to isinstance

    here = f"{address(slug, number)} holds this report"
    if issue.get("state") != "open":
        raise cleaner.Undelivered(f"{here} but is not open")
    for key in IDENTITY:
        if not names_it(key, issue.get(key)):
            raise cleaner.Undelivered(f"{here}, but its {key} is missing, malformed or names another place")
    for key, value in claimed.items():
        if not names_it(key, value):
            raise cleaner.Undelivered(f"{here}, but the reply to the creation named another {key}")
