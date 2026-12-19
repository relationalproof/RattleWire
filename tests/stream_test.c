#include "stream.h"
#include <assert.h>
#include <string.h>

// Inject parser results to exercise transport invariants independently of TCP.
static struct reply answer;
static size_t calls;

struct reply ws_consume(size_t fd, size_t mode, uint8_t *input, size_t filled,
                        uint8_t *output, size_t capacity) {
    assert(fd == 17);
    assert((mode <= WEBSOCKET || mode == WAIT_CLOSE) && input != output && filled > 0 && capacity >= 3);
    memcpy(output, "abc", 3);
    calls++;
    return answer;
}

int main(void) {
    struct stream s = {.fd = 17};
    assert(!received(&s, 0));
    assert(!received(&s, sizeof(s.input) + 1));
    assert(!written(&s, 0));
    assert(!written(&s, 1));
    assert(!calls);

    memcpy(s.input, "123456", 6);
    answer = (struct reply){0, 0, 0, HTTP, 0};
    assert(received(&s, 2));
    assert(s.filled == 2 && !s.pending);
    answer = (struct reply){4, 0, 3, WEBSOCKET, 0};
    assert(received(&s, 4));
    assert(s.filled == 2 && memcmp(s.input, "56", 2) == 0);
    assert(s.mode == WEBSOCKET && memcmp(s.reply, "abc", 3) == 0);
    assert(written(&s, 1) && s.pending == 2 && s.sent == 1);
    assert(!received(&s, 1) && calls == 2);
    assert(!written(&s, 3));
    assert(written(&s, 2) && !s.pending);

    answer = (struct reply){7, 4, 3, WEBSOCKET, 0};
    assert(received(&s, 5));
    assert(s.reply == s.input + 4 && !s.filled && !s.sent);
    assert(written(&s, 2));
    assert(written(&s, 1));

    answer = (struct reply){2, 0, 3, CLOSING, 0};
    assert(received(&s, 2));
    size_t closing_calls = calls;
    assert(written(&s, 2));
    assert(!received(&s, 1) && calls == closing_calls);
    assert(!written(&s, 1));  // close only after the last reply byte
    assert(!received(&s, 1) && calls == closing_calls);

    // A final reply with unread WebSocket input requests a bounded TCP
    // drain. Without a reply the transport can release the fd immediately.
    s = (struct stream){.fd = 17, .mode = WEBSOCKET};
    answer = (struct reply){0, 0, 3, CLOSING, 0};
    assert(received(&s, 2) && s.drain_tcp);
    assert(written(&s, 1) && !written(&s, 2) && s.drain_tcp);
    s = (struct stream){.fd = 17, .mode = WEBSOCKET};
    answer = (struct reply){0, 0, 0, CLOSING, 0};
    assert(!received(&s, 2) && !s.drain_tcp);

    // A stale host action cannot reopen a WebSocket as HTTP.
    s = (struct stream){.fd = 17, .mode = WEBSOCKET};
    answer = (struct reply){1, 0, 0, HTTP, 0};
    assert(!received(&s, 1) && s.mode == WEBSOCKET);

    // Only the peer response can take a waiting stream to terminal.
    s = (struct stream){.fd = 17, .mode = WEBSOCKET};
    answer = (struct reply){2, 0, 3, WAIT_CLOSE, 0};
    assert(received(&s, 2) && written(&s, 3));
    answer = (struct reply){1, 0, 0, WEBSOCKET, 0};
    assert(!received(&s, 1) && s.mode == WAIT_CLOSE);
    answer = (struct reply){2, 0, 0, CLOSING, 0};
    assert(!received(&s, 1) && s.mode == CLOSING);

    // Resume exactly once after the final short write. The suffix can
    // be incomplete, so dispatch need not produce another reply.
    s = (struct stream){.fd = 17};
    memcpy(s.input, "abcdef", 6);
    answer = (struct reply){4, 0, 3, WEBSOCKET, 1};
    assert(received(&s, 6));
    size_t before = calls;
    assert(s.more && s.filled == 2 && !memcmp(s.input, "ef", 2));
    assert(written(&s, 2) && calls == before);
    answer = (struct reply){0, 0, 0, WEBSOCKET, 0};
    assert(written(&s, 1) && calls == before + 1);
    assert(!s.more && !s.pending && s.filled == 2);

    // Two consecutive continuations, with every split of each reply.
    for (size_t split = 1; split <= 3; ++split) {
        s = (struct stream){.fd = 17};
        memcpy(s.input, "abcdef", 6);
        answer = (struct reply){2, 0, 3, WEBSOCKET, 1};
        assert(received(&s, 6));
        for (size_t left = 4; left; left -= 2) {
            assert(s.more && s.filled == left && !memcmp(s.input, "abcdef" + (6 - left), left));
            size_t prior = calls;
            answer.more = left != 2;
            assert(written(&s, split));
            if (split < 3) {
                assert(calls == prior && !received(&s, 1));
                assert(written(&s, 3 - split));
            }
            assert(calls == prior + 1 && s.pending == 3 && !s.sent);
        }
        assert(!s.filled && !s.more && written(&s, 3) && !s.pending);
    }

    const struct reply rejected[] = {
        {1, 0, 3, HTTP, 2}, {0, 0, 3, HTTP, 1}, {4, 0, 3, HTTP, 1},
        {1, 0, 0, HTTP, 1}, {1, 0, 3, CLOSING, 1},
        {5, 0, 0, HTTP, 0}, {0, 0, 0, 4, 0}, {3, 1, 2, WEBSOCKET, 0},
        {4, 4, 0, WEBSOCKET, 0}, {4, 5, 0, WEBSOCKET, 0}, {4, 1, 1, WEBSOCKET, 0},
        {4, 0, sizeof(s.output) + 1, HTTP, 0}, {4, 0, 0, CLOSING, 0},
    };
    for (size_t i = 0; i < sizeof(rejected) / sizeof(*rejected); ++i) {
        s = (struct stream){.fd = 17};
        answer = rejected[i];
        assert(!received(&s, 4));
    }
    s = (struct stream){.fd = 17};
    answer = (struct reply){0, 0, 0, HTTP, 0};
    assert(!received(&s, sizeof(s.input)));
    return 0;
}
