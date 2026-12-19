# Protocol verification and runtime costs

Does the [expanded proof scope](../CONFORMANCE.md) come with a runtime
cost? We compared four builds against the same v0.3 native epoll server
(`d7f6135`). The builds change executable code as well as contracts,
so the measurements cannot isolate the cost of verification itself.

## Final comparison

Four alternating rounds per workload with the same Go client. Each arrow
shows the v0.3 median followed by the median at `de28f76`. Wins count
rounds in which the candidate completed more replies per second. Each
p99 is for the entire batch.

| Payload × batch | Replies/s | Change | Wins | p99 µs | User instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| HTTP GET /health | 499,431 → 495,174 | −0.9% | 1/4 | 121.6 → 123.4 | 1,325 → 1,423 |
| 64 B × 1 | 477,935 → 513,163 | +7.4% | 3/4 | 165.2 → 122.1 | 250 → 223 |
| 64 B × 64 | 25,221,501 → 26,204,292 | +3.9% | 3/4 | 195.5 → 149.8 | 152 → 141 |
| 126 B × 32 | 12,929,179 → 13,201,754 | +2.1% | 4/4 | 152.4 → 147.8 | 326 → 269 |
| 4096 B × 1 | 459,263 → 457,010 | −0.5% | 2/4 | 138.0 → 151.8 | 779 → 725 |

WebSocket replies took fewer user instructions across these four cases.
The 126-byte batch had the most consistent throughput result. On the
64-byte single-message case, the median time spent waiting to run fell
from 21.84 to 2.91 ns per reply. Scheduling could explain part of that
gain. The 4 KiB p99 increased, and the [earlier 4 KiB regression](RUNTIME.md)
against v0.1 remains open. In a separate snapshot after batch traffic on
512 upgraded sockets, RSS was 5,824 → 5,832 KiB.

## What the intermediate builds revealed

| Candidate | Change under test | Rounds | Raw trials |
| --- | --- | ---: | ---: |
| `5da2866` | Frame contracts and masking in 32-byte, 4-byte and scalar steps | 4 | [32](../results/proofs-initial.json) |
| `fc5fe89` | HTTP boundary scanner and additional 16-byte and 8-byte masking steps | 4 | [32](../results/proofs-vectors.json) |
| `5ff29f1` | Stricter field and upgrade checks | 6 | [60](../results/proofs-http.json) |
| `de28f76` | Split on LF, require CR on each line and check Host first | 4 | [40](../results/proofs.json) |

- The first masking loop lost all four 126-byte batch pairs (−13.1%).
  After three 32-byte steps, 30 bytes remained. Adding 16-byte and
  8-byte steps cut the candidate from 340 to 269 instructions per reply.
  The final build retained that reduction.
- The first strict HTTP parser took 1,569 instructions per response
  against 1,328 for v0.3 and lost 11.5% throughput. The final parser kept
  the checks and narrowed the instruction gap to 98.
- Load varied substantially on this shared host. In the vector run, the
  4 KiB median rate rose 21.6% but only two pairs favored the candidate.
  The baseline waited 253 ns per reply to run versus 58 ns for the
  candidate. Compare within each run and treat small changes cautiously.

## Reproduce

AMD Ryzen AI MAX+ 395, Linux 7.2.15-1-omarchy, Rattle `3237c149`.
One worker on CPU 10 served 32 persistent loopback connections from
CPUs 11–15. Each trial used a fresh server, 350 ms of warmup and one
timed second. Rates and latency exclude warmup. Server counters include
setup and warmup and are divided by all verified replies. The Linux
scheduler reports worker CPU time including kernel work and time waiting
on the run queue. The perf counters cover user mode only.

