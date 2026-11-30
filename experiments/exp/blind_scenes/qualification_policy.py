"""A 4-byte hold policy used solely to qualify the evaluator on development data."""


class Hold:
    def encode(self, domain, state):
        return b"\x00" * 4

    def decode(self, domain, payload):
        if domain == "ran":
            return {"max_bands": 24, "mac_backlog_bytes": 0}
        if domain == "core":
            return {"offered_video_bps": 2000000, "burst_bytes": 4120, "max_ip_rate_bps": 3000000}
        return {"current_path": "direct", "paths": {
            path: {"available": True, "queued_packets": 0, "control_queue_bits": 0,
                   "bottleneck_bps": rate}
            for path, rate in (("direct", 10_000_000), ("detour", 100_000_000))
        }}

    def select(self, view, preference):
        return None


def make_policy():
    return Hold()
