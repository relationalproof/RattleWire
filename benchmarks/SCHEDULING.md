# Native worker regression tests and profiles

The [4 KiB comparison](LOCALITY.md) left a question about scheduling.
On the same shared machine, even **two copies of the same executable**
gave a 27.2% difference in the median paired rate for 64 B messages.
The fixed-count socket trace gave a more useful result. Two masked
4 KiB frames exceed an 8 KiB read by 16 bytes, so batching these frames
saved no read or send calls in this test.

## Run on reserved cores

Use a Linux runner with scheduler isolation already configured. This
example uses one logical CPU per physical core, CPU 2 for the server
and 3–7 for the Go client. Check the topology on your runner first.

```sh
lscpu -e=CPU,CORE,SOCKET
cat /sys/devices/system/cpu/isolated
cat /sys/fs/cgroup/cpuset.cpus.isolated
```

On the Ryzen AI MAX+ 395 used here the online SMT siblings are 18–23.
All twelve CPUs need to be in the union of those Linux isolation lists
for this placement. Either list may be absent. The six selected CPUs
must also be in the runner's affinity mask. Use a dedicated runner with
other jobs and interrupt handling kept off those cores. The harness
checks the reported isolation and pins its children. It never changes
boot options, cgroups, interrupt routing or other processes. Linux can
still schedule explicitly pinned work on isolated CPUs.

