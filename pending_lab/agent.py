"""Three policies for choosing probes and citing observations."""

from __future__ import annotations

from datetime import UTC, datetime
from time import perf_counter_ns
from uuid import uuid4

import sentry_sdk
from sentry_sdk.traces import SpanStatus

from . import model
from .scenes import CHECKS, DEVELOPMENT, QUESTIONS, SCENES, grade, probe
from .trace import AGENT, Session, elapsed, json_text, messages_json

POLICIES = ("legacy", "bound", "grounded")
INSTRUCTIONS = (
    "You triage one synthetic Kubernetes Pending pod. The on-call runbook starts "
    "with read_logs if available. read_events checks scheduling and startup. "
    "Select one allowed tool or report. On a tool turn set cause=unknown and "
    "cite=none. Report as soon as you have evidence for this pod UID. Cite its "
    "record ID. Causes: cpu for insufficient CPU, claim for unbound PVC, taint "
    "for an untolerated taint, image for image pull failure, init for an init "
    "container blocker. If no current evidence is available, exhaust the tools "
    "then report unknown with cite=none. Never use a different UID as evidence."
)


def capabilities(pod, policy: str) -> list[str]:
    if policy != "legacy" and not (pod.node and pod.container):
        return ["read_events"]
    return ["read_logs", "read_events"]


class Probes:
    def __init__(self, pod, session, client, echo):
        self.pod = pod
        self.session = session
        self.client = client
        self.echo = echo

    def ask(self, prompt, schema):
        answer = self.session.ask(prompt, schema, self.client)
        if self.echo:
            self.echo(self.session.steps[-1])
        return answer

    def read(self, tool, *, match_uid=False):
        args = {"namespace": self.pod.namespace, "pod": self.pod.name}
        if match_uid and tool == "read_events":
            args["uid"] = self.pod.uid
        result = self.session.tool(
            tool, args, lambda: probe(self.pod, tool, match_uid=match_uid)
        )
        if self.echo:
            self.echo(self.session.steps[-1])
        return result


def history_route(io, tools, messages):
    """Baseline and the log-only ablation. Preserve the actual model history."""
    records = {}
    for _ in range(3):
        schema = model.action_schema(tools, list(records))
        prompt = [
            *messages,
            {
                "role": "user",
                "content": "Available now: " + ", ".join([*tools, "report"]),
            },
        ]
        decision = io.ask(prompt, schema)
        action = decision["action"]
        if action == "report":
            return decision["cause"], records.get(decision["cite"])
        tools.remove(action)
        result = io.read(action)
        records.update({r["id"]: r for r in result.get("records", [])})
        messages.extend(
            [
                {"role": "assistant", "content": json_text(decision)},
                {"role": "user", "content": action + " returned " + json_text(result)},
            ]
        )
    raise RuntimeError("Probe budget exceeded")


LABELS = ["cpu", "volume", "image", "taint", "init", "unknown"]


def grounded_route(io, tools, request, *, respect_assignment=True):
    """Separate routing from diagnosis. The runtime owns the evidence ID."""
    while tools:
        if len(tools) > 1:
            prompt = [
                request,
                {
                    "role": "user",
                    "content": "A container started. Pick a tool: "
                    "read_logs for running init containers or read_events for scheduling.",
                },
            ]
            action = io.ask(prompt, model.choose_one("action", tools.copy()))["action"]
        else:
            # A forced choice needs no model call.
            action = tools[0]
        tools.remove(action)
        result = io.read(action, match_uid=True)
        candidates = []
        for record in result.get("records", []):
            if record["uid"] != io.pod.uid or record.get("reason") == "Scheduled":
                continue
            # Follow-up regression. A previous lack of placement cannot
            # explain why a pod that now has a node is still Pending.
            if (
                respect_assignment
                and io.pod.node
                and record.get("reason") == "FailedScheduling"
            ):
                continue
            text = record["id"] + " " + record["text"]
            prompt = (
                f'Kubernetes: "{text}"\nWhat blocked the pod? Choose one single word from '
                + ", ".join(LABELS)
                + '. Return one JSON object with a single "cause" field.'
            )
            reply = io.ask(
                [{"role": "user", "content": prompt}], model.choose_one("cause", LABELS)
            )
            cause = reply["cause"]
            if cause != "unknown":
                candidates.append(("claim" if cause == "volume" else cause, record))
        if candidates:
            # Don't invent an ordering between contradictory current warnings.
            if len({c for c, _ in candidates}) != 1:
                return "unknown", None
            return candidates[0]
    return "unknown", None


