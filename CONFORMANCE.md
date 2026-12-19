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

| Code | Checked property |
| --- | --- |
| [request_end](wire-core/src/scan.rt) | Finds the first [CRLF CRLF endpoint](wire-core/specs/Lib.antt) within both the input and 8192 bytes. Returns zero exactly when no such endpoint exists. |
| [frame_size](wire-core/src/limits.rt) and [client_end](wire-core/src/framing.rt) | For a given payload size, tag form and available byte count, rejects oversized and nonminimal lengths, returns zero for an incomplete legal frame and returns the exact endpoint when complete. |
| [header](wire-core/src/framing.rt) | On success the opcode is supported, the client mask bit is set, the key is read from the four bytes before the payload, and the encoded length matches the returned range. Payloads are bounded by 4096 bytes, controls by 125. The endpoint fits the input and never exceeds 4104. Unmasked input with a second byte is rejected. |
| [apply and decode_into](wire-core/src/masking.rt) | Each output byte equals the corresponding input byte XOR the key byte at that index modulo four. Covers both the in-place and separate-output implementations, including scalar tails. A destination size mismatch leaves storage unchanged. |
| [write_frame](wire-core/src/framing.rt) | Given the opcode byte and payload, checks size limits, writes the exact unmasked header and payload, preserves the remaining destination suffix and returns the correct length up to 4100 bytes. Rejection and insufficient capacity leave the destination untouched. |

The public codec wrappers, UTF-8 validation, Close codes, HTTP field
semantics, handshake calculation, fast binary header rewrite and handler
dispatch do not have complete functional specifications. The proof for a
successful header bounds what can be returned. Acceptance of every valid
wire representation is a separate question. The native executable has
a Rattle verdict with fallback disabled. Joined C executables have no
end-to-end verdict. See [transport ownership](wire-runtime/README.md).

## Compatibility matrix

| Requirement or profile | Exercised behavior | Evidence |
| --- | --- | --- |
| [HTTP request line and Host](https://www.rfc-editor.org/rfc/rfc9112.html#section-3) | Origin-form GET, query preservation, missing and duplicate Host, split input, persistent requests | [Codecs](tests/codecs/src/main.rt), [socket suite](check.py), [Python HTTP client](check_conformance.py) |
| [Field syntax](https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.2) and [line parsing](https://www.rfc-editor.org/rfc/rfc9112.html#section-5) | Accept token punctuation and horizontal tabs in values. Reject invalid names, whitespace before the colon, folding, embedded controls and mixed CRLF/LF lines | [Socket suite](check.py), [compatibility cases](check_conformance.py) |
| HTTP limits and pipelining | Accept a complete 8192-byte header and preserve the next request. Reject an unfinished header at the cap, Content-Length and Transfer-Encoding | [Compatibility cases](check_conformance.py), [socket suite](check.py) |
| [Opening handshake](https://www.rfc-editor.org/rfc/rfc6455.html#section-4.2) and [version field](https://www.rfc-editor.org/rfc/rfc6455.html#section-11.3.5) | Validate the example accept token, token lists, repeated version and key rejection, upgrade with an immediate frame and handler state retention | [Compatibility cases](check_conformance.py), [handler tests](check_handlers.py) |
| [Frame format](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.2) | Sweep all 256 first bytes with an empty masked frame. Test every incomplete prefix for each supported binary payload length, exact capacity and one byte short | [Compatibility cases](check_conformance.py), [codecs](tests/codecs/src/main.rt) |
| [Masking](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.3) and [examples](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.7) | Masked Hello example, randomized masks, inline and coalesced replies, payload sizes 0 through 4096 | [Compatibility cases](check_conformance.py), [ABI harness](tests/wire_test.c), [host tests](check_ring.py) |
| [Controls](https://www.rfc-editor.org/rfc/rfc6455.html#section-5.5) and [errors](https://www.rfc-editor.org/rfc/rfc6455.html#section-7.4) | Ping and Pong, peer Close, bad UTF-8, invalid Close payloads and codes, 1002/1007/1009/1011 responses | [Socket suite](check.py), [handler tests](check_handlers.py), [Node.js client](tests/interop.mjs) |

Transport splits are supported. WebSocket message fragmentation,
extensions, 64-bit lengths, request bodies, general HTTP methods, TLS
and a full server-initiated Close handshake remain unsupported. The
reference server rejects unsupported WebSocket versions with HTTP 400
without version negotiation. The profile requires UTF-8 headers, a
nonempty Host and CRLF separators. It does not implement full URI or
Host grammar validation.

## Reproduce

Run `./test.sh` with the [Linux toolchain](README.md#tests). It builds the
library, tests the native server and both hosted loops, and runs
[proof mutations](check_proof.py) in isolated copies. Each mutation must
fail its expected proof diagnostic. A compiler failure alone does not pass.

`python3 -B check_conformance.py` runs the compatibility cases against
already-built servers. Python's HTTP client always runs. The independent
WebSocket client runs when Node.js provides a global WebSocket and prints
a skip message otherwise. The portable GitHub Actions job checks transport
and benchmark code. Running the Rattle proofs requires the full toolchain.
