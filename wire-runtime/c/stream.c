#include "stream.h"
#include <string.h>

bool received(struct stream *s, size_t n) {
    if (!n || s->pending || n > sizeof(s->input) - s->filled)
        return false;
    s->filled += n;
    struct reply r = ws_consume(s->mode, s->input, s->filled, s->output, sizeof(s->output));
    if (r.used > s->filled || r.mode > CLOSING)
        return false;
    if (r.offset) {
        // This response consumes the whole read. There is no suffix to move.
        if (r.used != s->filled || r.offset > r.used || r.length != r.used - r.offset)
            return false;
        s->reply = s->input + r.offset;
    } else {
        if (r.length > sizeof(s->output))
            return false;
        s->reply = s->output;
        if (r.used && r.used < s->filled)
            memmove(s->input, s->input + r.used, s->filled - r.used);
    }
    s->mode = r.mode;
    s->filled -= r.used;
    s->pending = r.length;
    s->sent = 0;
    return s->pending || (s->mode != CLOSING && s->filled < sizeof(s->input));
}

bool written(struct stream *s, size_t n) {
    if (!n || n > s->pending)
        return false;
    s->sent += n;
    s->pending -= n;
    return s->pending || s->mode != CLOSING;
}
