# Choosing an I/O backend

Keep the application in one module implementing `Default`, `HttpHandler`
and `WebSocketHandler`. The [stateful example](../examples/handlers/src/app.rt)
uses the same implementation with three event loops.

| Entry point | Select at launch | Configuration | Validation |
| --- | --- | --- | --- |
| [Native Rattle](../examples/handlers/src/main.rt) | epoll | `Server::new(port)`, 1–64 workers, shared listener or reuseport | O3 verdict with fallback disabled in the example |
| [Hosted](../examples/handlers/src/host.rt) | `epoll` | Single worker, ephemeral port | Separate Rattle library check and socket tests |
| Same hosted binary | `1` through `256` | Single io_uring worker, maximum completions per iteration, default 64 | Same as hosted epoll |

All listeners bind to IPv4 loopback and print their port. Native epoll is
the default. The experimental host requires liburing and a Linux kernel
that allows io_uring with SINGLE_ISSUER and DEFER_TASKRUN for the ring
mode. Selecting a backend that fails to initialize stops the process.

The separate [completion prototype](../experimental/completion/) runs
the echo handler with Rattle-owned sessions and a liburing driver. Its
completion API is experimental and outside the public server interface.

## Host an application

The hosted entry point in `src/host.rt` exports a single handler type
along with the allocator and C entry points. Make the type visible to
the parent module, for example `pub struct App`. Its state must be
`Send` and owned for the connection lifetime.

```rust
#![dialect(Rust)]

mod app;

wire_server::export_handler!(app::App);
```

Add the following rule to the application's BUILD.bazel. The rule includes
`wire_server` and `std`. Supply extra application crates via `deps`.

```starlark
load("@rattlewire//wire-runtime:host.bzl", "wire_host")

wire_host(name = "handlers_host")
```

Build both the library and the executable. The library target is named
after the host target with a `_wire` suffix by default. From the RattleWire
root, run the [example](../examples/handlers/README.md) with either backend.

```sh
./bazelw build //examples/handlers:handlers_host_wire //examples/handlers:handlers_host
bazel-bin/examples/handlers/handlers_host 64
# Stop with Ctrl+C before trying the other loop.
bazel-bin/examples/handlers/handlers_host epoll
```

## Transport contract

The [dispatcher](../wire-server/src/lib.rt) owns HTTP, upgrade, WebSocket
and close decisions. The transport owns the descriptor, buffers and
scheduling. The [native loop](src/lib.rt) calls the dispatcher directly.
The [foreign adapter](../wire-server/src/host.rt) translates the same
result to [wire.h](c/wire.h).

A [peer](../wire-server/src/lib.rt) owns its handler and any unfinished
fragmented or streamed message. The first fragment or oversized data
header lazily acquires an assembly with 4,096 payload bytes. Even a
64 KiB message reuses that array and the usual input and output buffers. Each native event loop and the hosted session table
cache at most one reset assembly after delivery. Partial messages are
dropped on disconnect before descriptor or session reuse. A reset does
not scrub storage. Only the new message's written prefix is visible.

1. Assign a unique live descriptor below 4096. Create a fresh handler
   lazily. Keep it through HTTP keep-alive and upgrade. A hosted worker
   holds a mutex around its Rattle session table during dispatch. Callbacks
   run synchronously and must avoid reentering the host.
2. Append a successful read to the retained input, up to the selected capacity
   (8,192 bytes on the C hosts).
   Dispatch with exclusive, disjoint input and 16384-byte output buffers.
   Borrowed slices expire on return. Preserve input beyond `used`.
3. Write `length` bytes from output, or from input starting at a nonzero
   `offset` for an inline reply. Inline replies consume all input. Retain
   the unsent bytes after a short write. Resume the write before any read
   or callback. A retryable error leaves the operation in place.
