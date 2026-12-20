# Protocol compatibility and verification

RattleWire implements a bounded subset of HTTP/1.1 and WebSocket version
13. The tables distinguish a property checked over all inputs to a
specific Rattle function from behavior observed in executable tests.
A passing row applies only to the listed behavior.

## Machine-checked contracts

The following production functions use the Rattle dialect and `#[total]`.
Their builds check termination, absence of panics and the stated
postconditions. The [AnTT invariants](wire-core/proofs/Invariants.antt)
and [proof steps](wire-core/proofs/Lib.antt) are part of the build.
For generic code, termination and panic guarantees assume the corresponding
properties of the supplied methods.

| Code | Checked property |
| --- | --- |
| [request_end](wire-core/src/scan.rt) | Finds the first [CRLF CRLF endpoint](wire-core/specs/Lib.antt) within both the input and 8192 bytes. Returns zero exactly when no such endpoint exists. |
| [frame_size](wire-core/src/limits.rt) and [client_end](wire-core/src/framing.rt) | For a given payload size, tag form and available byte count, rejects oversized and nonminimal lengths, returns zero for an incomplete legal frame and returns the exact endpoint when complete. |
| [header](wire-core/src/framing.rt) | On success the opcode is supported, the client mask bit is set, the key is read from the four bytes before the payload, and the encoded length matches the returned range. Payloads are bounded by 4096 bytes, controls by 125. The endpoint fits the input and never exceeds 4104. Unmasked input with a second byte is rejected. |
| [apply and decode_into](wire-core/src/masking.rt) | Each output byte equals the corresponding input byte XOR the key byte at that index modulo four. Covers both the in-place and separate-output implementations, including scalar tails. A destination size mismatch leaves storage unchanged. |
| [write_frame](wire-core/src/framing.rt) | Given the opcode byte and payload, checks size limits, writes the exact unmasked header and payload, preserves the remaining destination suffix and returns the correct length up to 4100 bytes. Rejection and insufficient capacity leave the destination untouched. |
| [decode_payload](wire-core/src/codec.rt) and [decode](wire-core/src/decoding.rt) | Incomplete input leaves storage unchanged. A returned frame has the original opcode, consumes exactly the payload plus 6 or 8 bytes and leaves the unread suffix intact. Each returned payload byte is the original wire byte XOR the corresponding original mask byte. |
| [validate](wire-core/src/decoding.rt) | A decoded text frame is UTF-8. Invalid text fails validation with 1007. A decoded Close is empty or has a [permitted code and UTF-8 reason](wire-core/specs/Lib.antt). |
| [encode](wire-core/src/websocket.rt) | A successful append advances the output cursor by the exact frame length and writes the opcode, canonical length and payload. Earlier replies and trailing storage are preserved. A failed append leaves stored bytes unchanged. |
| [forward](wire-core/src/codec.rt) and [forward_binary](wire-core/src/websocket.rt) | The inner conversion writes a canonical binary header and XOR-decoded payload. Inline output requires an empty queue and consumes the entire input. Batched output preserves input, earlier replies and unused capacity, advancing by the consumed length minus four. Rejection leaves both byte buffers unchanged. |
| [start and piece](wire-core/src/fragments.rt) | Only text and binary may open a fragmented message. Only continuations may extend one. A final continuation ends the sequence. The declared aggregate length cannot exceed 4096. Checks masking, key positions and short or extended length encoding. |
| [rotate, append and Assembly](wire-core/src/fragments.rt) | The rotation follows the number of payload bytes consumed. Appending a chunk XORs each byte with the supplied key and preserves both neighboring ranges. A successful consume preserves the previous prefix and message type, bounds consumption and returns valid UTF-8 on completed text. Reset clears the logical state. |
| [Streaming header](wire-core/src/fragments/streaming.rt) | Bounds the declared total by the configured limit, checks the mask bit and key positions, and relates the 63-bit length to the eight big-endian wire bytes. |
| [Stream consume, fill and chunk](wire-core/src/fragments/streaming.rt) | A zero count preserves state. A positive read accounts for the header, mask phase, payload and unread bytes. A completed stream exposes its final window and rejects another read until reset. |
| [Chunk echo](wire-core/src/fragments/streaming.rt) | Success writes the exact opcode, FIN bit, canonical length and payload, retaining earlier output and unused storage. Failure leaves the stored bytes unchanged. |
| [Handler handoff](wire-server/src/handoff.rt) | Covers bounded frame dispatch and active assemblies. A data delivery selects the whole-message method, chunk method or opted-in binary forwarding. Checks payload, flags, cursor position and the chosen method's result. |
| [Stream dispatch](wire-core/src/fragments/streaming/dispatch.rt) | Success bounds the cursor. Waiting preserves decoder state and produces no delivery. A delivery implies positive progress and carries the ready chunk or completed whole message. Errors preserve the cursor. |
| [Batch handling](wire-core/src/batch.rt) | Early flush requires a proper input prefix, an open batch and more than 12,032 queued bytes. Native compaction retains the exact unread suffix and its length. |

