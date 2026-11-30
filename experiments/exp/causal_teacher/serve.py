"""Read causal inputs as JSON lines and emit decisions for a local adapter."""

import argparse
import json
from pathlib import Path
import sys

from .evaluate import load_frozen
from .policy import PREFERENCES, choose_action


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--preference", choices=PREFERENCES, default="balanced")
    args = parser.parse_args()
    predictor = load_frozen(args.model)
    for line in sys.stdin:
        if not line.strip():
            continue
        model_input = json.loads(line)
        estimates = predictor.predict(model_input)
        decision = choose_action(model_input, estimates, args.preference)
        print(json.dumps({**decision, "estimates": estimates}, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
