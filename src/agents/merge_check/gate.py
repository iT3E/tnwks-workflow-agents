"""The rules of the gate that need no I/O: the skip rule, the owner command and the model answer.

The rules of section 4.1.2 of the design, from the top; the first rule that
matches decides (agent.py applies them in that order):

    1  the base is not the default branch, or a skip instruction   failure
    2  a valid owner command names this head                         success
    3  the files, the diff or the tier file can not be read          action required
    4  a path in the hard tier that no exception covers              action required
       a sealed change that the seal proof passes (seals.py; off     success, no model call
       until the tier file has [sealed]), after the scan of rule 6
    5  a file with no diff, or more than 200,000 characters of diff  action required
    6  a privacy term or a secret in the diff                         action required, no model call
    7  the model answer is not valid, or the call fails               action required
    8  one of the five flags is true: a second review of the model
       it finds that data is deleted, or that the owner must decide   action required
       it finds neither                                               success
    9  all five flags are false                                       success
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
# The owner command: only /approve-merge and the full head SHA.
COMMAND = re.compile(r"^\s*/approve-merge[ \t]+([0-9a-f]{40})\s*$")
# The skip instructions of GitHub Actions: [skip ci], [ci skip], [no ci],
# [skip actions], [actions skip], and the trailer skip-checks: true. Matched
# with any case and any spaces, which is stricter than GitHub.
SKIP = re.compile(
    r"\[\s*(?:skip\s+ci|ci\s+skip|no\s+ci|skip\s+actions|actions\s+skip)\s*\]|skip-checks\s*:\s*true",
    re.IGNORECASE,
)
FLAGS = ("grants_access", "egress_or_exposure", "deletes_data", "flux_source", "guardrail")
ANSWER_KEYS = frozenset({"pr", *FLAGS, "merge", "reason"})
BASE_CHANGES = ("base_ref_changed", "automatic_base_change_succeeded")

SUCCESS, FAILURE, ACTION = "success", "failure", "action_required"
# The reason of a success of rule 9: the one result on which the reviewer App approves (design 0011, 4.5).
MODEL_YES = "the model check set no flag"
# The reason of a success of rule 8: the first review set a flag and the second cleared the head. The
# reviewer App approves on it too.
SECOND_YES = "the second model review found nothing that the owner must decide"
SECOND_KEYS = frozenset({"pr", "confirmed_flags", "deletes_data", "needs_owner", "reason"})
# The results of the second review, as the letter in the external_id of an answer.
CLEARED, OWNER, DELETES = "n", "o", "d"
# The code of an answer: the five flags of the first review, and the result of the second when one is true.
CODE = r"[01]{5}(?:-[nod])?"


@dataclass
class Gate:
    conclusion: str
    reason: str
    # What made a success: the URL of the owner command or of the Merge check run.
    record: str = ""
    # The result can change with no change on GitHub that the fingerprint sees
    # (the activity API lags): the next run decides again.
    retry: bool = False
    # A pass of the seal proof: each run decides it again, as a newer seal is no change on GitHub.
    sealed: bool = False
    # More files of the default branch that the result was decided on, path to blob: they go into the record
    # of the gate, so the write guard refuses the merge when one of them changes.
    files: dict = field(default_factory=dict)


def when(stamp: str | None) -> datetime | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def skip_marker(pr: dict, commits: list[dict]) -> str | None:
    """Where the pull request holds a skip instruction of GitHub Actions, or None."""
    for where in ("title", "body"):
        if SKIP.search(pr.get(where) or ""):
            return f"its {where}"
    for c in commits:
        if SKIP.search((c.get("commit") or {}).get("message") or ""):
            return f"the message of commit {str(c.get('sha', ''))[:7]}"
    return None


def base_is_default(pr: dict) -> bool:
    base = pr.get("base") or {}
    default = (base.get("repo") or {}).get("default_branch")
    return bool(default) and base.get("ref") == default


def rule_1(pr: dict, commits: list[dict]) -> Gate | None:
    if not base_is_default(pr):
        return Gate(FAILURE, f"the base {(pr.get('base') or {}).get('ref')} is not the default branch")
    marker = skip_marker(pr, commits)
    if marker:
        return Gate(FAILURE, f"{marker} holds a skip instruction of GitHub Actions; take it out and push again")
    return None


def candidates(comments: list[dict]) -> list[dict]:
    """The comments that hold an owner command in their form, whoever wrote them."""
    return [c for c in comments if COMMAND.match(c.get("body") or "")]


def base_changes(events: list[dict]) -> tuple[datetime | None, bool]:
    """The time of the newest change of base, and whether a change of base has no readable time."""
    found = [when(e.get("created_at")) for e in events if e.get("event") in BASE_CHANGES]
    stamps = [s for s in found if s]
    return (max(stamps) if stamps else None), len(stamps) != len(found)


def pushed_at(activity: list[dict], head_sha: str) -> datetime | None:
    """The time of the newest push that made the head, from the activity of the branch. ValueError
    when a push of the head has no readable time: the owner command can then not be placed after
    it, so the head goes to the owner (rule 3), as for a change of base with no readable time."""
    found = [when(e.get("timestamp")) for e in activity if e.get("after") == head_sha]
    if not all(found):
        raise ValueError("a push of the head has no readable timestamp")
    return max(found) if found else None


def command_problem(
    comment: dict, owner_id: int, head_sha: str, pushed: datetime | None, base_changed: datetime | None
) -> str | None:
    """Why a comment in the form of the command does not approve this head, or None when it does."""
    user = comment.get("user") or {}
    m = COMMAND.match(comment.get("body") or "")
    if not m:
        return "not the command"
    if user.get("id") != owner_id or isinstance(user.get("id"), bool) or user.get("type") != "User":
        return "not from the user account of the owner"
    if comment.get("performed_via_github_app"):
        return "posted through an App"
    if m.group(1) != head_sha:
        return f"it names {m.group(1)[:7]}, not the head"
    made = when(comment.get("created_at"))
    if made is None:
        return "no time"
    if pushed is None:
        return "no push of the head in the activity of the branch yet"
    if made <= pushed:
        return "older than the push of the head"
    if base_changed is not None and made <= base_changed:
        return "older than the last change of the base"
    return None


def _once(items: list) -> dict:
    out = dict(items)
    if len(out) != len(items):
        raise ValueError("a repeated key")
    return out


def _one_object(text: str, keys: frozenset) -> dict:
    text = (text or "").strip()
    if not text or "\n" in text:
        raise ValueError("the answer is not one line")
    try:
        data = json.loads(text, object_pairs_hook=_once)
    except ValueError:
        raise ValueError("the answer is not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    if set(data) != keys:
        raise ValueError("the answer does not have exactly the keys of the prompt")
    return data


def _same_pr(data: dict, pr_id: str) -> None:
    if not isinstance(data["pr"], str):
        raise ValueError("pr is not a text")
    if data["pr"] != pr_id:
        # An answer for another id, such as a fake block inside the diff, does not count.
        raise ValueError("pr is not the id of this pull request")
    if not isinstance(data["reason"], str):
        raise ValueError("the reason is not a text")


def parse_answer(text: str, pr_id: str) -> tuple[dict[str, bool], str]:
    """The five flags and the reason of a valid answer for the block of pr_id (<owner>/<repo>#<n>).
    ValueError says why an answer is not valid (rule 7)."""
    data = _one_object(text, ANSWER_KEYS)
    flags = {}
    for name in FLAGS:
        if not isinstance(data[name], bool):
            raise ValueError(f"{name} is not a JSON boolean")
        flags[name] = data[name]
    want = "no" if any(flags.values()) else "yes"
    if data["merge"] != want:
        raise ValueError(f"merge is {data['merge']!r}, but the flags say {want!r}")
    _same_pr(data, pr_id)
    return flags, data["reason"]


def parse_second(text: str, pr_id: str) -> tuple[str, list[str], str]:
    """The result, the confirmed flags and the reason of a valid answer of the second review.
    ValueError says why an answer is not valid (rule 7)."""
    data = _one_object(text, SECOND_KEYS)
    for name in ("deletes_data", "needs_owner"):
        if not isinstance(data[name], bool):
            raise ValueError(f"{name} is not a JSON boolean")
    found = data["confirmed_flags"]
    if not isinstance(found, list) or any(not isinstance(x, str) or x not in FLAGS for x in found):
        raise ValueError("confirmed_flags is not a list of flags")
    _same_pr(data, pr_id)
    result = DELETES if data["deletes_data"] else OWNER if data["needs_owner"] else CLEARED
    return result, [name for name in FLAGS if name in found], data["reason"]


def flags_code(flags: dict[str, bool]) -> str:
    return "".join("1" if flags[name] else "0" for name in FLAGS)


def flags_of(code: str) -> dict[str, bool] | None:
    if not re.fullmatch(r"[01]{5}", code or ""):
        return None
    return {name: bit == "1" for name, bit in zip(FLAGS, code)}


def from_flags(flags: dict[str, bool], second: str | None, record: str) -> Gate:
    """Rules 8 and 9: the result from the flags of the first review and the result of the second only."""
    raised = ", ".join(name for name in FLAGS if flags[name])
    if not raised:
        return Gate(SUCCESS, MODEL_YES, record=record)
    if second == CLEARED:
        return Gate(SUCCESS, SECOND_YES, record=record)
    if second == DELETES:
        return Gate(ACTION, f"the model check set {raised}, and the second review finds that data is deleted")
    return Gate(ACTION, f"the model check set {raised}, and the second review agrees: the owner decides")


def from_code(code: str) -> tuple[dict[str, bool], str | None] | None:
    """The flags and the second result of a stored answer. None when the code is not whole: a flag with
    no second result, or a second result with no flag."""
    if not re.fullmatch(CODE, code or ""):
        return None
    bits, _, second = code.partition("-")
    flags = flags_of(bits)
    if any(flags.values()) != bool(second):
        return None
    return flags, second or None
