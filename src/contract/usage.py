"""What the model calls of one run used: counts only, no text of a prompt or an answer.

An agent calls start() at the start of a run and add() after each answer. The
count is in a context variable, so a call from a worker thread (asyncio.to_thread)
adds to the run that made it, and two runs at once do not mix.
"""

import threading
from contextvars import ContextVar

# The name of a count here, and its name in the usage of Strands.
FIELDS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_tokens": "cacheReadInputTokens",
    "cache_write_tokens": "cacheWriteInputTokens",
}

_run: ContextVar[dict | None] = ContextVar("usage_of_the_run", default=None)
_lock = threading.Lock()


def start() -> dict:
    """A new count for this run. The dict fills while the run goes on."""
    counts = {"model_calls": 0, "total_tokens": 0} | dict.fromkeys(FIELDS, 0)
    _run.set(counts)
    return counts


def add(result) -> None:
    """Add the calls of one agent result. A result with no metrics adds nothing: a count never fails a run."""
    counts = _run.get()
    metrics = getattr(result, "metrics", None)
    used = getattr(metrics, "accumulated_usage", None)
    if counts is None or not isinstance(used, dict):
        return
    numbers = {ours: int(used.get(theirs) or 0) for ours, theirs in FIELDS.items()}
    calls = getattr(metrics, "cycle_count", None)
    with _lock:
        counts["model_calls"] += calls if isinstance(calls, int) and calls > 0 else 1
        for name, number in numbers.items():
            counts[name] += number
        counts["total_tokens"] += sum(numbers.values())
