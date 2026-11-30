"""Shared action order, utility, SLA loss, and measured-outcome comparison."""

from itertools import product

import numpy as np

from .wire import ACTION_KEYS, PATHS


ACTIONS = tuple(dict(zip(ACTION_KEYS, row)) for row in product(PATHS, (4,10), (1_000_000,3_000_000)))
IDS = tuple(f"{a['path_id']}-{a['ran_bands']}-{a['upf_video_rate_bps']//1_000_000}m" for a in ACTIONS)
KEYS = ("video_bits","video_on_time","competitor_bits","ran_blocks","branch_bit_hops")
SCALES = np.array([200_000,25,2_400_000,2000,2_000_000])
WEIGHTS = {
    "balanced": (.4,.2,.2,-.1,-.1),
    "video_first": (.45,.35,.05,-.05,-.1),
    "shared_radio": (.25,.1,.45,-.15,-.05),
}


def active_index(action):
    return ACTIONS.index({key:action[key] for key in ACTION_KEYS})


def choose(predict, model_input, threshold, preference):
    active = active_index(model_input["active_action"])
    if any(v is None for v in model_input["latest"].values()):
        return active, None
    values = predict(model_input)
    eligible = np.flatnonzero(values[:, 0] >= threshold)
    if not len(eligible):
        return active, values
    utilities = values @ np.array((0, *WEIGHTS[preference]))
    return int(eligible[np.argmax(utilities[eligible])]), values


def truth_from_raw(entry):
    """Scene convention: one measured 500 ms action branch per candidate."""
    labels = []
    for action in IDS:
        row = entry[action]
        flows = row["flows"]
        d = row.get("window_duration_ns",500_000_000) / 100_000_000
        observed = np.asarray([
            flows["video"]["payload_bits"], flows["video"]["on_time_20ms"],
            flows.get("radio_competitor", {}).get("payload_bits",0),
            row["cell_rb_slots"], row["n3_ip_bit_hops"],
        ])
        labels.append(np.r_[float(row["sla_feasible"]), observed / (d*SCALES)])
    return np.asarray(labels)


def count_case(predicted, index, truth, threshold, preference):
    actual = truth[:,0] > .5
    positives = np.zeros(len(truth),dtype=bool) if predicted is None else predicted[:,0] >= threshold
    utilities = truth[:,1:] @ np.asarray(WEIGHTS[preference])
    safe_oracle = np.max(utilities[actual]) if actual.any() else None
    return dict(
        false_feasible=int((~actual & positives).sum()), actual_infeasible=int((~actual).sum()),
        predicted_feasible=int(positives.sum()), selected_feasible=bool(actual[index]),
        utility=float(utilities[index]),
        safe_oracle_loss=float(safe_oracle-utilities[index]) if actual[index] else None,
    )


def paired_margin(details, precision=0.02):
    """Bootstrap timepoints within the same group together."""
    delta = {}
    added = 0
    for row in details:
        ref, compact = row["full"], row["compact"]
        added += ref["selected_feasible"] and not compact["selected_feasible"]
        if ref["selected_feasible"] and compact["selected_feasible"]:
            delta.setdefault(row["split_group"],[]).append(ref["utility"]-compact["utility"])
    groups = len(delta)
    values = np.asarray([np.mean(v) for v in delta.values()])
    upper = None
    if groups >= 5:
        rng = np.random.default_rng(6130)
        upper = float(np.quantile(rng.choice(values,(5000,groups),replace=True).mean(axis=1),.95))
    return dict(added_violations=int(added), both_safe_groups=groups, one_sided_95_upper=upper,
                margin=precision, noninferior=bool(upper is not None and added == 0 and upper <= precision))
