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
| OK | OK | 217 | Strict passes |
| FAILED | FAILED | 19 | Six oversized messages and thirteen fragmented messages |
| FAILED | WRONG CODE | 5 | Four fragmented UTF-8 cases and a Close during fragmentation |
| OK | WRONG CODE | 1 | Case 6.3.2 received 1002 instead of the expected UTF-8 error or empty Close |
| NON-STRICT | OK | 1 | Case 5.15 ends at the first fragment |
| INFORMATIONAL | INFORMATIONAL | 3 | Cases 7.1.6, 7.13.1 and 7.13.2 |

The server rejects 65,535 and 65,536 byte payloads with 1009 because
the configured limit is 4,096. It rejects a non-final data frame with
1002 before reassembling a message or validating its UTF-8. In cases
6.4.3 and 6.4.4 the first frame byte in the trace is `01` (FIN clear).
Splitting a final frame across TCP reads is supported.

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
