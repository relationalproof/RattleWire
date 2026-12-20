// Test the pre-borrow key check without requiring a ring in hosted CI.
#define main completion_driver_main
#include "../experimental/completion/driver.c"
#undef main
#include <assert.h>

static unsigned callbacks;
static size_t want_n, want_retry;

struct plan wire_accept(size_t fd) {
    (void)fd;
    abort();
}

struct plan wire_finish(uint64_t key, size_t n, size_t retry, uint8_t *io, size_t capacity) {
    struct peer *p = peers[key % LIMIT];
    assert(p && p->key == key && io == p->io && capacity == CAPACITY);
    assert(n == want_n && retry == want_retry);
    callbacks++;
    return (struct plan){ .action = CLOSE };
}

static void exchange(int result, bool expired, size_t n, size_t retry) {
    int fds[2];
    assert(socketpair(AF_UNIX, SOCK_STREAM, 0, fds) == 0);
    int fd = fds[0];
    assert(fd < LIMIT && !peers[fd]);
    struct peer *p = peers[fd] = calloc(1, sizeof(*p));
    assert(p);
    uint64_t key = (uint64_t)LIMIT * (callbacks + 2) + fd;
    p->key = key;
    arm(p);
    uint64_t deadline = p->deadline;
    arm(p);
    assert(head == p && tail == p && p->deadline == deadline);
    unsigned before = callbacks;
    finish(-1, key - LIMIT, 99);
    assert(peers[fd] == p && callbacks == before);
    p->expired = expired;
    want_n = n;
    want_retry = retry;
    finish(-1, key, result);
    assert(!peers[fd] && !head && !tail && callbacks == before + 1);
    finish(-1, key, 1);
    assert(callbacks == before + 1);
    close(fds[1]);
}

int main(void) {
    exchange(42, false, 42, 0);
    exchange(0, false, 0, 0);
    exchange(-EAGAIN, false, 0, 1);
    exchange(-EINTR, false, 0, 1);
    exchange(-ECONNRESET, false, 0, 0);
    exchange(42, true, 0, 0);
    exchange(-EAGAIN, true, 0, 0);
    puts("completion key, timeout and retry checks passed");
}
