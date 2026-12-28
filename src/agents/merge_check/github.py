"""The GitHub calls of the merge check, with the token of the reviewer App.

Each call reads, but the two posts of a check run. No call merges, approves,
pushes, comments or changes a label, and the App has no permission to.

In a sandbox, GITHUB_TOKEN holds a placeholder. The supervisor of the sandbox
puts the real credential in each call to an address and a path that the
provider github-merge-check allows:

    GET  /repos/{owner}/{repo}
    GET  /repos/{owner}/{repo}/pulls?state=open
    GET  /repos/{owner}/{repo}/pulls?state=all&head={owner}:{branch}
    GET  /repos/{owner}/{repo}/pulls/{number}/files
    GET  /repos/{owner}/{repo}/pulls/{number}/commits
    GET  /repos/{owner}/{repo}/issues/{number}/comments
    GET  /repos/{owner}/{repo}/issues/{number}/events
    GET  /repos/{owner}/{repo}/commits/{sha}/check-runs?filter=latest
    GET  /repos/{owner}/{repo}/commits/{branch}   (Accept: application/vnd.github.sha, the commit SHA only)
    GET  /repos/{owner}/{repo}/check-suites/{id}
    GET  /repos/{owner}/{repo}/actions/workflows/{file}/runs?head_sha={sha}   (Actions read)
    GET  /repos/{owner}/{repo}/actions/runs/{run_id}/jobs?filter=latest       (Actions read)
    GET  /repos/{owner}/{repo}/contents/{path}?ref={sha}
    GET  /repos/{owner}/{repo}/git/trees/{sha}?recursive=1
    GET  /repos/{owner}/{repo}/compare/{base}...{head}
    GET  /repos/{owner}/{repo}/activity?ref=refs/heads/{branch}
    GET  /repos/{owner}/{repo}/tarball/{sha}   (a redirect to codeload.github.com)
    POST /repos/{owner}/{repo}/check-runs
    GET  /repos/{owner}/{repo}/pulls/{number}/reviews
    POST /repos/{owner}/{repo}/pulls/{number}/reviews
    PUT  /repos/{owner}/{repo}/pulls/{number}/reviews/{id}/dismissals
"""

import re
from urllib.parse import quote

import httpx

REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
API_VERSION = "2022-11-28"
MAX_PAGES = 10
MAX_TARBALL = 100 * 1024 * 1024


class GitHubError(RuntimeError):
    pass


