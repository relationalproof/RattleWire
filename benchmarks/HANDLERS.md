# Cost of the v0.2 handler API

The same HTTP health and WebSocket echo routes ran in two pure Rattle
builds. The [v0.1 build](https://github.com/relationalproof/RattleWire/tree/a411976)
dispatched requests directly. The [v0.2 build](https://github.com/relationalproof/RattleWire/tree/66ad34f)
uses `Server::run::<Echo>()`, connection-local handlers and a resumable
output buffer. Both versions use direct binary forwarding. These numbers
measure the reference policy, which bypasses the binary message callback.
Applications with their own work in `on_message` should measure that work
separately.

## Results

Numbers run from v0.1 to v0.2. The [timing run](../results/handlers.json)
provides rates, relative changes, faster rounds and p99. The last two
columns come from the [separate perf run](../results/handlers-perf.json).
Rates count verified replies per second. Latencies cover the entire
batch. Each cell uses the median of four trials.

| Workload | Replies/s | Change | Wins | p99 µs | Profiled rate change | Instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| HTTP | 455,710 → 437,832 | -3.9% | 1/4 | 165 → 165 | +1.6% | 1310.5 → 1327.7 |
| WS 64 B × 1 | 416,896 → 459,620 | +10.2% | 4/4 | 195 → 159 | +1.5% | 244.3 → 264.8 |
| WS 4096 B × 1 | 430,187 → 374,012 | -13.1% | 0/4 | 241 → 289 | +11.4% | 774.7 → 794.9 |
| WS 64 B × 64 | 21,593,576 → 21,263,331 | -1.5% | 1/4 | 323 → 345 | -2.0% | 163.4 → 152.7 |

Small, unbatched binary replies gained 10.2% in the timing run and 1.5%
in the profiled run. The 64-message batch lost 1.5% and 2.0%, respectively.
Its instruction count fell even though its rate decreased. Do not infer
an overall speedup from any one case.

### Memory

With 512 upgraded sockets still open after 64 replies each, process RSS
rose from 5,756 to 5,828 KiB (+72 KiB) in both runs. In each build RSS
was the same immediately after upgrade and after the batches. This is a
snapshot of the echo server, which has a stateless handler. State retained
by an application adds to its own memory footprint.

### Follow-up on 4 KiB messages

For 4,096-byte replies the two runs moved in opposite directions. The
unprofiled comparison lost all four rounds and had higher p99. We repeated
that case in [eight unprofiled rounds](../results/handlers-4k.json) with
three timed seconds per trial and the same binaries and CPU placement.

The longer repeat fell from 403,594 to 377,241 replies/s (−6.5%). The
new server won one of eight rounds. Median trial p99 rose from 227 to
234 µs. Treat the 4 KiB path as an outstanding regression. The samples
do not isolate whether connection state, dispatch or machine load explains
the difference.

## Method

Both experiments used Linux x86-64 on a shared Ryzen AI MAX+ 395. One
epoll worker ran on CPU 2 and the same Go client ran on CPUs 3–7 with
32 persistent connections. The runs alternated version order in each
round and started a fresh server for each trial. Warmup was 350 ms.
Each profiled trial lasted one timed second and each unprofiled trial
lasted two. We divided user-mode server instructions by all verified
replies including warmup. The reported throughput excludes warmup.

The data cover 80 trials including the follow-up, with binary hashes included. The machine also
ran other work. Short runs vary with scheduling, and a difference in
median rates does not establish a general speedup. CPU counters exclude
kernel and client work.

### Reproduce

Follow the [baseline build steps](../BUFFERS.md#method-and-reproduction)
with `a411976` as the old revision. Run from the repository root.

```sh
python3 -B compare.py --baseline build/baseline --first-cpu 2 --clients 3-7 \
  --connections 32 --case 0 1 --case 64 1 --case 4096 1 --case 64 64 \
  --rounds 4 --perf --out build/handlers-perf.json
python3 -B compare.py --baseline build/baseline --first-cpu 2 --clients 3-7 \
  --connections 32 --case 0 1 --case 64 1 --case 4096 1 --case 64 64 \
  --rounds 4 --seconds 2 --out build/handlers.json
python3 -B compare.py --baseline build/baseline --first-cpu 2 --clients 3-7 \
  --connections 32 --case 4096 1 --rounds 8 --seconds 3 --out build/handlers-4k.json
```

To inspect the stored samples, run `python3 -B compare.py --report results/handlers.json`
or substitute `results/handlers-perf.json`.
