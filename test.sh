#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONOPTIMIZE
./bazelw build //wire-core:wire_core //wire-server:wire_server \
    //tests/codecs:codecs //tests/handlers:handler_checks \
    //examples/embedded:embedded //examples/handlers:handlers \
    //:rattlewire //:ws_echo //:ws_wire //:ws_ring //:wire_test
./tools/test-fast
bazel-bin/examples/embedded/embedded
bazel-bin/tests/codecs/codecs
bazel-bin/rattlewire --help | grep -Fq "GET /health"
python3 -B check.py bazel-bin/rattlewire
python3 -B check_handlers.py
bazel-bin/wire_test
python3 -B check_proof.py
python3 -B check_workers.py bazel-bin/ws_echo
python3 -B check_ring.py
