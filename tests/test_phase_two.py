import asyncio
import httpx
from app.adapters.chat_completions import ChatCompletionsAdapter
from app.models import ModelRequest, Message, ChatRequest
from app.gateway import GatewayService
from app.router import ModelRoute, Router
from app.rate_limit import SlidingWindowRateLimiter
from app.store import SQLiteStore
from app.api import create_app
from services.orders import create_order_app, OrderStatusInput

def test_native_tool_call_roundtrip_and_original_id(tmp_path):
    received = []
    def provider(request):
        import json
        body = json.loads(request.content); received.append(body)
        return httpx.Response(200, json={"id": "provider-1", "model": "fake", "choices": [{"message": {"content": None, "tool_calls": [{"id": "call-original", "type": "function", "function": {"name": "order__get_status", "arguments": '{"order_id":"ORD-A-0001"}'}}]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    async def scenario():
        adapter = ChatCompletionsAdapter("https://fake/v1", "test", client=httpx.AsyncClient(transport=httpx.MockTransport(provider)))
        store = SQLiteStore(tmp_path / "db")
        gateway = GatewayService(router=Router([ModelRoute("agent-default", "chat", "fake", adapter, capabilities=frozenset({"tools"}))]), store=store, prompt_registry=None, limiter=SlidingWindowRateLimiter(100, 60))
        app = create_app(gateway=gateway, store=store, agent_loop=None)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            body = {"model": "agent-default", "messages": [{"role": "user", "content": "status"}], "tools": [{"type": "function", "function": {"name": "order__get_status", "parameters": OrderStatusInput.model_json_schema()}}]}
            response = await client.post("/v1/chat/completions", json=body)
            assert response.status_code == 200
            message = response.json()["choices"][0]["message"]
            assert message["tool_calls"][0]["id"] == "call-original"
            body["messages"].extend([message, {"role": "tool", "tool_call_id": "call-original", "content": "shipped"}])
            assert (await client.post("/v1/chat/completions", json=body)).status_code == 200
            assert received[-1]["messages"][-1]["tool_call_id"] == "call-original"
            assert received[0]["tools"] == body["tools"]
        await adapter.client.aclose()
    asyncio.run(scenario())

def test_python_service_auth_schema_strictness_and_tenant_boundary():
    async def scenario():
        app = create_order_app("service-token")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            assert (await c.get("/schema/order-status")).status_code == 401
            headers = {"Authorization": "Bearer service-token", "X-Tenant-ID": "tenant-a"}
            assert (await c.get("/schema/order-status", headers=headers)).json() == OrderStatusInput.model_json_schema()
            assert (await c.post("/orders/status", headers=headers, json={"order_id": "ORD-A-0001"})).status_code == 200
            assert (await c.post("/orders/status", headers=headers, json={"order_id": "ORD-B-0001"})).status_code == 404
            bad = await c.post("/orders/status", headers=headers, json={"order_id": "ORD-A-0001", "tenant_id": "tenant-b", "password": "leak"})
            assert bad.status_code == 422
            assert "leak" not in bad.text
    asyncio.run(scenario())
