"""The tier file of a repository: which changed paths need the owner (the hard tier).

The file is TOML, at `.github/merge-tiers.toml` of the default branch. The
merge check reads it from there only, never from the head, so a pull request
can not change its own tier.

    [hard]
    paths = ["dir/", "**/NAME", "a/*/b/"]   # path patterns
    optional_paths = ["prompts/"]          # path patterns that may match no file yet
    [[hard.blocks]]                          # a marked block of a file
    path = "file"
    begin = "# BEGIN marker"
    end = "# END marker"
    [hard.content]
    rules = ["sops", "link_or_submodule", "path_out_of_folder", "unparsed_yaml"]
    [[exceptions]]                           # a file that leaves the hard tier on a proof
    path = "pattern"
    proof = "classlist" | "number_keys" | "setting_keys" | "state_move"
    [sealed]                                 # optional: the proof of a sealed change (seals.py)
    targets = "file"                         # the target list, a file of hard.paths

A pattern that ends in `/` is a folder. A `*` matches one part of a path. A
pattern that starts with `**/` matches in any folder. A pattern, a block or
an exception that matches no file of the default branch is an error, so a
rename can not drop a hard path in silence. Each error sends each head of the
repository to the owner. A pattern of hard.optional_paths may match no file:
it is for a path that does not exist yet (a prompt file, a skills/ folder),
which is in the hard tier from the day it is added. A typo there is not
caught, so a path that exists goes in hard.paths.

No I/O here: the caller reads the file, the tree and the texts.
"""

import posixpath
import re
import tomllib
from dataclasses import dataclass, field

PATH = ".github/merge-tiers.toml"
# The owner-only paths of a repository whose ruleset asks for a code owner review (design 0011 v1.3, 4.5).
CODEOWNERS = ".github/CODEOWNERS"
CONTENT_RULES = ("sops", "link_or_submodule", "path_out_of_folder", "unparsed_yaml")
PROOFS = ("classlist", "number_keys", "setting_keys", "state_move")
LINK_MODES = ("120000", "160000")
# Encrypted content in the formats of SOPS: a value of YAML or JSON, a line of
# a dotenv file, a section of an INI file, and the top-level sops key of a
# YAML or a JSON document.
SOPS_TEXT = re.compile(r'ENC\[[A-Za-z0-9_]+,|^sops_[A-Za-z0-9_]+=|^\[sops\]|^sops:|^\s*"sops"\s*:', re.MULTILINE)
PATH_TOKEN = re.compile(r"""[^\s"'`,:=\[\]{}()<>|;]+""")


class TierError(ValueError):
    """The tier file is not valid. Each head of the repository goes to the owner."""


@dataclass(frozen=True)
class Block:
    path: str
    begin: str
    end: str


@dataclass(frozen=True)
class Exemption:
    path: str
    proof: str
    script: str = ""


@dataclass
class Tiers:
    paths: list[str] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    exceptions: list[Exemption] = field(default_factory=list)
    # The workflow file of the CI run whose job Build Success proof 3 counts, as the tier file has it.
    # Proof 3 checks it (agent.Run.build_origin): a missing or bad value fails the proof.
    build_workflow: object = None
    # The path of the target list of the seal proof (seals.py). Empty: the proof is off.
    seal_targets: str = ""


def pattern_regex(pattern: str) -> re.Pattern:
    anywhere = pattern.startswith("**/")
    body = pattern[3:] if anywhere else pattern
    folder = body.endswith("/")
    parts = body.rstrip("/").split("/")
    if not body.strip("/") or any(p in ("", ".", "..", "**") for p in parts):
        raise TierError(f"not a path pattern: {pattern!r}")
    core = "/".join("[^/]*".join(re.escape(x) for x in p.split("*")) for p in parts)
    start = "(?:^|.*/)" if anywhere else "^"
    end = "/.+$" if folder else "$"
    return re.compile(start + core + end)


def matches(pattern: str, path: str) -> bool:
    return bool(pattern_regex(pattern).match(path))


