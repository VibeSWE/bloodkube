#ifndef BKD_STREAM_H
#define BKD_STREAM_H

#include <stddef.h>
#include <stdint.h>

// Bounded container logs for one Pod slot, kept in ./logs. See STREAM.md.
// Every function exits the process with a message on stderr on failure.

enum {
    STREAM_SEGMENT_MIN = 256,
    STREAM_SEGMENT_MAX = 1 << 30,
    STREAM_COUNT_MIN = 2,
    STREAM_COUNT_MAX = 4096,
};

// Become the slot's only writer. At most `segments` files of at most
// `segment_bytes` each are retained, counting all generations together.
void stream_open(uint64_t generation, uint64_t segment_bytes, uint64_t segments);

// Append bytes read from the container's stdout (1) or stderr (2).
void stream_write(int channel, const void *data, size_t n);

// Mark the generation complete. Does nothing if no stream is open.
void stream_close(void);

// Copy a retained generation to this process's stdout and stderr. Call from
// a process that is not the writer.
void stream_replay(uint64_t generation, int follow);

#endif
