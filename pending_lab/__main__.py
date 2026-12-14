"""Run a case or the balanced three-policy comparison."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import sentry_sdk

from .agent import POLICIES, run
from .scenes import SCENES
from .trace import setup


def schedule():
    # Latin square within a case: every policy gets each ordinal position once.
    for rep in range(len(POLICIES)):
        for idx, case in enumerate(SCENES):
            offset = (idx + rep) % len(POLICIES)
            for policy in POLICIES[offset:] + POLICIES[:offset]:
                yield case, policy, rep + 1


def show_step(step):
    if step["kind"] == "chat":
        d = json.dumps(step["decision"], separators=(", ", ": "))
        msg = f"Qwen3-4B   {step['in']} in + {step['out']} out   {d}"
    else:
        result = step["result"]
        msg = " | ".join(row["text"] for row in result.get("records", []))
        msg = result.get("error") or msg or "No records"
        if result.get("excluded"):
            msg += f"   [other UID excluded: {result['excluded']}]"
        msg = f"{step['name']:<13}{msg}"
    print(f"  {step['ms']:>8.2f} ms   {msg}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=SCENES, nargs="?")
    parser.add_argument("--policy", choices=POLICIES)
    parser.add_argument(
        "--batch", action="store_true", help="12 cases x 3 policies x 3 repeats"
    )
    parser.add_argument(
        "--send", action="store_true", help="Enable synthetic Sentry tracing"
    )
    parser.add_argument(
        "--save", type=Path, help="Write a new JSONL capture (no overwrite)"
    )
    args = parser.parse_args()
    if args.batch and (args.case or args.policy):
        parser.error("--batch uses all policies and cases")
    jobs = (
        schedule()
        if args.batch
        else [(args.case or "reuse", args.policy or "grounded", 1)]
    )
    setup(args.send)
    out = None
    try:
        if args.save:
            out = args.save.open("x", encoding="utf-8")
        for case, policy, rep in jobs:
            print(f"\n  {case} / {policy}   |   lab/worker-0   |   Pending", flush=True)
            result = run(case, policy, echo=None if args.batch else show_step, rep=rep)
            if out:
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
                out.flush()
            m = result["metrics"]
            report = result["report"]
            cite = (report["evidence"] or {}).get("id", "none")
            print(
                f"  {report['cause'].upper()}   evidence {cite}   |   {report['next_check']}"
            )
            print(
                f"  {m['input'] + m['output']} tokens   {m['ms'] / 1000:.3f} s"
                f"   gold match {m['correct']}   trace {result['trace']}",
                flush=True,
            )
    finally:
        if out:
            out.close()
        sentry_sdk.flush(timeout=12)
        sentry_sdk.get_client().close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError) as exc:
        print(
            f"Run stopped ({type(exc).__name__}). Check local server, access and output path.",
            file=sys.stderr,
        )
        sys.exit(1)