def _strings(value, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise TierError(f"{where} must be a list of texts")
    return value


def parse(text: str, main_paths: set[str], main_text=None) -> Tiers:
    """The tier file, checked against the files of the default branch.

    main_text(path) returns the text of a file of the default branch, for the
    check of the markers of a block."""
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, UnicodeError) as e:
        raise TierError(f"{PATH} is not TOML: {e}") from None
    known = {"hard", "exceptions", "build_success_workflow", "sealed"}
    if set(data) - known:
        raise TierError(f"{PATH}: unknown tables {sorted(set(data) - known)}")
    hard = data.get("hard")
    if not isinstance(hard, dict) or set(hard) - {"paths", "optional_paths", "blocks", "content"}:
        raise TierError(f"{PATH}: [hard] must hold paths, optional_paths, blocks and content only")
    tiers = Tiers()
    tiers.paths = _strings(hard.get("paths", []), "hard.paths")
    for p in tiers.paths:
        if not any(matches(p, m) for m in main_paths):
            raise TierError(
                f"{PATH}: the pattern {p!r} matches no file of the default branch"
                " (a path that does not exist yet goes in hard.optional_paths)"
            )
    optional = _strings(hard.get("optional_paths", []), "hard.optional_paths")
    for p in optional:
        pattern_regex(p)
        if p in tiers.paths:
            raise TierError(f"{PATH}: the pattern {p!r} is in hard.paths and in hard.optional_paths")
    tiers.paths = tiers.paths + optional
    for b in hard.get("blocks", []):
        if not isinstance(b, dict) or set(b) != {"path", "begin", "end"} or not all(
            isinstance(v, str) and v for v in b.values()
        ):
            raise TierError(f"{PATH}: each hard.blocks entry needs path, begin and end")
        block = Block(b["path"], b["begin"], b["end"])
        if block.path not in main_paths:
            raise TierError(f"{PATH}: the block file {block.path!r} is not on the default branch")
        if main_text is not None and block_text(main_text(block.path), block) is None:
            raise TierError(f"{PATH}: the markers of {block.path!r} are not on the default branch")
        tiers.blocks.append(block)
    content = hard.get("content", {})
    if not isinstance(content, dict) or set(content) - {"rules"}:
        raise TierError(f"{PATH}: [hard.content] holds rules only")
    tiers.rules = _strings(content.get("rules", []), "hard.content.rules")
    for r in tiers.rules:
        if r not in CONTENT_RULES:
            raise TierError(f"{PATH}: no content rule {r!r}")
    for e in data.get("exceptions", []):
        if not isinstance(e, dict) or not {"path", "proof"} <= set(e) or set(e) - {"path", "proof", "script"}:
            raise TierError(f"{PATH}: each exception needs path and proof")
        if e["proof"] not in PROOFS:
            raise TierError(f"{PATH}: no proof {e['proof']!r}")
        script = e.get("script", "")
        if e["proof"] == "classlist" and not script:
            raise TierError(f"{PATH}: the classlist exception needs script, the path of the generator")
        if not any(matches(e["path"], m) for m in main_paths):
            raise TierError(f"{PATH}: the exception {e['path']!r} matches no file of the default branch")
        if script and script not in main_paths:
            raise TierError(f"{PATH}: the script {script!r} is not on the default branch")
        tiers.exceptions.append(Exemption(e["path"], e["proof"], script))
    if "sealed" in data:
        sealed = data["sealed"]
        path = sealed.get("targets") if isinstance(sealed, dict) and set(sealed) == {"targets"} else None
        if not isinstance(path, str) or path not in main_paths:
            raise TierError(f"{PATH}: [sealed] holds targets only, a file of the default branch")
        if not any(matches(p, path) for p in tiers.paths) or any(matches(e.path, path) for e in tiers.exceptions):
            # The owner merges each change of the target list.
            raise TierError(f"{PATH}: the target list {path!r} must be in hard.paths, with no exception")
        tiers.seal_targets = path
    tiers.build_workflow = data.get("build_success_workflow")
    return tiers


def is_sealed(f: dict) -> bool:
    """Whether the content rule sops holds for a changed file."""
    return content_reason(["sops"], f) is not None


def names(f: dict) -> list[str]:
    return [n for n in (f.get("filename"), f.get("previous_filename")) if n]


def hard_paths(tiers: Tiers, f: dict) -> list[str]:
    """The patterns of the hard tier that a changed file matches, at its new or its old path."""
    return [p for p in tiers.paths if any(matches(p, n) for n in names(f))]


def exception_for(tiers: Tiers, f: dict):
    """The exception that covers a changed file, or None. A rename is never covered."""
    if f.get("previous_filename") or f.get("status") not in ("modified", "changed"):
        return None
    for e in tiers.exceptions:
        if matches(e.path, f["filename"]):
            return e
    return None


def block_text(text: str | None, block: Block) -> str | None:
    """The lines from the begin marker to the end marker, or None when they are not there once each."""
    if text is None:
        return None
    lines = text.splitlines()
    begins = [i for i, line in enumerate(lines) if line.strip() == block.begin]
    ends = [i for i, line in enumerate(lines) if line.strip() == block.end]
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        return None
    return "\n".join(lines[begins[0] : ends[0] + 1])


