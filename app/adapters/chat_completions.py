"""Native Chat Completions adapter for the phase-two logical model.

No SDK retries: Gateway owns retries; the Harness requests one attempt per budget reservation.
"""
from collections.abc import AsyncIterator
import httpx
from app.adapters.base import raise_for_provider
from app.errors import GatewayError
from app.models import ModelRequest, ModelResult, ProviderEvent, Usage


class ChatCompletionsAdapter:
    def __init__(self, base_url: str, api_key: str, *, client=None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client = client or httpx.AsyncClient(timeout=60)

    async def complete(self, request: ModelRequest) -> ModelResult:
        body = {
            "model": request.provider_model,
            "messages": [m.model_dump(exclude_none=True) for m in request.messages],
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "stream": False,
        }
        if request.tools:
            body["tools"] = request.tools
        if request.tool_choice:
            body["tool_choice"] = request.tool_choice
        if request.response_format:
            body["response_format"] = request.response_format
        try:
            response = await self.client.post(
                f"{self.base_url}/chat/completions", json=body,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except httpx.TransportError as exc:
            raise GatewayError("upstream_unavailable", "Provider transport failed", status_code=503, retryable=True) from exc
        raise_for_provider(response)
        data = response.json()
        choice = data["choices"][0]
        message = choice["message"]
        usage = data.get("usage") or {}
        return ModelResult(
            text=message.get("content") or "", tool_calls=message.get("tool_calls") or [],
            provider_model=data.get("model", request.provider_model), provider_request_id=data.get("id"),
            finish_reason=choice.get("finish_reason") or "stop",
            usage=Usage(input_tokens=usage.get("prompt_tokens", 0), output_tokens=usage.get("completion_tokens", 0)),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        raise GatewayError("unsupported_capability", "agent-default uses complete requests", status_code=400)
        yield  # pragma: no cover


class ToolDemoAdapter:
    """Deterministic native tool calls; never presented as a real DeepSeek response."""
    async def complete(self, request: ModelRequest) -> ModelResult:
        import json
        if any(m.role == "tool" for m in request.messages):
            return ModelResult(text="Demo complete: tool results received.", provider_model="offline-tool-demo", usage=Usage(input_tokens=80, output_tokens=12))
        names = {t["function"]["name"] for t in request.tools or []}
        calls = []
        for name, args in [("filesystem__read", {"path": "README.md"}), ("order__get_status", {"order_id": "ORD-A-0001"}), ("mcp__demo__query_order", {"order_id": "ORD-A-0001"})]:
            if name in names:
                calls.append({"id": f"call_{len(calls)}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}})
        return ModelResult(text="", provider_model="offline-tool-demo", tool_calls=calls, finish_reason="tool_calls" if calls else "stop", usage=Usage(input_tokens=80, output_tokens=60))
