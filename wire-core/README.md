# wire-core

The public Bazel target is `@rattlewire//wire-core:wire_core`. In Rattle,
import `wire_core::{http, websocket, Output}`. Follow the
[standalone example](../examples/embedded/README.md) to set up a consumer.
The library works on caller-owned buffers. It does not open sockets or
choose routes.

## HTTP/1.1

The [HTTP parser](src/http/incoming.rt) handles bodyless HTTP/1.1 GET
requests with a Host header. The target must start with `/` and contain
UTF-8 without spaces, control bytes or DEL. Its query string and percent
escapes are preserved. The parser does not validate the full URI grammar.

- `http::parse(input)` returns `Ok(None)` for an incomplete header,
  `Err(())` on rejection and `Ok(Some(request))` for one complete request.
  Keep the entire buffer on an incomplete read. A complete header must
  fit in 8,192 bytes. Content-Length and Transfer-Encoding are rejected.
  Lines must use CRLF. Field names must be HTTP tokens. Duplicate Host,
  Sec-WebSocket-Key and Sec-WebSocket-Version fields are rejected.
- Read `request.target`, `request.close` and `request.accept` before
  reusing the input. Advance by `request.consumed`. The suffix can contain
  another request or bytes following an upgrade.
- Use `http::ok(&mut out, body, close)` for a 200 response with computed
  Content-Length, or `http::bad_request(&mut out)` for a 400 response.
  If the application accepts the requested route and `request.accept`
  contains a token, `http::upgrade(&mut out, &token)` writes a 101 reply.
  It needs 129 free bytes. On overflow the backing bytes stay intact,
  but the entire batch must be discarded. To queue the same reply and
  select the next mode in one call, use `http::switch(&mut out, &token)`.
  It returns `connection::Mode::Open` on success and `Mode::Closing` on
  overflow. Only process frame bytes after a successful upgrade.

## WebSocket

[websocket.rt](src/websocket.rt) handles final, masked client frames with
at most 4,096 payload bytes. Control frames are limited to 125 bytes.
Use the assembly or streaming APIs below for fragmented messages. WebSocket
extensions remain unsupported.

- `websocket::decode(&mut input)` returns `Ok(None)` without changing
  incomplete input. On `Ok(Some(frame))`, read `frame.opcode` and
  `frame.payload` and advance by `frame.consumed`. Decoding unmasks the
  payload in place. Do not decode the same bytes twice.
- `Err(code)` is terminal. The code can be sent in a Close frame.
  Invalid framing, invalid UTF-8 and oversized messages use 1002, 1007
  and 1009 respectively. A header error leaves input intact. If content
  validation fails, the payload may already be unmasked. The header,
  mask and following bytes remain intact in either case.
- `websocket::encode(&mut out, opcode, payload)` appends one unmasked
  final server frame. Use `Opcode::Text`, `Binary`, `Ping`, `Pong` or
  `Close`. On `false`, discard the batch. Control-frame policy and
  dispatch belong to the application.
- The optional `forward_binary` path converts a masked binary message
  straight into a server frame. If `reply.inline` is true, send
  `input[4..reply.consumed]` before reusing the input. Otherwise the
  encoded reply is in the output buffer.

## Fragmented WebSocket messages

Use one [`wire_core::fragments::Assembly`](src/fragments.rt) per in-flight
message. The object owns a 4,096-byte array and never opens a socket.
The high-level server handles these steps automatically.

1. Start with `Assembly::new()` when the first frame byte is 1 (text)
   or 2 (binary). Pass the entire frame including its header to
   `assembly.consume(input)`.
2. Advance by exactly the returned byte count. On `Ok(0)`, retain the
   input and wait for more. If `assembly.in_frame()` is true, the next
   byte belongs to the current payload. Feed it to the same assembly
   without inspecting it as an opcode.
3. Between frames, handle Ping, Pong and Close via `websocket::decode`.
   Handle Ping immediately. Close terminates the message. Pass continuation
   frames to `consume` and reject a new message while assembly is active.
4. After each successful call, `assembly.message()` returns `None` until
   the final continuation completes. Borrow the resulting `(Opcode, &[u8])`
   once, then call `reset()` or drop the object. Reset clears the cursors
   and key. It does not erase the underlying array.
5. A returned error is terminal. Invalid sequencing uses 1002, malformed
   text uses 1007 and cumulative size above 4,096 bytes uses 1009.

## Streaming large messages

Use [`wire_core::fragments::streaming::Stream`](src/fragments/streaming.rt)
instead of `Assembly` when your message limit exceeds 4,096 bytes.
Start it on the first non-final data frame, or retry a standalone text
or binary frame rejected with 1009 by the ordinary decoder. Preserve the
original header for that retry. Follow the same rules for controls and
`in_frame()` as above.

