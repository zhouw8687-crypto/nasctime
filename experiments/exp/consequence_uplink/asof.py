"""Project visible report envelopes onto the teacher's model-only interface."""

from .wire import NAMES, PATHS, TTL

INTENT = {
    "control_ue": "ue[0]", "control_flow": "udp/6200",
    "video_ue": "ue[0]", "video_flow": "udp/6204",
    "competitor_ue": "ue[1]", "competitor_flow": "udp/6400",
    "control_deadline_ns": 20_000_000, "minimum_control_on_time_pct": 99,
    "control_offered_bps": 320_000, "video_offered_bps": 2_000_000,
}


def flatten(domain, state):
    if domain == "ran":
        return dict(cell_max_bands=state["max_bands"], ue0_backlog_bytes=state["mac_backlog_bytes"])
    if domain == "core":
        return dict(offered_video_bps=state["offered_video_bps"], burst_bytes=state["burst_bytes"],
                    capacity_bps=state["max_ip_rate_bps"])
    flat = {"current_path":state["current_path"]}
    for path in PATHS:
        fields = state["paths"][path]
        for key, alias in (("available","available"),("queued_packets","queue_packets"),
                           ("control_queue_bits","control_bits"),("bottleneck_bps","bps")):
            flat[f"{path}_{alias}"] = fields[key]
    return flat


def nested(domain, fields):
    if domain == "ran":
        return dict(max_bands=fields["cell_max_bands"], mac_backlog_bytes=fields["ue0_backlog_bytes"])
    if domain == "core":
        return dict(offered_video_bps=fields["offered_video_bps"], burst_bytes=fields["burst_bytes"],
                    max_ip_rate_bps=fields["capacity_bps"])
    return dict(current_path=fields["current_path"],paths={
        path: {key:fields[f"{path}_{alias}"] for key,alias in
              (("available","available"),("queued_packets","queue_packets"),
               ("control_queue_bits","control_bits"),("bottleneck_bps","bps"))}
        for path in PATHS
    })


def only_visible(decision_ns, active_action, intent, reports):
    latest = dict.fromkeys(NAMES)
    info = {}
    for domain in NAMES:
        envelope = reports.get(domain)
        if envelope is None:
            info[domain] = dict(status="missing", age_ns=None)
            continue
        source, arrival, expiry = (envelope[key] for key in ("source_ns","arrival_ns","valid_until_ns"))
        if not source <= arrival <= decision_ns or expiry != source + TTL:
            raise ValueError(f"Inconsistent as-of envelope for {domain}")
        age = decision_ns - source
        status = "fresh" if decision_ns < expiry else "expired"
        info[domain] = dict(status=status, age_ns=age,source_ns=source,arrival_ns=arrival,valid_until_ns=expiry)
        if status == "fresh":
            latest[domain] = dict(age_ns=age,state=nested(domain,envelope["fields"]))
    return dict(active_action=active_action,intent=intent,latest=latest),info


def copy_latest(input_row, transform):
    return {
        "active_action":input_row["active_action"], "intent":input_row["intent"],
        "latest":{
            domain: None if report is None else {
                "age_ns": report["age_ns"],
                "state": nested(domain,transform(domain,flatten(domain,report["state"]))),
            } for domain,report in input_row["latest"].items()
        },
    }
