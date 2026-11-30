#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 10 ]]; then
    echo "Usage: live.sh SIMU5G RUNTIME BUILD PREDICTOR MODEL_ROOT RESULTS PYTHON CODEC zero|inject EXECUTOR_NS" >&2
    exit 2
fi
sim=$1
runtime=$2
build=$3
predictor=$4
models=$5
out=$6
python=$7
codec=$8
profile=$9
executor=${10}
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here"
set +u
source "$runtime/omnetpp-6.4.0/setenv" -q
set -u
export LD_LIBRARY_PATH="$runtime/../conda-envs/nasctime/lib:$runtime/omnetpp-6.4.0/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export INET_ROOT="$runtime/inet" SIMU5G_ROOT="$sim"
mkdir "$out"
flags=()
if [[ "$profile" == inject ]]; then flags+=(--inject --executor-ns "$executor"); fi
if [[ "$codec" == mlp || "$codec" == lora ]]; then flags+=(--artifact "$models/$codec"); fi
pid=
trap 'if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi' EXIT
for scene in dual priority; do
    for seed in 0 1; do
        run="$out/$scene-$seed"
        mkdir "$run"
        "$python" -B -m consequence_uplink.live "$predictor" "$run" --codec "$codec" "${flags[@]}" > "$run/controller.log" 2>&1 &
        pid=$!
        for ((i=0;i<1000;++i)); do
            [[ -s "$run/port" ]] && break
            kill -0 "$pid" || break
            sleep .05
        done
        if [[ ! -s "$run/port" ]]; then cat "$run/controller.log" >&2; exit 1; fi
        overrides=(--*.gnb1.app[0].startTime=400ms --*.gnb1.app[0].stopTime=900ms
                   --*.NE1.app[0].startTime=400ms --*.NE1.app[0].stopTime=900ms)
        if [[ "$scene" == priority ]]; then overrides+=(--*.NE1.app[0].dscp=46 --*.NE1.app[0].sendInterval=750us); fi
        "$sim/bin/simu5g" -n "$build/ned" -l "$build/build/dualue" -f semantic_scenarios/scenarios.ini \
            -u Cmdenv -c SemanticScenariosPF -r 0 "--seed-set=$seed" "--result-dir=$run" \
            "--*.routeController.port=$(cat "$run/port")" "${overrides[@]}" > "$run/run.log" 2>&1 ||
            { tail -35 "$run/"{run,controller}.log; exit 1; }
        wait "$pid"
        pid=
        echo "$codec $profile $scene $seed"
    done
done
