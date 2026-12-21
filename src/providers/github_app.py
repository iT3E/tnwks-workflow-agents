"""An installation token of the GitHub App of the Renovate reviewer.

The providers command (providers/sync.py) calls mint() and gives the token to
the provider github-reviewer through an env var of the OpenShell CLI, and
nowhere else: no key or token goes to the log or to a command line. It was
scripts/github_app_token.py of the CronJob workflow-providers in tnwks-ops;
the steps, the checks and the log lines are the same.

The repository and the permissions come from git, in one place: the env
GITHUB_REPOSITORY and GITHUB_APP_PERMISSIONS of the CronJob
workflow-providers. A token never has more than that list, whatever the App
was granted.

1. A JWT of the App: RS256, signed by openssl with the private key file,
   issued 60 s in the past (clock drift) and valid 9 minutes.
2. The drift check: the permissions of the App (GET /app), and the
   permissions and the repository selection of its installation on the
   repository, against the list in git. One log line:
       app-drift result=ok|drift detail=<names only>
   More than the list (or an installation on all repositories) is drift: a
   log line for an alert, and the token is still scoped to the list. Less
   than the list fails the run, before any token.
3. An installation token for that one repository, with the permissions of
   the list. The answer must grant exactly those (and metadata read, which
   every token has), or the run fails.

Environment:
    GITHUB_APP_ID           the App ID (or its client ID)
    GITHUB_APP_KEY_FILE     the private key (PEM). Default /github-app/private-key.pem
    GITHUB_REPOSITORY       owner/name
    GITHUB_APP_PERMISSIONS  name:level, comma separated (level read or write)
    GITHUB_API_URL          default https://api.github.com

The App of the merge check (MERGE_CHECK below) reads the same names with the
prefix MERGE_CHECK_ (MERGE_CHECK_GITHUB_APP_ID and so on, all but
GITHUB_API_URL). Its GITHUB_REPOSITORY may name several repositories of one
owner, comma separated, and its list may not ask for more than MERGE_CHECK.most.

When both Apps have the same ID (one App serves both providers), the drift
check of each compares the App with the union of the two lists, and its line
ends with shared=<the other provider>: the other list is no drift. Each token
still asks for its own list only, and less than its own list still fails.

A config error, a failed step or an answer that is not a JSON object raises
TokenError; the caller logs "github app token: <reason>" and fails the step
github-token. No reason holds the text of an answer of 200.
"""

import base64
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

JWT_LIFETIME = 540
CLOCK_DRIFT = 60
LEVELS = {"read": 1, "write": 2, "admin": 3}
IMPLIED = {"metadata": "read"}  # every App and every token has it


class TokenError(RuntimeError):
    pass


@dataclass(frozen=True)
class App:
    """A GitHub App of a provider: the prefix of its env vars, its default key file, whether it may
    have a token for several repositories of one owner, and the most it may ask for (None: no limit)."""

    provider: str
    prefix: str
    key_file: str
    many: bool = False
    most: dict | None = None


# The App of the Renovate reviewer: GITHUB_APP_*, GITHUB_REPOSITORY.
REVIEWER = App("github-reviewer", "", "/github-app/private-key.pem")
# The reviewer App of the merge check: MERGE_CHECK_GITHUB_APP_*, MERGE_CHECK_GITHUB_REPOSITORY. Its
# token may write check runs and reviews and read the rest, and never more (design 0011, sections 4.1
# and 4.5). Actions read is for proof 3 of the class lists: the jobs of the CI run (owner decision of
# 2026-12-16). Pull requests write is for the reviews on the repositories of MERGE_CHECK_REVIEW_REPOSITORIES.
MERGE_CHECK = App(
    "github-merge-check",
    "MERGE_CHECK_",
    "/github-app-merge-check/private-key.pem",
    many=True,
    most={"checks": "write", "actions": "read", "pull_requests": "write", "contents": "read", "metadata": "read"},
)
APPS = (REVIEWER, MERGE_CHECK)


