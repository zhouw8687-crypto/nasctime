import unittest

from .evaluate import paired_noninferiority, score_request
from .export import latest_asof
from .policy import ACTION_GRID, ASOF, TTL, choose_action, freshness


def fixture():
    row = {"request_id": "opaque", "split_group": "group",
           "model_input": {"active_action": ASOF["initial_action"], "intent": ASOF["intent"],
                           "latest": {name: None for name in ("ran", "transport", "core")}}}
    base = {"control_on_time": 100, "video_bits": 0, "video_on_time": 0, "competitor_bits": 0,
            "ran_blocks": 0, "branch_bit_hops": 0, "feasible": True}
    return row, {key: dict(base) for key in ACTION_GRID}


class AsOf(unittest.TestCase):
    def test_arrival_inclusive_expiry_exclusive(self):
        source = 40_000_000
        early = {"domain": "ran", "source_ns": source, "received_ns": source + 5_000_000,
                 "valid_until_ns": source + TTL, "state": {"max_bands": 24, "mac_backlog_bytes": 2}}
        later = {**early, "source_ns": source + 20_000_000, "received_ns": source + 25_000_000,
                 "valid_until_ns": source + TTL + 20_000_000}
        self.assertIsNone(latest_asof([early], source + 4_999_999)["ran"])
        self.assertEqual(latest_asof([later, early], source + 5_000_000)["ran"]["age_ns"], 5_000_000)
        self.assertIsNone(latest_asof([early], source + TTL)["ran"])

    def test_predictor_refuses_hidden_clock_and_metadata(self):
        row, _ = fixture()
        with self.assertRaises(ValueError):
            freshness({**row["model_input"], "scenario_id": "leaked"})


class Outcomes(unittest.TestCase):
    def test_false_empty_has_measured_safe_or_unsafe_fallback(self):
        row, outcomes = fixture()
        all_rejected = {name: {"feasible": False} for name in ACTION_GRID}
        good = score_request(row, outcomes, all_rejected, "balanced")
        self.assertTrue(good["false_empty_set"])
        self.assertTrue(good["fallback_feasible"])
        outcomes["direct-4-3m"]["feasible"] = False
        bad = score_request(row, outcomes, all_rejected, "balanced")
        self.assertTrue(bad["false_empty_set"])
        self.assertFalse(bad["fallback_feasible"])

    def test_teacher_empty_is_distinct_from_false_empty_and_missing_report(self):
        row, outcomes = fixture()
        for outcome in outcomes.values():
            outcome["feasible"] = False
        result = score_request(row, outcomes, None, "balanced")
        self.assertTrue(result["actual_empty_set"])
        self.assertFalse(result["false_empty_set"])
        self.assertTrue(result["true_empty_fallback"])
        self.assertEqual(result["fallback_reason"], "missing_or_expired_report")
        self.assertEqual(result["confusion"]["unscored_real_infeasible"], 8)
        self.assertEqual(choose_action(row["model_input"], None)["action_id"], "direct-4-3m")

    def test_noninferiority_does_not_hide_an_added_sla_violation(self):
        full = [{"request_id": str(i), "split_group": str(i), "selected_feasible": True, "utility": .5}
                for i in range(6)]
        challenger = [dict(row) for row in full]
        challenger[-1].update(selected_feasible=False, utility=None)
        report = paired_noninferiority(full, challenger)
        self.assertEqual(report["one_sided_95pct_upper"], 0)
        self.assertEqual(report["added_violations"], 1)
        self.assertFalse(report["noninferior"])
