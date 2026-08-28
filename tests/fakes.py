from __future__ import annotations

from collections import deque

from app.models import ModelRequest, ModelResult, ProviderEvent, Usage


class FakeAdapter:
    def __init__(self, *, results=None, streams=None, provider="fake"):
        self.results = deque(results or [])
        self.streams = deque(streams or [])
        self.provider = provider
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResult:
        self.requests.append(request)
        result = self.results.popleft()
        if isinstance(result, Exception):
            raise result
        return result

    async def stream(self, request: ModelRequest):
        self.requests.append(request)
        stream = self.streams.popleft()
        for item in stream:
            if isinstance(item, Exception):
                raise item
            yield item


def result(text: str, *, model="provider-model") -> ModelResult:
    return ModelResult(
        text=text,
        provider_model=model,
        provider_request_id="req_fake",
        usage=Usage(input_tokens=10, output_tokens=4, cached_tokens=2, reasoning_tokens=1),
    )


def delta(text: str) -> ProviderEvent:
    return ProviderEvent(type="content.delta", delta=text)

