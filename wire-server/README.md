# Server and handlers

Use `@rattlewire//wire-server:wire_server` in a Rattle application. The
[example](../examples/handlers/src/app.rt) imports this target and the
standard library. It provides HTTP routes, a WebSocket endpoint and state
that survives an upgrade.

```rust
#![dialect(Rust)]

use std::io;
use wire_server::{Action, HttpHandler, Message, Request, Response, Server, WebSocketHandler};

#[derive(Default)]
struct App;

impl HttpHandler for App {
    fn on_request<'a>(&'a mut self, req: &'a Request<'_>) -> Response<'a> {
        match req.target {
            "/hello" => Response::Ok(b"Hello!"),
            "/chat" => Response::Upgrade,
            _ => Response::NotFound,
        }
    }
}

impl WebSocketHandler for App {
    fn on_message<'a>(&'a mut self, message: Message<'a>) -> Action<'a> {
        match message {
            Message::Text("bye") => Action::Close(1000),
            Message::Text(_) => Action::Text("welcome"),
            Message::Binary(bytes) => Action::Binary(bytes),
        }
    }
}

fn main() -> io::Result<()> {
    Server::new(0).workers(4).run::<App>()
}
```

## Listener and lifetime

- `Server::new(port)` binds IPv4 loopback. Zero requests an ephemeral
  port. The server prints its bound port, then blocks in the epoll loop.
  `run` returns an I/O error on bind failure.
- `.workers(n)` defaults to one. Zero and values above 64 return
  `InvalidInput`. A shared listener distributes connections round-robin
  unless `.reuse_port(true)` selects one listener per worker.
- `.receive_capacity(bytes)` selects the native input array for every worker.
  Choose 8192 (default) or 8256. Other values cause `run` to return
  `InvalidInput` before binding. The larger size adds 64 bytes per
  allocated session, including pooled sessions. The HTTP header limit,
  post-FIN drain budget and WebSocket message limits stay the same.
  See the [batch measurements](../benchmarks/CAPACITY.md#one-executable).
- Implement `Default`, `HttpHandler` and `WebSocketHandler` on one type
  with no borrowed configuration (`'static`). A worker constructs the
  handler lazily on the first socket event. HTTP keep-alive and a
  successful upgrade preserve that instance. Disconnect drops it before
  storage returns to the pool. Application state is private to a connection.
- Callbacks are synchronous. Blocking work delays the other connections
  on that worker. Request targets and message data borrow the input.
  Replies may borrow that input or the handler's own storage for the
  duration of encoding. The runtime retains unsent bytes across short
  writes and resumes a pipeline without invoking a callback twice.

## HTTP

`HttpHandler::on_request` receives one parsed bodyless HTTP/1.1 GET.
`req.target` includes the query string. `req.close` and `req.accept`
indicate a requested close and a validated upgrade respectively. The
[codec guide](../wire-core/README.md) describes the limits. Invalid
requests receive 400 and close before reaching the application.

| Return value | Wire behavior |
| --- | --- |
| `Response::Ok(body)` | 200 with a computed Content-Length. Maximum body size is 4,096 bytes. |
| `Response::NotFound` | 404 with an empty body. |
| `Response::Upgrade` | An eligible request enters WebSocket mode once the [complete 101 response](../CONFORMANCE.md#opening-a-websocket) is queued. An ineligible request gets 400 and closes. Output overflow discards the batch and closes. |
| `Response::BadRequest` | 400 and close. |
| `Response::Error` or oversized body | 500 and close. |

200 and 404 honor the client's Connection close directive. The server
stops dispatching subsequent requests once the connection enters Closing.

## WebSocket

`WebSocketHandler::on_message` receives `Message::Text(&str)` or
`Message::Binary(&[u8])`. By default the handler receives one callback per complete
message, including messages split over multiple masked frames. The
4,096-byte limit is cumulative. A UTF-8 character may cross both frame
and TCP boundaries.
The runtime answers Ping with Pong, consumes Pong, echoes a peer Close
and handles malformed input before application dispatch. Both `Action::Close`
and `ChunkAction::Close` stop callbacks immediately. The server drains
earlier replies and the Close in order, then waits up to 500 ms for a
peer Close. In-flight data and controls cannot renew the deadline or
generate replies. A Close already in the input batch completes the
exchange without waiting. Peer-initiated Close and protocol errors
finish after the queued output drains. See the [state machine](../CONFORMANCE.md#closing-a-connection).

| Return value | Wire behavior |
| --- | --- |
| `Action::Text(text)` or `Action::Binary(bytes)` | Send one final frame of up to 4,096 payload bytes. |
| `Action::Ignore` | Continue with no reply. |
| `Action::Close(code)` | Send Close, substituting 1011 for an invalid code, and wait for the peer Close or timeout. |
| `Action::Error` or oversized reply | Send Close 1011 and disconnect. |

The default `forward_binary()` is false. Returning true explicitly
bypasses `on_message` for binary messages. A fragmented binary message
of at most 4,096 bytes
is reassembled and sent as one final frame.
The reference `Echo` policy uses this optimization.

## Large messages

Override both methods below in your `WebSocketHandler` implementation.
Import `Chunk` and `ChunkAction` from `wire_server`. The reference
[Echo](src/handlers.rt) uses this policy on all backends.

```rust
fn stream_limit(&self) -> u64 {
    65536
}

fn on_chunk(&mut self, _chunk: Chunk<'_>) -> ChunkAction {
    ChunkAction::Echo
}
```

The server reads the limit when acquiring the assembly. Values up to
4,096 leave the existing cap in place. Larger values set the cumulative
byte limit for a single message, including all continuation frames.
Exceeding it closes with 1009. Messages within 4,096 bytes retain the
ordinary path, including binary forwarding. Larger messages go to
`on_chunk` even with forwarding enabled. They never call `on_message`.

- `chunk.data` is a borrowed `Message` of up to 4,096 bytes. Text ends on
  a UTF-8 scalar boundary. Chunks can span input frames and TCP reads.
- Use `chunk.first` to start a transaction and `chunk.last` to commit it.
  A later protocol error, peer Close or disconnect can interrupt delivery.
  Discard unfinished work when dropping the handler.
- Return `ChunkAction::Ignore` to consume data without replying, or
  `ChunkAction::Echo` to send a fragment of one reply. Switching between
  these actions mid-message closes with 1011. `ChunkAction::Close(code)`
  can end delivery at any point. The default callback closes with 1009.

The [dispatcher](src/lib.rt) advances the input cursor before visiting
a [single-use delivery](../wire-core/src/fragments/streaming/dispatch.rt).
The [checked handoff](src/handoff.rt) passes the original payload and flags
to a single-use handler method. A wait, control frame or decoding error
does not call either data method. A complete streamed message has one
first and one last window. This guarantee assumes the caller carries the
decoder state and resumes at the committed cursor. See the
[proof scope](../CONFORMANCE.md#handler-handoff).

The [test handler](../tests/handlers/src/app.rt) records callback kinds,
flags, lengths and boundary bytes even when the handler returns `Ignore`.
Separate socket tests check callback sequence numbers across blocked writes.

## Backends

`Server::run` uses pure Rattle epoll. To run the same application with
the experimental epoll or io_uring host, use the
[host adapter](../wire-runtime/README.md). The handler API does not
supply TLS or asynchronous handlers. The [tests](../check_handlers.py) cover behavior on real sockets.
The [codec proofs](../CONFORMANCE.md) do not establish handler correctness.
