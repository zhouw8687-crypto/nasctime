"""As-of projection, byte-budget, identity and freeze regressions."""

import copy
import json
from pathlib import Path
from random import Random
import tempfile
import unittest

from blind_scenes.channel import ACTION, CLOCK, CONTRACT, DOMAINS, HERE, bill_frames, build_messages, project, validate_model
from blind_scenes.score import check, freeze
from blind_scenes.seal import build


class AsOfTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((HERE / "wiring-fixture.json").read_text())
        self.decision = fixture["decision_ns"]
        self.messages = fixture["messages"]
        self.expected = fixture["model_input"]

    def test_fixture_projection(self):
        self.assertEqual(project(self.decision, self.messages)[0], self.expected)

    def test_absolute_clock_and_order_do_not_change_view(self):
        other = copy.deepcopy(self.messages[::-1])
        for frame in other:
            for key in ("source_ns", "received_ns", "valid_until_ns"):
                frame[key] += 6_129_318_392_785
        self.assertEqual(project(self.decision + 6_129_318_392_785, other)[0], self.expected)

    def test_unreceived_and_future_frames_do_not_change_view(self):
        in_flight = dict(self.messages[-1], source_ns=self.decision - 20_000_000,
                         received_ns=self.decision + 5_000_000,
                         valid_until_ns=self.decision + 40_000_000, state={"future_cap_canary": 1})
        future = dict(in_flight, source_ns=self.decision + 20_000_000)
        self.assertEqual(project(self.decision, self.messages + [in_flight, future])[0], self.expected)

    def test_receipt_tie_and_expiry(self):
        frames = copy.deepcopy(self.messages)
        frames[0]["received_ns"] = self.decision
        self.assertIsNotNone(project(self.decision, frames)[0]["latest"]["ran"])
        self.assertIsNone(project(frames[0]["valid_until_ns"], frames)[0]["latest"]["ran"])

    def test_reject_identity_schedule_future_or_statistics_fields(self):
        for key in ("scenario_id", "seed", "split_group", "phase", "scheduled_stop_ns",
                    "decision_ns", "uptime", "future_capacity", "posthoc_p99", "trace_hash"):
            for scope in ("top", "leaf"):
                view = copy.deepcopy(self.expected)
                attach = view if scope == "top" else view["latest"]["transport"]["state"]["paths"]["direct"]
                attach[key] = 7
                with self.subTest(key=key, scope=scope), self.assertRaises(ValueError):
                    validate_model(view)

    def test_freeze_detects_modified_policy(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            bundle, lock = path / "bundle", path / "lock.json"
            bundle.mkdir()
            module = bundle / "policy.py"
            module.write_text("# frozen content")
            freeze(bundle, lock, "rate_matched")
            check(bundle, lock)
            module.write_text("# different content")
            with self.assertRaises(ValueError):
                check(bundle, lock)

    def test_rate_matched_length_and_future_decoding(self):
        available = {frame["domain"]: frame["state"] for frame in self.messages}
        frames = copy.deepcopy(self.messages)
        frames.append(dict(frames[-1], source_ns=self.decision, received_ns=self.decision + 25_000_000,
                           valid_until_ns=self.decision + 60_000_000))
        decoded = []
        def decode(domain, payload):
            decoded.append(domain)
            return available[domain]
        view, bits = project(self.decision, frames, lambda domain, _: bytes(4), decode)
        self.assertEqual(bits, 3 * 16 * 8)
        self.assertEqual(bill_frames(self.decision, frames, lambda domain, _: bytes(4)), 4 * 16 * 8)
        self.assertEqual(decoded.count("core"), 1)
        frames[-1]["state"] = {"in_flight_canary": 7}
        self.assertEqual(project(self.decision, frames, lambda domain, _: bytes(4), decode)[0], self.expected)
        self.assertEqual(view, self.expected)
        with self.assertRaises(ValueError):
            project(self.decision, frames, lambda domain, _: bytes(5), decode)

    def test_private_generator_uses_distinct_scenario_seeds(self):
        counter = iter(str(i) for i in range(16))
        rows = build(Random(3030), lambda: next(counter))["scenarios"]
        self.assertEqual(len(rows), 16)
        self.assertEqual({r["split"] for r in rows}, {"test"})
        self.assertEqual(len({r["seed"] for r in rows}), 16)
        self.assertTrue(all(r["seed"] >= 100_000 and 420 <= r["source_time_ms"] <= 760 for r in rows))
        self.assertTrue(all(r["evaluation_window_ms"][1] <= 1300 for r in rows))

    def test_measurement_suffix_cannot_change_asof(self):
        events = []
        for i in range(14):
            events.append({"type": "observation", "sim_time_ns": 200_000_000 + i * CLOCK["period_ns"],
                           "ran": {"max_bands": 24, "mac_backlog_bytes": i}, "path_id": "direct",
                           "transport": {path: dict(available=True, egress_bps=10000000, control_queue_bits=i)
                                         for path in ("direct", "detour")},
                           "direct_queue_packets": i, "detour_queue_packets": 0,
                           "core": {"offered_video_packets": i*5, "burst_bytes": 4120},
                           "upf_video_capacity_bps": 800000 if i >= 9 else 3000000})
        t = events[-2]["sim_time_ns"]
        old = build_messages(events, t, clock_epoch=self.decision)
        events[-1] = {"type": "observation", "sim_time_ns": t + CLOCK["period_ns"], "seed": 123}
        self.assertEqual(build_messages(events, t, clock_epoch=self.decision), old)
        self.assertEqual(len(old[1]), 4 * len(DOMAINS))


if __name__ == "__main__":
    unittest.main()
