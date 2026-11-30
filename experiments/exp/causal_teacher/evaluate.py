"""Score frozen decisions against measured pairs, including the actual fallback branch."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np

from semantic_teacher.release import sha, write_json
from .fit import normalized, read_data
from .policy import ACTION_GRID, CONTRACT, COSTS, PREFERENCES, FrozenPredictor, analytical, choose_action, utility

HERE = Path(__file__).parent
TOLERANCE = CONTRACT["tolerance"]


def confusion(value, measured):
    if measured:
        return "tp" if value else "false_infeasible"
    return "false_feasible" if value else "tn"


def compare(outcome, reference):
    if outcome["feasible"] != reference["feasible"]:
        return "gain" if outcome["feasible"] else "loss"
    if not outcome["feasible"]:
        return "both_infeasible"
    signs = (("control_on_time", 1), ("video_bits", 1), ("video_on_time", 1), ("competitor_bits", 1),
             *((key, -1) for key in sorted(COSTS)))
    differences = [sign * (outcome[key] - reference[key]) for key, sign in signs]
    if not any(differences):
        return "equivalent"
    if min(differences) >= 0:
        return "gain"
    if max(differences) <= 0:
        return "loss"
    return "tradeoff"


def score_request(row, outcomes, estimates, preference):
    model_input = row["model_input"]
    choice = choose_action(model_input, estimates, preference)
    selected = outcomes[choice["action_id"]]
    feasible = [key for key, result in outcomes.items() if result["feasible"]]
    scores = {key: utility(normalized(outcomes[key]), preference) for key in feasible}
    best = max(feasible, key=scores.get) if feasible else None
    true_feasible = bool(feasible)
    matched = Counter()
    if estimates is not None:
        if set(estimates) != set(ACTION_GRID):
            raise ValueError("predictions do not cover the same candidate grid")
        matched.update(confusion(bool(estimates[key]["feasible"]), outcomes[key]["feasible"]) for key in outcomes)
    else:
        matched["unscored"] = len(outcomes)
        matched["unscored_real_infeasible"] = len(outcomes) - len(feasible)

    chosen_score = scores.get(choice["action_id"])
    return {
        "request_id": row["request_id"], "split_group": row["split_group"],
        "preference": preference, "confusion": dict(matched),
        **choice, "selected_feasible": selected["feasible"], "selected_outcome": selected,
        "actual_empty_set": not true_feasible, "predicted_empty_set": estimates is not None and
            choice["fallback_reason"] == "no_predicted_feasible_candidate",
        "false_empty_set": true_feasible and estimates is not None and
            choice["fallback_reason"] == "no_predicted_feasible_candidate",
        "true_empty_fallback": not true_feasible and choice["fallback_reason"] is not None,
        "fallback_feasible": selected["feasible"] if choice["fallback_reason"] else None,
        "oracle_action_id": best, "utility": chosen_score,
        "regret": (max(scores.values()) - chosen_score) if chosen_score is not None else None,
        "relation_to_preference_optimum": compare(selected, outcomes[best]) if best else "teacher_empty",
    }


def rate(a, n):
    return a / n if n else None


def summarize(rows):
    confusion_counts = Counter()
    for row in rows:
        confusion_counts.update(row["confusion"])
    regrets = [row["regret"] for row in rows if row["regret"] is not None]
    fallbacks = [row for row in rows if row["fallback_reason"]]
    real_infeasible = sum(confusion_counts[k] for k in ("tn", "false_feasible", "unscored_real_infeasible"))
    return {
        "requests": len(rows), "confusion": dict(confusion_counts),
        "real_infeasible": real_infeasible, "false_feasible": confusion_counts["false_feasible"],
        "false_feasible_over_real_infeasible": rate(confusion_counts["false_feasible"], real_infeasible),
        "false_feasible_over_predicted_feasible": rate(confusion_counts["false_feasible"],
            confusion_counts["false_feasible"] + confusion_counts["tp"]),
        "false_infeasible": confusion_counts["false_infeasible"],
        "final_violations": sum(not row["selected_feasible"] for row in rows),
        "actual_empty_set": sum(row["actual_empty_set"] for row in rows),
        "predicted_empty_set": sum(row["predicted_empty_set"] for row in rows),
        "false_empty_set": sum(row["false_empty_set"] for row in rows),
        "true_empty_fallback": sum(row["true_empty_fallback"] for row in rows),
        "fallback_reasons": Counter(row["fallback_reason"] for row in fallbacks),
        "fallback_feasible": sum(row["fallback_feasible"] is True for row in fallbacks),
        "fallback_violations": sum(row["fallback_feasible"] is False for row in fallbacks),
        "fallback_outcome_mean": outcome_mean(fallbacks),
        "valid_utility_choices": len(regrets), "mean_regret": float(np.mean(regrets)) if regrets else None,
        "zero_regret": sum(value <= TOLERANCE["tie_abs_tolerance"] for value in regrets),
        "relation_to_preference_optimum": Counter(row["relation_to_preference_optimum"] for row in rows),
        "chosen_outcome_mean": outcome_mean(rows),
    }


def outcome_mean(rows):
    fields = ("video_bits", "video_on_time", "competitor_bits", "ran_blocks", "branch_bit_hops")
    return {field: float(np.mean([row["selected_outcome"][field] for row in rows])) for field in fields} if rows else None


def paired_noninferiority(full, challenger):
    if [row["request_id"] for row in full] != [row["request_id"] for row in challenger]:
        raise ValueError("paired methods received different cases")
    groups = defaultdict(list)
    added = prevented = 0
    for exact, other in zip(full, challenger, strict=True):
        added += exact["selected_feasible"] and not other["selected_feasible"]
        prevented += other["selected_feasible"] and not exact["selected_feasible"]
        if exact["utility"] is not None and other["utility"] is not None:
            groups[exact["split_group"]].append(exact["utility"] - other["utility"])
    pairs = sum(map(len, groups.values()))
    minimum = TOLERANCE["minimum_paired_groups"]
    upper = None
    if len(groups) >= minimum:
        blocks = list(groups.values())
        rng = np.random.default_rng(TOLERANCE["bootstrap_seed"])
        sampled = rng.integers(len(blocks), size=(TOLERANCE["bootstrap_repetitions"], len(blocks)))
        sums = np.array([sum(block) for block in blocks])
        counts = np.array(list(map(len, blocks)))
        upper = float(np.quantile(sums[sampled].sum(axis=1) / counts[sampled].sum(axis=1), .95))
    margin = TOLERANCE["utility_margin"]
    return {"paired_requests": pairs, "paired_trajectory_groups": len(groups),
            "added_violations": added, "prevented_violations": prevented,
            "mean_full_minus_method": (sum(map(sum, groups.values())) / pairs) if pairs else None,
            "one_sided_95pct_upper": upper, "margin": margin,
            "noninferior": upper <= margin and added == 0 if upper is not None else None}


def evaluate(pairs, methods):
    details = {}
    for name, method in methods.items():
        per_preference = {key: [] for key in PREFERENCES}
        for row, outcomes in pairs:
            estimates = method(row["model_input"])
            for pref in per_preference:
                per_preference[pref].append(score_request(row, outcomes, estimates, pref))
        details[name] = per_preference
    summaries = {name: {pref: summarize(rows) for pref, rows in values.items()}
                 for name, values in details.items()}
    comparisons = {name: {pref: paired_noninferiority(details["full_causal"][pref], rows)
                          for pref, rows in values.items()}
                   for name, values in details.items() if name != "full_causal"}
    return summaries, comparisons, details


def load_frozen(model_dir):
    manifest = json.loads((model_dir / "freeze.json").read_text())
    weights = model_dir / "model.npz"
    if manifest["model_sha256"] != sha(weights):
        raise ValueError("frozen model mismatch")
    for name, digest in manifest["source_sha256"].items():
        if sha(HERE / name) != digest:
            raise ValueError(f"frozen code mismatch: {name}")
    return FrozenPredictor(weights)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("regression", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    frozen = load_frozen(args.frozen)
    pairs = read_data(args.regression, {"regression"})["regression"]
    scores, comparisons, details = evaluate(pairs, {"full_causal": frozen.predict, "analytical_gcc": analytical})
    args.out.mkdir(exist_ok=False)
    write_json(args.out / "metrics.json", {"dataset_kind": "old_holdout_regression_only", "methods": scores,
                                           "comparisons_vs_full": comparisons})
    write_json(args.out / "details.json", details)


if __name__ == "__main__":
    main()
