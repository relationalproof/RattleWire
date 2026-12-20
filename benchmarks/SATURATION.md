# Saturating one worker and batching across connections

**Two independently pinned client processes saturated the logical CPU
running native epoll.** On this host, raising the client budget from
one to two cores increased the median paired rate by 18.8–76.9%.
Moving from two to four gave no further gain. The server binary was
identical throughout this sweep.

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