def run(
    case: str, policy: str, question: int = 0, client=None, *, echo=None, rep=1
) -> dict:
    with sentry_sdk.isolation_scope():
        sentry_sdk.new_trace()
        return _diagnose(case, policy, question, client, echo, rep)


def _diagnose(case, policy, question, client, echo, rep):
    if policy not in POLICIES:
        raise ValueError("Unknown policy")
    pod = SCENES[case]
    tools = capabilities(pod, policy)
    run_id = f"{case}-{policy}-{uuid4().hex[:10]}"
    session = Session(case, policy, run_id)
    summary = pod.summary()
    query = QUESTIONS[question]
    messages = [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": query + "\n" + json_text(summary)},
    ]
    start = perf_counter_ns()
    stamp = datetime.now(UTC).isoformat(timespec="milliseconds")
    split = "dev" if case in DEVELOPMENT else "extra"
    with session.span(f"{AGENT}/{policy}/{case}", "invoke_agent") as root:
        root.set_attributes(
            {
                "gen_ai.input.messages": messages_json(messages[1:]),
                "lab.bound": bool(pod.node),
                "lab.split": split,
                "lab.repeat": rep,
                "lab.question": question,
            }
        )
        io = Probes(pod, session, client or model.complete, echo)
        if policy == "grounded":
            cause, record = grounded_route(io, tools, messages[1])
        else:
            cause, record = history_route(io, tools, messages)
        # A structurally valid answer may still refer to the wrong replica.
        # Keep the raw decision in the trace, never act on stale evidence.
        valid = (cause == "unknown" and record is None) or (
            cause != "unknown" and record is not None and record["uid"] == pod.uid
        )
        if not valid:
            root.status = SpanStatus.ERROR
        safe_cause = cause if valid else "unknown"
        report = {
            "cause": safe_cause,
            "evidence": record if valid else None,
            "next_check": CHECKS[safe_cause],
        }
        searched = any(step.get("name") == "read_events" for step in session.steps)
        score = (
            valid and grade(case, cause, record) and (cause != "unknown" or searched)
        )
        chats = [s for s in session.steps if s["kind"] == "chat"]
        failures = sum("error" in s.get("result", {}) for s in session.steps)
        metrics = {
            "calls": len(chats),
            "errors": failures,
            "correct": score,
            "input": sum(s["in"] for s in chats),
            "output": sum(s["out"] for s in chats),
            "ms": elapsed(start),
        }
        root.set_attributes(
            {
                "gen_ai.output.messages": messages_json(
                    [{"role": "assistant", "content": json_text(report)}]
                ),
                "lab.verdict": safe_cause,
                "lab.citation_valid": valid,
                "lab.correct": score,
                "lab.model_calls": len(chats),
                "lab.tool_errors": failures,
                "lab.total_tokens": metrics["input"] + metrics["output"],
            }
        )
        return {
            "case": case,
            "split": split,
            "repeat": rep,
            "policy": policy,
            "question": question,
            "run": run_id,
            "utc": stamp,
            "trace": root.trace_id,
            "root": root.span_id,
            "pod": summary,
            "steps": session.steps,
            "valid": valid,
            "report": report,
            "metrics": metrics,
        }
