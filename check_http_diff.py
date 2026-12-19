"""Compare first HTTP replies from two local native RattleWire builds."""
import argparse
import random
from collections import Counter

from check import headers, receive, server
from check_conformance import HEALTH, WS, connect


def requests(seed, cases):
    rng = random.Random(seed)
    extra = [b"Origin: https://example.org", b"Connection: keep-alive,upgrade",
             b"Upgrade: a,b,c", b"X-Request-Id: abc:123", "X: é".encode()]
    targets = [b"GET / HTTP/1.1", b"GET /health?x=1 HTTP/1.1", "GET /茶?x=雪 HTTP/1.1".encode(),
               b"GET /health HTTP/1.0", b"GET /health HTTP/1.1", b"GET /ws HTTP/1.1"]
    for i in range(cases):
        lines = (WS if i % 2 else HEALTH).split(b"\r\n")[:-1]
        lines.insert(rng.randrange(1, len(lines) + 1), rng.choice(extra))
        fields = lines[1:]
        first = rng.choice(targets) if i % 4 == 0 else lines[0]
        rng.shuffle(fields)
        if i % 3 == 0:
            fields.append(rng.choice(fields))
        request = bytearray(b"\r\n".join([first, *fields]))
        for _ in range(rng.randrange(4)):
            pos = rng.randrange(len(request))
            change = rng.choice([b"\r", b"\n", b"\t", b"", b" ", b":", b",", b"\x00", b"\xff",
                                 rng.randbytes(1)])
            request[pos:pos + rng.randrange(2)] = change
        yield bytes(request) + b"\r\n\r\n"


def reply(addr, request):
    with connect(addr) as sock:
        sock.sendall(request)
        head = headers(sock)
        status = head.split()[1]
        # The reference server sends a body only for GET /health.
        if status not in (b"200", b"400", b"101"):
            raise AssertionError(head)
        return head + (receive(sock, 2) if status == b"200" else b"")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("--seed", type=int, default=9112)
    parser.add_argument("--cases", type=int, default=5000)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    counts = Counter()
    with server(args.baseline, workers=1) as (old, _), server(args.candidate, workers=1) as (new, _):
        for i, request in enumerate(requests(args.seed, args.cases)):
            before, after = reply(old, request), reply(new, request)
            if before != after:
                raise AssertionError((args.seed, i, request, before, after))
            counts[before.split()[1]] += 1
    print(f"{args.cases} identical first replies with seed {args.seed}", counts)


if __name__ == "__main__":
    main()