## HTTP request parsing

The public [`http::parse`](wire-core/src/http/incoming.rt) runs in the
checked Rattle dialect. Its contract starts at the caller's byte slice.

- `Ok(None)` occurs exactly when fewer than 8,192 bytes are available
  and no CRLF CRLF has arrived. A buffer with no terminator in the first
  8,192 bytes is rejected once it reaches that size.
- On `Ok(Some(req))`, `req.consumed` is the first complete header endpoint
  within the limit. The target, close flag and eligibility for upgrade are
  specified using just that prefix. A pipelined request or first frame
  falls outside the prefix.
- The [request-line functions](wire-core/src/request.rt) recognize the
  exact bytes `GET `, a UTF-8 target starting with `/`, then ` HTTP/1.1`
  and CRLF. The target excludes bytes through space and DEL. It preserves
  the query and percent escapes verbatim. The split also checks UTF-8 in
  the field block and returns the exact remainder after the first LF,
  excluding the final empty line.

The [byte-level specification](wire-core/specs/Lib.antt) gives necessary
and sufficient conditions for each public result. A terminator counts
only if its last byte is within the 8,192-byte limit.

| Result | Exact condition |
| --- | --- |
| `Ok(None)` | No terminator yet and fewer than 8,192 bytes available. Even a malformed prefix waits until the header ends or the budget runs out. |
| `Ok(Some(req))` | The first terminator ends a `ValidHeader`. This requires the GET line above, a UTF-8 field block satisfying `Clean`, a nonempty Host and a canonical key whenever the request is an upgrade candidate. |
| `Err(())` | The first header fails `ValidHeader`, or at least 8,192 bytes are available without a terminator in budget. A later valid request cannot rescue a malformed first header. |

A `Candidate` has the WebSocket Upgrade token, the Connection upgrade token
and version 13, with no Connection close token. A missing or invalid key
rejects a candidate. An ordinary GET can omit the key or carry a value
that would fail nonce validation. The singleton rules apply in both cases.
These guarantees cover RattleWire's bodyless GET grammar. Routing, full
URI and Host syntax, other methods and request bodies are outside it.

The [public codec tests](tests/codecs/src/main.rt) substitute all 256
byte values at each of 17 positions in a request line. They also retry
every prefix of a Unicode request and parse the following request from
the same buffer. [Handler tests](check_handlers.py) distinguish unknown
routes from malformed requests at the header size limit.

To compare two builds of the native reference server, run the
[differential test](check_http_diff.py) with their executable paths.

```sh
python3 -B check_http_diff.py build/before/ws_echo bazel-bin/ws_echo --seed 9112 --cases 5000
```

It changes request lines, shuffles and duplicates fields, and edits
individual bytes before appending CRLF CRLF. Each input uses a fresh
connection. The first replies from `bec356d` and `b98258a` matched byte
for byte across 412 health responses, 632 upgrades and 3,956 rejections.
This checks compatibility with the previous build. Both builds could
still share a bug.

## HTTP field parsing

The [field parser](wire-core/src/fields.rt) works on the bytes between
the request line and the empty line, including each field's CRLF.

| Function | Checked property |
| --- | --- |
| `line_end` and `parse` | The search returns the first LF from a line boundary. A successful block ends at a line boundary. Every line in it satisfies the [field grammar](wire-core/specs/Lib.antt) and excludes Content-Length and Transfer-Encoding. |
| `colon`, `valid` and `split` | Split succeeds exactly for a nonempty HTTP token, a colon, a permitted value and the final CR. The first colon separates the name from the value. Further colons are data. The parser rejects DEL and all bytes below 32 except HTAB. The returned slices preserve the name and trim only leading and trailing SP or HTAB from the value. |
| `identify` | Classifies Host, Upgrade, Connection, Sec-WebSocket-Version and Sec-WebSocket-Key under ASCII case folding. Rejects either body framing field regardless of case. Other names are ignored. |
| `boundary`, `matches_part` and `has_token` | A match exists exactly when a complete comma-delimited member equals the target after trimming and ASCII case folding. A substring or a match crossing a comma cannot qualify. |
| `Headers::record` and `push` | Each insertion rejects an empty Host or duplicate singleton. Failure leaves the prior state unchanged. Upgrade, Connection upgrade and Connection close flags accumulate across lines. Each stored key and version survives later successful insertions. |

