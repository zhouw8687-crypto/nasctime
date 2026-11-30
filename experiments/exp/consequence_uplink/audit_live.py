"""Audit actual actuator events, source clocks and end-user KPIs in live runs."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from dual_ue.extract import MAC, NETWORK, include, load_vectors, collect_flows
from semantic_scenarios.wire import measure_wire

from .dataset import read_jsonl
from .effects import SCALES, WEIGHTS
from .evaluate import ptiles
from .wire import PERIOD, PROPAGATION, TTL


def audit(case):
    events=read_jsonl(case/"timing.jsonl")
    routes=read_jsonl(case/"routes.jsonl")
    settings=events[0]
    decisions=[e for e in events if e["type"]=="decision"]
    commits={e["request_id"]:e for e in routes if e["type"] in ("ack","effective_ack") and
             e["status"]=="applied"}
    scheduled={e["request_id"] for e in routes if e["type"]=="ack" and e["status"]=="scheduled"}
    if not scheduled <= commits.keys():
        raise ValueError(f"Scheduled action did not apply: {case}")
    timestamps={r["request_id"]:r for r in decisions}
    for request, ack in commits.items():
        row=timestamps[request]
        if (ack["sim_time_ns"] != row["predicted_effective_ns"] or
                ack["sim_time_ns"] >= row["valid_until_ns"] or
                any(ack[key]!=value for key,value in row["selected"].items())):
            raise ValueError(f"Actuator did not execute the agreed fresh action in {case}")

    timing=defaultdict(list)
    held=Counter(e["reason"] for e in decisions)
    age=defaultdict(list)
    total=0
    cross=Counter()
    expired=Counter()
    for event in events:
        kind=event["type"]
        if kind=="tx":
            d=event["domain"]
            total+=event["bits"]
            if (event["transport_arrival_ns"]-event["transport_start_ns"]!=PROPAGATION[d] or
                    event["valid_until_ns"]-event["source_ns"]!=TTL):
                raise ValueError("Transport or TTL timestamps disagree")
            timing["encode_"+d].append(event["encode_wall_ns"])
        elif kind=="rx_scheduled":
            d=event["domain"]
            timing["decode_"+d].append(event["decode_wall_ns"])
            cross[d]+=event["crosses_one_step"]
            expired[d]+=event["expired_on_arrival"]
        elif kind=="decision":
            if event["prediction_wall_ns"]:
                timing["predict"].append(event["prediction_wall_ns"])
            for d, item in event["domains"].items():
                if item["age_ns"] is not None:
                    age[d].append(item["age_ns"])
    timing["actual_executor"]=[r["executor_wall_ns"] for r in commits.values()]
    rate=total*1_000_000_000/(len(decisions)*PERIOD)
    if settings["kind"]!="full" and total!=384*len(decisions):
        raise ValueError(f"Unexpected matched-rate wire count in {case}")

    vector,=case.glob("*.vec")
    vectors=load_vectors(vector,include)
    start,stop=.4,.9
    apps=(("server.app[0]","ue[0].app[0]"),("server.app[1]","ue[0].app[1]"),
          ("gnb1.app[0]","ue[1].app[0]"))
    flows={}
    for name,(_,_,sent,delivered,_) in zip(("control","video","competitor"),collect_flows(vectors,NETWORK,apps),strict=True):
        indices=[i for i,(when,_,_) in enumerate(sent) if start<=when<stop]
        rx=[delivered[i] for i in indices if i in delivered]
        flows[name]=dict(tx=len(indices),rx=len(rx),on_time=sum(delay<=.020 for delay,_ in rx),
                         bits=8*sum(size for _,size in rx))
    mac=vectors[(f"{NETWORK}.gnb1.cellularNic.mac.schedulerDl",MAC["cell"])]
    ran=sum(value for t,_,value in mac if start<=t<stop)
    wire=measure_wire(case,start,stop)["n3_ip_bit_hops"]
    video=flows["video"]
    values=(video["bits"],video["on_time"],flows["competitor"]["bits"],ran,wire)
    utility={key:sum(w*value/(5*s) for w,value,s in zip(weights,values,SCALES))
             for key,weights in WEIGHTS.items()}
    c=flows["control"]
    return dict(case=case.name,kind=settings["kind"],inject=settings["inject"],rate_bps=rate,
                control=c,violation=c["on_time"]*100<99*c["tx"],
                video_mbps=video["bits"]/500_000,video=video,competitor=flows["competitor"],utility=utility,
                applied=[{"at_ns":r["sim_time_ns"],"path":r["path_id"],"ran":r["ran_bands"],
                          "rate":r["upf_video_rate_bps"]} for r in commits.values()],
                holds=dict(held),rx_cross_step=dict(cross),rx_expired=dict(expired),
                age={k:ptiles(v) for k,v in age.items()},timing={k:ptiles(v) for k,v in timing.items()})


def main():
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    a=p.parse_args()
    rows=[]
    for run in sorted(a.root.glob("live-*/")):
        for case in sorted(run.glob("*/")):
            if (case/"timing.jsonl").exists():
                rows.append(audit(case))
    index={(x["kind"],x["inject"],x["case"]):x for x in rows}
    for row in rows:
        reference=index.get(("full",row["inject"],row["case"]))
        paired=index.get((row["kind"],False,row["case"]))
        row["utility_loss_vs_full_same_processing"]={p:reference["utility"][p]-row["utility"][p] for p in WEIGHTS} if reference else None
        row["utility_loss_vs_zero_processing"]={p:paired["utility"][p]-row["utility"][p] for p in WEIGHTS} if paired else None
    print(json.dumps(rows,indent=2))


if __name__=="__main__":
    main()
