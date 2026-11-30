#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 6 ]]; then
    echo "Usage: bash $0 SIMU5G RUNTIME SEALED_PRIVATE PUBLIC_RECEIPT FROZEN_METHODS_INDEX NEW_PRIVATE_OUT" >&2
    exit 2
fi
here="$(cd "$(dirname "$0")" && pwd)"
exp="$(dirname "$here")"
sim="$(realpath "$1")"
runtime="$(realpath "$2")"
private="$(realpath "$3")"
receipt="$(realpath "$4")"
methods="$(realpath "$5")"
out="$(realpath -m "$6")"
python="${ASOF_PYTHON:-python3}"
cd "$exp"
case "$(stat -c '%a' "$private")" in 700) ;; *) echo "Seal directory must have mode 0700" >&2; exit 2 ;; esac
umask 077
mkdir "$out"
"$python" -B -m blind_scenes.batch prepare "$methods" "$out"
manifest="$("$python" -B -c 'from pathlib import Path; import sys; from blind_scenes.seal import verify; print(verify(*(Path(arg) for arg in sys.argv[1:])))' "$private" "$receipt")"
bash "$exp/semantic_scenarios/run.sh" "$sim" "$runtime" "$out/sim" --manifest "$manifest" --split test --jobs 8
"$python" -B -m blind_scenes.batch after-simulation "$out"
