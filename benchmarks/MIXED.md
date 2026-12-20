# Mixed WebSocket writes

How often must a connection batch messages for the 8,256-byte receive
buffer to help? The [fixed-batch benchmark](CAPACITY.md#cross-core-confirmation)
found its largest gains at two 4 KiB messages or eight 1 KiB messages
per write. Here, each persistent connection alternates single writes
and full batches. Message size stays constant within each trial.

## Results on two reserved cores

**The lowest qualifying tested shares were 50% for 4 KiB pairs and
75% for groups of eight 1 KiB messages.** At those shares, moving from
8,192 to 8,256 receive bytes increased paired throughput by 9.28% and
10.28% respectively. Both the single and batch p99 fell by at least 8%.
The [decision rule](#decision-rule) uses a 5% throughput target.

![Median paired throughput change at each batched-message share](../results/options-mixed/throughput.svg)

All 12 controls and 12 comparisons passed the strict gate. At every
nonzero share the larger capacity won all six pairs for each payload,
60 wins across 60 pairs. Even at 10% the gain was consistent, but it
was only 1.49% for 4 KiB and 0.68% for 1 KiB. A different practical
target would give different recommendations.

### 4 KiB messages, two per full write

| Share | Paired rate | Wins | CPU / message | Single p99 | Batch p99 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0% | −0.08% | 3/6 | +0.16% | +0.12% | — |
| 10% | +1.49% | 6/6 | −2.30% | −1.84% | −1.64% |
| 25% | +4.24% | 6/6 | −5.93% | −4.46% | −4.84% |
| **50%** | **+9.28%** | 6/6 | −13.18% | −8.18% | −8.36% |
| 75% | +15.98% | 6/6 | −22.94% | −13.52% | −13.85% |
| 100% | +23.22% | 6/6 | −36.03% | — | −18.77% |

### 1 KiB messages, eight per full write

| Share | Paired rate | Wins | CPU / message | Single p99 | Batch p99 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0% | +0.15% | 6/6 | −0.52% | −0.20% | — |
| 10% | +0.68% | 6/6 | −0.59% | −0.81% | −1.35% |
| 25% | +1.97% | 6/6 | −1.89% | −2.12% | −2.33% |
| 50% | +4.68% | 6/6 | −6.21% | −4.91% | −4.95% |
| **75%** | **+10.28%** | 6/6 | −14.98% | −9.23% | −9.23% |
| 100% | +24.06% | 6/6 | −36.29% | — | −19.17% |

**Keep 8,192 bytes as the general default.** Choose 8,256 for the
batch-heavy patterns above. At the same 50% message share, one in
three writes in the first workload can benefit from the extra space,
compared with one in nine in the second. The [socket trace](CAPACITY.md#one-executable)
shows how those full writes can save a read and a send.

The tables compare capacities at the same share. They do not predict
the cost of introducing batching into an application. For example,
at 8,256 bytes, median single p99 for 4 KiB was 596 µs at 0% and
665 µs at 50%. These measurements cover two fixed sizes on a single
host with a closed-loop client. No trial mixed different payload sizes
or measured time waiting in an application queue. The exact crossover
between grid points and the effect on other hosts remain open.

### Measurement record

The [archive](../results/options-mixed) contains all 288 trials. The
[server hash](../results/options-mixed/hashes.json) matches the
[cross-core run](CAPACITY.md#cross-core-confirmation). The client was
rebuilt from `a3ee3aa` with mixed-write support. The sweep includes
fresh 0% and 100% endpoints. The maximum difference between requested
and measured shares was below 0.0023 percentage points. Across all
stages, relative MAD stayed below 0.6%, worker runnable wait below
0.04% and SMT sibling activity below 0.1%.

The worker ran on CPU 3 and the client on CPU 4. The
[partition](../results/options-mixed/partition.json) included CPUs 11
and 12, their SMT siblings. [Network device counters](../results/options-mixed/selection.json)
recorded zero interrupts on those four CPUs. The observer on CPU 0
recorded [frequency and Tctl](../results/options-mixed/sensors.jsonl)
and [interrupts on CPU 10](../results/options-mixed/irq.jsonl). The
archive uses one common monotonic origin and subtracts the initial
interrupt counts. Replay from the repository root with Python 3.10+
and omit `--summary-only` for each stage's gate output.

```sh
python3 -B -m benchmarks.mixed --report results/options-mixed --summary-only
```

## Workload

The share is the percentage of **logical messages** sent in full
batches. For example, 50% with a batch of two requires two single
writes per full write. With a batch of eight it requires eight single
writes per full write. The share also equals the fraction of payload
bytes in batches because every message in a trial has the same size.

The [client](load.go) uses a deterministic schedule. For share `p` and
batch size `b`, every `p + (100 - p) * b` writes contain `p` full batches.
An accumulator spreads the full writes across that period. Each
connection starts at a different phase where possible. The schedule
continues through warmup. Each peer waits for all echoes before
sending its next write. The client generates fresh masks, advances
a sequence byte per message and checks every response in order.

For each trial, `singles` counts one-message writes, `batches` counts
full writes and `count = singles + batch * batches`. The measured
share can differ slightly from the target where a trial ends partway
through a cycle. Replay allows less than one full-write discrepancy
per connection in aggregate and checks the two pure endpoints exactly.

Throughput counts completed logical messages per second. Single p99
and batch p99 are separate write-to-all-replies measurements including
client preparation and verification. The combined p99 covers all
writes. A zero class p99 means the class was absent. The report
displays that value as a dash. No artificial waiting time for a batch
to fill is included. Worker CPU ns/message includes warmup in both
CPU time and message count.

## Decision rule

Each payload and share gets an independent six-pair A/A control at
8,256 bytes. Only a passing control leads to six A/B pairs at 8,192
and 8,256 bytes. Each pair alternates which side runs first by round.
Each trial uses 32 connections, 350 ms of warmup and ten timed seconds.
The [strict scheduling and dispersion checks](SCHEDULING.md) apply
to each stage. A failed control skips only its own comparison.
A regression returns exit 1 and an inconclusive run returns exit 3
unless a regression takes precedence. Every completed sample is kept.

For this study a **useful** result requires a passing comparison and
all of the following criteria.

- Median paired throughput gain of at least 5%.
- Faster in at least five of six pairs.
- At most 5% increase in median trial p99 for each class present.

The rate is the median of the six within-pair ratios. CPU cost and
each p99 use the ratio of the two trial medians. These practical
criteria are separate from the existing regression checks. The
reported threshold is the lowest tested share that qualifies along
with every higher share. A missing or noisy point interrupts that
sequence. No interpolation or confidence bound is implied.

## Reproduce

Build the checked client and native echo server. Select a worker
and one client on [reserved physical cores](CAPACITY.md#selecting-different-physical-cores)
with their SMT siblings also reserved. Adapt the CPU IDs to the host.

```sh
./tools/build-load
./bazelw build //:ws_echo
GOMAXPROCS=1 python3 -B -m benchmarks.mixed --worker 3 --client 4
```

The [runner](mixed.py) prints a fresh directory under `build/`.
It visits 0%, 50%, 10%, 75%, 25% and 100%, alternating the two
payloads at each share to avoid a steady increase with elapsed time.
A full sweep takes about 50 minutes. For a custom observation, use
the [comparison CLI](compare.py) with an explicit size, batch and
share list.

```sh
GOMAXPROCS=1 python3 -B compare.py --receive-capacities 8192 8256 \
  --isolation observe --first-cpu 3 --clients 4 --connections 32 \
  --case 4096 2 --batch-percent 10 25 50 --rounds 6 --seconds 10 \
  --out build/mixed-observation.json
```

Observation mode reports results on shared CPUs. Use the full sweep
for a decision with controls. The default load mode still sends
a fixed number of messages per write when the share is omitted.
