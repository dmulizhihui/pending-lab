"""Manual Sentry Agent Tracing for loopback inference and in-memory tools."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from time import perf_counter_ns

import sentry_sdk
from sentry_sdk.traces import SpanStatus

from .model import MAX_OUTPUT, MODEL, Reply

AGENT = "pending-lab"


def json_text(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def messages_json(messages: list[dict]) -> str:
    return json_text(
        [
            {"role": m["role"], "content": [{"type": "text", "text": m["content"]}]}
            for m in messages
        ]
    )


def scrub(span, _hint):
    # No host name, working directory, command arguments or auto-collected data.
    span["attributes"] = {
        k: v
        for k, v in span.get("attributes", {}).items()
        if k.startswith(("gen_ai.", "lab."))
        or k in {"sentry.op", "sentry.origin", "sentry.environment", "sentry.release"}
    }
    return span


def setup(send: bool, *, transport=None):
    # Never implicitly opt in via a process-wide SENTRY_DSN.
    dsn = os.environ.get("PENDING_LAB_DSN", "") if send else ""
    if send and not dsn:
        raise ValueError("--send needs PENDING_LAB_DSN")
    return sentry_sdk.init(
        dsn=dsn,
        transport=transport,
        environment="synthetic",
        release="pending-lab@1.1.0",
        server_name="synthetic",
        default_integrations=False,
        auto_enabling_integrations=False,
        auto_session_tracking=False,
        send_client_reports=False,
        enable_backpressure_handling=False,
        trace_propagation_targets=[],
        traces_sample_rate=1.0,
        before_send_span=scrub,
        before_send=lambda event, hint: None,
        max_breadcrumbs=0,
        shutdown_timeout=12,
    )


def elapsed(started: int) -> float:
    return round((perf_counter_ns() - started) / 1_000_000, 2)


class Session:
    def __init__(self, case: str, policy: str, run: str):
        self.meta = {"lab.case": case, "lab.policy": policy, "lab.run": run}
        self.steps = []
        self.conversation = run

    @contextmanager
    def span(self, name: str, operation: str, **extra):
        with sentry_sdk.start_span(
            name=f"{operation} {name}",
            attributes={
                "sentry.op": f"gen_ai.{operation}",
                "sentry.origin": "manual",
                "gen_ai.operation.name": operation,
                "gen_ai.agent.name": AGENT,
                "gen_ai.conversation.id": self.conversation,
                **self.meta,
                **extra,
            },
        ) as span:
            try:
                yield span
            except Exception:
                span.status = SpanStatus.ERROR
                raise

    def ask(self, messages: list[dict], schema: dict, client) -> dict:
        field = schema["required"][0]
        options = schema["properties"][field]["enum"]
        with self.span(MODEL, "chat") as s:
            s.set_attributes(
                {
                    "gen_ai.provider.name": "llama.cpp",
                    "gen_ai.request.model": MODEL,
                    "gen_ai.request.max_tokens": MAX_OUTPUT,
                    "gen_ai.request.temperature": 0.0,
                    "gen_ai.input.messages": messages_json(messages),
                    "lab.allowed_choices": options,
                    "lab.field": field,
                }
            )
            started = perf_counter_ns()
            reply: Reply = client(messages, schema)
            ms = elapsed(started)
            choice = reply.decision
            s.set_attributes(
                {
                    "gen_ai.response.model": MODEL,
                    "gen_ai.response.finish_reasons": ["stop"],
                    "gen_ai.usage.input_tokens": reply.prompt_tokens,
                    "gen_ai.usage.output_tokens": reply.output_tokens,
                    "gen_ai.usage.total_tokens": reply.total,
                    "gen_ai.usage.cache_read.input_tokens": reply.cached_tokens,
                    "gen_ai.output.messages": messages_json(
                        [{"role": "assistant", "content": json_text(choice)}]
                    ),
                    "lab.action": choice.get("action", "classify"),
                    "lab.local_ms": ms,
                }
            )
            self.steps.append(
                {
                    "kind": "chat",
                    "id": s.span_id,
                    "ms": ms,
                    "allowed": options,
                    "decision": choice,
                    "field": field,
                    "in": reply.prompt_tokens,
                    "out": reply.output_tokens,
                    "cached": reply.cached_tokens,
                    "build": reply.version,
                }
            )
            return choice

    def tool(self, name, args, fn) -> dict:
        with self.span(name, "execute_tool") as s:
            s.set_attributes(
                {
                    "gen_ai.tool.name": name,
                    "gen_ai.tool.call.arguments": json_text(args),
                }
            )
            started = perf_counter_ns()
            result = fn()
            ms = elapsed(started)
            if "error" in result:
                s.status = SpanStatus.ERROR
            s.set_attributes(
                {
                    "gen_ai.tool.call.result": json_text(result),
                    "lab.tool_ok": "error" not in result,
                    "lab.excluded_events": result.get("excluded", 0),
                }
            )
            self.steps.append(
                {
                    "kind": "tool",
                    "id": s.span_id,
                    "name": name,
                    "ms": ms,
                    "args": args,
                    "result": result,
                }
            )
            return result
