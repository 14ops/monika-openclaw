"""GitHub tool: pr_status. GET requests only, one repo, read-only token."""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Callable

API = "https://api.github.com"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

HttpGet = Callable[[str, dict], tuple[int, Any]]


def urllib_get(url: str, headers: dict) -> tuple[int, Any]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        return e.code, None


class GitHubTools:
    def __init__(self, repo: str, token: str = "", http_get: HttpGet | None = None):
        if not _REPO_RE.match(repo or ""):
            raise ValueError("github_repo must look like owner/name")
        self.repo = repo
        self.token = token
        self._get = http_get or urllib_get

    def _api(self, path: str) -> Any:
        url = f"{API}/repos/{self.repo}/{path.lstrip('/')}"
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "monika-desk"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        status, data = self._get(url, headers)
        if status == 404:
            raise LookupError("not found, or the token can't see this repo")
        if status in (401, 403):
            raise PermissionError(f"GitHub said {status}. Check the token.")
        if status >= 400:
            raise RuntimeError(f"GitHub error {status}")
        return data

    def pr_status(self, number: int | None = None) -> str:
        """Open PRs with check results, or one PR by number."""
        if number is not None:
            pr = self._api(f"pulls/{int(number)}")
            return self._describe(pr, detail=True)
        prs = self._api("pulls?state=open&per_page=5") or []
        if not prs:
            return f"No open pull requests in {self.repo}."
        lines = [self._describe(pr) for pr in prs]
        return f"{len(prs)} open pull requests in {self.repo}:\n" + "\n".join(lines)

    def _describe(self, pr: dict, detail: bool = False) -> str:
        title = re.sub(r"[\x00-\x1f]+", " ", pr.get("title", ""))[:150]
        state = "merged" if pr.get("merged") else pr.get("state", "open")
        if pr.get("draft"):
            state = "draft"
        author = (pr.get("user") or {}).get("login", "")
        checks = self._checks(pr.get("head", {}).get("sha", ""))
        line = f"#{pr.get('number')} {title} | {state} | by {author} | checks: {checks}"
        if detail:
            reviews = pr.get("requested_reviewers") or []
            if reviews:
                line += " | waiting on review from " + ", ".join(r.get("login", "") for r in reviews)
            if pr.get("mergeable_state"):
                line += f" | merge state: {pr['mergeable_state']}"
        return line

    def _checks(self, sha: str) -> str:
        if not sha:
            return "unknown"
        runs = (self._api(f"commits/{sha}/check-runs?per_page=50") or {}).get("check_runs", [])
        passed = failed = running = 0
        failed_names = []
        for r in runs:
            if r.get("status") != "completed":
                running += 1
            elif r.get("conclusion") in ("success", "neutral", "skipped"):
                passed += 1
            else:
                failed += 1
                failed_names.append(r.get("name", "?")[:40])
        status = (self._api(f"commits/{sha}/status") or {})
        for s in status.get("statuses", []):
            if s.get("state") == "success":
                passed += 1
            elif s.get("state") == "pending":
                running += 1
            else:
                failed += 1
                failed_names.append(s.get("context", "?")[:40])
        if not (passed or failed or running):
            return "none"
        out = f"{passed} passed, {failed} failed, {running} running"
        if failed_names:
            out += " (failed: " + ", ".join(failed_names[:3]) + ")"
        return out
