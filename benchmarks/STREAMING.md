# Streaming and ordinary WebSocket traffic

The reference server accepts up to 65,536 bytes per logical message.
It reuses one 4,096-byte payload array and returns large messages in
fragments. The [API guide](../wire-server/README.md#large-messages)
describes the opt-in callback and the [Autobahn matrix](../AUTOBAHN.md)
covers interoperability.

## Resident memory across 512 live connections

The [memory probe](streaming.py) upgrades 512 sockets, exchanges a small
batch on each, then holds a fragmented binary message open on every
socket. After the first 4,095 bytes it sends 61,440 more. It checks
15 output windows per peer and a Pong before the second sample. Both
snapshots have 4,095 bytes pending per peer. One final byte completes
each message. The probe checks the final continuation before sampling
again.

| Process RSS in KiB | After batch | 4,095 bytes received | 65,535 bytes received | Completed |
| --- | ---: | ---: | ---: | ---: |
| Native epoll | 5,848 | 8,420 | 8,420 | 8,420 |
| Hosted epoll | 13,816 | 16,388 | 16,716 | 16,716 |
| Hosted io_uring 64 | 14,280 | 16,852 | 17,180 | 17,180 |

[Process snapshots](../results/stream-memory.json) include private dirty
pages. The increase from small batches to active assembly was 2,572 KiB
per server, about 5 KiB per connection. Further input added 328 KiB
across all connections on each hosted loop. RSS includes the allocator
and touched buffers. It excludes kernel socket memory. These snapshots
do not establish a peak memory bound.

A [repeat after integrating linear delivery](../results/dispatch-memory.json)
used the same 512-connection workload. Native RSS stayed at 8,412 KiB
from assembly through completion. Hosted epoll went from 16,384 to
16,712 KiB and io_uring from 16,852 to 17,180 KiB. The changes between
the two payload sizes matched the earlier run on all three backends.

## 64 KiB messages

One worker, 32 connections, one outstanding message per connection.
The [client](load.go) masks each input with a fresh key and checks all
sixteen response frames, including the FIN bit, before counting a reply.
Rates include client work. The [16 trials](../results/stream-64k.json)
used four rounds with rotated backend order. Each cell is a median.

| Backend | Messages/s | p99 ms | Worker CPU µs/message | Run queue µs/message |
| --- | ---: | ---: | ---: | ---: |
| Native epoll | 12,945 | 11.75 | 29.02 | 20.99 |
| Hosted epoll | 14,713 | 11.18 | 30.62 | 16.82 |
| Hosted io_uring 1 | 15,496 | 10.58 | 29.92 | 15.49 |
| Hosted io_uring 64 | 21,472 | 7.66 | 27.12 | 6.32 |

The io_uring loop with a completion limit of 64 led in all four rounds
against native epoll. It also spent much less time waiting to run. Proof
mutation builds were running on this shared host during these trials and
the CPU 2 repeat below. Repeat on reserved cores before choosing a backend.

## Single-frame controls

The baseline is [71c64fa](https://github.com/relationalproof/RattleWire/tree/71c64fa).
The [first implementation](https://github.com/relationalproof/RattleWire/tree/827ec8f)
moved non-forwarded frames into a separate function. Its
[first comparison](../results/stream-fast.json) lost 7.4% on 4 KiB,
11.1% on 64 B and 8.2% on batches of 64 × 64 B. The
[revised dispatcher](https://github.com/relationalproof/RattleWire/tree/608643a)
handles successful binary forwarding directly in the batch loop.
An active assembly always takes precedence.

| CPU | Bytes × batch | Messages/s before → after | Change | Wins | User instructions/message |
| --- | --- | ---: | ---: | ---: | ---: |
| [10](../results/stream-direct.json) | 4096 × 1 | 220,303 → 252,678 | +14.7% | 4/6 | 755 → 758 |
| 10 | 64 × 1 | 325,568 → 360,796 | +10.8% | 3/6 | 251 → 254 |
| 10 | 64 × 64 | 17,982,199 → 17,810,722 | −1.0% | 4/6 | 135 → 124 |
| [2](../results/stream-repeat.json) | 4096 × 1 | 202,066 → 169,554 | −16.1% | 2/4 | 760 → 762 |
| 2 | 64 × 1 | 306,436 → 288,834 | −5.7% | 0/4 | 254 → 260 |
| 2 | 64 × 64 | 13,521,588 → 15,932,095 | +17.8% | 3/4 | 135 → 124 |

The consistent improvement was about 8% fewer user instructions per
batched reply. Single outstanding messages took slightly more instructions.
Throughput changed direction in every workload between placements. Even
on CPU 10 the 4 KiB worker's median run queue time changed from 1,132 to
862 ns/reply. There is no stable single-message speedup in these results.

## Reproduce on Linux

Use the [project toolchain](../README.md#quick-start), a full checkout,
an absolute `RATTLE_ROOT`, Bash and perf access. The server and clients
were pinned on a Ryzen AI MAX+ 395 running Linux 7.2.15-1-omarchy.
Each run used two-second trials after a 350 ms warmup. The single-frame
comparisons alternate execution order and use the same earlier client
for both binaries. The 64 KiB run uses the updated client.

```bash
./bazelw build //:ws_echo //:ws_wire //:ws_ring
./tools/build-load
python3 -B -m benchmarks.streaming >build/stream-memory.json
python3 -B bench.py --case 65536 32 --rounds 4 --seconds 2 --cpu 10 --clients 11-15 \
  --out build/stream-64k.json

mkdir -p build/stream
for rev in 71c64fa 827ec8f 608643a; do
  git worktree add --detach build/stream/src "$rev"
  build/stream/src/bazelw build //:ws_echo //:ws_wire //:ws_ring
  mkdir -p "build/stream/$rev"
  cp build/stream/src/bazel-bin/{ws_echo,ws_ring} "build/stream/$rev/"
  if [[ $rev == 71c64fa ]]; then
    build/stream/src/tools/build-load
    cp build/stream/src/build/load build/stream/load
  fi
  git worktree remove build/stream/src
done

compare_streaming() {
  python3 -B compare.py --baseline build/stream/71c64fa --candidate "build/stream/$1" \
    --load build/stream/load --first-cpu "$2" --clients "$3" --rounds "$4" \
    --case 4096 1 --case 64 1 --case 64 64 --connections 32 --seconds 2 --perf \
    --out "build/stream-$5.json"
}
compare_streaming 827ec8f 10 11-15 6 fast
compare_streaming 608643a 10 11-15 6 direct
compare_streaming 608643a 2 3-7 4 repeat
```

## Fragmented binary messages after the proof changes

The [16 native epoll trials](../results/fragment-proof.json) compare
[7ae1dcb](https://github.com/relationalproof/RattleWire/tree/7ae1dcb)
with [ec10f05](https://github.com/relationalproof/RattleWire/tree/ec10f05).
The server now uses the checked control predicate on active streams.
The rest of this codec change adds contracts and proofs. Each message
used two equal masked fragments and the client checked the entire reply.

| Payload | Median replies/s before | Median replies/s after | Change | Faster pairs | Median worker CPU ns/reply before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 KiB | 297,435 | 288,810 | −2.9% | 1/4 | 1,485 → 1,480 |
| 64 KiB | 31,763 | 35,911 | +13.1% | 3/4 | 16,654 → 15,449 |

The baseline alone ranged from 23,469 to 45,724 replies/s at 64 KiB.
Treat the differences as observations on a shared host. Four short pairs
cannot establish a repeatable speedup or regression.

A separate [memory check](metrics.py) held 512 upgraded connections open.
Both builds measured 5,860 KiB RSS after upgrade, 8,432 KiB with 4,095
pending bytes per peer and 8,432 KiB after each peer reached 65,535
bytes with the same pending suffix. The final continuations completed
all replies.

The trials used `benchmarks.compare.measure` with the baseline first
for both sizes on odd rounds and the candidate first on even rounds.
To repeat the workloads with the standard runner, build each revision
as above. The runner alternates the starting build by case as well as
by round. Run the memory check separately on each build.

```sh
python3 -B compare.py --baseline build/stream/7ae1dcb --candidate build/stream/ec10f05 \
  --load build/load --fragment-both --first-cpu 10 --clients 11-15 \
  --connections 32 --rounds 4 --seconds 1 --case 4096 1 --case 65536 1 \
  --out build/fragment-repeat.json
python3 -B -m benchmarks.streaming
python3 -B compare.py --report results/fragment-proof.json
```

## Checked handler handoff

These [first trials](../results/callback-proof.json) and the
[repeat with hardware counters](../results/callback-repeat.json)
compare [d1a0d29](https://github.com/relationalproof/RattleWire/tree/d1a0d29)
with [548ccf6](https://github.com/relationalproof/RattleWire/tree/548ccf6).
The same native binaries and load generator were used for both runs.
Each of six pairs per size alternated build order. The client checked
every reply on 32 persistent connections with two equal masked fragments
per message and 1.5 seconds of timed work per process. The 4 KiB case
uses whole binary forwarding. The 64 KiB case invokes the chunk callback.

| Worker CPU | Payload | Median replies/s before → after | Faster pairs | Median worker CPU ns/reply before → after |
| --- | --- | ---: | ---: | ---: |
| 10 | 4 KiB | 345,735 → 446,350 | 4/6 | 1,350 → 1,341 |
| 10 | 64 KiB | 43,029 → 33,425 | 2/6 | 13,548 → 14,122 |
| 2 | 4 KiB | 454,474 → 452,833 | 3/6 | 1,341 → 1,343 |
| 2 | 64 KiB | 45,646 → 45,745 | 4/6 | 14,250 → 14,203 |

On CPU 10, median time waiting in the run queue per 64 KiB reply
rose from 1,144 ns to 8,881 ns. On CPU 2 it went from 32 ns to 11 ns.
The large rate changes on CPU 10 did not recur. On CPU 2 throughput
changed by −0.4% at 4 KiB and +0.2% at 64 KiB. User instructions per
reply increased from 1,922 to 1,971 and from 26,215 to 27,011,
respectively. The new checks add no per-peer counters. Both versions
held at 8,432 KiB RSS during the separate 512-peer streaming check.

To repeat the workloads, build the two revisions in the directories
shown below using the earlier worktree instructions. The standard
runner alternates starting order by case and round. The archived runs
started both sizes with the same build each round and sampled streaming
memory separately.

```sh
python3 -B compare.py --baseline build/stream/d1a0d29 --candidate build/stream/548ccf6 \
  --fragment-both --first-cpu 10 --clients 11-15 --connections 32 \
  --rounds 6 --seconds 1.5 --case 4096 1 --case 65536 1 --out build/callback.json
python3 -B compare.py --baseline build/stream/d1a0d29 --candidate build/stream/548ccf6 \
  --fragment-both --first-cpu 2 --clients 3-7 --connections 32 --perf \
  --rounds 6 --seconds 1.5 --case 4096 1 --case 65536 1 --out build/callback-perf.json
python3 -B compare.py --report results/callback-proof.json
python3 -B compare.py --report results/callback-repeat.json
```

## Native backpressure

The [transfer changes](../CONFORMANCE.md#native-backpressure) moved
readiness decisions and write ownership into checked Rattle functions.
The [paired run](../results/native-backpressure.json) compares
`6886a23` and `74941cc`. The baseline server and load generator match
the SHA-256 hashes from the candidate in the preceding callback study.

Each payload was split into two equal masked fragments. The client
verified every reply on 32 persistent connections. Six pairs per size
alternated build order, with one native epoll worker on CPU 2 and the
client on CPUs 3–7. Each timed interval lasted 1.5 seconds. The memory
probe ran separately with 512 connections.

| Payload | Median replies/s before → after | Faster pairs | User instructions/reply | Worker CPU ns/reply | Run queue ns/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| 64 B | 221,097 → 225,116 (+1.8%) | 4/6 | 1,008 → 1,096 | 1,971 → 2,034 | 823 → 662 |
| 4 KiB | 158,956 → 143,887 (−9.5%) | 2/6 | 1,986 → 2,073 | 2,719 → 2,618 | 1,357 → 1,440 |
| 64 KiB | 14,088 → 16,935 (+20.2%) | 6/6 | 27,077 → 27,823 | 27,927 → 26,682 | 18,754 → 12,426 |

The additional checks cost 8.7%, 4.4% and 2.8% more user instructions
per reply, respectively. At 4 KiB the throughput loss coincided with a
3.7% drop in worker CPU time per reply. At 64 KiB the worker spent 33.7%
less time waiting to run. These shared-host results leave the size of
any throughput change uncertain. A useful next measurement is a repeat
on isolated cores, especially at 4 KiB.

Both builds measured 8,432 KiB RSS and 8,044 KiB private dirty memory
at the streaming snapshot. RSS after upgrade rose from 5,860 to 5,864 KiB.
These samples exclude kernel socket memory.

To reproduce the run, build `ws_echo` for each revision in the
directories below using the earlier worktree instructions. Use the
current comparison script and one load generator for both builds.

```sh
./tools/build-load
python3 -B compare.py --baseline build/stream/6886a23 --candidate build/stream/74941cc \
  --fragment-both --streaming-memory --first-cpu 2 --clients 3-7 \
  --connections 32 --perf --rounds 6 --seconds 1.5 \
  --case 64 1 --case 4096 1 --case 65536 1 --out build/native-backpressure.json
python3 -B compare.py --report results/native-backpressure.json
```
