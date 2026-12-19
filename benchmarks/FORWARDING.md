# Following a 4 KiB reply from the codec to the socket

The [v0.4 study](PROOFS.md) found a higher 4 KiB p99 in a short run.
We measured the cost of copying independently of TCP, then ran 116
socket trials to check the forwarding changes and a wider SIMD loop.
These measurements use binary frames, one native epoll worker and the
same load generator for both servers in each pair.

## One hot buffer

The [microbenchmark](forward.c) calls the exported Rattle handler through
the hosted ABI. CPU time includes its session mutex, frame parsing,
masking, key restoration and checks on the returned lengths. Buffers
stay hot. There is no network traffic. Each path runs a million calls
per sample, in rotating order over nine rounds. The program checks the
final bytes after each sample. The inline payload alternates between
two known values so the benchmark needs no full-buffer reset.

| Median worker CPU ns/call | [32-byte step](../results/forward-public.csv) | [64-byte experiment](../results/forward-wide.csv) |
| --- | ---: | ---: |
| Inline reply | 47.12 | 48.91 |
| Inline reply followed by a 4,100-byte copy | 64.68 | 75.03 |
| Separate output forced by a trailing frame byte | 49.64 | 52.62 |

The extra copy added 17.56 ns to the median in this experiment. The
separate-output path decodes directly into the destination. It also
inspects the next incomplete frame. These numbers do not estimate a
cold cache or the cost of copying into the kernel.

## Paired socket trials

Five seconds per server per round after 350 ms warmup, without perf.
Each arrow compares medians. Wins count paired throughput improvements.
CPU includes time charged to the worker in kernel mode. Wait counts
runnable time spent on the scheduler queue. Both are per verified reply
including warmup. Each latency is the median of the trial p99 values.

| Comparison | Replies/s | Change | Wins | p99 µs | CPU ns | Wait ns |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [v0.3 → previous v0.4](../results/4k-control.json) | 416,831 → 427,469 | +2.6% | 4/8 | 234 → 218 | 1402 → 1397 | 18.6 → 5.0 |
| [Previous → forwarding core](../results/4k-relay.json) | 444,322 → 424,375 | −4.5% | 3/8 | 176 → 215 | 1331 → 1403 | 6.2 → 9.5 |
| [v0.1 → forwarding core](../results/4k-history.json) | 358,656 → 389,947 | +8.7% | 4/6 | 434 → 283 | 1596 → 1484 | 81.4 → 26.2 |
| [Previous → public API](../results/4k-final.json) | 377,582 → 379,467 | +0.5% | 4/8 | 346 → 299 | 1528 → 1519 | 38.9 → 30.7 |

The v0.3 control did not reproduce the higher p99 in the earlier
four-round study. The historical comparison includes large changes in
scheduler wait. On this shared host, CPU affinity separates server and
client but cannot reserve the cores. Other builds ran on the host
during measurement. The 4 KiB tail-latency question remains open.

## Why keep the 32-byte loop?

The [initial forwarding profile](../results/relay-perf.json) measured
725 → 738 user instructions per 4 KiB reply. The two batched cases
used fewer instructions, 269 → 260 at 126 B × 32 and 141 → 130 at
64 B × 64. These short trials used four pairs per workload.

We then [compared](../results/wide-perf.json) the public API build
with an additional verified 64-byte in-place step. On this machine
the generated code used two 256-bit vector operations. In six pairs
with perf, 4 KiB replies took 743 → 699 user instructions but 407 → 406
user cycles. Throughput rose 0.6% (4/6) at 4 KiB and fell 6.5% (3/6)
at 64 B. The isolated inline measurement also rose. We reverted the
wider step and kept its source revision and measurements for review.

## Reproduce

Use the [Linux toolchain](../README.md#quick-start) and an absolute
`RATTLE_ROOT`. This machine used a Ryzen AI MAX+ 395, Linux
7.2.15-1-omarchy and Rattle `3237c149`. The server used CPU 10 and the
Go client used CPUs 11–15. They were on distinct physical cores and
shared a last-level cache. The script below uses Bash, a full Git
checkout and a fresh directory for binaries. See the [measurement
method](../BUFFERS.md#method-and-reproduction) for counter scope.

```bash
./tools/build-load
mkdir -p build/fwd
for rev in a411976 d7f6135 6399495 25f7f17 8fee72b 23514f7; do
  git worktree add --detach build/fwd/src "$rev"
  build/fwd/src/bazelw build //:ws_echo //:ws_wire //:ws_ring
  mkdir -p "build/fwd/$rev"
  cp build/fwd/src/bazel-bin/{ws_echo,ws_ring} "build/fwd/$rev/"
  if [[ $rev == 8fee72b || $rev == 23514f7 ]]; then
    build/fwd/src/bazelw build //:forward_bench
    cp build/fwd/src/bazel-bin/forward_bench "build/fwd/$rev/"
  fi
  git worktree remove build/fwd/src
done

for rev in 8fee72b 23514f7; do
  taskset -c 10 "build/fwd/$rev/forward_bench" >"build/fwd/$rev.csv"
done

compare_forwarding() {
  local before=$1 after=$2 name=$3
  shift 3
  python3 -B compare.py --baseline "build/fwd/$before" --candidate "build/fwd/$after" \
    --first-cpu 10 --clients 11-15 --connections 32 --case 4096 1 \
    --out "build/fwd/$name.json" "$@"
}
compare_forwarding d7f6135 6399495 4k-control --rounds 8 --seconds 5
compare_forwarding 6399495 25f7f17 4k-relay --rounds 8 --seconds 5
compare_forwarding a411976 25f7f17 4k-history --rounds 6 --seconds 5
compare_forwarding 6399495 25f7f17 relay-perf --rounds 4 --seconds 1 --perf \
  --case 64 1 --case 126 32 --case 64 64
compare_forwarding 8fee72b 23514f7 wide-perf --rounds 6 --seconds 2 --perf --case 64 1
compare_forwarding 6399495 8fee72b 4k-final --rounds 8 --seconds 5
python3 -B compare.py --report results/4k-final.json
```
