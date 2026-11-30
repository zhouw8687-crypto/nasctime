"""Package the entire model-facing surface before any blind labels are opened."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2, copytree


def files(folder):
    return {str(p.relative_to(folder)):sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def code_package(source,target):
    target.mkdir()
    for file in sorted(source.iterdir()):
        if file.suffix in (".py",".json"):
            copy2(file,target/file.name)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("exp","teacher_exp","predictor","artifacts","validation","out"):
        p.add_argument(key,type=Path)
    a=p.parse_args()
    lab=json.loads(a.validation.read_text())
    if lab["split"]!="validation":
        raise ValueError("Deployment may only select from development")
    a.out.mkdir()
    methods=[]
    for kind in ("full","rule","fixed","mlp","lora"):
        folder=a.out/kind
        folder.mkdir()
        for pkg in ("consequence_uplink","control_reporting","domain_coordination","integrated_review","semantic_uplink"):
            code_package(a.exp/pkg,folder/pkg)
        code_package(a.teacher_exp/"causal_teacher",folder/"causal_teacher")
        code_package(a.teacher_exp/"counterfactual_teacher",folder/"counterfactual_teacher")
        copy2(a.exp/"ladder_controller.py",folder/"ladder_controller.py")
        copy2(a.exp/"consequence_uplink/broker_adapter.py",folder/"policy.py")
        copytree(a.predictor,folder/"predictor")
        if kind in ("mlp","lora"):
            copytree(a.artifacts/kind,folder/"codec")
        (folder/"deployment.json").write_text(json.dumps(dict(kind=kind,selected=kind==lab["selected"],
            validation_sha256=sha256(a.validation.read_bytes()).hexdigest(),
            predictor_sha256=lab["predictor_sha256"],period_ns=20_000_000,ttl_ns=60_000_000,
            propagation_ns=dict(ran=5_000_000,transport=12_000_000,core=25_000_000)))+"\n")
        lock=a.out/(kind+".lock.json")
        lock.write_text(json.dumps(dict(schema="blind-frozen-policy/1",
            mode="exact_reference" if kind=="full" else "rate_matched",files=files(folder)),indent=2)+"\n")
        methods.append(dict(name=kind,bundle=kind,lock=lock.name))
    (a.out/"methods.json").write_text(json.dumps(dict(selected_on_development=lab["selected"],
         methods=methods),indent=2)+"\n")


if __name__=="__main__":
    main()
