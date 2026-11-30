"""Export audited report traces and development outcomes as separate files."""

import argparse
import json
from pathlib import Path
import secrets

from blind_scenes.channel import CONTRACT, build_messages, project


def read_jsonl(path):
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file]


OUTCOME_FIELDS = (
    "sla_feasible", "flows", "local_control_100ms", "cell_rb_slots", "ue0_rb_slots",
    "ue1_rb_slots", "n3_ip_bit_hops", "n6_offered_video_packets",
    "n6_admitted_video_packets", "n6_dropped_video_packets",
    "left_queue1_peak_packets", "left_queue2_peak_packets", "left_tail_video", "detour_tail_video",
    "video_on_time_20ms_payload_bits",
)


def export(results, out, *, private=False):
    out.mkdir(mode=0o700 if private else 0o755)
    groups = read_jsonl(results / "paired.jsonl")
    if not groups or any((row["split"] == "test") != private for row in groups):
        raise ValueError("Blind and development views must be exported separately")
    metadata = {"schema_version": CONTRACT["schema_version"], "groups": len(groups),
                "kind": "blind_private" if private else "development",
                "envelope": "audit only; designated model_input is the exact causal projection",
                "frame_bytes": "wire budget; exact physical state in this trace is pre-encoding"}
    with (out / "traces.jsonl").open("x", encoding="utf-8") as traces, \
            (out / "outcomes.jsonl").open("x", encoding="utf-8") as labels:
        for row in groups:
            raw = results / f'{row["scenario_id"]}-{row["seed"]}-direct-4-3m' / "routes.jsonl"
            decision, messages = build_messages(read_jsonl(raw), row["source_time_ns"])
            view, _ = project(decision, messages)
            token = secrets.token_hex(16)
            trace = {"request_token": token, "decision_ns": decision, "messages": messages, "model_input": view}
            if not private:
                trace["split"] = row["split"]
            traces.write(json.dumps(trace, separators=(",", ":")) + "\n")
            labels.write(json.dumps({"request_token": token, "split": row["split"],
                                     "outcomes": {key: {field: branch[field] for field in OUTCOME_FIELDS}
                                                  for key, branch in row["outcomes"].items()}}, separators=(",", ":")) + "\n")
    (out / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    export(args.results, args.out)


if __name__ == "__main__":
    main()
