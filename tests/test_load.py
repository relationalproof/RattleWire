"""Drive the real load CLI against a scripted TCP peer, including bad replies."""
import base64
import hashlib
import json
import os
import socket
import subprocess
import time
import unittest
from contextlib import contextmanager

from benchmarks.saturation import release, wait_for
from check import frame, headers, receive


@contextmanager
def load(size, batch=1, reconnect=False, fragmented=False, duration="100ms", percent=None, worker=None, shard=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        cmd = ["build/load", "-port", str(listener.getsockname()[1]), "-c", "1",
               "-time", duration, "-size", str(size), "-batch", str(batch)]
        if shard:
            cmd.append("-shard")
        if worker is not None:
            cmd.extend(["-worker-pid", str(worker)])
        if percent is not None:
            cmd.extend(["-batch-percent", str(percent)])
        if fragmented:
            cmd.append("-fragmented")
        if reconnect:
            cmd.append("-reconnect")
        with subprocess.Popen(cmd, stdin=subprocess.PIPE if shard else None,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                yield listener, proc
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)


def handshake(sock, bad_token=False):
    request = headers(sock)
    assert request.startswith(b"GET /ws HTTP/1.1\r\n")
    key = request.split(b"Sec-WebSocket-Key: ")[1].split(b"\r\n")[0]
    assert len(base64.b64decode(key, validate=True)) == 16
    digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
    token = b"invalid" if bad_token else base64.b64encode(digest)
    sock.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                 b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + token + b"\r\n\r\n")


def decode(sock, size, op=130):
    assert receive(sock, 2) == bytes([op, 128 | (127 if size >= 65536 else min(size, 126))])
    if size >= 126:
        assert int.from_bytes(receive(sock, 8 if size >= 65536 else 2), "big") == size
    mask = receive(sock, 4)
    return bytes(b ^ mask[i % 4] for i, b in enumerate(receive(sock, size)))


