"""Offline checks of the real capture. No re-sampling or paid APIs."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from pending_lab.score import build, check, replay

DATA = Path(__file__).resolve().parents[1] / "docs" / "runs.json"


class CapturedExperiment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads(DATA.read_text(encoding="utf-8"))
        cls.rows = cls.report["runs"]

    def case(self, case="reuse", policy="grounded"):
        return deepcopy(
            next(
                r
                for r in self.rows
                if r["case"] == case and r["policy"] == policy and r["repeat"] == 3
            )
        )

    @patch("pending_lab.model.complete", side_effect=AssertionError("network"))
    def test_all_108_choices_and_counts_replay_locally(self, complete):
        result = build(self.rows)
        self.assertEqual(result, self.report)
        self.assertEqual(len(result["runs"]), 108)
        totals = list(result["scores"]["all"].values())
        self.assertEqual(sum(s["tools"] for s in totals), 132)
        self.assertEqual(sum(s["calls"] for s in totals), 199)
        self.assertEqual(sum(s["tokens"] for s in totals), 45_822)
        complete.assert_not_called()

    def test_missing_or_repeated_record_fails(self):
        for sample in (self.rows[1:], self.rows[:-1] + [self.rows[0]]):
            with self.assertRaises(ValueError):
                check(sample)

    def test_root_ids_and_span_ids_matter(self):
        for key in ("trace", "run"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                check([{**self.rows[0], key: self.rows[1][key]}, *self.rows[1:]])
        item = deepcopy(self.rows[0])
        item["steps"][0]["id"] = item["root"]
        with self.assertRaises(ValueError):
            check([item, *self.rows[1:]])

    def test_counter_cannot_hide_stale_reference(self):
        r = self.case(policy="legacy")
        self.assertFalse(r["valid"])
        self.assertEqual(r["report"]["cause"], "unknown")
        self.assertEqual(r["steps"][-1]["decision"]["cite"], "E1")
        r["valid"] = True
        with self.assertRaisesRegex(ValueError, "valid"):
            replay(r)

    def test_counter_mismatch_fails(self):
        item = deepcopy(self.rows[0])
        item["metrics"]["input"] += 10
        with self.assertRaisesRegex(ValueError, "Counter"):
            check([item, *self.rows[1:]])

    def test_editing_attribution_cannot_replay(self):
        for key in ("args", "result"):
            r = self.case()
            r["steps"][0][key]["uid"] = "pod-c2"
            with self.subTest(field=key), self.assertRaises(ValueError):
                replay(r)

    def test_false_action_space_cannot_replay(self):
        r = self.case()
        r["steps"][1]["allowed"].append("impossible")
        with self.assertRaises(ValueError):
            replay(r)

    def test_unsupported_decision_fails(self):
        for mod in ({"cause": "invented"}, {"cause": "cpu"}, {}):
            r = self.case()
            r["steps"][1]["decision"] = mod
            with self.subTest(choice=mod), self.assertRaises(ValueError):
                replay(r)

    def test_zero_call_case_cannot_fake_an_answer(self):
        r = self.case(case="expired")
        self.assertEqual(r["metrics"]["calls"], 0)
        r["report"]["cause"] = "claim"
        with self.assertRaises(ValueError):
            replay(r)

    def test_bound_can_succeed_as_a_tool_and_fail_the_task(self):
        r = self.case(policy="bound")
        self.assertFalse(r["metrics"]["correct"])
        self.assertEqual(r["metrics"]["errors"], 0)
        replay(r)
