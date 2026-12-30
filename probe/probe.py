"""P0 probes: what can the workflow's own token do?

Prints statuses, counts, header values and GitHub's own error messages only.
It never prints a title, a body or any other text taken from an issue.

Usage: python3 probe/probe.py read|actions|write
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
ISSUE = int(os.environ.get("PROBE_ISSUE", "1"))
ACTOR = os.environ.get("GITHUB_ACTOR", "")
OWNER, NAME = REPO.split("/")
BIG_PUBLIC_REPO = "microsoft/vscode"
PROBE_LABEL = "p0-probe-autocreate"
MARKER = "<!-- safe-triage -->"


def call(method, path, payload=None, accept="application/vnd.github+json"):
    url = path if path.startswith("https://") else API + path
    headers = {
        "Accept": accept,
        "Authorization": f"Bearer {TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "safe-triage-probe",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def parsed(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def rate(headers):
    names = ("limit", "remaining", "used", "resource")
    parts = [f"{n}={headers.get('x-ratelimit-' + n)}" for n in names]
    if headers.get("retry-after"):
        parts.append(f"retry-after={headers.get('retry-after')}")
    return " ".join(parts)


def message(raw):
    """GitHub's own error message, shortened. Not issue text."""
    body = parsed(raw)
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return body["message"][:160]
    return ""


def show(title, status, headers, raw, extra=""):
    note = "" if status < 400 else f' message="{message(raw)}"'
    print(f"{title}: status={status} {extra}{note} | {rate(headers)}", flush=True)


def rate_limit(label):
    status, headers, raw = call("GET", "/rate_limit")
    body = parsed(raw) or {}
    resources = body.get("resources", {})
    print(f"rate_limit ({label}): status={status}", flush=True)
    for name in sorted(resources):
        r = resources[name]
        print(f"  {name}: limit={r.get('limit')} remaining={r.get('remaining')}", flush=True)


def search(title, query, search_type=None):
    params = {"q": query, "per_page": "5"}
    if search_type:
        params["search_type"] = search_type
    status, headers, raw = call("GET", "/search/issues?" + urllib.parse.urlencode(params))
    body = parsed(raw)
    extra = ""
    if isinstance(body, dict) and status == 200:
        scalars = {k: v for k, v in body.items() if k != "items" and not isinstance(v, (list, dict))}
        items = body.get("items") or []
        item_keys = sorted(k for k in (items[0] if items else {}) if "score" in k or "search" in k)
        extra = f"top_level={json.dumps(scalars, sort_keys=True)} items={len(items)} score_keys={item_keys}"
    show(title, status, headers, raw, extra)
    return status


def probe_search():
    own = f"repo:{REPO} is:issue P0 test"
    big = f"repo:{BIG_PUBLIC_REPO} is:issue editor freezes when opening a large file"
    for where, query in (("own repo", own), ("big public repo", big)):
        search(f"search lexical, {where}", query)
        search(f"search hybrid, {where}", query, "hybrid")
        search(f"search semantic, {where}", query, "semantic")
    print("burst: 12 hybrid searches in a row, own repo", flush=True)
    for i in range(1, 13):
        status = search(f"  burst {i:02d}", own, "hybrid")
        if status in (403, 429):
            break
    search("search lexical right after the burst, own repo", own)


def graphql(title, query, variables):
    status, headers, raw = call("POST", API + "/graphql", {"query": query, "variables": variables})
    body = parsed(raw) or {}
    errors = [e.get("type") or e.get("message", "")[:80] for e in body.get("errors", [])]
    print(
        f"{title}: status={status} data={json.dumps(body.get('data'), sort_keys=True)} "
        f"errors={errors} | {rate(headers)}",
        flush=True,
    )


