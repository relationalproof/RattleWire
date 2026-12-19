# Reply buffers and worker scaling

We compared the [previous server](https://github.com/relationalproof/RattleWire/tree/bad07a2)
with the [buffer changes](https://github.com/relationalproof/RattleWire/tree/d7e6494).
The Rattle compiler, standard library and listener policy stayed the same.
The [raw data](results/buffers.json) include 104 trials, executable hashes
and a separate memory experiment.

## Where the work went

In a preliminary `perf record` sample of one worker echoing batches of 64
binary frames of 64 bytes each, about one third of the samples landed in
Rattle's vector replacement code. The C host also built a fresh vector in
the Rattle parser and copied its contents into the host's reply array.

- [Pure Rattle](wire-runtime/src/lib.rt) now reuses 16 KiB of scratch space per worker.
  If a write blocks, the connection retains only the unsent suffix of a
  scratch-backed reply. A single complete binary frame can still be sent
  from the connection's input buffer.
- The [C host interface](src/wire.rt) lends its output slice directly to
  the parser for the duration of a call.
- [Batched binary frames](wire-core/src/websocket.rt) decode directly into their
  destination. The mask loop handles 32 bytes, then four bytes, then any
  remaining tail. A short output buffer suppresses the reply and closes
  the connection.

## Memory with 512 live WebSockets

One pure Rattle worker upgraded all clients. Each client then sent a batch
of 64 masked 64-byte messages. We read and checked every reply and kept
all connections open for the final snapshot.

| Process RSS (KiB) | Previous | Changed |
| --- | ---: | ---: |
| Listening | 592 | 608 |
| After upgrades | 5,840 | 5,752 |
| After all batches | 10,972 | 5,752 |

RSS after the batches fell by 5,220 KiB (47.6%). The previous process
retained an additional 5,132 KiB after the upgrades. The new process
showed no RSS increase at this resolution. These are individual
`/proc/PID/smaps_rollup` snapshots. They exclude kernel socket buffers
and do not quantify peak memory or the number of allocation calls.

## Throughput and CPU

All table entries compare previous → changed. Rates are median verified
replies/s. Latency is the median of the trial p99 values in microseconds
for **a whole batch**. Cycles are user-mode server cycles per reply.
Wins count rounds in which the changed server delivered a higher rate.
A size of zero selects HTTP health. The other rows use binary WebSockets.

| Host | Workers | Bytes × batch | Replies/s | Change | Wins | p99 µs | Cycles/reply |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Rattle | 1 | 0 × 1 | 215,183 → 227,972 | +5.9% | 4/4 | 407 → 367 | 544.9 → 525.8 |
| Rattle | 1 | 64 × 1 | 200,607 → 223,703 | +11.5% | 3/4 | 513 → 380 | 270.5 → 242.1 |
| Rattle | 1 | 4096 × 1 | 196,497 → 183,068 | -6.8% | 1/4 | 523 → 907 | 423.0 → 445.9 |
| Rattle | 1 | 64 × 64 | 11,738,674 → 12,161,171 | +3.6% | 3/4 | 491 → 464 | 30.1 → 27.3 |
| Rattle | 1 | 126 × 32 | 5,837,019 → 5,863,169 | +0.4% | 3/4 | 481 → 494 | 68.4 → 57.8 |
| Rattle | 1 | 1024 × 6 | 1,117,584 → 1,058,622 | -5.3% | 1/4 | 479 → 712 | 155.4 → 109.3 |
| Rattle | 4 | 64 × 1 | 711,134 → 697,720 | -1.9% | 1/4 | 525 → 575 | 262.8 → 258.9 |
| Rattle | 4 | 64 × 64 | 41,750,959 → 39,717,890 | -4.9% | 1/4 | 649 → 642 | 30.4 → 31.0 |
| Rattle | 8 | 64 × 1 | 1,197,969 → 1,218,074 | +1.7% | 4/4 | 147 → 142 | 321.1 → 322.8 |
| Rattle | 8 | 64 × 64 | 46,305,267 → 47,786,343 | +3.2% | 2/4 | 294 → 273 | 33.2 → 31.0 |
| io_uring | 1 | 0 × 1 | 244,937 → 229,152 | -6.4% | 1/4 | 355 → 376 | 353.0 → 328.6 |
| io_uring | 1 | 64 × 1 | 232,588 → 227,470 | -2.2% | 2/4 | 371 → 434 | 171.0 → 181.0 |
| io_uring | 1 | 64 × 64 | 11,890,439 → 12,166,472 | +2.3% | 2/4 | 562 → 595 | 41.5 → 31.7 |

### Interpreting the results

With six 1,024-byte messages per batch, user-mode cycles per reply fell
by 29.6% and instructions fell from 449 to 331. Throughput still dropped
5.3% and p99 rose. The independent cost of client masking, scheduling and
TCP processing is not captured by the user-mode server counters.

For 64-byte messages sent one at a time, increasing the worker count from
one to eight raised the new server's median throughput from 223,703 to
1,218,074 replies/s (5.44×). At eight workers, the change to buffering
alone measured +1.7%. The faster rates with 64 messages per write require
a different client workload and have batch latency. These runs do not
show a 10× runtime speedup.

### Follow-up without performance counters

The one-worker 64-byte improvement and 4,096-byte slowdown warranted a
second experiment. We kept the same CPU placement and 64 connections,
disabled perf and used [eight rounds of two seconds](results/buffers-recheck.json)
for each size. Clients waited for one reply before sending again.

| Bytes | Previous replies/s | Changed replies/s | Change | Wins | p99 µs |
| --- | ---: | ---: | ---: | ---: | ---: |
| 64 | 228,592 | 226,826 | −0.8% | 4/8 | 355 → 398 |
| 4,096 | 194,260 | 199,600 | +2.7% | 6/8 | 561 → 440 |

Both rate differences changed direction. The earlier 64-byte gain and
4,096-byte regression were not reproducible. The 64-byte p99 was higher
in this repeat. The independent memory check reproduced the final RSS
values exactly. Reduced memory retention is the clearest benefit.

## Method and reproduction

- AMD Ryzen AI MAX+ 395, Linux 7.2.15-1-omarchy, Rattle revision
  `3237c1496bb7566637d2bacf51c67d8c984d4e56`. Each server used the first
  N CPUs (starting at CPU 0). The same Go client on CPUs 8–15 maintained
  64 loopback connections. Server and client ran on different physical
  cores. The original [backend report](RESULTS.md) used different CPU
  placement and connection counts.
- Four rounds, each with 350 ms of warmup and one timed second per
  configuration. Each pair used fresh processes and alternated order.
  Round-robin epoll used 1, 4 or 8 workers. The experimental io_uring
  host used one worker and a completion limit of 64.
- `perf stat` attached to the server during each client process. Counters
  cover setup, warmup, the timed run and client exit. We divide each
  trial's user-mode cycles and instructions by the sum of its warmup and
  timed replies, then take the median. Kernel work is excluded from the
  counters. Rates and percentiles exclude warmup. Busy clients, scheduling
  and other work on this shared machine can affect these short trials.
- The memory experiment runs once per version, independently of perf.

Read the stored data with `python3 -B compare.py --report results/buffers.json`.
For a fresh run, set an absolute `RATTLE_ROOT` as in the
[quick start](README.md#quick-start) and use a full Git checkout.

```sh
export RATTLE_ROOT="$(realpath "$RATTLE_ROOT")"
mkdir -p build
git worktree add --detach build/previous bad07a2
build/previous/bazelw build //:ws_echo //:ws_wire //:ws_ring
mkdir -p build/baseline
cp build/previous/bazel-bin/{ws_echo,ws_ring} build/baseline/
git worktree remove build/previous
./test.sh
python3 -B compare.py --perf
python3 -B compare.py --report build/comparison.json
python3 -B compare.py --case 64 1 --case 4096 1 --rounds 8 --seconds 2 --out build/recheck.json
```

Omit `--perf` for timing and memory only. Use `--first-cpu` and
`--clients` to adapt CPU placement. The test requires capacity for
512 open connections. A fresh run compares the baseline with your
current checkout.
