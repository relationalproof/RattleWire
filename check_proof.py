"""Reject targeted implementation and model changes with specific proof or type diagnostics."""
import argparse
import re
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path

# For manual AnTT steps the diagnostic quotes the failing proof expression.
PADDED_BLOCKS = "ext_get_or 0 _ _ (grind lengths) (λ i inside. grind (lengths, elements, get_or-replicate))"
FINAL_PAD = "get_elem?-eq-get_or (set known.loop-i-2.out 27 61) 0"

# File, original source, incorrect replacement, expected diagnostic.
MUTATIONS = [
    ("window", "if n == 0 { Outcome::Resubmit }", "if n == 1 { Outcome::Resubmit }", "clause-again"),
    ("window", "end > 16384", "end > 16383", "clause-accepted"),
    ("request", "bytes[0] != b'/'", "bytes[0] != b'*'", "clause-exact"),
    ("request", "b <= 32", "b < 32", "chars-preserved"),
    ("request", "b == 127", "b == 126", "clause-accepted"),
    ("request", 'b"GET "', 'b"get "', "clause-accepted"),
    ("request", 'b" HTTP/1.1\\r"', 'b" HTTP/1.0\\r"', "clause-exact"),
    ("request", "line.len() < 15", "line.len() < 16", "clause-accepted"),
    ("request", "line[..end][4..]", "line[..end][5..]", "clause-exact"),
    ("http/incoming", "consumed: bytes.len()", "consumed: bytes.len() - 1", "clause-parsed"),
    ("http/incoming", "Request { target, close,", "Request { target, close: false,", "clause-parsed"),
    ("http/incoming", "Request { target, close, accept,", "Request { target, close, accept: None,", "clause-parsed"),
    ("http/incoming", "bytes.len() >= 8192", "bytes.len() > 8192", "clause-wait"),
    ("http/incoming", "None => Err(())", "None => Ok(None)", "clause-wait"),
    ("fields", "Some(headers)", "{ headers.close = false; Some(headers) }", "known.lines.headers ≡ h"),
    ("fields", "Some(headers)", "{ headers.key = None; Some(headers) }", "known.lines.headers ≡ h"),
    ("fields", "Some(headers)", "{ headers.connection = headers.upgrade; Some(headers) }", "known.lines.headers ≡ h"),
    ("fields", "Some(headers)", "{ headers.version = Some(true); Some(headers) }", "known.lines.headers ≡ h"),
    # Spurious rejections preserve success-only guarantees. The reverse
    # direction must also admit legal fields, blocks and complete GETs.
    ("fields", "let (name, value) = split(line)?;",
     "if line.len() == 8 { return None; } let (name, value) = split(line)?;", "clause-admitted"),
    ("fields", "self.record(identify(name)?, value)",
     "if value.is_empty() { return None; } self.record(identify(name)?, value)", "clause-admitted"),
    ("fields", "let end = line_end(bytes, start)?;",
     "if start != 0 { return None; } let end = line_end(bytes, start)?;", "clause-exact"),
    ("fields", "Some(headers)",
     "if headers.key.is_none() { return None; } Some(headers)", "clause-exact"),
    ("http/incoming", "let fields = fields::parse(block)?;",
     "if block.len() > 1024 { return None; } let fields = fields::parse(block)?;", "clause-exact"),
    ("http/incoming", "let close = fields.close;",
     "if fields.close { return None; } let close = fields.close;", "clause-exact"),
    ("http/incoming", "let (close, accept) = decide(block)?;",
     "if target == \"/\" { return None; } let (close, accept) = decide(block)?;", "clause-exact"),
    ("http/incoming", "Some(req) => Ok(Some(req))", "Some(_) => Err(())", "clause-rejected"),
    ("fields", "b'!' | b'#'", "b' ' | b'#'", "clause-exact"),
    ("fields", "if b == b':'", "if b == b';'", "clause-found"),
    ("fields", "if !tchar(b)", "if false", "name-preserved"),
    ("fields", "b != 9", "b != 8", "returns-then-b-eq127"),
    ("fields", "|| b == 127", "|| b == 128", "value-preserved"),
    ("fields", "!= b'\\r'", "!= b'\\n'", "clause-accepted"),
    ("fields", "&bytes[n + 1..]", "&bytes[n..]", "clause-parsed"),
    ("fields", "if !valid(raw)", "if false", "clause-parsed"),
    ("fields", "&line[..n], raw.trim_ascii()", "&line[..n], raw", "clause-parsed"),
    ("fields", 'b"Host"', 'b"Hosts"', "clause-host"),
    ("fields", 'b"Content-Length"', 'b"Content-Lengths"', "clause-blocked"),
    ("fields", 'b"Transfer-Encoding"', 'b"Transfer-Encodings"', "clause-blocked"),
    ("fields", "bytes[end] != b','", "bytes[end] != b';'", "clause-part"),
    ("fields", "if matches_part(", "if !matches_part(", "clause-hit"),
    ("fields", "self.upgrade || has_token", "false || has_token", "clause-websocket"),
    ("fields", "self.connection || has_token", "false || has_token", "clause-upgrade"),
    ("fields", 'b"close"', 'b"closed"', "clause-close"),
    ("fields", "if value.is_empty()", "if false", "clause-rejected"),
    ("fields", "headers.push(&bytes[..end][start..])?;", "let _ = headers.push(&bytes[..end][start..]);",
     "known.push.ensures.effect (grind_qf)"),
    ("fields", "while start < bytes.len()", "while false", "clause-checked"),
    ("handshake", "if slot.is_some()", "if false", "clause-duplicate"),
    ("handshake", "value[1] == 51", "value[1] == 50", "clause-exact"),
    ("handshake", "last != 119", "last != 120", "clause-canonical"),
    ("handshake", "b == 47", "b == 45", "clause-sound"),
    ("handshake", "if !host", "if false", "clause-missing_host"),
    ("handshake", "upgrade && connection", "upgrade", "clause-required"),
    ("handshake", "&& !close", "&& close", "clause-required"),
    ("handshake", "if !valid_key(k)", "if false", "clause-required"),
    ("handshake", "if upgrade &&", "if false &&", "clause-eligible"),
    ("accept", "258EAFA5", "258EAFA6", PADDED_BLOCKS),
    ("accept", "480u16", "481u16", PADDED_BLOCKS),
    ("accept", "out[27] = b'='", "out[27] = b'!'", FINAL_PAD),
    ("http/response", "101 Switching", "100 Switching", "clause-reply"),
    ("http/response", "< 129", "<= 129", "clause-fits"),
    ("http/response", "out.len += 129", "out.len += 128", "clause-reply"),
    ("http/response", "if out.overflow { Mode::Closing", "if false { Mode::Closing", "clause-failed"),
    ("connection", "Mode::AwaitClose if resume => Step::PeerClose",
     "Mode::AwaitClose if resume => Step::Frame", "clause-reply_only"),
    ("connection", "*mode = Mode::AwaitClose;", "*mode = Mode::Closing;", "clause-started"),
    ("connection", "if matches!(frame.opcode, Opcode::Close)", "if false", "clause-ack"),
    ("connection", "return frame.consumed;", "return 1;", "clause-ack"),
    ("connection", "*remaining != 0 || !matches!", "false || !matches!", "clause-payload"),
    ("fragments/streaming", "*remaining -= n;", "*remaining -= 0;", "clause-payload"),
    ("fragments/streaming", "*remaining = h.size;", "*remaining = 0;", "clause-header"),
    ("fragments/streaming", "Some(h.head)", "Some(h.head - 1)", "clause-header"),
    ("connection", "if pending != 0", "if pending > 1", "clause-drain"),
    ("connection", "Mode::Closing => Step::Disconnect", "Mode::Closing => Step::Read", "clause-terminal"),
    ("connection", "Mode::Open if resume", "Mode::Open if !resume", "clause-frame"),
    ("connection", "*mode = Mode::Closing;\n    if encode", "*mode = Mode::Open;\n    if encode", "clause-terminal"),
    ("connection", "if !matches!(*mode, Mode::Open)", "if false", "clause-once"),
    ("connection", "Opcode::Close, payload", "Opcode::Close, &[]", "clause-echo"),
    ("connection", "1011u16.to_be_bytes()", "1000u16.to_be_bytes()", "clause-reply"),
    ("connection", "*sent += n;", "*sent += 1;", "clause-advanced"),
    ("batch", "used..len, 0", "0..len, 0", "get_or (take n known.args.buf.new) i 0 ≡ get_or (drop known.args.used known.args.buf.old) i 0"),
    ("batch", "queued > OUTPUT_SIZE", "queued >= OUTPUT_SIZE", "clause-resume"),
    ("proofs/Stream.antt", "take e.consumed e.input ++ wire es", "take 0 e.input ++ wire es", "wire (e ∷ es) ++ suffix ≡ input"),
    ("fragments/streaming/dispatch", "Ok(0) => return Ok(None),", "Ok(0) => 0,", "clause-event"),
    ("fragments/streaming/dispatch", "*cursor += n;", "*cursor += 0;", "clause-wait"),
    ("fragments/streaming/dispatch", "Some(data) => Ok(Some(Delivery { data, streamed: true })),",
     "Some(data) => Ok(None),", "clause-no_skip"),
    ("fragments/streaming/dispatch", "streamed: false,", "streamed: true,", "clause-streamed"),
    ("fragments/streaming/dispatch", "impl Stream {",
     "pub fn discard(e: Delivery<'_>) {}\nimpl Stream {", "a value that can't be dropped is lost here"),
    ("fragments/streaming/dispatch", "impl Stream {",
     "pub fn replay(e: Delivery<'_>) { e.visit(|_, _| ()); e.visit(|_, _| ()); }\nimpl Stream {", "this value may have been moved"),
    ("fragments/streaming", "p.checked..p.used, 0", "0..p.used, 0",
     "take (length (drop (cond known.args.self.old.ready known.args.self.old.parts.checked 0)"),
    ("fragments/streaming", "rotate(p.key, n)", "rotate(p.key, 0)",
     "get_or known.args.self.new.parts.key i 0 ≡ get_or known.args.self.old.parts.key ((n + i) % 4) 0"),
    ("fragments/streaming", "Ok(head + n)", "Ok(n)", "known.after-if-remaining-eq0.head ≤ n"),
    ("fragments/streaming", "if self.parts.last && !self.in_frame()", "if false", "clause-finished"),
    ("fragments/streaming", "self.first = false;", "self.first = true;", "clause-metadata"),
    ("fragments/streaming", "if self.last { op + 128 }", "if self.last { op }", "clause-frame"),
    ("fragments/streaming", "if !self.ready ||", "if self.ready ||", "clause-available"),
    ("proofs/Stream.antt", "take e.cut e.window ++ delivered es",
     "take e.cut e.window ++ take e.cut e.window ++ delivered es", "delivered es ++ tail"),
    ("fragments/streaming", "buf[8], buf[9]", "buf[9], buf[8]", "clause-long"),
    ("fragments/streaming", "size > limit - total", "size > limit", "clause-bound"),
    ("fragments/streaming", "self.remaining -= n as u64;", "self.remaining -= 0;", "clause-fits"),
    ("fragments", "size > 4096 - used", "size >= 4096 - used", "clause-accepts"),
    ("fragments", "op != 0 && op != 128", "op != 1 && op != 128", "clause-nested"),
    ("fragments", "last: op == 128", "last: op == 0", "clause-only_last"),
    ("fragments", "key[(i + 3) % 4]", "key[(i + 2) % 4]", "clause-phase"),
    ("fragments", "if last || e.error_len()", "if false || e.error_len()", "clause-invalid"),
    ("fragments", "1 => Opcode::Text,", "1 => Opcode::Binary,", "clause-typed"),
    ("fragments", "self.used = 0;", "self.used = 1;", "clause-idle"),
    ("limits", "return payload + 8;", "return payload + 7;", "clause-long"),
    ("scan", "return end;", "return end - 1;", "clause-found"),
    ("framing", "if available < end", "if available <= end", "clause-complete_short"),
    ("framing", "buf[k + 3]", "buf[k + 2]", "clause-mask"),
    ("framing", "buf[2], buf[3]", "buf[3], buf[2]", "clause-extended"),
    ("framing", "return Some(size + 2);", "return Some(size + 1);", "clause-short_write"),
    ("framing", "&[op, 126]", "&[op, 125]", "clause-long_write"),
    ("codec", "masking::apply(&mut buf[h.start..h.end], h.key);",
     "masking::apply(&mut buf[h.start..h.end], [0; 4]);", "get_or known.args.buf.new (h.start + j) 0 ≡ bit_xor"),
    ("codec", "masking::apply(payload, h.key);", "masking::apply(payload, [0; 4]);", "inline_bytes"),
    ("codec", "payload, h.key) {", "payload, [0; 4]) {", "get_or known.args.dst.new (t.frame.start - 4 + j) 0 ≡ bit_xor"),
    ("codec", "&[130, 126]", "&[130, 125]", "clause-long"),
    ("decoding", "137 => Opcode::Ping,", "137 => Opcode::Pong,", "clause-opcode"),
    ("decoding", "code >= 5000", "code > 5000", "clause-close"),
    ("decoding", "if op == 129 &&", "if op == 130 &&", "clause-bad_text"),
    ("websocket", "out.len += consumed - 4;", "out.len += consumed - 5;", "clause-appended"),
    ("websocket", "Opcode::Ping => 137,", "Opcode::Ping => 138,", "clause-short"),
    ("masking", "lanes ^ mask", "lanes | mask", "get_or known.bitor.result i 0 ≡ bit_xor"),
    # Distinguish an incomplete prefix, protocol errors, size errors and
    # invalid content. An early return can preserve all success-only claims.
    ("framing", "if buf.len() < 2", "if buf.len() < 3", "clause-wait"),
    ("framing", "if buf.len() < 4", "if buf.len() < 5", "clause-wait"),
    ("framing", "if tag == 127 {", "if tag >= 126 {", "clause-error"),
    ("framing", "if tag == 127 {\n        return Err(1009);",
     "if tag == 127 {\n        return Err(1002);", "clause-error"),
    ("framing", "op >= 136 && tag > 125", "op >= 136 && tag >= 125", "clause-error"),
    ("framing", "op == 136 && tag == 1", "op == 136 && tag <= 1", "clause-error"),
    ("framing", "Ok(0) => return Ok(None)", "Ok(0) => return Err(1002)", "clause-error"),
    ("framing", "let start = end - size;",
     "if size == 0 { return Ok(None); } let start = end - size;", "clause-wait"),
    ("decoding", "if op == 129 &&", "if op == 129 { return Err(1007); } if op == 129 &&", "clause-valid"),
    ("decoding", "if code < 1000", "if code == 1004 { return Err(1007); } if code < 1000", "clause-error"),
    ("decoding", "if std::str::from_utf8(&data[2..]).is_err() {\n            return Err(1007);",
     "if std::str::from_utf8(&data[2..]).is_err() {\n            return Err(1002);", "clause-error"),
    ("decoding", "let h = match codec::decode_payload(buf)",
     "if buf.len() == 6 { return Err(1002); } let h = match codec::decode_payload(buf)", "clause-exact"),
    ("decoding", "Ok(None) => return Ok(None)", "Ok(None) => return Err(1002)", "clause-wait"),
    ("decoding", "Err(code) => return Err(code)", "Err(code) => return Err(1002)", "clause-error"),
    ("decoding", "let opcode = match h.op", "if h.op == 130 { return Err(1002); } let opcode = match h.op", "clause-exact"),
    ("decoding", "return Err(code);", "return Err(1002);", "rw slice body, grind byte_at"),
    ("fragments", "if last || e.error_len().is_some()", "if true", "clause-partial"),
    ("fragments", "if last || e.error_len().is_some()", "if last", "clause-partial"),
    ("fragments", "if buf.len() < k + 4", "if buf.len() <= k + 4", "clause-accepts"),
    ("fragments/streaming", "if n < 65536 ||", "if n <= 65536 ||", "clause-accepts"),
    ("fragments/streaming", "matches!(first, 136 | 137 | 138)", "matches!(first, 136 | 137)", "clause-exact"),
    ("fragments/streaming", "!self.in_frame() && matches!(first,", "matches!(first,", "clause-exact"),
    ("fragments/streaming", "if buf.is_empty() {", "if buf.len() <= 1 {", "clause-advances"),
    ("fragments/streaming", "self.ready = done || (p.used == 4096 && self.remaining != 0);",
     "self.ready = done;", "clause-capacity"),
    ("fragments/streaming/dispatch", "visitor(data, streamed)", "visitor(data, !streamed)", "clause-called"),
    ("handoff", "Outcome::Whole(message(handler, data))", "Outcome::Whole(Action::Ignore)", "clause-text"),
    ("handoff", "Outcome::Part(chunk(handler, Chunk { data, first: window.first, last: window.last }))",
     "Outcome::Part(ChunkAction::Ignore)", "clause-streamed"),
    ("handoff", "first: window.first,", "first: true,", "clause-streamed"),
    ("handoff", "last: window.last }", "last: false }", "clause-streamed"),
    ("handoff", "Message::Binary(window.bytes)", "Message::Binary(&[])", "clause-binary"),
    ("handoff", "Ok(text) => Message::Text(text)", 'Ok(text) => Message::Text("")', "clause-text"),
    ("handoff", "&& forward(handler)", "&& !forward(handler)", "clause-binary"),
    ("handoff", "if streamed {", "if !streamed {", "clause-streamed"),
    ("handoff", "Ok(None) => return Ok(None)", "Ok(None) => return Err(1011)", "clause-advances"),
    ("handoff", "Err(code) => return Err(code)", "Err(code) => return Err(1007)", "clause-rejected"),
    ("handoff", "&& forward(handler)", "&& forward(handler) && forward(handler)",
     "this value may have been moved"),
    ("handoff", "Final::Reply(message(handler, Message::Text(text)))",
     "Final::Reply(Action::Ignore)", "clause-text"),
    ("handoff", "Final::Reply(message(handler, Message::Binary(bytes)))",
     "Final::Reply(message(handler, Message::Binary(&[])))", "clause-binary"),
    ("handoff", "Opcode::Ping => Final::Ping", "Opcode::Ping => Final::Pong", "clause-control"),
    ("handoff", "*cursor += frame.consumed;", "*cursor += 0;", "clause-consumed"),
    ("transfer", "*filled += n;", "*filled += 0;", "clause-fresh"),
    ("transfer", "self.more = true;", "self.more = false;", "clause-fresh"),
    ("transfer", "self.sent = start;", "self.sent = 0;", "clause-direct"),
    ("transfer", "self.more = more;", "self.more = false;", "clause-retained"),
    ("transfer", "used == 0 || used >=", "used >=", "clause-continuation"),
    ("transfer", "self.end != 0 || self.more || !self.saved", "self.end != 0 || !self.saved", "clause-scheduled"),
    ("transfer", "self.end - self.sent, self.more", "self.end - self.sent, false", "clause-resume"),
    ("transfer", "if self.sent == self.end {", "if self.sent != self.end {", "clause-priority"),
    ("transfer", "send(&bytes[self.sent..self.end])", "send(&bytes[..self.end])", "clause-offered"),
    ("transfer", "extend_from_slice(&scratch[self.sent..self.end])",
     "extend_from_slice(&scratch[..self.end])", "clause-blocked"),
    ("transfer", "self.end -= self.sent;", "self.end -= 0;", "clause-parked"),
    ("transfer", "Attempt::Retry | Attempt::Failed => {}",
     "Attempt::Retry | Attempt::Failed => { self.sent = 0; }", "clause-stable"),
    ("transfer", "self.saved.clear();", "", "clause-idle"),
    ("transfer", "self.filled = 0;", "self.filled = 1;", "clause-fresh"),
    ("transfer", "self.tx.reset();", "self.drain_tcp = false;", "clause-fresh"),
    ("proofs/Drain.antt", "take e.count e.before ++ accepted es",
     "take 0 e.before ++ accepted es", "accepted (e ∷ es) ++ rest"),
    ("transfer", "if self.tx.pending() {", "if !self.tx.pending() {", "clause-priority"),
    ("transfer", "Some(dispatch)", "Some(Step::Request)", "clause-scheduled"),
    ("transfer", "self.filled = self.tx.begin(", "let _left = self.tx.begin(", "clause-suffix"),
    ("transfer", "&& self.filled != 0 && length_out != 0", "&& length_out != 0", "clause-drain"),
    ("lifecycle", "*serial += 1;", "*serial += 0;", "clause-fresh"),
    ("lifecycle", "fd >= LIMIT ||", "fd >= LIMIT - 1 ||", "clause-accepted"),
    ("lifecycle", "(key % 4096) as usize", "(key % 2048) as usize", "lifecycle-index-returns-goal"),
    ("lifecycle", "key <= self.key", "key < self.key", "clause-accepts"),
    ("lifecycle", "if self.value.is_some() || key", "if key", "clause-refused"),
    ("lifecycle", "if self.key != key {", "if self.key == key {", "clause-stale"),
    ("lifecycle", "if self.key == key {", "if self.key <= key {", "clause-stale"),
    ("lifecycle", "if writing { 4u8 }", "if writing { 1u8 }", "clause-mask"),
    ("lifecycle", "&key.to_le_bytes()", "&0u64.to_le_bytes()", "clause-data"),
    ("lifecycle", "let p = i * 12 + 4", "let p = i * 12 + 3", "clause-data"),
    ("lifecycle", "self.peer.take()", "None", "clause-released"),
    ("lifecycle", "self.buffers.reset();", "self.buffers.filled = 0;", "clause-clean"),
    ("lifecycle", "&& !self.tx.pending()", "&& self.tx.pending()", "clause-drained"),
    ("lifecycle", "if was { Timer::Keep }", "if was { Timer::Arm }", "clause-stable"),
    ("lifecycle", "else if was {", "else if !was {", "clause-cancel"),
    ("lifecycle", "if elapsed < 500", "if elapsed < 499", "clause-due"),
    ("lifecycle", "500 - elapsed as u32", "501 - elapsed as u32", "clause-delay"),
    ("lifecycle", "(0, self.remove(key))", "(0, self.remove(self.key))", "clause-stale"),
    ("proofs/Lifetime.antt", "key < start → Excludes", "key ≤ start → Excludes", "omega (chain.0, (e.step.1 key same).0)"),
    ("handoff", "fragments: None, discard: 0", "fragments: None, discard: 1", "clause-empty"),
    ("lifecycle", "if fd >= LIMIT {", "if fd >= LIMIT - 1 {", "clause-valid"),
    ("lifecycle", "while slots.len() <= fd", "while slots.len() < fd", "clause-size"),
    ("lifecycle", "slots.push(Slot::new());\n    }", "slots.push(Slot::new());\n    }\n    slots[fd].key = 0;",
     "clause-prefix"),
]


