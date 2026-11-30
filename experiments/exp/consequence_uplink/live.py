"""A continuous PF loop using the same frozen causal predictor for every wire codec."""

import argparse
import json
from pathlib import Path
import socket

from domain_coordination.adapter import LadderPolicy
from ladder_controller import read_message
from .asof import INTENT, only_visible
from .effects import ACTIONS, WEIGHTS, active_index
from .frozen import Frozen
from .timing import TimedChannel, measured
from .wire import ACTION_KEYS, HOLD, PATHS, PROPAGATION, codec_for


def reports(obs, offered):
    return {
        "ran":dict(cell_max_bands=obs["ran"]["max_bands"],ue0_backlog_bytes=obs["ran"]["mac_backlog_bytes"]),
        "transport":{"current_path":obs["path_id"],**{f"{path}_{key}":value for path in PATHS for key,value in (
            ("queue_packets",obs[f"{path}_queue_packets"]),
            ("control_bits",obs["transport"][path]["control_queue_bits"]),
            ("bps",obs["transport"][path]["egress_bps"]),
            ("available",obs["transport"][path]["available"]),
        )}},
        "core":dict(offered_video_bps=offered,burst_bytes=obs["core"]["burst_bytes"],
                    capacity_bps=obs["upf_video_capacity_bps"]),
    }


def get_codec(kind,artifact,device):
    if kind in ("full","rule","fixed"):
        return codec_for(kind)
    from .learned import load
    return load(artifact,device)


def serve(listener,log,predictor,codec,inject,preference,executor_ns,control_bps):
    channel=TimedChannel(codec,inject)
    source=LadderPolicy("full",log)
    intent={**INTENT,"control_offered_bps":control_bps}
    hold_until=0

    def write(entry):
        print(json.dumps(entry,allow_nan=False),file=log,flush=True)

    listener.settimeout(60)
    conn,_=listener.accept()
    conn.settimeout(90)
    with conn,conn.makefile("rwb") as stream:
        while (obs:=read_message(stream)) is not None:
            if obs["type"]!="observation":
                raise ValueError("Unexpected control transaction")
            now=obs["sim_time_ns"]
            offered=source.offered_video(now,obs["core"]["offered_video_packets"])
            latest=channel.send_and_advance(now,reports(obs,offered))
            for event in channel.take_events():
                write(event)
            active={key:obs[key] for key in ACTION_KEYS}
            view,domains=only_visible(now,active,intent,latest)
            active_id=active_index(active)
            target=active_id
            prediction_ns=0
            stage="action_hold" if now < hold_until else "update"
            if now >= hold_until:
                if any(value is None for value in view["latest"].values()):
                    stage="expired_hold" if any(v["status"]=="expired" for v in domains.values()) else "missing_hold"
                else:
                    (target,estimates),prediction_ns=measured(
                        predictor.choose,view,preference)
                    if target==active_id:
                        stage="already_active" if (estimates[:,0]>=predictor.threshold).any() else "no_candidate_hold"

            envelope=dict(version=1,type="decision",request_id=obs["request_id"],
                          base_generation=obs["generation"],action=None)
            due=None
            expiry=None
            if target!=active_id:
                due=now+(prediction_ns+executor_ns if inject else 0)
                expiry=min(domain["valid_until_ns"] for domain in domains.values())
                if due>=expiry:
                    stage="expired_before_execution_hold"
                else:
                    envelope.update(action={"type":"apply_route_resources",**ACTIONS[target]},
                                    apply_not_before_ns=due,apply_valid_until_ns=expiry)
            stream.write((json.dumps(envelope)+"\n").encode())
            stream.flush()
            ack=read_message(stream)
            if ack is None or ack["request_id"]!=obs["request_id"]:
                raise ValueError("Missing control acknowledgement")
            if ack["status"] in ("scheduled","applied"):
                hold_until=due+HOLD
            write(dict(type="decision",request_id=obs["request_id"],sim_time_ns=now,
                       domains=domains,reason=stage,selected=ACTIONS[target],active=active,
                       prediction_wall_ns=prediction_ns,executor_injected_ns=executor_ns if inject else 0,
                       predicted_effective_ns=due,valid_until_ns=expiry,
                       response=ack["status"],executor_ack_wall_ns=ack["executor_wall_ns"]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("predictor",type=Path)
    p.add_argument("run",type=Path)
    p.add_argument("--codec",choices=("full","fixed","rule","mlp","lora"),required=True)
    p.add_argument("--artifact",type=Path)
    p.add_argument("--device",default="cuda")
    p.add_argument("--inject",action="store_true")
    p.add_argument("--executor-ns",type=int,default=0)
    p.add_argument("--preference",choices=WEIGHTS,default="balanced")
    p.add_argument("--control-bps",type=int,default=320000)
    a=p.parse_args()
    if a.codec in ("mlp","lora") and not a.artifact:
        p.error("Learned codecs require --artifact")
    predictor=Frozen(a.predictor)
    codec=get_codec(a.codec,a.artifact,a.device)
    with (a.run/"timing.jsonl").open("x") as log,socket.socket() as listener:
        log.write(json.dumps(dict(type="settings",kind=a.codec,inject=a.inject,predictor_sha256=predictor.sha256,
                                  preference=a.preference,propagation_ns=PROPAGATION,executor_ns=a.executor_ns))+"\n")
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        (a.run/"port").write_text(str(listener.getsockname()[1]))
        serve(listener,log,predictor,codec,a.inject,a.preference,a.executor_ns,a.control_bps)


if __name__=="__main__":
    main()