Build the baseline with the [worktree instructions](LOCALITY.md#reproduce).
For a comparison against the current checkout, run from the repository root.

```sh
./tools/build-load
./bazelw build //:ws_echo
./tools/test-regression build/locality/ab9a7e4 bazel-bin 2 3-7
```

The [script](../tools/test-regression) first runs the candidate against
itself. A successful control permits a baseline vs candidate run. Each
stage alternates which build runs first for six pairs per case with
32 persistent peers and two seconds of timed work per trial. The cases
are 4 KiB × 1, 64 B × 1 and 64 B × 64. See `build/control.json` and
`build/regression.json` for the completed stages. Use the exit status
of the current invocation since a stopped run can leave older files.

The [decision rules](isolation.py) are initial engineering thresholds.
They apply to the median of the per-round candidate/baseline rate
ratios. The existing `rate` line in compare.py reports a separate ratio
of medians. No rounds are discarded.

| Exit | Meaning |
| ---: | --- |
| 0 | Every case passed the checks. Observation mode also returns zero on successful collection and prints `observed`. |
| 1 | A clean case lost more than 5% and the candidate was slower in at least 75% of pairs. Execution failures can also exit nonzero. Check the log for `regression`. |
| 2 | Invalid invocation or isolation unavailable at preflight. |
| 3 | Inconclusive. A control drifted by more than 5% in either direction, a loss lacked agreement, or the noise limit was exceeded. |

Noise limits apply to both stages. The median absolute deviation of
paired ratios divided by their median must be at most 3%. Every trial
must spend at most 5% of worker runnable time waiting for a CPU
(`runqueue_ns / (cpu_ns + runqueue_ns)`). Peak activity on any unused
SMT sibling must be at most 5%, measured over the client lifetime via
`/proc/stat`. These checks include warmup. They do not detect every
source of interference, such as shared memory bandwidth or changes
in clock speed. Latency percentiles and RSS remain diagnostic.

## Shared-host observations

The host had no CPUs listed as isolated. Strict preflight exited 2.
These [control](../results/scheduler-aa.json), [comparison](../results/scheduler-ab.json)
and [repeat](../results/scheduler-ab-repeat.json) runs used
`--isolation observe`. The first comparison overlapped a preliminary
tracer test on a separate process near its end. The repeat ran separately.
All three used the same checked load generator and server hashes as the
[earlier study](../results/cache-final2.json). The control used the
candidate on both sides.

| Paired rate change | 4 KiB × 1 | 64 B × 1 | 64 B × 64 | Highest worker wait share |
| --- | ---: | ---: | ---: | ---: |
| Same executable | −0.5% | −27.2% | −2.9% | 59.0% |
| Baseline → candidate | −3.8% | −6.7% | −7.6% | 62.0% |
| Repeat | +5.4% | +21.7% | −9.9% | 60.1% |

Every case had a trial with an SMT sibling 100% busy. No throughput
verdict follows from these runs. To reproduce the observation protocol
using the same revisions as the earlier study, run the following in Bash.

```bash
for run in aa ab ab-repeat; do
  before=ab9a7e4
  if [[ $run == aa ]]; then before=339ed6d; fi
  python3 -B compare.py --baseline "build/locality/$before" --candidate build/locality/339ed6d \
    --first-cpu 2 --clients 3-7 --connections 32 --rounds 6 --seconds 1 --isolation observe \
    --case 4096 1 --case 64 1 --case 64 64 --out "build/scheduler-$run.json"
done
python3 -B compare.py --report results/scheduler-aa.json
```

## Count calls independently of throughput

Run `python3 -B -m benchmarks.batching` with strace in PATH or set
`STRACE` to its location. The [probe](batching.py) uses one native
worker and 32 upgraded connections. Each of 16 rounds prepares a batch
per peer, writes to every peer and checks every response byte before
continuing. The [trace summary](../results/batching.json) covers the
period from the last upgrade response through the last data response.
It checks total wire bytes in both directions. The detached tracer
changes timing, including how many descriptors are ready per poll.

| Payload × batch | Input bytes/batch | Reads | Sends | epoll_wait | Reads + sends per message |
| --- | ---: | ---: | ---: | ---: | ---: |
| 64 B × 1 | 70 | 512 | 512 | 46 | 2 |
| 64 B × 8 | 560 | 512 | 512 | 252 | 0.25 |
| 64 B × 64 | 4,480 | 512 | 512 | 200 | 0.03125 |
| 64 B × 117 | 8,190 | 512 | 512 | 153 | 0.0171 |
| 64 B × 118 | 8,260 | 1,024 | 1,024 | 263 | 0.0339 |
| 64 B × 128 | 8,960 | 1,024 | 1,024 | 380 | 0.03125 |
| 4 KiB × 1 | 4,104 | 512 | 512 | 220 | 2 |
| 4 KiB × 2 | 8,208 | 1,024 | 1,024 | 311 | 2 |

No retries or interest changes appeared during these exchanges. Every
successful readiness event led to one read in the aggregate. With
118 small messages the second read returned 68 bytes. With two 4 KiB
messages it returned 16. TCP can deliver different splits, so these
counts describe this workload only. A future experiment could compare
a slightly larger receive buffer against the existing 8 KiB capacity
and measure both per-peer RSS and single-message performance.

## Sample the native event loop

Use an unstripped binary and perf with permission to sample user cycles.
The [sampler](hotspots.py) uses the checked Go client and keeps only
symbol-relative histograms. It runs separately from strace and the
regression tests. This run used Linux 7.2.15-1-omarchy, perf 7.3.7-1
and strace 7.3.

```sh
python3 -B -m benchmarks.hotspots --cpu 2 --clients 3-7
objdump -d --start-address=0x11ca4 --stop-address=0x11cf6 bazel-bin/ws_echo
```

The [profile](../results/hotspots.json) includes setup and warmup.
Perf sampled `cycles:u` every 100,003 events. The table uses sample
counts. The XOR loop column is a subset of the inlined worker symbol
`wire_runtime::serve#27b7c6fdf5e77e48`, offsets [0x2e14, 0x2e66)
for this exact binary. It covers four consecutive vector loads, XORs
and stores per iteration. Other masking paths lie outside this range.

| Workload | Samples | Unknown | Worker symbol | In-place XOR loop |
| --- | ---: | ---: | ---: | ---: |
| 64 B × 1 | 2,939 | 1,991 | 882 | 0 |
| 64 B × 64 | 7,097 | 1,291 | 5,746 | 0 |
| 4 KiB × 1 | 2,298 | 1,139 | 1,129 | 424 |
| 4 KiB × 2 | 4,045 | 1,620 | 2,367 | 446 |

For 4 KiB × 1 the loop accounted for 18.5% of all samples. For 64 B ×
64, the short frame header path at offsets [0x2f11, 0x2f5b) accounted
for 1,613 samples. The compiler inlined protocol work into the worker.
Unknown samples, instruction sampling skid and kernel time outside this
event limit attribution. These locations guide isolated experiments.
They cannot predict the end-to-end benefit of an optimization.