def parse_permissions(text: str, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        name, sep, level = item.partition(":")
        name, level = name.strip(), level.strip()
        if not sep or not re.fullmatch(r"[a-z_]+", name) or level not in ("read", "write"):
            raise TokenError(f"{prefix}GITHUB_APP_PERMISSIONS: {item!r} is not name:read or name:write")
        out[name] = level
    if not out:
        raise TokenError(f"{prefix}GITHUB_APP_PERMISSIONS is empty")
    return out


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: str, key_file: str, now: int) -> str:
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {"iat": now - CLOCK_DRIFT, "exp": now + JWT_LIFETIME, "iss": app_id}
    signing_input = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}"
    done = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key_file],
        input=signing_input.encode(),
        capture_output=True,
        timeout=30,
        check=False,
    )
    if done.returncode != 0 or not done.stdout:
        raise TokenError(f"openssl could not sign the JWT (exit {done.returncode})")
    return f"{signing_input}.{b64url(done.stdout)}"


def call(api: str, method: str, path: str, jwt: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        api.rstrip("/") + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {jwt}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tnwks-workflow-providers",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read() or b"{}"
    except urllib.error.HTTPError as e:
        try:
            message = str(json.loads(e.read() or b"{}").get("message", ""))[:200]
        except ValueError:
            message = ""
        raise TokenError(f"{method} {path}: {e.code} {message}".rstrip()) from None
    # The text of the answer stays out of the log: it can hold a token.
    try:
        answer = json.loads(raw)
    except ValueError:
        raise TokenError(f"{method} {path}: the answer is not JSON") from None
    if not isinstance(answer, dict):
        raise TokenError(f"{method} {path}: the answer is not a JSON object")
    return answer


def compare(where: str, granted: dict, wanted: dict[str, str]) -> tuple[list[str], list[str]]:
    """The names over the list (extra) and under it (missing), as 'where:name'."""
    extra, missing = [], []
    for name, level in sorted((granted or {}).items()):
        if IMPLIED.get(name) == level:
            continue
        if name not in wanted or LEVELS.get(level, 9) > LEVELS[wanted[name]]:
            extra.append(f"{where}:{name}")
    for name, level in sorted(wanted.items()):
        if LEVELS.get((granted or {}).get(name), 0) < LEVELS[level]:
            missing.append(f"{where}:{name}")
    return extra, missing


def drift_check(
    app: dict,
    installation: dict,
    wanted: dict[str, str],
    label: str = "",
    allowed: dict | None = None,
    repos_extra: list[str] | None = None,
) -> list[str]:
    """Log the one drift line; return the names under the list (empty when the mint may go on). More
    than allowed (default the list; for a shared App the union of the lists, shared_list) is drift."""
    extra, missing = [], []
    for where, granted in (("app", app.get("permissions")), ("installation", installation.get("permissions"))):
        extra += compare(where, granted, allowed or wanted)[0]
        missing += compare(where, granted, wanted)[1]
    if installation.get("repository_selection") != "selected":
        extra.append("installation:repository_selection")
    # Design 0011 v1.3: the reviewer App holds contents write, so a repository of the installation that
    # no list names is drift (an "unread" when the list could not be read).
    shown = (repos_extra or [])[:MAX_REPOS_SHOWN]
    extra += [f"repository:{r}" for r in shown]
    if len(repos_extra or []) > len(shown):
        extra.append(f"repository:+{len(repos_extra) - len(shown)}")
    detail = ",".join([f"extra:{n}" for n in extra] + [f"missing:{n}" for n in missing]) or "none"
    result = "drift" if extra or missing else "ok"
    print(f"app-drift result={result} detail={detail}{label}", file=sys.stderr, flush=True)
    return missing


def held_permissions(environ: dict[str, str], prefix: str = "") -> dict[str, str]:
    """The permissions that the App holds on purpose but no token of it asks for (empty when unset): no
    drift, and no token gets them. Design 0011 v1.3: the reviewer App holds contents write, so that
    GitHub counts its approving review, and its tokens still ask for contents read."""
    text = environ.get(f"{prefix}GITHUB_APP_HELD_PERMISSIONS", "").strip()
    if not text:
        return {}
    try:
        return parse_permissions(text, prefix)
    except TokenError as e:
        raise TokenError(f"{prefix}GITHUB_APP_HELD_PERMISSIONS: {e}") from e


def _raise_to(union: dict[str, str], perms: dict[str, str]) -> None:
    for k, v in perms.items():
        if LEVELS[v] > LEVELS.get(union.get(k, ""), 0):
            union[k] = v


def shared_list(environ: dict[str, str], app: App, app_id: str, wanted: dict[str, str]) -> tuple[dict, list[str]]:
    """The list that the drift check of this App compares with, and the providers that share it: the
    union of the lists of each provider whose App ID is this one, at the highest level of each name. A
    list that does not parse, or asks for more than its App may have, adds nothing, so its names stay
    drift. The held permissions of each (held_permissions) join the union. The token of each provider
    still asks for its own list only."""
    union, shared = dict(wanted), []
    _raise_to(union, held_permissions(environ, app.prefix))
    for other in APPS:
        if other is app or environ.get(f"{other.prefix}GITHUB_APP_ID", "").strip() != app_id:
            continue
        try:
            theirs = parse_permissions(environ.get(f"{other.prefix}GITHUB_APP_PERMISSIONS", ""), other.prefix)
            theirs_held = held_permissions(environ, other.prefix)
        except (TokenError, ValueError, KeyError):
            continue
        most = other.most
        if most is not None and any(LEVELS[v] > LEVELS.get(most.get(k, ""), 0) for k, v in theirs.items()):
            continue
        _raise_to(union, theirs)
        _raise_to(union, theirs_held)
        shared.append(other.provider)
    return union, shared


MAX_REPOS_SHOWN = 20


def shared_repositories(environ: dict[str, str], app: App, app_id: str, repository: str) -> set[str]:
    """The repositories that the installation of this App may hold, lower case: the list of this
    provider and the list of each provider whose App ID is this one. More is drift (drift_check)."""
    union = {r.strip().lower() for r in repository.split(",") if r.strip()}
    for other in APPS:
        if other is app or environ.get(f"{other.prefix}GITHUB_APP_ID", "").strip() != app_id:
            continue
        union |= {
            r.strip().lower() for r in environ.get(f"{other.prefix}GITHUB_REPOSITORY", "").split(",") if r.strip()
        }
    return union


def installed_repositories(api: str, jwt: str, installation_id: int) -> list[str]:
    """The full names of the repositories of the installation, lower case. It reads them with a token
    of metadata read only, for the whole installation, which is used for this list and then dropped."""
    answer = call(
        api, "POST", f"/app/installations/{installation_id}/access_tokens", jwt, {"permissions": {"metadata": "read"}}
    )
    token = answer.get("token")
    if not isinstance(token, str) or not token:
        raise TokenError("the answer has no token for the list of repositories")
    names: list[str] = []
    for page in range(1, 11):
        got = call(api, "GET", f"/installation/repositories?per_page=100&page={page}", token)
        repos = got.get("repositories")
        if not isinstance(repos, list):
            raise TokenError("GET /installation/repositories: the answer has no list of repositories")
        names += [str(r.get("full_name", "")).lower() for r in repos if isinstance(r, dict)]
        if len(repos) < 100:
            break
    return sorted(set(names))


def installation_token(
    api: str,
    app_id: str,
    key_file: str,
    repository: str,
    wanted: dict,
    now: int,
    label: str = "",
    allowed: dict | None = None,
    allowed_repos: set[str] | None = None,
) -> dict:
    """A token for the repositories of `repository` (owner/name, or several of one owner, comma separated)."""
    repositories = [r.strip() for r in repository.split(",") if r.strip()]
    owner, name = repositories[0].split("/", 1)
    jwt = app_jwt(app_id, key_file, now)
    app = call(api, "GET", "/app", jwt)
    installation = call(api, "GET", f"/repos/{owner}/{name}/installation", jwt)
    installation_id = installation.get("id")
    if not isinstance(installation_id, int):
        raise TokenError(f"no installation of the App on {repositories[0]}")
    repos_extra = None
    if installation.get("repository_selection") == "selected":
        mine = {r.lower() for r in repositories} | (allowed_repos or set())
        try:
            repos_extra = [r for r in installed_repositories(api, jwt, installation_id) if r not in mine]
        except TokenError:
            repos_extra = ["unread"]
    missing = drift_check(app, installation, wanted, label, allowed, repos_extra)
    if missing:
        raise TokenError(
            f"the App has less than git asks ({', '.join(missing)}): no token. "
            "Grant it in the App settings (and accept it on the installation), or change the list in git"
        )
    answer = call(
        api,
        "POST",
        f"/app/installations/{installation_id}/access_tokens",
        jwt,
        {"repositories": [r.split("/", 1)[1] for r in repositories], "permissions": wanted},
    )
    token = answer.get("token")
    if not isinstance(token, str) or not token:
        raise TokenError("the answer has no token")
    extra, short = compare("token", answer.get("permissions"), wanted)
    if extra or short:
        raise TokenError(f"the token does not have exactly the permissions of git ({', '.join(extra + short)})")
    repos = sorted(r.get("full_name", "").lower() for r in answer.get("repositories") or [])
    if repos != sorted(r.lower() for r in repositories):
        raise TokenError(f"the token is for {repos}, not [{repository}]")
    return {"token": token, "installation_id": installation_id, "expires_at": answer.get("expires_at")}


def mint(environ: dict[str, str], now: int | None = None, app: App | None = None) -> str:
    """Check the App, mint the token, log one line about it, and return the token."""
    app = app or REVIEWER
    p = app.prefix
    app_id = environ.get(f"{p}GITHUB_APP_ID", "").strip()
    if not re.fullmatch(r"[0-9]+|Iv[0-9A-Za-z.]+", app_id):
        raise TokenError(f"{p}GITHUB_APP_ID is not an App ID or a client ID")
    repository = environ.get(f"{p}GITHUB_REPOSITORY", "").strip()
    one = r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+"
    if app.many and re.fullmatch(rf"{one}(,{one})*", repository):
        owners = {r.split("/", 1)[0].lower() for r in repository.split(",")}
        if len(owners) != 1 or len(set(repository.lower().split(","))) != len(repository.split(",")):
            raise TokenError(f"{p}GITHUB_REPOSITORY must name repositories of one owner, each once")
    elif not re.fullmatch(one, repository):
        raise TokenError(f"{p}GITHUB_REPOSITORY is not owner/name")
    wanted = parse_permissions(environ.get(f"{p}GITHUB_APP_PERMISSIONS", ""), p)
    if app.most is not None:
        over = [f"{k}:{v}" for k, v in wanted.items() if LEVELS[v] > LEVELS.get(app.most.get(k, ""), 0)]
        if over:
            raise TokenError(
                f"{p}GITHUB_APP_PERMISSIONS asks for more than the {app.provider} App may have: {','.join(over)}"
            )
    allowed, shared = shared_list(environ, app, app_id, wanted)
    key_file = environ.get(f"{p}GITHUB_APP_KEY_FILE", app.key_file)
    api = environ.get("GITHUB_API_URL", "https://api.github.com")
    label = f" provider={app.provider}" if p else ""
    if shared:
        label += f" shared={','.join(shared)}"
    name = f" ({app.provider})" if p else ""
    try:
        out = installation_token(
            api,
            app_id,
            key_file,
            repository,
            wanted,
            int(time.time() if now is None else now),
            label,
            allowed,
            shared_repositories(environ, app, app_id, repository),
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise TokenError(str(e)) from e
    print(
        f"github app token{name}: installation {out['installation_id']}, {repository} only, "
        f"{','.join(f'{k}:{v}' for k, v in wanted.items())}, expires {out['expires_at']}",
        file=sys.stderr,
        flush=True,
    )
    return out["token"]
