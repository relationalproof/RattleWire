# v0.3 runtime measurements

## Investigating the 4 KiB regression

The [v0.2 timing repeat](HANDLERS.md) lost 6.5% against v0.1. We saved
both binaries, checked their hashes and repeated the test before changing
the runtime. Each pair used the same load generator, 32 persistent
connections, one pure Rattle epoll worker and one 4096-byte binary
message per write. Rates and p99 values are medians across trials.

| Comparison | CPU | Perf | Replies/s | Change | Faster pairs | p99 µs |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| [v0.1 → v0.2 repeat](../results/handlers-4k-perf.json) | 2 | yes | 456,354 → 455,613 | −0.2% | 5/8 | 153 → 135 |
| [v0.2 → local write cursor](../results/cursor-perf.json) | 2 | yes | 366,036 → 394,676 | +7.8% | 4/6 | 256 → 222 |
| [v0.1 → v0.3](../results/v03-4k.json) | 2 | no | 359,245 → 329,512 | −8.3% | 2/8 | 338 → 392 |
| [v0.1 → v0.3](../results/v03-sched.json) | 10 | no | 434,612 → 430,730 | −0.9% | 3/8 | 175 → 222 |
| [v0.2 → v0.3](../results/v03-perf.json) | 10 | yes | 423,994 → 441,775 | +4.2% | 5/6 | 224 → 178 |

