"""Say what happened to a report: name a run's disposition and confirm a lost issue without writing.

cleaner.open_issue stays the only publisher. This module records what it is about to send and only reads afterwards.
A run that sent anything is uncertain, even when GitHub answered with success. Only reconcile can turn it into created.
A receipt is a dict: `disposition`, `url` (set only when the issue is confirmed), `reason` (set only when uncertain) and
`simulated`. Dispositions: noop, local_only, created, reused, blocked, failed, uncertain. Uncertain means the issue may
exist: hold the pair, never send again, and call reconcile.
"""
import cleaner

IDENTITY = ("id", "node_id", "number", "url", "repository_url", "html_url")  # how GitHub names one issue


def receipt(disposition, simulated, url=None, reason=None):
    return {"disposition": disposition, "url": url, "reason": reason, "simulated": simulated}


def recording(github, record):
    """cleaner.github for one run, but record gets the exact report before each write. When record raises, nothing is sent.

    `sent` on the result turns true once record has returned, just before the write starts. If record raises, it stays false.
    `claimed` holds what the reply to the write said names the issue, kept before open_issue can refuse that reply.
    """
    def transport(method, path, token, payload=None):
        if method != "GET":
            record({"path": path, **payload})
            transport.sent = True
        answer = github(method, path, token, payload)
        if method != "GET" and isinstance(answer, dict):
            transport.claimed = {key: answer[key] for key in IDENTITY if answer.get(key) is not None}
        return answer
    transport.sent, transport.claimed = False, {}
    return transport


def settle(entry, sent, url, *, simulated):
    """The receipt of a finished run: its ledger entry, `sent` of its recording, and the URL open_issue returned."""
    outcome = entry["outcome"]
    if outcome == "reported" and entry["level"] == "shadow":
        return receipt("local_only", simulated)
    if outcome == "reported" and url and not sent:
        return receipt("reused", simulated, url)  # open_issue read that issue; it did not write it
    if sent or outcome == "reported":
        return receipt("uncertain", simulated, reason="the issue may exist, but no later read has confirmed it")
    return receipt(outcome, simulated)


def reconcile(expected, get, *, claimed, simulated):
    """Look for the report that recording saved. get(path) returns GitHub's JSON, so nothing here can write.

    claimed is that of the run's recording. It can only rule an issue out, never confirm one. Pass {} when it was lost.
    open_issue cannot do this: it stops at the first match, needs the old default branch tip, and writes when none matches.
    An absent issue stays uncertain, because GitHub may list it later or someone may have closed it.
    """
    seen, page = {}, 1  # whether each issue number is exactly this report
    try:
        repo = expected["path"].removesuffix("/issues")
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
                         and body == expected["body"].strip())
                # A new issue can push one already seen to the next page.
                if seen.setdefault(number, exact) != exact:
                    raise cleaner.Undelivered(f"issue {number} changed while the list was read")
                if exact:
                    check_place(issue, repo, number)
                    cleaner.check_issue_label(issue, expected.get("labels", [None])[0], issue["html_url"])
                    for key, value in claimed.items():
                        if str(issue.get(key)).lower() != str(value).lower():
                            raise cleaner.Undelivered(f"{issue['html_url']} holds this report, but the reply to the "
                                                      f"creation named another {key}")
            if len(issues) < 100:
                break
            page += 1
        matches = [number for number, exact in seen.items() if exact]
        if len(matches) != 1:
            raise cleaner.Undelivered(f"{len(matches)} open issues hold exactly this report, not one")
        url = f"https://github.com/{repo.removeprefix('/repos/')}/issues/{matches[0]}"
    except Exception as error:  # any doubt holds the pair; `python3 cleaner.py` also has its own copy of Refused
        return receipt("uncertain", simulated, reason=f"{type(error).__name__}: {error}")
    return receipt("created", simulated, url)


def check_place(issue, repo, number):
    """Raise unless the issue says it is open and in repo. GitHub may write the repository in another letter case."""
    if issue.get("state") != "open":
        raise cleaner.Undelivered(f"issue {number} holds this report but is not open")
    api = f"https://api.github.com{repo}"
    places = {"repository_url": api, "url": f"{api}/issues/{number}",
              "html_url": f"https://github.com/{repo.removeprefix('/repos/')}/issues/{number}"}
    if any(str(issue.get(key)).lower() != place.lower() for key, place in places.items()):
        raise cleaner.Undelivered(f"issue {number} holds this report but names another place")
