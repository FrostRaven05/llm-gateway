import asyncio

from fastapi.testclient import TestClient

from app.api import create_app
from app.gateway import GatewayService
from app.models import ProviderEvent, Usage
from app.rate_limit import SlidingWindowRateLimiter
from app.router import ModelRoute, Router
from app.store import SQLiteStore
from tests.fakes import FakeAdapter, delta, result


def make_client(tmp_path, adapter):
    store = SQLiteStore(tmp_path / "api.db")
    gateway = GatewayService(
        router=Router([ModelRoute("smart", "fake", "vendor", adapter)]),
        store=store,
        prompt_registry=None,
        limiter=SlidingWindowRateLimiter(100, 60),
        sleeper=lambda _: asyncio.sleep(0),
    )
    return TestClient(create_app(gateway=gateway, store=store, agent_loop=None)), store


def test_openai_compatible_chat_endpoint(tmp_path):
    client, store = make_client(tmp_path, FakeAdapter(results=[result("hello")]))

    response = client.post(
        "/v1/chat/completions",
        json={"model": "smart", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "hello"
    assert store.get_trace(body["trace_id"])["status"] == "completed"


def test_openai_compatible_stream_is_incremental_and_has_done(tmp_path):
    adapter = FakeAdapter(
        streams=[[
            delta("hel"),
            delta("lo"),
            ProviderEvent(type="usage.updated", usage=Usage(input_tokens=3, output_tokens=2)),
            ProviderEvent(type="response.completed"),
        ]]
    )
    client, _ = make_client(tmp_path, adapter)

    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"model": "smart", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as response:
        text = "".join(response.iter_text())

    assert '"content":"hel"' in text
    assert '"content":"lo"' in text
    assert "data: [DONE]" in text


def test_run_cancel_endpoint_marks_checkpoint_store(tmp_path):
    client, store = make_client(tmp_path, FakeAdapter(results=[result("unused")]))
    store.create_run("run_manual")

    response = client.delete("/v1/runs/run_manual")

    assert response.status_code == 202
    assert store.is_cancelled("run_manual") is True
