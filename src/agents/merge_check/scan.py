"""The scan of the text that goes to the model: the privacy terms, then betterleaks.

The terms come from the privacy_terms key of the request body, never from the
environment, in the form that bin/privacy-check and the write guard of
tnwks-ops read: one term on each line, or one line
"#privacy-terms:v1:<base64 of gzip>" of hash-prefixed lines. betterleaks runs
on stdin with the config of the repository (.betterleaks.toml of its default
branch), with the flags of the write guard. No finding goes to a log or to a
check run: a run says only that the scan found something.
"""

import base64
import gzip
import os
import re
import subprocess
import tempfile

OPAQUE = "#privacy-terms:v1:"
BETTERLEAKS = "/usr/local/bin/betterleaks"
FLAGS = (
    "stdin",
    "--no-banner",
    "--no-color",
    "--redact",
    "--validation=false",
    "--log-level",
    "error",
    "--exit-code",
    "1",
)
SECONDS = 60


class ScanError(RuntimeError):
    """The scan could not run. The head goes to the owner."""


def read_terms(raw: str) -> list[str]:
    raw = raw.replace("\r", "").strip("\n")
    if "privacy-terms:" in raw:
        if "\n" in raw or not raw.startswith(OPAQUE):
            raise ValueError("terms")
        body = raw[len(OPAQUE) :]
        if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", body):
            raise ValueError("terms")
        payload = gzip.decompress(base64.b64decode(body)).decode()
        terms = []
        for line in payload.splitlines():
            m = re.fullmatch(r"[0-9a-f]{16} (.+)", line)
            if not m:
                raise ValueError("terms")
            terms.append(m[1])
        return terms
    terms = []
    for line in raw.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Za-z0-9+/=]{40,}", line):
            raise ValueError("terms")
        if line and not line.startswith("#"):
            terms.append(line)
    return terms


def patterns(terms: list[str]) -> list[re.Pattern]:
    out = []
    for t in terms:
        q = re.escape(t)
        if "@" in t or "." in t:
            out.append(re.compile(q, re.IGNORECASE))
        else:
            out.append(re.compile(rf"(?<![a-z]){q}(?:s)?(?![a-z])", re.IGNORECASE))
    return out


def has_term(text: str, terms: list[re.Pattern]) -> bool:
    return any(p.search(text) for p in terms)


def child_env(home: str) -> dict[str, str]:
    """The environment of a child process: no privacy terms, token or key of the run."""
    return {"PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": home}


def has_secret(text: str, config: str, binary: str = "") -> bool:
    """True when betterleaks finds a secret in the text. ScanError when it can not run."""
    if not config.strip():
        raise ScanError("no betterleaks config")
    with tempfile.TemporaryDirectory(prefix="merge-check-scan-") as tmp:
        path = os.path.join(tmp, "betterleaks.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(config)
        try:
            done = subprocess.run(
                [binary or os.environ.get("BETTERLEAKS") or BETTERLEAKS, *FLAGS, "--config", path],
                input=text.encode(),
                capture_output=True,
                timeout=SECONDS,
                check=False,
                cwd=tmp,
                env=child_env(tmp),
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ScanError("betterleaks did not run") from None
    if done.returncode == 1:
        return True
    if done.returncode != 0:
        raise ScanError(f"betterleaks exited {done.returncode}")
    return False
