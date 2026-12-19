# Mixed WebSocket writes

How often must a connection batch messages for the 8,256-byte receive
buffer to help? The [fixed-batch benchmark](CAPACITY.md#cross-core-confirmation)
found its largest gains at two 4 KiB messages or eight 1 KiB messages
per write. Here, each persistent connection alternates single writes
and full batches. Message size stays constant within each trial.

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
