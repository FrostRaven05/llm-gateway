import asyncio
import json

import pytest

from app.errors import GatewayError
from app.gateway import GatewayService
from app.models import ChatRequest, Message, ProviderEvent
from app.rate_limit import SlidingWindowRateLimiter
from app.router import ModelRoute, Router
from app.store import SQLiteStore
from tests.fakes import FakeAdapter, delta, result


def make_gateway(tmp_path, routes, *, attempts=3, limit=100):
    store = SQLiteStore(tmp_path / "gateway.db")
    router = Router(routes)
    return GatewayService(
        router=router,
        store=store,
        prompt_registry=None,
        limiter=SlidingWindowRateLimiter(limit=limit, window_seconds=60),
        max_attempts=attempts,
        sleeper=lambda _: asyncio.sleep(0),
    ), store


def test_normal_call_routes_by_logical_model_and_records_usage(tmp_path):
    adapter = FakeAdapter(results=[result("hello", model="vendor-pro")], provider="responses")
    route = ModelRoute("deepseek-v4-pro", "responses", "vendor-pro", adapter)
    gateway, store = make_gateway(tmp_path, [route])

    response = asyncio.run(
        gateway.complete(ChatRequest(model="deepseek-v4-pro", messages=[Message(role="user", content="hi")]))
    )

    assert response.content == "hello"
    assert response.model == "deepseek-v4-pro"
    assert response.resolved_model == "vendor-pro"
    trace = store.get_trace(response.trace_id)
    assert trace["usage"] == {
        "input_tokens": 10,
        "output_tokens": 4,
        "cached_tokens": 2,
        "reasoning_tokens": 1,
    }
    assert trace["attempts"] == 1


def test_structured_output_is_locally_validated_and_repaired(tmp_path):
    adapter = FakeAdapter(results=[result('{"priority":"urgent"}'), result('{"priority":"high"}')])
    route = ModelRoute("deepseek-v4-pro", "responses", "vendor-pro", adapter)
    gateway, _ = make_gateway(tmp_path, [route])
    request = ChatRequest(
        model="deepseek-v4-pro",
        messages=[Message(role="user", content="classify")],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "ticket",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"priority": {"enum": ["low", "high"]}},
                    "required": ["priority"],
                    "additionalProperties": False,
                },
            },
        },
    )

    response = asyncio.run(gateway.complete(request))

    assert json.loads(response.content) == {"priority": "high"}
    assert len(adapter.requests) == 2
    assert "schema_validation_failed" in adapter.requests[1].messages[-1].content


def test_transient_error_retries_then_falls_back_with_one_budget(tmp_path):
    transient = GatewayError("upstream_unavailable", "busy", status_code=503, retryable=True)
    primary = FakeAdapter(results=[transient, transient], provider="responses")
    backup = FakeAdapter(results=[result("fallback", model="vendor-flash")], provider="messages")
    routes = [
        ModelRoute("smart", "responses", "vendor-pro", primary, priority=0),
        ModelRoute("smart", "messages", "vendor-flash", backup, priority=1),
    ]
    gateway, store = make_gateway(tmp_path, routes, attempts=3)

    response = asyncio.run(
        gateway.complete(ChatRequest(model="smart", messages=[Message(role="user", content="hi")]))
    )

    assert response.content == "fallback"
    assert len(primary.requests) == 2
    assert len(backup.requests) == 1
    assert store.get_trace(response.trace_id)["attempts"] == 3


def test_stream_failure_after_first_delta_never_falls_back(tmp_path):
    broken = GatewayError("stream_interrupted", "socket closed", status_code=502, retryable=True)
    primary = FakeAdapter(streams=[[delta("partial"), broken]], provider="responses")
    backup = FakeAdapter(streams=[[delta("replacement"), ProviderEvent(type="response.completed")]], provider="messages")
    routes = [
        ModelRoute("smart", "responses", "vendor-pro", primary, priority=0),
        ModelRoute("smart", "messages", "vendor-flash", backup, priority=1),
    ]
    gateway, _ = make_gateway(tmp_path, routes)

    events = asyncio.run(collect(gateway.stream(ChatRequest(model="smart", messages=[Message(role="user", content="hi")], stream=True))))

    assert [event.type for event in events] == ["content.delta", "response.failed"]
    assert events[-1].error_code == "stream_interrupted"
    assert not backup.requests


def test_per_model_rate_limit_returns_429(tmp_path):
    adapter = FakeAdapter(results=[result("first"), result("second")])
    gateway, _ = make_gateway(
        tmp_path,
        [ModelRoute("limited", "responses", "vendor", adapter)],
        limit=1,
    )
    request = ChatRequest(model="limited", messages=[Message(role="user", content="hi")])
    asyncio.run(gateway.complete(request))

    with pytest.raises(GatewayError) as error:
        asyncio.run(gateway.complete(request))

    assert error.value.code == "rate_limit_exceeded"
    assert error.value.status_code == 429


async def collect(stream):
    return [event async for event in stream]

