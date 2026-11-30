"""Source copied as policy.py into each frozen, label-free blind bundle."""

import json
from pathlib import Path
import os

from consequence_uplink.asof import flatten,nested
from consequence_uplink.effects import IDS, WEIGHTS, active_index
from consequence_uplink.frozen import Frozen
from consequence_uplink.live import get_codec

HERE=Path(__file__).resolve().parent
EXTRA={"deadline_video": (.5,.03,.125), "resource_economy": (.075,.2,2.5)}


class Bundle:
    def __init__(self):
        config=json.loads((HERE/"deployment.json").read_text())
        self.frozen=Frozen(HERE/"predictor")
        self.codec=get_codec(config["kind"],HERE/"codec",os.environ.get("SEMANTIC_DEVICE","cuda"))

    def encode(self,domain,state):
        return self.codec.encoder.encode(domain,flatten(domain,state))

    def decode(self,domain,payload):
        return nested(domain,self.codec.decoder.decode(domain,payload))

    def estimates(self,view):
        return self.frozen.model.predict(view)

    def select(self,view,preference):
        if preference in WEIGHTS:
            result=self.frozen.model.select(view,preference)
            return result["action_id"] if result["fallback_reason"] is None else None
        estimates=self.estimates(view)
        active=IDS[active_index(view["active_action"])]
        if estimates is None:
            return None
        eligible=[name for name,value in estimates.items() if value["feasible"]]
        benefit,ran,wire=EXTRA[preference]
        return min(eligible,default=None,key=lambda name:(
            -benefit*estimates[name]["video_on_time"]+ran*estimates[name]["ran_blocks"]
            +wire*estimates[name]["branch_bit_hops"], name!=active, name,
        ))


def make_policy():
    return Bundle()
