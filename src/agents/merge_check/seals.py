"""The proof of a sealed change (contract C9 of effort 0012 of tnwks-coe): off until the tier file of the
default branch has the table [sealed].

    [sealed]
    targets = "the target list, a file of the hard tier"

With it, a pull request leaves the content rule sops of the hard tier when all of this holds:

   1. each changed path is a copy of one target in the target list of the default branch;
   2. the pull request changes no other path, by its trees and by its file list;
   3. each file is a plain file at the head, and at the base when it is there: no delete, rename, change
      of mode, link or submodule;
   4. all copies of the target are changed;
   5. the default branch has the files that the head is based on, so a merge gives the bytes of the head;
   6. the bytes of each file at the head, whatever way they came, are the blob in the tree of the head, and
      their sha256 is the digest of one seal in the records of the write guard, under one request ID;
   7. no newer seal of the target, or of one of its paths, is in the records, and each file is newer than
      the one of the default branch by its own time (sops.lastmodified);
   8. a create makes files that were not there, and each other seal changes files that were;
   9. the seal has a card ID when the domain is not infra, the target has card: true, or it is a create.

The other rules of the hard tier still hold for each file. No model reads a sealed file. A reason never
holds a digest or a part of a file. When the write guard gives no whole answer the proof fails, and the
next run tries again.

prove() has no I/O of its own: the caller gives the trees and the two reads. fetch() is the one call to the
write guard. In a sandbox SEAL_RECORDS_KEY holds a placeholder, as GITHUB_TOKEN does: the provider
seal-records allows GET /seals of the write guard only.
"""

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import httpx

INFRA = "infra"
MODE = "100644"
MAX_ANSWER = 2 * 1024 * 1024
MAX_FILES = 20
TIMEOUT_SECONDS = 10.0
DEADLINE_SECONDS = 20.0
ACTIONS = ("seal", "rotate", "create")
NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
FILE = re.compile(r"[A-Za-z0-9._/-]{1,512}")
SHA256 = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
RECORD_KEYS = {"seq", "at", "request_id", "action", "target", "card_id", "files"}


class SealError(RuntimeError):
    """The write guard gave no whole answer. The next run tries again."""


class NoPass(Exception):
    """A rule of the proof does not hold. The text goes into the reason of the gate."""


@dataclass(frozen=True)
class Target:
    domain: str
    card: bool
    paths: frozenset[str]


@dataclass(frozen=True)
class Record:
    seq: int
    request_id: str
    action: str
    target: str
    card_id: str | None
    files: dict[str, str]


@dataclass(frozen=True)
class Result:
    ok: bool
    reason: str
    # The write guard gave no answer: the next run decides again.
    retry: bool = False
    # The blob of each copy on the default branch (None: not there), for the record of the gate.
    main: dict[str, str | None] | None = None


def is_path(value) -> bool:
    return (
        isinstance(value, str)
        and FILE.fullmatch(value) is not None
        and not any(p in ("", ".", "..") for p in value.split("/"))
    )


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# ---- the target list
def read_targets(data) -> dict[str, Target]:
    """The target list (contract C2), parsed, by name. ValueError when one entry is not whole, or when a
    path is in two targets: then the list does not say which seal a file needs."""
    entries = data.get("targets") if isinstance(data, dict) and set(data) == {"targets"} else None
    if not isinstance(entries, list):
        raise ValueError("no list of targets")
    out: dict[str, Target] = {}
    seen: set[str] = set()
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError("an entry is not a map")
        name, domain, card, copies = (e.get(k) for k in ("name", "domain", "card", "copies"))
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in out:
            raise ValueError("a name is not valid")
        if not isinstance(domain, str) or not NAME.fullmatch(domain) or not isinstance(card, bool):
            raise ValueError("a domain or a card is not valid")
        if not isinstance(copies, list) or not copies:
            raise ValueError("a target has no copies")
        paths = [c.get("path") if isinstance(c, dict) else None for c in copies]
        if not all(is_path(p) and ".sops." in p.rsplit("/", 1)[-1] for p in paths):
            raise ValueError("a path is not valid")
        if len(set(paths)) != len(paths) or seen & set(paths):
            raise ValueError("a path is there twice")
        seen |= set(paths)
        out[name] = Target(domain, card, frozenset(paths))
    return out


