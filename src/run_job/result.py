"""The result line of a run job, which the run receiver reads from the log of the job pod.

The run job prints exactly one line that starts with PREFIX, as its last line on
standard output. Each other line of the run job goes to standard error.
"""

import json

PREFIX = "workflow-run-result: "

USAGE_PREFIX = "workflow-run-usage: "

SUCCEEDED = "succeeded"
FAILED = "failed"
TIMED_OUT = "timed_out"
RUNNING = "running"


def line(result: dict) -> str:
    return PREFIX + json.dumps(result, separators=(",", ":"), sort_keys=True)


def usage_line(result: dict) -> str | None:
    """One short line with what the run used, for the dashboard (the result line can be very long), or None
    when the agent gave no counts. Names and numbers only."""
    output = result.get("output")
    used = output.get("usage") if isinstance(output, dict) else None
    if not isinstance(used, dict):
        return None
    counts = {k: v for k, v in used.items() if isinstance(v, int) and not isinstance(v, bool)}
    kept = {k: result.get(k) for k in ("agent", "run_key", "status", "seconds")}
    return USAGE_PREFIX + json.dumps(kept | counts, separators=(",", ":"), sort_keys=True)


def find(log_text: str) -> dict | None:
    """The last result line of a log, or None."""
    for raw in reversed(log_text.splitlines()):
        at = raw.find(PREFIX)
        if at == -1:
            continue
        try:
            value = json.loads(raw[at + len(PREFIX) :])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None
    return None
