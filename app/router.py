from __future__ import annotations

from dataclasses import dataclass, field

from app.adapters.base import StreamingModel
from app.errors import GatewayError


@dataclass(frozen=True)
class ModelRoute:
    logical_model: str
    provider: str
    provider_model: str
    adapter: StreamingModel
    priority: int = 0
    input_price_per_million: float = 0.0
    output_price_per_million: float = 0.0
    cached_price_per_million: float = 0.0
    reasoning_price_per_million: float = 0.0
    capabilities: frozenset[str] = field(
        default_factory=lambda: frozenset({"stream", "structured_output"})
    )


class Router:
    def __init__(self, routes: list[ModelRoute]) -> None:
        self.routes = routes

    def candidates(self, model: str, *, stream: bool, structured: bool, tools: bool = False) -> list[ModelRoute]:
        required = {"stream"} if stream else set()
        if structured:
            required.add("structured_output")
        if tools:
            required.add("tools")
        candidates = [
            route
            for route in self.routes
            if route.logical_model == model and required <= set(route.capabilities)
        ]
        candidates.sort(key=lambda route: route.priority)
        if not candidates:
            known = any(route.logical_model == model for route in self.routes)
            code = "unsupported_capability" if known else "unknown_model"
            raise GatewayError(code, f"no compatible route for {model}", status_code=400)
        return candidates
