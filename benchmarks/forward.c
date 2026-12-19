// Hot-buffer comparison through the same exported Rattle handler used by
// the hosted transports. No sockets, random generation or buffer allocation
// in the measured loop. The repeated key is for this local benchmark only.
#define _POSIX_C_SOURCE 200809L
#include "wire-runtime/c/wire.h"
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

enum { PAYLOAD = 4096, INPUT = PAYLOAD + 8, OUTPUT = PAYLOAD + 4 };
enum path { INLINE, COPY, BATCH };
static const char *names[] = {"inline", "inline_copy", "batch"};

static uint64_t nanos(clockid_t clock) {
    struct timespec ts;
    int rc = clock_gettime(clock, &ts);
    assert(rc == 0);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void measure(enum path path, unsigned iterations, int report) {
    const uint8_t header[] = {130, 126, 16, 0};
    const uint8_t key[] = {37, 82, 69, 169};
    uint8_t input[INPUT + 1] = {130, 254, 16, 0};
    uint8_t output[OUTPUT];
    input[INPUT] = 130; // A following partial frame forces a separate reply.
    for (size_t i = 0; i < PAYLOAD; ++i)
        input[8 + i] = (uint8_t)i ^ key[i % 4];

    uint64_t start = nanos(CLOCK_MONOTONIC);
    uint64_t cpu = nanos(CLOCK_THREAD_CPUTIME_ID);
    for (unsigned i = 0; i < iterations; ++i) {
        // An inline reply overwrites the mask. Applying it again toggles
        // the payload between two known values without a 4 KiB reset copy.
        memcpy(input + 4, key, 4);
        struct reply r = ws_consume(7, WEBSOCKET, input, INPUT + (path == BATCH), output, OUTPUT);
        assert(r.mode == WEBSOCKET && r.used == INPUT && r.length == OUTPUT);
        assert(r.offset == (path == BATCH ? 0 : 4) && !r.more);
        if (path == COPY)
            memcpy(output, input + r.offset, r.length);
    }
    uint64_t cpu_elapsed = nanos(CLOCK_THREAD_CPUTIME_ID) - cpu;
    uint64_t elapsed = nanos(CLOCK_MONOTONIC) - start;
    const uint8_t *result = path == INLINE ? input + 4 : output;
    assert(memcmp(result, header, sizeof(header)) == 0);
    assert(input[INPUT] == 130);
    for (size_t i = 0; i < PAYLOAD; ++i) {
        uint8_t expected = (uint8_t)i;
        if (path != BATCH && iterations % 2 == 0)
            expected ^= key[i % 4];
        assert(result[i + 4] == expected);
    }
    if (report)
        printf("%s,%u,%" PRIu64 ",%" PRIu64 "\n", names[path], iterations, cpu_elapsed, elapsed);
}

int main(void) {
    puts("path,count,cpu_ns,elapsed_ns");
    for (int i = 0; i < 3; ++i) {
        measure(i, 1, 0);
        measure(i, 10000, 0);
    }
    for (int round = 0; round < 9; ++round)
        for (int i = 0; i < 3; ++i)
            measure((round + i) % 3, 1000000, 1);
    ws_disconnect(7);
}
