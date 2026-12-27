"""GitHub operations for human-approved onboarding. Only the generated rules go into a PR."""
import base64
import http.client
import json
import os
import re
from urllib.parse import quote

BRANCH = "task/cleaners-init"


def request(method, path, **fields):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise OSError("set GH_TOKEN or GITHUB_TOKEN for GitHub onboarding")
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "cleaners-onboarding",
               "Accept": "application/vnd.github+json", "Content-Type": "application/json"}
    # Fixed destination, no redirects. Never print server bodies, headers or credentials.
    conn = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        conn.request(method, path, json.dumps(fields) if fields else None, headers)
        response = conn.getresponse()
        if response.status in (200, 201):
            return json.loads(response.read())
    except (http.client.HTTPException, ValueError, OSError):
        raise OSError(f"GitHub did not confirm {method} {path}") from None
    finally:
        conn.close()
    raise OSError(f"GitHub refused {method} {path} (HTTP {response.status})")


def repositories(owner):
    if not re.fullmatch(r"[a-zA-Z0-9-]+", owner):
        raise OSError("expected a GitHub account name after --owner")
    page = 1
    while True:
        repos = request("GET", f"/user/repos?per_page=100&page={page}&sort=full_name")
        for repo in repos:
            if (repo["owner"]["login"].lower() == owner.lower() and not repo["archived"]
                    and not repo["disabled"] and repo.get("permissions", {}).get("push")):
                yield repo
        if len(repos) < 100:
            return
        page += 1


def snapshot(repo):
    """Pin both the scan and any new branch to the same default-branch commit."""
    root = "/repos/" + repo["full_name"]
    branch = request("GET", root + "/branches/" + quote(repo["default_branch"], safe=""))
    commit = branch["commit"]
    tree = request("GET", root + "/git/trees/" + commit["commit"]["tree"]["sha"] + "?recursive=1")
    if tree["truncated"]:
        raise OSError("GitHub returned an incomplete file list")
    if any(item["path"] == ".cleaners.toml" for item in tree["tree"]):
        return None
    return commit["sha"], [item["path"] for item in tree["tree"] if item["mode"] in ("100644", "100755")]


def propose(repo, sha, text):
    root = "/repos/" + repo["full_name"]
    title = "Enable docs-refs in shadow with `.cleaners.toml`"
    # Create only. A previous attempt or a branch owned by someone else must stay intact.
    request("POST", root + "/git/refs", ref="refs/heads/" + BRANCH, sha=sha)
    print(f"Created {BRANCH} in {repo['full_name']}. If interrupted, review that branch before retrying.")
    request("PUT", root + "/contents/.cleaners.toml", branch=BRANCH, message=title,
            content=base64.b64encode(text.encode()).decode())
    pr = request("POST", root + "/pulls", title=title, head=BRANCH, base=repo["default_branch"],
                 body="Review the allowed providers and excluded paths before merging. "
                      "A shadow run reports broken Markdown links without changing this repository.")
    print(pr["html_url"])
