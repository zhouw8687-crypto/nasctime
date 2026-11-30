"""Development-only fallback fault injection with measured held-action outcomes."""

import argparse
from copy import deepcopy
from pathlib import Path

from semantic_teacher.release import write_json
from .evaluate import load_frozen, score_request
from .fit import read_data
from .policy import ACTION_GRID


def diagnose(model, rows):
    with_no_action = next((pair for pair in rows if not any(x["feasible"] for x in pair[1].values())), None)
    with_safe_hold = next((pair for pair in rows if pair[1]["direct-4-3m"]["feasible"]), None)
    if with_no_action is None or with_safe_hold is None:
        raise ValueError("development requires both measured cases")
    diagnostics = {}
    for label, (row, outcomes) in (("true_empty", with_no_action), ("feasible_hold", with_safe_hold)):
        prefix = deepcopy(row)
        prefix["model_input"]["latest"]["transport"] = None
        for mode, view, prediction in (
            ("original", row, model.predict(row["model_input"])),
            ("transport_report_missing", prefix, model.predict(prefix["model_input"])),
            ("candidate_filter_fault", row, {key: {"feasible": False} for key in ACTION_GRID}),
        ):
            report = score_request(view, outcomes, prediction, "balanced")
            report["scenario_id"] = row["scenario_id"]
            diagnostics[f"{label}/{mode}"] = report
    return {"dataset_kind": "development_fault_injection", "diagnostics": diagnostics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("development", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = read_data(args.development, {"train", "validation"})["validation"]
    write_json(args.output, diagnose(load_frozen(args.model), rows))


if __name__ == "__main__":
    main()
