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

In one run, the native client report recorded `NON-STRICT` for messages
and `OK` for closure. The client sent the input one byte at a time and
did not observe the first echo before disconnect. The cause remains
unknown. Twenty isolated repeats per backend and a full rerun matched
the archived results. The comparison still requires a strict pass.

The [socket regression](check_conformance.py) also sends the valid text,
the invalid RSV1 frame and a Ping in one write. It requires the echo
followed by Close 1002 and EOF. This checks reply ordering separately
from the one-byte writes in Autobahn.

## Reproduce on Linux

Build the [Rattle and hosted targets](README.md#tests), then run the
optional Docker check from the repository root.

```sh
./bazelw build //:ws_echo //:ws_wire //:ws_ring
python3 -B check_autobahn.py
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
