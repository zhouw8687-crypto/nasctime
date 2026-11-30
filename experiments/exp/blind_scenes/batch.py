"""Pin every method before any private simulation and score identical cases."""

import argparse
import json
from pathlib import Path
import re

from blind_scenes.export import export
from blind_scenes.score import PREFERENCES, check, score


def prepare(index, out):
    declared = json.loads(index.read_text())
    methods = {}
    for row in declared["methods"]:
        name = row["name"]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name in methods:
            raise ValueError("Method names must be unique and path-safe")
        bundle = (index.parent / row["bundle"]).resolve()
        lock = (index.parent / row["lock"]).resolve()
        methods[name] = {"bundle": str(bundle), "freeze": check(bundle, lock)}
    if not methods:
        raise ValueError("No frozen methods")
    with (out / "pinned-methods.json").open("x") as file:
        json.dump(methods, file, indent=2, sort_keys=True)
        file.write("\n")


def run(out):
    plans = json.loads((out / "pinned-methods.json").read_text())
    audits = out / "audit"
    export(out / "sim", audits, private=True)
    summaries = {}
    for name, method in plans.items():
        target = out / name
        target.mkdir(mode=0o700)
        lock = target / "pinned-lock.json"
        lock.write_text(json.dumps(method["freeze"]))
        summaries[name] = score(audits, target, Path(method["bundle"]), lock, PREFERENCES, require_blind=True)
    (out / "summary.json").write_text(json.dumps(summaries, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="command", required=True)
    init = action.add_parser("prepare")
    init.add_argument("index", type=Path)
    init.add_argument("out", type=Path)
    finish = action.add_parser("after-simulation")
    finish.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.index, args.out)
    else:
        run(args.out)


if __name__ == "__main__":
    main()
