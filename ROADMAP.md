# RattleWire roadmap

RattleWire is a high-performance HTTP and WebSocket library for Rattle, built with formal verification in mind.

The goals are low memory use, predictable performance, embedding without a
server dependency, explicit proof boundaries, interchangeable I/O and
benchmarks that another developer can reproduce.

## Module boundaries

| Module | Responsibility | Current status |
| --- | --- | --- |
| [wire-core](wire-core/) | HTTP and WebSocket parsing, encoding and protocol contracts | Public buffer API. No listener, event loop or foreign host. |
| [wire-runtime](wire-runtime/) | epoll, io_uring, connections, backpressure and buffer reuse | Application handlers work on native epoll, hosted epoll and hosted io_uring. |
| [wire-server](wire-server/) | Application-facing server and handler API | Public Server, HttpHandler and WebSocketHandler APIs with connection-local state. |
| [rattlewire](src/main.rt) | CLI and reference server | Runs the loopback server. The previous `ws_echo` target is retained. |
| [benchmarks](benchmarks/) | Checked load generation, CPU and memory measurements, regression comparisons | Root commands remain available. Results include raw samples and reproduction steps. |

## v0.1 · Embeddable protocol core

Implemented in the current tree. An [independent application](examples/embedded/)
depends on `@rattlewire//wire-core:wire_core` and handles a custom GET
target and WebSocket response using its own buffers. Both existing servers
use the library. The supported protocol subset and output ownership rules
are documented in the [codec guide](wire-core/README.md).

## v0.2 · Stable HTTP and WebSocket handlers

Implemented in the current tree. The [public API](wire-server/README.md)
defines borrowing, per-connection state, handler failures, response limits
and close behavior. The CLI uses the same interface as the
[standalone application](examples/handlers/). The [socket tests](check_handlers.py)
exercise upgrades, interleaved clients and slow readers.

## v0.3 · Replaceable I/O

Implemented through [separate entry points](wire-runtime/README.md).
Native epoll supports multiple workers. The experimental single-worker
host selects epoll or io_uring at launch. The same [handler tests](check_handlers.py)
exercise backpressure, upgrade, connection reset and reuse. The benchmark
records CPU time, memory, throughput and tail latency. The hosted binary
remains outside the Rattle verdict. Explicit cancellation and graceful
shutdown are still open. The [completion prototype](experimental/completion/)
reuses Rattle sessions behind a liburing driver. The [upstream proposal](experimental/completion/UPSTREAM.md)
describes the model and ownership work needed for native ring operations.

## v0.4 · Proofs and protocol compatibility

The [compatibility matrix](CONFORMANCE.md) covers the bounded protocol
subset. It links HTTP scan, frame header, encoding and mask contracts to
the implementation and lists separate socket and interoperability tests.
The [single-frame decoder](CONFORMANCE.md#final-websocket-frame-decoding)
has two-way contracts for success, incomplete input and each error code.
A separate proof allows any suffix after the first complete frame.
Encoding and binary forwarding carry contracts for payload and buffer
handling. The regression suite checks 205 targeted changes against
specific proof and type diagnostics.

[Autobahn groups 1–7](AUTOBAHN.md) cover bounded reassembly and
interleaved controls. All 243 strict cases pass on each backend with the
[streaming API](wire-server/README.md#large-messages) and a 64 KiB echo
limit. Three cases are informational. The [stream conservation proof](CONFORMANCE.md#stream-conservation)
covers arbitrary finite chains of successful codec reads, including
frame-by-frame length conservation with Ping and Pong interleaving.
Each text delivery is valid UTF-8. Header acceptance and payload
progress are checked separately from the outer socket loop. The shared
dispatcher commits the cursor and issues a linear delivery for each
ready window. The [handler handoff](CONFORMANCE.md#handler-handoff)
checks callback selection, arguments and results for whole messages
and streamed chunks. [Native backpressure](CONFORMANCE.md#native-backpressure)
covers the visible input suffix, short writes, scratch ownership, one-shot
resume and logical buffer reset. A finite chain of these prefix operations
preserves byte order and contents.
The [Close state machine](CONFORMANCE.md#closing-a-connection) checks
terminal actions and ordered output through short writes. The
[opening handshake](CONFORMANCE.md#opening-a-websocket) checks eligibility,
challenge construction and the exact 101 append before switching modes.
The [public HTTP parser](CONFORMANCE.md#http-request-parsing) proves
acceptance, rejection and incomplete input in both directions for our
bounded GET grammar. The field proof establishes singleton uniqueness
by byte position. Remaining work includes functional equivalence of the
accept calculation and linking the protocol dispatcher, handler state
and buffer transitions across an entire connection. The
[native lifetime proof](CONFORMANCE.md#native-connection-lifetime)
excludes stale grants after retirement within one slot. Linking the
acceptor inbox to worker ownership, timer queue ordering and actual
shutdown remains open.
All three event loops bound the peer Close wait and the separate TCP drain.
Continue monitoring [case 3.4](AUTOBAHN.md#case-34-during-dispatcher-testing)
under varied scheduling and network delays.
Extensions and HTTP bodies remain unsupported.

The [4 KiB study](benchmarks/FORWARDING.md) measures the copy cost and
scheduler wait separately. Repeat on reserved cores before attributing
changes in tail latency to the codec.
