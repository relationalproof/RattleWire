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

// Vary only the frame address in alignment mode. Keep the containing
// allocation, payload, handler and instruction stream fixed.
static _Alignas(4096) uint8_t region[4096 + INPUT + 1];

static void measure(enum path path, unsigned iterations, int report, unsigned offset) {
    const uint8_t header[] = {130, 126, 16, 0};
    const uint8_t key[] = {37, 82, 69, 169};
    uint8_t local[INPUT + 1];
    uint8_t *input = offset ? region + offset : local;
    memcpy(input, (uint8_t[]){130, 254, 16, 0}, 4);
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
    if (report && offset)
        printf("%u,%u,%u,%" PRIu64 ",%" PRIu64 "\n", offset, (offset + 8) % 32,
               iterations, cpu_elapsed, elapsed);
    else if (report)
        printf("%s,%u,%" PRIu64 ",%" PRIu64 "\n", names[path], iterations, cpu_elapsed, elapsed);
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--alignment")) {
        // Frame starts observed in both halves of a page on native epoll.
        const unsigned offsets[] = {584, 600, 2632, 2648};
        puts("input_mod4096,payload_mod32,count,cpu_ns,elapsed_ns");
        for (unsigned i = 0; i < 4; ++i) {
            assert((uintptr_t)(region + offsets[i]) % 4096 == offsets[i]);
            measure(INLINE, 1, 0, offsets[i]);
            measure(INLINE, 10000, 0, offsets[i]);
        }
        for (unsigned round = 0; round < 12; ++round)
            for (unsigned i = 0; i < 4; ++i)
                measure(INLINE, 1000000, 1, offsets[(round + i) % 4]);
        ws_disconnect(7);
        return 0;
    }
    if (argc != 1)
        return 2;
    puts("path,count,cpu_ns,elapsed_ns");
    for (int i = 0; i < 3; ++i) {
        measure(i, 1, 0, 0);
        measure(i, 10000, 0, 0);
    }
    for (int round = 0; round < 9; ++round)
        for (int i = 0; i < 3; ++i)
            measure((round + i) % 3, 1000000, 1, 0);
    ws_disconnect(7);
}
