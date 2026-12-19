# Single-worker loopback results

Keep pure Rattle epoll as the default. The experimental io_uring loop
reduced server syscall counts substantially in a burst test. Throughput
depended on message size and concurrency. These runs do not establish a
10× improvement in end-to-end throughput or in the language runtime.

## Four workloads

Each cell shows median verified replies per second and median trial p99
in microseconds, rounded to integers. The first two columns of results
use epoll. The final two use io_uring with a limit on completions
processed together. The client always waits for one reply per connection.

| Workload | Pure Rattle | C epoll | Ring 1 | Ring 64 |
|---|---:|---:|---:|---:|
| WS 64 B, 1 connection | 155,372 / 11 | 132,656 / 13 | 144,613 / 12 | 143,534 / 12 |
| WS 64 B, 32 connections | 392,099 / 210 | 428,816 / 180 | 401,851 / 250 | 483,032 / 171 |
| WS 4096 B, 32 connections | 419,647 / 189 | 346,431 / 264 | 388,293 / 209 | 370,637 / 243 |
| HTTP health, 32 connections | 448,197 / 146 | 411,474 / 175 | 420,670 / 117 | 456,170 / 165 |

[All 64 trials](results/bench.json) used four rounds of one second each.
Ring 64 showed its largest gain on 64-byte messages at 32 connections,
23.2% relative to pure Rattle and 12.6% relative to C epoll. Against
pure Rattle its median was 11.7% lower for 4096-byte messages and 7.6%
lower for one connection. HTTP throughput differed by 1.8%. The trial
ranges overlap. For example, the first 32-connection WS workload ranged
from 333k to 466k replies/s for pure Rattle and 365k to 552k for Ring 64.

## Follow-up on 64-byte frames with 32 connections

[All 32 follow-up trials](results/confirm.json) repeated the workload
with the largest apparent gain over eight rounds of two seconds each.

| Server | Replies/s | p50 µs | p95 µs | p99 µs |
|---|---:|---:|---:|---:|
| Pure Rattle | 479,218 | 58.27 | 103.25 | 166.61 |
| C epoll | 466,674 | 59.39 | 107.59 | 168.33 |
| Ring 1 | 431,663 | 63.57 | 100.50 | 169.70 |
| Ring 64 | 484,219 | 56.44 | 88.80 | 171.44 |

The original 23.2% gain did **not** reproduce. Ring 64 beat pure Rattle
in five of eight rounds and C epoll in four. The differences between
median rates were +1.0% and +3.8%, respectively. Ring 64 beat Ring 1 in
seven rounds (+12.2% by medians), evidence that batching can help this
particular io_uring loop. Its p99 remained slightly higher than pure
Rattle's. There is little reason here to change the default backend.

## Server syscall counts

[Fixed-work experiment](results/syscalls.json) using strace 7.3.
Each server handled 32 handshakes, 128 bursts of 32 verified 64-byte
WebSocket echoes and 32 close exchanges. Each burst sent one message
per socket before reading replies. Totals include process startup,
connection handling and shutdown. The denominator is 4096 echoes.

| Server | All calls | Calls per echo | io_uring_enter |
|---|---:|---:|---:|
| Pure Rattle | 8,984 | 2.193 | — |
| C epoll | 9,018 | 2.202 | — |
| Ring 1 | 8,482 | 2.071 | 8,353 |
| Ring 64 | 1,070 | 0.261 | 941 |

Ring 64 used 88.1% fewer calls than C epoll. Tracing alters scheduling
and batch sizes. A single kernel entry can also process many operations.
These counts cannot predict CPU time or throughput.

## Method and scope

- AMD Ryzen AI MAX+ 395, Linux 7.2.15-1-omarchy, liburing 2.15, Go 1.27.3.
  The local Rattle checkout was at `3237c1496bb7566637d2bacf51c67d8c984d4e56`.
- Timed tests used one worker on CPU 2 and the load generator on CPUs
  3–7, without tracing. Each sample launched a new server and used
  persistent connections with 350 ms of warmup. Backend order rotated
  each round. Latency includes request preparation, loopback I/O and
  response validation. Setup and warmup are excluded.
- The three C host configurations share buffers, protocol export and
  connection layout. Comparing their results helps isolate the I/O loop.
  The pure Rattle server has its own buffer pool and no C boundary.
  The C host and the joined binary have no end-to-end Rattle verdict.
- This was a shared machine with no CPU frequency control. The trials
  are short and the client can limit throughput. These results concern
  this application on loopback. No compiler or standard library changes
  were made. See [reproduction commands](README.md#reproduce-the-measurements).
