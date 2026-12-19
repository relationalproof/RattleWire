# Independent VM measurements of the 8,256-byte receive buffer

The [earlier capacity study](CAPACITY.md) found that two workloads required
one more read per batch at 8,192 bytes than at 8,256. The [hosted measurement
run](https://github.com/relationalproof/RattleWire/actions/runs/50541162065)
compared the same two native executables on a fresh Ubuntu VM. It
verified both SHA-256 values against the [fixed-count trace](../results/capacity-probes.json)
before starting the servers. The job built the checked Go client once
from the same source with Go 1.26.11, CGO disabled, `-trimpath` and
`-buildvcs=false`.

## Guest placement

The [first guest](../results/capacity-guest/host.json) reported an
Intel Xeon 6975P-C with four vCPUs. A temporary Linux cgroup v2
partition isolated vCPUs 1–3 inside the guest. The worker used vCPU 1,
its sibling 3 stayed unused, and the client used vCPU 2 with
`GOMAXPROCS=1`. The client's sibling 0 handled normal guest work.
The partition was removed after the benchmark.

This leaves one sibling outside the partition. The guest also cannot
establish exclusive use of physical host CPUs. The results remain
observations. The [reserved-CPU test](CAPACITY.md#confirm-on-reserved-cpus)
requires isolation of every online sibling. The client used one vCPU
here and five in the earlier study, so compare builds within each pair
of runs on the same VM.

## Controls and comparisons

Each workload first runs six pairs of the candidate against itself.
The job skips its comparison when median drift exceeds 5%, relative
median absolute deviation exceeds 3%, or any trial exceeds 5% worker
runnable wait or 5% peak sibling activity. It keeps every sample,
including controls that missed the thresholds. Each trial uses 32
persistent peers and two timed seconds after 350 ms of warmup.
The starting build alternates by round.

The table shows the [first VM's results](../results/capacity-guest).
Rate and p99 columns use separate medians for each build. The paired
change uses the median of the six candidate/baseline ratios. Rates
count messages. Latency covers the entire batch.

| Bytes × batch | Control drift | Replies/s, 8,192 → 8,256 | Paired change | Batch p99 µs | Worker CPU ns/message |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4,096 × 1 | −0.13% | Skipped | — | — | — |
| 4,096 × 2 | +0.15% | 128,177 → 139,533 | +9.03% | 980.5 → 904.0 | 5,373.8 → 4,438.0 |
| 1,024 × 8 | −0.01% | 472,155 → 511,849 | +8.28% | 1,062.6 → 982.2 | 1,523.3 → 1,225.8 |
| 64 × 64 | +0.08% | 5,294,695 → 5,329,871 | +0.72% | 763.9 → 758.8 | 110.9 → 109.8 |
| 64 × 118 | −0.37% | 6,100,027 → 6,134,793 | +0.80% | 1,216.7 → 1,211.1 | 120.7 → 120.1 |

All four batch workloads won six of six pairs. The largest changes
occurred where the earlier trace found half as many reads and sends.
For two 4 KiB messages, worker CPU time per message fell by 17.4%.
For eight 1 KiB messages it fell by 19.5%. The two batches of
64-byte messages changed by less than 1% in throughput.

## Individual 4 KiB messages

The initial [same-build control](../results/capacity-guest/4096-1-control.json)
had peak sibling activity of 7.63%. The job skipped the comparison.
A [fresh job](https://github.com/relationalproof/RattleWire/actions/runs/50541678370)
waited 30 seconds after setup, then repeated only that workload with
the same limits.

This [second guest](../results/capacity-guest-single/host.json)
reported an AMD EPYC 9V74. It ran the server on vCPU 2 and the client
on vCPU 1. Siblings 3 and 0 served the same roles as in the first VM.
The [control](../results/capacity-guest-single/4096-1-control.json)
had +0.53% drift and 0.41% relative MAD, but peak sibling activity
reached 11.06%. Each of the first two controls had one sample over
the 5% sibling limit. Both controls are retained in full.

The [final job](https://github.com/relationalproof/RattleWire/actions/runs/50541842658)
specified three consecutive blocks on one fresh VM before collecting
data. Each block started with its own six control pairs. Only a stable
control could trigger a six-pair baseline comparison in that block.
All three blocks ran regardless of the preceding outcome. No trial
was removed or replaced.

The [third guest](../results/capacity-guest-blocks/block-1/host.json)
reported an Intel Xeon 6973P-C. Placement was the same as in the second
guest. The following table shows the controls and the comparisons they
permitted. The two activity columns refer to the control.

| Block | Control drift | Peak worker wait | Peak sibling activity | 8,256 paired rate | Faster pairs | p99 µs, 8,192 → 8,256 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [1](../results/capacity-guest-blocks/block-1) | +1.18% | 0.18% | 3.80% | −0.54% | 2/6 | 658.5 → 651.7 |
| [2](../results/capacity-guest-blocks/block-2) | +2.35% | 0.18% | 7.63% | Skipped | — | — |
| [3](../results/capacity-guest-blocks/block-3) | +0.16% | 0.17% | 2.12% | −2.21% | 0/6 | 648.4 → 677.9 |

The candidate was slower in ten of twelve measured single-message
pairs. The median change across the twelve ratios was −1.25%.
Neither block crossed the 5% loss threshold, but a smaller regression
remains plausible. The candidate also used slightly more worker CPU
time per message in both blocks (5,958.9 → 5,971.1 ns and
5,960.6 → 6,021.0 ns). Batch and single-message comparisons ran on
different VMs. Their absolute rates should not be combined.

**Keep the 8,192-byte default.** The observed batch gains warrant
further testing, but the guest setup leaves a client sibling shared
and single-message throughput moved down in both measured blocks.
The hosted observations do not pass the reserved-CPU gate.

## Replay

From the repository root, run the following with Python 3.10 or newer.
The reports use only archived data.

```sh
python3 -B -m benchmarks.guest_capacity results/capacity-guest
python3 -B -m benchmarks.guest_capacity --single-only results/capacity-guest-single
for block in results/capacity-guest-blocks/block-*; do
  python3 -B -m benchmarks.guest_capacity --single-only "$block"
done
```

The [replay code](guest_capacity.py) checks server hashes against the
earlier probes, requires one client hash and kernel per run, validates
the placement and alternating trial order, and recalculates the control
decision. The [strict confirmation](confirm_capacity.py) rejects these
observation files even if every numeric threshold is satisfied.

## Reproduce a block

Use the [capacity builds](CAPACITY.md#reproduce) on an independent
Linux guest with AVX2. The test jobs reserved guest vCPUs 1–3 in an
isolated cgroup v2 partition. They ran the benchmarks as the job user,
then removed the partition. Choose distinct worker and client cores
from the available partition as reported by the guest. This example
uses the first guest's topology. It measures individual 4 KiB messages.

```bash
CGO_ENABLED=0 go build -trimpath -buildvcs=false -o build/load benchmarks/load.go
export GOMAXPROCS=1
common=(--first-cpu 1 --clients 2 --isolation observe --rounds 6 --seconds 2
        --connections 32 --case 4096 1 --candidate build/capacity/8256)
python3 -B compare.py "${common[@]}" --baseline build/capacity/8256 --out build/4096-1-control.json
```

Check the printed control statistics against the limits above before
running the comparison on the same VM. Observation mode exits zero
for any complete measurement, even if it exceeds a noise limit.

```bash
python3 -B compare.py "${common[@]}" --baseline build/capacity/8192 --out build/4096-1-comparison.json
```
