# Autobahn interoperability

[Autobahn Testsuite](https://github.com/crossbario/autobahn-testsuite)
25.10.1 ran as a WebSocket client against the RattleWire echo server on
native epoll, hosted epoll and hosted io_uring (limit 64). All three
returned the same two verdicts for every selected case. The
[archived matrix](results/autobahn.json) stores each pair once, in the
order `behavior`, `behaviorClose`.

We selected groups 1 through 7 without exclusions. The 246 cases per
backend cover framing, controls, reserved bits and opcodes, fragmentation,
UTF-8 and closure. The run excludes larger performance and compression
groups. These results describe this selection, not full RFC conformance.

| Message | Close | Cases per backend | Interpretation |
| --- | --- | ---: | --- |
| OK | OK | 243 | Strict passes |
| FAILED | FAILED | 0 | No failing verdicts |
| INFORMATIONAL | INFORMATIONAL | 3 | Cases 7.1.6, 7.13.1 and 7.13.2 |

All 237 strict passes in the [previous matrix](https://github.com/relationalproof/RattleWire/blob/71c64fa/results/autobahn.json)
remain strict passes. Cases 1.1.6–1.1.8 and 1.2.6–1.2.8 now pass
on each backend. They send 65,535 or 65,536 bytes of text or binary
data. The reference server returns one logical message in multiple
frames using the [streaming API](wire-server/README.md#large-messages).

The three informational cases stay outside the pass count. Case 7.1.6
sends a 256 KiB message followed by Close and Ping, beyond the echo
server's 64 KiB limit. Cases 7.13.1 and 7.13.2 send Close codes 5000 and
65535. The suite leaves their outcome unspecified.

## Case 3.4 during dispatcher testing

Case 3.4 sends a valid text message, an invalid RSV1 frame and a Ping
one byte at a time. The strict result requires the initial echo. In a
[100-repeat run per backend](results/autobahn-3-4.json), native epoll
had 99 strict passes and one `NON-STRICT` message verdict with an `OK`
close verdict. Both hosted loops passed all 100 repetitions. A separate
20-run experiment with fresh server processes also saw one non-strict
io_uring result. In both non-strict reports the client recorded no
WebSocket frames before disconnect. The cause remains open. The runner
still fails on any non-strict result.

The [socket regression](check_conformance.py) isolates a different
failure. It queues the valid echo and invalid frame in one write, with
a 16,000-byte trailer that exceeds the receive buffer. Before the
[write shutdown change](https://github.com/relationalproof/RattleWire/commit/414d797),
the client observed echo and Close 1002 followed by a TCP reset in 50
of 50 attempts on each backend. With `shutdown(SHUT_WR)` after the last
write, all 150 attempts ended with EOF. This test checks the end of the
reply stream. It does not establish why the one-byte test can miss the
echo entirely.

### Bounded TCP drain

A handler-initiated Close now waits for the peer. Case 3.4 instead
takes the protocol error path. On that path, immediately releasing a
socket after FIN can race a peer that is still sending. The
[transport change](https://github.com/relationalproof/RattleWire/commit/b4f5e9b)
keeps the read side available after FIN when an open WebSocket ends
with a reply and unread input. It discards at most 8 KiB of TCP data
and stops at EOF or 500 ms without invoking the parser.

The [repeat summaries](results/close-wait.json) include the image,
kernel, verdict file hashes and every exception. Each cell counts
strict message and Close verdicts on a separate connection.

| Revision | Native epoll | Hosted epoll | io_uring 64 |
| --- | ---: | ---: | ---: |
| 7143996, before TCP drain | 99/100 | 100/100 | 100/100 |
| b4f5e9b, first run | 200/200 | 200/200 | 200/200 |
| b4f5e9b, longer run | 1,000/1,000 | 1,000/1,000 | 1,000/1,000 |

These loopback runs leave open the possibility of a timing failure
under other network conditions. The baseline and strict comparison
remain unchanged.

## Reproduce on Linux

Build the [Rattle and hosted targets](README.md#tests), then run the
optional Docker check from the repository root.

```sh
./bazelw build //:ws_echo //:ws_wire //:ws_ring
python3 -B check_autobahn.py
```

To stress case 3.4 separately, run the following command. Each backend
uses one server process and a new connection per repetition. Each
connection gets a separate report and both verdicts are checked.

```sh
python3 -B check_autobahn.py --repeat-3-4 1000
```

The [runner](check_autobahn.py) starts fresh loopback servers and uses
the pinned image digest with Docker host networking. It runs as the
current UID and GID with capabilities dropped, mounting a fresh
`build/autobahn-*` directory. Open `output/index.html` there for details.
The directory also contains the configuration, client log, raw reports
and normalized verdicts for all three backends.

A successful command means no regression against the checked-in matrix.
It reports changes, allows an improvement to two OK results and fails on
other changes, a missing case or an incomplete backend run. The normal
test suite checks the comparison logic and archived matrix offline.
