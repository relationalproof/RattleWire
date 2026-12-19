#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONOPTIMIZE
./bazelw build //:ws_echo //:ws_wire //:ws_ring
./tools/test-fast
python3 -B check_proof.py
python3 -B check_workers.py bazel-bin/ws_echo
python3 -B check_ring.py