4. After output drains in AwaitClose, wait for the peer Close for up
   to 500 ms. The monotonic deadline starts once and never moves with
   incoming data. Pending output before this point has no write timeout.
   Closing requests `shutdown(SHUT_WR)` immediately after the last write.
   If an open WebSocket ends with unread input and a final reply, the
   transport then discards up to 8 KiB of further TCP data for at most
   500 ms. This drain ends at EOF and never invokes the parser.
   In a live mode, if `more` is set, dispatch the retained suffix immediately. An incomplete suffix without
   `more` waits for another read. The [stream checks](c/stream.c) reject
   continuations without both input and output progress.
5. EOF, reset, fatal errors and cancelled completions discard the session.
   The host queues at most one operation per descriptor, waits for that
   completion, then calls `ws_disconnect` before closing the descriptor.
   The current host has no API for requesting cancellation or graceful
   shutdown. Never reuse storage while a kernel operation still owns it.

Each native worker and hosted loop tracks only active waits in deadline
order. With no waits, polling has no timeout. Both epoll implementations
expire due descriptors before polling. On io_uring, expiry shuts down the
socket to wake its outstanding receive. The completion retires the
descriptor and buffer even if input raced the deadline. Scheduling can
delay observation of expiry.

The exported ABI is internal to a matched host build. The joined executable
has **no end-to-end Rattle verdict**. The C event loops, buffer ownership
across the ABI and kernel operations are tested separately. See the
[handler tests](../check_handlers.py), [transport tests](../tests/stream_test.c)
and [proof scope](../README.md#proof-scope).

## Native buffer ownership

[Buffers and Transfer](src/transfer.rt) separate the input owned
by the peer from the 16 KiB scratch shared by its worker. Inline replies
keep the input until the last byte is accepted. Other replies borrow
scratch during the callback. A blocked write copies just the remaining
scratch bytes into a reusable peer vector. Neither path reads again
while output is pending. Pool reset clears logical lengths and flags.
It does not wipe the underlying allocations.

See [native backpressure](../CONFORMANCE.md#native-backpressure) for
the checked transitions and the assumptions behind byte conservation.
Run the deterministic short-write test with
`./bazelw run //tests/transfer:transfer_checks`.

## Native registration keys

On Linux x86-64, epoll carries a 64-bit key in each event. Zero denotes
the listener. For clients, the low 12 bits are the descriptor and the
upper 52 bits are a serial number. Each listener owns its serial counter.
Round-robin workers share one issuer. With reuseport each listener and
its worker have a separate epoll instance. Keys are local to that scope.

Each accept consumes a new serial, including registrations that later
fail. Exhausting all 2⁵² − 1 serials ends that accept loop with an I/O
error before the next registration can wrap. The descriptor limit
remains 4,096. An empty slot remembers its last key. Both timer expiry
and worker handoff take ownership only when the key matches.

Both the worker and the shared handoff inbox reserve space for 4,096
slots. They initialize only the prefix through the largest descriptor
seen by that table. Closing a connection leaves the initialized prefix
in place to preserve the retired key. A single high descriptor can
still grow the table to its full size.

The native server selects the input array at startup. Both the default
8,192-byte array and the optional 8,256-byte array use the same generic
session, transfer contracts and pool code. Each worker has a single
session type, so reusing a buffer always preserves its capacity. The
[three-size experiment](../benchmarks/CAPACITY.md#reproduce) also tests
8,208 bytes by changing `DEFAULT_RECEIVE_CAPACITY` in a temporary build.
The post-FIN discard budget uses its own `DRAIN_LIMIT` of 8,192 bytes.
The HTTP scanner enforces the same header limit at all three capacities.

The [native buffer layout](../benchmarks/LOCALITY.md) groups connection
metadata ahead of the input array. Payload alignment depends on the
allocator, handler type and frame position. The codec accepts unaligned
slices and makes no alignment assumption.

See [native connection lifetime](../CONFORMANCE.md#native-connection-lifetime)
for the proof and its assumptions.
