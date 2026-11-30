"""Publish separate as-of model inputs and measured 500 ms labels from paired runs."""

import argparse
from collections import Counter
import json
from pathlib import Path

from counterfactual_teacher.measure import actuators, digest, read_jsonl
from semantic_teacher.release import sha, write_json
from .policy import ACTION_GRID, ASOF, CONTRACT, DELAYS, DOMAINS, PERIOD, TTL, WINDOW

CONTRACT_PATH = Path(__file__).with_name("contract-v2.json")


def latest_asof(messages, decision_ns):
    selected = {domain: None for domain in DOMAINS}
    for frame in messages:
        source = frame["source_ns"]
        arrival = frame["received_ns"]
        expiry = frame["valid_until_ns"]
        if not source <= arrival or expiry != source + TTL:
            raise ValueError("invalid report clock")
        domain = frame["domain"]
        if arrival <= decision_ns < expiry and (
            selected[domain] is None or decision_ns - source < selected[domain]["age_ns"]
        ):
            selected[domain] = {"age_ns": decision_ns - source, "state": frame["state"]}
    return selected


def prefix_for(directory, scene, now):
    prefix = None
    for action in ACTION_GRID:
        path = directory / f'{scene["scenario_id"]}-{scene["seed"]}-{action}' / "routes.jsonl"
        raw = read_jsonl(path)
        causal = [event for event in raw if event["sim_time_ns"] < now or
                  (event["sim_time_ns"] == now and event["type"] == "observation")]
        if prefix is None:
            prefix = causal
        if prefix != causal:
            raise ValueError(f"prefix differs in {path}")
        ack, = (event for event in raw if event["sim_time_ns"] == now and event["type"] == "ack")
        if actuators(ack) != actuators(ACTION_GRID[action]) or ack["status"] not in ("applied", "unchanged"):
            raise ValueError(f"bad action readback in {path}")
    return [event for event in prefix if event["type"] == "observation"]


def messages_for(prefix, decision_ns):
    observations = {obs["sim_time_ns"]: obs for obs in prefix}
    messages = []
    for source in range(decision_ns - 3 * PERIOD, decision_ns + 1, PERIOD):
        obs = observations[source]
        prior = observations[source - 5 * PERIOD]
        packets = obs["core"]["offered_video_packets"] - prior["core"]["offered_video_packets"]
        if packets < 0:
            raise ValueError("UPF offered counter regressed")
        fields = {
            "ran": {key: obs["ran"][key] for key in ("max_bands", "mac_backlog_bytes")},
            "transport": {"current_path": obs["path_id"], "paths": {
                path: {"available": obs["transport"][path]["available"],
                       "queued_packets": obs[f"{path}_queue_packets"],
                       "control_queue_bits": obs["transport"][path]["control_queue_bits"],
                       "bottleneck_bps": obs["transport"][path]["egress_bps"]}
                for path in ("direct", "detour")}},
            "core": {"offered_video_bps": packets * 80_000, "burst_bytes": obs["core"]["burst_bytes"],
                     "max_ip_rate_bps": obs["upf_video_capacity_bps"]},
        }
        for domain in DOMAINS:
            messages.append({"domain": domain, "source_ns": source, "received_ns": source + DELAYS[domain],
                             "valid_until_ns": source + TTL, "frame_bytes": 16, "state": fields[domain]})
    return messages


def normalized_outcome(row):
    control = row["flows"]["control"]
    video = row["flows"]["video"]
    competitor = row["flows"].get("radio_competitor", {})
    resource = row["cell_rb_slots"] == row["ue0_rb_slots"] + row["ue1_rb_slots"]
    measured = int(control["on_time_20ms"]) * 100 >= int(control["sent"]) * 99
    if not control["sent"] or measured != row["sla_feasible"]:
        raise ValueError("SLA label disagreement")
    return {
        "control_on_time": control["on_time_20ms"], "control_sent": control["sent"],
        "feasible": measured and resource, "resources_ok": resource,
        "video_bits": video["payload_bits"], "video_on_time": video["on_time_20ms"],
        "competitor_bits": competitor.get("payload_bits", 0),
        "ran_blocks": row["cell_rb_slots"], "branch_bit_hops": row["n3_ip_bit_hops"],
        "prefix_sha256": row["prefix_state_sha256"], "source_traffic_sha256": row["source_trace_sha256"],
    }


def prepare(directories, stage, selection):
    stage.mkdir(parents=True, exist_ok=False)
    counts = Counter()
    membership = {}
    input_path, labels_path = (stage / name for name in ("inputs.jsonl", "labels.jsonl"))
    with input_path.open("x", encoding="utf-8") as features, labels_path.open("x", encoding="utf-8") as labels:
        for directory, case in ((root, case) for root in directories
                                for case in read_jsonl(root / "paired.jsonl")):
            source_split = case["split"]
            if source_split not in selection:
                raise ValueError(f"unexpected source split {source_split}")
            split = "regression" if source_split == "test" else source_split
            group = case.get("teacher_split_group", case["split_group"])
            if membership.setdefault(group, split) != split:
                raise ValueError(f"trajectory crosses partitions: {group}")
            now = case["source_time_ms"] * 1_000_000
            # Report cadence starts at 200 ms and core estimation needs a trailing 100 ms.
            if now < 360_000_000:
                counts[f"{split}_warmup_excluded"] += 1
                continue
            start, end = (time * 1_000_000 for time in case["evaluation_window_ms"])
            if start != now or end - start != WINDOW or case["action_hold_ms"] * 1_000_000 != WINDOW:
                raise ValueError("candidate effects must have the same 500 ms window")
            if set(case["outcomes"]) != set(ACTION_GRID):
                raise ValueError("unpaired candidate")
            prefix = prefix_for(directory, case, now)
            messages = messages_for(prefix, now)
            model_input = {"active_action": actuators(prefix[-1]), "intent": ASOF["intent"],
                           "latest": latest_asof(messages, now)}
            audit = {
                "request_id": digest([case["scenario_id"], case["seed"], now])[:24],
                "scenario_id": case["scenario_id"], "split_group": group, "seed": case["seed"], "split": split,
                "decision_ns": now, "window_ns": [start, end], "drain_ns": ASOF["window"]["drain_ns"],
            }
            result = {key: normalized_outcome(branch) for key, branch in case["outcomes"].items()}
            if any(len({item[key] for item in result.values()}) != 1
                   for key in ("prefix_sha256", "source_traffic_sha256")):
                raise ValueError("teacher action prefix or source traffic disagrees")
            print(json.dumps({**audit, "model_input": model_input, "messages": messages}, allow_nan=False), file=features)
            print(json.dumps({"request_id": audit["request_id"], "outcomes": result}, allow_nan=False), file=labels)
            counts[f"{split}_groups"] += 1
            counts[f"{split}_infeasible"] += sum(not item["feasible"] for item in result.values())

    write_json(stage / "manifest.json", {
        "version": CONTRACT["version"], "contract_sha256": sha(CONTRACT_PATH),
        "files": {p.name: sha(p) for p in (input_path, labels_path)}, "counts": dict(counts),
        "split_groups": membership, "source_manifest_sha256": {str(directory): sha(directory / "input-manifest.json")
                                                      for directory in directories},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--regression", action="store_true")
    parser.add_argument("--add", type=Path, action="append", default=[])
    args = parser.parse_args()
    prepare([args.directory, *args.add], args.output, {"test"} if args.regression else {"train", "validation"})


if __name__ == "__main__":
    main()
