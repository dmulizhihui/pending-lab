"""Minimal loopback-only llama.cpp client with a typed action space."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from http.client import HTTPConnection

from .scenes import CHECKS

MODEL = "Qwen3-4B"
MAX_OUTPUT = 96
SEED = 17


@dataclass(frozen=True)
class Reply:
    decision: dict
    prompt_tokens: int
    output_tokens: int
    cached_tokens: int
    version: str

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.output_tokens


def action_schema(tools: list[str], references: list[str]) -> dict:
    # Use an enum rather than accepting a shell command or arbitrary tool arguments.
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {"enum": tools + ["report"]},
            "cause": {"enum": list(CHECKS)},
            "cite": {"enum": ["none", *references]},
        },
        "required": ["action", "cause", "cite"],
    }


def choose_one(field: str, values: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {field: {"type": "string", "enum": values}},
        "required": [field],
        "additionalProperties": False,
    }


def parse_reply(raw: dict, schema: dict) -> Reply:
    choice = raw["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("The local model did not complete its decision")
    action = json.loads(choice["message"]["content"])
    if not isinstance(action, dict) or set(action) != set(schema["required"]):
        raise ValueError("Invalid decision fields")
    for key, value in action.items():
        if value not in schema["properties"][key]["enum"]:
            raise ValueError("Decision outside this turn's allowed actions")
    usage = raw["usage"]
    inp, out = usage["prompt_tokens"], usage["completion_tokens"]
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    if any(type(n) is not int or n < 0 for n in (inp, out, cached)):
        raise ValueError("Missing or invalid model counters")
    if inp + out != usage["total_tokens"] or cached > inp or not inp or not out:
        raise ValueError("Inconsistent model counters")
    return Reply(action, inp, out, cached, raw.get("system_fingerprint", "unspecified"))


def complete(messages: list[dict], schema: dict) -> Reply:
    body = {
        "messages": messages,
        "model": MODEL,
        "max_tokens": MAX_OUTPUT,
        "temperature": 0,
        "seed": SEED,
        "cache_prompt": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "triage", "strict": True, "schema": schema},
        },
    }
    headers = {"Content-Type": "application/json"}
    if key := os.environ.get("PENDING_LAB_MODEL_KEY"):
        headers["Authorization"] = "Bearer " + key
    # Do not read provider keys or proxy settings. Never follow a redirect.
    client = HTTPConnection("127.0.0.1", 18795, timeout=45)
    try:
        client.request("POST", "/v1/chat/completions", json.dumps(body), headers)
        response = client.getresponse()
        if response.status != 200:
            raise ConnectionError(f"Local inference failed (HTTP {response.status})")
        data = response.read(65_537)
        if len(data) > 65_536:
            raise ValueError("Unexpected local response size")
        return parse_reply(json.loads(data), schema)
    finally:
        client.close()
