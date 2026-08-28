from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined, TemplateError


@dataclass(frozen=True)
class RenderedPrompt:
    name: str
    version: str
    text: str
    content_hash: str


class PromptRegistry:
    """Loads immutable prompt bundles and renders only declared variables."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self._environment = Environment(
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
        )

    def render(
        self, name: str, version: str, variables: dict[str, Any]
    ) -> RenderedPrompt:
        bundle = self._find(name, version)
        required = set(bundle.get("required_variables", []))
        missing = sorted(required - variables.keys())
        unexpected = sorted(variables.keys() - required)
        if missing:
            raise ValueError(f"missing_prompt_variable: {', '.join(missing)}")
        if unexpected:
            raise ValueError(f"unknown_prompt_variable: {', '.join(unexpected)}")
        try:
            text = self._environment.from_string(bundle["template"]).render(**variables)
        except TemplateError as exc:
            raise ValueError(f"prompt_render_failed: {exc}") from exc
        digest = hashlib.sha256(
            json.dumps(bundle, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return RenderedPrompt(name=name, version=version, text=text, content_hash=digest)

    def _find(self, name: str, version: str) -> dict[str, Any]:
        for path in self.directory.glob("*.json"):
            bundle = json.loads(path.read_text(encoding="utf-8"))
            if bundle.get("name") == name and bundle.get("version") == version:
                return bundle
        raise ValueError(f"unknown_prompt_template: {name}@{version}")
