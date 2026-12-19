# Native connection lifetime costs

The baseline is `1d659c2`. The candidate is `a269ce1`, which adds
registration keys, checked session reuse and timeout decisions.
Both runs use the same two native epoll executables and one load
generator. The baseline hash matches the candidate from the
[backpressure study](STREAMING.md#native-backpressure).

Each build served 32 persistent connections on one worker. For each
workload, four paired trials alternated the starting build. Each timed
interval lasted 1.5 seconds. The load generator checks all replies.
The WebSocket cases use unfragmented binary echo. The last row for each
CPU sends 64 messages per write. Rates and costs are per reply.
This workload measures the ongoing cost of event handling. It does
not measure the rate of opening and tearing down connections.

## Throughput and CPU

Medians from the [CPU 2 run](../results/native-lifetime.json) and
[CPU 10 repeat](../results/native-lifetime-repeat.json). Instructions
count user space only. CPU time and time runnable but waiting to be
scheduled come from the server task's schedstat counters.

| CPU | Workload | Replies/s before → after | Change | Faster pairs | Instructions | Worker CPU ns | Run queue ns |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | HTTP | 249,507 → 248,681 | -0.3% | 1/4 | 1,492 → 1,484 | 1,808 → 1,890 | 584 → 613 |
| 2 | WS 64 B | 319,385 → 277,432 | -13.1% | 1/4 | 415 → 402 | 1,619 → 1,721 | 244 → 351 |
| 2 | WS 4 KiB | 223,540 → 205,033 | -8.3% | 2/4 | 914 → 904 | 2,192 → 2,342 | 468 → 786 |
| 2 | WS 64 B × 64 | 9,827,433 → 11,988,979 | +22.0% | 3/4 | 133 → 132 | 46 → 43 | 16 → 10 |
| 10 | HTTP | 471,484 → 479,280 | +1.7% | 2/4 | 1,481 → 1,471 | 1,259 → 1,212 | 4 → 9 |
| 10 | WS 64 B | 471,889 → 509,671 | +8.0% | 3/4 | 406 → 391 | 1,166 → 1,124 | 14 → 4 |
| 10 | WS 4 KiB | 437,841 → 417,941 | -4.5% | 0/4 | 906 → 893 | 1,352 → 1,422 | 3 → 10 |
| 10 | WS 64 B × 64 | 25,012,652 → 25,027,673 | +0.1% | 2/4 | 133 → 132 | 24.81 → 25.23 | 0.17 → 0.12 |

The 4 KiB case lost throughput at both placements and won only two
of eight pairs. Median worker CPU time per reply rose 6.8% on CPU 2 and
5.2% on CPU 10. On CPU 10 the p99 latency rose from 149 µs to 236 µs
even though user instructions fell 1.4%. Investigate this workload
separately on isolated cores before drawing a conclusion about the cause.

The other rate changes were sensitive to placement. For example, the
22.0% increase for batched messages fell to 0.1% in the second run.
The large differences in scheduling delay make a general throughput
claim unreliable.

## Resident memory

The separate 512-peer [streaming probe](STREAMING.md) measured 8,432
KiB RSS before and 8,504 KiB after in both runs, a 72 KiB increase.
Startup RSS rose by 68–72 KiB. Native workers keep a registration key
in every slot, including vacant slots. These runs measure one worker
and exclude kernel socket memory.

## Reproduce

Build `//:ws_echo` at each revision with the same toolchain using the
[worktree approach](STREAMING.md). Place each executable in its own
directory. Run the comparison from this checkout with Linux perf
access and the listed CPU numbers available.

```sh
./tools/build-load
compare_lifetime() {
  python3 -B compare.py --baseline build/stream/1d659c2 --candidate build/stream/a269ce1 \
    --streaming-memory --first-cpu "$1" --clients "$2" --connections 32 --perf \
    --rounds 4 --seconds 1.5 --case 0 1 --case 64 1 --case 4096 1 --case 64 64 \
    --out "build/lifetime-$1.json"
}
compare_lifetime 2 3-7
compare_lifetime 10 11-15
python3 -B compare.py --report results/native-lifetime.json
python3 -B compare.py --report results/native-lifetime-repeat.json
```
