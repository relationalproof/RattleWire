// Loopback-only single-worker test host. Rattle owns all protocol decisions.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <liburing.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <unistd.h>
#include <time.h>
#include "stream.h"

enum { LIMIT = 4096, MAX_BATCH = 256 };
static struct stream *clients[LIMIT];

static void fail(const char *operation) {
    perror(operation);
    exit(EXIT_FAILURE);
}

// All deadlines use the same duration. Only sockets whose final output
// has drained join this FIFO. Incoming traffic never renews the wait.
static struct stream *first, *last;

static uint64_t monotonic_ns(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now))
        fail("clock_gettime");
    return (uint64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}

static void arm(struct stream *s) {
    if ((s->mode != WAIT_CLOSE && !s->drain_tcp) || s->pending || s->deadline)
        return;
    s->deadline = monotonic_ns() + 500000000;
    s->previous = last;
    if (last)
        last->next = s;
    else
        first = s;
    last = s;
}

static void disarm(struct stream *s) {
    if (!s->deadline)
        return;
    if (s->previous)
        s->previous->next = s->next;
    else
        first = s->next;
    if (s->next)
        s->next->previous = s->previous;
    else
        last = s->previous;
    s->deadline = 0;
    s->previous = s->next = NULL;
}

// The WebSocket session ends at FIN. A peer may still be sending the
// rejected frame. Drain at most one buffer before releasing the socket.
static bool finish_write(struct stream *s, size_t n) {
    if (written(s, n))
        return true;
    if (s->pending || !s->drain_tcp || shutdown((int)s->fd, SHUT_WR))
        return false;
    s->filled = 0;
    return true;
}

static bool finish_read(struct stream *s, size_t n) {
    if (!s->drain_tcp)
        return received(s, n);
    s->filled += n;
    return s->filled < sizeof(s->input);
}

static void discard(int fd) {
    disarm(clients[fd]);
    // Send FIN after the last queued reply, even with unread peer data.
    if (clients[fd]->mode == CLOSING && !clients[fd]->pending)
        shutdown(fd, SHUT_WR);
    ws_disconnect(fd);
    close(fd);
    free(clients[fd]);
    clients[fd] = NULL;
}

// Return nanoseconds to the next deadline or zero for an infinite wait.
static uint64_t expire(bool ring) {
    if (!first)
        return 0;
    uint64_t now = monotonic_ns();
    while (first && first->deadline <= now) {
        struct stream *s = first;
        disarm(s);
        if (ring) {
            // Wake the outstanding receive. Its CQE still owns the fd
            // and the input buffer, even if data raced the timeout.
            s->expired = true;
            shutdown((int)s->fd, SHUT_RDWR);
        } else {
            s->mode = CLOSING;
            discard((int)s->fd);
        }
    }
    return first ? first->deadline - now : 0;
}

static bool attach(int fd) {
    int on = 1;
    if (fd >= LIMIT || setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof(on)) < 0) {
        close(fd);
        return false;
    }
    clients[fd] = calloc(1, sizeof(struct stream));
    if (!clients[fd])
        fail("calloc");
    clients[fd]->fd = (size_t)fd;
    return true;
}

static void announce(int listener) {
    struct sockaddr_in addr;
    socklen_t size = sizeof(addr);
    if (getsockname(listener, (struct sockaddr *)&addr, &size))
        fail("getsockname");
    printf("%u\n", (unsigned)ntohs(addr.sin_port));
    fflush(stdout);
}

static void watch(int ep, int op, int fd, uint32_t events) {
    struct epoll_event event = { .events = events, .data.fd = fd };
    if (epoll_ctl(ep, op, fd, &event))
        fail("epoll_ctl");
}

// Matched control for the cost of the C host, buffers and FFI.
static void run_epoll(int listener) {
    int ep = epoll_create1(EPOLL_CLOEXEC);
    if (ep < 0)
        fail("epoll_create1");
    watch(ep, EPOLL_CTL_ADD, listener, EPOLLIN);
    announce(listener);
    for (;;) {
        struct epoll_event events[64];
        uint64_t ns = expire(false);
        int timeout = ns ? (int)((ns + 999999) / 1000000) : -1;
        int n = epoll_wait(ep, events, 64, timeout);
        if (n < 0 && errno != EINTR)
            fail("epoll_wait");
        for (int i = 0; i < n; ++i) {
            int fd = events[i].data.fd;
            if (fd == listener) {
                for (int j = 0; j < 64; ++j) {
                    int client = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
                    if (client < 0) {
                        if (errno == EAGAIN)
                            break;
                        if (errno == EINTR || errno == ECONNABORTED)
                            continue;
                        fail("accept4");
                    }
                    if (attach(client))
                        watch(ep, EPOLL_CTL_ADD, client, EPOLLIN);
                }
                continue;
            }
            struct stream *s = clients[fd];
            bool writing = s->pending != 0;
            if (!writing) {
                ssize_t got = recv(fd, s->input + s->filled, sizeof(s->input) - s->filled, 0);
                if (got < 0 && (errno == EAGAIN || errno == EINTR))
                    continue;
                if (got <= 0 || !finish_read(s, (size_t)got)) {
                    discard(fd);
                    continue;
                }
            }
            while (s->pending) {
                ssize_t sent = send(fd, s->reply + s->sent, s->pending, MSG_NOSIGNAL);
                if (sent < 0 && errno == EINTR)
                    continue;
                if (sent < 0 && errno == EAGAIN)
                    break;
                if (sent <= 0 || !finish_write(s, (size_t)sent)) {
                    discard(fd);
                    break;
                }
            }
            if (clients[fd]) {
                arm(s);
                if (writing != (s->pending != 0))
                    watch(ep, EPOLL_CTL_MOD, fd, s->pending ? EPOLLOUT : EPOLLIN);
            }
        }
    }
}

