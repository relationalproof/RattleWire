# 4 KiB echo, buffer alignment and descriptor allocation

The [lifetime comparison](LIFETIME.md) reported throughput losses of
8.3% and 4.5% for unfragmented 4 KiB binary messages. Repeating the
comparison with the same binaries and load generator gave smaller losses
of 2.5% and 1.0%. The original cause remains uncertain. Both builds
placed payloads at the same offsets.

Two changes address costs we could measure independently. Grouping
metadata ahead of the input moved the reference server's payloads onto
32-byte boundaries. Reserving descriptor capacity once and initializing
slots on demand reduced resident memory. The combined build won six
of twelve socket pairs. That is insufficient evidence of a repeatable
throughput improvement.

## Which addresses changed?

The [GDB probe](layout.py) runs separately from timing. It holds 32
clients open, upgrades each connection and checks a masked binary echo.
For each descriptor, the 4,100-byte send starts four bytes into the
input. The 4,096-byte payload starts eight bytes into the input after
the frame header and mask. Each pair of [observed page offsets](../results/cache-layout.json)
occurred 16 times per executable.

| Build | Revision | Input offset within 4 KiB page | Payload offset modulo 32 |
| --- | --- | --- | ---: |
| Before registration keys | `1d659c2` | 584, 2632 | 16 |
| Lifetime baseline | `ab9a7e4` | 584, 2632 | 16 |
| Grouped metadata | `fe9f0b7` | 600, 2648 | 0 |
| Grouped metadata and incremental slots | `339ed6d` | 88, 2136 | 0 |

The [32-byte masking loop](../wire-core/src/masking.rt) can now process
each of these 128 vectors inside one 64-byte cache line. At the old
offset, half of them crossed a line. This observation depends on the
tested compiler, allocation pattern, handler and frame position. Parsing
and forwarding still support arbitrary alignment.

## Isolating alignment

The [hot-buffer harness](forward.c) ran the same exported Rattle handler
on the same memory, changing only the frame offset. It rotates the four
positions over 12 rounds of one million calls each. Each sample checks
the returned lengths and final bytes. The table gives median thread CPU
nanoseconds per call. It excludes socket I/O and scheduling delays.

| CPU | Input offsets | Before | Aligned | Change | Faster pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| [2](../results/alignment-2.csv) | 584 → 600 | 58.79 | 55.93 | −4.9% | 12/12 |
| 2 | 2632 → 2648 | 58.25 | 56.31 | −3.3% | 11/12 |
| [10](../results/alignment-10.csv) | 584 → 600 | 59.96 | 58.11 | −3.1% | 12/12 |
| 10 | 2632 → 2648 | 59.96 | 57.89 | −3.4% | 12/12 |

The measured saving is about 2–3 ns in this hot-buffer workload.
Socket replies take microseconds, including work in the kernel.

## Paired socket trials

Each row compares two executables with one native epoll worker, 32
persistent connections and six pairs of two-second runs. The starting
build alternates by round. The client checks each reply. Each median
is calculated over the six trials for that build. The rate change is
the ratio of medians. Only compare builds within the same row because
load on the shared machine changed substantially between runs.

| Comparison and CPU | Replies/s before → after | Change | Faster pairs | Worker CPU ns/reply | Run queue ns/reply | L1 data loads/reply | L1 misses/reply |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Before keys → baseline, 2](../results/cache-base2.json) | 360,401 → 351,352 | −2.5% | 2/6 | 1,624 → 1,675 | 32 → 16 | 545 → 543 | 73.6 → 75.5 |
| [Before keys → baseline, 10](../results/cache-base10.json) | 259,384 → 256,719 | −1.0% | 2/6 | 1,321 → 1,331 | 1,764 → 1,734 | 542 → 539 | 70.2 → 71.9 |
| [Baseline → grouped, 2](../results/cache-pack2.json) | 139,537 → 119,783 | −14.2% | 2/6 | 3,154 → 3,362 | 1,396 → 1,878 | 558 → 423 | 80.3 → 80.6 |
| [Baseline → grouped, 10](../results/cache-pack10.json) | 158,674 → 172,872 | +8.9% | 2/6 | 2,890 → 2,815 | 905 → 770 | 551 → 416 | 79.3 → 79.8 |
| [Baseline → combined, 2](../results/cache-final2.json) | 112,902 → 126,366 | +11.9% | 3/6 | 3,489 → 3,408 | 2,535 → 1,993 | 559 → 418 | 79.9 → 80.9 |
| [Baseline → combined, 10](../results/cache-final10.json) | 89,874 → 101,786 | +13.3% | 3/6 | 3,904 → 3,811 | 3,581 → 2,874 | 559 → 420 | 80.9 → 80.2 |

