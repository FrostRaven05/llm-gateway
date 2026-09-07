from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from app.errors import GatewayError
from app.models import (
    ChatRequest,
    GatewayResponse,
    Message,
    ModelRequest,
    ProviderEvent,
    Usage,
)
from app.prompts import PromptRegistry
from app.rate_limit import SlidingWindowRateLimiter
from app.router import ModelRoute, Router
from app.store import SQLiteStore


class GatewayService:
    def __init__(
        self,
        *,
        router: Router,
        store: SQLiteStore,
        prompt_registry: PromptRegistry | None,
        limiter: SlidingWindowRateLimiter,
        max_attempts: int = 3,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.router = router
        self.store = store
        self.prompt_registry = prompt_registry
        self.limiter = limiter
        self.max_attempts = max(1, max_attempts)
        self.sleeper = sleeper

    async def complete(self, request: ChatRequest) -> GatewayResponse:
        await self.limiter.acquire(request.model)
        started = time.perf_counter()
        trace_id = f"trace_{uuid.uuid4().hex}"
        messages, prompt_meta = self._messages(request)
        schema = self._schema(request.response_format)
        routes = self.router.candidates(request.model, stream=False, structured=schema is not None, tools=bool(request.tools))
        attempt_limit = min(self.max_attempts, request.attempt_limit or self.max_attempts)
        attempts = 0
        route_index = 0
        failures_on_route = 0
        last_error: GatewayError | None = None

        while attempts < attempt_limit:
            route = routes[route_index]
            attempts += 1
            model_request = self._model_request(request, route, messages)
            try:
                result = await route.adapter.complete(model_request)
                if schema is not None:
                    try:
                        value = json.loads(result.text)
                        Draft202012Validator(schema).validate(value)
                    except (json.JSONDecodeError, ValidationError) as exc:
                        last_error = GatewayError(
                            "schema_validation_failed",
                            str(exc),
                            status_code=422,
                            retryable=True,
                        )
                        if attempts >= attempt_limit:
                            raise last_error
                        messages = [*messages, Message(role="assistant", content=result.text), Message(
                            role="system",
                            content=f"schema_validation_failed: {exc}. Return only a corrected JSON value.",
                        )]
                        continue
                latency_ms = (time.perf_counter() - started) * 1000
                self._record(
                    trace_id,
                    request,
                    route,
                    attempts,
                    "completed",
                    result.usage,
                    latency_ms,
                    None,
                    prompt_meta,
                    result.provider_request_id,
                )
                return GatewayResponse(
                    id=f"chatcmpl_{uuid.uuid4().hex}",
                    trace_id=trace_id,
                    model=request.model,
                    resolved_model=result.provider_model,
                    content=result.text,
                    usage=result.usage,
                    finish_reason=result.finish_reason,
                    tool_calls=result.tool_calls,
                )
            except GatewayError as exc:
                last_error = exc
                if not exc.retryable or attempts >= attempt_limit:
                    break
                failures_on_route += 1
                if failures_on_route >= 2 and route_index < len(routes) - 1:
                    route_index += 1
                    failures_on_route = 0
                await self.sleeper(self._backoff(attempts))

        assert last_error is not None
        route = routes[min(route_index, len(routes) - 1)]
        self._record(
            trace_id,
            request,
            route,
            attempts,
            "failed",
            Usage(),
            (time.perf_counter() - started) * 1000,
            last_error.code,
            prompt_meta,
            None,
        )
        raise last_error

    async def stream(self, request: ChatRequest) -> AsyncIterator[ProviderEvent]:
        if request.tools:
            raise GatewayError("tool_stream_unsupported", "Use non-streaming tool calls for this gateway", status_code=400)
        await self.limiter.acquire(request.model)
        started = time.perf_counter()
        trace_id = f"trace_{uuid.uuid4().hex}"
        messages, prompt_meta = self._messages(request)
        schema = self._schema(request.response_format)
        routes = self.router.candidates(request.model, stream=True, structured=schema is not None)
        attempts = 0
        route_index = 0
        failures_on_route = 0
        first_delta_at: float | None = None
        usage = Usage()
        structured_parts: list[str] = []

        while attempts < self.max_attempts:
            route = routes[route_index]
            attempts += 1
            emitted_content = False
            try:
                async for event in route.adapter.stream(self._model_request(request, route, messages)):
                    event.trace_id = trace_id
                    if event.type == "content.delta" and event.delta:
                        emitted_content = True
                        first_delta_at = first_delta_at or time.perf_counter()
                        if schema is not None:
                            structured_parts.append(event.delta)
                    if event.usage is not None:
                        usage = event.usage
                    if event.type == "response.completed":
                        if schema is not None:
                            try:
                                Draft202012Validator(schema).validate(
                                    json.loads("".join(structured_parts))
                                )
                            except (json.JSONDecodeError, ValidationError) as exc:
                                self._record(
                                    trace_id,
                                    request,
                                    route,
                                    attempts,
                                    "failed",
                                    usage,
                                    (time.perf_counter() - started) * 1000,
                                    "schema_validation_failed",
                                    prompt_meta,
                                    None,
                                    ttft_ms=((first_delta_at - started) * 1000 if first_delta_at else None),
                                )
                                yield ProviderEvent(
                                    type="response.failed",
                                    error_code="schema_validation_failed",
                                    message=str(exc),
                                    trace_id=trace_id,
                                )
                                return
                        self._record(
                            trace_id,
                            request,
                            route,
                            attempts,
                            "completed",
                            usage,
                            (time.perf_counter() - started) * 1000,
                            None,
                            prompt_meta,
                            None,
                            ttft_ms=((first_delta_at - started) * 1000 if first_delta_at else None),
                        )
                    yield event
                return
            except GatewayError as exc:
                if emitted_content or not exc.retryable or attempts >= self.max_attempts:
                    self._record(
                        trace_id,
                        request,
                        route,
                        attempts,
                        "failed",
                        usage,
                        (time.perf_counter() - started) * 1000,
                        exc.code,
                        prompt_meta,
                        None,
                        ttft_ms=((first_delta_at - started) * 1000 if first_delta_at else None),
                    )
                    yield ProviderEvent(
                        type="response.failed",
                        error_code=exc.code,
                        message=exc.message,
                        trace_id=trace_id,
                    )
                    return
                failures_on_route += 1
                if failures_on_route >= 2 and route_index < len(routes) - 1:
                    route_index += 1
                    failures_on_route = 0
                await self.sleeper(self._backoff(attempts))

    def _messages(self, request: ChatRequest) -> tuple[list[Message], dict | None]:
        messages = deepcopy(request.messages)
        if request.prompt is None:
            return messages, None
        if self.prompt_registry is None:
            raise GatewayError("prompt_registry_unavailable", "prompt registry is not configured", status_code=500)
        try:
            rendered = self.prompt_registry.render(
                request.prompt.name, request.prompt.version, request.prompt.variables
            )
        except ValueError as exc:
            code = str(exc).split(":", 1)[0]
            raise GatewayError(code, str(exc), status_code=400) from exc
        messages.insert(0, Message(role="system", content=rendered.text))
        return messages, {
            "name": rendered.name,
            "version": rendered.version,
            "hash": rendered.content_hash,
        }

    @staticmethod
    def _schema(response_format: dict | None) -> dict | None:
        if not response_format:
            return None
        if response_format.get("type") == "json_schema":
            try:
                return response_format["json_schema"]["schema"]
            except KeyError as exc:
                raise GatewayError("invalid_response_format", "json_schema.schema is required", status_code=400) from exc
        if response_format.get("type") == "json_object":
            return {"type": "object"}
        raise GatewayError("invalid_response_format", "unsupported response_format", status_code=400)

    @staticmethod
    def _model_request(request: ChatRequest, route: ModelRoute, messages: list[Message]) -> ModelRequest:
        return ModelRequest(
            messages=messages,
            provider_model=route.provider_model,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            response_format=request.response_format,
            tools=request.tools,
            tool_choice=request.tool_choice,
        )

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(2 ** (attempt - 1), 8) * (0.8 + random.random() * 0.4)

    def _record(
        self,
        trace_id: str,
        request: ChatRequest,
        route: ModelRoute,
        attempts: int,
        status: str,
        usage: Usage,
        latency_ms: float,
        error_code: str | None,
        prompt: dict | None,
        provider_request_id: str | None,
        *,
        ttft_ms: float | None = None,
    ) -> None:
        self.store.record_trace(
            trace_id,
            {
                "trace_id": trace_id,
                "run_id": request.run_id,
                "step_id": request.step_id,
                "requested_model": request.model,
                "provider": route.provider,
                "resolved_model": route.provider_model,
                "provider_request_id": provider_request_id,
                "prompt": prompt,
                "attempts": attempts,
                "status": status,
                "error_code": error_code,
                "usage": usage.model_dump(),
                "cost_usd": round(
                    (
                        max(usage.input_tokens - usage.cached_tokens, 0)
                        * route.input_price_per_million
                        + usage.output_tokens * route.output_price_per_million
                        + usage.cached_tokens * route.cached_price_per_million
                        + usage.reasoning_tokens * route.reasoning_price_per_million
                    )
                    / 1_000_000,
                    8,
                ),
                "latency_ms": round(latency_ms, 3),
                "ttft_ms": round(ttft_ms, 3) if ttft_ms is not None else None,
                "generation_ms": round(latency_ms - ttft_ms, 3) if ttft_ms is not None else None,
            },
        )
