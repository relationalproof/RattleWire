# A path to native io_uring in Rattle

This is a design proposal for discussion, based on Rattle
[3237c14](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).
No upstream changes are required to run the [prototype](README.md).

## Current boundary

* The [Rattle reference][reference] and [Linux coverage table][coverage]
  describe the gap in modeled Linux operations. The [guest runner][runner]
  currently refuses syscall 425 (`io_uring_setup`) with `ENOSYS`.
* A ring involves mapped queues, ordering between the kernel and user
  space and storage that can remain in use after submission. See
  [io_uring(7)](https://man7.org/linux/man-pages/man7/io_uring.7.html).
  Adding syscall numbers alone would leave all three obligations open.
* Rattle's [call table][calls] documents compiler assumptions for admitting
  operations. Any new rows need review against the argument restrictions
  and test signatures. Changes must go through [Linux generation][generate]
  and [standard library generation][wrappers], including the pinned model
  and bootstrap checks.

## Small, reviewable contributions

1. **Pure model and trace tests.** Offer the [completion window](../../wire-runtime/src/window.rt)
   and an application-independent model of a single-shot operation.
   Model free, prepared, submitted and completed storage. Prove that
   publishing an operation removes the caller's right to read, write
   or free its buffer. One matching terminal completion returns it once.
   Test reversed completion order across peers, short sends, zero bytes,
   retried submissions and descriptor reuse with old generations.
2. **Linux model and runner.** Agree on a restricted setup and mapping
   model with upstream maintainers. Model queue bounds, wraparound,
   acquire/release publication, submission prefixes and failure paths for
   `io_uring_enter`. Start with a single issuer and one completion per
   accept, receive or send. Test unsupported flags, interrupted waits,
   partial submission and queue pressure in the model and on Linux.
   Keep the guest refusal until the runner can enforce that boundary.
3. **Owned API.** A ring owns its mappings and all submitted operations.
   Submitting moves stable storage into the ring. Polling returns a
   completed operation with ownership of the buffer and a bounded result.
   A wait timeout leaves outstanding operations owned by the ring.
   Dropping a handle must preserve that storage until quiescence.
   Exclude multishot operations, cancellation and registered buffers in
   the first version. Expose wrappers only after reviewing the model,
   regeneration and proof tests together.
4. **RattleWire integration.** Replace the driver behind the same engine,
   run the existing synthetic and live socket suites, and repeat the
   paired throughput, tail latency and memory measurements. A later change
   can remove staging copies once the API can transfer ownership of session
   storage across a submission.

The first contribution can be evaluated without changing the compiler's
trusted Linux surface. The existing [slot model](../../wire-runtime/proofs/Lifetime.antt)
and window proof cover parts of step 1. Neither proves the kernel's
exclusive access to a submitted buffer.

[reference]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/REFERENCE.md#L521
[coverage]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/x86-model/x86-user/docs/COVERAGE.md#L33
[runner]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/x86-model/x86-run/X86Run/Run/Main.lean#L431
[calls]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/logic/linux/calls/src/Calls.antt#L4-L8
[generate]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/logic/linux/generate.sh
[wrappers]: https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/generate-linux.sh
