"""Join teacher development-only inputs to paired physical outcomes."""

from collections import defaultdict
from hashlib import sha256
import json

import numpy as np

from .effects import IDS, KEYS, SCALES


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def digest(path):
    with path.open("rb") as stream:
        return sha256(stream.read()).hexdigest()


def load_development(path,expected=None):
    if expected is not None and digest(path/"manifest.json")!=expected:
        raise ValueError("Teacher and codec must use the same frozen development manifest")
    manifest=json.loads((path/"manifest.json").read_text())
    for name,sha in manifest["files"].items():
        if digest(path/name)!=sha:
            raise ValueError(f"Development digest mismatch: {name}")
    labels={row["request_id"]:row["outcomes"] for row in read_jsonl(path/"labels.jsonl")}
    by_split=defaultdict(list)
    groups=manifest["split_groups"]
    for item in read_jsonl(path/"inputs.jsonl"):
        split=item["split"]
        group=item["split_group"]
        if split not in ("train","validation") or groups[group]!=split:
            raise ValueError("Optimizer input may contain only frozen development groups")
        model_input=item["model_input"]
        if set(model_input)!={"active_action","intent","latest"}:
            raise ValueError("Input is not the causal projection")
        branches=labels.pop(item["request_id"])
        if set(branches)!=set(IDS):
            raise ValueError("Incomplete fixed action grid")
        if len({r["prefix_sha256"] for r in branches.values()})!=1 or len({
                r["source_traffic_sha256"] for r in branches.values()})!=1:
            raise ValueError("Action branches do not share the same observed prefix and workload")
        step=(item["window_ns"][1]-item["window_ns"][0])/100_000_000
        if step!=5:
            raise ValueError("Expected the common 500ms hold and action outcome window")
        target=np.asarray([np.r_[float(branches[name]["feasible"]),
                          np.asarray([branches[name][key] for key in KEYS])/(step*SCALES)] for name in IDS])
        by_split[split].append({**item,"target":target})
    if labels or not by_split["train"] or not by_split["validation"]:
        raise ValueError("Missing development split or unmatched labels")
    return by_split
