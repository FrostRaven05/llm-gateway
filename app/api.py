from __future__ import annotations

import asyncio
import json
import time
import uuid
import os
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.agent import AgentLoop
from app.errors import GatewayError
from app.gateway import GatewayService
from app.models import ChatRequest
from app.sse import encode_sse
from app.store import SQLiteStore


STATIC_INDEX = Path(__file__).resolve().parent.parent / "static" / "index.html"


class RunStart(BaseModel):
    task: str
    model: str


def create_app(
    *, gateway: GatewayService, store: SQLiteStore, agent_loop: AgentLoop | None
) -> FastAPI:
    app = FastAPI(title="Learning LLM Gateway", version="0.1.0")
    app.state.run_tasks = {}

    @app.middleware("http")
    async def gateway_auth(request: Request, call_next):
        token = os.getenv("GATEWAY_ACCESS_TOKEN")
        if token and request.url.path.startswith("/v1/"):
            if not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
                return JSONResponse(status_code=401, content={"error": {"code": "unauthorized"}})
        return await call_next(request)

    @app.exception_handler(GatewayError)
    async def gateway_error_handler(_: Request, exc: GatewayError):
        return JSONResponse(status_code=exc.status_code, content=exc.as_dict())

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request):
        if body.stream and body.tools:
            raise GatewayError("tool_stream_unsupported", "Use non-streaming tool calls for this gateway", status_code=400)
        if body.stream:
            return StreamingResponse(_chat_stream(gateway, body, request), media_type="text/event-stream")
        response = await gateway.complete(body)
        return {
            "id": response.id,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": response.model,
            "resolved_model": response.resolved_model,
            "trace_id": response.trace_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": response.content,
                                **({"tool_calls": response.tool_calls} if response.tool_calls else {})},
                    "finish_reason": response.finish_reason,
                }
            ],
            "usage": response.usage.model_dump(),
        }

    @app.get("/v1/traces/{trace_id}")
    async def trace(trace_id: str):
        value = store.get_trace(trace_id)
        if value is None:
            return JSONResponse(status_code=404, content={"error": {"code": "trace_not_found"}})
        return value

    @app.post("/v1/runs", status_code=202)
    async def start_run(body: RunStart):
        if agent_loop is None:
            raise GatewayError("agent_loop_unavailable", "agent loop is not configured", status_code=503)
        run_id = f"run_{uuid.uuid4().hex}"
        store.create_run(run_id)
        task = asyncio.create_task(agent_loop.run(body.task, model=body.model, run_id=run_id))
        app.state.run_tasks[run_id] = task
        task.add_done_callback(lambda _: app.state.run_tasks.pop(run_id, None))
        return {"run_id": run_id, "status": "running"}

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str):
        value = store.get_run(run_id)
        if value is None:
            return JSONResponse(status_code=404, content={"error": {"code": "run_not_found"}})
        return value

    @app.get("/v1/runs/{run_id}/events")
    async def events(run_id: str, after_seq: int = -1):
        if store.get_run(run_id) is None:
            return JSONResponse(status_code=404, content={"error": {"code": "run_not_found"}})
        return StreamingResponse(_run_events(store, run_id, after_seq), media_type="text/event-stream")

    @app.delete("/v1/runs/{run_id}", status_code=202)
    async def cancel(run_id: str):
        if not store.cancel_run(run_id):
            return JSONResponse(status_code=404, content={"error": {"code": "run_not_found"}})
        task = app.state.run_tasks.get(run_id)
        if task is not None:
            task.cancel()
        return {"run_id": run_id, "cancel_requested": True}

    @app.get("/")
    async def web_client():
        return FileResponse(STATIC_INDEX)

    return app


async def _chat_stream(gateway: GatewayService, body: ChatRequest, request: Request):
    async for event in gateway.stream(body):
        if await request.is_disconnected():
            return
        if event.type == "content.delta":
            chunk: dict[str, Any] = {
                "object": "chat.completion.chunk",
                "trace_id": event.trace_id,
                "model": body.model,
                "choices": [{"index": 0, "delta": {"content": event.delta}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk, ensure_ascii=False, separators=(',', ':'))}\n\n"
        elif event.type == "usage.updated":
            yield f"data: {json.dumps({'trace_id': event.trace_id, 'usage': event.usage.model_dump()}, separators=(',', ':'))}\n\n"
        elif event.type == "response.failed":
            yield f"data: {json.dumps({'error': {'code': event.error_code, 'message': event.message}, 'trace_id': event.trace_id}, ensure_ascii=False, separators=(',', ':'))}\n\n"
    yield "data: [DONE]\n\n"


async def _run_events(store: SQLiteStore, run_id: str, after_seq: int):
    cursor = after_seq
    while True:
        for event in store.list_events(run_id, cursor):
            cursor = event.seq
            yield encode_sse(event)
        run = store.get_run(run_id)
        if run and run["status"] in {"completed", "failed", "cancelled"}:
            return
        await asyncio.sleep(0.05)
