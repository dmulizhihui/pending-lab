"""Recalculate the scorecard from every trace row, refusing partial batches."""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path

from . import model
from .__main__ import schedule
from .agent import POLICIES, run
from .scenes import EXPECTED, SCENES, grade, probe


def replay(row: dict) -> None:
    """Re-run the router against recorded choices. No network client is used."""
    choices = iter(s for s in row["steps"] if s["kind"] == "chat")

    def captured(_, schema):
        step = next(choices, None)
        if step is None:
            raise ValueError("Missing recorded choice")
        data = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(step["decision"])},
                }
            ],
            "usage": {
                "prompt_tokens": step["in"],
                "completion_tokens": step["out"],
                "total_tokens": step["in"] + step["out"],
                "prompt_tokens_details": {"cached_tokens": step["cached"]},
            },
            "system_fingerprint": step["build"],
        }
        return model.parse_reply(data, schema)

    actual = run(row["case"], row["policy"], client=captured, rep=row["repeat"])
    for name in ("split", "pod", "question", "report", "valid"):
        if actual[name] != row[name]:
            raise ValueError(f"Replay differs at {name}")
    for step, expected in zip(row["steps"], actual["steps"], strict=True):
        observed = {k: v for k, v in step.items() if k not in {"ms", "id"}}
        computed = {k: v for k, v in expected.items() if k not in {"ms", "id"}}
        if observed != computed:
            raise ValueError("Replay differs at tool or model step")


def check(rows: list[dict]) -> None:
    observed = Counter((r["case"], r["policy"], r["repeat"]) for r in rows)
    if observed != Counter(schedule()):
        raise ValueError("Expected one row for every case, policy and repeat")
    if len({r["trace"] for r in rows}) != len(rows):
        raise ValueError("Each run must have its own Sentry trace")
    if len({r["run"] for r in rows}) != len(rows):
        raise ValueError("A run ID was reused")
    for r in rows:
        steps = r["steps"]
        ids = [r["root"], *(s["id"] for s in steps)]
        if (
            not re.fullmatch("[0-9a-f]{32}", r["trace"])
            or len(set(ids)) != len(ids)
            or not all(re.fullmatch("[0-9a-f]{16}", x) for x in ids)
        ):
            raise ValueError("Invalid trace or span identifiers")
        if any(not math.isfinite(s["ms"]) or s["ms"] < 0 for s in steps):
            raise ValueError("Invalid step duration")
        chats = [s for s in steps if s["kind"] == "chat"]
        tools = [s for s in steps if s["kind"] == "tool"]
        if len(chats) + len(tools) != len(steps) or len(tools) > 2:
            raise ValueError("Unexpected step or too many tools")
        pod = SCENES[r["case"]]
        if r["pod"] != pod.summary():
            raise ValueError("Inconsistent input")
        if any(
            s["result"] != probe(pod, s["name"], match_uid=r["policy"] == "grounded")
            for s in tools
        ):
            raise ValueError("Inconsistent observation")
        report = r["report"]
        ref = report["evidence"]
        if ref and not any(ref in s["result"].get("records", []) for s in tools):
            raise ValueError("Citation was never returned by a tool")
        correct = (
            r["valid"]
            and grade(r["case"], report["cause"], ref)
            and (
                report["cause"] != "unknown"
                or any(s["name"] == "read_events" for s in tools)
            )
        )
        m = r["metrics"]
        recomputed = {
            "calls": len(chats),
            "input": sum(s["in"] for s in chats),
            "output": sum(s["out"] for s in chats),
            "errors": sum("error" in s["result"] for s in tools),
            "correct": correct,
        }
        if (
            any(m[k] != v for k, v in recomputed.items())
            or not math.isfinite(m["ms"])
            or m["ms"] < 0
        ):
            raise ValueError(f"Counter mismatch in {r['run']}")
        replay(r)


def summary(rows):
    metrics = [r["metrics"] for r in rows]
    times = sorted(x["ms"] for x in metrics)
    n = len(rows)
    sums = {
        k: sum(m[k] for m in metrics)
        for k in ("correct", "calls", "errors", "input", "output")
    }
    return {
        "n": n,
        **sums,
        "tools": sum(s["kind"] == "tool" for r in rows for s in r["steps"]),
        "tokens": sums["input"] + sums["output"],
        "uncited_or_stale": sum(not r["valid"] for r in rows),
        "p50ms": round(statistics.median(times), 2),
        "p90ms": times[math.ceil(n * 0.90) - 1],
        "total_ms": round(sum(times), 2),
    }


def build(rows):
    check(rows)
    scores = {}
    for split in ("all", "dev", "extra"):
        scores[split] = {
            p: summary(
                [
                    r
                    for r in rows
                    if r["policy"] == p and (split == "all" or r["split"] == split)
                ]
            )
            for p in POLICIES
        }
    return {
        "scores": scores,
        "expected": {k: v[0] for k, v in EXPECTED.items()},
        "runs": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument(
        "--json", type=Path, help="Export verified rows for the static replay"
    )
    args = parser.parse_args()
    text = args.capture.read_text(encoding="utf-8")
    rows = (
        json.loads(text)["runs"]
        if args.capture.suffix == ".json"
        else [json.loads(line) for line in text.splitlines() if line.strip()]
    )
    report = build(rows)
    if args.capture.suffix == ".json" and report != json.loads(text):
        raise ValueError("Published totals differ from the recomputed runs")
    if args.json:
        with args.json.open("x", encoding="utf-8") as fp:
            json.dump(report, fp, ensure_ascii=False, separators=(",", ":"))
            fp.write("\n")
    for split, scores in report["scores"].items():
        for policy, stats in scores.items():
            print(split, policy, json.dumps(stats))


if __name__ == "__main__":
    main()
