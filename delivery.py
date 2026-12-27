"""Say what happened to a report: name a run's disposition and confirm a lost issue without writing.

cleaner.open_issue stays the only publisher. This module records what it is about to send and only reads afterwards.
A receipt is a dict: `disposition`, `url` (set only when the issue is confirmed), `reason` (set only when uncertain) and
`simulated`. Dispositions: noop, local_only, created, reused, blocked, failed, uncertain. Uncertain means the issue may
exist: hold the pair, never send again, and call reconcile.
"""
import cleaner


def receipt(disposition, simulated, url=None, reason=None):
    return {"disposition": disposition, "url": url, "reason": reason, "simulated": simulated}


def recording(github, record):
    """cleaner.github, but record gets the exact report before each write. When record raises, nothing is sent."""
    def transport(method, path, token, payload=None):
        if method != "GET":
            record({"path": path, **payload})
        return github(method, path, token, payload)
    return transport


def settle(entry, sent, url, *, simulated):
    """The receipt of a finished run: its ledger entry, whether recording saw a write, and the URL open_issue returned."""
    outcome = entry["outcome"]
    if outcome == "reported" and entry["level"] == "shadow":
        return receipt("local_only", simulated)
    if outcome == "reported" and url:
        return receipt("created" if sent else "reused", simulated, url)
    if sent or outcome == "reported":
        return receipt("uncertain", simulated, reason="the issue may exist, but the run did not confirm it")
    return receipt(outcome, simulated)


def reconcile(expected, get, *, simulated):
    """Look for the report that recording saved. get(path) returns GitHub's JSON, so nothing here can write.

    open_issue cannot do this: it stops at the first match, needs the old default branch tip, and writes when none matches.
    An absent issue stays uncertain, because GitHub may list it later or someone may have closed it.
    """
    matches, page = {}, 1
    try:
        while True:
            issues = get(f"{expected['path']}?state=open&per_page=100&page={page}")
            if not isinstance(issues, list):
                raise cleaner.Undelivered("GitHub's list of issues is malformed")
            for issue in issues:
                number = cleaner.issue_number(issue)
                if not isinstance(issue.get("title"), str) or not isinstance(issue.get("body", False), (str, type(None))):
                    raise cleaner.Undelivered("GitHub returned an unreadable issue")
                body = (issue["body"] or "").replace("\r\n", "\n").strip()
                if "pull_request" not in issue and issue["title"] == expected["title"] and body == expected["body"].strip():
                    matches[number] = issue  # by number: a new issue can push one already seen to the next page
            if len(issues) < 100:
                break
            page += 1
        if len(matches) != 1:
            raise cleaner.Undelivered(f"{len(matches)} open issues hold exactly this report, not one")
        (number, issue), = matches.items()
        url = f"https://github.com/{expected['path'].removeprefix('/repos/')}/{number}"
        cleaner.check_issue_label(issue, expected.get("labels", [None])[0], url)
    except Exception as error:  # any doubt holds the pair; `python3 cleaner.py` also has its own copy of Refused
        return receipt("uncertain", simulated, reason=f"{type(error).__name__}: {error}")
    return receipt("created", simulated, url)