# ---- the records of the write guard
def _once(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key is there twice")
    return out


def _record(row) -> Record:
    if not isinstance(row, dict) or set(row) != RECORD_KEYS:
        raise ValueError("keys")
    files, card = row["files"], row["card_id"]
    if not is_int(row["seq"]) or row["seq"] < 1 or not is_int(row["at"]):
        raise ValueError("number")
    if not isinstance(row["request_id"], str) or not UUID.fullmatch(row["request_id"]):
        raise ValueError("request_id")
    if row["action"] not in ACTIONS or not isinstance(row["target"], str) or not NAME.fullmatch(row["target"]):
        raise ValueError("action or target")
    if card is not None and not (isinstance(card, str) and UUID.fullmatch(card)):
        raise ValueError("card_id")
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("files")
    digests: dict[str, str] = {}
    for f in files:
        if not isinstance(f, dict) or set(f) != {"path", "sha256"} or not is_path(f["path"]) or f["path"] in digests:
            raise ValueError("file")
        if not isinstance(f["sha256"], str) or not SHA256.fullmatch(f["sha256"]):
            raise ValueError("sha256")
        digests[f["path"]] = f["sha256"]
    return Record(row["seq"], row["request_id"], row["action"], row["target"], card, digests)


def read_records(raw: bytes) -> list[Record]:
    """The answer of the write guard, oldest first. SealError for anything that the contract does not name."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_once)
        if not isinstance(data, dict) or set(data) != {"version", "records"} or not is_int(data["version"]):
            raise ValueError("form")
        if data["version"] != 1 or not isinstance(data["records"], list):
            raise ValueError("version")
        records = [_record(row) for row in data["records"]]
        if any(a.seq >= b.seq for a, b in zip(records, records[1:])):
            raise ValueError("order")
        if len({r.request_id for r in records}) != len(records):
            raise ValueError("twice")
    except (ValueError, TypeError, RecursionError):
        raise SealError("its answer is not valid") from None
    return records


def fetch(url: str, key: str) -> list[Record]:
    """The records of the write guard, read now."""
    if not url or not key:
        raise SealError("it is not configured")
    end = time.monotonic() + DEADLINE_SECONDS
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json", "Accept-Encoding": "identity"}
    data = bytearray()
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            with client.stream("GET", url, headers=headers) as r:
                if r.status_code != 200:
                    raise SealError(f"it answered {r.status_code}")
                if r.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise SealError("its answer is not JSON")
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_ANSWER:
                        raise SealError("its answer is too large")
                    if time.monotonic() > end:
                        raise SealError("its answer took too long")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        raise SealError(type(e).__name__) from None
    return read_records(bytes(data))


# ---- the proof
def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324  (the id of a git blob)


def sealed_at(data: bytes | None) -> datetime:
    """The time in a sealed file, which sops writes at each seal (sops.lastmodified)."""
    import yaml

    try:
        when = yaml.safe_load((data or b"").decode("utf-8"))["sops"]["lastmodified"]
        when = when if isinstance(when, datetime) else datetime.fromisoformat(when)
        if when.tzinfo is None:
            raise ValueError("no zone")
    except (yaml.YAMLError, ValueError, TypeError, KeyError, RecursionError):
        raise NoPass("a file has no time of its seal") from None
    return when


def _changed(paths: list[str], files: list[dict], head: dict, base: dict) -> None:
    """Rules 2 and 3. head and base are the trees: path to mode and sha."""
    names = {n for f in files for n in (f.get("filename"), f.get("previous_filename")) if n}
    if names != set(paths) or not paths:
        raise NoPass("the file list and the trees of the pull request do not agree")
    if any(f.get("previous_filename") or f.get("status") == "renamed" for f in files):
        raise NoPass("a rename")
    for p in paths:
        if p not in head:
            raise NoPass(f"a delete: {p}")
        if head[p].get("mode") != MODE or (p in base and base[p].get("mode") != MODE):
            raise NoPass(f"a change of mode, a link or a submodule: {p}")


def _target(paths: list[str], targets: dict[str, Target]) -> str:
    """Rules 1, 2 and 4: the one target whose copies are the changed paths, all of them."""
    owner = {p: name for name, t in targets.items() for p in t.paths}
    other = [p for p in paths if p not in owner]
    if other:
        raise NoPass(f"a path that is no copy of a target on the default branch: {other[0]}")
    names = sorted({owner[p] for p in paths})
    if len(names) != 1:
        raise NoPass("copies of more than one target")
    if set(paths) != targets[names[0]].paths:
        raise NoPass(f"not all copies of the target {names[0]}")
    return names[0]


def prove(
    targets: dict[str, Target],
    files: list[dict],
    head: dict[str, dict],
    base: dict[str, dict],
    main: dict[str, dict],
    read: Callable[[str, str], bytes | None],
    records: Callable[[], list[Record]],
) -> Result:
    """The proof for one head. files is the file list of the pull request; head, base and main are the
    trees of the head, of the merge base and of the default branch. read(path, "head" or "main") gives the
    bytes of a file at the commit of that tree. records() asks the write guard, last of all."""
    try:
        changed = sorted(p for p in head.keys() | base.keys() if head.get(p) != base.get(p))
        _changed(changed, files, head, base)
        name = _target(changed, targets)
        if any(main.get(p) != base.get(p) for p in changed):
            raise NoPass("the default branch has another file than the one the head is based on")
        digests: dict[str, str] = {}
        for p in changed:
            data = read(p, "head")
            if data is None or blob_sha(data) != head[p].get("sha"):
                raise NoPass(f"the bytes that were read are not the file of the head: {p}")
            digests[p] = hashlib.sha256(data).hexdigest()
            if p in main and sealed_at(data) <= sealed_at(read(p, "main")):
                raise NoPass(f"the file of the default branch is as new or newer: {p}")
        found = records()
        same = [r for r in found if r.target == name and r.files == digests]
        if not same:
            raise NoPass("no seal has the digest of each file under one request ID")
        seal = same[-1]
        if any(r.seq > seal.seq and (r.target == name or r.files.keys() & digests.keys()) for r in found):
            raise NoPass(f"a newer seal of the target {name} exists")
        there = [p in base for p in changed]
        if any(there) if seal.action == "create" else not all(there):
            raise NoPass(f"the action {seal.action} does not fit the files of the default branch")
        t = targets[name]
        if (t.domain != INFRA or t.card or seal.action == "create") and seal.card_id is None:
            raise NoPass(f"the seal of the target {name} needs a card and has none")
    except NoPass as e:
        return Result(False, f"the seal record: {e}")
    except SealError as e:
        return Result(False, f"the seal record: no record from the write guard ({e})", retry=True)
    reason = f"the seal record: each copy of the target {name} is from its newest seal, request {seal.request_id}"
    return Result(True, reason, main={p: (main.get(p) or {}).get("sha") for p in changed})