The [write cursor change](https://github.com/relationalproof/RattleWire/commit/69ae57b)
keeps progress local until a nonblocking write stalls. The hosted adapter
then allowed both transports to share the same dispatch loop. Relative
to v0.2, the v0.3 native path used 779.0 vs 795.2 user-mode instructions
per 4 KiB reply. Cycles were 400.3 vs 397.7. For 64-byte messages the
cursor experiment lost 5.9% in throughput, while the later run gained
1.8%. The two CPU placements both showed worse 4 KiB p99 than v0.1
without perf. The regression remains open.

With the server on CPU 10 we measured its scheduling time independently
of perf. The median was 1.94 s for v0.1 and 1.96 s for v0.3 over a
workload of at least 3.35 s including warmup. CPU time per verified reply
rose from 1361 to 1376 ns. Two v0.3 trials spent 127 and 169 ms runnable
but waiting for a CPU. These runs do not establish the maximum sustainable
rate of a saturated worker.

### Client control

We also replaced only the client's masking loop. A [Go microbenchmark](../results/client-mask.txt)
reduced median time to mask one 4096-byte payload from 2315 to 504 ns.
The [same-server comparison](../results/v03-clients.json) fell from
395,860 to 296,840 replies/s with that change. The word client won
one of six pairs, and worker run queue time rose from 31 to 117 ns
per reply. Both clients slowed during the run. The difference in
scheduling makes the size of the effect uncertain.

With the word client on both sides, [eight more pairs](../results/v03-word.json)
measured 396,715 replies/s on v0.1 and 330,803 on v0.3 (−16.6%).
Median p99 rose from 241 to 471 µs. The v0.3 worker spent 75 ns per reply
waiting on the run queue versus 35 ns for v0.1. We kept the original
client for continuity. Changing the client did not resolve the regression.

## Backend comparison

Each cell in the workload columns gives **verified replies/s · p99 µs ·
worker CPU ns/reply**. The [64 trials](../results/v03-bench.json) include
a fourth workload with one connection. These are medians of four one-second
trials per configuration, each on CPU 10 with the original client. The
three columns below use 32 connections.

| Backend | HTTP health | WS 64 bytes | WS 4096 bytes | RSS KiB |
| --- | ---: | ---: | ---: | ---: |
| Native epoll | 454,580 · 170 · 1237 | 481,853 · 149 · 1140 | 450,831 · 161 · 1346 | 5,828 |
| Hosted epoll | 422,472 · 154 · 1325 | 503,356 · 130 · 1116 | 430,827 · 205 · 1356 | 13,800 |
| io_uring limit 1 | 468,684 · 108 · 1290 | 463,318 · 140 · 1239 | 412,603 · 189 · 1502 | 14,256 |
| io_uring limit 64 | 507,996 · 128 · 1081 | 554,626 · 82 · 984 | 453,319 · 169 · 1239 | 14,260 |

The ring with a limit of 64 led native epoll by 15.1% on 64-byte frames
and 0.6% on 4096-byte frames. For the latter it had a slightly higher
p99. The hosted epoll control uses the same buffers, Rattle adapter and
application as the ring, so it is the closer comparison for the scheduling
change. A larger completion limit permits batching without a timer.

RSS was measured separately after each of 512 live WebSockets echoed a
batch of 64 messages of 64 bytes each. Native epoll shares output scratch
space and saves unsent bytes only when necessary. The host reserves 16 KiB
of output per connection. Its higher resident footprint and the limited
proof scope of the joined binary are reasons to keep native epoll as the
default. RSS excludes kernel socket buffers.

## Method and reproduction

All measurements used the same shared Linux x86-64 Ryzen AI MAX+ 395,
kernel 7.2.15-1-omarchy. Other jobs ran concurrently. We kept slow trials.
The version comparisons alternate the order of each pair. The backend
matrix rotates the starting backend each round. The server was pinned to
CPU 2 or 10 and the Go client to CPUs 3–7 or 11–15 respectively. Each
trial starts a new server. We exclude the 350 ms warmup from throughput
and latency. CPU costs divide counters by all verified replies including
warmup. Linux `schedstat` covers the worker's scheduled time including
kernel work charged to that thread. It excludes client work and work on
other threads. Perf measures user-mode server cycles and instructions.
The workload exercises the reference policy with binary forwarding enabled.

Build `ws_echo` and `ws_ring` for each revision using the
[baseline instructions](../BUFFERS.md#method-and-reproduction). Save the
two executables in each directory before switching builds.

| Directory | Source revision |
| --- | --- |
| `build/v01` | `a411976` |
| `build/v02` | `caef163` |
| `build/cursor03` | `69ae57b` |
| `bazel-bin` | `4888dc3` or this tree |

The current client uses the original byte loop. The experimental
[client revision](https://github.com/relationalproof/RattleWire/tree/c4861de)
contains the word loop and its tests. To reproduce both with Go 1.27.3
and perf available, run from the repository root.

```bash
./tools/build-load
cp build/load build/load-v02
git worktree add --detach build/mask-experiment c4861de
(
  cd build/mask-experiment
  ./tools/build-load
  taskset -c 1 go test -bench Mask4096 -benchtime=300ms -count 5 \
    benchmarks/load.go benchmarks/load_test.go
)
cp build/mask-experiment/build/load build/load-word
git worktree remove build/mask-experiment

common=(--connections 32 --case 4096 1 --rounds 8 --seconds 3)
first=(--first-cpu 2 --clients 3-7 --load build/load-v02)
second=(--first-cpu 10 --clients 11-15 --load build/load-v02)

python3 -B compare.py "${common[@]}" "${first[@]}" --baseline build/v01 \
  --candidate build/v02 --perf --out build/handlers-4k-perf.json
python3 -B compare.py "${first[@]}" --baseline build/v02 --candidate build/cursor03 \
  --connections 32 --case 4096 1 --case 64 1 --rounds 6 --seconds 2 --perf --out build/cursor-perf.json
python3 -B compare.py "${common[@]}" "${first[@]}" --baseline build/v01 --out build/v03-4k.json
python3 -B compare.py "${common[@]}" "${second[@]}" --baseline build/v01 --out build/v03-sched.json
python3 -B compare.py "${second[@]}" --baseline build/v02 --connections 32 \
  --case 4096 1 --case 64 1 --rounds 6 --seconds 1 --perf --out build/v03-perf.json
python3 -B bench.py --cpu 10 --clients 11-15 --rounds 4 --seconds 1 \
  --load build/load-v02 --out build/v03-bench.json
python3 -B compare.py --baseline bazel-bin --baseline-load build/load-v02 --load build/load-word \
  --first-cpu 10 --clients 11-15 --connections 32 --case 4096 1 --rounds 6 --seconds 2 \
  --out build/v03-clients.json
python3 -B compare.py "${common[@]}" --first-cpu 10 --clients 11-15 \
  --baseline build/v01 --load build/load-word --out build/v03-word.json
```

Review the archived data with `python3 -B bench.py --report results/v03-bench.json`.
Use `python3 -B compare.py --report` with each of the other JSON files.
