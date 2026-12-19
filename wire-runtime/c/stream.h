#ifndef RATTLEWIRE_STREAM_H
#define RATTLEWIRE_STREAM_H

#include <stdbool.h>
#include "wire.h"

// One outstanding operation owns one socket's storage from submission
// until completion. No read may overwrite the bytes of a partial reply.
struct stream {
    size_t fd, mode, filled, pending, sent;
    bool more, expired, drain_tcp;
    uint64_t deadline;
    struct stream *previous, *next;
    uint8_t *reply;
    uint8_t input[8192];
    uint8_t output[16384];
};

bool received(struct stream *s, size_t n);
bool written(struct stream *s, size_t n);

#endif
