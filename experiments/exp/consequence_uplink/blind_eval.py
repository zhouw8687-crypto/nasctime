"""Final scoring on the official private audit after model and codec freeze."""

import argparse
import json
from pathlib import Path
import secrets

from blind_scenes.channel import bill_frames, project
from blind_scenes.score import check, load_policy
from causal_teacher.evaluate import paired_noninferiority,score_request,summarize
from causal_teacher.export import normalized_outcome

from .dataset import digest, read_jsonl
from .effects import WEIGHTS


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("bundles","private_run","output"):
        p.add_argument(key,type=Path)
    a=p.parse_args()
    index=json.loads((a.bundles/"methods.json").read_text())
    locks={}
    for entry in index["methods"]:
        bundle=a.bundles/entry["bundle"]
        lock=a.bundles/entry["lock"]
        locks[entry["name"]]=(bundle,lock,check(bundle,lock))
    audit=a.private_run/"audit"
    manifest=json.loads((audit/"manifest.json").read_text())
    if manifest["kind"]!="blind_private":
        raise ValueError("Expected the official private blind run")
    ordered=read_jsonl(audit/"traces.jsonl")
    traces=list(ordered)
    secrets.SystemRandom().shuffle(traces)
    predictions={}
    for kind,(bundle,lock,record) in locks.items():
        engine=load_policy(bundle)
        table={}
        for trace in traces:
            if record["mode"]=="rate_matched":
                n=bill_frames(trace["decision_ns"],trace["messages"],engine.encode)
                if n!=4*384:
                    raise ValueError("Invalid matched-rate frames in blind roster")
                view,_=project(trace["decision_ns"],trace["messages"],engine.encode,engine.decode)
            else:
                view,_=project(trace["decision_ns"],trace["messages"])
                if view!=trace["model_input"]:
                    raise ValueError("Incorrect raw causal projection")
            values=engine.estimates(view)
            decisions={pref:engine.select(view,pref) for pref in WEIGHTS}
            table[trace["request_token"]]=(view,values,decisions)
        del engine
        check(bundle,lock)
        predictions[kind]=table

    # Open outcome-side data only after all decisions above are fixed.
    labels={row["request_token"]:row["outcomes"] for row in read_jsonl(audit/"outcomes.jsonl")}
    groups=read_jsonl(a.private_run/"sim/paired.jsonl")
    if not len(groups)==len(ordered)==len(labels)==manifest["groups"]:
        raise ValueError("Incomplete private intervention evidence")
    independent={row["split_group"] for row in groups}
    if len(independent)!=len(groups):
        raise ValueError("Blind roster repeats trajectories; an explicit token-to-group map is required")
    aggregate={}
    details={}
    for kind, table in predictions.items():
        records={pref:[] for pref in WEIGHTS}
        for trace in ordered:
            token=trace["request_token"]
            view,estim,choices=table[token]
            outcomes={name:normalized_outcome({**row,"prefix_state_sha256":None,"source_trace_sha256":None})
                      for name,row in labels[token].items()}
            for pref in WEIGHTS:
                row=score_request(dict(request_id=token,split_group=token,model_input=view),outcomes,estim,pref)
                if (row["action_id"] if row["fallback_reason"] is None else None)!=choices[pref]:
                    raise ValueError("Action changed after seeing labels")
                records[pref].append(row)
        details[kind]=records
        aggregate[kind]={pref:summarize(rows) for pref,rows in records.items()}
    compared={kind:{pref:paired_noninferiority(details["full"][pref],rows) for pref,rows in by_pref.items()}
              for kind,by_pref in details.items() if kind!="full"}
    result=dict(kind="independent_blind_aggregate",groups=len(independent),requests=len(traces),
                selected_on_development=index["selected_on_development"],methods=aggregate,
                paired_vs_full=compared,compact_application_bps=19200,
                frozen_hashes={name:digest(lock) for name,(_,lock,_) in locks.items()})
    with a.output.open("x") as stream:
        json.dump(result,stream,indent=2)
        stream.write("\n")


if __name__=="__main__":
    main()
