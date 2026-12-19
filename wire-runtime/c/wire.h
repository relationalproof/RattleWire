#ifndef RATTLEWIRE_WIRE_H
#define RATTLEWIRE_WIRE_H

#include <stddef.h>
#include <stdint.h>

enum wire_mode { HTTP, WEBSOCKET, CLOSING, WAIT_CLOSE };

struct reply {
    size_t used;
    size_t offset;  // Nonzero selects the input buffer, otherwise use output.
    size_t length;
    size_t mode;
    size_t more;    // Drain output, then dispatch the retained suffix.
};

// Rattle slice arguments lower to a pointer followed by a length.
// The two buffers must be disjoint and exclusively owned for this call.
extern struct reply ws_consume(size_t fd, size_t mode, uint8_t *input, size_t filled,
                               uint8_t *output, size_t capacity);

// Release application state before this descriptor can be reused.
extern void ws_disconnect(size_t fd);

#endif
