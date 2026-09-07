from __future__ import annotations

import os
import tempfile
from pathlib import Path

from app.adapters.anthropic_messages import AnthropicMessagesAdapter
from app.adapters.openai_responses import OpenAIResponsesAdapter
from app.adapters.chat_completions import ChatCompletionsAdapter, ToolDemoAdapter
from app.api import create_app
from app.demo import DemoAdapter
from app.gateway import GatewayService
from app.prompts import PromptRegistry
from app.rate_limit import SlidingWindowRateLimiter
from app.router import ModelRoute, Router
from app.store import SQLiteStore


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def build_app():
    demo_mode = os.getenv("GATEWAY_DEMO_MODE", "1") == "1"
    if demo_mode:
        responses = DemoAdapter("openai-responses")
        messages = DemoAdapter("anthropic-messages")
    else:
        responses = OpenAIResponsesAdapter(
            os.environ["RESPONSES_BASE_URL"], os.environ["RESPONSES_API_KEY"]
        ) if os.getenv("RESPONSES_API_KEY") else None
        messages = AnthropicMessagesAdapter(
            os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"]
        ) if os.getenv("ANTHROPIC_API_KEY") else None

    pro = ModelRoute(
        "deepseek-v4-pro",
        "openai-responses",
        os.getenv("DEEPSEEK_V4_PRO_MODEL", "deepseek-v4-pro"),
        responses,
        priority=0,
        input_price_per_million=float(os.getenv("PRO_INPUT_PRICE", "0")),
        output_price_per_million=float(os.getenv("PRO_OUTPUT_PRICE", "0")),
    )
    flash = ModelRoute(
        "deepseek-v4-flash",
        "anthropic-messages",
        os.getenv("DEEPSEEK_V4_FLASH_MODEL", "deepseek-v4-flash"),
        messages,
        priority=0,
        input_price_per_million=float(os.getenv("FLASH_INPUT_PRICE", "0")),
        output_price_per_million=float(os.getenv("FLASH_OUTPUT_PRICE", "0")),
    )
    smart_routes = [
        ModelRoute(**{**pro.__dict__, "logical_model": "smart", "priority": 0}),
        ModelRoute(**{**flash.__dict__, "logical_model": "smart", "priority": 1}),
    ]
    default_db = os.path.join(tempfile.gettempdir(), "learning-llm-gateway.db")
    store = SQLiteStore(os.getenv("GATEWAY_DB_PATH", default_db))
    agent_route = ModelRoute(
        "agent-default", "chat-completions", os.getenv("AGENT_PROVIDER_MODEL", "deepseek-chat"),
        ToolDemoAdapter() if demo_mode else ChatCompletionsAdapter(
            os.getenv("AGENT_PROVIDER_BASE_URL", "https://api.deepseek.com"), os.environ["AGENT_PROVIDER_KEY"]
        ) if os.getenv("AGENT_PROVIDER_KEY") else None, capabilities=frozenset({"tools"}),
        input_price_per_million=float(os.getenv("AGENT_INPUT_PRICE", "0")),
        output_price_per_million=float(os.getenv("AGENT_OUTPUT_PRICE", "0")),
    )
    gateway = GatewayService(
        router=Router([r for r in [pro, flash, *smart_routes, agent_route] if r.adapter is not None]),
        store=store,
        prompt_registry=PromptRegistry(PROJECT_ROOT / "prompts"),
        limiter=SlidingWindowRateLimiter(
            limit=int(os.getenv("MODEL_QPM", "60")), window_seconds=60
        ),
        max_attempts=int(os.getenv("MAX_ATTEMPTS", "3")),
    )
    # Phase two runs belong to the Pi Harness. Never expose the legacy direct-handler
    # demonstration as an alternate execution path in the default application.
    return create_app(gateway=gateway, store=store, agent_loop=None)


app = build_app()
