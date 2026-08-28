import asyncio

from app.agent import AgentLoop
from app.gateway import GatewayService
from app.models import ChatRequest
from app.rate_limit import SlidingWindowRateLimiter
from app.router import ModelRoute, Router
from app.store import SQLiteStore
from tests.fakes import FakeAdapter, result


def test_agent_loop_executes_tool_then_checkpoints_final_answer(tmp_path):
    adapter = FakeAdapter(
        results=[
            result('{"type":"tool_call","name":"lookup","arguments":{"key":"A"}}'),
            result("The value is 42."),
        ]
    )
    store = SQLiteStore(tmp_path / "runs.db")
    gateway = GatewayService(
        router=Router([ModelRoute("smart", "fake", "fake-model", adapter)]),
        store=store,
        prompt_registry=None,
        limiter=SlidingWindowRateLimiter(100, 60),
        sleeper=lambda _: asyncio.sleep(0),
    )
    loop = AgentLoop(gateway, store, {"lookup": lambda args: {"value": 42}})

    run_id = asyncio.run(loop.run("Find A", model="smart"))

    run = store.get_run(run_id)
    assert run["status"] == "completed"
    assert run["checkpoint"]["answer"] == "The value is 42."
    assert [event.type for event in store.list_events(run_id)] == [
        "run.started",
        "model.started",
        "tool.started",
        "tool.completed",
        "model.started",
        "message.completed",
        "run.completed",
    ]


def test_invalid_tool_call_fails_without_executing_tool(tmp_path):
    adapter = FakeAdapter(
        results=[result('{"type":"tool_call","name":"lookup"}')]
    )
    store = SQLiteStore(tmp_path / "runs.db")
    gateway = GatewayService(
        router=Router([ModelRoute("smart", "fake", "fake-model", adapter)]),
        store=store,
        prompt_registry=None,
        limiter=SlidingWindowRateLimiter(100, 60),
        sleeper=lambda _: asyncio.sleep(0),
    )
    tool_calls = []
    loop = AgentLoop(
        gateway,
        store,
        {"lookup": lambda args: tool_calls.append(args)},
    )

    run_id = asyncio.run(loop.run("Find A", model="smart"))

    run = store.get_run(run_id)
    events = store.list_events(run_id)
    assert run["status"] == "failed"
    assert run["checkpoint"]["reason"] == "invalid_tool_call"
    assert tool_calls == []
    assert events[-1].type == "run.failed"
    assert events[-1].data["code"] == "invalid_tool_call"
