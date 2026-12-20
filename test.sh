#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONOPTIMIZE
./bazelw build //wire-core:wire_core //wire-server:wire_server \
    //tests/transfer:transfer_checks //experimental/completion:checks \
    //experimental/completion:completion_wire //experimental/completion:ws_completion \
    //tests/codecs:codecs //tests/handlers:handler_checks \
    //tests/handlers:checks_host_wire //tests/handlers:checks_host \
    //examples/handlers:handlers_host_wire //examples/handlers:handlers_host \
    //examples/embedded:embedded //examples/handlers:handlers \
    //:rattlewire //:ws_echo //:ws_wire //:ws_ring //:wire_test //:forward_bench
./tools/test-fast
bazel-bin/examples/embedded/embedded
bazel-bin/tests/codecs/codecs
bazel-bin/tests/transfer/transfer_checks
bazel-bin/experimental/completion/checks
bazel-bin/rattlewire --help | grep -Fq "GET /health"
python3 -B check.py bazel-bin/rattlewire
python3 -B -m benchmarks.check_capacity --native
python3 -B check_handlers.py
python3 -B check_conformance.py
bazel-bin/wire_test
bazel-bin/forward_bench >build/forward-smoke.csv
bazel-bin/forward_bench --alignment >build/alignment-smoke.csv
python3 -B check_proof.py --jobs "${RATTLEWIRE_PROOF_JOBS:-1}"
python3 -B check_workers.py bazel-bin/ws_echo
python3 -B check_ring.py
python3 -B check_completion.py
