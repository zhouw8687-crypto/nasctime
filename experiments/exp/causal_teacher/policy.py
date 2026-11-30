"""Frozen causal predictor and analytical comparator for semantic-asof/2."""

import json
from pathlib import Path

import numpy as np

from counterfactual_teacher.simulate import ACTION_GRID
from domain_coordination.adapter import BUDGETS
from domain_coordination.baseline import CoreState, Intent, PathState, RanState, Stamp, TransportState, solve_full

CONTRACT = json.loads(Path(__file__).with_name("contract-v2.json").read_text(encoding="utf-8"))
ASOF = CONTRACT["asof"]
DOMAINS = ("ran", "transport", "core")
TTL = ASOF["clock"]["ttl_ns"]
PERIOD = ASOF["clock"]["period_ns"]
DELAYS = ASOF["clock"]["one_way_ns"]
WINDOW = ASOF["window"]["duration_ns"]
ACTION_FIELDS = ("path_id", "ran_bands", "upf_video_rate_bps")
SCALES = CONTRACT["scales"]
PREFERENCES = CONTRACT["preferences"]
KPI_NAMES = ("control_on_time_fraction", *SCALES)
COSTS = {"ran_blocks", "branch_bit_hops"}
FEATURE_NAMES = (
    "ran_age", "transport_age", "core_age", "ran_queue_log", "cell_band_cap",
    "path_depth", "path_control_log", "path_rate", "alt_depth", "alt_control_log", "alt_rate",
    "core_offer", "core_capacity", "core_bucket", "control_offer", "video_offer",
    "candidate_detour", "candidate_bands", "candidate_upf", "path_switch",
    "active_bands", "active_upf", "candidate_bottleneck_delay_proxy", "ran_queue_per_candidate_band",
)


def absolute(action):
    return {key: action[key] for key in ACTION_FIELDS}


def action_id(action):
    return next(key for key, candidate in ACTION_GRID.items() if absolute(candidate) == absolute(action))


def request_state(model_input):
    if set(model_input) != {"active_action", "intent", "latest"}:
        raise ValueError("predictor accepts only canonical model_input")
    if set(model_input["latest"]) != set(DOMAINS):
        raise ValueError("invalid domain set")
    for name, item in model_input["latest"].items():
        if item is not None and (set(item) != {"age_ns", "state"} or item["age_ns"] < 0):
            raise ValueError(f"invalid causal {name} report")
    return model_input["latest"]


def freshness(model_input):
    latest = request_state(model_input)
    return all(item is not None and item["age_ns"] < TTL for item in latest.values())


def field_views(model_input):
    views = request_state(model_input)
    return tuple(views[domain]["state"] for domain in DOMAINS)


def executable(model_input, candidate):
    ran, transport, _ = field_views(model_input)
    path = transport["paths"][candidate["path_id"]]
    return path["available"] and path["bottleneck_bps"] > 0 and candidate["ran_bands"] <= ran["max_bands"]


def candidate_features(model_input, candidate):
    ran, transport, core = field_views(model_input)
    path = transport["paths"][candidate["path_id"]]
    alt = transport["paths"]["detour" if candidate["path_id"] == "direct" else "direct"]
    active, intent = model_input["active_action"], model_input["intent"]
    log_control = lambda link: np.log1p(link["control_queue_bits"]) / 15
    backlog = ran["mac_backlog_bytes"]
    return (
        *(model_input["latest"][domain]["age_ns"] / TTL for domain in DOMAINS),
        np.log1p(backlog) / 12, ran["max_bands"] / 24,
        path["queued_packets"] / 128, log_control(path), path["bottleneck_bps"] / 1e8,
        alt["queued_packets"] / 128, log_control(alt), alt["bottleneck_bps"] / 1e8,
        core["offered_video_bps"] / 2e6, core["max_ip_rate_bps"] / 3e6,
        core["burst_bytes"] / 4120, intent["control_offered_bps"] / 3.4e6, intent["video_offered_bps"] / 2e6,
        candidate["path_id"] == "detour", candidate["ran_bands"] / 10, candidate["upf_video_rate_bps"] / 3e6,
        candidate["path_id"] != active["path_id"], active["ran_bands"] / 10, active["upf_video_rate_bps"] / 3e6,
        min(4, (path["control_queue_bits"] + 12000) / max(1, path["bottleneck_bps"]) / .020),
        min(4, backlog * 8 / (candidate["ran_bands"] * 1e6) / .020),
    )