// A descriptor cannot be reused until its only queued request completes.
// The listener similarly has one accept queued. Thus at most LIMIT requests
// can exist, and there are no multishot or deferred zero-copy completions.
static void enqueue(struct io_uring *ring, int listener, int fd) {
    struct io_uring_sqe *sqe = io_uring_get_sqe(ring);
    if (!sqe) {
        fputs("submission queue full\n", stderr);
        exit(EXIT_FAILURE);
    }
    if (fd == listener) {
        io_uring_prep_accept(sqe, fd, NULL, NULL, SOCK_CLOEXEC);
    } else {
        struct stream *s = clients[fd];
        if (s->pending)
            io_uring_prep_send(sqe, fd, s->reply + s->sent, s->pending, MSG_NOSIGNAL);
        else {
            arm(s);
            io_uring_prep_recv(sqe, fd, s->input + s->filled, sizeof(s->input) - s->filled, 0);
        }
    }
    io_uring_sqe_set_data64(sqe, (uint64_t)fd);
}

static void complete(struct io_uring *ring, int listener, int fd, int result) {
    if (fd == listener) {
        if (result >= 0) {
            if (attach(result))
                enqueue(ring, listener, result);
        } else if (result != -EINTR && result != -ECONNABORTED && result != -EAGAIN) {
            errno = -result;
            fail("accept completion");
        }
    } else {
        struct stream *s = clients[fd];
        if (s->expired || (result != -EINTR && result != -EAGAIN &&
            (result <= 0 || !(s->pending ? finish_write(s, result) : finish_read(s, result))))) {
            discard(fd);
            return;
        }
    }
    enqueue(ring, listener, fd);
}

static void run_ring(int listener, unsigned batch) {
    struct io_uring ring;
    int rc = io_uring_queue_init(LIMIT, &ring, IORING_SETUP_SINGLE_ISSUER | IORING_SETUP_DEFER_TASKRUN);
    if (rc < 0) {
        errno = -rc;
        fail("io_uring_queue_init");
    }
    enqueue(&ring, listener, listener);
    announce(listener);
    for (;;) {
        // Submit work for all previous completions together. Wait for only
        // one result, so sparse traffic never waits for a batch to fill.
        uint64_t ns = expire(true);
        if (ns) {
            struct __kernel_timespec wait = { .tv_nsec = (long long)ns };
            struct io_uring_cqe *cqe;
            rc = io_uring_submit_and_wait_timeout(&ring, &cqe, 1, &wait, NULL);
        } else {
            rc = io_uring_submit_and_wait(&ring, 1);
        }
        if (rc == -EINTR || rc == -ETIME)
            continue;
        if (rc < 0) {
            errno = -rc;
            fail("io_uring_submit_and_wait");
        }
        struct io_uring_cqe *done[MAX_BATCH];
        unsigned count = io_uring_peek_batch_cqe(&ring, done, batch);
        for (unsigned i = 0; i < count; ++i)
            complete(&ring, listener, (int)io_uring_cqe_get_data64(done[i]), done[i]->res);
        io_uring_cq_advance(&ring, count);
    }
}

int main(int argc, char **argv) {
    bool epoll = argc == 2 && !strcmp(argv[1], "epoll");
    char *end = NULL;
    long batch = argc == 2 && !epoll ? strtol(argv[1], &end, 10) : 64;
    if (argc > 2 || (end && *end) || batch < 1 || batch > MAX_BATCH) {
        fputs("usage: ws_ring [epoll|1..256]\n", stderr);
        return 2;
    }
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | (epoll ? SOCK_NONBLOCK : 0), 0);
    if (fd < 0)
        fail("socket");
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) || listen(fd, 128))
        fail("listen");
    if (epoll)
        run_epoll(fd);
    else
        run_ring(fd, (unsigned)batch);
    return 0;
}
