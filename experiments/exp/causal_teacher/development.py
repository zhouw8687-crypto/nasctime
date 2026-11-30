"""Pin a 500 ms development/regression matrix from previously verified workloads."""

import argparse
import json
from pathlib import Path

from semantic_teacher.release import SEED_SPLIT

MS = 1_000_000


def aligned(row):
    start = row["source_time_ms"]
    window = [start, start + 500]
    return {**row, "evaluation_window_ms": window, "local_evaluation_window_ms": [start, start + 100],
            "action_hold_ms": 500, "valid_until_ms": start + 60, "source_time_ns": start * MS,
            "valid_until_ns": (start + 60) * MS,
            "teacher_split_group": row.get("teacher_split_group", row["split_group"])}


def previous_ladder():
    for dscp, gap, family, seeds in (
        (34, "500us", "ladder", range(5)),
        (46, "850us", "priority-near", range(5, 10)),
        (46, "750us", "priority-over", range(5)),
    ):
        for seed in seeds:
            for point in (280, 400, 440, 640, 780):
                scene = f"causal-{family}-{point}"
                group = f"legacy-pf-seed-{seed}"
                yield aligned({
                    "scenario_id": scene, "scenario_family": family,
                    "split": SEED_SPLIT[seed], "split_group": f"{scene}/seed-{seed}",
                    "teacher_split_group": group, "seed": seed, "config": "SemanticScenariosPF",
                    "source_time_ms": point,
                    "ini_overrides": {
                        "*.NE1.app[0].startTime": "400ms", "*.NE1.app[0].stopTime": "900ms",
                        "*.NE1.app[0].sendInterval": gap, "*.NE1.app[0].dscp": str(dscp),
                        "*.gnb1.app[0].startTime": "400ms", "*.gnb1.app[0].stopTime": "900ms",
                        "*.gnb1.app[0].sendInterval": "400us",
                    },
                    "preference_ids": ["deadline_video", "resource_economy"],
                })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.old_manifest.read_text())
    manifest["release"] = "teacher-causal-development-v2"
    manifest["scenarios"] = [aligned(row) for row in manifest["scenarios"] if row["split"] != "discovery"]
    manifest["scenarios"] += list(previous_ladder())
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(manifest, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
