"""Train and freeze the NumPy causal consequence model using development groups only."""

import argparse
import json
from pathlib import Path

import numpy as np

from counterfactual_teacher.measure import read_jsonl
from semantic_teacher.release import sha, write_json
from .policy import ACTION_GRID, CONTRACT, FEATURE_NAMES, SCALES, candidate_features, clip_outputs, design, executable, freshness

HERE = Path(__file__).parent
ALPHAS = (.05, .5, 5., 50.)
THRESHOLDS = (.35, .50, .65, .80, .90)


def read_data(path, allowed):
    manifest = json.loads((path / "manifest.json").read_text())
    if manifest["contract_sha256"] != sha(HERE / "contract-v2.json"):
        raise ValueError("wrong causal contract")
    for name, expected in manifest["files"].items():
        if sha(path / name) != expected:
            raise ValueError(f"data hash changed: {name}")
    inputs = read_jsonl(path / "inputs.jsonl")
    by_request = {row["request_id"]: row["outcomes"] for row in read_jsonl(path / "labels.jsonl")}
    if len(inputs) != len(by_request) or len({row["request_id"] for row in inputs}) != len(inputs):
        raise ValueError("broken request/label join")
    result = {}
    for row in inputs:
        split = row["split"]
        if split not in allowed or split != manifest["split_groups"][row["split_group"]]:
            raise ValueError("unapproved or inconsistent trajectory split")
        result.setdefault(split, []).append((row, by_request[row["request_id"]]))
    return result


def normalized(outcome):
    return {name: outcome[name] / (5 * scale) for name, scale in SCALES.items()}


def target(outcome):
    return (outcome["control_on_time"] / outcome["control_sent"], *normalized(outcome).values(), outcome["feasible"])


def arrays(pairs):
    features, labels, executable_mask = [], [], []
    for row, outcome in pairs:
        model_input = row["model_input"]
        if not freshness(model_input):
            continue
        for name, action in ACTION_GRID.items():
            features.append(candidate_features(model_input, action))
            labels.append(target(outcome[name]))
            executable_mask.append(executable(model_input, action))
    if not features:
        raise ValueError("empty usable training or validation data")
    return np.asarray(features), np.asarray(labels), np.asarray(executable_mask, dtype=bool)


def tune(train, validation):
    x, y, _ = arrays(train)
    vx, vy, physical = arrays(validation)
    mean, scale = x.mean(axis=0), np.maximum(x.std(axis=0), .08)
    basis = design(x, mean, scale)
    valid = design(vx, mean, scale)
    gram, rhs = basis.T @ basis, basis.T @ y
    regularize = np.eye(gram.shape[0])
    regularize[0, 0] = 0
    tried = []
    for alpha in ALPHAS:
        beta = np.linalg.solve(gram + alpha * regularize, rhs)
        pred = clip_outputs(valid @ beta)
        truth = vy[:, -1] >= .5
        mae = float(np.abs(pred[:, :-1] - vy[:, :-1]).mean())
        for threshold in THRESHOLDS:
            predicted = (pred[:, -1] >= threshold) & physical
            false_feasible = int((~truth & predicted).sum())
            false_infeasible = int((truth & ~predicted).sum())
            key = (4 * false_feasible + false_infeasible, mae, -threshold, alpha)
            tried.append((key, alpha, threshold, beta, false_feasible, false_infeasible))
    _, alpha, threshold, beta, fp, fn = min(tried, key=lambda record: record[0])
    return dict(version=CONTRACT["version"], feature_names=FEATURE_NAMES,
                mean=mean, scale=scale, beta=beta, alpha=alpha, threshold=threshold), (fp, fn)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    partitions = read_data(args.development, {"train", "validation"})
    model, (fp, fn) = tune(partitions["train"], partitions["validation"])
    args.output.mkdir(exist_ok=False, parents=True)
    weights = args.output / "model.npz"
    np.savez(weights, **model)
    frozen_files = ["contract-v2.json", "policy.py", "fit.py", "evaluate.py"]
    write_json(args.output / "freeze.json", {
        "version": CONTRACT["version"], "model_sha256": sha(weights), "alpha": model["alpha"],
        "threshold": model["threshold"], "development_sha256": sha(args.development / "manifest.json"),
        "source_sha256": {name: sha(HERE / name) for name in frozen_files},
        "validation_false_feasible": fp, "validation_false_infeasible": fn,
        "usage": "full, compressed, delayed and live comparisons must share this checkpoint",
        "training": {split: len(rows) for split, rows in partitions.items()},
        "labels_seen": ["train", "validation"],
    })


if __name__ == "__main__":
    main()
