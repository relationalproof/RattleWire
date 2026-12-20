# Saturating one worker and batching across connections

**Two independently pinned client processes saturated the logical CPU
running native epoll.** On this host, raising the client budget from
one to two cores increased the median paired rate by 18.8–76.9%.
Moving from two to four gave no further gain. The server binary was
identical throughout this sweep.

The [completion limit sweep](LIMITS.md) reuses the four-client setup
to test eight caps and compare the experimental Rattle engine.

## Client placement

The [single-process control](../results/saturation/shared.json) let one
Go process run on one to four isolated CPUs and set `GOMAXPROCS` to
the CPU count. Even with four available CPUs the client consumed less
than one CPU second per second of load. With 64 B messages, median
throughput went from 165,461 to 162,242 replies/s and median p99 grew
from 378 to 2,513 µs. A wider affinity mask alone proved insufficient.
We ended this control after the 64 scaling trials.

The [pinned sweep](../results/saturation/scale.json) used one Go process
per client CPU, each with `GOMAXPROCS=1`. The coordinator split **32 total
persistent connections** as evenly as possible across processes. Each
connection waited for its reply before sending another request. The
HTTP case used `GET /health`. WebSocket cases used one masked binary
message per write. Every reply was checked.

| Workload | 1 core | 2 cores | 3 cores | 4 cores | Paired 1 → 2 | Paired 2 → 4 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| HTTP | 166,274 | 198,838 | 197,119 | 196,553 | +18.78% | −0.87% |
| WS 64 B | 164,498 | 201,364 | 199,226 | 200,377 | +22.00% | −0.43% |
| WS 1 KiB | 147,097 | 200,414 | 196,815 | 196,022 | +36.73% | −2.15% |
| WS 4 KiB | 106,051 | 187,237 | 181,840 | 181,272 | +76.89% | −3.23% |

Rates are median verified replies/s over four trials. Percentages use
the median of within-round ratios. Two clients beat one in every pair
across the four workloads. Median 4 KiB p99 fell from 589 to 324 µs.

### Where did the other 40% go?

The [single-client profile](LOW_BATCH.md) tracked CPU charged to the
worker thread. Linux also accounts for time on each logical CPU. At
two clients, the thread ran for about 60% of the load window while the
CPU recorded at most one idle or I/O wait tick per trial. Softirqs
accounted for much of the difference. Those counters include any softirq
on the CPU and do not isolate a particular network operation.

| Workload | CPU busy, 1 client core | CPU busy, 2 | Thread, 2 | Softirq, 2 | Client CPU seconds/s, 2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| HTTP | 92.3% | 100.0% | 60.3% | 39.5% | 1.19 |
| WS 64 B | 91.3% | 100.0% | 59.6% | 40.1% | 1.19 |
| WS 1 KiB | 86.2% | 100.0% | 60.6% | 39.2% | 1.28 |
| WS 4 KiB | 72.6% | 100.0% | 61.9% | 37.9% | 1.49 |

All entries are medians. Thread time comes from the worker's
`schedstat`. The CPU columns use `/proc/stat` tick deltas for the
worker CPU. Busy time excludes idle and I/O wait. These two accounting
sources overlap, so adding them would double count work. The CPU can
be saturated while the worker thread still has a low runnable wait.
Client CPU is the sum of user and system time reported by each client
process during load, divided by the coordinator's wall time.

## Backend comparison under load

With four pinned clients, **io_uring at completion limit 64 beat native
epoll in all 32 rate pairs**. Its median paired throughput gain ranged
from 10.56% to 14.66%. Median trial p99 fell by roughly half. The
[128 trials](../results/saturation/backends.json) include four backends,
four workloads and eight rounds. Each rate below is the median number
of verified replies/s.

| Workload | Native epoll | Hosted epoll | Ring 1 | Ring 64 | Ring 64 vs native | Native → ring 64 p99 (µs) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| HTTP | 194,864 | 194,948 | 181,740 | 223,448 | +14.66% | 321.2 → 155.3 |
| WS 64 B | 197,097 | 197,733 | 183,499 | 225,861 | +14.59% | 317.7 → 153.9 |
| WS 1 KiB | 194,578 | 195,091 | 179,050 | 221,433 | +13.78% | 321.7 → 158.7 |
| WS 4 KiB | 180,181 | 180,206 | 165,548 | 198,961 | +10.56% | 343.1 → 174.8 |

