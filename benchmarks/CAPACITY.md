# Choosing the native receive capacity

The [first trace](SCHEDULING.md#count-calls-independently-of-throughput)
found that a batch of two masked 4 KiB binary messages left 16 bytes
for a second read. We compiled the native server with 8,192, 8,208 and
8,256 input bytes per session. Only the size of the input array varies.
Each worker still shares 16 KiB of output scratch across connections.

See the [mixed-write sweep](MIXED.md) for throughput, worker CPU
cost and separate p99 measurements as the fraction of messages
sent in full batches increases from 0% to 100%.

## One executable

The native CLI and Server API now support 8,192 and 8,256 bytes in the
same executable. The [recorded trace](../results/native-options.json)
used `ws_echo` from commit `63e607f` with one worker and 32 persistent
connections. Each cell counts reads and sends over 512 checked batches.
The default and explicit 8,192 settings produced the same counts.

| Payload × batch | Default | `--receive-capacity 8192` | `--receive-capacity 8256` |
| --- | ---: | ---: | ---: |
| 4 KiB × 1 | 512 / 512 | 512 / 512 | 512 / 512 |
| 4 KiB × 2 | 1,024 / 1,024 | 1,024 / 1,024 | 512 / 512 |
| 1 KiB × 8 | 1,024 / 1,024 | 1,024 / 1,024 | 512 / 512 |

```sh
./bazelw build //:ws_echo //:rattlewire
python3 -B -m benchmarks.check_capacity --native
mkdir -p build
python3 -B -m benchmarks.batching --compare-capacities --out build/native-options.json
```

Set `STRACE` to the tracer path if needed. The probe checks the first
data read request on every upgraded connection and bounds later
requests by the selected capacity. `read_requests` records the requested
sizes and `read_bytes` records the bytes returned. A null
`receive_capacity` means the flag was omitted. TCP segmentation can
change call counts. These traces measure system calls only. The timing
comparisons below and the [VM study](GUEST.md) used separate builds.

## Fixed-count exchanges

Each cell below counts reads and sends for 512 batches on 32 persistent
connections. The client prepares the whole round before writing and
checks every reply byte. Each run has 16 rounds. Counts exclude upgrade
and teardown. The [raw traces](../results/capacity-probes.json) include
histograms of returned bytes and events per poll. The tracer affects
scheduling, so the throughput runs use separate processes without strace.

| Payload × batch | Masked input bytes | 8,192 reads / sends | 8,208 reads / sends | 8,256 reads / sends |
| --- | ---: | ---: | ---: | ---: |
| 4 KiB × 2 | 8,208 | 1,024 / 1,024 | 512 / 512 | 512 / 512 |
| 4 KiB × 1 | 4,104 | 512 / 512 | 512 / 512 | 512 / 512 |
| 1 KiB × 8 | 8,256 | 1,024 / 1,024 | 1,024 / 1,024 | 512 / 512 |
| 64 B × 64 | 4,480 | 512 / 512 | 512 / 512 | 512 / 512 |
| 64 B × 118 | 8,260 | 1,024 / 1,024 | 1,024 / 1,024 | 1,024 / 1,024 |

Four bytes of header and four of mask accompany a 1 KiB or 4 KiB
payload. Eight 1 KiB messages take 8,256 bytes and generate an 8,224-byte
reply. With an 8,208-byte input, each batch left 48 bytes for the next
read. At 8,256 all eight replies went out together. By contrast, 118
small messages still had four bytes left at the largest capacity.
TCP can split a write anywhere. Fitting the batch in the array permits
coalescing when the bytes are available together.

## Memory and alignment

We opened 512 connections per process in three independent processes
per size. All three builds had the same median RSS at each of these
stages. The [streaming probe](STREAMING.md) keeps a message in progress
on every peer and records process RSS from Linux smaps_rollup.

| Stage | Median RSS |
| --- | ---: |
| After upgrade | 5,680 KiB |
| After a batch of 64 small messages | 5,680 KiB |
| While streaming | 8,252 KiB |

Relative to the baseline, the arrays themselves require 8 KiB more
space for 512 peers at 8,208 and 32 KiB more at 8,256. Allocator size
classes and page residency can hide this change in RSS. Handler state
and other allocators may produce a different result.

For every build, the separate [GDB probe](layout.py) observed 16 inputs
at page offset 88 and 16 at 2,136. The first 4 KiB frame's payload
started eight bytes later and was 32-byte aligned in every observation.
The second payload in a contiguous pair starts 4,104 bytes after the
first and has offset 8 modulo 32. No codec requires aligned input.

## Timed comparisons

The [runner](capacity.py) rotates all six orders of the three versions
for each workload. Each capacity runs twice in every position, with
one worker, 32 connections and a one-second timed interval after
350 ms of warmup. Each rate change below uses the median of the six
within-round ratios against 8,192. CPU time and user instructions
are medians per verified message including warmup. Latency covers
the whole batch. The client waits for all replies before sending again.

The [first placement](../results/capacity-timing.json) used CPU 2 and
clients on 3–7. The [second](../results/capacity-repeat.json) used CPU
10 and clients on 11–15. Both used identical executables and Linux
7.2.15-1-omarchy on a Ryzen AI MAX+ 395. The rates show wins in
parentheses. Each group of three values follows the order
8,192 / 8,208 / 8,256.

| CPU | Bytes × batch | 8,208 paired rate | 8,256 paired rate | Worker CPU ns/message | User instructions/message |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 4096 × 2 | +64.4% (6/6) | +48.1% (6/6) | 2,471.1 / 1,655.7 / 1,737.1 | 1,183.2 / 784.7 / 785.9 |
| 2 | 4096 × 1 | +6.9% (4/6) | +5.7% (4/6) | 2,787.3 / 2,623.3 / 3,119.4 | 903.7 / 904.3 / 904.8 |
| 2 | 1024 × 8 | -1.0% (3/6) | +34.9% (5/6) | 605.9 / 627.2 / 442.1 | 364.2 / 364.0 / 307.3 |
| 2 | 64 × 64 | -2.4% (2/6) | +0.8% (3/6) | 52.8 / 50.8 / 49.3 | 129.9 / 129.9 / 129.9 |
| 2 | 64 × 118 | -5.4% (2/6) | -0.7% (3/6) | 45.6 / 46.1 / 43.5 | 130.5 / 130.4 / 130.4 |
| 10 | 4096 × 2 | +6.4% (4/6) | +26.2% (4/6) | 3,000.7 / 2,113.0 / 2,422.8 | 1,188.3 / 787.3 / 787.8 |
| 10 | 4096 × 1 | -20.4% (2/6) | -5.1% (3/6) | 3,615.4 / 3,712.0 / 3,631.0 | 909.2 / 908.2 / 908.9 |
| 10 | 1024 × 8 | -10.8% (1/6) | +15.9% (4/6) | 697.5 / 734.7 / 561.3 | 365.3 / 365.3 / 307.8 |
| 10 | 64 × 64 | +18.6% (4/6) | +24.8% (4/6) | 67.2 / 61.6 / 66.9 | 130.0 / 130.0 / 130.0 |
| 10 | 64 × 118 | -10.1% (2/6) | -4.0% (3/6) | 51.0 / 51.7 / 52.2 | 130.5 / 130.5 / 130.5 |

**Keep the default at 8,192 and prioritize 8,256 for a reserved runner.**
With 8,256, two 4 KiB messages used about 34% fewer user instructions
per message, and eight 1 KiB messages used about 16% fewer. Worker CPU
time fell by 19–30% for these two batches across the two placements.
The 8,208 build captured the first saving only. None of the other
three loads showed a comparable instruction saving.

The 8,256 build won ten of twelve pairs for two 4 KiB messages and
nine of twelve for eight 1 KiB messages. For individual 4 KiB messages,
the two placements gave +5.7% and −5.1%. On CPU 2 the worker also
used 11.9% more CPU time per single reply. One or more trials for
every comparison exceeded the [scheduling noise limits](SCHEDULING.md).
Peak runnable wait reached 58.5% and sibling activity reached 100%.
These shared-host results cannot establish a reliable throughput gain
or exclude a single-message regression.

## Reproduce

Use the [Linux setup](../README.md#quick-start), a full checkout and
Rattle `3237c1496`. The measured runtime comes from `f95ebbe`.
The [builder](../tools/build-capacities) substitutes one constant in
temporary Bazel package directories, builds each optimized server with
fallback disabled and runs the transfer checks. The final build restores
the default targets. The HTTP header limit and post-FIN TCP drain
budget remain 8,192 bytes. The hosted C backends keep their existing
buffers.

```sh
./tools/build-load
./tools/build-capacities
python3 -B -m benchmarks.check_capacity
python3 -B check_autobahn.py --capacities
python3 -B -m benchmarks.capacity_probes
python3 -B -m benchmarks.capacity --cache
python3 -B -m benchmarks.capacity --cache --first-cpu 10 --clients 11-15 --out build/capacity/repeat.json
```

The [socket checks](check_capacity.py) cover one byte below, on and
above each boundary, a trailing Ping, TCP drain and compatibility.
All three variants passed the same build verdicts and socket checks.
The optional Docker [Autobahn](../AUTOBAHN.md) run produced 243 strict
passes and three informational results per variant with no failures.
The unchanged [proof scope](../CONFORMANCE.md) covers specific
contracts. Socket scheduling and memory usage are measured properties.

The [untimed probes](capacity_probes.py) require GDB, strace, Linux
x86-64 and 4 KiB pages. Set `STRACE` if the tracer is outside PATH.
The `--cache` option requires the [perf events](LOCALITY.md#reproduce).
Omit it for timing alone. Read either archive without profiling tools
using `python3 -B -m benchmarks.capacity --report results/capacity-timing.json`.

## Independent guest follow-up

The [hosted VM measurements](GUEST.md) found smaller but repeatable
batch improvements on a separate machine. They also record why guest
isolation alone is insufficient for a default change.

## Confirm on reserved CPUs

Use a [reserved runner](SCHEDULING.md#run-on-reserved-cores) and select
CPUs for its topology. The example places the worker on CPU 2 and
the clients on separate cores 3–7. Build one native executable and
the checked client.

```sh
./tools/build-load
./bazelw build //:ws_echo
python3 -B -m benchmarks.confirm_capacity --same-binary --worker 2 --clients 3-7
```

The [confirmation script](confirm_capacity.py) starts with six
A/A pairs of individual 4 KiB messages at 8,256 bytes on both sides.
If that control is stable, it compares the 8,192 baseline against
8,256 with the same workload. The other four cases then get their
own control and comparison. Each trial uses 32 peers and two seconds
of timed work. The script stops on the first failed or inconclusive
stage and preserves its measurements. A strict pass uses the existing
5% throughput loss threshold. It does not establish exact equality
or a bound on tail latency.

Every invocation prints a fresh directory under `build/capacity/`.
The script records the server and client hashes before the first control.
The timed runs and RSS probes both use the selected settings. To repeat
the earlier two-build experiment after `./tools/build-capacities`, omit
`--same-binary`. To review either kind of run, pass its directory to
`python3 -B -m benchmarks.confirm_capacity --report DIRECTORY`.
Replay verifies the order of the pairs, binary hashes, kernel and CPU
placement across stages. It also checks the capacity in each trial
against the settings for its stage. Missing stages cannot produce a pass.

### Ten-second trials and CPU sensors

Use `--long` for ten timed seconds per trial. The four stages, six
alternating pairs per workload, stopping rules and limits stay the same.
A complete run takes about 21 minutes. The default remains two seconds.
Replay requires the matching duration. Long runs also check elapsed time
and reject overlapping client processes across stages.

New long runs also preserve each SMT sibling's
[`/proc/stat` counters](https://docs.kernel.org/filesystems/proc.html)
as `sibling_ticks`. Reports print the user, nice, system, IRQ, softirq,
steal and remaining ticks for trials above the sibling limit. The
remaining ticks combine idle and I/O wait. Replay checks that the
fractions agree with the original busy-time calculation. Older data
can still be replayed without the breakdown.

On Linux with two reserved physical cores and a third for monitoring,
start the optional [sampler](sensors.py) in a separate shell outside the
reserved partition. Use a fresh output path. This example matches the
[two-core pilot](#two-core-pilot). Adapt all three CPU numbers to the
host. Both shells must share the same monotonic clock.

```sh
python3 -B -m benchmarks.sensors --worker 1 --client 2 --observer 0 --out build/sensors.jsonl
```

Check that the file is receiving samples. In the reserved partition,
run the following command, then stop the sampler with Ctrl-C in its
shell after the last trial.

```sh
GOMAXPROCS=1 python3 -B -m benchmarks.confirm_capacity --long --same-binary --worker 1 --clients 2
```

Use the printed results directory for `DIR`. Run each command separately
so an inconclusive gate still leaves the sensor report available.

```sh
python3 -B -m benchmarks.confirm_capacity --long --report "$DIR"
python3 -B -m benchmarks.sensor_report build/sensors.jsonl "$DIR"/*-*.json
```

The sampler pins itself to a separate physical core. A metadata line
precedes records of the form
`[read_start_ns, read_end_ns, worker_kHz, client_kHz, Tctl_m°C]`.
Every 250 ms it reads the two [CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html)
`cpuinfo_avg_freq` files and one AMD [k10temp](https://docs.kernel.org/hwmon/k10temp.html)
`Tctl` sensor. Frequency readings represent short hardware feedback
windows. Tctl is a cooling control reading and can differ from die
temperature. Neither reading identifies a throttling event on its own.

The [report](sensor_report.py) uses only complete reads between client
exit minus 10 seconds and client launch plus 10.35 seconds. This inner
window excludes startup, the [350 ms warmup](load.go) and post-run
sorting without changing the measured client. It must span at least
nine seconds with no gap over 625 ms, including the edges. The report
averages readings within each trial, then compares the two versions
within each pair. It uses relative changes for rate and frequency and
a difference in degrees for Tctl. Pearson correlations use the six
paired changes separately for each workload. The leave-one-pair-out
range recomputes the correlation six times, omitting a different pair
each time. A wide range signals sensitivity to individual observations.
These descriptive values never alter the throughput verdict.

### Cross-checking sibling activity against network interrupts

A reserved core can still receive device interrupts. The
[Linux networking guide](https://docs.kernel.org/networking/scaling.html)
describes the queue-to-IRQ mapping. On a host where a network interface
has one MSI vector, the optional [observer](irq_watch.py) reads its
`effective_affinity_list`, the interrupt count for that vector and the
CPU's `NET_RX` count once per second. See the
[Linux procfs documentation](https://docs.kernel.org/filesystems/proc.html)
for the kernel counters. The observer does not change IRQ affinity.

Choose an interface that targets the sibling under investigation.
In a shell outside the reservation on the same host, set `IFACE` to
that interface and start the observer before the
[ten-second run](#ten-second-trials-and-cpu-sensors). In this example
the target is CPU 10 and the observer runs on CPU 0. Use a fresh file.
Stop it with Ctrl-C after the last trial.

```sh
python3 -B -m benchmarks.irq_watch --interface "$IFACE" --cpu 10 --observer 0 --out build/irq.jsonl
```

Use the printed capacity directory for `DIR` and replay separately
from the strict throughput checks.

```sh
python3 -B -m benchmarks.irq_report build/irq.jsonl "$DIR"/*-*.json
```

Each record after the metadata line contains the monotonic read start
and finish in ns, whether the chosen CPU was the sole effective target,
the cumulative NIC IRQ count on this CPU and its cumulative `NET_RX`
softirq count. The trace omits device identifiers and packet data.

The [report](irq_report.py) compares the first and last complete
counter reads inside each client lifetime, including warmup, to match
the sibling tick accounting as closely as possible. It divides each
count difference by the time between read starts. The first and last
partial seconds can fall outside this interval. Replay checks for
decreasing counters, target changes within the included samples and
gaps above 1.5 seconds including the edges. It prints the trials with
peak busy time and event rates, plus every trial above the 5% limit.

The NIC count covers one vector. `NET_RX` covers receive processing
across the CPU. Neither count measures packets or CPU time. The
`irq` and `softirq` ticks include all sources on that CPU. Simultaneous
peaks provide a lead for diagnosis without identifying the source
of every tick.

### Selecting different physical cores

On the same Linux host, run the [selector](select_cores.py) before
reserving CPUs. The following example leaves CPU 0 for the observers
and excludes the previous worker and client on CPUs 1 and 2. It also
excludes every online SMT sibling of those three CPUs.

```sh
python3 -B -m benchmarks.select_cores --observer 0 --exclude 1,2 --audit build/selection.json
```

The selector reads the network interfaces with a sysfs device link.
It checks every MSI vector, falling back to the device IRQ when MSI
vectors are unavailable. It excludes whole cores targeted by the
effective affinity of any vector on a link whose state differs from
`down`. Among cores entirely within the current process affinity,
the first two remaining cores by logical CPU number supply the worker
and client. It never changes IRQ routing or reserves CPUs.

Omit `--audit` for a one-time selection. With `--audit`, leave the
command running outside the partition. Use a fresh output path.
Reserve the printed `reserved` set using the host's existing isolation
mechanism. In separate shells run the [IRQ observer](#cross-checking-sibling-activity-against-network-interrupts)
on the original network IRQ target and the [ten-second test](#ten-second-trials-and-cpu-sensors)
on the selected worker and client. After the test, stop the observers
and selector with Ctrl-C. The selector saves per-CPU interrupt deltas
across all discovered network vectors, including those on down links.
It checks that vector IDs, link state classifications and effective
affinities match at both endpoints. These checks cannot detect a
temporary routing change with no interrupts.

Place `selection.json` and `irq.jsonl` in the repeat's result directory.
The [cross-core report](cross_core_report.py) uses a single-vector
interface trace for context and checks the all-vector deltas separately.
It requires two passing long runs with matching kernel releases and
binary hashes, disjoint physical cores and zero recorded network device
interrupts on the repeat's reserved CPUs. These additional checks
qualify the placement comparison only. The capacity gate is unchanged.

## Custom paired runs

Use `--receive-capacities BEFORE AFTER` with `--isolation observe` on a
shared host. Both sides run the same `ws_echo` from `--candidate`
(default `bazel-bin`) and the same `--load` client. The CLI accepts 8192
and 8256 in either order. Equal settings give an A/A control. Repeat
`--case BYTES BATCH` to select workloads. Each pair alternates its
starting setting by round and workload.

```bash
common=(--isolation observe --first-cpu 2 --clients 3-7 --connections 32
        --rounds 6 --seconds 2 --case 4096 1 --case 4096 2 --case 1024 8)
python3 -B compare.py "${common[@]}" --receive-capacities 8256 8256 --out build/options-aa.json
python3 -B compare.py "${common[@]}" --receive-capacities 8192 8256 --out build/options-ab.json
python3 -B compare.py --report build/options-ab.json
```

Observation mode collects both runs even on a busy host. A zero exit
status indicates successful collection. For a custom strict run, use
`--isolation require` with at least six pairs, an even round count and
at least one second per trial. Run the control first and proceed only
on success. The four-stage command above automates this for the standard
capacity workloads.

### Shared-host observations

The commands above produced the [A/A control](../results/options-aa.json)
and [A/B comparison](../results/options-ab.json) on the same executable
as the [socket trace](../results/native-options.json). All 72 timed
trials are included. Each percentage is the median of six within-round
rate changes. A/B wins count rounds where 8,256 was faster than 8,192.

| Payload × batch | A/A paired change | A/B paired change | A/B wins | A/B relative MAD |
| --- | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | −4.2% | +7.9% | 5/6 | 4.9% |
| 4 KiB × 2 | −17.3% | +23.4% | 6/6 | 9.6% |
| 1 KiB × 8 | −3.7% | +14.9% | 4/6 | 12.1% |

**All three controls exceeded the noise limits.** Peak worker runnable
wait reached 76.0% and peak sibling activity reached 100%. The host
reported no isolated CPUs for this placement. Strict preflight exited
2 before starting any trials. The observed differences cannot establish
a throughput gain or rule out a regression. Keep the 8,192-byte default.

### Two-core pilot

A second shared Linux host used one physical core for the worker
(CPU 1) and one for the Go client (CPU 2, `GOMAXPROCS=1`). Their SMT
siblings were CPUs 9 and 10. All four logical CPUs remained available
to other tasks. The [control](../results/options-2core-aa.json) and
[comparison](../results/options-2core-ab.json) used the same server and
load generator hashes as the preceding experiment. Hardware and client
placement differed between hosts, so compare rates within pairs on the
same host.

Run the [custom paired commands](#custom-paired-runs) with
`export GOMAXPROCS=1`, `--first-cpu 1` and `--clients 2` on a matching
topology. The measurement scripts came from `968d291`. Each of the
three workloads ran for six pairs per stage with 32 connections and
two timed seconds per trial. All 72 trials are retained. Replay with

```sh
python3 -B compare.py --report results/options-2core-aa.json
python3 -B compare.py --report results/options-2core-ab.json
```

The rate columns use the median of the six paired throughput ratios.
CPU time is the median worker time per message including warmup.
Latency is the median trial p99 for the whole batch. Both columns
show 8,192 followed by 8,256 bytes during A/B.

| Payload × batch | A/A rate change | A/B rate change | A/B wins | A/B worker ns/message | A/B p99 µs |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | -0.02% | +0.29% | 4/6 | 5,052.7 → 5,085.0 | 591.9 → 587.4 |
| 4 KiB × 2 | +0.87% | +24.34% | 6/6 | 4,502.7 → 3,018.3 | 961.1 → 770.3 |
| 1 KiB × 8 | +1.91% | +25.87% | 6/6 | 1,146.0 → 762.9 | 980.3 → 777.7 |

Each count below is the number of trials exceeding 5% for that
metric. A single trial can exceed more than one limit.

| Stage | Worker runnable wait | CPU 9 busy | CPU 10 busy | Either sibling busy |
| --- | ---: | ---: | ---: | ---: |
| A/A | 0/36 | 2/36 | 13/36 | 15/36 |
| A/B | 0/36 | 12/36 | 6/36 | 16/36 |

Worker runnable wait peaked at 0.58% across all 72 trials. In 31 trials
at least one sibling exceeded 5% busy time. CPU 10 peaked at 29.1% in
the control. All three controls exceeded the sibling limit, and the
single-message control also exceeded the 3% relative MAD limit (4.6%).
All three comparisons exceeded the sibling limit too.

The larger array won all twelve batch pairs. Median worker CPU time
per message fell by 33.0% and 33.4% for the two batch cases. Single
4 KiB messages changed little in this run. Treat these as observations.

### Temporary two-core reservation

**Inconclusive at the first control.** The same host ran the
[strict confirmation](#confirm-on-reserved-cpus) at revision `9fe8711`
with the same [server and load generator](../results/options-2core-isolated/hashes.json).
A temporary cgroup v2 partition reserved CPUs 1, 2, 9 and 10. The
worker ran on CPU 1 and the client on CPU 2 with `GOMAXPROCS=1`.
The [CPU set snapshots](../results/options-2core-isolated/partition.json)
show the reservation before and after the timed stage and the return
to the original CPU sets after cleanup.

Both columns below cover only the 4 KiB single-message A/A workload.
Each contains six pairs with 8,256 bytes on both sides, 32 connections
and two timed seconds per trial. The [shared run](../results/options-2core-aa.json)
interleaved other workloads. The [reserved run](../results/options-2core-isolated/single-control.json)
ran the six pairs consecutively. The two sessions ran at different
times, so these measurements cannot isolate the effect of reserving CPUs.

| Control metric | Shared | Reserved | Strict limit |
| --- | ---: | ---: | ---: |
| Peak worker runnable wait | 0.46% | 0.07% | 5% |
| Peak sibling activity | 29.11% | 0.84% | 5% |
| Trials over the sibling limit | 8/12 | 0/12 | 0 |
| Median paired rate change | −0.02% | +1.54% | ±5% |
| Relative MAD of paired rates | 4.63% | 3.33% | 3% |

The reserved control failed only the dispersion check. The gate
stopped before the 8,192 vs 8,256 comparison and both batch stages.
It retained all twelve samples. The source of the remaining variation
is unknown. Keep the 8,192-byte default and use temporary reservations
for further checks.

Replay from the repository root. Exit 3 reproduces the inconclusive
decision.

```sh
python3 -B -m benchmarks.confirm_capacity --report results/options-2core-isolated
```

### Ten-second two-core follow-up

**Inconclusive at the final stage.** Keep the 8,192-byte default.
The same [binaries](../results/options-2core-10s/hashes.json), two-core
placement, 32 connections and alternating pairs ran through all four
stages. Each trial now had ten timed seconds. The
[partition snapshots](../results/options-2core-10s/partition.json)
show the temporary reservation and restoration. The strict limits
were unchanged. All five A/A controls passed. For 4 KiB × 1, the
relative MAD fell from 3.33% in the earlier run to 0.35% here.
The identical settings still favored the `after` label in all six
pairs by a median 1.32%. Treat small A/B differences cautiously.

The rate column is the median of six paired changes from 8,192 to
8,256 bytes. The other percentages show relative MAD and peak busy
time across the two SMT siblings. All 120 trials are included.

| Payload × batch | A/A MAD | A/B rate | A/B MAD | Peak sibling in A/B | A/B result |
| --- | ---: | ---: | ---: | ---: | --- |
| 4 KiB × 1 | 0.35% | −0.13% | 1.01% | 0.67% | Pass |
| 4 KiB × 2 | 1.30% | +25.35% | 0.25% | 0.58% | Pass |
| 1 KiB × 8 | 0.50% | +25.89% | 0.34% | 15.83% | Inconclusive |
| 64 B × 64 | 0.88% | −0.14% | 0.70% | 6.08% | Inconclusive |
| 64 B × 118 | 1.23% | +0.06% | 1.30% | 0.48% | Pass |

At 4 KiB × 2 the larger buffer won six of six pairs. Median worker
CPU time per message fell from 4,388 to 2,873 ns (−34.53%) and the
median batch p99 fell from 936 to 751 µs. This workload needed half
as many reads and sends in the separate [socket trace](#one-executable).

Only three trials crossed a scheduling limit. They ran consecutively
in round three of the [batch comparison](../results/options-2core-10s/batches-comparison.json).
CPU 10, the client's sibling, was 14.84% and 15.83% busy during the
1 KiB × 8 pair, then 6.08% busy on the 64 B × 64 baseline. The limit
is 5% per trial. Worker runnable wait peaked below 0.03% across the
run. The archive records total activity per sibling. The per-state
breakdown was added afterwards, so the cause of this burst is unknown.

#### Frequency and temperature during the controls

Each row below compares 8,256 bytes against itself. The last four columns
show Pearson correlations between paired throughput changes and paired
sensor changes. The range omits one pair at a time. Each full estimate
uses only six pairs.

| Payload × batch | Worker MHz | Worker range | Client MHz | Tctl |
| --- | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | +0.88 | +0.80 to +0.97 | +0.86 | −0.92 |
| 4 KiB × 2 | +0.97 | +0.96 to +1.00 | +0.97 | −0.97 |
| 1 KiB × 8 | +0.92 | +0.89 to +0.97 | +0.91 | −0.78 |
| 64 B × 64 | +0.97 | +0.91 to +0.99 | +0.97 | −0.98 |
| 64 B × 118 | +0.39 | +0.12 to +0.75 | +0.37 | −0.36 |

In four controls, the faster side generally had higher sampled
frequencies on both cores and lower Tctl. Removing any single pair
kept the worker correlation at or above +0.80 for those workloads.
At 64 B × 118 the relationship was weaker. For example, the first
pair differed by 5.38% in throughput and just 0.04% in mean worker
frequency.

The cores moved together, so these samples cannot separate client
speed from worker speed or establish thermal throttling. The earlier
two-second run had no sensor trace. Time of day, background load,
sampling and trial length all differed or could have differed.
The lower dispersion in this run cannot be attributed to trial
length alone.

The [sampler](#ten-second-trials-and-cpu-sensors) ran on CPU 0.
Of 5,006 [readings](../results/options-2core-10s/sensors.jsonl),
4,775 fell entirely within the inner windows, 39–40 per trial. The
archive subtracts the first sensor timestamp from all monotonic times.
Replay the decision (exit 3) and sensor analysis (exit 0) separately.

```sh
DIR=results/options-2core-10s
python3 -B -m benchmarks.confirm_capacity --long --report "$DIR"
python3 -B -m benchmarks.sensor_report "$DIR/sensors.jsonl" "$DIR"/*-*.json
```

### Ten-second repeat with interrupt counters

**All four stages passed.** The [same server and client](../results/options-2core-irq/hashes.json)
ran 120 trials on the same host with the previous 32 connections, ten
timed seconds and six alternating pairs per workload. The
[temporary partition](../results/options-2core-irq/partition.json) again
reserved CPUs 1, 2, 9 and 10. The worker used CPU 1 and the client used
CPU 2 with `GOMAXPROCS=1`. CPU 0 ran both observers. The comparison
code from `35dfcb7` retained per-state sibling ticks from the existing
snapshots. The [IRQ observer](#cross-checking-sibling-activity-against-network-interrupts)
ran alongside the temperature and frequency sampler.

The rate column shows the median paired throughput change from 8,192
to 8,256 bytes. Both MAD columns use the relative MAD of paired ratios.
Each control compared 8,256 bytes against itself. The final column
covers both SMT siblings during the capacity comparison.

| Payload × batch | A/A MAD | A/B rate | A/B wins | A/B MAD | Peak sibling in A/B |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | 0.10% | +0.12% | 3/6 | 0.84% | 1.73% |
| 4 KiB × 2 | 0.40% | +25.13% | 6/6 | 0.27% | 1.93% |
| 1 KiB × 8 | 0.36% | +25.05% | 6/6 | 0.15% | 0.19% |
| 64 B × 64 | 0.09% | −0.10% | 3/6 | 0.38% | 0.19% |
| 64 B × 118 | 1.68% | +0.60% | 3/6 | 1.74% | 1.54% |

The two [batches](../results/options-2core-irq/batches-comparison.json)
that fit in one read only with the larger input also used less worker CPU
time per message. At 4 KiB × 2 and 1 KiB × 8 respectively, the median
fell by 34.49% and 34.65%. Median batch p99 fell by 19.49% and 19.43%.
The other three comparisons split their wins evenly. This result
supports opting into 8,256 bytes for those two batch patterns. The
8,192-byte default stays in place given the [variation across hosts](GUEST.md).

#### What ran on CPU 10

All 1,252 [IRQ samples](../results/options-2core-irq/irq.jsonl)
showed CPU 10 as the network interface's sole effective IRQ target.
The test changed no IRQ settings. Across 120 trials the client sibling
recorded 239 busy ticks, including 188 softirq and 51 hardware IRQ
ticks. All other busy categories recorded zero. The peak of 1.93%
occurred in the first 4 KiB × 2 comparison at 8,256 bytes, with
17 softirq and three hardware IRQ ticks. CPU 9 peaked at 0.19%.

| CPU 10 event rate | Median per second | At peak busy time | Correlation with busy fraction | Leave-one-trial-out range |
| --- | ---: | ---: | ---: | ---: |
| NIC interrupts | 52.1 | 448.6 | +0.68 | +0.60 to +0.70 |
| NET_RX softirqs | 84.7 | 5,423.8 | +0.97 | +0.96 to +0.98 |

The correlations use all 120 trials, one rate and one busy fraction
per trial. Receive processing is a plausible contributor to this run's
sibling activity. The counters cannot attribute all softirq time to
one device. The previous 15.83% spike did not recur and that run
lacks these counters, so its cause remains unknown.

Replay all three reports independently. The archive expresses timestamps
relative to the first observer read and IRQ counters relative to their
initial values. It retains every trial, 5,005 [sensor readings](../results/options-2core-irq/sensors.jsonl)
and all interrupt samples.

```sh
DIR=results/options-2core-irq
python3 -B -m benchmarks.confirm_capacity --long --report "$DIR"
python3 -B -m benchmarks.irq_report "$DIR/irq.jsonl" "$DIR"/*-*.json
python3 -B -m benchmarks.sensor_report "$DIR/sensors.jsonl" "$DIR"/*-*.json
```

### Cross-core confirmation

**Both placements passed all four stages.** The second placement
reproduced the two batch gains with the [same binaries](../results/options-2core-cross/hashes.json)
on two different physical cores of the same host. Each run used
32 connections, one worker, one client core with `GOMAXPROCS=1` and
six alternating pairs of ten-second trials per workload and stage.
All 120 trials from each placement are retained.

Each rate is the median of the six within-round throughput changes
from 8,192 to 8,256 bytes on that placement. The MAD and win count
refer to the repeat. Compare the changes within each run because
the sessions took place at different times.

| Payload × batch | [CPUs 1, 2](../results/options-2core-irq) | [CPUs 3, 4](../results/options-2core-cross) | Repeat relative MAD | Repeat wins |
| --- | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | +0.124% | −0.003% | 0.17% | 3/6 |
| 4 KiB × 2 | +25.131% | +25.912% | 0.84% | 6/6 |
| 1 KiB × 8 | +25.049% | +24.805% | 0.99% | 6/6 |
| 64 B × 64 | −0.104% | +0.645% | 1.16% | 4/6 |
| 64 B × 118 | +0.605% | −0.891% | 1.40% | 2/6 |

The larger buffer won all 24 pairs for the two batches that can fit
in one read at 8,256. In the [repeat](../results/options-2core-cross/batches-comparison.json),
median worker CPU time per message fell by 34.98% for 4 KiB × 2 and
34.18% for 1 KiB × 8. The corresponding median batch p99 fell by
20.49% and 19.17%. At 64 B × 118, median batch p99 rose by 1.66%.

**Default decision.** Prefer `--receive-capacity 8256` when the two
benefiting batches are common. Keep 8,192 as the general default.
The benefits concentrate around a read boundary. Single-message
rates were similar on this host and [varied on a separate VM](GUEST.md#individual-4-kib-messages).
The larger buffer also adds 64 bytes of input storage per session.
These runs cover WebSocket echo traffic on one physical machine.

#### IRQ placement during the repeat

The [selector](#selecting-different-physical-cores) excluded the
previous worker and client cores, the observer core and active
network IRQ targets. It picked CPU 3 for the worker and CPU 4 for the
client. Their SMT siblings were 11 and 12. The [temporary partition](../results/options-2core-cross/partition.json)
reserved all four logical CPUs and was removed after the run.

The [counter audit](../results/options-2core-cross/selection.json)
covered 17 network device vectors, including 16 on a down interface.
The totals across the audit interval were 465,016 on CPU 10 and
1,268 on CPU 8. The four reserved CPUs recorded zero network device
interrupts. CPU 0 ran the observers. The [one-second trace](../results/options-2core-cross/irq.jsonl)
monitored CPU 10 outside the partition, with all 1,252 polls showing
the same effective target. IRQ routing was left unchanged.

The largest interval recorded 25,651 NIC interrupts in 1.0001 seconds
during the second 64 B × 118 control pair. Across that client lifetime
CPU 11 was 0.10% busy and CPU 12 recorded zero busy ticks. Peak
sibling activity across the entire repeat was 0.19%, compared with
1.93% on the previous placement. This demonstrates low sibling
activity during a busy network interval. Differences between sessions
cannot establish the effect of core placement alone.

Replay both gates, the selection and the external interrupt trace
together. The [sensor report](#ten-second-trials-and-cpu-sensors)
also works independently on the new placement.

```sh
DIR=results/options-2core-cross
python3 -B -m benchmarks.cross_core_report results/options-2core-irq "$DIR"
python3 -B -m benchmarks.sensor_report "$DIR/sensors.jsonl" "$DIR"/*-*.json
```
