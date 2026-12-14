"""Follow-up outside the fixed 108 runs. Same pod, different scheduling stage."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import uuid4

import sentry_sdk

from . import model
from .agent import Probes, capabilities, grounded_route
from .scenes import CPU, PULL, QUESTIONS, Event, Pod
from .trace import AGENT, Session, json_text, messages_json, setup

INCIDENT = Pod(
    "pod-s7",
    "node-b",
    (
        Event("pod-s7", "FailedScheduling", CPU),
        Event("pod-s7", "Scheduled", "Assigned lab/worker-0 to node-b"),
        Event("pod-s7", "Failed", PULL),
    ),
)


def diagnose(respect_assignment: bool, *, client=model.complete, pod=INCIDENT):
    with sentry_sdk.isolation_scope():
        sentry_sdk.new_trace()
        variant = "node-aware" if respect_assignment else "uid-only"
        run_id = f"transition-{variant}-{uuid4().hex[:10]}"
        session = Session("transition", variant, run_id)
        question = {
            "role": "user",
            "content": QUESTIONS[0] + "\n" + json_text(pod.summary()),
        }
        with session.span(f"{AGENT}/{variant}/transition", "invoke_agent") as root:
            root.set_attributes(
                {
                    "lab.split": "post-study",
                    "lab.respect_assignment": respect_assignment,
                    "gen_ai.input.messages": messages_json([question]),
                }
            )
            io = Probes(pod, session, client, None)
            cause, record = grounded_route(
                io,
                capabilities(pod, "grounded"),
                question,
                respect_assignment=respect_assignment,
            )
            tokens = sum(
                s["in"] + s["out"] for s in session.steps if s["kind"] == "chat"
            )
            report = {"cause": cause, "evidence": record}
            root.set_attributes(
                {
                    "gen_ai.output.messages": messages_json(
                        [{"role": "assistant", "content": json_text(report)}]
                    ),
                    "lab.total_tokens": tokens,
                    "lab.verdict": cause,
                }
            )
            return {
                "variant": variant,
                "trace": root.trace_id,
                "root": root.span_id,
                "run": run_id,
                "input": pod.summary(),
                "steps": session.steps,
                "tokens": tokens,
                "report": report,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    if args.save and args.save.exists():
        parser.error("Choose an unused path")
    setup(args.send)
    try:
        results = [diagnose(False), diagnose(True)]
        print(json.dumps(results, indent=2))
        if args.save:
            with args.save.open("x", encoding="utf-8") as fp:
                json.dump(results, fp, indent=2)
                fp.write("\n")
    finally:
        sentry_sdk.flush(timeout=12)
        sentry_sdk.get_client().close()


if __name__ == "__main__":
    main()