The hosted epoll control uses the same executable, buffers and protocol
adapter as both ring configurations. At limit 1 the ring trailed both
epoll variants in median rate for every workload. Raising the limit to
64 improved throughput **20.35–23.03%** and lowered p99 **16.72–18.13%**
relative to limit 1. The limit explains part of the latency difference
with epoll. Even limit 1 had a lower median p99 than epoll.

| Ring 64 relative to native | Thread ns/reply | CPU busy ns/reply | p99 | Paired rate relative MAD |
| --- | ---: | ---: | ---: | ---: |
| HTTP | −18.95% | −12.71% | −51.61% | 0.14% |
| WS 64 B | −18.97% | −12.78% | −51.40% | 0.10% |
| WS 1 KiB | −17.93% | −11.90% | −50.86% | 0.65% |
| WS 4 KiB | −16.79% | −9.44% | −48.95% | 0.41% |

Busy ns/reply estimates the logical CPU's non-idle fraction times
window duration divided by all replies. It includes any unrelated
activity on that CPU. Every backend recorded 100% median busy time
for each workload. Across the pinned stages, peak SMT sibling activity
was below 0.43% and peak worker runnable wait below 0.03%. All rate
comparisons passed the [scheduling and scatter checks](isolation.py).

Use `bazel-bin/ws_ring 64` to try this path on supported Linux hosts.
Native epoll remains the default. The C host has a
[higher memory footprint](RUNTIME.md#backend-comparison) in the earlier
512-peer study, and the [proof boundary](../README.md#proof-scope)
excludes io_uring. This experiment exercised the existing backends.
It did not change either implementation or establish 64 as the optimal
limit.

## What changed at the syscall boundary?

Separate [one-peer](../results/saturation/calls-1.json) and
[32-peer](../results/saturation/calls-32.json) traces used the same
executables on a local Linux host with strace 7.3. Both ran 4,096
checked 64 B binary exchanges. The driver sends one frame to each
peer before reading the replies. Counts include setup and teardown.

| Connections | Rounds | `io_uring_enter` at limit 1 | At limit 64 |
| ---: | ---: | ---: | ---: |
| 1 | 4,096 | 8,197 | 8,197 |
| 32 | 128 | 8,352 | 1,712 |

Allowing multiple completions reduced ring entries by 79.5% with 32
peers and had no effect with one. The [host](../wire-runtime/c/ring.c)
keeps one operation outstanding per descriptor. It waits for one
completion, handles up to the limit and submits the resulting work
together. A limit of 64 does not force sparse requests to wait.
Tracing can change how many completions accumulate. We use this
control to explain the mechanism and keep it separate from timing.

## Reproduction and limits

The timed runs used one Ryzen 7 8745HS on Linux, native worker CPU 3
and the first one to four CPUs from the ordered client list 1, 4, 5,
6. Both stages reserved all five physical cores including SMT siblings
9 and 11–14. The observers used CPU 0. Each trial started a fresh
worker. In each group of four rounds, each option ran once in each
position and each ordered pair appeared once as neighbors. Workload
order rotated between rounds.

The [driver](saturation.py) waits until every client is ready before
releasing the start barrier. The timer runs through the last completion
barrier. Each client warms up for 350 ms and records latency for two
seconds. The coordinator divides the combined timed reply count by the
wall interval minus 350 ms. Latency percentiles use the pooled raw timed
samples from all processes. The raw samples are discarded after merging.
CPU cost includes verified warmup replies. No connection setup, sorting
or sample transfer runs in the measured window.

Build on Linux with liburing and a supported io_uring kernel. Use the
[placement guide](SCHEDULING.md) to choose five reserved physical cores.
The benchmark checks isolation without changing it. `--isolation observe`
allows a local diagnostic run on shared CPUs.

```sh
./bazelw build //:ws_echo //:ws_ring
./tools/build-load
python3 -B -m benchmarks.saturation --worker 3 --clients 1,4-6 --stage scale
python3 -B -m benchmarks.saturation --worker 3 --clients 1,4-6 --stage backends

# Optional single-process control and separate traces.
python3 -B -m benchmarks.saturation --worker 3 --clients 1,4-6 --stage scale \
  --shared --out build/shared.json
for n in 1 32; do
  python3 -B count_calls.py --connections "$n" --out "build/calls-$n.json"
done

# Replay without a Linux benchmark host.
for stage in shared scale backends; do
  python3 -B -m benchmarks.saturation --report "results/saturation/$stage.json"
done
```

The single-process control used the client at `c8d0234` before the
barrier protocol was added. The two pinned stages used the same revised
client. Each archive records binary hashes. These loopback measurements
describe a closed-loop workload with 32 peers. Different CPU topologies,
off-host traffic, TLS and application work can change the outcome.
