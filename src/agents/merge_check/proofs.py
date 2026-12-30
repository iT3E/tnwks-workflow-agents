"""The proofs of the two exceptions of the hard tier (section 4.1.3). Each runs no code of the branch.

setting_keys: the agent config changes only in the single settings of SETTING_KEYS
and in the number limits of NUMBER_KEYS.
number_keys: the agent config reads as JSON at the base and the head, has the
same keys and list lengths, and each leaf that changes is on NUMBER_KEYS and
is a number at both.

state_move: one change of the state move of a Terraform root, read as TOML at the base and the
head (comments may change). A step file (top keys roots and step): one new move step (id, kind
"move", root) of a root that has not moved, which may take the place of a move step with no done;
or the handoff record of one root (its version_id and sha256, and done, the link of an Actions run,
on its move step). A domain file (top key groups): the backend of one groups.terraform.<name> goes
from local to move, from move to local, or from move to state-admin. Nothing else.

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
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .prompt import NUMBER_KEYS, SETTING_KEYS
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


# ---- setting_keys


MISSING = object()


def _is_setting(path: list[str]) -> bool:
    """Whether a path is one leaf of SETTING_KEYS."""
    wants = [key.split(".") for key in SETTING_KEYS]
    return any(len(w) == len(path) and all(x in ("*", p) for x, p in zip(w, path)) for w in wants)


def _any_key(path: list[str]) -> bool:
    """Whether the last part of a path stands for a "*" of SETTING_KEYS, such as the name of an agent."""
    wants = [key.split(".") for key in SETTING_KEYS]
    n = len(path)
    return any(len(w) > n and w[n - 1] == "*" and w[: n - 1] == path[:-1] for w in wants)


def _plain(value) -> bool:
    """A value that a setting may have: one text, number, boolean or null, with no substitution."""
    if value is MISSING:
        return True
    if isinstance(value, str):
        return "${" not in value
    return value is None or isinstance(value, bool) or _is_number(value)


def _settings(a, b, path: list[str], good: set[str], off: set[str]) -> None:
    """The changed leaves: good (a setting or a number limit) and off (each other one)."""
    if a is not MISSING and b is not MISSING and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True):
        return
    shown = ".".join(path) or "the top"
    one_side = a is MISSING or b is MISSING
    if (a or b) and all(x is MISSING or isinstance(x, dict) for x in (a, b)):
        if one_side and (_any_key(path) or not (b if a is MISSING else a)):
            # A new or a removed agent, or an empty section that comes or goes.
            off.add(shown)
            return
        a, b = ({} if x is MISSING else x for x in (a, b))
        for k in sorted(set(a) | set(b)):
            if not k or any(x in k for x in (".", "*", "[]")):
                off.add(".".join([*path, k]))
            else:
                _settings(a.get(k, MISSING), b.get(k, MISSING), [*path, k], good, off)
    elif path and isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for x, y in zip(a, b):
            _settings(x, y, [*path[:-1], path[-1] + "[]"], good, off)
    elif _is_setting(path) and _plain(a) and _plain(b):
        good.add(shown)
    elif not one_side and _is_number(a) and _is_number(b) and _on_list(shown):
        good.add(shown)
    else:
        off.add(shown)


def setting_keys(base: str | None, head: str | None) -> Proof:
    """The agent config changes only in the leaves of SETTING_KEYS and of NUMBER_KEYS."""
    if base is None or head is None:
        return Proof(FAIL, "the file is not there at the base and the head")
    good: set[str] = set()
    off: set[str] = set()
    try:
        a, b = _strict_json(base), _strict_json(head)
        if not isinstance(a, dict) or not isinstance(b, dict):
            raise ValueError("the config is not a JSON object")
        _settings(a, b, [], good, off)
    except (ValueError, RecursionError, OverflowError) as e:
        return Proof(FAIL, f"setting keys: {type(e).__name__ if isinstance(e, OverflowError) else e}")
    if off:
        return Proof(FAIL, f"setting keys: {', '.join(sorted(off)[:5])} is not on the list of settings")
    return Proof(PASS, f"setting keys: only {', '.join(sorted(good)[:5]) or 'the form of the file'} changed")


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


def any_tag_loader():
    """The safe loader of PyYAML that takes a tag it does not know (!env_var or !include of an app config)
    as the plain value under it. It makes texts, lists and maps only, never an object."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def plain(loader, node):
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_scalar(node)

    Loader.add_constructor(None, plain)
    return Loader


def flux_names(root: Path) -> dict[str, set[str]]:
    """Each Flux Kustomization (namespace/name), HelmRelease (name) and namespace that a file of the tree names.

    A wider net than the walk of Flux: a name in any file counts as still there.
    ValueError for a file that does not parse."""
    import yaml

    loader = any_tag_loader()
    found = {"kustomizations": set(), "helmreleases": set(), "namespaces": set()}
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix not in (".yaml", ".yml"):
            continue
        try:
            docs = list(yaml.load_all(f.read_text(encoding="utf-8"), Loader=loader))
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


# ---- state_move

