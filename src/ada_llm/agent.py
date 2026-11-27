"""A bounded agent loop over the MCP tools.

An agent is a model in a loop: it reads the question, picks a tool, reads the result,
and repeats until it can answer. Left alone, a loop can run forever or burn money, so
this one is fenced in on purpose:

- a step limit: at most N rounds of tool calls,
- a token budget: the loop stops when the total spend passes it,
- a tool allowlist: the model can only call the tools named here,
- recoverable errors: a failed call goes back to the model as a message it can act on.

CLI: python -m ada_llm.agent --tenant series-demo "question"
"""

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2 as httpx
import psycopg
from mcp import Client

from ada_llm import mcp_server
from ada_llm.auth import TenantContext
from ada_llm.chat.budget import Usage
from ada_llm.chat.guardrails import check_input
from ada_llm.chat.llm import LLMError
from ada_llm.chat.prompts import REFUSAL, load_prompt
from ada_llm.chat.service import BLOCKED_MESSAGE
from ada_llm.config import get_settings
from ada_llm.ingest.store import find_tenant

TOOL_RESULT_CHARS = 3000
DEFAULT_TOOLS = frozenset({"search_catalogue", "get_title", "recommend"})


@dataclass(frozen=True)
class AgentLimits:
    max_steps: int = 5
    token_budget: int = 12_000
    max_output_tokens: int = 400
    max_sentences: int = 4
    allowed_tools: frozenset[str] = DEFAULT_TOOLS


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, exactly as the model wrote it


@dataclass
class ModelTurn:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage


@dataclass
class ToolRecord:
    step: int
    name: str
    arguments: str
    ok: bool
    result: str


@dataclass
class AgentResult:
    answer: str
    stopped: str  # answered, step_limit, token_budget, blocked_input
    steps: int
    tool_calls: list[ToolRecord] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class ToolModel(Protocol):
    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        *,
        model: str,
        max_tokens: int,
    ) -> ModelTurn: ...


class GatewayToolModel:
    """Chat completions with tool calling through the gateway. Not streamed."""

    def __init__(self, base_url: str, api_key: str, *, timeout_s: float = 180.0) -> None:
        self._url = base_url.rstrip("/") + "/v1/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = httpx.Timeout(timeout_s, connect=5.0)

    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        *,
        model: str,
        max_tokens: int,
    ) -> ModelTurn:
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": 0.1,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(self._url, json=payload, headers=self._headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"gateway not reachable: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise LLMError(f"gateway returned {response.status_code}: {response.text[:300]}")
        body = response.json()
        message = body["choices"][0]["message"]
        usage = body.get("usage") or {}
        calls = [
            ToolCall(
                call.get("id") or f"call_{index}",
                call["function"]["name"],
                call["function"].get("arguments") or "{}",
            )
            for index, call in enumerate(message.get("tool_calls") or [])
        ]
        return ModelTurn(
            message.get("content") or "",
            calls,
            Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), False),
        )


