from __future__ import annotations

import argparse
import json

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM Gateway CLI")
    parser.add_argument("prompt")
    parser.add_argument("--model", default="smart")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--stream", action="store_true")
    args = parser.parse_args()
    payload = {
        "model": args.model,
        "stream": args.stream,
        "messages": [{"role": "user", "content": args.prompt}],
    }
    if not args.stream:
        response = httpx.post(f"{args.base_url}/v1/chat/completions", json=payload, timeout=120)
        response.raise_for_status()
        print(response.json()["choices"][0]["message"]["content"])
        return
    with httpx.stream(
        "POST", f"{args.base_url}/v1/chat/completions", json=payload, timeout=120
    ) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            item = json.loads(line[6:])
            if "error" in item:
                raise RuntimeError(item["error"])
            choices = item.get("choices", [])
            if choices:
                print(choices[0]["delta"].get("content", ""), end="", flush=True)
        print()


if __name__ == "__main__":
    main()

