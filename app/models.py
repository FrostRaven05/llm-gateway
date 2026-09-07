from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = ""
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class PromptReference(BaseModel):
    name: str
    version: str
    variables: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    model: str
    messages: list[Message] = Field(min_length=1)
    stream: bool = False
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=800, ge=1, le=32_768)
    response_format: dict[str, Any] | None = None
    prompt: PromptReference | None = None
    run_id: str | None = None
    step_id: str | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    attempt_limit: int | None = Field(default=None, ge=1, le=3)


class ModelRequest(BaseModel):
    messages: list[Message]
    provider_model: str
    temperature: float
    max_tokens: int
    response_format: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0


class ModelResult(BaseModel):
    text: str
    provider_model: str
    usage: Usage = Field(default_factory=Usage)
    provider_request_id: str | None = None
    finish_reason: str = "stop"
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class GatewayResponse(BaseModel):
    id: str
    trace_id: str
    model: str
    resolved_model: str
    content: str
    usage: Usage
    finish_reason: str = "stop"
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class ProviderEvent(BaseModel):
    type: Literal[
        "content.delta",
        "usage.updated",
        "response.completed",
        "response.failed",
        "response.cancelled",
    ]
    delta: str | None = None
    usage: Usage | None = None
    error_code: str | None = None
    message: str | None = None
    trace_id: str | None = None


class RunEvent(BaseModel):
    run_id: str
    seq: int
    type: str
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: float = Field(default_factory=time.time)