def openai_tools(mcp_tools: Sequence[Any], allowed: frozenset[str]) -> list[dict[str, Any]]:
    """MCP tool definitions in the function-calling format models are trained on."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.input_schema,
            },
        }
        for tool in mcp_tools
        if tool.name in allowed
    ]


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def tidy_answer(text: str, max_sentences: int) -> str:
    """Enforce the answer shape in code, not only in the prompt.

    Small models often keep writing after the answer: a refusal after a good
    answer, or their own reasoning. The first statement wins, and the sentence
    limit the prompt asks for is applied here.
    """
    text = text.strip()
    cut = text.find(REFUSAL)
    if not text or cut == 0:
        return REFUSAL
    if cut > 0:
        text = text[:cut].strip()
    return " ".join(_SENTENCE_END.split(text)[:max_sentences])


async def _execute(client: Client, call: ToolCall, allowed: frozenset[str]) -> tuple[bool, str]:
    """Run one tool call. Every failure becomes text the model can act on."""
    if call.name not in allowed:
        return False, (
            f"Error: tool {call.name!r} is not available. "
            f"Available tools: {', '.join(sorted(allowed))}."
        )
    try:
        arguments = json.loads(call.arguments)
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as exc:
        return False, f"Error: the arguments were not a valid JSON object ({exc}). Send JSON."
    result = await client.call_tool(call.name, arguments)
    text = " ".join(part.text for part in result.content if hasattr(part, "text"))
    if result.is_error:
        text = text if text.startswith("Error") else f"Error: {text}"
        return False, text[:TOOL_RESULT_CHARS]
    if result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    return True, text[:TOOL_RESULT_CHARS]


async def run_agent(
    question: str,
    *,
    model: ToolModel,
    model_name: str,
    client: Client,
    limits: AgentLimits = AgentLimits(),
    prompt_version: str = "v1",
) -> AgentResult:
    verdict = check_input(question)
    if not verdict.allowed:
        return AgentResult(BLOCKED_MESSAGE, "blocked_input", 0)

    tools = openai_tools((await client.list_tools()).tools, limits.allowed_tools)
    system = load_prompt("agent", prompt_version).template.format(
        refusal=REFUSAL, max_sentences=limits.max_sentences
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": verdict.question},
    ]
    result = AgentResult("", "step_limit", 0)

    def spent() -> int:
        return result.input_tokens + result.output_tokens

    for step in range(1, limits.max_steps + 1):
        result.steps = step
        # On the last allowed step the tools are withheld, which forces an answer.
        offered = tools if step < limits.max_steps else []
        if not offered:
            messages.append(
                {"role": "user", "content": "Step limit reached. Answer now with what you have."}
            )
        turn = await model.complete(
            messages, offered, model=model_name, max_tokens=limits.max_output_tokens
        )
        result.input_tokens += turn.usage.input_tokens
        result.output_tokens += turn.usage.output_tokens
        if not turn.tool_calls or not offered:
            result.answer = tidy_answer(turn.text, limits.max_sentences)
            result.stopped = "answered" if offered else "step_limit"
            return result
        if spent() >= limits.token_budget:
            result.answer = tidy_answer(turn.text, limits.max_sentences)
            result.stopped = "token_budget"
            return result

        messages.append(
            {
                "role": "assistant",
                "content": turn.text or None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in turn.tool_calls
                ],
            }
        )
        for call in turn.tool_calls:
            ok, text = await _execute(client, call, limits.allowed_tools)
            result.tool_calls.append(ToolRecord(step, call.name, call.arguments, ok, text))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
    return result


async def _main(args: argparse.Namespace) -> int:
    settings = get_settings()
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await find_tenant(conn, args.tenant)
    if tenant_id is None:
        print(f"No such tenant: {args.tenant}", file=sys.stderr)
        return 2
    # In-process: the tenant is fixed here, the model has no way to choose it.
    mcp_server.tenant_override.set(TenantContext(tenant_id, args.tenant))
    model = GatewayToolModel(
        settings.gateway_url, settings.gateway_api_key, timeout_s=settings.chat_timeout_s
    )
    limits = AgentLimits(max_steps=args.max_steps, token_budget=args.token_budget)
    async with Client(mcp_server.build_server()) as client:
        try:
            result = await run_agent(
                args.question,
                model=model,
                model_name=args.model or settings.chat_model,
                client=client,
                limits=limits,
            )
        except LLMError as exc:
            print(f"Model call failed: {exc}", file=sys.stderr)
            return 1
    for record in result.tool_calls:
        state = "ok" if record.ok else "ERROR"
        print(f"  step {record.step}: {record.name}({record.arguments}) -> {state}")
    print(f"\n{result.answer}\n")
    print(
        f"[{result.stopped}, {result.steps} steps, "
        f"{result.input_tokens} input and {result.output_tokens} output tokens]"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ada_llm.agent", description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--model", help="gateway model name, default: ADA_CHAT_MODEL")
    parser.add_argument("--max-steps", type=int, default=AgentLimits.max_steps)
    parser.add_argument("--token-budget", type=int, default=AgentLimits.token_budget)
    parser.add_argument("question")
    return asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
