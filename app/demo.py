from __future__ import annotations

import asyncio
import json

from app.models import ModelRequest, ModelResult, ProviderEvent, Usage


class DemoAdapter:
    """Deterministic offline adapter used for learning and verification."""

    provider = "demo"

    def __init__(self, protocol: str) -> None:
        self.protocol = protocol

    async def complete(self, request: ModelRequest) -> ModelResult:
        last = request.messages[-1].content
        if request.response_format:
            text = self._example_for_schema(request.response_format)
        else:
            text = f"[{self.protocol}] {last}"
        return ModelResult(
            text=text,
            provider_model=request.provider_model,
            provider_request_id=f"demo_{self.protocol}",
            usage=Usage(input_tokens=12, output_tokens=max(1, len(text) // 4)),
        )

    async def stream(self, request: ModelRequest):
        result = await self.complete(request)
        for word in result.text.split(" "):
            await asyncio.sleep(0)
            yield ProviderEvent(type="content.delta", delta=word + " ")
        yield ProviderEvent(type="usage.updated", usage=result.usage)
        yield ProviderEvent(type="response.completed")

    @staticmethod
    def _example_for_schema(response_format: dict) -> str:
        if response_format.get("type") == "json_object":
            return "{}"
        schema = response_format.get("json_schema", {}).get("schema", {})
        value = {}
        for name, definition in schema.get("properties", {}).items():
            if "enum" in definition:
                value[name] = definition["enum"][0]
            elif definition.get("type") == "string":
                value[name] = "demo"
            elif definition.get("type") == "boolean":
                value[name] = False
            elif definition.get("type") == "array":
                value[name] = []
            elif definition.get("type") in ("integer", "number"):
                value[name] = 0
            elif definition.get("type") == "object":
                value[name] = {}
        return json.dumps(value, ensure_ascii=False)

