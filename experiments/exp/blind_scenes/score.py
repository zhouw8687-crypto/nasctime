"""Evaluate a frozen controller against paired, measured action outcomes."""

import argparse
import copy
import hashlib
import importlib.util
from itertools import product
import json
from pathlib import Path
import secrets
import sys

from blind_scenes.channel import ACTION, CLOCK, CONTRACT, FRAME_BYTES, bill_frames, project
from blind_scenes.export import read_jsonl


METHODS = ("rate_matched", "exact_reference")
TEACHER_PREFERENCES = {
    "balanced": (.4, .2, .2, .1, .1),
    "shared_radio": (.25, .1, .45, .15, .05),
    "video_first": (.45, .35, .05, .05, .1),
}
SCALES = (200000, 25, 2400000, 2000, 2000000)
PREFERENCES = (*TEACHER_PREFERENCES, "deadline_video", "resource_economy")


def hashes(bundle):
    files = {}
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink():
            raise ValueError("Frozen bundles cannot contain symbolic links")
        if path.is_file():
            with path.open("rb") as file:
                files[str(path.relative_to(bundle))] = hashlib.file_digest(file, "sha256").hexdigest()
    if "policy.py" not in files:
        raise ValueError("Bundle is missing policy.py")
    return files


def freeze(bundle, manifest, mode):
    if manifest.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("Place the freeze manifest outside the policy bundle")
    with manifest.open("x") as file:
        json.dump(dict(schema="blind-frozen-policy/1", mode=mode, files=hashes(bundle)), file,
                  indent=2, sort_keys=True)
        file.write("\n")


def check(bundle, manifest):
    record = json.loads(manifest.read_text())
    if record["schema"] != "blind-frozen-policy/1" or record["mode"] not in METHODS:
        raise ValueError("Unknown frozen policy format")
    if hashes(bundle) != record["files"]:
        raise ValueError("Frozen policy changed")
    return record


def load_policy(bundle):
    spec = importlib.util.spec_from_file_location("frozen_blind_candidate", bundle / "policy.py")
    module = importlib.util.module_from_spec(spec)
    # Bundled siblings may be imported, external datasets and labels are not
    # supplied to the plugin. The operator must trust or sandbox the code.
    sys.path.insert(0, str(bundle))
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
        return module.make_policy()
    finally:
        sys.dont_write_bytecode = old
        sys.path.pop(0)


def action_id(action):
    return f'{action["path_id"]}-{action["ran_bands"]}-{action["upf_video_rate_bps"] // 1_000_000}m'


def utility(branch, preference):
    video = branch["flows"]["video"]
    competitor = branch["flows"].get("radio_competitor", {})
    if preference in TEACHER_PREFERENCES:
        values = (video["payload_bits"], video["on_time_20ms"], competitor.get("payload_bits", 0),
                  -branch["cell_rb_slots"], -branch["n3_ip_bit_hops"])
        return sum(w * v / (5 * s) for w, v, s in zip(TEACHER_PREFERENCES[preference], values, SCALES))
    video_term = video["on_time_20ms_payload_bits"] / 2_000_000
    branch_term = branch["n3_ip_bit_hops"] / 4_000_000
    ran_term = branch["cell_rb_slots"] / 10_000
    if preference == "deadline_video":
        return video_term - .05 * branch_term - .03 * ran_term
    if preference == "resource_economy":
        return .15 * video_term - branch_term - .2 * ran_term
    raise ValueError("Unknown preference")


