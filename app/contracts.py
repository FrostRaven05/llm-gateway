from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ToolCall(BaseModel):
    """Validated execution contract between the model and AgentLoop."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["tool_call"]
    name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any]


class TicketDecision(BaseModel):
    """Executable protocol for the Structured Output classroom exercise."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["route_to_team", "ask_user"]
    team: Literal["billing", "technical", "account", "security"] | None = None
    question: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def validate_action_fields(self):
        if self.action == "route_to_team" and (self.team is None or self.question is not None):
            raise ValueError("route_to_team requires team and forbids question")
        if self.action == "ask_user" and (self.question is None or self.team is not None):
            raise ValueError("ask_user requires question and forbids team")
        return self