The [`Clean` predicate](wire-core/specs/Lib.antt) quantifies over every
line start in the block. Each must have a terminating LF, a valid field
ending in CR and no forbidden framing field. Host must be nonempty
after trimming. Host, Sec-WebSocket-Version and Sec-WebSocket-Key each
require the absence of that name in the preceding bytes. A failed line
therefore cannot disappear from a successful parse. Conversely, a
clean block supplies the next LF and an admissible field at every step,
so parsing it cannot fail.

The [`singleton_positions` theorem](wire-core/proofs/Lib.antt) proves
that any two matches for the same singleton in a clean block have the
same starting byte offset. This excludes duplicates even when their
values agree. Repeated Connection and Upgrade fields are allowed.

The [`Summary` specification](wire-core/specs/Lib.antt) describes the
final state of every successfully parsed block. Each query asks whether
a matching field exists in the original bytes. It does not run a second
copy of the parser's state machine.

| State | Equivalent observation in the field block |
| --- | --- |
| Host present | A Host with a nonempty trimmed value exists. |
| Version present and version supported | A version field exists, and the supported bit separately records whether a version value is exactly `13`. |
| Key equals a given byte sequence | A key field has exactly that trimmed value. |
| Upgrade, Connection upgrade and Connection close | The corresponding field contains the full token `websocket`, `upgrade` or `close`, respectively. |