STEP_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
VERSION_ID = re.compile(r"sv-[A-Za-z0-9]{1,64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
RUN_LINK = re.compile(r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}/actions/runs/[0-9]{1,20}")
BACKEND_MOVES = {("local", "move"), ("move", "local"), ("move", "state-admin")}


def _table(value, what: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not a table")
    return value


def _same_but(a: dict, b: dict, added: set[str], what: str) -> None:
    """b is a with exactly the keys of added more, and each other value the same."""
    if set(b) - set(a) != added or set(a) - set(b) or any(a[k] != b[k] for k in a):
        raise ValueError(f"{what} changed other than by {', '.join(sorted(added))}")


def _handed(roots_a: dict, roots_b: dict) -> list[str]:
    """The roots whose handoff record the change adds (version_id and sha256)."""
    if set(roots_a) != set(roots_b):
        raise ValueError("the list of roots changed")
    out = []
    for name in sorted(roots_a):
        ra, rb = _table(roots_a[name], f"roots.{name}"), _table(roots_b[name], f"roots.{name}")
        if ra == rb:
            continue
        if "version_id" in ra:
            raise ValueError(f"roots.{name} changed after its move")
        _same_but(ra, rb, {"version_id", "sha256"}, f"roots.{name}")
        v, s = rb["version_id"], rb["sha256"]
        if not (isinstance(v, str) and VERSION_ID.fullmatch(v)):
            raise ValueError(f"roots.{name}: version_id is not of its form")
        if not (isinstance(s, str) and SHA256.fullmatch(s)):
            raise ValueError(f"roots.{name}: sha256 is not of its form")
        out.append(name)
    return out


def _steps(a: dict, b: dict) -> str:
    if set(a) != set(b):
        raise ValueError("the top keys changed")
    for k in a:
        if k not in ("roots", "step") and a[k] != b[k]:
            raise ValueError(f"{k} changed")
    roots_b = _table(b.get("roots", {}), "roots")
    handed = _handed(_table(a.get("roots", {}), "roots"), roots_b)
    steps_a, steps_b = a.get("step", []), b.get("step", [])
    if not isinstance(steps_a, list) or not isinstance(steps_b, list):
        raise ValueError("step is not a list of tables")
    for s in steps_a + steps_b:
        _table(s, "a step")
        if not isinstance(s.get("id"), str):
            raise ValueError("a step has no id")
    ids_a, ids_b = [s["id"] for s in steps_a], [s["id"] for s in steps_b]
    if len(set(ids_a)) != len(ids_a) or len(set(ids_b)) != len(ids_b):
        raise ValueError("a repeated step id")
    new = [s for s in steps_b if s["id"] not in ids_a]
    gone = [s for s in steps_a if s["id"] not in ids_b]
    kept_a = [s for s in steps_a if s["id"] in ids_b]
    kept_b = [s for s in steps_b if s["id"] in ids_a]
    if [s["id"] for s in kept_a] != [s["id"] for s in kept_b]:
        raise ValueError("the order of the steps changed")
    done = []
    for sa, sb in zip(kept_a, kept_b):
        if sa == sb:
            continue
        if sa.get("kind") != "move" or "done" in sa or not isinstance(sa.get("root"), str):
            raise ValueError(f"the step {sa['id']} changed")
        _same_but(sa, sb, {"done"}, f"the step {sa['id']}")
        if not isinstance(sb["done"], str) or not RUN_LINK.fullmatch(sb["done"]):
            raise ValueError(f"the step {sa['id']}: done is not the link of a run")
        done.append(sa["root"])
    if len(new) > 1:
        raise ValueError("more than one new step")
    for s in new:
        if set(s) != {"id", "kind", "root"} or s["kind"] != "move" or not STEP_ID.fullmatch(s["id"]):
            raise ValueError(f"the new step {s['id']} is not a move step (id, kind = 'move', root)")
        r = roots_b.get(s["root"]) if isinstance(s["root"], str) else None
        if not isinstance(r, dict) or "version_id" in r:
            raise ValueError(f"the new step {s['id']}: its root is no root that has not moved")
    for s in gone:
        if s.get("kind") != "move" or "done" in s or not new or s.get("root") != new[0]["root"]:
            raise ValueError(f"the step {s['id']} went")
    if new and (handed or done):
        raise ValueError("a new step and a handoff record in one change")
    if sorted(handed) != sorted(done) or len(handed) > 1:
        raise ValueError("a handoff record marks one root moved and its move step done, together")
    if new:
        instead = f", in place of {', '.join(s['id'] for s in gone)}" if gone else ""
        return f"a new move step of {new[0]['root']}{instead}"
    if handed:
        return f"the handoff record of {handed[0]}"
    return "no change of the data"


def _diffs(a, b, path: list[str], out: list) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            raise ValueError(f"the keys of {'.'.join(path) or 'the top'} changed")
        for k in a:
            _diffs(a[k], b[k], [*path, k], out)
    elif type(a) is not type(b) or a != b:
        out.append((path, a, b))


def _backends(a: dict, b: dict) -> str:
    out: list = []
    _diffs(a, b, [], out)
    if len(out) > 1:
        raise ValueError(f"{len(out)} values changed, not one backend")
    for path, x, y in out:
        where = len(path) == 4 and path[:2] == ["groups", "terraform"] and path[3] == "backend"
        values = isinstance(x, str) and isinstance(y, str) and (x, y) in BACKEND_MOVES
        if not (where and values):
            raise ValueError(f"{'.'.join(path)} changed, not the backend of one Terraform group")
        return f"the backend of {path[2]}: {x} to {y}"
    return "no change of the data"


def state_move(base: str | None, head: str | None) -> Proof:
    if base is None or head is None:
        return Proof(FAIL, "state move: the file is not there at the base and the head")
    try:
        a, b = tomllib.loads(base), tomllib.loads(head)
        if "groups" in a or "groups" in b:
            what = _backends(a, b)
        elif "roots" in a or "step" in a:
            what = _steps(a, b)
        else:
            raise ValueError("neither a step file (roots, step) nor a domain file (groups)")
    except tomllib.TOMLDecodeError:
        return Proof(FAIL, "state move: not TOML")
    except (ValueError, TypeError, RecursionError) as e:
        return Proof(FAIL, f"state move: {e if isinstance(e, ValueError) else type(e).__name__}")
    return Proof(PASS, f"state move: {what}")
