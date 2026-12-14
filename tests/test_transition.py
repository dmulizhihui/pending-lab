import json
import unittest
from dataclasses import replace
from pathlib import Path

import sentry_sdk

from pending_lab.model import Reply
from pending_lab.scenes import CPU, PULL, Event
from pending_lab.trace import setup
from pending_lab.transition import INCIDENT, diagnose


class PlacementTests(unittest.TestCase):
    def setUp(self):
        setup(False)
        self.prompts = []

    def tearDown(self):
        sentry_sdk.get_client().close()

    def classify(self, messages, schema):
        text = messages[-1]["content"]
        self.prompts.append(text)
        self.assertEqual(schema["required"], ["cause"])
        choice = "cpu" if CPU in text else "image"
        return Reply({"cause": choice}, 11, 3, 0, "test")

    def test_does_not_ask_about_a_resolved_scheduler_failure(self):
        row = diagnose(True, client=self.classify)
        self.assertEqual(len(self.prompts), 1)
        self.assertNotIn(CPU, self.prompts[0])
        self.assertIn(PULL, self.prompts[0])
        self.assertEqual(row["report"]["evidence"]["id"], "E3")

    def test_uid_alone_has_conflicting_candidates(self):
        row = diagnose(False, client=self.classify)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(row["report"], {"cause": "unknown", "evidence": None})

    def test_order_alone_never_decides(self):
        pod = replace(INCIDENT, events=tuple(reversed(INCIDENT.events)))
        row = diagnose(True, client=self.classify, pod=pod)
        self.assertEqual(row["report"]["evidence"]["id"], "E1")
        self.assertEqual(len(self.prompts), 1)

    def test_waiting_for_a_node_preserves_scheduler_evidence(self):
        pod = replace(INCIDENT, node=None, events=INCIDENT.events[:1])
        row = diagnose(True, client=self.classify, pod=pod)
        self.assertIn(CPU, self.prompts[0])
        self.assertEqual(row["report"]["cause"], "cpu")

    def test_obsolete_warning_alone_is_insufficient(self):
        pod = replace(INCIDENT, events=INCIDENT.events[:1])
        row = diagnose(True, client=self.classify, pod=pod)
        self.assertEqual(self.prompts, [])
        self.assertEqual(row["report"]["cause"], "unknown")

    def test_only_scheduling_failure_is_retired(self):
        pod = replace(INCIDENT, events=(Event(INCIDENT.uid, "Failed", PULL),))
        row = diagnose(True, client=self.classify, pod=pod)
        self.assertEqual(row["report"]["cause"], "image")

    def test_same_capture_same_data_except_for_routing(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "transition.json"
        old, new = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(old["input"], new["input"])
        self.assertEqual(old["steps"][0]["result"], new["steps"][0]["result"])
        for captured in [old, new]:
            self.assertEqual(
                captured["tokens"],
                sum(
                    s["in"] + s["out"] for s in captured["steps"] if s["kind"] == "chat"
                ),
            )
            self.assertEqual(
                captured["report"],
                diagnose(captured["variant"] == "node-aware", client=self.classify)[
                    "report"
                ],
            )
        self.assertNotEqual(old["trace"], new["trace"])
