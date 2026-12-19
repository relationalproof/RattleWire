# RattleWire roadmap

RattleWire is a high-performance HTTP and WebSocket library for Rattle, built with formal verification in mind.

The goals are low memory use, predictable performance, embedding without a
server dependency, explicit proof boundaries, interchangeable I/O and
benchmarks that another developer can reproduce.

## Module boundaries

| Module | Responsibility | Current status |
| --- | --- | --- |
| [wire-core](wire-core/) | HTTP and WebSocket parsing, encoding and protocol contracts | Public buffer API. No listener, event loop or foreign host. |
| [wire-runtime](wire-runtime/) | epoll, io_uring, connections, backpressure and buffer reuse | Pure Rattle epoll plus a separate experimental C host. The runtime still calls the reference policy. |
| [wire-server](wire-server/) | Application-facing server and handler API | Contains the reference routes and echo policy today. The public Handler API is planned. |
| [rattlewire](src/main.rt) | CLI and reference server | Runs the loopback server. The previous `ws_echo` target is retained. |
| [benchmarks](benchmarks/) | Checked load generation, CPU and memory measurements, regression comparisons | Root commands remain available. Results include raw samples and reproduction steps. |

## v0.1 · Embeddable protocol core

Implemented in the current tree. An [independent application](examples/embedded/)
depends on `@rattlewire//wire-core:wire_core` and handles a custom GET
target and WebSocket response using its own buffers. Both existing servers
use the library. The supported protocol subset and output ownership rules
are documented in the [codec guide](wire-core/README.md).

## v0.2 · Stable HTTP and WebSocket handlers

Expose HTTP and WebSocket handlers through `wire-server`. Specify request
lifetimes, message ownership, error propagation and close behavior. Use
the same API for a user implementation and the reference server. Verify
compatibility by compiling downstream applications against that API.

## v0.3 · Replaceable I/O

Separate the application policy from connection scheduling. Define how a
backend reports reads, partial writes, cancellation and disconnects. Run
the same handler and lifecycle tests on epoll and io_uring. Compare CPU
time, memory, throughput and tail latency under the same loads.

## v0.4 · Proofs and protocol compatibility

Extend the existing frame-size proof to parsing bounds, consumption of
partial input, encoding sizes and mask handling. Build a conformance
matrix for HTTP/1.1 and WebSocket requirements with positive, negative,
interoperability and fragmented-input cases. Track unsupported features
and failures explicitly. Report machine-checked properties separately
from protocol test results and identify every foreign-code boundary.
