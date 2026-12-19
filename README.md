# RattleWire

Loopback HTTP and WebSocket benchmark for x86-64 Linux. Derived from the
ws_echo experiment in the local Rattle checkout. The server accepts HTTP/1.1
GET /health and WebSocket upgrades on /ws. It supports complete masked
text and binary frames up to 4096 bytes, Ping, Pong and Close. It is a
research prototype for local tests. It lacks TLS, authentication, message
fragmentation, timeouts and production resource controls.

## Build and check

Use a built Rattle compiler at `../../rattle/rattle/build/rattle`, or set
`RATTLE_ROOT` to the directory containing Rattle's MODULE.bazel and build/.
The wrapper uses the checkout's Bazel if available. Override with `BAZEL`
if needed. The first build checks the standard library and can take minutes.

```sh
./bazelw build //:ws_echo
python3 -B check_workers.py bazel-bin/ws_echo
bazel-bin/ws_echo 4 round-robin
```

The server prints its ephemeral port and binds only to 127.0.0.1. Use
`curl http://127.0.0.1:PORT/health` or `ws://127.0.0.1:PORT/ws`.
The default is one worker. Choose 1–64 and either `round-robin` (default)
or `reuseport`. The latter binds an independent listener per worker.
The process declines client descriptors at or above 4096.

The O3 build checks Rattle proofs with fallback disabled. The functional
contract in src/limits.rt covers frame sizes. Wire tests exercise the
protocol, slow readers, pooled buffers and worker handoff. They do not
establish full protocol correctness or liveness.

## Checked load generator

Build with Go 1.22 or later using `./tools/build-load`. Pass the printed
port to `build/load -port PORT -c 32 -size 64 -batch 1 -time 2s`. The
client checks each response, including handshake tokens and frame payloads.
Use size 0 for HTTP. The client waits for all replies to one batch before
sending the next. Rates count messages and latencies cover entire batches.
`-reconnect` includes connection setup and teardown at depth one.

## Experimental io_uring host

Requires Linux with SINGLE_ISSUER and DEFER_TASKRUN support, liburing
development headers and the shared library. Build all three targets so
the Rattle protocol library is independently checked.

```sh
./bazelw build //:ws_echo //:ws_wire //:ws_ring
bazel-bin/ws_ring 64
```

This single-worker executable runs the same Rattle protocol code. Pass
`epoll` to select its matched epoll control or a completion batch limit
from 1 to 256 for io_uring. The default is 64. The loop waits for one
completion and takes up to the limit without adding a batching timer.
It allows only one in-flight operation per descriptor. This keeps each
buffer live until its request completes, including partial sends.

The pure Rattle `ws_echo` target retains its verdict. The joined `ws_ring`
image has **no end-to-end verdict**. The Linux model excludes io_uring.
Rattle checks the exported parser library separately. The C host,
foreign-call boundary, kernel buffer lifetimes and joined executable
remain outside that guarantee.

## Run the test suite

From this repository run `./test.sh`. It builds all targets and requires
the compiler and liburing described above, Go 1.22+, Python 3.10+, GCC
with gcov, Linux procfs and permission to use io_uring. An unavailable
backend fails the suite. To check only the Rattle server, use the first
two commands in [Build and check](#build-and-check).

- `tools/test-stream` measures **stream.c only** with a test double for
  the parser. It fails below 100% line coverage or if any branch was never
  taken. It covers partial sends, in-place replies, incomplete suffixes,
  invalid parser results and attempts to read before writes finish.
- `check_proof.py` copies the sources to a temporary Bazel package, changes
  the extended frame overhead from eight bytes to seven, and requires
  the checker to reject the changed implementation at the long clause.
- `check_workers.py` runs the shared wire tests on both listener strategies
  at 1, 4 and 16 workers. It checks epoll registrations, socket flags
  and descriptor cleanup.
- `check_ring.py` runs the same wire tests on the C epoll loop and on
  io_uring at limits 1, 64 and 256. Each configuration echoes every binary
  payload length from 0 through 4096 and exercises 256 live connections.
  The suite also checks the Go client's batch and reconnect modes.

The wire tests use real TCP connections. They check HTTP errors, WebSocket
handshakes, split reads, coalesced frames, invalid messages, backpressure
and connection reuse. These tests give behavioral coverage. There is no
repository-wide line or branch coverage measurement.

## Reproduce the measurements

After `./test.sh`, choose available CPU numbers with `--cpu` and
`--clients` if the defaults are unsuitable. The syscall experiment
requires strace with tracing of child processes allowed. Set `STRACE`
to an executable path if needed.

```sh
python3 -B bench.py
python3 -B bench.py --case 64 32 --seconds 2 --rounds 8 --out build/confirm.json
python3 -B count_calls.py
```

Outputs go to `build/`. See [measurements and limitations](RESULTS.md)
for the recorded trials, throughput, latency and syscall counts.
