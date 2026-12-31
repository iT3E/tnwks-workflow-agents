"""One run of the merge check, over the repositories of the input.

Input:  {"repos": ["<owner>/<name>", ...]}
Output: {"status": "done", "lines": ["<repo>#<n> <sha7>: <result>", ...], "heads": [...]}
        one line for each open agent pull request that the run handled.

Each step is code but the model call, and a second one when the first sets a flag. For each open pull request of an
agent App, the run reads its comments and the check runs of its head. When the
Merge gate run of the reviewer App on the head was made from the same inputs
(the fingerprint in its external_id), nothing changed and the run goes on.
Else it applies the rules of gate.py from the top, and posts a Merge gate run,
and a Merge check run when the head has none yet or the model was asked
again. The check runs of the App on a head are the state: a run keeps nothing
for the next one.

The tier file and the betterleaks config come from the default branch of the
repository, never from the head. The model sees the prompt, the changed paths
and the diff, after the scan, and nothing else: no title, body, comment or
commit message.

Environment:
    MODEL_GATEWAY_URL, MODEL_GATEWAY_KEY, MODEL_MAX_TOKENS   as for the Renovate reviewer
    MODEL_ID                          unset or agents-workflows: no other name (section 4.1.4)
    MERGE_CHECK_EFFORT                the effort of the call, default high
    MERGE_CHECK_MODEL_TIMEOUT_SECONDS the time of the call, default 300
    GITHUB_TOKEN                      the token of the reviewer App; a placeholder in a sandbox
    GITHUB_API_URL                    default https://api.github.com
    MERGE_CHECK_REPOSITORIES          the repositories it may check, comma separated
    MERGE_CHECK_AGENT_APPS            the logins of the agent Apps whose pull requests it checks
    MERGE_CHECK_OWNER_ID              the numeric id of the user account of the owner
    MERGE_CHECK_APP_ID                the App ID of the reviewer App, to find its own check runs
    BETTERLEAKS                       the scanner, default /usr/local/bin/betterleaks
    MERGE_CHECK_SEAL_URL              the seal records of the write guard (GET), for the seal proof (seals.py)
    SEAL_RECORDS_KEY                  the bearer of that read; a placeholder in a sandbox. Without the two, a
                                      sealed change goes to the owner, as with no [sealed] in the tier file

The privacy terms, in the form of bin/privacy-check, come in the body of the request (privacy_terms, see
BODY_KEYS), from the PRIVACY_TERMS of the run job: never from a variable of the sandbox, which the
gateway keeps in its store and in the Sandbox record.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import traceback
from datetime import datetime, timezone
from pathlib import Path

from contract import ConfigError, InputError, usage

from . import gate, model, proofs, prompt, scan, seals, tiers
from .gate import ACTION, SUCCESS, Gate
from .github import REPO_PATTERN, GitHubError, Repo

NAME = "merge-check"
CHECK = "Merge check"
GATE = "Merge gate"
REQUIRED = (
    "MODEL_GATEWAY_URL",
    "MODEL_GATEWAY_KEY",
    "GITHUB_TOKEN",
    "MERGE_CHECK_REPOSITORIES",
    "MERGE_CHECK_AGENT_APPS",
    "MERGE_CHECK_OWNER_ID",
    "MERGE_CHECK_APP_ID",
)
# The keys of the request body besides input (the contract): the privacy terms, from the run job.
BODY_KEYS = ("privacy_terms",)
MAX_DIFF = 200_000
MAX_FILES = 100
# A Merge gate run that keeps a model answer whose Merge check run could not be posted: the flags, the
# key of the prompt and the time of the answer. Each later Merge gate run of the head carries it until
# a Merge check run is posted, as the check runs API lists only the newest run of each name.
KEPT = re.compile(rf"fp:(?:retry|[0-9a-f]{{40}}):flags:({gate.CODE}|error):([0-9a-f]{{16}}):([0-9]{{8}}T[0-9]{{6}}Z)")
# The external_id of a Merge check run: the flags (or error, none) and the key of the prompt they were made under.
ANSWER_ID = re.compile(rf"flags:({gate.CODE}|error|none):([0-9a-f]{{16}})")
# The format of the record of the main inputs in the output.text of each Merge gate run.
RECORD_FORMAT = "merge-check/main-inputs/v1"
# The value of build_success_workflow in the tier file: a workflow file directly under .github/workflows/.
WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9._-]+\.ya?ml")
# The most runs of the workflow of Build Success for one head that proof 3 reads the jobs of.
MAX_BUILD_RUNS = 20
# A line break or other control character in a path could add lines of its own to the block of the model.
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
BETTERLEAKS_CONFIG = ".betterleaks.toml"
NO_CALL = "none"
ERROR = "error"

log = logging.getLogger(__name__)


def check_config() -> None:
    missing = [name for name in REQUIRED if not os.environ.get(name)]
    if missing:
        raise ConfigError(f"{NAME}: missing environment variables: {', '.join(missing)}")
    for name in ("MERGE_CHECK_OWNER_ID", "MERGE_CHECK_APP_ID"):
        if not re.fullmatch(r"[1-9][0-9]*", os.environ[name].strip()):
            raise ConfigError(f"{NAME}: {name} is not a number")
    if os.environ.get("MODEL_ID", "").strip() not in ("", model.DEFAULT_MODEL_ID):
        want = model.DEFAULT_MODEL_ID
        raise ConfigError(f"{NAME}: the model of the merge check is {want}; MODEL_ID may not name another")
    model.effort()
    model.timeout()
    review = csv("MERGE_CHECK_REVIEW_REPOSITORIES")
    if review and not os.environ.get("MERGE_CHECK_REVIEWER_LOGIN", "").strip():
        raise ConfigError(f"{NAME}: MERGE_CHECK_REVIEW_REPOSITORIES needs MERGE_CHECK_REVIEWER_LOGIN")
    if not review <= csv("MERGE_CHECK_REPOSITORIES"):
        raise ConfigError(f"{NAME}: MERGE_CHECK_REVIEW_REPOSITORIES names a repository it does not check")


def terms_of(raw) -> list[str]:
    """The privacy terms of the request body. ConfigError, with no text of the value, when there are none
    or they do not read: the run job sends them (its PRIVACY_TERMS), so a missing list is its config."""
    try:
        terms = scan.read_terms(raw) if isinstance(raw, str) and raw.strip() else []
    except Exception:  # noqa: BLE001  (any fault of the value is a config error that names none of it)
        terms = []
    if not terms or not all(isinstance(t, str) and t.strip() for t in terms):
        raise ConfigError(f"{NAME}: the request has no privacy_terms that read as a list of terms")
    return terms


def code_version() -> str:
    """A hash of the source of this package. A new version of the rules, the prompt or the number keys
    decides each open head again."""
    h = hashlib.sha256()
    for f in sorted(Path(__file__).parent.glob("*.py")):
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


CODE_VERSION = code_version()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(when: datetime) -> str:
    """A time in the compact UTC form of a kept answer, such as 20261216T050000Z."""
    return when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def prompt_sha(name: str) -> str:
    """The SHA-256 of the two prompts of a repository (its name without the owner)."""
    return hashlib.sha256((prompt.text(name) + "\0" + prompt.SECOND).encode()).hexdigest()


def prompt_key(name: str) -> str:
    """The key of the prompt in the external_id of an answer: a new prompt asks the model again."""
    return prompt_sha(name)[:16]


def csv(name: str) -> set[str]:
    return {x.strip().lower() for x in os.environ.get(name, "").split(",") if x.strip()}


def parse_input(payload: dict) -> list[str]:
    repos = payload.get("repos")
    if not isinstance(repos, list) or not repos or len(repos) > 20:
        raise InputError("`repos` must be a list of 1 to 20 <owner>/<name>")
    allowed = csv("MERGE_CHECK_REPOSITORIES")
    for r in repos:
        if not isinstance(r, str) or not REPO_PATTERN.match(r):
            raise InputError("`repos` must be a list of <owner>/<name>")
        if r.lower() not in allowed:
            raise InputError(f"the agent does not check {r}")
    return list(dict.fromkeys(repos))


def newest(runs: list[dict], name: str) -> dict | None:
    named = [r for r in runs if r.get("name") == name]
    return max(named, key=lambda r: r.get("id") or 0) if named else None


def fingerprint(pr: dict, comments: list[dict], others: list[dict], main: list) -> str:
    """The inputs that can change the gate of a head with no push: the base, the draft state, the
    texts of the skip rule, the comments, the check runs of other Apps on the head, and the inputs
    of the default branch and the code (Run.main_inputs)."""
    data = [
        main,
        pr["head"]["sha"],
        (pr.get("base") or {}).get("ref"),
        bool(pr.get("draft")),
        pr.get("title"),
        pr.get("body"),
        sorted((c.get("id"), c.get("updated_at")) for c in comments),
        sorted((r.get("id"), r.get("status"), r.get("conclusion")) for r in others),
    ]
    return hashlib.sha256(json.dumps(data, default=str).encode()).hexdigest()[:40]


def yaml_strict(text: str) -> None:
    """Parse a YAML text as Flux reads it; ValueError for an error or a repeated key."""
    import yaml

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=True)
                if not isinstance(key, (str, int, float, bool)) or key in seen:
                    raise yaml.constructor.ConstructorError(None, None, "a repeated key", key_node.start_mark)
                seen.add(key)
            return super().construct_mapping(node, deep)

    try:
        list(yaml.load_all(text, Loader=Loader))
    except (yaml.YAMLError, ValueError, TypeError, RecursionError) as e:
        raise ValueError(type(e).__name__) from None


def model_block(pr_id: str, files: list[dict]) -> str:
    """The block of the pull request for the model: the id, the changed paths and the diff, nothing else."""
    paths = []
    for f in files:
        old = f.get("previous_filename")
        paths.append(f"{f.get('status')} {old + ' -> ' if old else ''}{f['filename']}")
    diffs = [
        f"diff --git a/{f.get('previous_filename') or f['filename']} b/{f['filename']}\n{f['patch']}" for f in files
    ]
    return "\n".join([f"##### PR {pr_id}", "", "Changed paths:", *paths, "", "Diff:", *diffs, ""])


class Run:
    def __init__(self, gh: Repo, terms: list[str], ask=None):
        self.gh = gh
        self.ask = ask or model.ask
        self.tmp: list = []
        self.owner_id = int(os.environ["MERGE_CHECK_OWNER_ID"])
        self.app_id = int(os.environ["MERGE_CHECK_APP_ID"])
        self.apps = csv("MERGE_CHECK_AGENT_APPS")
        self.terms = scan.patterns(terms)
        # A hash of the terms, never the terms: a new list decides each open head again (rule 6).
        self.terms_hash = hashlib.sha256("\n".join(sorted(terms)).encode()).hexdigest()
        name = gh.repo.split("/", 1)[1]
        self.prompt_text = prompt.text(name)
        self.prompt_sha = prompt_sha(name)
        self.prompt_key = self.prompt_sha[:16]
        self._main: dict = {}
        # Design 0011 v1.3 (4.5): on these repositories the reviewer App also reviews each agent head.
        self.reviews_on = gh.repo.lower() in csv("MERGE_CHECK_REVIEW_REPOSITORIES")
        self.reviewer = os.environ.get("MERGE_CHECK_REVIEWER_LOGIN", "").strip().lower()

    # ---- the default branch, read once for each repository and run
    def main_branch(self, pr: dict) -> str:
        return pr["base"]["repo"]["default_branch"]

    def main_commit(self, branch: str) -> str:
        """The commit of the default branch for this run. It is resolved once, and each input of the
        default branch is read at it, so a push to the branch during the run changes nothing it reads."""
        if "sha" not in self._main:
            self._main["sha"] = self.gh.commit_sha(branch)
            self._main["read_at"] = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        return self._main["sha"]

    def main_tree(self, branch: str) -> dict[str, dict]:
        if "tree" not in self._main:
            self._main["tree"] = self.gh.tree_entries(self.main_commit(branch))
        return self._main["tree"]

    def main_inputs(self, branch: str) -> list:
        """What the gate of each head reads besides the pull request: by blob on the default branch,
        the tier file, the betterleaks config, the script of each exception and the workflow file of
        Build Success (build_success_workflow); the version of this
        code; the hash of the prompt; and a hash of the privacy terms. When one of them changes, each
        open head is decided again. A model answer for a head still counts when it was made under the
        same prompt, once the scan of rule 6 has run again on its diff. The Merge gate run records the
        inputs of the default branch (record()), never the terms."""
        if "inputs" not in self._main:
            tree = self.main_tree(branch)
            paths = [tiers.PATH, BETTERLEAKS_CONFIG]
            if self.reviews_on:
                # A change of CODEOWNERS decides each open head again (owners_problem).
                paths.append(tiers.CODEOWNERS)
            try:
                found = self.tier_file(branch)
                paths += sorted({e.script for e in found.exceptions if e.script})
                if found.seal_targets:
                    paths.append(found.seal_targets)
                workflow = found.build_workflow
                if isinstance(workflow, str) and WORKFLOW_PATH.fullmatch(workflow) and workflow not in paths:
                    paths.append(workflow)
            except tiers.TierError:
                pass
            blobs = [[p, (tree.get(p) or {}).get("sha")] for p in paths]
            self._main["inputs"] = [CODE_VERSION, self.prompt_sha, self.terms_hash, blobs]
            self._main["record"] = {
                "format": RECORD_FORMAT,
                "branch": branch,
                "main_sha": self._main["sha"],
                "read_at": self._main["read_at"],
                "files": dict(blobs),
                "code_version": CODE_VERSION,
                "prompt_sha256": self.prompt_sha,
            }
        return self._main["inputs"]

    def record(self, branch: str, more: dict | None = None) -> str:
        """The main inputs a gate was decided on, and when: one JSON line in the output.text of each
        Merge gate run. The write guard refuses a green gate whose files differ from the blobs on the
        default branch now. more: the files of one result besides those of each head (Gate.files)."""
        self.main_inputs(branch)
        now = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        record = self._main["record"] | {"decided_at": now}
        record["files"] = (more or {}) | record["files"]
        return json.dumps(record, sort_keys=True, separators=(",", ":"))

    def tier_file(self, branch: str) -> tiers.Tiers:
        if "tiers" not in self._main:
            try:
                files = self.main_tree(branch)
                ref = self.main_commit(branch)
                text = self.gh.text_at(tiers.PATH, ref)
                if text is None:
                    raise tiers.TierError(f"no {tiers.PATH} on the default branch")
                self._main["tiers"] = tiers.parse(text, set(files), lambda p: self.gh.text_at(p, ref))
            except (GitHubError, tiers.TierError) as e:
                self._main["tiers"] = e
        found = self._main["tiers"]
        if isinstance(found, Exception):
            raise found
        return found

    def owners_problem(self, branch: str, found: tiers.Tiers) -> str | None:
        """On a repository of MERGE_CHECK_REVIEW_REPOSITORIES: why CODEOWNERS and the tier file of the
        default branch disagree, or None. Read once for each run. A disagreement is logged, and each
        head goes to the owner with a comment of the App, never an approval (design 0011 v1.3, 4.5)."""
        if "owners" not in self._main:
            problem = tiers.owners_problem(found, self.main_text(tiers.CODEOWNERS, branch))
            if problem:
                log.warning("%s: %s", self.gh.repo, problem)
            self._main["owners"] = problem
        return self._main["owners"]

    def main_text(self, path: str, branch: str) -> str | None:
        key = ("text", path)
        if key not in self._main:
            self._main[key] = self.gh.text_at(path, self.main_commit(branch))
        return self._main[key]

    # ---- one head
    def handle(self, pr: dict) -> dict:
        number, sha = pr["number"], pr["head"]["sha"]
        out = {"repo": self.gh.repo, "pr": number, "head_sha": sha}
        comments = self.gh.comments(number)
        runs = self.gh.check_runs(sha)
        mine = [r for r in runs if (r.get("app") or {}).get("id") == self.app_id]
        others = [r for r in runs if r not in mine]
        fp = fingerprint(pr, comments, others, self.main_inputs(self.main_branch(pr)))
        last = newest(mine, GATE)
        last_id = (last or {}).get("external_id") or ""
        if last and (last_id == f"fp:{fp}" or last_id.startswith(f"fp:{fp}:flags:")):
            out |= {"result": "unchanged", "gate": last.get("conclusion")}
            # The review of a run whose post failed is posted now (review() posts each state once).
            reason = (last.get("output") or {}).get("title") or ""
            return out | self.review(pr, last.get("conclusion") or "", reason, newest(mine, CHECK))
        last_check = newest(mine, CHECK)
        kept = newest([r for r in mine if KEPT.fullmatch(r.get("external_id") or "")], GATE)
        carry = ""
        if kept and (last_check is None or (kept.get("id") or 0) > (last_check.get("id") or 0)):
            # The answer of an earlier run whose Merge check run could not be posted: it counts as
            # that run would, at the time of the answer, and its Merge check run is posted now with no
            # new model call. Until then each Merge gate run of the head carries it (see KEPT).
            code, key, when = KEPT.fullmatch(kept["external_id"]).groups()
            made = f"{when[:4]}-{when[4:6]}-{when[6:8]}T{when[9:11]}:{when[11:13]}:{when[13:15]}Z"
            last_check = {"external_id": f"flags:{code}:{key}", "completed_at": made, "kept": True, "when": when}
            if key == self.prompt_key:
                carry = f":flags:{code}:{key}:{when}"
        try:
            result, check = self.decide(pr, comments, others, last_check)
        except tiers.TierError as e:
            result, check = Gate(ACTION, f"rule 3: the merge check could not read the pull request ({e})"), None
        except GitHubError as e:
            # Most often a passing fault of GitHub: the next run decides again.
            why = f"rule 3: the merge check could not read the pull request ({e})"
            result, check = Gate(ACTION, why, retry=True), None
        except Exception as e:  # noqa: BLE001  (section 6: each failure sends the head to the owner)
            # A fault of the code or an input it did not expect. The head goes to the owner, the
            # run goes on with the next head, and ends as failed (invoke) so the alert fires.
            out["error"] = error_name(e)
            log.warning("%s#%s %s: %s", self.gh.repo, number, sha[:7], out["error"])
            why = f"rule 3: an error in the merge check ({out['error']}); the next run tries again"
            result, check = Gate(ACTION, why, retry=True), None
        if check is None and last_check is None:
            check = self.check_body(sha, "neutral", f"no call: {result.reason}", NO_CALL)
        if check is not None:
            try:
                posted = self.gh.post_check_run(check)
            except GitHubError as e:
                code = ANSWER_ID.fullmatch(check["external_id"]).group(1)
                if code == NO_CALL:
                    raise
                # The model answered: the Merge gate run keeps the answer, so the next run posts the
                # Merge check run from it and asks the model no second time (4.1.4: no retry).
                out["error"] = f"the post of the Merge check run: {e}"
                log.warning("%s#%s %s: %s", self.gh.repo, number, sha[:7], out["error"])
                why = f"rule 3: the Merge check run could not be posted ({e}); the next run posts it"
                why += " from the kept answer"
                result = Gate(ACTION, why, retry=True)
                # A kept answer that fails to post again keeps the time of the answer, not of this run.
                used = last_check is not None and last_check.get("used")
                when = last_check["when"] if used else stamp(utc_now())
                self.gh.post_check_run(self.gate_body(pr, result, f"fp:retry:flags:{code}:{self.prompt_key}:{when}"))
                return out | {"result": result.conclusion, "gate": result.conclusion, "reason": result.reason}
            carry = ""
            if result.record == "<check>":
                result.record = posted.get("html_url") or f"check run {posted.get('id')}"
        gate_id = ("fp:retry" if result.retry else f"fp:{fp}") + carry
        if result.sealed and not result.retry:
            # Not the id of an unchanged head (above): the next run asks the write guard again. It posts
            # only when the result changed.
            gate_id = f"fp:{fp}:seal"
            shown = (last or {}).get("output") or {}
            if last_id == gate_id and last.get("conclusion") == SUCCESS and shown.get("title") == result.reason[:200]:
                return out | {"result": "unchanged", "gate": SUCCESS}
        self.gh.post_check_run(self.gate_body(pr, result, gate_id))
        out |= {"result": result.conclusion, "gate": result.conclusion, "reason": result.reason}
        if result.retry:
            return out
        return out | self.review(pr, result.conclusion, result.reason, check or newest(mine, CHECK))

    def review(self, pr: dict, conclusion: str, reason: str, check: dict | None) -> dict:
        """The review of the reviewer App on the head (design 0011 v1.3, 4.5), once for each state.

        An approval on a model yes (rule 9, or rule 8 when the second review clears the head), with the reasons of the model. A comment that says why the
        owner must look on a result that sends the head to him. No review on a success of the owner
        command: the owner decided. A head that leaves the model yes loses the approval of the App. A
        failure is logged and the next run tries again; it never changes the gate.
        """
        if not self.reviews_on or not conclusion:
            return {}
        approve = conclusion == SUCCESS and reason in (gate.MODEL_YES, gate.SECOND_YES)
        if conclusion == SUCCESS and not approve:
            return {}
        number, sha = pr["number"], pr["head"]["sha"]
        try:
            mine = [
                r
                for r in self.gh.reviews(number)
                if ((r.get("user") or {}).get("login") or "").lower() == self.reviewer
            ]
            here = [r for r in mine if r.get("commit_id") == sha and r.get("state") in ("APPROVED", "COMMENTED")]
            state = here[-1]["state"] if here else ""
            if state == ("APPROVED" if approve else "COMMENTED"):
                return {"review": state.lower()}
            if not approve:
                for r in mine:
                    if r.get("state") == "APPROVED":
                        self.gh.dismiss_review(number, r["id"], f"The merge check no longer passes this head: {reason}")
            detail = ((check or {}).get("output") or {}).get("summary") or ""
            if approve:
                lines = [f"The merge check passes this head ({sha[:12]}): no path is in the hard tier, and {reason}."]
                lines.append("A push dismisses this approval, and the next run reviews the new head.")
            else:
                lines = [f"The merge check does not pass this head ({sha[:12]}), so the owner reviews it: {reason}."]
            if detail and detail not in reason:
                lines.insert(1, detail)
            self.gh.post_review(number, sha, "APPROVE" if approve else "COMMENT", "\n\n".join(lines)[:60000])
            return {"review": "approved" if approve else "commented"}
        except GitHubError as e:
            log.warning("%s#%s %s: the review: %s", self.gh.repo, number, sha[:7], e)
            return {"review_error": str(e)}

    def check_body(self, sha: str, conclusion: str, summary: str, code: str, title: str = "", text: str = "") -> dict:
        output = {"title": (title or summary)[:200], "summary": summary[:60000]}
        if text:
            output["text"] = text[:60000]
        return {
            "name": CHECK,
            "head_sha": sha,
            "status": "completed",
            "conclusion": conclusion,
            "external_id": f"flags:{code}:{self.prompt_key}",
            "output": output,
        }

    def gate_body(self, pr: dict, result: Gate, external_id: str) -> dict:
        sha = pr["head"]["sha"]
        lines = [result.reason]
        if result.record:
            lines.append(f"Made by: {result.record}")
        if result.conclusion == ACTION:
            lines.append(f"The owner approves this head with a comment of only: /approve-merge {sha}")
        return {
            "name": GATE,
            "head_sha": sha,
            "status": "completed",
            "conclusion": result.conclusion,
            "external_id": external_id,
            "details_url": pr.get("html_url"),
            "output": {
                "title": result.reason[:200],
                "summary": "\n\n".join(lines)[:60000],
                "text": self.record(self.main_branch(pr), result.files),
            },
        }

    def decide(self, pr: dict, comments: list[dict], others: list[dict], last_check: dict | None):
        """The rules of gate.py, from the top. Returns the gate and the Merge check run to post, or None."""
        number, sha = pr["number"], pr["head"]["sha"]
        found = gate.rule_1(pr, self.gh.commits(number))
        if found:
            return found, None
        lazy: dict = {}

        def base_events():
            # The newest change of base, and whether a change of base has no readable time.
            if "events" not in lazy:
                lazy["events"] = gate.base_changes(self.gh.events(number))
            return lazy["events"]

        def base_changed():
            # Rule 2 and a stored answer: a change of base with no readable time sends the head to the
            # owner (the catch-all of handle, rule 3 with a retry).
            changed, unreadable = base_events()
            if unreadable:
                raise ValueError("a change of the base branch has no readable created_at")
            return changed

        # Rule 2: a valid owner command for this head.
        retry = False
        for c in sorted(gate.candidates(comments), key=lambda c: c.get("id") or 0, reverse=True):
            if "pushed" not in lazy:
                lazy["pushed"] = gate.pushed_at(self.gh.activity(pr["head"]["ref"]), sha)
            problem = gate.command_problem(c, self.owner_id, sha, lazy["pushed"], base_changed())
            if problem is None:
                return Gate(SUCCESS, "rule 2: the owner command approves this head", record=c.get("html_url", "")), None
            retry = retry or problem.startswith("no push")
        if pr.get("draft"):
            why = "draft: the model check runs when the pull request is ready for review"
            return Gate(ACTION, why, retry=retry), None

        # Rule 3: read the files, the diff and the tier file.
        branch = self.main_branch(pr)
        files = self.gh.files(number)
        if len(files) > MAX_FILES:
            return Gate(ACTION, f"rule 3: more than {MAX_FILES} files", retry=retry), None
        if any(not isinstance(n, str) or CONTROL.search(n) for f in files for n in tiers.names(f)):
            return Gate(ACTION, "rule 3: a changed path has a line break or another control character"), None
        rules = self.tier_file(branch)
        if self.reviews_on:
            problem = self.owners_problem(branch, rules)
            if problem:
                return Gate(ACTION, f"rule 3: {problem}"), None
        base = self.gh.merge_base(self.main_commit(branch), sha)
        links = "link_or_submodule" in rules.rules
        modes, base_modes = (self.gh.tree(sha), self.gh.tree(base)) if links else ({}, {})
        for f in files:
            f["mode"] = modes.get(f["filename"], "")
            f["base_mode"] = base_modes.get(f.get("previous_filename") or f["filename"], "")
            f["head"] = None if f.get("status") == "removed" else self.gh.text_at(f["filename"], sha)
            old = f.get("previous_filename") or f["filename"]
            f["base"] = None if f.get("status") == "added" else self.gh.text_at(old, base)

        # Rule 4: the hard tier, with its exceptions. The seal proof lifts the content rule sops only: a
        # hard path, a marked block and each other content rule still hold for a sealed file.
        hard, waits, notes = [], [], []
        content, sealed = rules.rules, None
        if rules.seal_targets and any(tiers.is_sealed(f) for f in files):
            sealed = self.seal(files, rules, branch, base, sha)
            if sealed.ok:
                content = [r for r in content if r != "sops"]
            else:
                hard.append(sealed.reason)
                retry = retry or sealed.retry
        for f in files:
            shown = f["filename"]
            reason = tiers.content_reason(content, f, yaml_strict)
            if reason:
                hard.append(reason)
                continue
            for b in rules.blocks:
                if b.path in tiers.names(f) and tiers.block_changed(b, f["base"], f["head"]):
                    hard.append(f"the marked block of {b.path}")
            pats = tiers.hard_paths(rules, f)
            if not pats:
                continue
            ex = tiers.exception_for(rules, f)
            if ex is None:
                hard.append(f"{shown} ({pats[0]})")
                continue
            proof = self.prove(ex, f, others, branch, base, pr, base_events)
            if proof.status == proofs.FAIL:
                hard.append(f"{shown}: {proof.reason}")
            elif proof.status == proofs.WAIT:
                waits.append(proof.reason)
            else:
                notes.append(proof.reason)
        if hard:
            return Gate(ACTION, "rule 4: the hard tier: " + "; ".join(hard[:5]), retry=retry), None
        if sealed is not None:
            # The proof decides, and no model sees a sealed file. The scan runs here, on the whole files.
            text = "\n".join(f"{f['filename']}\n{f['head']}" for f in files)
            held = self.scan_block(sha, text, branch, post=last_check is None)
            if held is not None:
                return held
            return Gate(SUCCESS, sealed.reason, retry=retry, sealed=True, files=sealed.main), None

        # Rule 5: each file has a diff, and the diff fits.
        no_diff = [f["filename"] for f in files if not isinstance(f.get("patch"), str) or not f["patch"]]
        if no_diff:
            return Gate(ACTION, f"rule 5: no diff for {', '.join(no_diff[:5])}", retry=retry), None
        size = sum(len(f["patch"]) for f in files)
        if size > MAX_DIFF:
            return Gate(ACTION, f"rule 5: the diff has {size} characters, over {MAX_DIFF}", retry=retry), None

        # Rules 6 to 9: the scan, the model answer, the flags.
        result, check = self.answer(pr, files, branch, last_check, base_changed)
        if result.conclusion == SUCCESS and waits:
            result = Gate(ACTION, "; ".join(waits))
        if notes and result.conclusion == SUCCESS:
            result.reason += ". " + "; ".join(notes)
        result.retry = result.retry or retry
        return result, check

    def build_origin(self, pr: dict, branch: str, base_events):
        """Why the Build Success run that proof 3 counts may not be the CI run of this head, or None.
        Its check suite must be of GitHub Actions, for this head SHA and the head branch. And it must be
        a job, by id, of a run of the workflow file build_success_workflow of the tier file: for this
        head SHA and head branch, in this repository, of a pull_request event, ended in success. A push
        run does not count.
        Another workflow can post a run of that name with the token of GitHub Actions, in the same
        check suite; it is no job of such a run. An error of the API is rule 3 (handle).

        A pull_request run runs the workflow file of the merge into the base of ITS pull request. So no
        other pull request, open or closed, may have the head branch; and the run counts only when it was
        made after this pull request was opened and after its last change of base, each with a readable
        time."""
        sha, ref = pr["head"]["sha"], pr["head"]["ref"]
        lazy: dict = {}

        def why(run: dict) -> str | None:
            if run.get("head_sha") != sha:
                return "is not for the head"
            workflow = self.tier_file(branch).build_workflow
            if not isinstance(workflow, str) or not workflow:
                return "can not be checked: the tier file names no build_success_workflow"
            if not WORKFLOW_PATH.fullmatch(workflow):
                return "can not be checked: build_success_workflow is not a file of .github/workflows/"
            if workflow not in self.main_tree(branch):
                return "can not be checked: build_success_workflow is not on the default branch"
            run_id = run.get("id")
            if not isinstance(run_id, int) or isinstance(run_id, bool):
                return "has no id"
            suite_id = (run.get("check_suite") or {}).get("id")
            if not isinstance(suite_id, int) or isinstance(suite_id, bool):
                return "names no check suite"
            suite = self.gh.check_suite(suite_id)
            if not proofs.from_actions(suite):
                return "is in a check suite of another App than GitHub Actions"
            if suite.get("head_sha") != sha:
                return "is in a check suite of another commit"
            if not ref or suite.get("head_branch") != ref:
                return "is in a check suite of another branch than the head branch"
            if "branch" not in lazy:
                lazy["branch"] = self.branch_problem(pr["number"], ref)
            if lazy["branch"]:
                return lazy["branch"]
            runs = self.gh.workflow_runs(workflow, sha)
            if len(runs) > MAX_BUILD_RUNS:
                return f"can not be checked: more than {MAX_BUILD_RUNS} runs of {workflow} for the head"
            for w in runs:
                wid = w.get("id")
                if not isinstance(wid, int) or isinstance(wid, bool):
                    continue
                if not any(is_job(j, run_id, wid) for j in self.gh.run_jobs(wid)):
                    continue
                problem = self.run_problem(w, workflow, pr, base_events)
                return f"is a job of a workflow run {problem}" if problem else None
            return f"is not a job of a run of {workflow} for the head"

        return why

    def branch_problem(self, number: int, ref: str) -> str | None:
        """Why the head branch may have CI runs of another pull request, or None: a pull_request run of
        another pull request from the head branch ran the workflow file of the merge into its base."""
        owner = self.gh.repo.split("/", 1)[0]
        numbers = [p.get("number") if isinstance(p, dict) else None for p in self.gh.branch_pulls(owner, ref)]
        if any(n != number for n in numbers):
            return "can not be checked: another pull request, open or closed, has the head branch"
        if number not in numbers:
            return "can not be checked: GitHub lists no pull request of the head branch"
        return None

    def run_problem(self, w: dict, workflow: str, pr: dict, base_events) -> str | None:
        """Why a workflow run is not the CI run of the head, or None."""
        sha, ref = pr["head"]["sha"], pr["head"]["ref"]
        if str(w.get("path") or "").split("@", 1)[0] != workflow:
            return "of another workflow file"
        if w.get("head_sha") != sha:
            return "of another commit"
        if not ref or w.get("head_branch") != ref:
            return "of another branch than the head branch"
        here = self.gh.repo.lower()
        repos = [(w.get(k) or {}).get("full_name") for k in ("repository", "head_repository")]
        if any(not isinstance(r, str) or r.lower() != here for r in repos):
            return "of a fork or another repository"
        if w.get("event") != "pull_request":
            return "of an event other than pull_request"
        listed = w.get("pull_requests")
        if listed is not None and not isinstance(listed, list):
            return "with a bad list of pull requests"
        for p in listed or []:
            if not isinstance(p, dict) or p.get("number") != pr["number"]:
                return "listed for another pull request"
            if (p.get("base") or {}).get("ref") != pr["base"]["ref"]:
                return "listed for another base branch"
        made, opened = gate.when(w.get("created_at")), gate.when(pr.get("created_at"))
        if made is None or opened is None:
            return "that can not be placed in time: no created_at"
        if made <= opened:
            return "made before the pull request was opened"
        changed, unreadable = base_events()
        if unreadable:
            return "that can not be placed in time: a change of the base branch has no readable created_at"
        if changed is not None and made <= changed:
            return "made before the last change of the base branch"
        if w.get("status") != "completed" or w.get("conclusion") != "success":
            return "that did not succeed"
        return None

    def seal(self, files: list[dict], rules: tiers.Tiers, branch: str, base: str, sha: str) -> seals.Result:
        """The seal proof (seals.py) of the head. The target list is the one of the default branch, and each
        file is read as bytes at the commit of its tree."""
        import yaml

        text = self.main_text(rules.seal_targets, branch) or ""
        try:
            yaml_strict(text)
            targets = seals.read_targets(yaml.safe_load(text))
        except (ValueError, yaml.YAMLError) as e:
            return seals.Result(False, f"the seal record: the target list is not valid ({e})")
        commits = {"head": sha, "main": self.main_commit(branch)}
        url, key = (os.environ.get(n, "").strip() for n in ("MERGE_CHECK_SEAL_URL", "SEAL_RECORDS_KEY"))
        return seals.prove(
            targets,
            files,
            self.gh.tree_entries(sha),
            self.gh.tree_entries(base),
            self.main_tree(branch),
            lambda path, where: self.gh.bytes_at(path, commits[where]),
            lambda: seals.fetch(url, key),
        )

    def prove(self, ex: tiers.Exemption, f: dict, others: list[dict], branch: str, base: str, pr: dict, base_events):
        sha = pr["head"]["sha"]
        if ex.proof == "number_keys":
            return proofs.number_keys(f["base"], f["head"])
        if ex.proof == "setting_keys":
            return proofs.setting_keys(f["base"], f["head"])
        if ex.proof == "state_move":
            return proofs.state_move(f["base"], f["head"])

        def trees():
            import tempfile
            from pathlib import Path

            script_text = self.main_text(ex.script, branch)
            if script_text is None:
                raise ValueError("no generator on the default branch")
            root = Path(tempfile.mkdtemp(prefix="merge-check-tree-"))
            self.tmp.append(root)
            head_root, base_root = root / "head", root / "base"
            proofs.tree_of(self.gh.tarball(sha), head_root)
            proofs.tree_of(self.gh.tarball(base), base_root)
            return head_root, base_root, ex.script, script_text

        return proofs.classlist(f["base"], f["head"], others, trees, self.build_origin(pr, branch, base_events))

    def answer(self, pr: dict, files: list[dict], branch: str, last_check: dict | None, base_changed):
        sha = pr["head"]["sha"]
        stored = self.stored_answer(sha, last_check, base_changed)
        pr_id = f"{self.gh.repo}#{pr['number']}"
        block = model_block(pr_id, files)
        # Rule 6 comes before rule 7, for a stored answer too: a new term or betterleaks rule holds it.
        # A stored answer keeps its Merge check run, so that a later run can still use it.
        held = self.scan_block(sha, block, branch, post=stored is None)
        if held is not None:
            return held
        if stored is not None:
            return stored
        text = self.prompt_text + "\n" + block
        try:
            reply = self.ask(text, NAME)
        except Exception as e:  # noqa: BLE001  (each failure of the call sends the head to the owner)
            why = f"rule 7: the model call failed ({type(e).__name__})"
            return Gate(ACTION, why), self.check_body(sha, "neutral", why, ERROR)
        try:
            flags, reason = gate.parse_answer(reply, pr_id)
        except ValueError as e:
            why = f"rule 7: the model answer is not valid: {e}"
            return Gate(ACTION, why), self.check_body(sha, "neutral", why, ERROR)
        note = f"Reason of the model: {reason}"
        raised = [name for name in gate.FLAGS if flags[name]]
        if not raised:
            return gate.from_flags(flags, None, "<check>"), self.flags_check(sha, flags, None, note)
        # Rule 8: a second review of the same block. The owner sees the head only when it agrees.
        try:
            reply = self.ask(prompt.second(self.gh.repo.split("/", 1)[1], raised, reason) + "\n" + block, NAME)
        except Exception as e:  # noqa: BLE001  (as for the first call)
            why = f"rule 7: the model set {', '.join(raised)}, and the call of the second review failed ({type(e).__name__})"
            return Gate(ACTION, why), self.check_body(sha, "neutral", why, ERROR, text=note)
        try:
            second, found, more = gate.parse_second(reply, pr_id)
        except ValueError as e:
            why = f"rule 7: the model set {', '.join(raised)}, and the answer of the second review is not valid: {e}"
            return Gate(ACTION, why), self.check_body(sha, "neutral", why, ERROR, text=note)
        note += f"\n\nSecond review: it confirms {', '.join(found) or 'no flag'}. Reason: {more}"
        return gate.from_flags(flags, second, "<check>"), self.flags_check(sha, flags, second, note)

    def stored_answer(self, sha: str, last_check: dict | None, base_changed):
        """The result of an answer for this head that is newer than the last change of the base, or
        None. A kept answer comes with the Merge check run to post for it."""
        if last_check is None:
            return None
        m = ANSWER_ID.fullmatch(last_check.get("external_id") or "")
        if m is None or m.group(2) != self.prompt_key:
            # An answer made under another prompt does not count: the model is asked again.
            return None
        code = m.group(1)
        made = gate.when(last_check.get("completed_at"))
        changed = base_changed()
        if made is None or (changed is not None and made <= changed):
            return None
        kept = bool(last_check.get("kept"))
        note = (
            f"From a kept answer of the same head ({sha}) and the same prompt (key {self.prompt_key}):"
            f" an earlier run asked the model at {last_check.get('completed_at')}, the post of its Merge"
            " check run failed, and its Merge gate run kept the flags. The reason of the model was not kept."
        )
        if code == ERROR:
            why = "rule 7: the model call of this head failed; a push makes a new head"
            if not kept:
                return Gate(ACTION, why), None
            last_check["used"] = True
            return Gate(ACTION, why), self.check_body(sha, "neutral", f"{why}. {note}", ERROR, text=note)
        found = gate.from_code(code)
        if found is None:
            return None
        flags, second = found
        if kept:
            last_check["used"] = True
            return gate.from_flags(flags, second, "<check>"), self.flags_check(sha, flags, second, note, kept=True)
        return gate.from_flags(flags, second, last_check.get("html_url") or ""), None

    def scan_block(self, sha: str, block: str, branch: str, post: bool):
        """Rule 6 on the block of the model: a privacy term, a secret, or a scan that can not run.
        None when the block is clean; else the gate, and a neutral Merge check run when post."""
        try:
            if scan.has_term(block, self.terms):
                why = "rule 6: the scan found a privacy term in the diff; no model call"
            elif scan.has_secret(block, self.main_text(BETTERLEAKS_CONFIG, branch) or ""):
                why = "rule 6: the scan found a secret in the diff; no model call"
            else:
                return None
        except scan.ScanError as e:
            why = f"rule 6: the scan could not run ({e}); no model call"
        return Gate(ACTION, why), (self.check_body(sha, "neutral", why, NO_CALL) if post else None)

    def flags_check(self, sha: str, flags: dict[str, bool], second: str | None, note: str, kept: bool = False) -> dict:
        table = "\n".join(f"| {name} | {str(flags[name]).lower()} |" for name in gate.FLAGS)
        summary = f"| Flag | Answer |\n| --- | --- |\n{table}\n\n{note}"
        raised = [name for name in gate.FLAGS if flags[name]]
        title = f"Flags: {', '.join(raised)}" if raised else "No flag"
        code = gate.flags_code(flags)
        if raised:
            code += f"-{second}"
            title += "; the second review clears the head" if second == gate.CLEARED else "; the second review agrees"
        title += " (kept answer)" if kept else ""
        passed = not raised or second == gate.CLEARED
        return self.check_body(sha, "success" if passed else "neutral", summary, code, title, note if kept else "")

    def pulls(self) -> list[dict]:
        return [p for p in self.gh.open_pulls() if ((p.get("user") or {}).get("login") or "").lower() in self.apps]


def line(h: dict) -> str:
    text = f"{h['repo']}#{h['pr']} {h['head_sha'][:7]}: {h['result']}"
    return text + (f": {h['reason']}" if h.get("reason") else "")


def is_job(job: dict, check_run_id: int, run_id: int) -> bool:
    """A job of the workflow run run_id whose check run is check_run_id (a job and its check run share the id)."""
    if job.get("run_id") != run_id:
        return False
    url = str(job.get("check_run_url") or "")
    return job.get("id") == check_run_id or url.endswith(f"/check-runs/{check_run_id}")


def error_name(e: BaseException) -> str:
    """The type of an error and the line of this package that raised it; no text of the error,
    as that can hold text of the pull request."""
    here = [f for f in traceback.extract_tb(e.__traceback__) if Path(f.filename).parent == Path(__file__).parent]
    where = f" at {Path(here[-1].filename).name}:{here[-1].lineno}" if here else ""
    return f"{type(e).__name__}{where}"


def run_repo(repo: str, terms: list[str], ask=None) -> list[dict]:
    gh = Repo(os.environ.get("GITHUB_API_URL", "https://api.github.com"), os.environ["GITHUB_TOKEN"], repo)
    run = Run(gh, terms, ask)
    try:
        heads = []
        for pr in run.pulls():
            try:
                h = run.handle(pr)
            except GitHubError:
                raise
            except Exception as e:  # noqa: BLE001  (one head must not stop the others)
                sha = str((pr.get("head") or {}).get("sha") or "")
                h = {"repo": repo, "pr": pr.get("number"), "head_sha": sha, "result": "error", "error": error_name(e)}
                h["reason"] = h["error"]
            log.info("%s", line(h))
            heads.append(h)
        return heads
    finally:
        gh.close()
        for root in run.tmp:
            shutil.rmtree(root, ignore_errors=True)


async def invoke(payload: dict, privacy_terms: str | None = None) -> dict:
    check_config()
    used = usage.start()
    # A request that is not valid is an input error (400) before the terms of the request are read.
    repos = parse_input(payload)
    terms = terms_of(privacy_terms)
    heads, errors = [], []
    for repo in repos:
        try:
            heads += await asyncio.to_thread(run_repo, repo, terms)
        except GitHubError as e:
            errors.append(f"{repo}: {e}")
        except Exception as e:  # noqa: BLE001  (one repository must not stop the others)
            errors.append(f"{repo}: {error_name(e)}")
    failed = [f"{h['repo']}#{h['pr']} ({h['error']})" for h in heads if h.get("error")]
    if failed:
        errors.append(f"{len(failed)} head(s) had an error: " + ", ".join(failed))
    if errors:
        raise RuntimeError("the merge check could not finish: " + "; ".join(errors))
    return {"status": "done", "lines": [line(h) for h in heads], "heads": heads, "usage": used}
