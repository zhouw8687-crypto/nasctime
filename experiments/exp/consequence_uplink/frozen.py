"""Use the teacher group's byte-verified downstream predictor and action selector."""

import json
from pathlib import Path

import numpy as np
from causal_teacher import policy

from .dataset import digest
from .effects import IDS, KEYS


class Frozen:
    def __init__(self, folder):
        info=json.loads((folder/"freeze.json").read_text())
        weights=folder/"model.npz"
        self.sha256=digest(weights)
        if self.sha256!=info["model_sha256"]:
            raise ValueError("Teacher checkpoint digest changed")
        source=Path(policy.__file__).parent
        for name in ("policy.py","contract-v2.json"):
            if digest(source/name)!=info["source_sha256"][name]:
                raise ValueError(f"Teacher predictor source mismatch for {name}")
        self.development_sha256=info["development_sha256"]
        self.model=policy.FrozenPredictor(weights)
        self.threshold=float(info["threshold"])

    def array(self, estimates):
        if estimates is None:
            return None
        return np.asarray([[item["feasible_score"] if item["feasible"] or
                            item["feasible_score"] < self.threshold else 0.,
                            *[item[key] for key in KEYS]]
                           for item in (estimates[name] for name in IDS)])

    def predict(self, model_input):
        return self.array(self.model.predict(model_input))

    def predict_many(self, inputs):
        return np.asarray([self.predict(view) for view in inputs])

    def choose(self, model_input, preference):
        estimates=self.model.predict(model_input)
        result=policy.choose_action(model_input,estimates,preference)
        return IDS.index(result["action_id"]), self.array(estimates)