# Keep mutation packages distinct even where crate and directory names differ.
TARGETS = {
    "wire-core": ("mutation_core_", "wire_core"),
    "wire-server": ("mutation_echo_", "wire_echo"),
    "wire-runtime": ("mutation_runtime_", "wire_runtime"),
}


def source_package(module):
    if module in ("transfer", "window", "lifecycle", "proofs/Drain.antt", "proofs/Lifetime.antt"):
        return "wire-runtime"
    return "wire-server" if module == "handoff" else "wire-core"


def label(package):
    for prefix, target in TARGETS.values():
        if package.startswith(prefix):
            return f"//{package}:{target}"
    raise ValueError(f"Unknown mutation package {package}")


def mutate(module, original, changed):
    relative = module if module.endswith(".antt") else f"src/{module}.rt"
    source = Path(source_package(module), relative).read_text()
    if source.count(original) != 1:
        raise AssertionError(f"Expected one occurrence in {relative}: {original!r}")
    return relative, source.replace(original, changed)


def prepare(stack, module, original, changed, diagnostic):
    relative, source = mutate(module, original, changed)
    root = source_package(module)
    prefix, _ = TARGETS[root]
    tmp = stack.enter_context(tempfile.TemporaryDirectory(dir=".", prefix=prefix))
    package = Path(tmp)
    shutil.copytree(root, package, dirs_exist_ok=True)
    (package / relative).write_text(source)
    return package.name, (relative, changed, diagnostic)


