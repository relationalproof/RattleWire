# wire-core

The public Bazel target is `@rattlewire//wire-core:wire_core`. In Rattle,
import `wire_core::{http, websocket, Output}`. Follow the
[standalone example](../examples/embedded/README.md) to set up a consumer.
The library works on caller-owned buffers. It does not open sockets or
choose routes.

## HTTP/1.1

[http.rt](src/http.rt) handles bodyless GET requests with an origin-form
target and a Host header. The target retains its query string.

- `http::parse(input)` returns `Ok(None)` for an incomplete header,
  `Err(())` on rejection and `Ok(Some(request))` for one complete request.
  Keep the entire buffer on an incomplete read. A complete header must
  fit in 8,192 bytes. Content-Length and Transfer-Encoding are rejected.
- Read `request.target`, `request.close` and `request.accept` before
  reusing the input. Advance by `request.consumed`. The suffix can contain
  another request or bytes following an upgrade.
- Use `http::ok(&mut out, body, close)` for a 200 response with computed
  Content-Length, or `http::bad_request(&mut out)` for a 400 response.
  If the application accepts the requested route and `request.accept`
  contains a token, `http::upgrade(&mut out, &token)` writes a 101 reply.
  Only switch to WebSocket after a successful upgrade.

## WebSocket

[websocket.rt](src/websocket.rt) handles final, masked client frames with
at most 4,096 payload bytes. Control frames are limited to 125 bytes.
Fragmented messages and extensions are unsupported.

- `websocket::decode(&mut input)` returns `Ok(None)` without changing
  incomplete input. On `Ok(Some(frame))`, read `frame.opcode` and
  `frame.payload` and advance by `frame.consumed`. Decoding unmasks the
  payload in place. Do not decode the same bytes twice.
- `Err(code)` is terminal. The code can be sent in a Close frame.
  Invalid framing, invalid UTF-8 and oversized messages use 1002, 1007
  and 1009 respectively.
- `websocket::encode(&mut out, opcode, payload)` appends one unmasked
  final server frame. Use `Opcode::Text`, `Binary`, `Ping`, `Pong` or
  `Close`. On `false`, discard the batch. Control-frame policy and
  dispatch belong to the application.
- The optional `forward_binary` path converts a masked binary message
  straight into a server frame. If `reply.inline` is true, send
  `input[4..reply.consumed]` before reusing the input. Otherwise the
  encoded reply is in the output buffer.

## Output ownership

Create a fresh `Output::new(&mut storage)` for each batch. Encoders append
to the same output until the caller finishes the batch. On overflow,
`overflowed()` is true and `length()` is zero. Discard the whole batch,
including any earlier replies. With no overflow, send only the first
`length()` bytes. Preserve unsent bytes until the transport accepts them.

## Verification boundary

[limits.rt](src/limits.rt) has functional contracts for short and extended
frame lengths, rejection rules and the 4,104-byte maximum encoded client
frame. The [mutation test](../check_proof.py) checks that a one-byte
error in the implementation fails the long-frame obligation.

[Direct API tests](../tests/codecs/src/main.rt) and
[exported parser tests](../tests/wire_test.c) cover additional behavior.
The project has no complete HTTP or WebSocket conformance proof.
The joined C host has no end-to-end Rattle verdict.