class LoadTests(unittest.TestCase):
    def test_shard_releases_latencies_only_after_done(self):
        from select import select
        with load(64, worker=os.getpid(), shard=True) as (listener, proc):
            with listener.accept()[0] as sock:
                sock.settimeout(5)
                handshake(sock)
                wait_for([proc], b"R")
                self.assertFalse(select([sock], [], [], .01)[0])
                release([proc], b"R")
                replies = 0
                while True:
                    ready = select([sock, proc.stdout], [], [], 5)[0]
                    self.assertTrue(ready)
                    if proc.stdout in ready:
                        break
                    sock.sendall(frame(130, decode(sock, 64), False))
                    replies += 1
                wait_for([proc], b"D")
                release([proc], b"D")
                out, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err)
                header, raw = out.split(b"\n", 1)
                row = json.loads(header)
                self.assertEqual(row["count"] + row["warmup_count"], replies)
                self.assertEqual(len(raw), 8 * row["count"])

    def test_optional_worker_and_client_cpu(self):
        for pid in (None, os.getpid()):
            with load(64, worker=pid) as (listener, proc):
                with listener.accept()[0] as sock:
                    sock.settimeout(5)
                    handshake(sock)
                    while sock.recv(1, socket.MSG_PEEK):
                        sock.sendall(frame(130, decode(sock, 64), False))
                out, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err)
                row = json.loads(out)
                for key in ("cpu_ns", "runqueue_ns", "client_cpu_ns", "gomaxprocs"):
                    if pid is None:
                        self.assertNotIn(key, row)
                    else:
                        self.assertGreaterEqual(row[key], 0 if key == "runqueue_ns" else 1)

    def test_batched_message_share_and_reply_order_on_one_connection(self):
        # With 50% of messages in pairs, one of every three writes is a pair.
        for percent, widths in ((0, [1]), (50, [1, 1, 2]), (100, [2])):
            with self.subTest(percent=percent), load(64, batch=2, percent=percent) as (listener, proc):
                with listener.accept()[0] as sock:
                    sock.settimeout(5)
                    handshake(sock)
                    received = writes = 0
                    while sock.recv(1, socket.MSG_PEEK):
                        replies = bytearray()
                        for _ in range(widths[writes % len(widths)]):
                            payload = decode(sock, 64)
                            received += 1
                            self.assertEqual(payload[0], received % 256)
                            replies.extend(frame(130, payload, masked=False))
                        sock.sendall(replies)
                        writes += 1
                stdout, stderr = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, stderr)
                row = json.loads(stdout)
                self.assertEqual(row["batch_percent"], percent)
                self.assertEqual(row["warmup_count"] + row["count"], received)
                self.assertEqual(row["count"], row["singles"] + 2 * row["batches"])
                self.assertLess(abs(row["count"] * percent - 200 * row["batches"]), 200)
                self.assertEqual(row["single_p99_us"] > 0, percent < 100)
                self.assertEqual(row["batch_p99_us"] > 0, percent > 0)

    def test_mixed_load_rejects_invalid_options(self):
        for options in [dict(size=0), dict(size=64, batch=1), dict(size=64, percent=101),
                        dict(size=64, fragmented=True), dict(size=64, reconnect=True)]:
            with load(**(dict(batch=2, percent=50) | options)) as (_, proc):
                stdout, stderr = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"mixed traffic requires", stderr)
                self.assertEqual(stdout, b"")

    def test_extended_batches(self):
        with load(126, batch=3) as (listener, proc):
            with listener.accept()[0] as sock:
                sock.settimeout(5)
                handshake(sock)
                received = 0
                while sock.recv(1, socket.MSG_PEEK):
                    replies = bytearray()
                    for _ in range(3):
                        payload = decode(sock, 126)
                        received += 1
                        self.assertEqual(payload[0], received % 256)
                        replies.extend(frame(130, payload, masked=False))
                    sock.sendall(replies)
            stdout, stderr = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, stderr)
            row = json.loads(stdout)
            self.assertGreater(row["batches"], 0)
            self.assertEqual(row["warmup_count"] + row["count"], received)
            self.assertEqual(row["count"], 3 * row["batches"])
            self.assertAlmostEqual(row["rps"], row["count"] / row["elapsed"])
            self.assertLessEqual(row["p50_us"], row["p95_us"])
            self.assertLessEqual(row["p95_us"], row["p99_us"])

    def test_fragmented_messages_count_replies_once(self):
        for size in (64, 252, 4096):
            with self.subTest(size=size), load(size, 2, fragmented=True) as (listener, proc):
                with listener.accept()[0] as sock:
                    sock.settimeout(5)
                    handshake(sock)
                    messages = 0
                    while sock.recv(1, socket.MSG_PEEK):
                        replies = bytearray()
                        for _ in range(2):
                            payload = decode(sock, size // 2, 2) + decode(sock, size // 2, 128)
                            messages += 1
                            self.assertEqual(payload[0], messages % 256)
                            replies.extend(frame(130, payload, False))
                        sock.sendall(replies)
                stdout, stderr = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, stderr)
                row = json.loads(stdout)
                self.assertTrue(row["fragmented"])
                self.assertEqual(row["count"] + row["warmup_count"], messages)
                self.assertEqual(row["count"], 2 * row["batches"])

    def test_large_echo_requires_every_window_and_final_bit(self):
        for size, fragmented, corrupt in [(4097, False, False), (65535, False, False),
                                         (65536, True, False), (65536, False, False),
                                         (8192, False, True)]:
            with self.subTest(size=size, fragmented=fragmented, corrupt=corrupt), \
                    load(size, 2, fragmented=fragmented, duration="500ms") as (listener, proc):
                with listener.accept()[0] as sock:
                    sock.settimeout(5)
                    handshake(sock)
                    messages = 0
                    while sock.recv(1, socket.MSG_PEEK):
                        replies = bytearray()
                        for _ in range(2):
                            if fragmented:
                                data = decode(sock, size // 2, 2) + decode(sock, size // 2, 128)
                            else:
                                data = decode(sock, size)
                            messages += 1
                            self.assertEqual(data[0], messages % 256)
                            for pos in range(0, size, 4096):
                                op = 2 if pos == 0 else (128 if pos + 4096 >= size else 0)
                                if corrupt and op == 128:
                                    op = 0
                                replies.extend(frame(op, data[pos:pos + 4096], False))
                        sock.sendall(replies)
                        if corrupt:
                            break
                stdout, stderr = proc.communicate(timeout=5)
                if corrupt:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn(b"wrong echo", stderr)
                    self.assertEqual(stdout, b"")
                else:
                    self.assertEqual(proc.returncode, 0, stderr)
                    row = json.loads(stdout)
                    self.assertGreater(row["count"], 0)
                    self.assertEqual(row["count"] + row["warmup_count"], messages)

    def test_warmup_overrun_never_produces_a_rate(self):
        with load(0) as (listener, proc):
            with listener.accept()[0] as sock:
                sock.settimeout(5)
                self.assertTrue(headers(sock).startswith(b"GET /health HTTP/1.1\r\n"))
                # Hold the first warmup reply beyond the 350 ms + 100 ms window.
                time.sleep(0.5)
                sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            stdout, stderr = proc.communicate(timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(stdout, b"")
            self.assertIn(b"no timed samples", stderr)

    def test_large_load_size_and_batch_limits(self):
        for size, batch in ((65537, 1), (65536, 17)):
            with load(size, batch) as (_, proc):
                stdout, stderr = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"invalid load parameters", stderr)
                self.assertEqual(stdout, b"")

    def test_fragmented_load_rejects_incompatible_options(self):
        for size, reconnect in [(0, False), (125, False), (64, True)]:
            with load(size, reconnect=reconnect, fragmented=True) as (_, proc):
                stdout, stderr = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"fragmented mode requires", stderr)
                self.assertEqual(stdout, b"")

    def test_invalid_replies_never_produce_a_rate(self):
        for case, message in [("http", b"wrong echo"), ("token", b"Sec-WebSocket-Accept"),
                              ("last frame", b"wrong echo"), ("close", b"bad close")]:
            with self.subTest(case=case), load(0 if case == "http" else 64,
                                               batch=2 if case == "last frame" else 1,
                                               reconnect=case == "close") as (listener, proc):
                with listener.accept()[0] as sock:
                    sock.settimeout(5)
                    if case == "http":
                        self.assertTrue(headers(sock).startswith(b"GET /health HTTP/1.1"))
                        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nNO")
                    else:
                        handshake(sock, bad_token=case == "token")
                        if case == "last frame":
                            first, last = decode(sock, 64), decode(sock, 64)
                            self.assertNotEqual(first, last)
                            sock.sendall(frame(130, first, False) * 2)
                        elif case == "close":
                            sock.sendall(frame(130, decode(sock, 64), False))
                            decode(sock, 0, 136)
                            sock.sendall(b"\x8a\x00")
                stdout, stderr = proc.communicate(timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(stdout, b"")
                self.assertIn(message, stderr)


if __name__ == "__main__":
    unittest.main()
