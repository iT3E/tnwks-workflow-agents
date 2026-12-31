"""One model call of a head (a second one follows only a flag): the prompt and the block of the pull request, no tool, no retry.

The call goes to the Anthropic Messages API of the model gateway, by the
LiteLLM name of the workflow agents (MODEL_ID, default agents-workflows). The
gateway picks the route of that name; this code names no provider and no
model of a provider.
"""

import asyncio
import os

from contract import ConfigError, usage

DEFAULT_MODEL_ID = "agents-workflows"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "high"
DEFAULT_TIMEOUT = 300


def effort() -> str:
    value = os.environ.get("MERGE_CHECK_EFFORT", "").strip().lower() or DEFAULT_EFFORT
    if value not in EFFORTS:
        raise ConfigError(f"merge-check: MERGE_CHECK_EFFORT must be one of {', '.join(EFFORTS)}")
    return value


def timeout() -> float:
    raw = os.environ.get("MERGE_CHECK_MODEL_TIMEOUT_SECONDS", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_TIMEOUT
    except ValueError:
        raise ConfigError("merge-check: MERGE_CHECK_MODEL_TIMEOUT_SECONDS is not a number") from None
    if not 0 < value <= 1800:
        raise ConfigError("merge-check: MERGE_CHECK_MODEL_TIMEOUT_SECONDS must be above 0 and at most 1800")
    return value


def gateway_root(url: str) -> str:
    """The root URL of the model gateway. The SDK adds /v1/messages, so a trailing /v1 goes."""
    url = url.strip().rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def make_model():
    from strands.models.anthropic import AnthropicModel

    return AnthropicModel(
        client_args={
            "auth_token": os.environ["MODEL_GATEWAY_KEY"],
            "base_url": gateway_root(os.environ["MODEL_GATEWAY_URL"]),
        },
        model_id=os.environ.get("MODEL_ID", "").strip() or DEFAULT_MODEL_ID,
        max_tokens=int(os.environ.get("MODEL_MAX_TOKENS", "8192")),
        params={"output_config": {"effort": effort()}},
    )


async def _ask(text: str, name: str) -> str:
    from strands import Agent
    from strands.agent.conversation_manager import NullConversationManager
    from strands.types.agent import Limits

    model = make_model()
    agent = Agent(
        model=model,
        conversation_manager=NullConversationManager(),
        tools=[],
        callback_handler=None,
        name=name,
        trace_attributes={"workflow.agent": name},
    )
    try:
        result = await asyncio.wait_for(agent.invoke_async(text, limits=Limits(turns=1)), timeout())
    finally:
        await model.client.close()
    usage.add(result)
    if str(result.stop_reason) != "end_turn":
        raise RuntimeError(f"the call stopped with {result.stop_reason}")
    return str(result)


def ask(text: str, name: str) -> str:
    """One call, from a worker thread: it runs in an event loop of its own."""
    return asyncio.run(_ask(text, name))
