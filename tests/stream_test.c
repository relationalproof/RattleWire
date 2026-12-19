#include "stream.h"
#include <assert.h>
#include <string.h>

// Inject parser results to exercise transport invariants independently of TCP.
static struct reply answer;
static size_t calls;

struct reply ws_consume(size_t mode, uint8_t *input, size_t filled,
                        uint8_t *output, size_t capacity) {
    assert(mode <= WEBSOCKET && input != output && filled > 0 && capacity >= 3);
    memcpy(output, "abc", 3);
    calls++;
    return answer;
}

int main(void) {
    struct stream s = {0};
    assert(!received(&s, 0));
    assert(!received(&s, sizeof(s.input) + 1));
    assert(!written(&s, 0));
    assert(!written(&s, 1));
    assert(!calls);

    memcpy(s.input, "123456", 6);
    answer = (struct reply){0, 0, 0, HTTP};
    assert(received(&s, 2));
    assert(s.filled == 2 && !s.pending);
    answer = (struct reply){4, 0, 3, WEBSOCKET};
    assert(received(&s, 4));
    assert(s.filled == 2 && memcmp(s.input, "56", 2) == 0);
    assert(s.mode == WEBSOCKET && memcmp(s.reply, "abc", 3) == 0);
    assert(written(&s, 1) && s.pending == 2 && s.sent == 1);
    assert(!received(&s, 1) && calls == 2);
    assert(!written(&s, 3));
    assert(written(&s, 2) && !s.pending);

    answer = (struct reply){7, 4, 3, WEBSOCKET};
    assert(received(&s, 5));
    assert(s.reply == s.input + 4 && !s.filled && !s.sent);
    assert(written(&s, 2));
    assert(written(&s, 1));

    answer = (struct reply){2, 0, 3, CLOSING};
    assert(received(&s, 2));
    assert(written(&s, 2));
    assert(!written(&s, 1));  // close only after the last reply byte

    const struct reply rejected[] = {
        {5, 0, 0, HTTP}, {0, 0, 0, 3}, {3, 1, 2, WEBSOCKET},
        {4, 5, 0, WEBSOCKET}, {4, 1, 1, WEBSOCKET},
        {4, 0, sizeof(s.output) + 1, HTTP}, {4, 0, 0, CLOSING},
    };
    for (size_t i = 0; i < sizeof(rejected) / sizeof(*rejected); ++i) {
        s = (struct stream){0};
        answer = rejected[i];
        assert(!received(&s, 4));
    }
    s = (struct stream){0};
    answer = (struct reply){0, 0, 0, HTTP};
    assert(!received(&s, sizeof(s.input)));
    return 0;
}
