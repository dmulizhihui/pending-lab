"""Offline tests. No cluster, model, secrets or internet required."""

import io
import json
import os
import unittest
from collections import Counter
from unittest.mock import patch

import sentry_sdk
from sentry_sdk.transport import Transport

from pending_lab import agent, model
from pending_lab.__main__ import schedule
from pending_lab.scenes import EXPECTED, SCENES, Event, Pod, grade, probe
from pending_lab.trace import scrub, setup


def scripted(*choices):
    stream = iter(choices)

    def reply(messages, schema):
        value = next(stream)
        raw = {
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(value)}}
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24},
        }
        return model.parse_reply(raw, schema)

    return reply


def decision(action, cause="unknown", cite="none"):
    return {"action": action, "cause": cause, "cite": cite}


class TestAgent(unittest.TestCase):
    def setUp(self):
        setup(False)

    def tearDown(self):
        sentry_sdk.get_client().close()

    def test_legacy_exposes_two_impossible_log_paths(self):
        for case in ["cpu", "image"]:
            with self.subTest(case=case):
                r = agent.run(
                    case,
                    "legacy",
                    client=scripted(
                        decision("read_logs"),
                        decision("read_events"),
                        decision("report", case, "E1"),
                    ),
                )
                self.assertTrue(r["metrics"]["correct"])
                self.assertEqual(r["metrics"]["errors"], 1)
                self.assertEqual(r["metrics"]["input"] + r["metrics"]["output"], 72)
                self.assertIn("error", r["steps"][1]["result"])

    def test_stale_citation_is_rejected_even_with_real_id(self):
        for policy in ["legacy", "bound"]:
            r = agent.run(
                "reuse",
                policy,
                client=scripted(
                    decision("read_events"), decision("report", "cpu", "E1")
                ),
            )
            self.assertFalse(r["valid"])
            self.assertFalse(r["metrics"]["correct"])
            self.assertIsNone(r["report"]["evidence"])
            self.assertEqual(r["report"]["cause"], "unknown")

    def test_cannot_win_by_abstaining_without_looking(self):
        r = agent.run("expired", "legacy", client=scripted(decision("report")))
        self.assertFalse(r["metrics"]["correct"])

    def test_no_old_uid_in_classification_prompt(self):
        def classify(messages, schema):
            self.assertNotIn("Insufficient cpu", str(messages))
            self.assertNotIn("pod-c2", str(messages))
            return scripted({"cause": "taint"})(messages, schema)

        r = agent.run("reuse", "grounded", client=classify)
        self.assertEqual(r["report"]["evidence"]["id"], "E2")
        self.assertTrue(r["metrics"]["correct"])
        self.assertEqual(r["steps"][0]["result"]["excluded"], 1)
        self.assertEqual(r["metrics"]["calls"], 1)

    def test_zero_model_calls_without_current_evidence(self):
        for case in ["expired", "quiet"]:
            r = agent.run(case, "grounded", client=scripted())
            self.assertTrue(r["metrics"]["correct"])
            self.assertEqual(r["metrics"]["calls"], 0)
            self.assertEqual(r["report"]["cause"], "unknown")

    def test_init_logs_survive_the_gate_regardless_of_first_action(self):
        for action in ["read_logs", "read_events"]:
            r = agent.run(
                "init",
                "grounded",
                client=scripted({"action": action}, {"cause": "init"}),
            )
            self.assertTrue(r["metrics"]["correct"])
            self.assertEqual(r["metrics"]["errors"], 0)
            self.assertEqual(r["report"]["evidence"]["id"], "L1")

    def test_contradictory_current_evidence_does_not_get_ranked(self):
        pod = Pod(
            "test",
            None,
            (Event("test", "Failed", "low cpu"), Event("test", "Failed", "taint")),
        )
        with patch.dict(SCENES, {"cpu": pod}):
            r = agent.run(
                "cpu", "grounded", client=scripted({"cause": "cpu"}, {"cause": "taint"})
            )
        self.assertEqual(r["report"]["cause"], "unknown")
        self.assertFalse(r["metrics"]["correct"])

    def test_truth_is_for_grading_only(self):
        with patch.dict(EXPECTED, {"cpu": ("taint", "swapped")}):
            r = agent.run("cpu", "grounded", client=scripted({"cause": "cpu"}))
            self.assertEqual(r["report"]["cause"], "cpu")
            self.assertFalse(r["metrics"]["correct"])

    def test_right_word_wrong_evidence_fails(self):
        self.assertFalse(grade("cpu", "cpu", {"uid": "pod-a7", "text": "unrelated"}))

    def test_forbidden_tool_and_repeated_tool(self):
        with self.assertRaises(ValueError):
            probe(SCENES["init"], "delete")
        with self.assertRaises(ValueError):
            agent.run(
                "cpu",
                "legacy",
                client=scripted(decision("read_logs"), decision("read_logs")),
            )
        with self.assertRaises(ValueError):
            agent.run("image", "bound", client=scripted(decision("read_logs")))

    def test_balanced_comparison(self):
        cells = list(schedule())
        self.assertEqual(len(set(cells)), 108)
        self.assertEqual(set(SCENES), set(EXPECTED))
        counts = Counter(
            (case, policy, i % 3) for i, (case, policy, _) in enumerate(cells)
        )
        self.assertEqual(set(counts.values()), {1})
        self.assertEqual(len(counts), 108)

    def test_bad_local_model_response_fails_closed(self):
        schema = model.choose_one("cause", ["cpu", "unknown"])
        for output in [
            {"cause": "cpu", "extra": "x"},
            {"cause": "fake"},
            {"choice": "cpu"},
        ]:
            with self.assertRaises(ValueError):
                scripted(output)([], schema)
        raw = {
            "choices": [
                {"finish_reason": "stop", "message": {"content": '{"cause":"cpu"}'}}
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 3, "total_tokens": 2},
        }
        with self.assertRaises(ValueError):
            model.parse_reply(raw, schema)
        raw["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(ValueError):
            model.parse_reply(raw, schema)

    def test_loopback_only_and_no_redirects(self):
        with patch("pending_lab.model.HTTPConnection") as conn:
            conn.return_value.getresponse.return_value.status = 302
            with self.assertRaises(ConnectionError):
                model.complete([], model.choose_one("cause", ["cpu"]))
            conn.assert_called_once_with("127.0.0.1", 18795, timeout=45)
            conn.return_value.request.assert_called_once()
            conn.return_value.close.assert_called_once()

    def test_missing_opt_in(self):
        with patch.dict(
            os.environ,
            {"PENDING_LAB_DSN": "", "SENTRY_DSN": "https://public@local.invalid/9"},
        ):
            setup(False)
            self.assertIsNone(sentry_sdk.get_client().transport)
            with self.assertRaises(ValueError):
                setup(True)

    def test_scrub(self):
        attrs = {
            "host.name": "machine",
            "process.command_args": "sensitive",
            "sentry.op": "gen_ai.chat",
        }
        cleaned = scrub({"attributes": attrs}, None)
        self.assertEqual(cleaned["attributes"], {"sentry.op": "gen_ai.chat"})


class TestTrace(unittest.TestCase):
    def test_exported_envelope_has_exact_parentage_usage_and_status(self):
        payloads = []

        class InMemory(Transport):
            def capture_envelope(self, envelope):
                buf = io.BytesIO()
                envelope.serialize_into(buf)
                payloads.append(buf.getvalue())

        with patch.dict(
            os.environ, {"PENDING_LAB_DSN": "https://notasecret@localhost.invalid/1"}
        ):
            setup(True, transport=InMemory)
            try:
                before = agent.run(
                    "cpu",
                    "legacy",
                    client=scripted(
                        decision("read_logs"),
                        decision("read_events"),
                        decision("report", "cpu", "E1"),
                    ),
                )
                after = agent.run("cpu", "grounded", client=scripted({"cause": "cpu"}))
                sentry_sdk.flush(timeout=5)
            finally:
                sentry_sdk.get_client().close()
        self.assertNotEqual(before["trace"], after["trace"])
        self.assertTrue(payloads)
        spans = []
        for raw in payloads:
            for bad in [
                b"process.command",
                b"host.name",
                b"Authorization",
                b"@gmail",
                b"file.path",
            ]:
                self.assertNotIn(bad, raw)
            parts = raw.splitlines()
            for i in range(1, len(parts), 2):
                self.assertEqual(json.loads(parts[i])["type"], "span")
                spans.extend(json.loads(parts[i + 1])["items"])
        self.assertEqual(len(spans), 9)
        for row in (before, after):
            segment = [s for s in spans if s["trace_id"] == row["trace"]]
            self.assertEqual(len(segment), len(row["steps"]) + 1)
            for span in segment:
                attrs = {k: v["value"] for k, v in span["attributes"].items()}
                self.assertEqual(attrs["gen_ai.conversation.id"], row["run"])
                if span["span_id"] != row["root"]:
                    self.assertEqual(span["parent_span_id"], row["root"])
                if attrs["sentry.op"] == "gen_ai.chat":
                    self.assertEqual(attrs["gen_ai.usage.total_tokens"], 24)
                    self.assertEqual(attrs["gen_ai.request.model"], "Qwen3-4B")
                if attrs.get("gen_ai.tool.name") == "read_logs":
                    self.assertEqual(span["status"], "error")
