from __future__ import annotations

import json

from app.models import RunEvent


def encode_sse(event: RunEvent) -> str:
    payload = event.model_dump_json(exclude_none=True)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


def decode_sse(block: str) -> RunEvent:
    data_lines = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
    if not data_lines:
        raise ValueError("SSE block has no data field")
    return RunEvent.model_validate(json.loads("\n".join(data_lines)))

