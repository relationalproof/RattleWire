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
