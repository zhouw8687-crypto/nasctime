"""Entry point copied into the scene team's frozen exact-reference bundle."""

from pathlib import Path

from causal_teacher.evaluate import load_frozen
from causal_teacher.policy import PREFERENCES, choose_action


class BrokerPolicy:
    def __init__(self, root):
        self.predictor = load_frozen(root)

    def select(self, view, preference):
        estimates = self.predictor.predict(view)
        if preference in PREFERENCES:
            decision = choose_action(view, estimates, preference)
            return decision["action_id"] if decision["fallback_reason"] is None else None
        if preference not in ("deadline_video", "resource_economy"):
            raise ValueError("unknown frozen preference")
        safe = [name for name, row in (estimates or {}).items() if row["feasible"]]
        if not safe:
            return None

        def score(name):
            row = estimates[name]
            video = row["video_on_time"] * .5
            transport = row["branch_bit_hops"] * 2.5
            ran = row["ran_blocks"]
            return video - .05 * transport - .03 * ran if preference == "deadline_video" else (
                .15 * video - transport - .2 * ran
            )

        return min(safe, key=lambda name: (-score(name), name))


def make_policy():
    return BrokerPolicy(Path(__file__).resolve().parent)
