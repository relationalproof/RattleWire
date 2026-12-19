// Call the actual exported Rattle parser. A trailing byte forces a binary
// reply into caller storage rather than the single-frame inline path.
#include "wire-runtime/c/wire.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void binary(size_t n) {
    uint8_t input[4105], output[4102];
    const uint8_t mask[4] = {0x93, 0x22, 0xa5, 0x11};
    size_t header = n <= 125 ? 2 : 4;
    size_t used = header + 4 + n;
    size_t length = header + n;
    input[0] = 130;
    input[1] = 128 | (header == 2 ? n : 126);
    if (header == 4) {
        input[2] = n >> 8;
        input[3] = n;
    }
    memcpy(input + header, mask, 4);
    for (size_t i = 0; i < n; ++i)
        input[header + 4 + i] = (uint8_t)i ^ mask[i % 4];
    input[used] = 130;
    uint8_t original[sizeof(input)];
    memcpy(original, input, used + 1);
    memset(output, 0x55, sizeof(output));

    struct reply r = ws_consume(7, WEBSOCKET, input, used + 1, output + 1, length - 1);
    assert(r.mode == CLOSING && !r.length && !r.offset);
    assert(output[0] == 0x55 && output[length] == 0x55);
    memcpy(input, original, used + 1);
    r = ws_consume(7, WEBSOCKET, input, used + 1, output + 1, length);
    assert(r.mode == WEBSOCKET && r.used == used && r.length == length && !r.offset);
    assert(input[used] == 130 && output[0] == 0x55 && output[length + 1] == 0x55);
    assert(output[1] == 130 && output[2] == (original[1] & 127));
    if (header == 4)
        assert(!memcmp(output + 3, original + 2, 2));
    for (size_t i = 0; i < n; ++i)
        assert(output[1 + header + i] == (uint8_t)i);

    // A complete, isolated binary frame can still reuse its input.
    memcpy(input, original, used);
    r = ws_consume(7, WEBSOCKET, input, used, output, 0);
    assert(r.mode == WEBSOCKET && r.used == used && r.offset == 4 && r.length == length);
    assert(!memcmp(output + 1, input + r.offset, length));
}

int main(void) {
    for (size_t n = 0; n <= 4096; ++n)
        binary(n);

    // A short output slice must suppress even an already queued prefix.
    uint8_t ping[] = {137, 128, 1, 2, 3, 4, 137, 128, 5, 6, 7, 8};
    uint8_t out[4] = {0, 0, 0, 0x55};
    struct reply r = ws_consume(7, WEBSOCKET, ping, sizeof(ping), out, 3);
    assert(r.mode == CLOSING && !r.length && !r.offset && out[3] == 0x55);
    r = ws_consume(4096, WEBSOCKET, ping, sizeof(ping), out, sizeof(out));
    assert(r.mode == CLOSING && !r.length && !r.more);
    ws_disconnect(7);
    ws_disconnect(7);
    ws_disconnect(4096);
    puts("Rattle parser output boundaries and inline replies passed");
    return 0;
}
