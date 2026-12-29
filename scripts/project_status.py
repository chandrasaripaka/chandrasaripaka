#!/usr/bin/env python3
"""project_status.py — rebuild the Featured and Open Source tables in README.md with live
per-project status from the GitHub API (via the authenticated `gh` CLI).

Featured: the curated list in data/featured.json (may include private repos, shown for scope
          and activity only; no commit messages, issue titles or other private details).
Open Source: every PUBLIC, non-fork repo owned by OWNER, picked up automatically. Curated
          descriptions/stacks in data/opensource.json override GitHub's and set the order;
          anything not curated follows, most recently pushed first. A curated repo that is
          not public is skipped (with a warning) so the profile never links to a 404.

Status columns:
  Status  🟢 Active (pushed ≤30 days) · 🟡 Recent (≤180 days) · ⚪ Paused (older) · 🗄️ Archived
  CI      latest completed default-branch run of each workflow: ✅ passing if all succeeded,
          ❌ failing if any failed, — if the repo has no workflow runs (or they can't be read)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone

OWNER = "chandrasaripaka"
README = "README.md"
NOW = datetime.now(timezone.utc)

FAILED = {"failure", "timed_out", "startup_failure", "action_required"}
warnings: list[str] = []


def gh(path: str, *, headers: bool = False):
    """GET an API path with gh. Returns (data, link_header) or (None, None) on error."""
    args = ["gh", "api", path] + (["-i"] if headers else [])
    res = subprocess.run(args, capture_output=True, text=True)
    if res.returncode != 0:
        return None, None
    out = res.stdout
    link = None
    if headers:
        head, _, out = out.partition("\r\n\r\n") if "\r\n\r\n" in out else out.partition("\n\n")
        for line in head.splitlines():
            if line.lower().startswith("link:"):
                link = line
    try:
        return json.loads(out) if out.strip() else None, link
    except json.JSONDecodeError:
        return None, None


def owned_repos() -> list[dict]:
    res = subprocess.run(
        ["gh", "api", "user/repos?per_page=100&affiliation=owner", "--paginate"],
        capture_output=True, text=True, check=True,
    )
    # --paginate concatenates JSON arrays; split them back apart.
    return [r for chunk in re.split(r"\]\s*\[", res.stdout.strip().strip("[]")) if chunk.strip()
            for r in json.loads(f"[{chunk}]")]


def commit_count(full: str) -> str:
    data, link = gh(f"repos/{full}/commits?per_page=1", headers=True)
    if link:
        m = re.search(r'page=(\d+)>; rel="last"', link)
        if m:
            return m.group(1)
    return str(len(data)) if isinstance(data, list) else "—"


def ci_status(full: str, branch: str) -> str:
    data, _ = gh(f"repos/{full}/actions/runs?branch={branch}&per_page=50&exclude_pull_requests=true")
    if not isinstance(data, dict):
        warnings.append(f"CI status unreadable for {full}")
        return "—"
    latest: dict[int, str] = {}
    for run in data.get("workflow_runs", []):  # newest first
        if run.get("status") == "completed" and run["workflow_id"] not in latest:
            latest[run["workflow_id"]] = run.get("conclusion") or ""
    if not latest:
        return "—"
    return "❌ failing" if any(c in FAILED for c in latest.values()) else "✅ passing"


def latest_release(full: str) -> str:
    data, _ = gh(f"repos/{full}/releases/latest")
    return f"`{data['tag_name']}`" if isinstance(data, dict) and data.get("tag_name") else "—"


def activity(repo: dict) -> str:
    if repo.get("archived"):
        return "🗄️ Archived"
    pushed = datetime.fromisoformat(repo["pushed_at"].replace("Z", "+00:00"))
    days = (NOW - pushed).days
    return "🟢 Active" if days <= 30 else "🟡 Recent" if days <= 180 else "⚪ Paused"


def cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip() or "—"


def featured_table() -> str:
    rows = ["| Project | Stack | Status | CI | Commits | Last Active |", "|---|---|---|---|---|---|"]
    for item in json.load(open("data/featured.json", encoding="utf-8")):
        full = f"{item.get('owner') or OWNER}/{item['repo']}"
        repo, _ = gh(f"repos/{full}")
        if not isinstance(repo, dict):
            warnings.append(f"featured repo not readable: {full}")
            rows.append(f"| {item['label']} | {cell(item['stack'])} | ? | ? | ? | ? |")
            continue
        rows.append("| {} | {} | {} | {} | {} | {} |".format(
            item["label"], cell(item["stack"]), activity(repo),
            ci_status(full, repo["default_branch"]), commit_count(full), repo["pushed_at"][:10]))
    return "\n".join(rows)


def opensource_table(repos: list[dict]) -> str:
    curated = {c["repo"].lower(): c for c in json.load(open("data/opensource.json", encoding="utf-8"))}
    public = {r["name"].lower(): r for r in repos
              if not r["private"] and not r["fork"] and r["name"].lower() != OWNER.lower()}
    for name in curated:
        if name not in public:
            warnings.append(f"curated open-source repo is not a public non-fork repo, skipped: {name}")
    order = [n for n in curated if n in public]
    order += sorted((n for n in public if n not in curated), key=lambda n: public[n]["pushed_at"], reverse=True)

    rows = ["| Project | Description | Stack | Status | CI | Release | Open issues | Stars | Commits |",
            "|---|---|---|---|---|---|---|---|---|"]
    for name in order:
        r, c = public[name], curated.get(name, {})
        full = r["full_name"]
        link = f"[{r['name']}](https://github.com/{full})"
        if (r.get("homepage") or "").startswith("https://"):
            link += f" · [live]({r['homepage']})"
        rows.append("| {} | {} | {} | {} | {} | {} | {} | ⭐ {} | {} |".format(
            link, cell(c.get("description") or r.get("description") or "—"),
            cell(c.get("stack") or r.get("language") or "—"), activity(r),
            ci_status(full, r["default_branch"]), latest_release(full),
            r.get("open_issues_count", 0), r.get("stargazers_count", 0), commit_count(full)))
    return "\n".join(rows)


def splice(text: str, name: str, body: str) -> str:
    start, end = f"<!-- AUTO:{name}:START -->", f"<!-- AUTO:{name}:END -->"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    text, n = pattern.subn(lambda _: f"{start}\n{body.rstrip()}\n{end}", text)
    if n != 1:
        raise SystemExit(f"markers not found exactly once: {name}")
    return text


def main() -> None:
    legend = ("<sub>Status: 🟢 pushed in the last 30 days · 🟡 last 6 months · ⚪ older · 🗄️ archived. "
              "CI: latest default-branch run of each workflow. Refreshed automatically "
              f"{NOW:%Y-%m-%d} (UTC).</sub>")
    text = open(README, encoding="utf-8").read()
    text = splice(text, "FEATURED-TABLE", featured_table() + "\n\n" + legend)
    text = splice(text, "OPENSOURCE-TABLE", opensource_table(owned_repos()))
    open(README, "w", encoding="utf-8").write(text)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    print("Project tables updated.")


if __name__ == "__main__":
    main()
