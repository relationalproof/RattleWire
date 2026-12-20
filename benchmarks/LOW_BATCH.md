# Where does a single WebSocket reply spend worker CPU time?

Linux charged **86.6–88.3% of worker CPU time to system time** in seven
loopback workloads. At the same system cost per reply, even eliminating
all user CPU would improve the number of replies per worker CPU second
by at most about 1.15× (the reciprocal of the system fraction). A 10×
gain on this metric would have to reduce system cost substantially.

This calculation says little about peak throughput. The worker used
4.33–5.05 CPU seconds over at least 8.35 seconds of load. It spent at
most 1.1 ns per reply waiting on the run queue. These task counters
alone cannot show how much time the CPU spent idle. A
[client scaling sweep](SATURATION.md)
also measured the logical CPU, including softirqs. With two client
cores the worker used around 60% while its CPU had almost no idle time.

## Single and mixed writes

One native epoll worker, 8,192 receive bytes, 32 persistent connections,
one Go client core and no fragmentation. The [mixed generator](MIXED.md)
counts logical messages in full batches. The 0% points use only singles.
The 64 B reference uses the fixed single-message generator.

| Payload | Batched share | Worker ns/reply | System CPU share | Worker busy ≤ | User cycles/reply | User instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 64 B | 0% | 3,669 | 86.7% | 60.5% | 561 | 419 |
| 1 KiB × 8 | 0% | 4,006 | 86.9% | 58.7% | 636 | 561 |
| 1 KiB × 8 | 10% | 3,704 | 86.8% | 58.1% | 575 | 544 |
| 1 KiB × 8 | 25% | 3,251 | 86.6% | 57.2% | 551 | 517 |
| 4 KiB × 2 | 0% | 5,000 | 88.3% | 52.4% | 749 | 921 |
| 4 KiB × 2 | 10% | 4,887 | 87.2% | 52.3% | 807 | 950 |
| 4 KiB × 2 | 25% | 4,720 | 86.8% | 51.9% | 848 | 994 |

Each row in the [profile](../results/low-batch.json) has three
independent passes, each with 350 ms of warmup and eight seconds of
timed load. Each pass starts a fresh worker and verifies replies.
Treat these as diagnostic observations. There is only one pass of
each kind per case.

1. Sample user cycles every 100,003 events with `perf record`.
   Keep symbol offsets and the unresolved count.
2. Count user cycles and instructions with `perf stat`. Divide by the
   verified messages in this pass, including warmup.
3. Run without perf. Read the worker's `/proc/PID/schedstat` before and
   after the client for scheduled CPU time and runnable wait. Normalize
   by this pass's own verified count including warmup. Divide worker
   CPU seconds by elapsed time plus 350 ms for an upper bound on busy
   fraction. The CPU window also includes setup and teardown.

The system share is `Δstime / (Δutime + Δstime)`
from `/proc/PID/stat` at 100 ticks/s.
The tick totals and scheduled CPU time agreed within 0.5% in every
case. The split is approximate and cannot identify which kernel code
ran. It excludes work charged to other tasks. The perf counters cover
user mode only.

## Reading the samples

Between 56.3% and 93.0% of user-cycle samples lacked usable symbols.
They remain in the denominator. Sampling near a system call can place
the recorded instruction pointer outside the user code. An unresolved
sample gives no evidence about the function or privilege level that
consumed the cycles.

For the archived executable, `wire_runtime::serve#02bb07fc80fe27f1`
starts at 0x10d80. Offsets 0x292a through 0x299b cover the in-place
[vector XOR loop](../wire-core/src/masking.rt), including its remainder
loop over 32-byte chunks. On singles this range held 13/7,858 samples
at 64 B, 200/7,630 at 1 KiB and 2,642/7,040 at 4 KiB. Masking is a
visible target for large frames. The results give little support for
prioritizing it across all sizes.

## Reproduce the profile