Use the same `u64` limit throughout the message. The server calls
[`stream.dispatch(input, &mut cursor, limit)`](src/fragments/streaming/dispatch.rt)
with the full input and the index of the first unread byte.

- `Ok(Some(event))` advances the cursor. Consume the linear event with
  `event.visit(|window, streamed| ...)`. A streamed window is a chunk.
  A whole message has `streamed == false` and both boundary flags set.
  Reset after visiting the last window.
- `Ok(None)` with an advanced cursor means more data is needed for a
  delivery. Continue at the new cursor, checking for controls between
  frames. If the cursor is unchanged, retain the suffix and wait for input.
- `Err(code)` leaves the cursor unchanged. Stop decoding on that connection.

The lower-level API is `stream.consume(input, limit)`. Advance by exactly
the returned count, retaining incomplete input on zero.
Only check the delivery methods after a **positive** count.
Read each result once. These accessors borrow the current window and do
not dequeue it. A zero count leaves even a previously exposed window
unchanged.

- `message()` returns a complete message up to 4,096 bytes.
- `chunk()` returns a window of a larger message, with its original
  opcode and first and last flags. Call `chunk.echo(&mut output)` once
  per window for a fragmented echo. A false result stops delivery.
- If neither is ready, continue decoding. Reset after a complete message
  or last chunk. Calling `consume` again after completion without a reset
  returns 1002. A protocol error terminates the stream.

Call `stream.is_control(first)` with the next available byte while a
message is active. It recognizes Close, Ping and Pong at frame boundaries.
If payload is still due, every byte belongs to that frame.

A single 4 KiB array holds the pending payload, including any UTF-8
suffix of up to three bytes carried to the next window. The decoder
accepts minimal 16-bit and 64-bit lengths, rejecting the reserved high
bit. See the
[codec tests](../tests/codecs/src/main.rt) for partial headers and masks.

## Closing a WebSocket

Use [`connection::finish(&mut mode, &mut output, payload)`](src/connection.rt)
for a decoded peer Close or a terminal protocol error. It moves Open to
Closing and returns whether a Close was queued.
An invalid code falls back to 1011. A repeated call cannot queue another
Close. Check for output overflow before writing. Use `connection::next`
to prioritize pending output and `connection::written` to advance a write
cursor. Disconnect when Closing has no pending bytes.

For a local request use `connection::initiate(&mut mode, &mut output, code)`.
In AwaitClose, call `connection::receive_close` with a persistent remaining
payload count and a mutable input slice. Start the count at zero or take
it from `stream.remaining_payload()` when closing inside a streamed frame.
Advance by the returned length. If still waiting on a zero count, retain
the suffix. Keep an absolute deadline after the Close drains. The
[server](../wire-server/README.md) uses 500 ms.

## Output ownership

Create a fresh `Output::new(&mut storage)` for each batch. Encoders append
to the same output until the caller finishes the batch. On overflow,
`overflowed()` is true and `length()` is zero. Discard the whole batch,
including any earlier replies. With no overflow, send only the first
`length()` bytes. Preserve unsent bytes until the transport accepts them.

## Verification boundary

The [verification guide](../CONFORMANCE.md) maps the checked contracts
to executable compatibility tests. The [HTTP scanner](src/scan.rt)
checks the first header endpoint. The [request-line parser](src/request.rt)
checks the exact GET syntax, UTF-8 and the original target bytes.
[Field parsing](../CONFORMANCE.md#http-field-parsing) admits exactly the
legal field blocks, establishes singleton uniqueness and relates every
accumulated flag, version and key to the original bytes. The public
[`http::parse`](src/http/incoming.rt) contract characterizes all three
outcomes under the bounded GET grammar. A successful request preserves
the target, close flag and eligibility for a WebSocket upgrade.
[Frame parsing and encoding](src/framing.rt)
and [both masking paths](src/masking.rt) have functional contracts with
[AnTT loop invariants](proofs/Invariants.antt). The public [decoder](src/decoding.rt)
has [exact result conditions](../CONFORMANCE.md#final-websocket-frame-decoding)
for the single-frame API, including the precedence of framing and
content errors. Its decoded payload is independent of any suffix.
The [encoder and forwarding API](src/websocket.rt) check
queued output ownership and cursor changes. [Binary forwarding](src/codec.rt)
checks the actual frame bytes for inline and separate destinations.
The [stream theorem](proofs/Stream.antt) relates the concatenated
deliveries to an independent XOR decoder, including frames split across
reads and interleaved Ping/Pong. The [UTF-8 proof](proofs/Utf8.antt)
shows that a non-final text slice is accepted exactly when some suffix
completes it. Each dispatched text window is independently valid.
See the [caller assumptions](../CONFORMANCE.md#stream-conservation).
The [opening handshake](../CONFORMANCE.md#opening-a-websocket) checks
parsed field decisions, the nonce, challenge and response writer.
Functional correctness of SHA-1 and digest encoding and the joined C
host remain outside these guarantees.
