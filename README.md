# RattleWire

[![Transport and benchmark tests](https://github.com/relationalproof/RattleWire/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/relationalproof/RattleWire/actions/workflows/ci.yml)

**RattleWire is a high-performance HTTP and WebSocket library for Rattle, built with formal verification in mind.**

Use [wire-server](wire-server/README.md) to write one set of HTTP and
WebSocket handlers. Run them on [native epoll or a hosted epoll/io_uring
loop](wire-runtime/README.md). Use [wire-core](wire-core/README.md) when
your application already owns the event loop and buffers.

**v0.4 scope** · Per-connection state, bodyless HTTP/1.1 GET, WebSocket
upgrades and fragmented or single-frame messages. The single-worker C host
is experimental. The [compatibility matrix](CONFORMANCE.md) maps each
checked property to code and tests. Protocol verification remains partial.
See the [roadmap](ROADMAP.md) for remaining work.

[Quick start](#quick-start) · [Handler API](wire-server/README.md) · [Embedded example](examples/embedded/README.md) · [Tests](#tests) · [Benchmarks](#benchmark-findings) · [Proof scope](#proof-scope)

## Quick start

Use an x86-64 Linux machine with AVX2, GCC and a built Rattle compiler.
The measurements use [Rattle revision `3237c14`](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).
If you need the compiler, follow the [upstream bootstrap instructions](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source)
first. Bootstrapping can take several hours.

From the RattleWire repository root, point `RATTLE_ROOT` to the directory
containing Rattle's `MODULE.bazel` and `build/rattle` executable. The
wrapper defaults to `../../rattle/rattle`. It uses the checkout's Bazel
when available, or you can set `BAZEL` to a Bazel executable.

```sh
export RATTLE_ROOT=/absolute/path/to/rattle/rattle
./bazelw build //examples/handlers:handlers
bazel-bin/examples/handlers/handlers
```

The [stateful example](examples/handlers/README.md) prints its port.
Try `GET /hello`, visit `/visit` twice on a persistent connection or
open a WebSocket at `/chat`. The [application](examples/handlers/src/app.rt)
implements `HttpHandler` and `WebSocketHandler`. Its [native entry point](examples/handlers/src/main.rt)
starts the loop with `Server::new(0).run::<App>()`. To use this in your own project,
depend on `@rattlewire//wire-server:wire_server` and follow the
[external build instructions](examples/handlers/README.md#build-outside-the-repository).

### Use only the codecs

```sh
./bazelw build //wire-core:wire_core //examples/embedded:embedded
bazel-bin/examples/embedded/embedded
```

The [example](examples/embedded/src/main.rt) handles a custom route and
answers a WebSocket message without starting a listener. To embed it in
another Bazel module, add `@rattlewire//wire-core:wire_core` to your
Rattle target's dependencies and follow the
[standalone build instructions](examples/embedded/README.md).

## Run the reference server

| Endpoint | Behavior |
| --- | --- |
| `GET /health` | Returns `200 OK` with the body `ok`. Supports keep-alive. |
| `GET /ws` | Upgrades to WebSocket. Echoes masked text and binary messages up to 65,536 bytes using [4 KiB windows](wire-server/README.md#large-messages) and handles Ping, Pong and Close. |

The **reference server** binds to `127.0.0.1`
and lacks TLS, authentication, idle timeouts and write timeouts.

```sh
./bazelw build //:rattlewire
bazel-bin/rattlewire --help
bazel-bin/rattlewire
```

The server prints its port and keeps running. In a second terminal, set
`PORT` to the number it printed. Try HTTP with curl or open an interactive
WebSocket session with [websocat](https://github.com/vi/websocat).

```sh
PORT=12345  # replace with the printed port
curl -fsS "http://127.0.0.1:$PORT/health"
websocat "ws://127.0.0.1:$PORT/ws"
```

Type a message in websocat and press Enter to see it echoed. Stop the
server with Ctrl+C.

### Receive capacity

Both native commands, `rattlewire` and `ws_echo`, use 8,192 input bytes
per session by default. For workloads that often send two 4 KiB or eight
1 KiB WebSocket messages together, try 8,256 bytes in the same build.
In a [mixed-write sweep](benchmarks/MIXED.md), the first tested
shares to sustain at least 5% higher throughput with the latency
checks were 50% of messages in 4 KiB pairs and 75% in 1 KiB groups
of eight. The shares count messages across both single and batched
writes.

```sh
bazel-bin/rattlewire 4 round-robin --receive-capacity 8256
```

Embedded applications can use
[`Server::new(0).receive_capacity(8256).run::<App>()`](wire-server/README.md#listener-and-lifetime).
The extra 64 bytes let the masked frames fit in one read when they arrive
together. [Socket traces](benchmarks/CAPACITY.md#one-executable) show the
difference. Check single-message performance on your workload before
enabling it. The C hosts keep their fixed 8,192-byte input.

## I/O backends

To switch the [stateful example](examples/handlers/README.md) to io_uring,
build `//examples/handlers:handlers_host_wire` and
`//examples/handlers:handlers_host`, then run
`bazel-bin/examples/handlers/handlers_host 64`. The
[runtime guide](wire-runtime/README.md) covers the build rule, port selection,
buffer lifetimes and disconnect behavior. The commands below run the
reference echo policy.

| Command | Workers | How it handles connections |
| --- | --- | --- |
| `bazel-bin/ws_echo` | 1 | Pure Rattle epoll, the default |
| `bazel-bin/ws_echo 4 round-robin` | 4 | One listener distributes connections across workers |
| `bazel-bin/ws_echo 4 reuseport` | 4 | Each worker listens on the same port |
| `bazel-bin/ws_ring epoll` | 1 | C epoll control using the exported Rattle parser |
| `bazel-bin/ws_ring 64` | 1 | C io_uring host processing up to 64 completions per iteration |

`ws_echo` accepts 1–64 workers and defaults to round-robin distribution.
Both servers decline client file descriptors numbered 4096 or higher.

The experimental host requires liburing headers and the shared library,
plus a kernel that permits io_uring with `SINGLE_ISSUER` and
`DEFER_TASKRUN`. Build both targets to check the parser library separately.

```sh
./bazelw build //:ws_wire //:ws_ring
bazel-bin/ws_ring 64
```

The [host loop](wire-runtime/c/ring.c) waits for one completion, then processes up to
the chosen limit (1–256, default 64) without a batching timer. It keeps
one operation in flight per descriptor so buffers stay live through
[partial writes](wire-runtime/c/stream.c).

The [experimental completion engine](experimental/completion/) moves
session handling and partial I/O decisions into Rattle, reusing the native
buffer pool. A C driver still submits operations through liburing.

## Proof scope

The O3 `rattlewire` and `ws_echo` builds check Rattle proofs with
fallback disabled. The [final-frame decoder](CONFORMANCE.md#final-websocket-frame-decoding)
proves exactly when to return a frame, request more input or report
1002, 1007 or 1009. Replacing the suffix after a complete frame preserves
its opcode, endpoint and decoded payload. WebSocket contracts also cover
exact encoded bytes and inline or batched binary forwarding.
[Fragment assembly](wire-core/src/fragments.rt) checks
sequencing, cumulative bounds and mask rotation. A partial text window
can retain at most three bytes of an unfinished scalar. Every text
delivery from an initialized stream ends on a UTF-8 boundary.
The [stream proof](CONFORMANCE.md#stream-conservation) shows
that concatenating delivered windows recovers the decoded payload in
order, with the exact sum of declared lengths, for a completed chain
of reads with interleaved Ping and Pong frames. The server uses a checked
[dispatch step](wire-core/src/fragments/streaming/dispatch.rt) that
advances the cursor before issuing a single-use delivery. The checked
[handler handoff](CONFORMANCE.md#handler-handoff) selects one callback
per data delivery, except for whole binary messages opted into direct
forwarding. It checks payload bytes, chunk flags and the returned action.
Native epoll uses [checked buffer transitions](CONFORMANCE.md#native-backpressure)
to preserve the unread input and offer only the unsent bytes after a
short write. A finite chain of successful writes and pauses conserves
each queued reply. The [connection lifetime proof](CONFORMANCE.md#native-connection-lifetime)
rules out access by retired registration keys after a slot is reused.
Socket behavior, the full loop and application code remain separate obligations.
The [Close state machine](CONFORMANCE.md#closing-a-connection) checks
the reply bytes, terminal dispatch decisions and short write cursors.
A handler-initiated Close waits up to 500 ms for the peer after the
last queued write. The event loops enforce the deadline.

The [public HTTP parser](CONFORMANCE.md#http-request-parsing) proves
exactly when to accept a bodyless GET, wait for more input or reject it
under RattleWire's bounded HTTP/1.1 grammar. A successful parse preserves
the target and consumes only the first header. The
[field proof](CONFORMANCE.md#http-field-parsing) rules out duplicate
Host, version and key fields anywhere in that header and relates the
close and WebSocket upgrade decisions to the original bytes.
The [opening handshake](CONFORMANCE.md#opening-a-websocket)
checks the canonical nonce, padded SHA-1 input and exact 129-byte reply
for a supplied token. The server enters Open only after queuing that reply.
Functional equivalence of the accept token calculation remains open.

Joined executables such as `ws_ring` and `handlers_host` have **no end-to-end Rattle verdict**.
The Linux model excludes io_uring. Build the exported Rattle library separately
to check it. The C host, [foreign-call boundary](wire-server/src/host.rt)
and kernel buffer lifetimes remain outside that guarantee.

## Tests

### Fast checks without a Rattle compiler

Run `./tools/test-fast` on Linux with GCC, gcov, the address and undefined
behavior sanitizers, liburing headers, Python 3.10+ and Go 1.22+.
[GitHub Actions](.github/workflows/ci.yml) runs this suite and `go vet`
on pull requests and pushes to `main`.

These checks compile the C host, exercise the transport with a test
double, and drive the Go client against a scripted TCP peer. They verify
that a bad handshake, incorrect reply or invalid Close frame prevents a
rate from being reported. They also check the archived benchmark data.

### Full checks with Rattle

Only the full suite builds the Rattle targets, checks the proofs and
exercises the actual epoll and io_uring servers. It includes the fast
checks above.

Run `python3 -B check_workers.py bazel-bin/rattlewire` after building the reference server
to test just the pure Rattle server. For the full suite, install the
experimental backend dependencies above, Go 1.22+, Python 3.10+ and GCC
with gcov. The tests also use Linux procfs. Install Node.js with a global
WebSocket implementation to include independent WebSocket client tests.

```sh
./test.sh
```

Proof regressions run one at a time by default. On machines with enough
memory, `RATTLEWIRE_PROOF_JOBS=4 ./test.sh` tests up to four mutations
per Bazel invocation. See [reproduction details](CONFORMANCE.md#reproduce).

| Test | What it checks |
| --- | --- |
| [Core API checks](tests/codecs/src/main.rt) | Checks partial HTTP input, 4,352 request-line substitutions, 10,240 field combinations and rotations, 36 singleton pairs, 512 field byte substitutions, 6,144 nonce substitutions, 262 upgrade capacity cases, 262,144 header and Close cases, 25 consecutive frame pairs and 8,423,180 incomplete binary frame prefixes for payloads through 4,096 bytes. Tests exact and short output buffers, 4,105 splits of a first fragment and all 8,210 split positions in the streaming text fixture. |
| [Native transfer tests](tests/transfer/src/main.rt) | All 16,385 split positions in a 16 KiB write, retries, replacement of worker scratch, inline Close, invalid completions and reset. |
| [Native lifetime tests](tests/transfer/src/lifecycle.rt) | All descriptor indices, event positions, stale access, repeated retirement, key exhaustion and timeout boundaries. |
| [Transport unit tests](tests/stream_test.c) | Partial writes, in-place replies, leftover input and invalid parser results. Requires 100% line and branch coverage of **`stream.c` only**. |
| [Parser boundary tests](tests/wire_test.c) | Calls the exported Rattle parser with exact and undersized buffers at every binary payload length. Checks sentinels, an incomplete suffix and in-place replies. |
| [Proof regression](check_proof.py) | 205 targeted mistakes in isolated copies must trigger their expected proof or type diagnostics. |
| [Compatibility tests](check_conformance.py) | Tests HTTP field grammar, the header limit, 128 ordinary-route and 64 upgrade-route field combinations, 64 independently computed accept tokens, all 256 first frame bytes, a standard masking example and independent clients across three backends. |
| [Autobahn](AUTOBAHN.md) | Optional Docker run with 246 cases on each backend. Each had 243 strict passes, three informational cases and zero failures in the archived run. [Case 3.4](AUTOBAHN.md#case-34-during-dispatcher-testing) passed 1,000 consecutive repeats per backend after the TCP drain change. |
| [Handler integration](check_handlers.py) | Runs two applications on native epoll and both host loops. Checks state across upgrade, isolation, errors, callback traces with and without binary forwarding, callback counts across 8 MiB of ordered output to a slow reader, bounded Close waits, 128 simultaneous closes, reset and descriptor reuse. |
| [Worker integration](check_workers.py) | Both listener strategies with 1, 4 and 16 workers, including descriptor cleanup and epoll registrations. |
| [Completion prototype](check_completion.py) | Tests the Rattle engine with live io_uring at limits 1, 64 and 256 and checks compatibility at 64. |
| [Host integration](check_ring.py) | C epoll and io_uring at limits 1, 64 and 256, every binary payload length from 0 through 4,096 bytes, and 256 concurrent connections. |

The [shared TCP tests](check.py) exercise upgrades, split reads, coalesced
frames, invalid requests, slow readers and connection reuse. An unavailable
backend fails the full suite.

## Benchmark findings

The [HTTP request parser comparison](benchmarks/PROOFS.md#http-request-parsing)
measured 96 fewer server user instructions per `GET /health` reply
(6.4–7.4%). Throughput wins split evenly in both workloads. Batch p99
rose 7.4% for 64 requests per write on the shared host.

The [HTTP field parser comparison](benchmarks/PROOFS.md#http-field-parser)
measured about 13 extra user instructions per `GET /health` reply
(roughly 1%). Median throughput rose on the shared host, but single-request
p99 increased and batched throughput wins were split evenly.

The [streaming study](benchmarks/STREAMING.md) covers 64 KiB messages,
512 simultaneous assemblies and 96 single-frame trials. Native epoll
held at 8,420 KiB RSS as each peer advanced from 4,095 to 65,535 bytes.
Direct binary forwarding cut user instructions per batched reply by
about 8%. Throughput changes reversed across CPU placements.

The [native backpressure comparison](benchmarks/STREAMING.md#native-backpressure)
measured 2.8–8.7% more user instructions per reply. Both versions used
8,432 KiB RSS during the 512-peer streaming probe. Shared-host throughput
varied by payload size, including a 9.5% drop at 4 KiB.

The [receive capacity study](benchmarks/CAPACITY.md) compared three
native input sizes in 180 socket trials. At 8,256 bytes the server
halved read and send counts for batches of two 4 KiB or eight 1 KiB
messages in the fixed-count trace. Single-message throughput varied
across CPU placements. An [independent VM study](benchmarks/GUEST.md)
measured 9.03% and 8.28% higher paired throughput for those two batch
sizes. On a separate VM, individual 4 KiB messages were slower in ten
of twelve measured pairs. The native default remains 8,192 bytes.

For repeatable measurements, the [dedicated runner guide](benchmarks/deploy/README.md)
covers the read-only CPU probe, local checks and a private one-job
GitHub Actions workflow. To compare both capacities in one executable, run
`python3 -B -m benchmarks.confirm_capacity --same-binary --worker 2 --clients 3-7`
on [reserved CPUs](benchmarks/CAPACITY.md#confirm-on-reserved-cpus).
The [custom paired runs](benchmarks/CAPACITY.md#custom-paired-runs)
support other workloads and replayable observations on shared hosts.

In a [cross-core confirmation](benchmarks/CAPACITY.md#cross-core-confirmation),
two disjoint pairs of physical cores on one host passed all four
stages. At 8,256 bytes, median paired throughput rose 25.1–25.9%
for 4 KiB × 2 and 24.8–25.0% for 1 KiB × 8. The larger buffer won all
24 pairs for those batches. Changes on the other three workloads
stayed within 1%. The [core selector](benchmarks/CAPACITY.md#selecting-different-physical-cores)
avoided active network interrupt targets on the repeat.

The [native regression runner and profiles](benchmarks/SCHEDULING.md)
check CPU isolation and repeatability before comparing throughput.
In a fixed-count trace, a batch of 117 masked 64 B messages fit in one
read. At 118 the same worker needed two reads and two sends per batch.

In a [single and low-batch profile](benchmarks/LOW_BATCH.md), Linux
charged 86.6–88.3% of worker CPU time to system time. One closed-loop
client core kept the worker thread busy for at most 61% of the test
window. In the [client scaling sweep](benchmarks/SATURATION.md), two
independently pinned clients saturated the worker CPU. Softirqs took
38–40% of that CPU even though the thread itself used about 60%.

With four pinned client processes, [io_uring at completion limit 64](benchmarks/SATURATION.md#backend-comparison-under-load)
delivered 10.6–14.7% more replies/s than native epoll across four
loopback workloads. Median paired p99 fell 49–52%. At limit 1,
io_uring trailed both epoll variants in median throughput.

The [completion sweep and engine comparison](benchmarks/LIMITS.md)
found little benefit above 32 completions per iteration. With 128 peers
and 64 B echoes, raising the cap from 64 to 128 changed paired throughput
by −0.02%. The Rattle completion prototype ran 1.20–4.15% slower than
the hosted ring at 64 across four 32-peer workloads.

The [4 KiB follow-up](benchmarks/LOCALITY.md) measured a 3.1–4.9%
drop in CPU time for isolated forwarding with aligned payloads.
Initializing descriptor slots on demand helped lower RSS by 248–252 KiB
with 512 streaming peers. Socket throughput improved in six of twelve
paired trials.

The [connection lifetime comparison](benchmarks/LIFETIME.md) measured
72 KiB more RSS during the same 512-peer probe. Single 4 KiB WebSocket
replies lost 4.5–8.3% throughput across two CPU placements.

The [fragmentation study](benchmarks/FRAGMENTS.md) covers 120 socket
trials. Reusing one assembly per event loop improved throughput for
two-fragment messages in 64 B × 64 batches by 43.1% over the initial
implementation. The final single-frame controls lost 5.9–14.4% against
the previous tree on a heavily loaded host. More isolated measurements
are needed to quantify that regression.

The [4 KiB forwarding study](benchmarks/FORWARDING.md) includes 116
socket trials and a hot-buffer benchmark. The public codec build measured
377,582 → 379,467 replies/s (+0.5%) and 346 → 299 µs p99 against
the previous v0.4 build over eight pairs. An extra 4,100-byte copy added
about 18 ns in the isolated test. Host scheduling varied across trials.

The [v0.4 protocol study](benchmarks/PROOFS.md) records 164 trials against
v0.3. The final build reduced user instructions per WebSocket reply in
all four workloads. Batches of 32 × 126 bytes gained 2.1% throughput
and won all four pairs. HTTP throughput fell 0.9% with stricter field
checks. The 4 KiB p99 rose from 138 to 152 µs on this shared host.

The [v0.3 runtime study](benchmarks/RUNTIME.md) includes 188 trials.
With 32 connections, io_uring at a completion limit of 64 led native
epoll by 15.1% on 64-byte messages and 0.6% on 4 KiB messages. With 512
live sockets after batch traffic it used 14,260 KiB of RSS versus
5,828 KiB for native epoll. The v0.3 native server still trailed v0.1
on 4 KiB throughput and p99 in both unprofiled CPU placements using
the original load generator. See the raw trials for scheduling variation.

### Earlier handler comparison

The [v0.2 handler comparison](benchmarks/HANDLERS.md) measures the reference
server before and after adopting the public API. It includes memory snapshots,
throughput and p99 latency. The longer 4 KiB repeat measured a 6.5%
throughput regression. The echo policy opts into binary forwarding,
so the measurements exclude custom message processing.

### Earlier codec extraction

The [core extraction benchmark](benchmarks/CORE.md) compares the single-worker
echo server before and after the library split. The four workloads in the
repeat without perf showed median throughput changes between −0.7% and
+1.6%. The report also includes the slower profiled run and all raw samples.

### Earlier buffer and scaling measurements

The [reply buffer comparison](BUFFERS.md) measures user-mode CPU costs,
memory use and throughput with 1, 4 and 8 workers. With 512 WebSockets
still open after batched traffic, the pure Rattle server used **5,752 KiB**
of resident memory, down from **10,972 KiB** in the previous build.
The new server shares a scratch buffer within each worker and saves a
private copy of the unsent bytes when a scratch-backed write blocks.

### Earlier comparison of I/O backends

In [eight follow-up rounds](RESULTS.md#follow-up-on-64-byte-frames-with-32-connections)
with one worker, 32 connections and 64-byte WebSocket messages, the median
rates were **479,218 replies/s** for pure Rattle epoll and **484,219 replies/s**
for io_uring with a limit of 64. Median trial p99 was 167 µs and 171 µs,
respectively. The small throughput difference varied across runs.

A separate [fixed-work trace](RESULTS.md#server-syscall-counts) showed
88% fewer server syscalls for io_uring than for the C epoll control.
The corresponding throughput gain was much smaller. See the
[method and all 96 timed trials](RESULTS.md) before comparing machines.

## Reproduce the measurements

Read an existing run with Python alone. From the repository root, run

```sh
python3 -B bench.py --report results/confirm.json
```

New runs also record worker CPU and run queue time per verified reply from
Linux `/proc/PID/schedstat`, including warmup. A separate memory check
reads `smaps_rollup` with 512 upgraded sockets. The timed client requires
one complete response before sending another message on a connection.

The report compares each backend's median rate with pure Rattle epoll
and counts how often it was faster in the same round. It rejects missing
or duplicate trials, inconsistent rates and out-of-order percentiles.

To drive the running reference server, build the Go client.
Use `-size 0` for HTTP or 1–65,536 bytes for WebSocket. The client checks
each 4 KiB window and the final continuation for large binary replies.
Batches support up to 256 messages and 1 MiB total payload.

```sh
./tools/build-load
build/load -port "$PORT" -c 32 -size 64 -batch 1 -time 2s
```

Each connection waits for all replies in a batch before writing again.
Throughput counts messages and latency covers the entire batch.
`-reconnect` includes setup and teardown for HTTP or 64-byte WebSocket
messages at batch size one.

For the backend comparison, run the full test suite first. The scripts
launch their own servers and save JSON under `build/`. The default CPU
affinity uses CPU 2 for the server and CPUs 3–7 for the client. Adjust
`--cpu` and `--clients` to fit your machine. The final command requires
strace and permission to trace child processes.

```sh
python3 -B bench.py
python3 -B bench.py --case 64 32 --seconds 2 --rounds 8 --out build/confirm.json
python3 -B count_calls.py
```

## License

RattleWire is licensed under the [Apache License, Version 2.0](LICENSE).