def build(packages):
    options = ["--keep_going", f"--jobs={len(packages)}"] if len(packages) > 1 else []
    labels = [label(name) for name in packages]
    return subprocess.run(["./bazelw", "build", *options, *labels],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def failures(output):
    # Different targets can fail on the same clause. Attribute each
    # compiler diagnostic only to the package in its Bazel error header.
    for block in re.split(r"^ERROR: ", output, flags=re.MULTILINE)[1:]:
        header, _, body = block.partition("\n")
        match = re.search(r"/(mutation_\w+)/BUILD\.bazel:", header)
        if not match or not any(match[1].startswith(prefix) for prefix, _ in TARGETS.values()):
            continue
        if (f"{label(match[1])} failed:" in header
                and re.search(r"^error: ", body, flags=re.MULTILINE)):
            yield match[1], body


def check_batch(mutations):
    with ExitStack() as stack:
        packages = dict(prepare(stack, *mutation) for mutation in mutations)
        result = build(packages)
        if result.returncode == 0:
            raise AssertionError(f"Mutations compiled successfully: {list(packages.values())}")
        errors = dict(failures(result.stdout)) if len(packages) > 1 else {}
        for name, (relative, changed, diagnostic) in packages.items():
            if diagnostic not in errors.get(name, ""):
                # A missing target failure, an unfamiliar Bazel format or
                # an unexpected diagnostic needs an isolated verdict.
                single = result if len(packages) == 1 else build([name])
                if single.returncode == 0 or diagnostic not in single.stdout:
                    raise AssertionError(f"{relative} mutation {changed!r} expected {diagnostic!r}\n"
                                         f"{single.stdout}")
            print(f"Rejected {relative} mutation {changed!r} ({diagnostic})", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1, help="maximum mutations per Bazel build")
    parser.add_argument("--modules", nargs="+", choices=sorted({m[0] for m in MUTATIONS}),
                        help="limit local checks to these modules (default: all)")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    selected = [m for m in MUTATIONS if not args.modules or m[0] in args.modules]
    for start in range(0, len(selected), args.jobs):
        check_batch(selected[start:start + args.jobs])


if __name__ == "__main__":
    main()