def design(features, mean, scale):
    z = np.clip((features - mean) / scale, -6, 6)
    i, j = np.triu_indices(z.shape[-1])
    return np.concatenate((np.ones((*z.shape[:-1], 1)), z, z[..., i] * z[..., j]), axis=-1)


def clip_outputs(raw):
    values = np.maximum(raw, 0)
    values[..., [0, 1, 2, 6]] = np.minimum(values[..., [0, 1, 2, 6]], 1)
    return values


def utility(values, preference):
    weights = PREFERENCES[preference]
    return sum((-1 if name in COSTS else 1) * value * weights[name]
               for name, value in values.items() if name in weights)


def choose_action(model_input, estimates, preference="balanced"):
    """All methods retain the same active action on a missing or empty set."""
    active = action_id(model_input["active_action"])
    if estimates is None:
        return {"action_id": active, "fallback_reason": "missing_or_expired_report"}
    feasible = [key for key, item in estimates.items() if item["feasible"]]
    if not feasible:
        return {"action_id": active, "fallback_reason": "no_predicted_feasible_candidate"}
    chosen = min(feasible, key=lambda key: (-utility(estimates[key], preference),
                                             key != active, key))
    return {"action_id": chosen, "fallback_reason": None}


class FrozenPredictor:
    def __init__(self, weights):
        with np.load(weights, allow_pickle=False) as data:
            self.parameters = dict(data)
        if self.parameters["version"].item() != CONTRACT["version"]:
            raise ValueError("incompatible predictor weights")
        if tuple(self.parameters["feature_names"]) != FEATURE_NAMES:
            raise ValueError("incompatible feature order")

    def predict(self, model_input):
        if not freshness(model_input):
            return None
        x = np.asarray([candidate_features(model_input, action) for action in ACTION_GRID.values()])
        p = self.parameters
        result = clip_outputs(design(x, p["mean"], p["scale"]) @ p["beta"])
        return {
            name: {**dict(zip(KPI_NAMES, map(float, row[:-1]), strict=True)), "feasible_score": float(row[-1]),
                   "feasible": bool(row[-1] >= p["threshold"] and executable(model_input, ACTION_GRID[name]))}
            for name, row in zip(ACTION_GRID, result, strict=True)
        }

    def select(self, model_input, preference="balanced"):
        return choose_action(model_input, self.predict(model_input), preference)


def analytical(model_input):
    """Use the existing GCC constraints and explicit resource/throughput proxies."""
    if not freshness(model_input):
        return None
    ran, transport, core = field_views(model_input)
    active = model_input["active_action"]
    public = model_input["intent"]
    intent = Intent(control_bps=public["control_offered_bps"], video_target_bps=public["video_offered_bps"],
                    deadline_ns=public["control_deadline_ns"])

    def stamp(domain):
        age = model_input["latest"][domain]["age_ns"]
        return Stamp(-age, TTL - age)

    paths = tuple(PathState(name, state["available"], state["queued_packets"], state["control_queue_bits"],
                            state["bottleneck_bps"], 2 if name == "direct" else 4,
                            2_000_000 if name == "direct" else 3_000_000, 224_000 if name == "direct" else 0)
                  for name in ("direct", "detour") for state in (transport["paths"][name],))
    capped_offer = min(core["offered_video_bps"], core["max_ip_rate_bps"] * 1000 // 1028)
    decision = solve_full(
        RanState(stamp("ran"), ran["max_bands"], ran["mac_backlog_bytes"]),
        TransportState(stamp("transport"), transport.get("current_path", active["path_id"]), paths),
        CoreState(stamp("core"), capped_offer, burst_bytes=core["burst_bytes"]), BUDGETS, intent, 0,
    )
    return {
        action_id(item.action()): {
            "feasible": item.feasible, "video_bits": item.video_bps / 2e6,
            "video_on_time": item.video_bps / 2e6 if item.control_delay_ns <= intent.deadline_ns else 0.,
            "competitor_bits": 0., "ran_blocks": item.ran.cost / 10,
            "branch_bit_hops": item.video_bps * .1 * item.transport.cost / SCALES["branch_bit_hops"],
        }
        for item in decision.evaluated
    }