class Repo:
    """The calls for one repository."""

    def __init__(self, api_url: str, token: str, repo: str, timeout: float = 30.0):
        if not REPO_PATTERN.match(repo):
            raise ValueError(f"not a repository name: {repo!r}")
        self.repo = repo
        self._http = httpx.Client(
            base_url=api_url.rstrip("/"),
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "workflow-agent-merge-check",
            },
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, **kwargs) -> httpx.Response:
        try:
            r = self._http.get(f"/repos/{self.repo}{path}", **kwargs)
        except httpx.HTTPError as e:
            raise GitHubError(f"GET {path.split('?')[0]}: {type(e).__name__}") from None
        if r.status_code >= 400:
            raise GitHubError(f"GET {path.split('?')[0]} answered {r.status_code}")
        return r

    def _pages(self, path: str, params: dict | None = None) -> list:
        items: list = []
        for page in range(1, MAX_PAGES + 1):
            batch = self._get(path, params={**(params or {}), "per_page": 100, "page": page}).json()
            if not isinstance(batch, list):
                raise GitHubError(f"GET {path}: not a list")
            items.extend(batch)
            if len(batch) < 100:
                return items
        raise GitHubError(f"GET {path}: more than {MAX_PAGES} pages")

    def info(self) -> dict:
        return self._get("").json()

    def open_pulls(self) -> list[dict]:
        return self._pages("/pulls", {"state": "open"})

    def branch_pulls(self, owner: str, branch: str) -> list[dict]:
        """The pull requests, open or closed, whose head is the branch of the owner. One page: a second
        entry fails proof 3 anyway, so a full page needs no next one."""
        data = self._get("/pulls", params={"state": "all", "head": f"{owner}:{branch}", "per_page": 100}).json()
        if not isinstance(data, list):
            raise GitHubError("GET pulls: not a list")
        return data

    def files(self, number: int) -> list[dict]:
        return self._pages(f"/pulls/{number}/files")

    def commits(self, number: int) -> list[dict]:
        return self._pages(f"/pulls/{number}/commits")

    def comments(self, number: int) -> list[dict]:
        return self._pages(f"/issues/{number}/comments")

    def events(self, number: int) -> list[dict]:
        return self._pages(f"/issues/{number}/events")

    def check_runs(self, sha: str) -> list[dict]:
        data = self._get(f"/commits/{sha}/check-runs", params={"per_page": 100, "filter": "latest"}).json()
        runs = data.get("check_runs") if isinstance(data, dict) else None
        if not isinstance(runs, list):
            raise GitHubError("GET check-runs: no list")
        if data.get("total_count", 0) > len(runs):
            raise GitHubError("GET check-runs: more than one page")
        return runs

    def commit_sha(self, ref: str) -> str:
        """The commit SHA of a branch, with the media type that answers the SHA only."""
        r = self._get(f"/commits/{quote(ref, safe='')}", headers={"Accept": "application/vnd.github.sha"})
        sha = r.content.decode("ascii", "replace").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise GitHubError("GET commits: not a commit SHA")
        return sha

    def check_suite(self, suite_id: int) -> dict:
        """A check suite: its App, head SHA and head branch (the Checks read permission)."""
        data = self._get(f"/check-suites/{int(suite_id)}").json()
        if not isinstance(data, dict):
            raise GitHubError("GET check-suites: not an object")
        return data

    def workflow_runs(self, workflow: str, sha: str) -> list[dict]:
        """The runs of a workflow file (by its file name) for a head SHA."""
        name = workflow.rsplit("/", 1)[-1]
        data = self._get(
            f"/actions/workflows/{quote(name, safe='')}/runs", params={"head_sha": sha, "per_page": 100}
        ).json()
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        if not isinstance(runs, list):
            raise GitHubError("GET workflow runs: no list")
        if data.get("total_count", 0) > len(runs):
            raise GitHubError("GET workflow runs: more than one page")
        return runs

    def run_jobs(self, run_id: int) -> list[dict]:
        """The jobs of the latest attempt of a workflow run."""
        data = self._get(f"/actions/runs/{int(run_id)}/jobs", params={"filter": "latest", "per_page": 100}).json()
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise GitHubError("GET jobs: no list")
        if data.get("total_count", 0) > len(jobs):
            raise GitHubError("GET jobs: more than one page")
        return jobs

    def text_at(self, path: str, ref: str) -> str | None:
        """The text of a file at a commit, or None when it is not there or is not UTF-8 text."""
        data = self.bytes_at(path, ref)
        try:
            return None if data is None else data.decode("utf-8")
        except UnicodeDecodeError:
            # A binary file: it has no diff either, so rule 5 sends it to the owner.
            return None

    def bytes_at(self, path: str, ref: str) -> bytes | None:
        """The bytes of a file at a commit, or None when it is not there."""
        if not path or path.startswith("/") or ".." in path.split("/"):
            raise ValueError(f"not a repository path: {path!r}")
        try:
            r = self._http.get(
                f"/repos/{self.repo}/contents/{quote(path)}",
                params={"ref": ref},
                headers={"Accept": "application/vnd.github.raw+json"},
            )
        except httpx.HTTPError as e:
            raise GitHubError(f"GET contents: {type(e).__name__}") from None
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise GitHubError(f"GET contents answered {r.status_code}")
        return r.content

    def tree_entries(self, ref: str) -> dict[str, dict]:
        """Each file of a commit, by path, with its mode and its blob sha."""
        data = self._get(f"/git/trees/{quote(ref, safe='')}", params={"recursive": "1"}).json()
        if not isinstance(data, dict) or data.get("truncated") or not isinstance(data.get("tree"), list):
            raise GitHubError("GET tree: the tree is cut or not there")
        return {
            e["path"]: {"mode": e.get("mode", ""), "sha": e.get("sha")}
            for e in data["tree"]
            if e.get("type") in ("blob", "commit")
        }

    def tree(self, ref: str) -> dict[str, str]:
        """Each file of a commit, by path, with its mode."""
        return {path: e["mode"] for path, e in self.tree_entries(ref).items()}

    def merge_base(self, base: str, head: str) -> str:
        data = self._get(f"/compare/{base}...{head}").json()
        sha = ((data or {}).get("merge_base_commit") or {}).get("sha")
        if not isinstance(sha, str):
            raise GitHubError("GET compare: no merge base")
        return sha

    def activity(self, branch: str) -> list[dict]:
        return self._pages("/activity", {"ref": f"refs/heads/{branch}", "direction": "desc"})

    def tarball(self, sha: str) -> bytes:
        try:
            with self._http.stream("GET", f"/repos/{self.repo}/tarball/{sha}", follow_redirects=True) as r:
                if r.status_code >= 400:
                    raise GitHubError(f"GET tarball answered {r.status_code}")
                data = bytearray()
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_TARBALL:
                        raise GitHubError("GET tarball: too large")
                return bytes(data)
        except httpx.HTTPError as e:
            raise GitHubError(f"GET tarball: {type(e).__name__}") from None

    # ---- the one write: a check run
    def post_check_run(self, body: dict) -> dict:
        try:
            r = self._http.post(f"/repos/{self.repo}/check-runs", json=body)
        except httpx.HTTPError as e:
            raise GitHubError(f"POST check-runs: {type(e).__name__}") from None
        if r.status_code >= 400:
            raise GitHubError(f"POST check-runs answered {r.status_code}")
        return r.json()

    def reviews(self, number: int) -> list[dict]:
        """The reviews of a pull request, oldest first."""
        return self._pages(f"/pulls/{int(number)}/reviews")

    def post_review(self, number: int, sha: str, event: str, body: str) -> dict:
        """A review of the head: event APPROVE or COMMENT, never REQUEST_CHANGES."""
        if event not in ("APPROVE", "COMMENT"):
            raise ValueError(f"not a review event of the merge check: {event!r}")
        return self._write("POST", f"/pulls/{int(number)}/reviews", {"commit_id": sha, "event": event, "body": body})

    def dismiss_review(self, number: int, review_id: int, message: str) -> dict:
        path = f"/pulls/{int(number)}/reviews/{int(review_id)}/dismissals"
        return self._write("PUT", path, {"message": message, "event": "DISMISS"})

    def _write(self, method: str, path: str, body: dict) -> dict:
        what = f"{method} reviews"
        try:
            r = self._http.request(method, f"/repos/{self.repo}{path}", json=body)
        except httpx.HTTPError as e:
            raise GitHubError(f"{what}: {type(e).__name__}") from None
        if r.status_code >= 400:
            raise GitHubError(f"{what} answered {r.status_code}")
        return r.json()
