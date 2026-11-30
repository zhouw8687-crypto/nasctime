"""Compare the same visible reports and intervention labels, then freeze dev ranking."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from causal_teacher.evaluate import evaluate as score
from causal_teacher.fit import read_data

from .asof import flatten, nested, only_visible
from .dataset import digest
from .effects import WEIGHTS
from .frozen import Frozen
from .live import get_codec
from .timing import measured
from .wire import NAMES, PERIOD, frame, received

COMPACT=("rule","fixed","mlp","lora")


def compress_view(row,codec):
    latest={}
    bits=0
    for message in row["messages"]:
        domain=message["domain"]
        payload=codec.encoder.encode(domain,flatten(domain,message["state"]))
        wire=frame(codec,domain,message["source_ns"],payload,message["received_ns"])
        if wire.valid_until_ns!=message["valid_until_ns"]:
            raise ValueError("Teacher and codec disagree on source TTL")
        bits+=wire.bits
        if wire.arrival_ns <= row["decision_ns"] and (
                domain not in latest or latest[domain]["source_ns"] < wire.source_ns):
            latest[domain]=received(codec,wire)
    original=row["model_input"]
    projected,_=only_visible(row["decision_ns"],original["active_action"],original["intent"],latest)
    if codec.codec_id == 31 and projected!=original:
        raise ValueError("Full-precision frames do not reproduce the teacher as-of view")
    return projected,bits


def ptiles(values):
    return {f"p{p}_ms":float(np.percentile(values,p,method="higher")/1e6) if values else None
            for p in (50,99)}


def benchmark(codec,rows,predictor):
    samples=defaultdict(list)
    views=[row["model_input"] for row,_ in rows if all(row["model_input"]["latest"].values())]
    for i in range(136):
        view=views[i%len(views)]
        for domain in NAMES:
            fields=flatten(domain,view["latest"][domain]["state"])
            payload,t1=measured(codec.encoder.encode,domain,fields)
            _,t2=measured(codec.decoder.decode,domain,payload)
            if i>=8:
                samples["encode_"+domain].append(t1)
                samples["decode_"+domain].append(t2)
                samples["pair_"+domain].append(t1+t2)
        _, elapsed=measured(predictor.model.predict,view)
        if i>=8:
            samples["frozen_predictor_8_candidates"].append(elapsed)
    return {name:ptiles(t) for name,t in samples.items()}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("data","predictor","artifacts","output"):
        p.add_argument(name,type=Path)
    p.add_argument("--split",choices=("validation","regression"),default="validation")
    p.add_argument("--device",default="cuda")
    a=p.parse_args()
    predictor=Frozen(a.predictor)
    pairs=read_data(a.data,{"train","validation"} if a.split=="validation" else {"regression"})[a.split]
    methods={}
    accounting={}
    timing={}
    a.output.mkdir()
    with (a.output/"inference.jsonl").open("w") as inference:
        ids={id(row["model_input"]):row for row,_ in pairs}
        for kind in ("full",*COMPACT):
            codec=get_codec(kind,a.artifacts/kind,a.device)
            views={}
            rates=[]
            for row,_ in pairs:
                view,bits=compress_view(row,codec)
                bps=bits/(len(row["messages"])/len(NAMES)*PERIOD/1e9)
                rates.append(bps)
                estimates=predictor.model.predict(view)
                views[id(row["model_input"])]=estimates
                print(json.dumps(dict(kind=kind,request_id=row["request_id"],split_group=row["split_group"],
                                      wire_bits=bits,estimates=estimates)),file=inference)
            if len(rates) and (min(rates)!=max(rates) or (kind in COMPACT and min(rates)!=19200)):
                raise ValueError("Application bit rates are inconsistent")
            accounting[kind]=rates[0]
            timing[kind]=benchmark(codec,pairs,predictor)

            def predict(view, table=views):
                if id(view) not in ids:
                    raise ValueError("Unexpected evaluation input")
                return table[id(view)]

            methods["full_causal" if kind=="full" else kind]=predict
    summary, compared, details=score(pairs,methods)
    output=dict(split=a.split,predictor_sha256=predictor.sha256,data_sha256=digest(a.data/"manifest.json"),
                bps=accounting,timing=timing,methods=summary,comparisons_vs_full=compared)
    if a.split=="validation":
        ranking={}
        for kind in COMPACT:
            ranking[kind]=[sum(summary[kind][pref]["final_violations"] for pref in WEIGHTS),
                           sum(summary[kind][pref]["false_feasible"] for pref in WEIGHTS),
                           float(np.mean([summary[kind][pref]["mean_regret"] for pref in WEIGHTS]))]
        output.update(ranking=ranking,selected=min(COMPACT,key=lambda kind:ranking[kind]))
    for name,value in (("metrics",output),("details",details)):
        (a.output/(name+".json")).write_text(json.dumps(value,indent=2)+"\n")


if __name__=="__main__":
    main()
