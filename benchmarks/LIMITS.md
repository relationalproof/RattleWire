# How many io_uring completions per iteration?

**Keep the hosted default of 64.** At 32 peers, going from 1 to 64
raised median paired throughput by 20.90–24.19% and reduced p99 by
15.25–18.98%. Most of the gain came in the first four doublings.
Increasing the cap from 64 to 128 produced no consistent improvement
with more peers.

![Throughput levels off near 32 completions per iteration](limits.svg)

## Hosted ring sweep

Each cell shows **median verified replies/s / median trial p99 in µs**.
The first four workloads use 32 persistent connections. The last
column repeats the small binary echo with 128 connections. HTTP uses
`GET /health`. Each WebSocket client waits for its echo before sending
the next masked binary message.

| Limit | HTTP | WS 64 B | WS 1 KiB | WS 4 KiB | WS 64 B, 128 peers |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 179,857 / 190.7 | 184,220 / 186.6 | 180,342 / 190.6 | 167,150 / 208.2 | 180,572 / 762.3 |
| 2 | 196,548 / 175.9 | 199,787 / 172.4 | 195,790 / 176.9 | 180,449 / 192.3 | 196,700 / 701.0 |
| 4 | 208,997 / 165.6 | 211,145 / 163.7 | 207,177 / 167.0 | 189,972 / 183.7 | 208,426 / 660.4 |
| 8 | 216,832 / 160.1 | 220,393 / 156.5 | 217,341 / 160.8 | 194,611 / 180.4 | 214,746 / 643.6 |
| 16 | 221,935 / 156.8 | 226,020 / 153.7 | 221,629 / 156.9 | 198,078 / 175.4 | 219,176 / 630.9 |
| 32 | 223,633 / 155.4 | 226,378 / 153.2 | 225,278 / 155.9 | 202,169 / 178.0 | 221,671 / 624.7 |
| 64 | 223,550 / 154.8 | 228,940 / 152.0 | 221,495 / 156.9 | 202,159 / 175.7 | 222,936 / 618.9 |
| 128 | 225,259 / 154.6 | 227,901 / 152.4 | 225,476 / 154.7 | 203,415 / 176.4 | 223,174 / 618.2 |

The cap only limits how many ready completions the worker consumes.
It waits for one event. With one operation per peer, 32 established
connections cannot fill a batch of 64. The [32-peer archive](../results/saturation/limits.json)
therefore gives a useful measure of ordinary run-to-run variation at
large caps. Against 64, the paired change at 32 ranged from −0.49%
to +0.29%. At 128 it ranged from +0.05% to +0.51%.

The [128-peer control](../results/saturation/limits128.json) allowed
larger batches. The two highest caps split the eight pairs evenly.
Moving from 64 to 128 changed median paired throughput by −0.02%
and p99 by −0.12%. The relative median absolute deviation of the
throughput ratios was 0.62%. This experiment measures the effect of
the cap. It does not record actual batch sizes.

## Method

We used one Ryzen 7 8745HS on Linux, worker CPU 3, four independent Go
clients on CPUs 1 and 4–6 and observers on CPU 0. Each trial starts a
fresh single worker. The [placement and timing protocol](SATURATION.md)
reserves all five physical cores and their SMT siblings. Each client
warms up for 350 ms and measures two seconds. The driver pools timed
latency samples before computing percentiles. Percent changes are medians
of ratios within rounds, which can differ from ratios of table medians.

Eight rounds per workload balance every limit across positions and
immediate neighbors. Across the 320 trials, peak sibling activity was
0.42% and peak worker run queue wait was below 0.012%. The load generator
and hosted server hashes match the earlier [backend comparison](../results/saturation/backends.json).
These results describe closed-loop traffic on one machine. They do not
establish an optimal limit for remote clients or a different application.

## Rattle completion engine

In a [separate run](../results/saturation/completion.json) we alternated
the hosted ring and the [experimental engine](../experimental/completion/)
in six pairs per workload with 32 peers and a cap of 64 on both sides.
The 48 trials used the same placement, hosted binary and load generator.
The table gives median verified replies/s, followed by paired changes
for the prototype relative to the hosted ring. CPU cost includes all
busy time on the worker CPU, including softirqs.

| Workload | Hosted ring | Prototype | Rate change | p99 change | CPU ns/reply change | Prototype rate wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| HTTP | 224,109 | 221,155 | −1.66% | +2.60% | +1.79% | 1/6 |
| WS 64 B | 228,964 | 225,323 | −1.20% | +0.59% | +1.08% | 0/6 |
| WS 1 KiB | 221,002 | 217,697 | −1.78% | +2.40% | +1.61% | 0/6 |
| WS 4 KiB | 200,384 | 191,937 | −4.15% | +5.97% | +4.24% | 0/6 |

Before timing, a separate [memory probe](metrics.py) took one process
RSS snapshot per phase for each binary. It upgraded 512 connections,
exchanged batches of 64 small echoes per peer, then held a 4,095-byte
fragment on every connection and completed each message.

| RSS in KiB | Start | Upgraded | After batches | Assembling | Completed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Hosted ring | 2,504 | 14,248 | 14,308 | 16,880 | 16,880 |
| Prototype | 2,476 | 15,604 | 15,628 | 18,188 | 18,188 |

During assembly the prototype used 1,308 KiB more resident memory.
RSS includes touched pages and allocator effects. These single snapshots
cannot establish an allocation cost per peer.

Keep the prototype experimental. It adds a receive copy and stages
inline echoes before sending. It also changes the session representation
and crosses a mutex-protected bridge. The larger gap at 4 KiB makes
staging copies worth isolating in a follow-up experiment. This comparison
does not attribute the slowdown to any one change.

## Reproduce

Use a Linux host with liburing, a kernel that permits io_uring and five
reserved physical cores. Adjust the CPU list for the machine. The driver
checks the existing [CPU placement](SCHEDULING.md). For diagnostic runs
on shared CPUs add `--isolation observe`.

```sh
./bazelw build //:ws_echo //:ws_ring //experimental/completion:ws_completion
./tools/build-load
for stage in limits limits128 completion; do
  python3 -B -m benchmarks.saturation --worker 3 --clients 1,4-6 --stage "$stage"
done

# Replay the published data and regenerate the chart without a ring.
for stage in limits limits128 completion; do
  python3 -B -m benchmarks.saturation --report "results/saturation/$stage.json"
done
python3 -B -m benchmarks.limit_plot > benchmarks/limits.svg
```

The report uses limit 64 as the denominator. The opening comparison
uses the median of each round's rate at 64 divided by its rate at 1.