def score(data, out, bundle, frozen, preferences, *, require_blind=False):
    record = check(bundle, frozen)
    metadata = json.loads((data / "manifest.json").read_text())
    if require_blind and metadata["kind"] != "blind_private":
        raise ValueError("Expected a private blind export")
    traces = read_jsonl(data / "traces.jsonl")
    secrets.SystemRandom().shuffle(traces)
    policy = load_policy(bundle)
    codec = load_policy(bundle)
    rate_matched = record["mode"] == "rate_matched"
    axes = CONTRACT["action_axes"]
    grid = {action_id(dict(zip(axes, values))) for values in product(*axes.values())}
    choices = []
    with (out / "message-audit.jsonl").open("x") as audit:
        for trace in traces:
            view, _ = project(trace["decision_ns"], trace["messages"],
                              codec.encode if rate_matched else None,
                              codec.decode if rate_matched else None)
            opaque = trace["request_token"]
            for message in trace["messages"]:
                audit.write(json.dumps({
                    "request_token": opaque, "decision_ns": trace["decision_ns"],
                    **{key: message[key] for key in ("domain", "source_ns", "received_ns", "valid_until_ns")},
                    "serialized_application_bytes": FRAME_BYTES if rate_matched else None,
                }) + "\n")
            for pref in preferences:
                selected = None
                if all(report is not None for report in view["latest"].values()):
                    selected = policy.select(copy.deepcopy(view), pref)
                if selected is not None and (not isinstance(selected, str) or selected not in grid):
                    raise ValueError("Controller requested an action outside the common grid")
                choices.append((opaque, pref, selected or action_id(ACTION), selected is None))
    if rate_matched:
        accounting_codec = load_policy(bundle)
        for trace in traces:
            if bill_frames(trace["decision_ns"], trace["messages"], accounting_codec.encode) != 4 * CLOCK["bits_per_tick"]:
                raise ValueError("Unexpected number of serialized report bits")
    check(bundle, frozen)

    # Outcome records are opened after every decision has been frozen.
    labels = {r["request_token"]: r["outcomes"] for r in read_jsonl(data / "outcomes.jsonl")}
    if len(labels) != len(traces) or {r["request_token"] for r in traces} != set(labels):
        raise ValueError("Trace and outcome joins disagree")
    reports = {pref: dict(n=0, holds=0, sla_failures=0, both_feasible_oracle=0, regret_sum=0.0)
               for pref in preferences}
    decision_audit = []
    for token, pref, selected, held in choices:
        outcomes = labels[token]
        chosen = outcomes[selected]
        feasible = [row for row in outcomes.values() if row["sla_feasible"]]
        decision_audit.append(dict(request_token=token, preference=pref, action_id=selected,
                                   fallback=held, measured_sla_met=chosen["sla_feasible"],
                                   utility=utility(chosen, pref)))
        results = reports[pref]
        results["n"] += 1
        results["holds"] += int(held)
        results["sla_failures"] += int(not chosen["sla_feasible"])
        if chosen["sla_feasible"] and feasible:
            results["both_feasible_oracle"] += 1
            results["regret_sum"] += max(utility(row, pref) for row in feasible) - utility(chosen, pref)
    with (out / "decisions.jsonl").open("x") as records:
        for decision in decision_audit:
            records.write(json.dumps(decision) + "\n")
    for results in reports.values():
        count = results["both_feasible_oracle"]
        total = results.pop("regret_sum")
        results["mean_oracle_regret_when_safe"] = total / count if count else None
    summary = dict(kind=metadata["kind"], mode=record["mode"], groups=len(traces),
                   application_bits_per_second=CLOCK["application_bits_per_second"] if rate_matched else None,
                   preferences=reports)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True)
    freezing = command.add_parser("freeze")
    freezing.add_argument("bundle", type=Path)
    freezing.add_argument("lock", type=Path)
    freezing.add_argument("--mode", choices=METHODS, default=METHODS[0])
    checking = command.add_parser("check")
    checking.add_argument("bundle", type=Path)
    checking.add_argument("lock", type=Path)
    scoring = command.add_parser("score")
    scoring.add_argument("bundle", type=Path)
    scoring.add_argument("lock", type=Path)
    scoring.add_argument("data", type=Path)
    scoring.add_argument("out", type=Path)
    scoring.add_argument("--preference", nargs="+", choices=PREFERENCES, default=PREFERENCES)
    args = parser.parse_args()
    if args.command == "freeze":
        freeze(args.bundle, args.lock, args.mode)
    elif args.command == "check":
        check(args.bundle, args.lock)
    else:
        args.out.mkdir()
        score(args.data, args.out, args.bundle, args.lock, args.preference)


if __name__ == "__main__":
    main()
