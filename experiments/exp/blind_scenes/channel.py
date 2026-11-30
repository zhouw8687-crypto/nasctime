"""Construct causal report views without exposing simulator clocks or run identities."""

import copy
import json
from pathlib import Path
import secrets
import struct

HERE = Path(__file__).resolve().parent
CONTRACT = json.loads((HERE / "asof-contract.json").read_text())
CLOCK = CONTRACT["clock"]
PERIOD = CLOCK["period_ns"]
TTL = CLOCK["ttl_ns"]
DOMAINS = ("ran", "transport", "core")
ROUTES = ("direct", "detour")
HEADER = struct.Struct("!BBBBQ")
FRAME_BYTES = HEADER.size + CLOCK["payload_bytes_per_domain"]
ACTION = CONTRACT["initial_action"]
INTENT = CONTRACT["intent"]


def exact_keys(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"Unexpected fields, expected {sorted(keys)}")


def uint_fields(state, keys):
    exact_keys(state, keys)
    if any(type(value) is not int or value < 0 for value in state.values()):
        raise ValueError("Expected nonnegative integer report fields")


def validate_state(domain, state):
    if domain == "ran":
        uint_fields(state, ("max_bands", "mac_backlog_bytes"))
    elif domain == "core":
        uint_fields(state, ("offered_video_bps", "burst_bytes", "max_ip_rate_bps"))
    elif domain == "transport":
        exact_keys(state, ("current_path", "paths"))
        if state["current_path"] not in ROUTES:
            raise ValueError("Unknown active path")
        exact_keys(state["paths"], ROUTES)
        for link in state["paths"].values():
            exact_keys(link, ("available", "queued_packets", "control_queue_bits", "bottleneck_bps"))
            if type(link["available"]) is not bool:
                raise ValueError("Expected boolean link availability")
            uint_fields({k: v for k, v in link.items() if k != "available"},
                        ("queued_packets", "control_queue_bits", "bottleneck_bps"))
    else:
        raise ValueError(f"Unknown domain {domain}")
    return copy.deepcopy(state)


def validate_model(view):
    exact_keys(view, ("active_action", "intent", "latest"))
    if view["active_action"] != ACTION or view["intent"] != INTENT:
        raise ValueError("Unexpected common action or intent")
    exact_keys(view["latest"], DOMAINS)
    for domain, report in view["latest"].items():
        if report is not None:
            exact_keys(report, ("age_ns", "state"))
            if type(report["age_ns"]) is not int or not 0 <= report["age_ns"] < TTL:
                raise ValueError("Invalid report age")
            validate_state(domain, report["state"])
    return view


def observed_state(obs, earlier):
    # Application payload is 1000 B and the trailing interval contains no future snapshots.
    delta = obs["core"]["offered_video_packets"] - earlier["core"]["offered_video_packets"]
    elapsed = obs["sim_time_ns"] - earlier["sim_time_ns"]
    if delta < 0 or elapsed != 5 * PERIOD:
        raise ValueError("Invalid trailing offer measurements")
    return {
        "ran": {key: obs["ran"][key] for key in ("max_bands", "mac_backlog_bytes")},
        "transport": {"current_path": obs["path_id"], "paths": {
            path: {"available": obs["transport"][path]["available"],
                   "queued_packets": obs[f"{path}_queue_packets"],
                   "control_queue_bits": obs["transport"][path]["control_queue_bits"],
                   "bottleneck_bps": obs["transport"][path]["egress_bps"]}
            for path in ROUTES
        }},
        "core": {"offered_video_bps": delta * 8000 * 1_000_000_000 // elapsed,
                 "burst_bytes": obs["core"]["burst_bytes"],
                 "max_ip_rate_bps": obs["upf_video_capacity_bps"]},
    }


def build_messages(events, decision, clock_epoch=None):
    # Only four fixed reporting ticks can reach each request's encoder. An episode
    # start counter or a variable number of pre-fork calls would reveal the phase.
    observations = {
        r["sim_time_ns"]: r for r in events if r["type"] == "observation" and r["sim_time_ns"] <= decision
    }
    clock_epoch = clock_epoch if clock_epoch is not None else secrets.randbits(48) + (1 << 48)
    shift = clock_epoch - decision
    messages = []
    for tick in range(decision - 3 * PERIOD, decision + 1, PERIOD):
        states = observed_state(observations[tick], observations[tick - 5 * PERIOD])
        for domain in DOMAINS:
            start = shift + tick
            messages.append(dict(domain=domain, source_ns=start,
                                 received_ns=start + CLOCK["one_way_ns"][domain],
                                 valid_until_ns=start + TTL, frame_bytes=FRAME_BYTES,
                                 state=validate_state(domain, states[domain])))
    return clock_epoch, messages


def eligible(message, decision):
    source, receive, expiry = (message[k] for k in ("source_ns", "received_ns", "valid_until_ns"))
    if source > decision:
        return False
    if receive < source or expiry != source + TTL:
        raise ValueError("Invalid message causality")
    return receive <= decision < expiry


def pack_frame(message, encode):
    domain = message["domain"]
    state = validate_state(domain, message["state"])
    payload = encode(domain, state)
    if not isinstance(payload, bytes) or len(payload) != CLOCK["payload_bytes_per_domain"]:
        raise ValueError("A channel payload must be exactly four bytes")
    return HEADER.pack(2, DOMAINS.index(domain), len(payload), 0, message["source_ns"]) + payload


def bill_frames(decision, messages, encode):
    """Serialize every emitted message after the selector has committed its decisions."""
    return sum(len(pack_frame(m, encode)) * 8 for m in messages if m["source_ns"] <= decision)


def project(decision, messages, encode=None, decode=None):
    if (encode is None) != (decode is None):
        raise ValueError("Both codec endpoints are required")
    ready = {}
    seen = set()
    for message in sorted(messages, key=lambda item: (item["source_ns"], DOMAINS.index(item["domain"]))):
        source = message["source_ns"]
        if source > decision:
            continue
        domain = message["domain"]
        key = (domain, source)
        if key in seen:
            raise ValueError("Duplicate domain source frame")
        seen.add(key)
        if eligible(message, decision):
            ready[domain] = message
    latest = {key: None for key in DOMAINS}
    selected_bits = 0
    for domain, message in ready.items():
        source = message["source_ns"]
        state = message["state"]
        if encode is not None:
            frame = pack_frame(message, encode)
            selected_bits += len(frame) * 8
            version, domain_id, size, reserved, stamp = HEADER.unpack_from(frame)
            if (version, DOMAINS[domain_id], size, reserved, stamp) != (2, domain, 4, 0, source):
                raise ValueError("Frame envelope failed validation")
            state = decode(domain, frame[HEADER.size:])
        latest[domain] = {"age_ns": decision - source, "state": validate_state(domain, state)}
    return validate_model(dict(active_action=copy.deepcopy(ACTION), intent=copy.deepcopy(INTENT), latest=latest)), selected_bits
