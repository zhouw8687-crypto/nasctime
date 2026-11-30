"""Optimize discrete communication against the frozen downstream predictor."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch


from semantic_uplink.learned import Autoencoder, file_digest
from .asof import copy_latest, flatten
from .dataset import load_development, digest
from .effects import WEIGHTS, count_case
from .frozen import Frozen
from .wire import ACCOUNTS, NAMES, WIDTH, normalized, restored


def training_examples(rows, device):
    valid=[row for row in rows if all(row["model_input"]["latest"].values())]
    states=[[
        normalized(domain,flatten(domain,row["model_input"]["latest"][domain]["state"])) for domain in NAMES
    ] for row in valid]
    return valid,torch.tensor(states,device=device)


def reconstitute(row, predicted):
    vectors={domain:predicted[index] for index,domain in enumerate(NAMES)}
    return copy_latest(row["model_input"],lambda domain,_:restored(domain,vectors[domain]))


def losses(predicted, measured):
    """Asymmetric feasibility, normalized outcomes, and within-group preference rank."""
    probabilities=np.clip(predicted[:,:,0],1e-5,1-1e-5)
    actual=measured[:,:,0]
    feasibility=(-actual*np.log(probabilities)-4*(1-actual)*np.log1p(-probabilities)).mean()
    err=np.abs(predicted[:,:,1:]-measured[:,:,1:])
    outcomes=np.where(err < .1, .5*err**2/.1, err-.05).mean()
    both=(actual[:,:,None] > .5)&(actual[:,None,:] > .5)
    rank=[]
    for weights in WEIGHTS.values():
        true=measured[:,:,1:] @ weights
        estimates=predicted[:,:,1:] @ weights
        order=(true[:,:,None]-true[:,None,:] > .02)&both
        gap=estimates[:,:,None]-estimates[:,None,:]
        if order.any():
            rank.append(np.logaddexp(0,-gap[order]/.1).mean())
    rank=float(np.mean(rank)) if rank else 0.
    return feasibility,outcomes,rank


def validate(rows, predictions, frozen):
    unsafe=errors=0
    loss=[]
    for row, vector in zip(rows,predictions,strict=True):
        view=reconstitute(row,vector)
        for pref in WEIGHTS:
            idx, estimates=frozen.choose(view,pref)
            counter=count_case(estimates,idx,row["target"],frozen.threshold,pref)
            unsafe+=not counter["selected_feasible"]
            errors+=counter["false_feasible"]
            if counter["safe_oracle_loss"] is not None:
                loss.append(counter["safe_oracle_loss"])
    return unsafe,errors,float(np.mean(loss)) if loss else 1e6


def fit(args):
    torch.set_num_threads(1)
    torch.manual_seed(args.seed)
    rng=np.random.default_rng(args.seed)
    torch.backends.cuda.matmul.allow_tf32=True
    frozen=Frozen(args.predictor)
    data=load_development(args.data,frozen.development_sha256)
    train,x=training_examples(data["train"],args.device)
    valid,vx=training_examples(data["validation"],args.device)
    if not train or not valid:
        raise ValueError("No decision with all domains visible")
    y=np.asarray([row["target"] for row in train])
    args.output.mkdir()
    if args.device.startswith("cuda"):
        torch.cuda.reset_peak_memory_stats()
    model=Autoencoder(args.kind,args.base).to(args.device)
    trainable={n:p for n,p in model.named_parameters() if p.requires_grad}
    optimizer=torch.optim.AdamW(trainable.values(),lr=args.lr)
    domains=torch.arange(3,device=args.device)
    mask=(torch.arange(WIDTH,device=args.device)[None,:]<torch.tensor(ACCOUNTS,device=args.device)[:,None])
    history=[]
    best_key=None
    for epoch in range(1,args.epochs+1):
        model.train()
        all_losses=[]
        for positions in np.array_split(rng.permutation(len(train)),(len(train)+args.batch-1)//args.batch):
            states=x[positions]
            decoded,prob=model(domains.repeat(len(positions)),states.reshape(-1,WIDTH))
            decoded=decoded.reshape(-1,3,WIDTH)
            mse=((decoded-states).square()*mask).sum()/(len(positions)*mask.sum())
            loss=mse+.001*(prob.mean(dim=0)-.5).square().mean()
            if epoch > args.warmup:
                point=decoded.detach().cpu().numpy()
                rows=[train[i] for i in positions]

                def objective(v):
                    requests=[reconstitute(row,vector) for row,vector in zip(rows,v,strict=True)]
                    scores=frozen.predict_many(requests)
                    return np.asarray(losses(scores,y[positions]))

                # The predictor stays frozen. Two-sided simultaneous perturbation uses
                # its actual forward outputs while supplying a numerical backward pass.
                direction=rng.choice((-1.,1.),size=point.shape)*mask.cpu().numpy()
                delta=.06
                better=objective(np.clip(point+delta*direction,0,1))
                worse=objective(np.clip(point-delta*direction,0,1))
                weight=np.array([.05,.3,.025])
                gradient=float(np.dot((better-worse)/(2*delta),weight))*direction
                estimated=torch.as_tensor(gradient,dtype=decoded.dtype,device=args.device)
                loss=loss+(estimated*(decoded-decoded.detach())).sum()/len(positions)
                all_losses.append((better+worse)/2)
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(trainable.values(),1.)
            optimizer.step()

        model.eval()
        with torch.no_grad():
            values,_=model(domains.repeat(len(valid)),vx.reshape(-1,WIDTH))
        values=values.reshape(-1,3,WIDTH).cpu().numpy()
        key=validate(valid,values,frozen)
        reconstruction=float(np.mean((values-vx.cpu().numpy())**2))
        rank_key=(*key,reconstruction)
        record=dict(epoch=epoch,validation_key=rank_key,
                    measured_objectives=np.mean(all_losses,axis=0).tolist() if all_losses else None)
        history.append(record)
        if epoch > args.warmup and (best_key is None or rank_key < best_key):
            best_key=rank_key
            best_epoch=epoch
            best={n:p.detach().cpu().clone() for n,p in trainable.items()}
        if epoch % 5 == 0 or epoch==1 or epoch==args.epochs:
            print(json.dumps(record),flush=True)
    with torch.no_grad():
        for name,parameter in trainable.items():
            parameter.copy_(best[name])
    model.save_endpoints(args.output)
    meta=dict(kind=args.kind,predictor_sha256=frozen.sha256,dev_sha256=digest(args.data/"manifest.json"),
              train_rows=len(train),validation_rows=len(valid),
              trainable=sum(p.numel() for p in trainable.values()),total=sum(p.numel() for p in model.parameters()),
              dtype="float32",device=torch.cuda.get_device_name(args.device) if args.device.startswith("cuda") else "CPU",
              max_allocated_bytes=torch.cuda.max_memory_allocated() if args.device.startswith("cuda") else None,
              max_reserved_bytes=torch.cuda.max_memory_reserved() if args.device.startswith("cuda") else None,
              best_epoch=best_epoch,selection_key=best_key,seed=args.seed,epochs=args.epochs,warmup=args.warmup,
              torch=str(torch.__version__))
    if args.base:
        meta.update(base=str(args.base),base_sha256=file_digest(args.base/"model.safetensors"))
    for name,content in (("fit.json",meta),("history.json",history)):
        (args.output/name).write_text(json.dumps(content,indent=2)+"\n")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind",choices=("mlp","lora"))
    for name in ("data","predictor","output"):
        p.add_argument(name,type=Path)
    p.add_argument("--base",type=Path)
    p.add_argument("--device",default="cuda")
    p.add_argument("--lr",type=float,default=.0003)
    p.add_argument("--epochs",type=int,default=36)
    p.add_argument("--warmup",type=int,default=12)
    p.add_argument("--batch",type=int,default=24)
    p.add_argument("--seed",type=int,default=6130)
    a=p.parse_args()
    if a.epochs<=a.warmup or (a.kind=="lora")!=(a.base is not None):
        p.error("Require consequence epochs after warmup and the local CLIP base for LoRA")
    fit(a)


if __name__=="__main__":
    main()
