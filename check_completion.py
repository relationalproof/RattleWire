"""Exercise the experimental Rattle completion engine against real Linux I/O."""
import check_conformance
import check_ring

BINARY = "bazel-bin/experimental/completion/ws_completion"


if __name__ == "__main__":
    check_ring.run(BINARY, (1, 64, 256))
    check_conformance.run([(BINARY, 64)])