The [loop invariant](wire-core/proofs/Invariants.antt) relates the
accumulator to all lines before the cursor. The [`advance` proof](wire-core/proofs/Lib.antt)
shows that each match after one insertion is either an earlier match
or a match on the current line. It also proves the converse. The
public result uses those observations to prove that a successful GET
has a nonempty Host, that `req.close` reflects the close token and that
`req.accept` is present exactly when the raw block meets the
[opening handshake](#opening-a-websocket) conditions.

The [codec tests](tests/codecs/src/main.rt) check all 1,024 subsets of
ten field lines in ten cyclic orders, including conflicting singletons,
an invalid key and repeated lists. They also exercise all 256 byte values
in a name and in a value. Another 36 pairs vary singleton names, spacing
and location, up to the header limit. Changing one byte of the second
name to make it unrelated restores acceptance in every case. The [socket tests](check_conformance.py) compare
400 combinations of comma lists and repeated fields per backend. They
also inject ten invalid or forbidden lines at six positions and check
that a following pipelined request receives no response.

## Opening a WebSocket

The following checks use the values and flags from the field parser.

| Function | Checked property |
| --- | --- |
| [unique and version13](wire-core/src/handshake.rt) | The first Host, version or key insertion stores the value. A repeated insertion fails without overwriting it. The trimmed version matches exactly the two ASCII bytes for `13`. |
| [valid_key](wire-core/src/handshake.rt) | Accepts exactly the [canonical Base64 form](wire-core/specs/Lib.antt) of a 16-byte nonce. There are 21 alphabet bytes, one of `AQgw` and two `=` bytes. |
| [select](wire-core/src/handshake.rt) | Returns a token exactly when Host, WebSocket Upgrade, Connection Upgrade, version 13 and a canonical key are present and Connection close is absent. Missing Host always fails. An otherwise eligible handshake with a missing or invalid key fails. Other bodyless GETs reach the handler without an upgrade token. |
| [challenge, compress and token](wire-core/src/accept.rt) | The challenge contains the original key text, GUID, padding and 480-bit length. Compression takes 64-byte blocks. Token generation requires a canonical key, terminates without panic and returns 28 bytes ending in `=`. |
| [upgrade and switch](wire-core/src/http/response.rt) | Given a token and 129 free bytes in a healthy queue, append the exact 101 status, headers, token and final CRLF pair. Earlier replies and unused capacity are unchanged. Only success returns Open. Insufficient space or prior overflow preserves the cursor and bytes, flags overflow and returns Closing. |

The [dispatcher](wire-server/src/lib.rt) calls `switch` on an application's
upgrade request with a token. The reference route returns 400 when the
token is absent. A custom application may still serve ordinary HTTP.

The [socket suite](check_conformance.py) sends 128 combinations of
Upgrade, Connection upgrade, Connection close, version and key to
`/health` on each backend. This route serves ordinary GETs even when
the parser supplies an upgrade token. Only the three candidates with
a missing, empty or malformed key receive 400. The other 125 receive
200 and either close or accept the next GET as requested.

The digest and Base64 output are checked against Python's `hashlib` and
`base64`. Their functional equivalence remains unproved. The
[socket cases](check_conformance.py) rotate the entire alphabet through
every full sextet position, exercise all four final digits and compare
the complete response between a pipelined GET and a Ping. The
[codec checks](tests/codecs/src/main.rt) substitute every byte at each
of 24 key positions and sweep 0–130 free bytes with and without a
previously queued reply. They also exercise a previously failed queue.

## Final WebSocket frame decoding

The public [`websocket::decode`](wire-core/src/decoding.rt) contract
classifies one masked, final client frame with a payload of at most
4,096 bytes. Its [specification](wire-core/specs/Lib.antt) uses the
original wire bytes. Each result holds if and only if the corresponding
predicate holds. The streaming and fragmented-message APIs have separate
contracts and limits.

| Result | Condition |
| --- | --- |
| `Ok(None)` | `Waiting` covers fewer than two bytes, a valid 126 tag awaiting the rest of its length, or a valid size with an incomplete mask or payload. |
| `Ok(Some(frame))` | `ValidFrame` requires a complete, minimally encoded frame and valid decoded content. Text must be UTF-8. Close must be empty or carry a permitted status and UTF-8 reason. Binary, Ping and Pong allow arbitrary bytes. |
| `Err(1002)` | A missing mask bit, unsupported first byte, extended control length, one-byte Close, nonminimal 16-bit length or invalid Close status. |
| `Err(1009)` | A valid data prefix carries tag 127 or a 16-bit length above 4,096. |
| `Err(1007)` | A complete text payload is invalid UTF-8, or the reason after a valid Close status is invalid UTF-8. |

The [header parser](wire-core/src/framing.rt) waits for two bytes even
if the first byte alone would be invalid. It checks the prefix before
the size limit. For example, a masked Ping with tag 127 gets 1002 and
a masked binary frame with the same tag gets 1009. Both decisions are
immediate at two bytes. The bounded API rejects the 64-bit length form
without reading its length. Within Close content, an invalid status
takes precedence over an invalid reason.

The [unmasking step](wire-core/src/codec.rt) relates each payload byte
to its original byte XOR the matching key byte modulo four. The
[`body_unique` and `replace_suffix` proofs](wire-core/proofs/Lib.antt)
show that a complete frame fixes its endpoint and payload, and that
replacing everything after that endpoint preserves those bytes and the
opcode. The public decoder leaves all input unchanged on a header error
or incomplete input. On success or a content error it preserves the
header, mask and entire unread suffix. A content error can leave the
payload unmasked. Treat the error as terminal.

The [public API tests](tests/codecs/src/main.rt) enumerate all 65,536
two-byte prefixes, all 65,536 extended 16-bit lengths for binary frames
and every Close status paired with a valid and an invalid reason byte.
Each Close is followed by an untouched masked Ping. Another 25 cases
decode two consecutive frames with different keys, crossing lengths
0, 1, 125, 126 and 4,096 in both positions.

## Closing a connection

The [connection module](wire-core/src/connection.rt) checks the
functions used by the [dispatcher](wire-server/src/lib.rt) and
[native loop](wire-runtime/src/lib.rt).

| Function | Contract |
| --- | --- |
| `finish` | Only Open can start a WebSocket Close. The mode becomes Closing even on failure. Further calls leave the queue and mode unchanged. For a healthy queue with enough room, a valid payload of up to 125 bytes is echoed exactly. An invalid handler code yields 1011. Earlier replies stay in order. A failed append preserves bytes and length, and overflow suppresses the batch. |
| `next` | Pending bytes require Write. With zero pending bytes, Closing requires Disconnect even if the caller requests another dispatch. Only Http can select Request and only Open can select Frame. Both require zero pending bytes and a request to resume. |
| `initiate` | With four bytes of free space in a healthy queue, a handler Close enters AwaitClose. Repeating the call cannot queue a second Close. |
| `receive_close` | Waiting can only continue or enter Closing. A positive read at a Close boundary consumes 6–131 bytes with a valid decoded Close payload. Bytes remaining inside a data frame reduce the unread count without triggering a Close. |
| [`discard`](wire-core/src/fragments/streaming.rt) | A positive data header skip matches the encoded length. A payload skip consumes the smaller of the offered and remaining lengths, without crossing a frame boundary. |
| `written` | Accept a positive count within the remaining buffer. The extended sent prefix is the old prefix followed by exactly the accepted bytes. The new suffix is the old suffix with those bytes removed. A zero or excessive count leaves the cursor unchanged. |

The [core tests](tests/codecs/src/main.rt) exercise all 65,536 handler
codes, every permitted payload length, exact and undersized output and
every split of the Pong plus Close fixture. The [socket tests](check_handlers.py)
delay reads of 8 MiB of replies before a peer Close, application Close,
invalid handler code, invalid RSV bit or invalid UTF-8 reason. Each case
requires all earlier replies, one Close and EOF. A trailing message would
panic if the server called its handler.

These contracts govern the decision and the supplied buffers. Delivery
to a remote application, scheduling, actual syscall results and the
[C host](wire-runtime/c/stream.c) remain outside the proof. A fatal
write error can interrupt delivery. The [transport](wire-runtime/README.md#transport-contract)
starts a fixed 500 ms wait once a handler Close has drained. A coalesced
peer Close can complete the exchange before the timer is armed.
The socket tests cover split acknowledgements, malformed replies, silent
and busy peers, cancellation, descriptor reuse and 128 simultaneous
closes. Clock behavior and deadline enforcement are tested empirically.

The separate post-FIN TCP drain bypasses the parser. Tests check release
after 8,192 bytes or the deadline. See the [case 3.4 observations](AUTOBAHN.md#case-34-during-dispatcher-testing).

## Stream conservation

For a fresh decoder, the [AnTT proof](wire-core/proofs/Stream.antt)
establishes the following list equality after any finite chain of
successful data reads.

```text
decoded payload = delivered bytes ++ pending suffix
```

This is byte equality in order, including duplicates in the original
message. The suffix is empty at completion. For example, a window ending
in the first byte of a four-byte UTF-8 scalar releases its checked
prefix and retains the incomplete scalar for the next read.

1. [Assembly](wire-core/src/fragments.rt) and [Stream](wire-core/src/fragments/streaming.rt)
   share the [Read contract](wire-core/specs/Lib.antt). A positive call
   starting at a frame boundary consumes a header of 6, 8 or 14 bytes.
   The encoded length equals this call's payload count plus the frame
   remainder. A resumed call consumes only payload, using the previous
   mask phase. Promotion preserves the existing bytes.
2. `recover` compares the resulting window to an independent recursive
   decoder byte by byte. `split` proves that decoding two adjacent parts
   with the rotated key agrees with decoding their concatenation.
3. `conserve` inducts over a list of positive reads. Each step has a
   `Read` witness and passes its unexposed suffix, rotated key and unread
   count to the next step. The theorem allows any split of the window.
   The codec releases zero bytes while waiting, the checked prefix for
   a ready chunk, or the entire window for a complete message.
   `complete` specializes the equality to empty initial and final buffers.
4. `wire` concatenates only the consumed input prefixes. For one frame,
   `resume` proves that the subsequent reads consume exactly the unread
   byte count. `frame` then shows that decoding the reconstructed payload
   in one pass with its header mask gives the same bytes as streaming,
   accounting for the incoming and outgoing pending suffixes.
5. `reassemble` groups reads by frame. Each frame starts with a fresh
   mask and passes its pending suffix to the next frame. Ping and Pong
   between frames preserve this suffix. For a completed `Flow`, the
   concatenation of delivered bytes is exactly the concatenation of
   independently unmasked frames. Its length equals the sum of declared
   payload lengths, including for a total of 65,536 bytes.
6. For consecutive data reads in one input batch, `partition` proves
   that the consumed wire prefix followed by the retained suffix equals
   the original batch. `progress` bounds the number of positive reads by
   the length of the consumed prefix.

**Progress.** `Stream::new` and `reset` establish `Live`. Successful
`consume` calls preserve it. At a frame boundary before FIN, `accepts`
covers a complete masked data header with a legal opcode, canonical
length and aggregate within the limit. Small standalone frames go
through the ordinary decoder. With payload outstanding, `advances`
requires nonempty input and a limit covering the current total. Both
contracts give a positive read or a text error. A resumed read reduces
the outstanding length by exactly the number of bytes consumed.
The corresponding `dispatch` contracts show strict cursor advancement
on success under the same input and state conditions.

**Text boundaries.** The [UTF-8 lemmas](wire-core/proofs/Utf8.antt)
show that non-final validation succeeds exactly when some suffix can
complete the bytes. The suffix can be empty. A successful check leaves
at most three unchecked bytes. The `StreamWindow` invariant tracks the
valid prefix through append, promotion and compaction. Starting at
`new` or `reset`, every text delivery from `dispatch` is valid UTF-8,
including when a scalar spans both a continuation and a window boundary.

**Text errors.** From a state satisfying `StreamWindow`, a 1007 result
requires a text message. Before its final byte, no suffix can turn the
retained window into UTF-8. At the end, the window itself is invalid.
With the cursor and progress invariants, `consume` also supplies a
`failed_read` witness relating this window to a positive prefix of the
masked input. The error is terminal. `dispatch` leaves the caller's
cursor unchanged on error.

The socket suite exercises every internal split of two-, three- and
four-byte scalars at promotion, interspersing Ping, Pong and empty
continuations in 65,536-byte messages.

**Delivery boundary.** The [server](wire-server/src/lib.rt) uses
`Stream::dispatch` for fragmented and oversized messages. Its `Read`
witness uses the suffix at the old cursor and the difference between
the new and old cursors. A wait cannot replay an earlier chunk. A
positive step cannot skip a ready window. The resulting `Delivery` has
private fields and implements neither `Drop` nor `Copy`. A visitor consumes
it. The type checker rejects discarding it or visiting it twice.

## Handler handoff

The [server](wire-server/src/lib.rt) supplies the handler methods directly
to two [checked functions](wire-server/src/handoff.rt). Each callback
parameter is `FnOnce`. The contracts require the selected method's
postcondition for the actual handler state, argument and returned action.
They also account for dropping unused method values. The code that
applies a returned action holds neither the handler nor the input cursor.

| Input at this step | Data method |
| --- | --- |
| Waiting, a protocol error, Ping, Pong or Close | Neither |
| Complete text or non-forwarded binary message | One `on_message` |
| Whole binary message with forwarding enabled | Neither, the server echoes directly |
| A ready streaming window, even with forwarding enabled | One `on_chunk` with the original first and last flags |

`ordinary` handles the bounded final frame path after the fast forwarding
decision. A successful decode advances the cursor by exactly the frame
length. The [suffix lemma](wire-server/proofs/Lib.antt) preserves the
following bytes. Waiting and a size rejection leave the entire input
intact, so promotion can read the original mask and payload.

For an active assembly, `dispatch` issues a window exactly when it made
progress and the message or streaming window is ready. A second read
after the terminal window fails until reset. The `flags` contract tracks
whether the first and last markers are still due. A wait leaves both
counts unchanged. A non-final delivery consumes the first marker if it
was due. The [`once` theorem](wire-core/proofs/Stream.antt) sums those
transitions over any completed schedule, from one of each marker due to
zero of each. This counts windows. A large message can produce many
callbacks, and a directly forwarded message produces none.

**Caller obligations.** Pass the same batch and advanced cursor to the
next step, stop on Close or error, and reset after the final delivery.
The server calls `Stream::is_control` on active streams. This read-only
predicate recognizes exactly Close, Ping and Pong at a frame boundary.
It is false for every byte while payload remains. The native buffer
proof below covers the bytes carried into the next batch. The C host
uses its own tested compaction path. The proofs leave open the choice of
method values at the call site, behavior inside a handler and composition
of these steps across the whole loop.
An interrupted message may already have delivered a prefix.

[Codec tests](tests/codecs/src/main.rt) sweep all 8,210 positions for
splitting a two-frame, 8,193-byte text message into two reads. Two
four-byte scalars cross output boundaries. [Socket tests](check_conformance.py)
withhold reads during an 8 MiB transfer, check another peer's progress,
then compare all 2,048 response frames on each backend. A separate
[handler test](check_handlers.py) interleaves 2,048 ordinary and
reassembled replies with 16 streamed messages. It checks the byte count
and cumulative callback serial after each three-window message.

The HTTP acceptance proof covers the bounded GET grammar above.
The final-frame decoder has the exact result contract above.
The per-call contracts and conservation theorems do not yet establish
that the outer server loop delivers every legal fragmented message.
Digest equivalence and composition across a complete connection remain open.
The native executable has a Rattle verdict with fallback disabled.
Joined C executables have no end-to-end verdict. See
[transport ownership](wire-runtime/README.md).

## Native backpressure

The native [epoll loop](wire-runtime/src/lib.rt) drives the checked
[buffer transitions](wire-runtime/src/transfer.rt). The input to
`queued` is the buffer **after** protocol dispatch, including any
in-place decoding or inline encoding.

| Transition | Checked result |
| --- | --- |
| Readiness and receive | Outstanding output takes priority over reads and TCP drain. A valid read advances the visible length by the reported count and selects HTTP, WebSocket or peer Close processing according to the mode. |
| Queue and compact | The visible input becomes exactly the suffix after `used`. An inline reply owns the tail of a fully consumed read. A continuation requires a nonempty proper prefix, pending output and a live mode. |
| Write | The callback receives the exact nonempty unsent slice. A positive bounded count drops just that prefix. An interrupted or failed attempt keeps the state unchanged. Zero and excessive counts are rejected. |
| Block | Inline output stays in the input array. A scratch reply moves its unsent suffix into peer storage on the first block. Replacing the worker scratch then leaves the logical reply unchanged. |
| Resume and reset | A pending write preserves the resume flag. Once drained, the next decision consumes it and clears the queue. A closing peer disconnects. Pool reset restores HTTP mode, zero visible input, empty output and no TCP drain. |

The [conservation proof](wire-runtime/proofs/Drain.antt) applies the
same prefix relation to two separate sequences. One follows the bytes
accepted from a queued reply. The other follows bytes consumed from a
batch across compactions. Each next step must start with the previous
suffix. For any finite chain, concatenating the accepted prefixes and
the final suffix gives the initial bytes exactly. Pauses accept zero
bytes. An empty suffix therefore implies complete, ordered consumption.

This theorem assumes a linked chain. It does not show that every socket
event produces such a chain, that a peer eventually reads, or that the
kernel delivers acknowledged bytes to the application. An input rewrite
between dispatches needs its own justification. The C host, syscall
results and actual poll registration remain outside the proof. The native
slot and session guarantees below apply at the boundaries of those operations. The [native transfer test](tests/transfer/src/main.rt)
exercises every split of a full 16 KiB scratch reply. The
[host test](tests/stream_test.c) injects consecutive continuations,
partial writes and invalid replies.

## Native connection lifetime

A numeric descriptor can name a different client after a close. The
[native loop](wire-runtime/src/lib.rt) assigns a fresh registration key
on accept. A delayed readiness event, worker handoff or timer has to
match that key before it can borrow or remove a client. The same key
survives switches between read and write interest.

The [checked implementation](wire-runtime/src/lifecycle.rt) covers five
parts of the lifecycle.

| Operation | Guarantee |
| --- | --- |
| Issue and encode | The key increases with each successful issue by one acceptor. Its low twelve bits recover the slot index. The eight data bytes preserve the key and the mask selects read or write. Decoding reads only the selected event in the 64-entry array. |
| Grow the slot table | For a valid descriptor the new length is the larger of the old length and the descriptor plus one. The entire old prefix is unchanged. Every appended slot is vacant with key zero. An out-of-range descriptor leaves the table unchanged. |
| Claim and retire | Insert requires an empty slot and a strictly newer key. A mismatch leaves the slot unchanged. A matching removal returns its previous contents and leaves the key recorded in an empty slot. |
| Acquire and recycle | Detach returns the previous peer and leaves no handler in the session. Fresh allocation and reattachment both install the supplied handler with no assembly, zero discard count, HTTP mode, no visible input, no pending write or resume and no TCP drain. |
| Wait and expire | A peer Close wait or TCP drain requires drained output. Continued waiting keeps the original deadline. An early timeout check returns exactly the remaining milliseconds without modifying the slot. At 500 ms or later only a matching key can claim a client for shutdown. |

The [lifetime theorem](wire-runtime/proofs/Lifetime.antt) links the four
slot methods through the smallest key still eligible to access that
slot. For an occupied slot this is the current key. For an empty one
it is the last key plus one. Each call preserves or raises this bound.
Removal of a present value raises it strictly past the retired key.
Induction rules out a later grant to that key across any finite chain
of operations on the same slot. A handoff retires the inbox entry and
installs the same key in a **different** worker slot.

This proof assumes linked calls on one slot. It leaves the association
between slots, Linux event delivery, locking, timer queue ordering,
elapsed time, application constructors and destructor behavior to the
caller. It does not prove exactly-once delivery across the whole server.
The C host has its own completion and descriptor lifetime rules.

The [slot tests](tests/transfer/src/lifecycle.rt) cover all 4,096 indices,
all 64 event positions, key exhaustion, 1,024 reuses of one descriptor
and the expiry boundary. The growth test jumps from eight slots to
4,096 with both live and retired keys and then checks every appended slot. The [native socket test](check_handlers.py)
observes the registration data in Linux fdinfo. It checks a cancelled
Close wait, a new client surviving the old deadline, an actual timeout
and a disconnect during assembly on the same numeric descriptor.

## Completion progress

The experimental [window contract](wire-runtime/src/window.rt) covers a
single offered interval within a 16 KiB staging buffer. A retry is legal
only with zero bytes on a valid interval. Positive progress consumes
exactly the reported byte count, never passes the end and preserves the
sum of consumed and remaining bytes. Invalid intervals, oversized results
and zero-byte terminal outcomes stop the operation.

The [boundary sweep](tests/transfer/src/window.rt) checks 432 combinations.
Run `python3 -B check_proof.py --modules window` for the two negative
checks. Kernel ownership and C calls remain outside this proof. See
the [driver tests and limitations](experimental/completion/README.md).

## Compatibility matrix

| Requirement or profile | Exercised behavior | Evidence |
| --- | --- | --- |
| [HTTP request line and Host](https://www.rfc-editor.org/rfc/rfc9112.html#section-3) | Origin-form GET, query preservation, missing and duplicate Host, split input, persistent requests | [Codecs](tests/codecs/src/main.rt), [socket suite](check.py), [Python HTTP client](check_conformance.py) |
| [Field syntax](https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.2) and [line parsing](https://www.rfc-editor.org/rfc/rfc9112.html#section-5) | Accept token punctuation and horizontal tabs in values. Reject invalid names, whitespace before the colon, folding, embedded controls and mixed CRLF/LF lines | [Socket suite](check.py), [compatibility cases](check_conformance.py) |
| HTTP limits and pipelining | Accept a complete 8192-byte header and preserve the next request. Reject an unfinished header at the cap, Content-Length and Transfer-Encoding | [Compatibility cases](check_conformance.py), [socket suite](check.py) |
| [Opening handshake](https://www.rfc-editor.org/rfc/rfc6455.html#section-4.2) and [version field](https://www.rfc-editor.org/rfc/rfc6455.html#section-11.3.5) | Check 64 field combinations, repeated fields, token lists, the example and 64 generated accept replies, immediate frames and handler state retention | [Compatibility cases](check_conformance.py), [handler tests](check_handlers.py) |
| [Frame format](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.2) | Sweep all 256 first bytes with an empty masked frame. Test every incomplete prefix for each supported binary payload length, exact capacity and one byte short | [Compatibility cases](check_conformance.py), [codecs](tests/codecs/src/main.rt) |
| [Masking](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.3) and [examples](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.7) | Masked Hello example, randomized masks, inline and coalesced replies, payload sizes 0 through 4096 | [Compatibility cases](check_conformance.py), [ABI harness](tests/wire_test.c), [host tests](check_ring.py) |
| [Fragmentation](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.4) | Per-frame masks, interleaved controls, UTF-8 across continuations, empty fragments, 4,096 one-byte continuations, cumulative overflow, nested messages, incomplete input and descriptor reuse | [Codecs](tests/codecs/src/main.rt), [compatibility cases](check_conformance.py), [application handlers](check_handlers.py), [Autobahn](AUTOBAHN.md) |
| [Controls](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.5) and [errors](https://www.rfc-editor.org/rfc/rfc6455.html#section-7.4) | Ping and Pong, peer Close, bad UTF-8, invalid Close payloads and codes, 1002/1007/1009/1011 responses | [Socket suite](check.py), [handler tests](check_handlers.py), [Node.js client](tests/interop.mjs) |

The [Autobahn report](AUTOBAHN.md) records both message and Close
verdicts for 246 cases on each of three backends. The external check
is optional and requires Docker.

The server supports TCP splits and fragmented WebSocket messages.
Handlers default to a 4,096-byte message limit. The reference server
uses [chunk delivery](wire-server/README.md#large-messages) up to 65,536
bytes. Socket tests cover both extended length forms, high-bit rejection,
an early echo before the last input byte and errors after a partial echo.
WebSocket extensions, request bodies, general HTTP methods and TLS
remain unsupported. The
reference server rejects unsupported WebSocket versions with HTTP 400
without version negotiation. The profile requires UTF-8 headers, a
nonempty Host and CRLF separators. It does not implement full URI or
Host grammar validation.

## Reproduce

Run `./test.sh` with the [Linux toolchain](README.md#tests). It builds the
library, tests the native server and both hosted loops, and runs
[proof mutations](check_proof.py) in isolated copies. Each mutation must
trigger its expected proof or type diagnostic. A compiler failure alone does not pass.
The default is one mutation per build. With `python3 -B check_proof.py --jobs 4`,
each Bazel invocation checks up to four isolated targets. A diagnostic
must belong to the failing target. Missing or ambiguous results are
rechecked in a separate build. Increase concurrency only if memory allows.

For a focused run, select modules by their names in the mutation list.
For example, the following command runs 33 boundary, masking and codec
checks. Omitting `--modules` runs all 205 cases.

```sh
python3 -B check_proof.py --jobs 4 --modules limits scan framing codec decoding websocket masking
```

The fragmentation and streaming group covers 37 implementation and
proof changes, including premature rejection of partial text and treating
a payload byte as a control opcode.

```sh
python3 -B check_proof.py --jobs 4 --modules fragments fragments/streaming fragments/streaming/dispatch proofs/Stream.antt
```

The following 23 checks cover the linear visitor, handler handoff and peer initialization.
Each isolated copy targets the corresponding core or server library.

```sh
python3 -B check_proof.py --jobs 4 --modules fragments/streaming/dispatch handoff
```

These 20 changes target native buffer transitions and the finite-chain proof.

```sh
python3 -B check_proof.py --jobs 4 --modules transfer proofs/Drain.antt
```

The lifecycle group has 22 changes, including a stale grant in the
inductive proof. Peer initialization is checked by the handoff group.

```sh
python3 -B check_proof.py --jobs 4 --modules lifecycle proofs/Lifetime.antt
```

`python3 -B check_conformance.py` runs the compatibility cases against
already-built servers. Python's HTTP client always runs. The independent
WebSocket client runs when Node.js provides a global WebSocket and prints
a skip message otherwise. The portable GitHub Actions job checks transport,
benchmark code and the source changes for all mutation fixtures. It
checks that each edit applies once and produces a distinct source. Running the Rattle proofs requires the full toolchain.
