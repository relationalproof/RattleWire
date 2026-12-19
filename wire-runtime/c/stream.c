#include "stream.h"
#include <string.h>

static bool dispatch(struct stream *s) {
    struct reply r = ws_consume(s->fd, s->mode, s->input, s->filled, s->output, sizeof(s->output));
    if (r.used > s->filled || r.mode > WAIT_CLOSE || (r.mode < s->mode && r.mode != CLOSING))
        return false;
    // A continuation must consume a proper prefix and make progress on
    // the wire. Otherwise a write completion could replay the same input.
    if (r.more && (r.more != 1 || !r.used || r.used == s->filled || !r.length || r.mode >= CLOSING))
        return false;
    if (r.offset) {
        // This response consumes the whole read. There is no suffix to move.
        if (r.used != s->filled || r.offset >= r.used || r.length != r.used - r.offset)
            return false;
        s->reply = s->input + r.offset;
    } else {
        if (r.length > sizeof(s->output))
            return false;
        s->reply = s->output;
        if (r.used && r.used < s->filled)
            memmove(s->input, s->input + r.used, s->filled - r.used);
    }
    s->drain_tcp = s->mode == WEBSOCKET && r.mode == CLOSING && r.used < s->filled && r.length;
    s->more = r.more;
    s->mode = r.mode;
    s->filled -= r.used;
    s->pending = r.length;
    s->sent = 0;
    return s->pending || (s->mode != CLOSING && s->filled < sizeof(s->input));
}

bool received(struct stream *s, size_t n) {
    if (!n || s->pending || s->mode == CLOSING || n > sizeof(s->input) - s->filled)
        return false;
    s->filled += n;
    return dispatch(s);
}

bool written(struct stream *s, size_t n) {
    if (!n || n > s->pending)
        return false;
    s->sent += n;
    s->pending -= n;
    if (!s->pending && s->more)
        return dispatch(s);
    return s->pending || s->mode != CLOSING;
}
