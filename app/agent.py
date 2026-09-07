from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from typing import Any, Callable

from pydantic import ValidationError

from app.contracts import ToolCall
from app.gateway import GatewayService
from app.models import ChatRequest, Message
from app.store import SQLiteStore


class AgentLoop:
    """Phase-one teaching fixture. Not mounted by build_app(); phase-two uses pi-agent.

    This direct-handler demo is retained for the original regression tests only.
    """
    def __init__(
        self,
        gateway: GatewayService,
        store: SQLiteStore,
        tools: dict[str, Callable[[dict[str, Any]], Any]],
        *,
        max_steps: int = 8,
    ) -> None:
        self.gateway = gateway
        self.store = store
        self.tools = tools
        self.max_steps = max_steps

    async def run(self, task: str, *, model: str, run_id: str | None = None) -> str:
        run_id = run_id or f"run_{uuid.uuid4().hex}"
        if self.store.get_run(run_id) is None:
            self.store.create_run(run_id)
        self.store.append_event(run_id, "run.started", {"task": task, "model": model})
        messages = [Message(role="user", content=task)]

        try:
            for step in range(self.max_steps):
                if self.store.is_cancelled(run_id):
                    self.store.append_event(run_id, "run.cancelled")
                    self.store.update_run(run_id, status="cancelled", checkpoint={"step": step})
                    return run_id
                self.store.append_event(run_id, "model.started", {"step": step})
                response = await self.gateway.complete(
                    ChatRequest(model=model, messages=messages, run_id=run_id, step_id=f"step_{step}")
                )
                try:
                    decision = self._tool_decision(response.content)
                except ValidationError as exc:
                    self.store.append_event(
                        run_id,
                        "run.failed",
                        {"code": "invalid_tool_call", "message": str(exc)},
                    )
                    self.store.update_run(
                        run_id,
                        status="failed",
                        checkpoint={"step": step, "reason": "invalid_tool_call"},
                    )
                    return run_id
                if decision is None:
                    self.store.append_event(run_id, "message.completed", {"content": response.content})
                    self.store.append_event(run_id, "run.completed")
                    self.store.update_run(
                        run_id,
                        status="completed",
                        checkpoint={"step": step, "answer": response.content, "trace_id": response.trace_id},
                    )
                    return run_id

                name, arguments = decision.name, decision.arguments
                if name not in self.tools:
                    self.store.append_event(run_id, "run.failed", {"code": "unknown_tool", "name": name})
                    self.store.update_run(run_id, status="failed", checkpoint={"step": step})
                    return run_id
                self.store.append_event(run_id, "tool.started", {"name": name, "arguments": arguments})
                value = self.tools[name](arguments)
                if inspect.isawaitable(value):
                    value = await value
                self.store.append_event(run_id, "tool.completed", {"name": name, "result": value})
                messages.extend(
                    [
                        Message(role="assistant", content=response.content),
                        Message(role="tool", name=name, content=json.dumps(value, ensure_ascii=False)),
                    ]
                )
                self.store.update_run(run_id, status="running", checkpoint={"step": step, "messages": [m.model_dump() for m in messages]})
        except asyncio.CancelledError:
            self.store.append_event(run_id, "run.cancelled")
            self.store.update_run(run_id, status="cancelled", checkpoint={"reason": "cancel_requested"})
            raise
        except Exception as exc:
            self.store.append_event(
                run_id,
                "run.failed",
                {"code": "agent_execution_failed", "message": str(exc)},
            )
            self.store.update_run(run_id, status="failed", checkpoint={"reason": type(exc).__name__})
            return run_id

        self.store.append_event(run_id, "run.failed", {"code": "max_steps_exceeded"})
        self.store.update_run(run_id, status="failed", checkpoint={"step": self.max_steps})
        return run_id

    @staticmethod
    def _tool_decision(content: str) -> ToolCall | None:
        try:
            value = json.loads(content)
        except json.JSONDecodeError:
            return None
        if isinstance(value, dict) and value.get("type") == "tool_call":
            return ToolCall.model_validate(value)
        return None
