"""What a run used: the counts of contract.usage and the usage line of the run job."""

import asyncio
import json
import unittest
from types import SimpleNamespace

from contract import usage
from run_job import result


def answer(cycles=1, **used):
    return SimpleNamespace(metrics=SimpleNamespace(cycle_count=cycles, accumulated_usage=used))


class UsageTest(unittest.TestCase):
    def test_the_calls_of_a_run_add_up_from_worker_threads_and_runs_do_not_mix(self):
        async def run(n):
            used = usage.start()
            for _ in range(n):
                await asyncio.to_thread(usage.add, answer(inputTokens=2, outputTokens=3, cacheWriteInputTokens=5))
            return used

        async def both():
            return await asyncio.gather(run(1), run(3))

        one, three = asyncio.run(both())
        self.assertEqual((one["model_calls"], one["total_tokens"]), (1, 10))
        self.assertEqual((three["model_calls"], three["input_tokens"], three["cache_write_tokens"]), (3, 6, 15))
        self.assertEqual(three["cache_read_tokens"], 0)

    def test_an_answer_with_no_counts_never_fails_a_run(self):
        used = usage.start()
        for odd in (None, "text", SimpleNamespace(metrics=None), answer(inputTokens=None)):
            usage.add(odd)
        self.assertEqual(used["total_tokens"], 0)

    def test_the_line_has_names_and_numbers_only(self):
        out = {
            "agent": "merge-check",
            "run_key": "k",
            "status": "succeeded",
            "seconds": 1.5,
            "sandbox": "s",
            "output": {"lines": ["text"], "usage": {"model_calls": 2, "total_tokens": 9, "note": "text"}},
        }
        line = result.usage_line(out)
        self.assertTrue(line.startswith(result.USAGE_PREFIX))
        self.assertEqual(
            json.loads(line[len(result.USAGE_PREFIX) :]),
            {
                "agent": "merge-check",
                "run_key": "k",
                "status": "succeeded",
                "seconds": 1.5,
                "model_calls": 2,
                "total_tokens": 9,
            },
        )
        # The run receiver still finds the result line after it.
        self.assertEqual(result.find(f"INFO run_job: {line}\n{result.line(out)}\n"), out)

    def test_no_line_without_counts(self):
        for out in ({}, {"output": None}, {"output": {"status": "skipped"}}, {"error": "x"}):
            self.assertIsNone(result.usage_line(out))


if __name__ == "__main__":
    unittest.main()