The host was a Ryzen 7 8745HS. Worker CPU 3 and client CPU 4 were on
different physical cores. Both cores, including siblings 11 and 12,
were reserved. Choose equivalent [isolated CPUs](SCHEDULING.md) for
your host. The collector checks placement and needs permission to
sample cycles and count user-mode events for its own worker. To
explore on shared CPUs, use `--isolation observe`.

```sh
./bazelw build //:ws_echo
./tools/build-load
export GOMAXPROCS=1
python3 -B -m benchmarks.hotspots --low-batch --cpu 3 --clients 4 \
  --seconds 8 --isolation require --out build/low-batch.json

# Replay the checked-in observations without perf or the binaries.
python3 -B -m benchmarks.hotspots --report results/low-batch.json

# Verify symbol and addresses before interpreting offsets on another build.
sha256sum bazel-bin/ws_echo build/load
nm -S bazel-bin/ws_echo | grep 'wire_runtime::serve#'
objdump -d -Mintel --start-address=0x136aa --stop-address=0x1371c bazel-bin/ws_echo
```

## Testing a socket-specific receive call

The baseline uses `TcpStream::read`. The candidate uses the Rattle
Linux wrapper `recvfrom_no_address` with zero flags on normal readable
events. The post-FIN drain, buffering, parser, send path and event
policy stay the same. Both versions still make a receive system call.
This experiment tests whether switching the call is enough to help
single-message workloads.

We ran an [A/A control](../results/recv-control.json) followed by the
[A/B comparison](../results/recv-comparison.json) on the same reserved
cores, without perf. Each stage alternates order over six pairs per
payload, with three seconds per trial and the same 32-connection
client. Each change is the median of the six within-pair ratios minus
one. CPU per reply includes verified warmup messages.

| Single payload | A/A rate | A/B rate | Candidate wins | CPU/reply | p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 64 B | +0.03% | −0.04% | 3/6 | −0.81% | +0.01% |
| 1 KiB | −0.24% | −0.15% | 2/6 | −0.16% | +0.21% |
| 4 KiB | +0.25% | +0.05% | 3/6 | −0.92% | −0.10% |

**Keep the existing read path.** All cases passed the scheduling and
scatter checks. None showed a clear throughput gain. The candidate used
less CPU in all six 64 B and all six 4 KiB pairs, but only three of six
1 KiB pairs. The 4 KiB control also used less CPU in all six pairs,
with a smaller median change of −0.09%.

Absolute rates moved during the comparison. In the third 1 KiB pair
the baseline reached 153,194 replies/s after the candidate measured
144,584. That pair lost 5.62%, while the other five stayed within 1%.
Dividing the two overall rate medians gives −2.06% for 1 KiB. The
within-pair median is less sensitive to this shift. These runs used
one host and one client core. A follow-up should vary client CPU
capacity on reserved cores and check worker utilization before
drawing conclusions about a saturated server.

### Repeat the comparison

Use a clean checkout with the same Rattle toolchain. The
[experimental patch](recvfrom.patch) applies to the runtime at
`7533d0a`. The commands build it in a separate worktree. Keep the
same client and leave the receive capacity at its default.

```sh
./bazelw build //:ws_echo
./tools/build-load
export RATTLE_ROOT=$(realpath ../../rattle/rattle)
git worktree add --detach build/recv-src 7533d0a
git -C build/recv-src apply ../../benchmarks/recvfrom.patch
build/recv-src/bazelw build //:ws_echo
python3 -B check.py build/recv-src/bazel-bin/ws_echo

export GOMAXPROCS=1
compare_receive() {
  python3 -B compare.py --isolation require --first-cpu 3 --clients 4 \
    --connections 32 --rounds 6 --seconds 3 \
    --case 64 1 --case 1024 1 --case 4096 1 \
    --baseline bazel-bin --candidate "$1" --out "build/recv-$2.json"
}
compare_receive bazel-bin control && compare_receive build/recv-src/bazel-bin comparison

# Remove only this experiment from the separate checkout.
git -C build/recv-src apply -R ../../benchmarks/recvfrom.patch
git worktree remove build/recv-src

# Replay both archived runs.
python3 -B compare.py --report results/recv-control.json
python3 -B compare.py --report results/recv-comparison.json
```
