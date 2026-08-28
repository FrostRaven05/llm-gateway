import asyncio
import json

import httpx

from app.adapters.anthropic_messages import AnthropicMessagesAdapter
from app.adapters.openai_responses import OpenAIResponsesAdapter
from app.models import Message, ModelRequest


def request() -> ModelRequest:
    return ModelRequest(
        messages=[
            Message(role="system", content="Be exact."),
            Message(role="user", content="Hello"),
        ],
        provider_model="vendor-model",
        temperature=0.2,
        max_tokens=100,
    )


def test_openai_responses_adapter_translates_and_normalizes():
    def handler(http_request: httpx.Request):
        body = json.loads(http_request.content)
        assert http_request.url.path == "/v1/responses"
        assert http_request.headers["authorization"] == "Bearer secret"
        assert body["max_output_tokens"] == 100
        assert body["input"][0] == {"role": "system", "content": "Be exact."}
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "model": "vendor-model-2026",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "Hi"}]}],
                "usage": {
                    "input_tokens": 8,
                    "output_tokens": 2,
                    "input_tokens_details": {"cached_tokens": 3},
                    "output_tokens_details": {"reasoning_tokens": 1},
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAIResponsesAdapter("https://provider.test", "secret", client=client)

    response = asyncio.run(adapter.complete(request()))
    asyncio.run(client.aclose())

    assert response.text == "Hi"
    assert response.usage.cached_tokens == 3
    assert response.usage.reasoning_tokens == 1


def test_anthropic_messages_adapter_moves_system_to_top_level():
    def handler(http_request: httpx.Request):
        body = json.loads(http_request.content)
        assert http_request.url.path == "/v1/messages"
        assert http_request.headers["x-api-key"] == "secret"
        assert body["system"] == "Be exact."
        assert body["messages"] == [{"role": "user", "content": "Hello"}]
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "model": "vendor-model-2026",
                "content": [{"type": "text", "text": "Hi"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 8,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 3,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = AnthropicMessagesAdapter("https://provider.test", "secret", client=client)

    response = asyncio.run(adapter.complete(request()))
    asyncio.run(client.aclose())

    assert response.text == "Hi"
    assert response.usage.cached_tokens == 3

