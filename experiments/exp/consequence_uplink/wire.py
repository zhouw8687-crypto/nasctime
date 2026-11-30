"""Canonical reports and fixed-width codecs for the causal teacher contract."""

from dataclasses import dataclass
from math import expm1, log1p
from struct import pack, unpack

from control_reporting.reporting import DOMAIN_IDS, FRAME_VERSION, HEADER
from integrated_review.uplink import Codec

CONTRACT_VERSION = "causal-outcome-v2"
PERIOD = 20_000_000
TTL = 60_000_000
HOLD = 500_000_000
PROPAGATION = dict(ran=5_000_000, transport=12_000_000, core=25_000_000)
WIDTH = 9
NAMES = ("ran", "transport", "core")
PATHS = ("direct", "detour")
ACTION_KEYS = ("path_id", "ran_bands", "upf_video_rate_bps")
RATES = (0, 1, 2, 3, 5, 8, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200)
MAX_BITS = 4_000_000
ACCOUNTS = (2, 9, 3)


@dataclass(frozen=True)
class Frame:
    domain: str
    source_ns: int
    valid_until_ns: int
    arrival_ns: int
    wire: bytes

    @property
    def bits(self):
        return len(self.wire) * 8


def frame(codec, domain, when, payload, arrival):
    return Frame(domain, when, when + TTL, arrival,
                 HEADER.pack(FRAME_VERSION, codec.codec_id, codec.version, DOMAIN_IDS[domain], when) + payload)


def received(codec, frame):
    header = HEADER.unpack_from(frame.wire)
    if header != (FRAME_VERSION, codec.codec_id, codec.version, DOMAIN_IDS[frame.domain], frame.source_ns):
        raise ValueError("Wrong codec, version, domain or source stamp")
    return dict(source_ns=frame.source_ns, arrival_ns=frame.arrival_ns, valid_until_ns=frame.valid_until_ns,
                fields=codec.decoder.decode(frame.domain, frame.wire[HEADER.size:]))


def nearest(x, step, cap):
    return max(0, min(cap, (x + step // 2) // step))


def ratio(x, top, log=False):
    raw = log1p(max(0, x)) / log1p(top) if log else x / top
    return min(1.0, max(0.0, raw))


def inverse(x, top, log=False):
    return round(expm1(x * log1p(top)) if log else x * top)


def band(depth):
    return int(depth >= 5) + int(depth >= 24)


def action_key(action):
    return tuple(action[k] for k in ACTION_KEYS)


def normalized(domain, state):
    if domain == "ran":
        v = [ratio(state["cell_max_bands"],32), ratio(state["ue0_backlog_bytes"],65535,True)]
    elif domain == "core":
        v = [ratio(state["offered_video_bps"],8e6), ratio(state["burst_bytes"],16384),
             ratio(state["capacity_bps"],8e6)]
    else:
        v = []
        for path in PATHS:
            v.extend((float(state[f"{path}_available"]), band(state[f"{path}_queue_packets"]) / 2,
                      ratio(state[f"{path}_control_bits"],MAX_BITS,True), ratio(state[f"{path}_bps"],200e6)))
        v.append(float(state["current_path"] == "detour"))
    return v + [0.] * (WIDTH-len(v))


def restored(domain, vector):
    if domain == "ran":
        a,b = vector[:2]
        return dict(cell_max_bands=inverse(a,32), ue0_backlog_bytes=inverse(b,65535,True))
    if domain == "core":
        a,b,c = vector[:3]
        return dict(offered_video_bps=inverse(a,8e6), burst_bytes=inverse(b,16384), capacity_bps=inverse(c,8e6))
    fields = {"current_path": PATHS[int(vector[8] >= .5)]}
    for index, path in enumerate(PATHS):
        a,b,c,d = vector[index * 4:index * 4 + 4]
        fields.update({f"{path}_available": a >= .5, f"{path}_queue_packets": (0,5,24)[round(2*b)],
                       f"{path}_control_bits": inverse(c,MAX_BITS,True), f"{path}_bps": inverse(d,200e6)})
    return fields


class Deterministic:
    def __init__(self, kind):
        self.kind = kind

    def encode(self, domain, state):
        if self.kind == "full":
            if domain == "ran":
                return pack("!BI", state["cell_max_bands"], state["ue0_backlog_bytes"])
            if domain == "core":
                return pack("!III", state["offered_video_bps"], state["burst_bytes"], state["capacity_bps"])
            return pack("!?", state["current_path"] == "detour") + b"".join(pack("!?III", state[f"{p}_available"], state[f"{p}_queue_packets"],
                                 state[f"{p}_control_bits"], state[f"{p}_bps"]) for p in PATHS)
        if domain == "ran":
            return pack("!I", (state["cell_max_bands"] << 24) | min(state["ue0_backlog_bytes"], 0xffffff))
        if domain == "core":
            return pack("!HBB", nearest(state["offered_video_bps"], 500, 65535),
                        nearest(state["burst_bytes"], 64, 255), nearest(state["capacity_bps"], 32_000, 255))
        value = int(state["current_path"] == "detour")
        for path in PATHS:
            depth = state[f"{path}_queue_packets"]
            bits = state[f"{path}_control_bits"]
            rate = state[f"{path}_bps"] / 1e6
            ri = min(range(len(RATES)), key=lambda i: abs(RATES[i] - rate))
            if self.kind == "rule":
                q, qwidth, b, bwidth = band(depth), 2, round(255*ratio(bits,MAX_BITS,True)), 8
            else:
                q, qwidth, b, bwidth = nearest(depth, 8, 15), 4, nearest(bits, 8000,63), 6
            for cell, width in ((int(state[f"{path}_available"]),1),(q,qwidth),(b,bwidth),(ri,4)):
                value = (value << width) | cell
        return pack("!I", value)

    def decode(self, domain, payload):
        if self.kind == "full":
            if domain == "ran":
                cap, backlog = unpack("!BI", payload)
                return dict(cell_max_bands=cap, ue0_backlog_bytes=backlog)
            if domain == "core":
                offer, burst, capacity = unpack("!III", payload)
                return dict(offered_video_bps=offer, burst_bytes=burst, capacity_bps=capacity)
            detour = payload[0]
            cuts = (unpack("!?III", payload[i:i+13]) for i in (1,14))
        elif domain == "ran":
            value, = unpack("!I", payload)
            return dict(cell_max_bands=value >> 24, ue0_backlog_bytes=value & 0xffffff)
        elif domain == "core":
            offer, burst, capacity = unpack("!HBB", payload)
            return dict(offered_video_bps=offer*500, burst_bytes=burst*64, capacity_bps=capacity*32_000)
        else:
            value, = unpack("!I",payload)
            detour = value >> 30
            cuts = []
            for off in (15,0):
                word = (value >> off) & 32767
                if self.kind == "rule":
                    depth, bits = (0,5,24)[(word >> 12)&3], inverse(((word >> 4)&255)/255,MAX_BITS,True)
                else:
                    depth, bits = 8*((word >> 10)&15), 8000*((word >> 4)&63)
                cuts.append((bool(word >> 14),depth,bits,RATES[word&15]*1_000_000))
        return {"current_path": PATHS[detour], **{f"{p}_{k}": item for p, cut in zip(PATHS,cuts,strict=True)
                for k,item in zip(("available","queue_packets","control_bits","bps"),cut,strict=True)}}


def codec_for(kind):
    endpoint = Deterministic(kind)
    return Codec({"full":31,"rule":32,"fixed":33}[kind], 1, endpoint, endpoint)
