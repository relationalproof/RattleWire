# Rattle completion engine

This experiment moves connection state and completion decisions into
[Rattle](../../wire-runtime/src/completion.rt). The echo application uses
the same protocol dispatcher, handler interfaces, receive buffer, transmit
cursor and session pool as native epoll. A small [Linux driver](driver.c)
still owns the listener, liburing queues, deadlines and kernel-facing
storage. Native epoll remains the default server.

## Try it

Use the [project prerequisites](../../README.md) on Linux x86-64 with
liburing. The socket tests require permission to create a ring with
`SINGLE_ISSUER` and `DEFER_TASKRUN`. The engine and transfer checks run
without a ring.

```sh
./bazelw build //experimental/completion:completion_wire \
  //experimental/completion:checks //tests/transfer:transfer_checks \
  //experimental/completion:ws_completion
bazel-bin/experimental/completion/checks
bazel-bin/tests/transfer/transfer_checks
python3 -B check_proof.py --modules window --jobs 2
./tools/build-load
python3 -B check_completion.py
bazel-bin/experimental/completion/ws_completion 64
```

The final command prints a loopback port and serves until interrupted.
The optional argument caps completions per iteration at 1–256, default 64.
A ring initialization error terminates the process.

## Who owns the bytes?

1. One pending accept uses key zero. Each accepted descriptor gets one
   single-shot operation at a time. Rattle stores the session in a keyed
   slot. Every submission, including a retry, gets a fresh generation
   with the descriptor in the low 12 bits.
2. The driver validates the range and key before submitting. It keeps a
   stable 16 KiB allocation per connection. On completion it rejects a
   stale key before calling Rattle. The engine consumes the matching slot
   once. Only this synchronous call borrows the staging array.
3. A receive copies bytes into the session's 8 KiB input. Ordinary replies
   are encoded in staging. Inline binary echoes need one copy from input.
   A positive send advances the shared transmit cursor. A short send
   resubmits just the suffix. An interrupted or would-block operation
   retries the same range.
4. When draining after a half-close, retries retain the original 500 ms
   deadline. On expiry the driver shuts down the socket to wake the
   receive. It still waits for the matching completion before recycling
   storage or closing the descriptor. Retired sessions can return to
   the bounded pool of 32.

## Evidence and limits

The [window contract](../../wire-runtime/src/window.rt) proves which
results stop, retry or advance, strict progress on success and byte
conservation within 16 KiB. [Boundary tests](../../tests/transfer/src/window.rt)
and two proof mutations cover that function. The existing
[lifetime model](../../wire-runtime/proofs/Lifetime.antt) concerns retired
keys under valid slot histories.

[Engine tests](src/checks.rt) exercise duplicate events, retries, split
writes and pool reuse. [Driver tests](../../tests/completion_driver_test.c)
inject completions under sanitizers. [Socket tests](../../check_completion.py)
exercise the joined binary at limits 1, 64 and 256 and run the compatibility
suite at 64.

The engine uses Rattle's Rust dialect. The proofs above do not establish
the lifetime of kernel borrows, the correctness of the C ABI, or an
end-to-end verdict for the joined binary. The [upstream proposal](UPSTREAM.md)
describes what a fully native implementation still needs.