From the repository root with the [toolchain](../README.md#quick-start)
and an absolute `RATTLE_ROOT`, use a full checkout containing the archived
results. The following commands use Bash and require access to perf.

```sh
python3 -B compare.py --report results/proofs.json
mkdir -p build/v03-final
git worktree add --detach build/v03-source d7f6135
build/v03-source/bazelw build //:ws_echo //:ws_wire //:ws_ring
cp build/v03-source/bazel-bin/{ws_echo,ws_ring} build/v03-final/
git worktree remove build/v03-source
./tools/build-load
git worktree add --detach build/proof-source de28f76
build/proof-source/bazelw build //:ws_echo //:ws_wire //:ws_ring
python3 -B compare.py --baseline build/v03-final --candidate build/proof-source/bazel-bin \
  --first-cpu 10 --clients 11-15 --connections 32 --rounds 4 --seconds 1 \
  --perf --case 0 1 --case 64 64 --case 126 32 --case 4096 1 --case 64 1 \
  --out build/proofs.json
git worktree remove build/proof-source
```

The first two runs used the case order `64 1`, `4096 1`, `64 64`, `126 32`.
The six-round run prepended `0 1` for HTTP. Each archive records all
cases in order, binary hashes, CPU placement and the memory snapshots.

## HTTP field parser

The [field parser](../CONFORMANCE.md#http-field-parsing) replaces the
per-line string operations in `aaf9258` with checked byte scans in
`656eb28`. The [16 trials](../results/http-fields.json) use one native
epoll worker, 64 persistent loopback connections and the same Go client.
Each request is a GET for `/health` with one Host field. This measures the
common short HTTP path. It does not exercise WebSocket token lists.

Each number is the median over four alternating rounds. Throughput counts
replies and p99 measures the full batch. The client checks every response.
Each trial includes 350 ms of warmup and two timed seconds. User-mode
instructions include setup and warmup and use all replies as the divisor.

| Requests per write | Replies/s | Change | Wins | Batch p99 µs | User instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 164,635 → 172,601 | +4.8% | 3/4 | 1,181.8 → 1,328.8 | 1,489 → 1,502 |
| 64 | 5,603,027 → 6,408,685 | +14.4% | 2/4 | 1,830.4 → 1,688.7 | 1,280 → 1,293 |

Both workloads used about 13 additional user instructions per reply
(+0.9% and +1.0%). The higher median rates do not establish a consistent
speedup on this shared machine. Single-request p99 increased by 12.4%
and the batched case won only two of four pairs. The new batched rate
varied from 4.80 to 7.09 million replies/s. Repeat on reserved CPUs
before drawing throughput or latency conclusions.

To repeat, build `//:ws_echo` and `//:ws_ring` at the two revisions as
above. Place the binaries in `build/before` and `build/after` respectively.
The comparison CLI also collects memory snapshots. The archived run used
the same measurement and reporting functions for the native trials alone.

```sh
python3 -B compare.py --report results/http-fields.json
./tools/build-load
python3 -B compare.py --baseline build/before --candidate build/after \
  --first-cpu 0 --clients 8-15 --connections 64 --rounds 4 --seconds 2 \
  --perf --case 0 1 --case 0 64 --out build/http-fields.json
```

## HTTP request parsing

The [public HTTP parser](../CONFORMANCE.md#http-request-parsing) now
checks the GET line, validates UTF-8 separately in the target and field
block, and connects the first complete header to the upgrade decision.
The [16 trials](../results/http-request.json) compare `bec356d` and
`b98258a` on the same short `GET /health` workload as the
[field parser study](#http-field-parser). The baseline server and client
hashes match the previous study's final pair. The measurements below
come from a new set of four alternating rounds.

| Requests per write | Replies/s | Change | Wins | Batch p99 µs | User instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 108,993 → 110,163 | +1.1% | 2/4 | 3,532.8 → 3,414.6 | 1,507 → 1,411 |
| 64 | 4,290,847 → 4,277,155 | −0.3% | 2/4 | 3,257.3 → 3,498.5 | 1,293 → 1,197 |

The server retired about 96 fewer user instructions per reply in both
cases (6.4% and 7.4%). Throughput wins split evenly. Single-request p99
fell by 3.3% while batch p99 rose by 7.4%. Scheduling delays were
substantial on this shared host. For single requests the baseline spent
a median 2.38 µs per reply waiting on the run queue. Repeat on reserved
CPUs before drawing conclusions about wall-clock speed or latency.
The workload excludes WebSocket handshakes and long headers.

Run `python3 -B compare.py --report results/http-request.json` to
recompute the table. To repeat the trials, use the commands above with
the two revisions in this section and change the output path to
`build/http-request.json`. Build the shared client at `bec356d` to use
the same load generator source as the archived run.
