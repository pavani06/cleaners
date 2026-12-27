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
    `claimed` holds what the reply to the write said names the issue, kept before open_issue can refuse that reply.
    """
    def transport(method, path, token, payload=None):
        if method != "GET":
            if transport.transmission != "not_sent":
                raise cleaner.Refused("this attempt already sent a report; nothing more was sent")
            try:
                record({"path": path, **payload})
            except Exception as error:  # a full disk or a locked database is a refusal too, and the runner must see one
                raise cleaner.Refused(f"could not save the report first, so nothing was sent: {error}") from error
            transport.transmission = "attempted"
        answer = github(method, path, token, payload)
        if method != "GET" and isinstance(answer, dict):
            transport.claimed = {key: answer[key] for key in IDENTITY if answer.get(key) is not None}
        return answer
    transport.transmission, transport.claimed = "not_sent", {}
    return transport


def settle(entry, transmission, url, *, simulated):
    """The receipt of a finished run: its ledger entry, its recording's transmission, and the URL open_issue returned."""
    outcome = entry["outcome"]
    if transmission == "not_sent":
        if outcome == "reported" and entry["level"] == "shadow":
            return receipt("local_only", transmission, simulated)
        if outcome == "reported" and url:
            return receipt("reused", transmission, simulated, url)  # open_issue read that issue; it did not write it
        if outcome in ("noop", "blocked", "failed"):
            return receipt(outcome, transmission, simulated)
        transmission = "unknown"  # a report without a write or an issue contradicts itself
    return held(transmission, simulated, "the issue may exist, but no later read has confirmed it")


def reconcile(expected, get, *, claimed, transmission, simulated):
    """Look for the report that recording saved. get(path) returns GitHub's JSON, so nothing here can write.

    claimed is that of the run's recording. It can only rule an issue out, never confirm one.
    open_issue cannot do this: it stops at the first match, needs the old default branch tip, and writes when none matches.
    An absent issue stays uncertain, because GitHub may list it later or someone may have closed it.
    """
    seen, page = {}, 1  # for each issue number, False or the ids of the issue that is exactly this report
    try:
        slug = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues", expected["path"])[1]
        while True:
            issues = get(f"{expected['path']}?state=open&per_page=100&page={page}")
            if not isinstance(issues, list):
                raise cleaner.Undelivered("GitHub's list of issues is malformed")
            for issue in issues:
                number = cleaner.issue_number(issue)
                if not isinstance(issue.get("title"), str) or not isinstance(issue.get("body", False), (str, type(None))):
                    raise cleaner.Undelivered("GitHub returned an unreadable issue")
                body = (issue["body"] or "").replace("\r\n", "\n").strip()
                exact = ("pull_request" not in issue and issue["title"] == expected["title"]
                         and body == expected["body"].strip()) and (issue.get("id"), issue.get("node_id"))
                # A new issue can push one already seen to the next page.
                if seen.setdefault(number, exact) != exact:
                    raise cleaner.Undelivered(f"issue {number} changed while the list was read")
                if exact:
                    check_identity(issue, claimed, slug)
                    cleaner.check_issue_label(issue, expected.get("labels", [None])[0], address(slug, number))
            if len(issues) < 100:
                break
            page += 1
        matches = [number for number, exact in seen.items() if exact]
        if len(matches) != 1:
            raise cleaner.Undelivered(f"{len(matches)} open issues hold exactly this report, not one")
    except Exception as error:  # any doubt holds the pair; `python3 cleaner.py` also has its own copy of Refused
        return held(transmission, simulated, f"{type(error).__name__}: {error}")
    return receipt("created", "attempted", simulated, address(slug, matches[0]))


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
