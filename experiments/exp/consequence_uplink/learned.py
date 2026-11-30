"""Two device endpoints; only four serialized code bytes cross the boundary."""

import json
import os
from pathlib import Path

import numpy as np
import torch

from integrated_review.uplink import Codec
from semantic_uplink.learned import Autoencoder, file_digest
from .wire import NAMES, normalized, restored


class Encode:
    def __init__(self,model,kind,device):
        self.model,self.kind,self.device = model,kind,device

    @torch.inference_mode()
    def encode(self,domain,fields):
        ids = torch.tensor([NAMES.index(domain)],device=self.device)
        values = torch.tensor([normalized(domain,fields)],device=self.device)
        inputs = values.unsqueeze(-1) if self.kind == "lora" else values
        bits = (self.model(ids,inputs)[0] >= 0).cpu().numpy()
        return np.packbits(bits,bitorder="big").tobytes()


class Decode:
    def __init__(self,model,kind,device):
        self.model,self.kind,self.device = model,kind,device

    @torch.inference_mode()
    def decode(self,domain,payload):
        if len(payload) != 4:
            raise ValueError("Expected a four-byte code")
        ids = torch.tensor([NAMES.index(domain)],device=self.device)
        bits = np.unpackbits(np.frombuffer(payload,dtype=np.uint8),bitorder="big")
        values = torch.as_tensor(bits,dtype=torch.float32,device=self.device).reshape(1,32)
        inputs = values.reshape(1,4,8) if self.kind == "lora" else values
        return restored(domain,torch.sigmoid(self.model(ids,inputs)[0]).cpu().tolist())


def load(folder,device):
    meta = json.loads((folder/"fit.json").read_text())
    kind = meta["kind"]
    base = None
    if kind == "lora":
        base = Path(os.environ.get("SEMANTIC_BASE_MODEL",meta["base"]))
        if file_digest(base/"model.safetensors") != meta["base_sha256"]:
            raise ValueError("Checkpoint source changed")
    model = Autoencoder(kind,base,folder).to(device).eval()
    return Codec(34 if kind == "mlp" else 35,2,Encode(model.sender,kind,device),Decode(model.receiver,kind,device))
