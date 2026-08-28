from __future__ import annotations

import os
import tempfile
from pathlib import Path

from app.adapters.anthropic_messages import AnthropicMessagesAdapter
from app.adapters.openai_responses import OpenAIResponsesAdapter
from app.agent import AgentLoop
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
        )
        messages = AnthropicMessagesAdapter(
            os.environ["ANTHROPIC_BASE_URL"], os.environ["ANTHROPIC_API_KEY"]
        )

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
    gateway = GatewayService(
        router=Router([pro, flash, *smart_routes]),
        store=store,
        prompt_registry=PromptRegistry(PROJECT_ROOT / "prompts"),
        limiter=SlidingWindowRateLimiter(
            limit=int(os.getenv("MODEL_QPM", "60")), window_seconds=60
        ),
        max_attempts=int(os.getenv("MAX_ATTEMPTS", "3")),
    )
    agent = AgentLoop(
        gateway,
        store,
        {
            "lookup": lambda args: {
                "key": args.get("key"),
                "value": "demo-result",
            }
        },
    )
    return create_app(gateway=gateway, store=store, agent_loop=agent)


app = build_app()
