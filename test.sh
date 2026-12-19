#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONOPTIMIZE
./bazelw build //wire-core:wire_core //examples/embedded:embedded //:ws_echo //:ws_wire //:ws_ring //:wire_test
./tools/test-fast
bazel-bin/examples/embedded/embedded
bazel-bin/wire_test
python3 -B check_proof.py
python3 -B check_workers.py bazel-bin/ws_echo
python3 -B check_ring.py