The combined build used about 25% fewer reported L1 data load events.
Miss counts were similar. The worker spent about 2.3–2.4% less CPU time
per reply and about 20% less time waiting for a CPU. The latter accounts
for much more time per reply. Neither the alignment experiment nor the
counters establish why the original two builds differed.

An additional [short control run](../results/cache-controls.json) on
CPU 10 compared the baseline with **grouped metadata alone**. HTTP
changed by +4.5%, single 64 B by −12.1%, single 4 KiB by −11.3% and
64 B × 64 by +0.9%. These results also varied with scheduling.

## Memory

The separate [512-peer probe](STREAMING.md) measured 8,500 → 8,252 KiB
RSS on CPU 2's comparison and 8,504 → 8,252 KiB on CPU 10's. This
saves 248–252 KiB per single-worker process in that workload. The
descriptor table still reserves all 4,096 entries. Only the prefix up
to the largest observed descriptor is initialized. The [growth
contract](../CONFORMANCE.md#native-connection-lifetime) preserves
existing registrations and retired keys. A high descriptor can still
force full initialization.

## Reproduce

Use Bash, a full Git checkout, the [Linux toolchain](../README.md#quick-start)
and an absolute `RATTLE_ROOT`. This run used a Ryzen AI MAX+ 395, Linux
7.2.15-1-omarchy and Rattle `3237c1496`. CPU affinity was fixed, but
the cores were shared with other jobs. The offset probe needs GDB,
unstripped Linux x86-64 binaries and 4 KiB pages.

```bash
./tools/build-load
mkdir -p build/locality
for rev in 1d659c2 ab9a7e4 fe9f0b7 339ed6d; do
  git worktree add --detach build/locality/src "$rev"
  build/locality/src/bazelw build //:ws_echo
  mkdir -p "build/locality/$rev"
  cp build/locality/src/bazel-bin/ws_echo "build/locality/$rev/"
  git worktree remove build/locality/src
  python3 -B -m benchmarks.layout "build/locality/$rev/ws_echo"
done

./bazelw build //:forward_bench
for cpu in 2 10; do
  taskset -c "$cpu" bazel-bin/forward_bench --alignment >"build/locality/alignment-$cpu.csv"
done

compare_locality() {
  local name=$1 before=$2 after=$3 cpu=$4 cpus=$5
  shift 5
  python3 -B compare.py --baseline "build/locality/$before" --candidate "build/locality/$after" \
    --first-cpu "$cpu" --clients "$cpus" --cache --connections 32 \
    --out "build/locality/$name.json" "$@"
}

for cpu in 2 10; do
  clients="$((cpu + 1))-$((cpu + 5))"
  common=("$cpu" "$clients" --case 4096 1 --rounds 6 --seconds 2)
  compare_locality "base$cpu" 1d659c2 ab9a7e4 "${common[@]}"
  compare_locality "pack$cpu" ab9a7e4 fe9f0b7 "${common[@]}"
  compare_locality "final$cpu" ab9a7e4 339ed6d "${common[@]}" --streaming-memory
done
compare_locality controls ab9a7e4 fe9f0b7 10 11-15 --rounds 4 --seconds 1.5 \
  --case 0 1 --case 64 1 --case 4096 1 --case 64 64 --streaming-memory
```

`--cache` enables `--perf` and requires permission to count all six
user-space events simultaneously. The parser checks that perf reports
100% running time for each of `cycles:u`, `instructions:u`,
`L1-dcache-loads:u`, `L1-dcache-load-misses:u`, `dTLB-load-misses:u`
and `cache-misses:u`. Event meanings vary by processor. Load event
counts do not measure bytes transferred.

Worker CPU time (including kernel time) and run queue delay come from
`/proc/PID/schedstat`. These and the perf counters are divided by all
verified replies including warmup. The client's timed rate excludes
warmup. To review an archived comparison without hardware counters, run
`python3 -B compare.py --report results/cache-final10.json`.
