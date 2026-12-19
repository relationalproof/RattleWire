# Cost of extracting wire-core

A cross-crate call on every frame can be expensive when many frames
arrive in one read. We compared the [previous server](https://github.com/relationalproof/RattleWire/tree/d3ec9f6)
against two builds of the extracted library and reference server.

The [initial extraction](https://github.com/relationalproof/RattleWire/tree/ec9cf88)
took 223 user-mode instructions per reply on 64-byte batches of 64,
up from 161. It lost all four rounds by rate (−8.2% by medians).
The emitted binary retained separate calls for the echo loop and
binary forwarding. [Explicit inlining](https://github.com/relationalproof/RattleWire/commit/b9003eb)
lets the compiler specialize those paths across crate boundaries.

## Results

Rates and p99 compare the old server with the final split build in the
second run. Instructions show the old server, initial extraction and
final extraction in order. Wins count faster rounds for the final version
against its paired baseline.

| Workload | Replies/s | Change | Wins | Batch p99 µs | Instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| HTTP | 372,097 → 370,742 | -0.4% | 1/4 | 245 → 377 | 1130 → 1408 → 1314 |
| 64 B × 1 | 388,821 → 356,747 | -8.2% | 1/4 | 209 → 354 | 263 → 353 → 247 |
| 4096 B × 1 | 333,151 → 277,527 | -16.7% | 0/4 | 329 → 1163 | 790 → 886 → 780 |
| 64 B × 64 | 18,006,278 → 16,704,571 | -7.2% | 2/4 | 429 → 907 | 161 → 223 → 164 |

Explicit inlining recovered most of the 64-byte batch instruction cost.
For single binary frames, the final build executed fewer instructions
per reply than the old one. HTTP now validates more inputs and computes
the response length for arbitrary bodies. Its instruction count rose.
The benchmark also includes TCP scheduling and the Go client. The final
profiled run had higher p99 values and lower median rates in all four
workloads. In particular, the 4 KiB case lost four rounds out of four.

### Repeat without perf

We repeated all four comparisons using the same binaries, CPU placement
and connection count, with two timed seconds per trial and no perf
counters. [Raw repeat data](../results/core-repeat.json).

| Workload | Replies/s | Change | Wins | Batch p99 µs |
| --- | ---: | ---: | ---: | ---: |
| HTTP | 508,882 → 505,226 | -0.7% | 1/4 | 118 → 118 |
| 64 B × 1 | 512,311 → 520,641 | +1.6% | 3/4 | 116 → 114 |
| 4096 B × 1 | 462,907 → 459,933 | -0.6% | 1/4 | 134 → 134 |
| 64 B × 64 | 25,524,499 → 25,414,638 | -0.4% | 1/4 | 155 → 156 |

The large latency increases from the profiled run did not reproduce.
Across the four workloads the repeat showed median rate changes from
−0.7% to +1.6%. Median trial p99 changed by less than 2 µs in each case.
Baseline rates also moved substantially between sessions. The different
trial duration, profiling and shared machine load make it difficult to
attribute that variation to a single cause. These samples do not
establish performance equivalence.

## Method

[Initial comparison](../results/core-initial.json) · [Final comparison](../results/core.json)

Both experiments used Linux x86-64 on the same Ryzen AI MAX+ 395,
32 persistent loopback connections and a single pure Rattle epoll worker
on CPU 2. The Go client used CPUs 3–7 and checked every reply. Each
configuration ran for four rounds with alternating order and a fresh
server, 350 ms of warmup and one timed second per sample. Both sets of 32 profiled samples
are included. Reported rates and latencies are medians of trial values.
Perf counters include setup and warmup. We divide them by all verified
replies including warmup. They exclude the kernel and client.

To repeat the final comparison, follow the [baseline build steps](../BUFFERS.md#method-and-reproduction)
with `d3ec9f6` as the old revision. Then run

```sh
python3 -B compare.py --baseline build/baseline --first-cpu 2 --clients 3-7 \
  --connections 32 --case 0 1 --case 64 1 --case 4096 1 --case 64 64 \
  --rounds 4 --perf --out build/core.json
python3 -B compare.py --report build/core.json
python3 -B compare.py --baseline build/baseline --first-cpu 2 --clients 3-7 \
  --connections 32 --case 0 1 --case 64 1 --case 4096 1 --case 64 64 \
  --rounds 4 --seconds 2 --out build/core-repeat.json
```

For this run the old server was built in a temporary Bazel package
from the archived source of that revision. Build paths can affect binary
hashes. To inspect the archived measurements without a compiler or perf,
pass either result file to `python3 -B compare.py --report`.
