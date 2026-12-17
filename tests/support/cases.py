"""One contract case for each workflow agent: its fakes, its environment, a good input and a check.

test_contract.py fails when an agent of the image has no case here, so a new
agent cannot ship without a test of its two paths.
"""

import contextlib

from . import fake_github, fake_merge_github, mock_model

ANSWER_MARKER = "MARKER-MODEL-ANSWER-8812"
REVIEW_TEXT = (
    "Verdict: needs-changes\n\n**What changes.** The chart goes from 1.4.0 to 2.0.0.\n\n"
    f"**Breaking changes.** The value `server.port` moved to `service.port`. {ANSWER_MARKER}\n\n"
    "**Changes this pull request needs.** Move `server.port` in the values.\n\n"
    "**Steps with no revert.** None.\n\n**Checks.** Build Success passed."
)


class RenovateReviewerCase:
    name = "renovate-reviewer"

    @contextlib.contextmanager
    def running(self):
        with (
            fake_github.FakeGitHub() as gh,
            mock_model.server(mock_model.reviewer_script(REVIEW_TEXT, fake_github.DIFF_PATH)) as model,
        ):
            self.github, self.model = gh, model
            yield self

    def env(self) -> dict[str, str]:
        return {
            "AGENT_NAME": self.name,
            "MODEL_GATEWAY_URL": self.model.url,
            "MODEL_GATEWAY_KEY": mock_model.KEY,
            "MODEL_ID": "mock-model",
            "GITHUB_TOKEN": fake_github.TOKEN,
            "GITHUB_API_URL": self.github.url,
            "REVIEWER_REPOSITORIES": fake_github.REPO,
        }

    def good_input(self) -> dict:
        return {"repo": fake_github.REPO, "pr": fake_github.NUMBER, "head_sha": fake_github.HEAD}

    def extras(self) -> dict:
        """The keys of the request body besides input."""
        return {}

    def body(self) -> dict:
        """A good body of POST /invocations."""
        return {"input": self.good_input()} | self.extras()

    def markers(self) -> list[str]:
        """Text of the run that must never get to a span."""
        return [fake_github.BODY_MARKER, ANSWER_MARKER, "UNTRUSTED-COMMENT"]

    def check_output(self, test, output: dict) -> None:
        test.assertEqual(output["status"], "reviewed")
        test.assertEqual(output["verdict"], "needs-changes")
        test.assertTrue(output["comment_url"])


MERGE_ANSWER_MARKER = "MARKER-MERGE-ANSWER-7733"
MERGE_ANSWER = (
    '{"pr":"example-org/example-gitops#7","grants_access":false,"egress_or_exposure":false,'
    '"deletes_data":false,"flux_source":false,"guardrail":false,"merge":"yes",'
    f'"reason":"A chart bump of an app with no other effect. {MERGE_ANSWER_MARKER}"}}'
)
PRIVACY_TERM = "example-private-term"


class MergeCheckCase:
    name = "merge-check"

    def extras(self) -> dict:
        """The keys of the request body besides input: the privacy terms, as the run job sends them."""
        return {"privacy_terms": PRIVACY_TERM}

    def body(self) -> dict:
        """A good body of POST /invocations."""
        return {"input": self.good_input()} | self.extras()

    def __init__(self, answer: str = MERGE_ANSWER):
        self.answer = answer

    @contextlib.contextmanager
    def running(self):
        with (
            fake_merge_github.FakeMergeGitHub() as gh,
            mock_model.server([("text", self.answer)]) as model,
        ):
            self.github, self.model = gh, model
            yield self

    def env(self) -> dict[str, str]:
        return {
            "AGENT_NAME": self.name,
            "MODEL_GATEWAY_URL": self.model.url,
            "MODEL_GATEWAY_KEY": mock_model.KEY,
            "MODEL_ID": "agents-workflows",
            "GITHUB_TOKEN": fake_merge_github.TOKEN,
            "GITHUB_API_URL": self.github.url,
            "MERGE_CHECK_REPOSITORIES": fake_merge_github.REPO,
            "MERGE_CHECK_AGENT_APPS": fake_merge_github.AGENT_APP,
            "MERGE_CHECK_OWNER_ID": str(fake_merge_github.OWNER_ID),
            "MERGE_CHECK_APP_ID": str(fake_merge_github.APP_ID),
        }

    def good_input(self) -> dict:
        return {"repos": [fake_merge_github.REPO]}

    def markers(self) -> list[str]:
        """Text of the run that must never get to a span."""
        return [fake_merge_github.BODY_MARKER, fake_merge_github.COMMENT_MARKER, MERGE_ANSWER_MARKER]

    def check_output(self, test, output: dict) -> None:
        test.assertEqual(output["status"], "done")
        test.assertEqual(len(output["lines"]), 1, output)
        test.assertEqual(output["heads"][0]["gate"], "success", output)


CASES = {c.name: c for c in [MergeCheckCase(), RenovateReviewerCase()]}
