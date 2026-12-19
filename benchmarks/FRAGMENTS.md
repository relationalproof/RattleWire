# WebSocket message assembly

The reference server now accepts fragmented messages up to 4,096 bytes.
We measured the effect on single-frame traffic, the cost of using two
frames and whether retaining one reset assembly per event loop helps.

## One reusable assembly

Both servers received the same messages as two equal-sized binary
fragments with independent masks. The client sent both fragments in
one write, checked the complete echo and counted one reply per message.
The [first implementation](https://github.com/relationalproof/RattleWire/tree/6fabef7)
allocated a new 4 KiB assembly for each message. The [revised loop](https://github.com/relationalproof/RattleWire/tree/41c69be)
retains one reset assembly. Each incomplete message still owns separate
storage until completion or disconnect.

| Payload × batch | Replies/s | Change | Wins | CPU ns/reply | User instructions/reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 KiB × 1 | 301,029 → 330,930 | +9.9% | 2/4 | 1651 → 1572 | 2428 → 1712 |
| 64 B × 1 | 321,102 → 378,431 | +17.9% | 3/4 | 1333 → 1231 | 1453 → 735 |
| 64 B × 64 | 7,819,585 → 11,190,546 | +43.1% | 4/4 | 86.73 → 52.04 | 1288 → 571 |

The [matched trials](../results/fragment-reuse.json) show the clearest
benefit under batching. With 512 upgraded connections on the revised
loop, RSS increased from 5,840 to 8,408 KiB when each connection was
holding 4,095 bytes. Ping/Pong confirmed that every first fragment had
been processed. The client then sent a one-byte continuation and checked
all 512 echoes. RSS stayed at 8,408 KiB. Releasing the message storage
did not immediately return resident pages to the OS.

## Workload comparisons

- The [initial server](../results/fragment-pair.json) handled 22.24M
  single-frame messages/s versus 9.18M two-frame messages/s in 64-message
  batches of 64 bytes (−58.7%).
- The [revised server](../results/fragment-final.json) handled 8.78M
  versus 6.41M in the same comparison (−27.0%). Across these four pairs
  two frames cost 571 versus 135 user instructions per message.
  At 4 KiB the two-frame throughput was 39.8% higher even though it
  required more than twice as many user instructions. Median worker
  run queue wait fell from 1,628 to 982 ns/reply in that comparison.
- For ordinary single-frame traffic, the [first control](../results/fragment-control.json)
  compared the previous tree with initial assembly support. It
  recorded +14.9%, +1.6% and −0.4% for 4 KiB, 64 B and 64 B × 64.
  The [final control](../results/fragment-regular.json) compared the
  previous tree with the reusable implementation using the updated
  client on both sides. It recorded −6.6%, −14.4% and −5.9% respectively.
  Instructions increased from 751 to 760, 245 to 257 and 129 to 135.
  Worker wait reached 2,070 ns per 4 KiB reply. Recheck the regression
  under lighter load before attributing the entire difference to dispatch.

Host load varied substantially between experiments. Compare within
each pair. Rates include client masking and socket work. The hot
single-frame path can reply inline. Fragmented messages use the
separate output queue. No fixed throughput improvement is assumed.

## Reproduce

The five archives contain 120 trials on a Ryzen AI MAX+ 395 running
Linux 7.2.15-1-omarchy. Each trial used a fresh process, one native
epoll worker, 32 persistent loopback connections, 350 ms warmup and
two timed seconds. Order alternated across four pairs. Rates are medians,
and wins compare rates in the same round. CPU and perf counters include
warmup and are normalized by all checked replies. See the
[measurement method](../BUFFERS.md#method-and-reproduction) for details.

Start with the [toolchain](../README.md#quick-start), a full checkout,
an absolute `RATTLE_ROOT`, Bash and Linux perf access. The control
comparison used the original Go client. The other four runs used
the new client for both sides. The archives include binary hashes.

```bash
./tools/build-load
mkdir -p build/parts
for rev in 5096dd9 6fabef7 41c69be; do
  git worktree add --detach build/parts/src "$rev"
  build/parts/src/bazelw build //:ws_echo //:ws_wire //:ws_ring
  mkdir -p "build/parts/$rev"
  cp build/parts/src/bazel-bin/{ws_echo,ws_ring} "build/parts/$rev/"
  if [[ $rev == 5096dd9 ]]; then
    build/parts/src/tools/build-load
    cp build/parts/src/build/load build/parts/load-original
  fi
  git worktree remove build/parts/src
done

compare_fragments() {
  local name=$1 before=$2 after=$3
  shift 3
  python3 -B compare.py --baseline "build/parts/$before" --candidate "build/parts/$after" \
    --first-cpu 10 --clients 11-15 --case 4096 1 --case 64 1 --case 64 64 \
    --connections 32 --rounds 4 --seconds 2 --perf "$@" --out "build/parts/$name.json"
}
compare_fragments control 5096dd9 6fabef7 --load build/parts/load-original
compare_fragments pair 6fabef7 6fabef7 --fragment-after
compare_fragments reuse 6fabef7 41c69be --fragment-both
compare_fragments final 41c69be 41c69be --fragment-after
compare_fragments regular 5096dd9 41c69be
python3 -B compare.py --report results/fragment-reuse.json
```
