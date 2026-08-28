from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Protocol

import httpx

from app.errors import GatewayError
from app.models import ModelRequest, ModelResult, ProviderEvent


class StreamingModel(Protocol):
    """Unified model seam implemented by every provider Adapter."""

    provider: str

    async def complete(self, request: ModelRequest) -> ModelResult: ...

    def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]: ...


def raise_for_provider(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    if status in (401, 403):
        raise GatewayError("authentication_failed", "provider authentication failed", status_code=502)
    if status == 429:
        raise GatewayError("provider_rate_limited", "provider rate limit", status_code=503, retryable=True)
    if status >= 500:
        raise GatewayError("upstream_unavailable", f"provider returned {status}", status_code=503, retryable=True)
    raise GatewayError("upstream_rejected_request", f"provider returned {status}", status_code=502)


def transport_error(exc: Exception) -> GatewayError:
    return GatewayError("upstream_unavailable", str(exc), status_code=503, retryable=True)


async def iter_sse_json(response: httpx.Response) -> AsyncIterator[dict]:
    data: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data:
                raw = "\n".join(data)
                data.clear()
                if raw != "[DONE]":
                    yield json.loads(raw)
            continue
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        raw = "\n".join(data)
        if raw != "[DONE]":
            yield json.loads(raw)
