"""The proofs of the two exceptions of the hard tier (section 4.1.3). Each runs no code of the branch.

number_keys: the agent config reads as JSON at the base and the head, has the
same keys and list lengths, and each leaf that changes is on NUMBER_KEYS and
is a number at both.

classlist: the made class lists of the Flux admission policy.
  1. The text outside the blocks of classlist.py is the same at the base and the head.
  2. "classlist.py check" of the default branch passes on the tree of the head.
  3. The newest Build Success run of the GitHub Actions App is green on the head, no other
     App posted a run of that name, and its check suite is of GitHub Actions, for the head SHA
     and the head branch, and it is a job of a successful run of the workflow file of the tier
     file for the head (origin, from the caller).
  4. Each name that leaves a made list is gone from the Flux tree of the head, and the head
     names no Flux Kustomization that the base does not.
The tree of a commit is the folder kubernetes/ of its tarball (tree_of); the
script of the default branch runs over it as data, in a child process.
"""

import io
import json
import math
import shutil
import subprocess
import sys
import tarfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .prompt import NUMBER_KEYS
from .scan import child_env

PASS, FAIL, WAIT = "pass", "fail", "wait"
BUILD_CHECK = "Build Success"
ACTIONS_APP = {"slug": "github-actions", "id": 15368}
CLASSLIST_BEGIN = "# BEGIN classlist.py"
CLASSLIST_END = "# END classlist.py"
TREE_ROOT = "kubernetes/"
MAX_TREE_BYTES = 200 * 1024 * 1024
SCRIPT_SECONDS = 120


@dataclass
class Proof:
    status: str
    reason: str


# ---- number_keys