def probe_counters():
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=24)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    params = urllib.parse.urlencode(
        {"creator": ACTOR, "state": "all", "per_page": "100", "sort": "created", "direction": "desc"}
    )
    status, headers, raw = call("GET", f"/repos/{REPO}/issues?{params}")
    body = parsed(raw)
    extra = ""
    if isinstance(body, list):
        issues = [i for i in body if "pull_request" not in i]
        recent = [i for i in issues if i.get("created_at", "") >= since]
        extra = f"returned={len(body)} issues={len(issues)} created_in_last_24h={len(recent)}"
    show("REST issues by creator", status, headers, raw, extra)

    params = urllib.parse.urlencode({"state": "all", "per_page": "100", "since": since})
    status, headers, raw = call("GET", f"/repos/{REPO}/issues?{params}")
    body = parsed(raw)
    extra = ""
    if isinstance(body, list):
        created = [i for i in body if i.get("created_at", "") >= since]
        extra = f"returned={len(body)} of_which_created_in_last_24h={len(created)}"
    show("REST issues since (updated in last 24h)", status, headers, raw, extra)

    params = urllib.parse.urlencode({"since": since, "per_page": "100"})
    status, headers, raw = call("GET", f"/repos/{REPO}/issues/comments?{params}")
    body = parsed(raw)
    extra = ""
    if isinstance(body, list):
        ours = [
            c
            for c in body
            if (c.get("user") or {}).get("login") == "github-actions[bot]"
            and str(c.get("body") or "").startswith(MARKER)
        ]
        extra = f"returned={len(body)} our_comments={len(ours)}"
    show("REST repository comments since", status, headers, raw, extra)

    graphql(
        "GraphQL issues created by actor, total",
        "query($o:String!,$n:String!,$who:String!){repository(owner:$o,name:$n){"
        "issues(filterBy:{createdBy:$who}){totalCount}}}",
        {"o": OWNER, "n": NAME, "who": ACTOR},
    )
    graphql(
        "GraphQL issues updated since, total",
        "query($o:String!,$n:String!,$since:DateTime!){repository(owner:$o,name:$n){"
        "issues(filterBy:{since:$since}){totalCount}}}",
        {"o": OWNER, "n": NAME, "since": since},
    )
    graphql("GraphQL rateLimit", "query{rateLimit{limit remaining cost}}", {})

    search("search count: issues by actor created today", f"repo:{REPO} is:issue author:{ACTOR} created:>={today}")
    search("search count: issues created today", f"repo:{REPO} is:issue created:>={today}")


def probe_actions():
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    for title, params in (
        ("REST workflow runs, all", {"per_page": "1"}),
        ("REST workflow runs, event=issues created today", {"per_page": "1", "event": "issues", "created": f">={today}"}),
    ):
        status, headers, raw = call("GET", f"/repos/{REPO}/actions/runs?" + urllib.parse.urlencode(params))
        body = parsed(raw)
        extra = f"total_count={body.get('total_count')}" if isinstance(body, dict) and status == 200 else ""
        show(title, status, headers, raw, extra)


def probe_writes_expected_to_fail():
    status, headers, raw = call("POST", f"/repos/{REPO}/issues/{ISSUE}/labels", {"labels": ["bug"]})
    show("WRITE add label with a read-only token", status, headers, raw)
    status, headers, raw = call("POST", f"/repos/{REPO}/issues/{ISSUE}/comments", {"body": "probe"})
    show("WRITE post comment with a read-only token", status, headers, raw)
    status, headers, raw = call("PATCH", f"/repos/{REPO}/issues/{ISSUE}", {"state": "closed"})
    show("WRITE close issue with a read-only token", status, headers, raw)
    status, headers, raw = call("GET", f"/repos/{REPO}/contents/.github/safe-triage.yml")
    show("READ configuration file", status, headers, raw)


def probe_label_autocreate():
    quoted = urllib.parse.quote(PROBE_LABEL, safe="")
    status, headers, raw = call("GET", f"/repos/{REPO}/labels/{quoted}")
    show("label exists before", status, headers, raw)
    status, headers, raw = call("POST", f"/repos/{REPO}/issues/{ISSUE}/labels", {"labels": [PROBE_LABEL]})
    show("add a label that does not exist", status, headers, raw)
    status, headers, raw = call("GET", f"/repos/{REPO}/labels/{quoted}")
    show("label exists after (200 = it was created)", status, headers, raw)
    status, headers, raw = call("DELETE", f"/repos/{REPO}/issues/{ISSUE}/labels/{quoted}")
    show("cleanup: remove label from issue", status, headers, raw)
    status, headers, raw = call("DELETE", f"/repos/{REPO}/labels/{quoted}")
    show("cleanup: delete label from repository", status, headers, raw)
    status, headers, raw = call("GET", f"/repos/{REPO}/labels/{quoted}")
    show("label exists after cleanup (404 = gone)", status, headers, raw)


def main():
    mode = sys.argv[1]
    print(f"probe mode={mode} repo={REPO} issue={ISSUE}", flush=True)
    rate_limit("start")
    if mode == "read":
        probe_writes_expected_to_fail()
        probe_counters()
        probe_actions()
        probe_search()
        time.sleep(1)
    elif mode == "actions":
        probe_actions()
    elif mode == "write":
        probe_actions()
        probe_label_autocreate()
    else:
        raise SystemExit("unknown mode")
    rate_limit("end")


if __name__ == "__main__":
    main()
