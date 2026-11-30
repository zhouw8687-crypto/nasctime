# Round-two causal scene and independent evaluation

Use `asof-contract.json` as the report and action interface. The public `dev-manifest.json` contains eight small trajectories. `dev-increment-v0.2.0.json` adds 24 disjoint groups. Run the scenario manifests and export traces and outcomes as separate files.

~~~bash
cd /media/a100/data/zbw/nasctime-semantic-blind-20261130
d=/media/a100/data/zbw
sim="$d/simu5g17-qfi.nJ2rCJ/Simu5G-qos"
bash experiments/exp/semantic_scenarios/run.sh "$sim" "$d/nasctime" "$NEW_DEV" \
  --manifest blind_scenes/dev-manifest.json --split train validation --jobs 8
cd experiments/exp
python3 -B -m blind_scenes.export "$NEW_DEV" "$NEW_PUBLIC_EXPORT"
python3 -B -m unittest blind_scenes.test_asof
~~~

- The model reads only `model_input`. The evaluator handles the rest of the trace row, including the request token, decision time and all source/receipt timestamps. The exact causal inputs are not four-byte codec payloads.
- Four consecutive reporting ticks are available in the audit envelope. The selector sees only the newest arrived, strictly unexpired report for each domain. Report timestamps are in nanoseconds under an independent per-request rebased clock. The 100 ms offered-load estimate uses trailing source counters.
- The simulated transport uses 5/12/25 ms propagation and 60 ms TTL. Solver ticks are 20 ms, and the 500 ms label window begins at the actual action application tick. Eight joint actions, the common initial action and hold-active fallback are shared. Each matched codec emits four payload bytes per domain and tick, plus a 12-byte header. That is 19.2 kbit/s application-layer. An exact causal reference receives the same as-of fields without a rate-matched claim.
- The development outcome table is label-only. Requests may be joined by the opaque token outside inference. Do not expose the audit message envelope, raw case parameters, split labels or outcomes to the selector or use old held-out labels for fitting.

## Private evaluation

The evaluation operator packages each approved method in a directory with `policy.py`, the approved checkpoint and required bundle assets. `make_policy()` produces an object with `select(model_input, preference_id) -> action_id | None`. Compact methods also implement `encode(domain, state) -> bytes` and `decode(domain, payload) -> state`. Use stateless endpoints. The broker builds projections before it opens outcomes, uses distinct selector and codec instances, and bills in-flight frames outside selection. The broker does not sandbox arbitrary Python with the same local filesystem permissions.

~~~bash
python3 -B -m blind_scenes.score freeze "$BUNDLE" "$LOCK" --mode rate_matched
# Use --mode exact_reference exclusively for the uncompressed causal reference.
# Index shape: {"methods":[{"name":"codec-a","bundle":"...","lock":"..."}]}
bash blind_scenes/blind_run.sh "$sim" "$d/nasctime" "$SEALED_PRIVATE" \
  blind_scenes/blind-seal-v1.json "$METHODS_INDEX" "$NEW_PRIVATE_OUT"
~~~

The evaluator pins the method manifests before reading the sealed roster, verifies the public commitment and runs all requested methods over one set of raw simulator forks. A previously verified private fork export can be scored without rerunning Simu5G by an evaluation operator. Keep any run-level blind traces, decisions and labels outside training storage. The public seal states the content commitment and does not contain seeds, parameters or labels.