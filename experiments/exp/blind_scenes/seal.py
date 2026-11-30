"""Draw a private blind scenario roster and issue its public hash commitment."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets

from blind_scenes.channel import HERE


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def flags(node, start, stop, spacing, dscp=None):
    result = {f"*.{node}.startTime": f"{start}ms", f"*.{node}.stopTime": f"{stop}ms",
              f"*.{node}.sendInterval": f"{spacing}us"}
    if dscp is not None:
        result[f"*.{node}.dscp"] = str(dscp)
    return result


def ceiling(start, stop, bps):
    return {"*.upf.dnPpp.ingressTC.capacitySchedule":
            f"[{{atMs: {start}, bps: {bps}}}, {{atMs: {stop}, bps: 3000000}}]"}


def build(rng, identifier):
    outer = json.loads((HERE / "dev-manifest.json").read_text())
    template = outer["scenarios"][0]
    cases = []
    seeds = iter(rng.sample(range(100_000, 900_000), 16))

    def add(family, tick, overrides):
        scenario_id = "episode-" + identifier()
        cases.append(dict(template, scenario_id=scenario_id, scenario_family=family, split="test",
                          split_group=f"r2-blind/{scenario_id}", seed=next(seeds),
                          source_time_ms=tick, source_time_ns=tick * 1_000_000,
                          valid_until_ms=tick + 60, valid_until_ns=(tick + 60) * 1_000_000,
                          evaluation_window_ms=[tick, tick + 500],
                          local_evaluation_window_ms=[tick, tick + 100], ini_overrides=overrides))

    for _ in range(3):
        tick = 20 * rng.randint(23, 32)
        add("stable", tick, {})

    for low, high in ((799, 830), (842, 854), (855, 869), (874, 905)):
        tick = 20 * rng.randint(24, 33)
        start = tick + rng.randint(-64, 13)
        end = min(1240, tick + rng.randint(391, 550))
        add("critical-wired", tick, flags("NE1.app[0]", start, end, rng.randint(low, high), 46))

    for _ in range(2):
        tick = 20 * rng.randint(24, 33)
        start = tick + rng.randint(-17, 17)
        stop = tick + rng.randint(451, 510)
        add("similar-wired-video", tick, flags("NE1.app[0]", start, stop, rng.randint(477, 520), 34))
        add("similar-core-video", tick, ceiling(start, stop, rng.randint(375, 440) * 1000))

    for direction in ("core-to-wired", "wired-to-core"):
        for _ in range(2):
            tick = 20 * rng.randint(27, 35)
            early = tick - rng.randint(29, 115)
            crossover = tick + rng.randint(133, 289)
            late = tick + rng.randint(408, 500)
            overlap = rng.randint(-30, 49)
            windows = ((early, crossover), (crossover + overlap, late))
            cwin, wwin = windows if direction == "core-to-wired" else windows[::-1]
            load = ceiling(*cwin, rng.randint(440, 920) * 1000)
            load.update(flags("NE1.app[0]", *wwin, rng.randint(810, 875), 46))
            obs_start = tick + rng.randint(-75, 25)
            load.update(flags("gnb1.app[0]", obs_start, tick + rng.randint(233, 497),
                              rng.randint(213, 341)))
            add(direction, tick, load)

    tick = 20 * rng.randint(24, 34)
    start = tick - rng.randint(23, 91)
    add("radio-overlap", tick, {**flags("gnb1.app[0]", start, tick + rng.randint(339, 488),
                                       rng.randint(177, 260)),
                               **ceiling(tick + 103, tick + rng.randint(320, 473),
                                         rng.randint(760, 940) * 1000)})
    rng.shuffle(cases)
    return dict(outer, release="r2-blind-v1", status="frozen_private", scenarios=cases)


def verify(private, receipt):
    data = json.loads(receipt.read_text())
    private_file = private / "manifest.json"
    if data["manifest_sha256"] != digest(private_file) or (
        data["contract_sha256"] != digest(HERE / "asof-contract.json")
    ):
        raise ValueError("The private scenario roster or contract differs from its public seal")
    return private_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    args.private.mkdir(mode=0o700)
    manifest = build(secrets.SystemRandom(), lambda: secrets.token_hex(12))
    with (args.private / "manifest.json").open("x") as file:
        json.dump(manifest, file, indent=2)
    public = dict(schema_version="blind-roster-seal/1", release="r2-blind-v1",
                  manifest_sha256=digest(args.private / "manifest.json"),
                  contract_sha256=digest(HERE / "asof-contract.json"),
                  disclosure="commitment only; scene parameters and labels restricted to evaluation")
    with args.receipt.open("x") as file:
        json.dump(public, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
