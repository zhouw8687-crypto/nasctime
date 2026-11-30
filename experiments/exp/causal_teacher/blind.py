"""Package a frozen controller and calculate blind aggregate metrics after decision freeze."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import secrets
import shutil

from counterfactual_teacher.measure import read_jsonl
from semantic_teacher.release import sha, write_json
from .evaluate import load_frozen, paired_noninferiority, score_request, summarize
from .export import normalized_outcome
from .policy import ACTION_GRID, CONTRACT, PREFERENCES, analytical, choose_action


def bundle(model_dir, output):
    load_frozen(model_dir)
    output.mkdir(exist_ok=False)
    for name in ("model.npz", "freeze.json"):
        shutil.copyfile(model_dir / name, output / name)
    shutil.copyfile(Path(__file__).with_name("broker_plugin.py"), output / "policy.py")


def score_private(frozen_dir, lock, audit, output):
    from blind_scenes.score import check

    check(frozen_dir, lock)
    model = load_frozen(frozen_dir)
    release = json.loads((audit / "manifest.json").read_text())
    if release["kind"] != "blind_private":
        raise ValueError("expected independent blind evidence")
    traces = read_jsonl(audit / "traces.jsonl")
    secrets.SystemRandom().shuffle(traces)
    predictions = {}
    requests = {}
    for trace in traces:
        key = trace["request_token"]
        view = trace["model_input"]
        requests[key] = {"request_id": key, "split_group": key, "model_input": view}
        predictions[key] = {"full_causal": model.predict(view), "analytical_gcc": analytical(view)}
    check(frozen_dir, lock)
    # Selection is computed for every request before the evaluator reads branch outcomes.
    selections = {
        key: {(name, pref): choose_action(requests[key]["model_input"], method, pref)
              for name, method in results.items() for pref in PREFERENCES}
        for key, results in predictions.items()
    }
    if len(requests) != len(traces):
        raise ValueError("duplicate blind request token")
    labels = {row["request_token"]: row["outcomes"] for row in read_jsonl(audit / "outcomes.jsonl")}
    if set(labels) != set(requests):
        raise ValueError("blind traces and outcomes cannot be joined")
    reports = defaultdict(lambda: defaultdict(list))
    for key, row in requests.items():
        if set(labels[key]) != set(ACTION_GRID):
            raise ValueError("blind action set differs from development")
        # Scene broker already verified each sealed pair before generating this private export.
        raw = {name: {**value, "prefix_state_sha256": None, "source_trace_sha256": None}
               for name, value in labels[key].items()}
        outcomes = {name: normalized_outcome(value) for name, value in raw.items()}
        for method, result in predictions[key].items():
            for pref in PREFERENCES:
                scored = score_request(row, outcomes, result, pref)
                chosen = (scored["action_id"], scored["fallback_reason"])
                fixed = selections[key][method, pref]
                if chosen != (fixed["action_id"], fixed["fallback_reason"]):
                    raise ValueError("post-label decision changed")
                reports[method][pref].append(scored)
    stats = {method: {pref: summarize(rows) for pref, rows in values.items()} for method, values in reports.items()}
    comparisons = {pref: paired_noninferiority(reports["full_causal"][pref], reports["analytical_gcc"][pref])
                   for pref in PREFERENCES}
    write_json(output, {
        "kind": "independent_blind_aggregate", "version": CONTRACT["version"],
        "policy_lock_sha256": sha(lock), "weights_sha256": sha(frozen_dir / "model.npz"),
        "methods": stats, "analytical_vs_full": comparisons,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    package = sub.add_parser("bundle")
    package.add_argument("model", type=Path)
    package.add_argument("output", type=Path)
    score = sub.add_parser("score")
    score.add_argument("frozen_dir", type=Path)
    score.add_argument("lock", type=Path)
    score.add_argument("audit", type=Path)
    score.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "bundle":
        bundle(args.model, args.output)
    else:
        score_private(args.frozen_dir, args.lock, args.audit, args.output)


if __name__ == "__main__":
    main()
