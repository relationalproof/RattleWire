// Linux x86-64 bridge for the Rattle completion engine. Each descriptor
// has at most one single-shot operation. Only its CQE releases the bytes.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <liburing.h>
#include <netinet/tcp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

enum { LIMIT = 4096, CAPACITY = 16384, MAX_BATCH = 256 };
enum { CLOSE, RECEIVE, SEND, HALF_CLOSE };
struct plan {
    uint64_t key;
    size_t action, offset, length, waiting;
};
extern struct plan wire_accept(size_t fd);
extern struct plan wire_finish(uint64_t key, size_t n, size_t retry, uint8_t *io, size_t capacity);

struct peer {
    uint64_t key, deadline;
    struct peer *prev, *next;
    bool expired;
    uint8_t io[CAPACITY];
};

static struct peer *peers[LIMIT], *head, *tail;
static struct io_uring ring;

static void fail(const char *name) {
    perror(name);
    exit(EXIT_FAILURE);
}

static uint64_t now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts))
        fail("clock_gettime");
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void unlist(struct peer *p) {
    if (!p->deadline)
        return;
    if (p->prev) p->prev->next = p->next;
    else head = p->next;
    if (p->next) p->next->prev = p->prev;
    else tail = p->prev;
    p->prev = p->next = NULL;
    p->deadline = 0;
}

// Same 500 ms deadline for all close waits. A retry never extends it.
static void arm(struct peer *p) {
    if (p->deadline)
        return;
    p->deadline = now() + 500000000;
    p->prev = tail;
    if (tail) tail->next = p;
    else head = p;
    tail = p;
}

static int submit_and_wait(void) {
    if (!head)
        return io_uring_submit_and_wait(&ring, 1);
    uint64_t t = now();
    while (head && head->deadline <= t) {
        struct peer *p = head;
        unlist(p);
        p->expired = true;
        // Wake the receive. Its matching CQE must still arrive before
        // the session, staging memory or descriptor can be recycled.
        shutdown((int)(p->key % LIMIT), SHUT_RDWR);
    }
    if (!head)
        return io_uring_submit_and_wait(&ring, 1);
    struct __kernel_timespec wait = { .tv_nsec = (long long)(head->deadline - t) };
    struct io_uring_cqe *cqe;
    return io_uring_submit_and_wait_timeout(&ring, &cqe, 1, &wait, NULL);
}

static struct io_uring_sqe *reserve(void) {
    struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
    if (!sqe) {
        fputs("submission queue exhausted\n", stderr);
        exit(EXIT_FAILURE);
    }
    return sqe;
}

static void accept_next(int listener) {
    struct io_uring_sqe *sqe = reserve();
    io_uring_prep_accept(sqe, listener, NULL, NULL, SOCK_CLOEXEC);
    io_uring_sqe_set_data64(sqe, 0);
}

static void schedule(int fd, struct plan op) {
    struct peer *p = peers[fd];
    if (op.action != CLOSE &&
        (op.action > HALF_CLOSE || op.key <= p->key || op.key % LIMIT != (size_t)fd ||
         op.offset >= CAPACITY || !op.length || op.length > CAPACITY - op.offset ||
         op.waiting > 1 || (op.action == SEND && op.waiting))) {
        fputs("invalid Rattle completion plan\n", stderr);
        exit(EXIT_FAILURE);
    }
    if (op.action == HALF_CLOSE && shutdown(fd, SHUT_WR)) {
        // No SQE was submitted. Return the unused lease synchronously.
        op = wire_finish(op.key, 0, 0, p->io, CAPACITY);
        if (op.action != CLOSE)
            abort();
    }
    if (op.action == CLOSE) {
        unlist(p);
        shutdown(fd, SHUT_WR);
        close(fd);
        peers[fd] = NULL;
        free(p);
        return;
    }
    p->key = op.key;
    if (op.waiting) arm(p);
    else unlist(p);
    struct io_uring_sqe *sqe = reserve();
    if (op.action == SEND)
        io_uring_prep_send(sqe, fd, p->io + op.offset, op.length, MSG_NOSIGNAL);
    else
        io_uring_prep_recv(sqe, fd, p->io + op.offset, op.length, 0);
    io_uring_sqe_set_data64(sqe, op.key);
}

static void finish(int listener, uint64_t key, int result) {
    if (!key) {
        if (result >= 0) {
            int one = 1;
            if (result >= LIMIT || setsockopt(result, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one))) {
                close(result);
            } else {
                peers[result] = calloc(1, sizeof(struct peer));
                if (!peers[result])
                    fail("calloc");
                schedule(result, wire_accept((size_t)result));
            }
        } else if (result != -EINTR && result != -EAGAIN && result != -ECONNABORTED) {
            errno = -result;
            fail("accept");
        }
        accept_next(listener);
        return;
    }
    int fd = (int)(key % LIMIT);
    struct peer *p = peers[fd];
    // Check before borrowing io. A stale CQE may refer to a reused fd
    // whose current operation still owns that same allocation.
    if (!p || p->key != key)
        return;
    if (p->expired)
        result = 0;
    bool retry = result == -EINTR || result == -EAGAIN;
    size_t n = result > 0 ? (size_t)result : 0;
    schedule(fd, wire_finish(key, n, retry, p->io, CAPACITY));
}

int main(int argc, char **argv) {
    char *end = NULL;
    long limit = argc == 2 ? strtol(argv[1], &end, 10) : 64;
    if (argc > 2 || (end && *end) || limit < 1 || limit > MAX_BATCH) {
        fputs("usage: ws_completion [1..256]\n", stderr);
        return 2;
    }
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (listener < 0)
        fail("socket");
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    socklen_t len = sizeof(addr);
    if (bind(listener, (struct sockaddr *)&addr, len) || listen(listener, 128) ||
        getsockname(listener, (struct sockaddr *)&addr, &len))
        fail("listen");
    int rc = io_uring_queue_init(LIMIT, &ring, IORING_SETUP_SINGLE_ISSUER | IORING_SETUP_DEFER_TASKRUN);
    if (rc < 0) {
        errno = -rc;
        fail("io_uring_queue_init");
    }
    accept_next(listener);
    printf("%u\n", (unsigned)ntohs(addr.sin_port));
    fflush(stdout);
    for (;;) {
        rc = submit_and_wait();
        if (rc == -EINTR || rc == -ETIME)
            continue;
        if (rc < 0) {
            errno = -rc;
            fail("io_uring_submit_and_wait");
        }
        struct io_uring_cqe *done[MAX_BATCH];
        unsigned n = io_uring_peek_batch_cqe(&ring, done, (unsigned)limit);
        for (unsigned i = 0; i < n; ++i)
            finish(listener, io_uring_cqe_get_data64(done[i]), done[i]->res);
        io_uring_cq_advance(&ring, n);
    }
}