def _strict_json(text: str):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("a repeated key")
            out[k] = v
        return out

    def constant(name):
        raise ValueError(f"{name} is not a number limit")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def _is_number(value) -> bool:
    """A finite JSON number: no NaN or Infinity, no 1e999 (which reads as infinity), and no integer
    too large for a float (math.isfinite raises OverflowError for it)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _changed(a, b, path: list[str], out: list[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            raise ValueError(f"the keys of {'.'.join(path) or 'the top'} changed")
        for k in a:
            if not k or any(x in k for x in (".", "*", "[]")):
                raise ValueError("a key that the list of number keys can not name")
            _changed(a[k], b[k], [*path, k], out)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            raise ValueError(f"the length of {'.'.join(path)} changed")
        if not path:
            raise ValueError("a list at the top")
        for x, y in zip(a, b):
            _changed(x, y, [*path[:-1], path[-1] + "[]"], out)
    elif isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        raise ValueError(f"the form of {'.'.join(path)} changed")
    elif type(a) is not type(b) or a != b:
        if not (_is_number(a) and _is_number(b)):
            raise ValueError(f"{'.'.join(path)} changed and is not a number at the base and the head")
        out.append(".".join(path))


def _on_list(path: str) -> bool:
    parts = path.split(".")
    for key in NUMBER_KEYS:
        want = key.split(".")
        if len(want) == len(parts) and all(w in ("*", p) for w, p in zip(want, parts)):
            return True
    return False


def number_keys(base: str | None, head: str | None) -> Proof:
    if base is None or head is None:
        return Proof(FAIL, "the file is not there at the base and the head")
    try:
        a, b = _strict_json(base), _strict_json(head)
        changed: list[str] = []
        _changed(a, b, [], changed)
    except (ValueError, RecursionError, OverflowError) as e:
        return Proof(FAIL, f"number keys: {type(e).__name__ if isinstance(e, OverflowError) else e}")
    off = sorted({p for p in changed if not _on_list(p)})
    if off:
        return Proof(FAIL, f"number keys: {', '.join(off[:5])} is not on the list of number keys")
    return Proof(PASS, f"number keys: only {len(changed)} number limit(s) changed")


# ---- classlist


def outside_blocks(text: str) -> str | None:
    """The text with the lines inside each block of classlist.py taken out, or None when no block is
    there. The marker lines stay, so a change on a marker line is a change outside the block."""
    out, inside, blocks = [], False, 0
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(CLASSLIST_BEGIN):
            if inside:
                return None
            inside, blocks = True, blocks + 1
            out.append(line)
        elif s == CLASSLIST_END:
            if not inside:
                return None
            inside = False
            out.append(line)
        elif not inside:
            out.append(line)
    if inside or not blocks:
        return None
    return "\n".join(out)


def from_actions(run: dict) -> bool:
    app = run.get("app") or {}
    return app.get("slug") == ACTIONS_APP["slug"] and app.get("id") == ACTIONS_APP["id"]


def build_state(check_runs: list[dict]) -> tuple[str, str]:
    """The state of proof 3 and why. Only the newest Build Success run of the GitHub Actions App
    counts: PASS when it is green, WAIT while it runs or when there is none yet, FAIL when it ended
    in another way or when another App posted a run of that name."""
    runs = [r for r in check_runs if r.get("name") == BUILD_CHECK]
    if any(not from_actions(r) for r in runs):
        return FAIL, f"classlist: a {BUILD_CHECK} run of another App than GitHub Actions is on the head"
    if not runs:
        return WAIT, f"classlist: waits for {BUILD_CHECK} on the head"
    last = max(runs, key=lambda r: r.get("id") or 0)
    if last.get("status") != "completed":
        return WAIT, f"classlist: waits for {BUILD_CHECK} on the head"
    if last.get("conclusion") != "success":
        return FAIL, f"classlist: {BUILD_CHECK} is not green on the head"
    return PASS, ""


def newest_build(check_runs: list[dict]) -> dict:
    return max((r for r in check_runs if r.get("name") == BUILD_CHECK), key=lambda r: r.get("id") or 0)


def tree_of(tarball: bytes, into: Path) -> None:
    """The regular files under kubernetes/ of a GitHub tarball, with no SOPS file, link or path out of it."""
    total = 0
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
        for m in tar:
            parts = PurePosixPath(m.name).parts[1:]
            rel = "/".join(parts)
            if not m.isfile() or not rel.startswith(TREE_ROOT) or ".sops." in parts[-1]:
                continue
            if any(p in ("..", "") for p in parts) or PurePosixPath(m.name).is_absolute():
                raise ValueError("a path out of the tree")
            total += m.size
            if total > MAX_TREE_BYTES:
                raise ValueError("the tree is too large")
            target = into.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def run_script(root: Path, script: str, script_text: str, command: str) -> subprocess.CompletedProcess:
    """The generator of the default branch, put in the tree at its path, run with one command."""
    path = root / script
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script_text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(path), command],
        capture_output=True,
        text=True,
        timeout=SCRIPT_SECONDS,
        check=False,
        cwd=root,
        stdin=subprocess.DEVNULL,
        env=child_env(str(root)),
    )


def made_names(lists: dict) -> dict[str, set[str]]:
    return {
        "kustomizations": set(lists.get("classKustomizations") or {}) | set(lists.get("parentObjects") or {}),
        "helmreleases": set(lists.get("classHelmReleases") or []),
        "namespaces": set(lists.get("classNamespaces") or []),
    }


def flux_names(root: Path) -> dict[str, set[str]]:
    """Each Flux Kustomization (namespace/name), HelmRelease (name) and namespace that a file of the tree names.

    A wider net than the walk of Flux: a name in any file counts as still there.
    ValueError for a file that does not parse."""
    import yaml

    found = {"kustomizations": set(), "helmreleases": set(), "namespaces": set()}
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix not in (".yaml", ".yml"):
            continue
        try:
            docs = list(yaml.safe_load_all(f.read_text(encoding="utf-8")))
        except (yaml.YAMLError, UnicodeDecodeError) as e:
            raise ValueError(f"{f.relative_to(root)} does not parse") from e
        for d in docs:
            if not isinstance(d, dict):
                continue
            api, kind = str(d.get("apiVersion", "")), d.get("kind")
            meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
            spec = d.get("spec") if isinstance(d.get("spec"), dict) else {}
            name, ns = meta.get("name"), meta.get("namespace")
            if kind == "Kustomization" and api.startswith("kustomize.toolkit.fluxcd.io/") and name:
                found["kustomizations"].add(f"{ns or 'flux-system'}/{name}")
            if kind == "HelmRelease" and name:
                found["helmreleases"].add(str(name))
            if kind == "Namespace" and name:
                found["namespaces"].add(str(name))
            for value in (ns, spec.get("targetNamespace"), spec.get("storageNamespace")):
                if isinstance(value, str) and value:
                    found["namespaces"].add(value)
    return found


def still_there(left: dict[str, set[str]], tree: dict[str, set[str]]) -> list[str]:
    out = [k for k in sorted(left["kustomizations"]) if k in tree["kustomizations"]]
    out += [k for k in sorted(left["helmreleases"]) if k.split("/", 1)[-1] in tree["helmreleases"]]
    out += [k for k in sorted(left["namespaces"]) if k in tree["namespaces"]]
    return out


def classlist(
    base: str | None,
    head: str | None,
    check_runs: list[dict],
    trees=None,
    origin=None,
) -> Proof:
    """The four proofs. trees() returns (head root, base root, script, script text) and is called
    only when proofs 1 and 3 pass, since it reads two tarballs. origin(run) says why the Build
    Success run that counts may not be the CI run of the head, or None; any doubt fails proof 3."""
    if base is None or head is None:
        return Proof(FAIL, "classlist: the file is not there at the base and the head")
    a, b = outside_blocks(base), outside_blocks(head)
    if a is None or b is None:
        return Proof(FAIL, "classlist: the markers of the made block are not there")
    if a != b:
        return Proof(FAIL, "classlist: the text outside the made block changed")
    build, why = build_state(check_runs)
    if build != PASS:
        return Proof(build, why)
    if origin is not None:
        problem = origin(newest_build(check_runs))
        if problem:
            return Proof(FAIL, f"classlist: the {BUILD_CHECK} run {problem}")
    try:
        head_root, base_root, script, script_text = trees()
        done = run_script(head_root, script, script_text, "check")
        if done.returncode != 0:
            return Proof(FAIL, "classlist: classlist.py check of the default branch fails on the head")
        lists = {}
        for which, root in (("head", head_root), ("base", base_root)):
            out = run_script(root, script, script_text, "json")
            if out.returncode != 0:
                return Proof(FAIL, f"classlist: classlist.py json fails on the {which}")
            lists[which] = made_names(json.loads(out.stdout))
        left = {k: lists["base"][k] - lists["head"][k] for k in lists["base"]}
        head_names = flux_names(head_root)
        there = still_there(left, head_names)
        new = sorted(head_names["kustomizations"] - flux_names(base_root)["kustomizations"])
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        tarfile.TarError,
        EOFError,
        zlib.error,
        RecursionError,
        TypeError,
        KeyError,
        AttributeError,
    ) as e:
        return Proof(FAIL, f"classlist: the proof could not run ({type(e).__name__})")
    if there:
        return Proof(FAIL, f"classlist: {', '.join(there[:5])} leaves a made list but is still in the Flux tree")
    if new:
        # A class app can move to a model-tier folder under a new name; a new Kustomization stays with the owner.
        return Proof(FAIL, f"classlist: the head adds the Flux Kustomization {', '.join(new[:5])}")
    return Proof(PASS, "classlist: the made lists are the lists of the head, and each name that leaves is gone")