def block_changed(block: Block, base: str | None, head: str | None) -> bool:
    """True when the change touches the block or a marker line (or the markers can not be found)."""
    a, b = block_text(base, block), block_text(head, block)
    return a is None or b is None or a != b


def folder_of(path: str) -> str:
    """The folder that a path in a file may not leave: the folder of the app
    for kubernetes/apps/<namespace>/<app>/..., else the folder of the file."""
    parts = path.split("/")
    if parts[:2] == ["kubernetes", "apps"] and len(parts) >= 5:
        return "/".join(parts[:4]) + "/"
    return posixpath.dirname(path) + "/"


def path_out(path: str, patch: str) -> str | None:
    """The first path with a ".." part, in a line that the diff adds, that leaves the folder of the file."""
    folder = folder_of(path)
    for line in patch.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for token in PATH_TOKEN.findall(line[1:]):
            if ".." not in token.split("/"):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), token))
            if not (target + "/").startswith(folder):
                return token
    return None


def content_reason(rules: list[str], f: dict, parse_yaml=None) -> str | None:
    """Why a changed file is in the hard tier by its content, or None.

    f holds "filename", "previous_filename", "status", "patch", and from the
    caller "mode" and "base_mode" (at the head and the base), "head" and "base" (the texts, None when the
    file is not there). parse_yaml(text) raises ValueError for a YAML text
    that does not parse or that repeats a key."""
    removed = f.get("status") == "removed"
    shown = names(f)[0]
    if "sops" in rules:
        if any(".sops." in n.rsplit("/", 1)[-1] for n in names(f)):
            return f"an encrypted file: {shown}"
        if any(SOPS_TEXT.search(f.get(which) or "") for which in ("head", "base")):
            return f"encrypted content: {shown}"
    if "link_or_submodule" in rules and (f.get("mode") in LINK_MODES or f.get("base_mode") in LINK_MODES):
        return f"a link or a submodule: {shown}"
    if "path_out_of_folder" in rules and not removed:
        out = path_out(f["filename"], f.get("patch") or "")
        if out:
            return f"a path out of the folder of {shown}"
    if "unparsed_yaml" in rules and parse_yaml is not None:
        for which, n in (("head", f.get("filename")), ("base", f.get("previous_filename") or f.get("filename"))):
            text = f.get(which)
            if text and n and n.endswith((".yaml", ".yml")):
                try:
                    parse_yaml(text)
                except ValueError:
                    return f"{shown} does not parse as YAML at its {which}, or repeats a key"
    return None


def owner_pattern(path: str) -> str:
    """A pattern of the tier file as CODEOWNERS writes it: from the root, unless it starts with **/."""
    return path if path.startswith("**/") else "/" + path


def owners_problem(found: Tiers, text: str | None) -> str | None:
    """Design 0011 v1.3 (4.5, item 1): CODEOWNERS and the tier file must name the same owner-only paths.

    The reviewer App never approves a head that matches the hard tier, and the ruleset asks for a code
    owner review only on the paths of CODEOWNERS. When the two lists differ, one of them is wrong, so the
    caller sends each head to the owner (fail closed). Checked in both directions: each path of
    hard.paths and hard.optional_paths has a rule with an owner, and each rule has a path of the tier
    file. A rule for the file of a marked block is allowed too. Returns the reason, or None.
    """
    if text is None:
        return f"no {CODEOWNERS} on the default branch, so the ruleset asks for no review of the owner"
    rules, ownerless = set(), []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pattern, *rest = line.split()
        owners = []
        for o in rest:
            if o.startswith("#"):  # the rest of the line is a comment
                break
            owners.append(o)
        if not owners:
            ownerless.append(pattern)
        rules.add(pattern)
    want = {owner_pattern(p) for p in found.paths}
    allowed = want | {owner_pattern(b.path) for b in found.blocks}
    parts = []
    missing = sorted(want - rules)
    if missing:
        parts.append("hard paths with no rule in CODEOWNERS: " + ", ".join(missing))
    extra = sorted(rules - allowed)
    if extra:
        parts.append("rules of CODEOWNERS that are not in the tier file: " + ", ".join(extra))
    if ownerless:
        parts.append("rules of CODEOWNERS with no owner: " + ", ".join(sorted(set(ownerless))))
    if not parts:
        return None
    return (f"{CODEOWNERS} and {PATH} on the default branch do not name the same owner-only paths ("
            + "; ".join(parts) + ")")[:2000]
