// Bounded container logs for one Pod slot. STREAM.md describes the format,
// the ordering rules and the limits.
#define _GNU_SOURCE
#include <dirent.h>
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <unistd.h>
#include "stream.h"

#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
#define REQUIRE(expr) do { if (!(expr)) errx(1, "%s", #expr); } while (0)
#define ULL(x) ((unsigned long long)(x))

enum { CHUNK = 65536, NAME = 48, NO_REPLACE = 1 };
// 1 and 2 are data. END completes a generation. NEXT seals a segment whose
// successor is already published.
enum { END = 3, NEXT = 4 };

struct header { char magic[8]; uint64_t generation, number; };
struct record { uint32_t kind, size; };
struct segment { uint64_t generation, number, size; };

static const char magic[8] = {'B', 'K', 'D', 'L', 'O', 'G', '1', '\n'};

static struct {
    int dir, lock, fd, open;
    uint64_t generation, limit, count, offset;
    // Retained segments, oldest first. The last one is active.
    struct segment *list;
    size_t used;
} out;

static void segment_name(char name[NAME], uint64_t generation, uint64_t number) {
    snprintf(name, NAME, "%llu-%llu", ULL(generation), ULL(number));
}

// Accept only the spelling printed by %llu for a positive number.
static const char *number(const char *text, uint64_t *value) {
    if (*text < '1' || *text > '9') return NULL;
    uint64_t n = 0;
    for (; *text >= '0' && *text <= '9'; ++text)
        if (__builtin_mul_overflow(n, 10, &n) ||
            __builtin_add_overflow(n, *text - '0', &n)) return NULL;
    *value = n;
    return text;
}

static ssize_t read_at(int fd, void *data, size_t n, uint64_t offset) {
    size_t done = 0;
    while (done < n) {
        ssize_t got = pread(fd, (char *)data + done, n - done, offset + done);
        if (got < 0 && errno == EINTR) continue;
        CHECK(got);
        if (!got) break;
        done += got;
    }
    return done;
}

// Recognize only regular files this module could have published. An empty
// file is a segment whose contents were lost with the machine.
static int recognize(int dir, const char *name, struct segment *s) {
    const char *rest = number(name, &s->generation);
    if (!rest || *rest != '-' || !(rest = number(rest + 1, &s->number)) || *rest) return 0;
    struct stat st;
    if (fstatat(dir, name, &st, AT_SYMLINK_NOFOLLOW) < 0 || !S_ISREG(st.st_mode)) return 0;
    s->size = st.st_size;
    if (!st.st_size) return 1;
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return 0;
    struct header h;
    int match = read_at(fd, &h, sizeof h, 0) == sizeof h &&
                !memcmp(h.magic, magic, sizeof magic) &&
                h.generation == s->generation && h.number == s->number;
    close(fd);
    return match;
}

static int oldest_first(const void *a, const void *b) {
    const struct segment *x = a, *y = b;
    if (x->generation != y->generation) return x->generation < y->generation ? -1 : 1;
    return (x->number > y->number) - (x->number < y->number);
}

static struct segment *scan(int dir, size_t *count) {
    int fd = openat(dir, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(fd);
    DIR *entries = fdopendir(fd);
    REQUIRE(entries);
    struct segment *list = NULL;
    size_t used = 0, capacity = 0;
    for (;;) {
        errno = 0;
        struct dirent *d = readdir(entries);
        if (!d) {
            REQUIRE(errno == 0);
            break;
        }
        struct segment s;
        if (!recognize(dir, d->d_name, &s)) continue;
        if (used == capacity) {
            capacity = capacity ? capacity * 2 : 64;
            list = reallocarray(list, capacity, sizeof *list);
            REQUIRE(list);
        }
        list[used++] = s;
    }
    closedir(entries);
    if (used) qsort(list, used, sizeof *list, oldest_first);
    *count = used;
    return list;
}

// Read one complete record. Return its kind, or 0 if the rest is absent or
// torn. With a null buffer, skip the payload.
static int step(int fd, uint64_t *offset, char *data, uint32_t *size) {
    if (*offset < sizeof(struct header)) {
        struct header h;
        if (read_at(fd, &h, sizeof h, 0) != sizeof h) return 0;
        *offset = sizeof h;
    }
    struct record r;
    if (read_at(fd, &r, sizeof r, *offset) != sizeof r) return 0;
    int data_kind = r.kind == 1 || r.kind == 2;
    if (data_kind ? !r.size || r.size > CHUNK : r.size || (r.kind != END && r.kind != NEXT))
        errx(1, "corrupt log record at offset %llu", ULL(*offset));
    if (data) {
        if (read_at(fd, data, r.size, *offset + sizeof r) != r.size) return 0;
    } else {
        struct stat st;
        CHECK(fstat(fd, &st));
        if ((uint64_t)st.st_size < *offset + sizeof r + r.size) return 0;
    }
    *offset += sizeof r + r.size;
    *size = r.size;
    return r.kind;
}

// Append to the active segment. Remove a partial record before failing so
// that a full disk leaves a clean prefix.
static void append(uint32_t kind, const void *data, uint32_t size) {
    struct record r = {kind, size};
    size_t total = sizeof r + size, done = 0;
    while (done < total) {
        struct iovec parts[2];
        int count = 0;
        if (done < sizeof r)
            parts[count++] = (struct iovec){(char *)&r + done, sizeof r - done};
        size_t body = done > sizeof r ? done - sizeof r : 0;
        if (body < size)
            parts[count++] = (struct iovec){(char *)data + body, size - body};
        ssize_t n = pwritev(out.fd, parts, count, out.offset + done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            int cause = n ? errno : EIO;
            if (ftruncate(out.fd, out.offset) < 0) warn("trim log");
            errno = cause;
            err(1, "write log");
        }
        done += n;
    }
    out.offset += total;
    out.list[out.used - 1].size = out.offset;
}

// Make room first, so the limits hold at every instant. The active segment
// is always within the remaining budget and therefore survives.
static void evict(void) {
    uint64_t bytes = 0;
    size_t drop = 0;
    for (size_t i = 0; i < out.used; ++i) bytes += out.list[i].size;
    while (out.used - drop > out.count - 1 || bytes > out.limit * (out.count - 1)) {
        struct segment *s = &out.list[drop++];
        char name[NAME];
        segment_name(name, s->generation, s->number);
        if (unlinkat(out.dir, name, 0) < 0 && errno != ENOENT) err(1, "evict log %s", name);
        bytes -= s->size;
    }
    out.used -= drop;
    memmove(out.list, out.list + drop, out.used * sizeof *out.list);
}

// Publish a segment with its header already in place. Never replace a path.
static void publish(uint64_t segment) {
    evict();
    int fd = openat(out.dir, "pending", O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    CHECK(fd);
    struct header h = {.generation = out.generation, .number = segment};
    memcpy(h.magic, magic, sizeof magic);
    ssize_t n = pwrite(fd, &h, sizeof h, 0);
    CHECK(n);
    REQUIRE(n == sizeof h);
    char name[NAME];
    segment_name(name, out.generation, segment);
    if (syscall(SYS_renameat2, out.dir, "pending", out.dir, name, NO_REPLACE) < 0)
        err(1, "publish log %s", name);
    if (out.fd >= 0) {
        // Readers rely on a sealed segment's successor having existed.
        append(NEXT, NULL, 0);
        close(out.fd);
    }
    out.fd = fd;
    out.offset = sizeof h;
    out.list[out.used++] = (struct segment){out.generation, segment, sizeof h};
}

void stream_open(uint64_t generation, uint64_t segment_bytes, uint64_t segments) {
    REQUIRE(!out.open);
    REQUIRE(generation > 0);
    REQUIRE(segment_bytes >= STREAM_SEGMENT_MIN && segment_bytes <= STREAM_SEGMENT_MAX);
    REQUIRE(segments >= STREAM_COUNT_MIN && segments <= STREAM_COUNT_MAX);
    if (mkdir("logs", 0700) < 0 && errno != EEXIST) err(1, "logs");
    out.dir = open("logs", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(out.dir);
    out.lock = openat(out.dir, "writer", O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    CHECK(out.lock);
    struct stat st;
    CHECK(fstat(out.lock, &st));
    REQUIRE(S_ISREG(st.st_mode));
    // A process-owned lock is not inherited by the sandbox or workers, so it
    // ends with the writer even if a child outlives it.
    struct flock lock = {.l_type = F_WRLCK, .l_whence = SEEK_SET};
    if (fcntl(out.lock, F_SETLK, &lock) < 0) err(1, "another log writer is active");

    out.generation = generation;
    out.limit = segment_bytes;
    out.count = segments;
    out.fd = -1;
    out.list = scan(out.dir, &out.used);
    uint64_t next = 1;
    if (out.used) {
        struct segment last = out.list[out.used - 1];
        if (last.generation > generation)
            errx(1, "log generation %llu is newer than %llu", ULL(last.generation), ULL(generation));
        if (last.generation == generation) {
            // Continue after a crash in a fresh segment, past any torn tail.
            char name[NAME];
            segment_name(name, last.generation, last.number);
            int fd = openat(out.dir, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            CHECK(fd);
            uint64_t offset = 0;
            uint32_t size;
            int kind;
            while ((kind = step(fd, &offset, NULL, &size)) == 1 || kind == 2);
            close(fd);
            if (kind == END) errx(1, "log generation %llu is already complete", ULL(generation));
            REQUIRE(last.number < UINT64_MAX);
            next = last.number + 1;
        }
    }
    // Leave room for the new entry. Eviction later keeps used below count.
    size_t capacity = (out.used > segments ? out.used : segments) + 1;
    out.list = reallocarray(out.list, capacity, sizeof *out.list);
    REQUIRE(out.list);
    if (unlinkat(out.dir, "pending", 0) < 0 && errno != ENOENT) err(1, "stale pending log");
    // Followers of an older generation stop once this names a newer one.
    REQUIRE(pwrite(out.lock, &generation, sizeof generation, 0) == sizeof generation);
    publish(next);
    out.open = 1;
}

void stream_write(int channel, const void *data, size_t n) {
    REQUIRE(out.open);
    REQUIRE(channel == 1 || channel == 2);
    const char *from = data;
    while (n) {
        // Hold back one record so sealing and closing always fit.
        uint64_t room = out.limit - out.offset;
        if (room <= 2 * sizeof(struct record)) {
            uint64_t last = out.list[out.used - 1].number;
            REQUIRE(last < UINT64_MAX);
            publish(last + 1);
            continue;
        }
        size_t size = room - 2 * sizeof(struct record);
        if (size > n) size = n;
        if (size > CHUNK) size = CHUNK;
        append(channel, from, size);
        from += size;
        n -= size;
    }
}

void stream_close(void) {
    if (!out.open) return;
    append(END, NULL, 0);
    CHECK(fsync(out.fd));
    CHECK(fsync(out.dir));
    CHECK(close(out.fd));
    close(out.lock);
    close(out.dir);
    free(out.list);
    out.list = NULL;
    out.used = 0;
    out.open = 0;
}

// Report the newest generation ever opened and whether its writer lives.
static int writer(int dir, uint64_t *generation) {
    *generation = 0;
    int fd = openat(dir, "writer", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0 && errno == ENOENT) return 0;
    CHECK(fd);
    struct flock lock = {.l_type = F_RDLCK, .l_whence = SEEK_SET};
    CHECK(fcntl(fd, F_GETLK, &lock));
    if (read_at(fd, generation, sizeof *generation, 0) != sizeof *generation) *generation = 0;
    close(fd);
    return lock.l_type != F_UNLCK;
}

static int open_segment(int dir, uint64_t generation, uint64_t segment) {
    char name[NAME];
    segment_name(name, generation, segment);
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0 && errno == ENOENT) return -1;
    if (fd < 0) err(1, "log %s", name);
    struct stat st;
    CHECK(fstat(fd, &st));
    struct header h;
    if (!S_ISREG(st.st_mode) ||
        (st.st_size && (read_at(fd, &h, sizeof h, 0) != sizeof h ||
                        memcmp(h.magic, magic, sizeof magic) ||
                        h.generation != generation || h.number != segment)))
        errx(1, "log %s is not a valid segment", name);
    return fd;
}

static void emit(int fd, const char *data, size_t n) {
    while (n) {
        ssize_t done = write(fd, data, n);
        if (done < 0 && errno == EINTR) continue;
        if (done < 0 && errno == EAGAIN) {
            struct pollfd ready = {fd, POLLOUT, 0};
            if (poll(&ready, 1, -1) < 0 && errno != EINTR) err(1, "poll replay output");
            continue;
        }
        if (done < 0) err(1, "replay output");
        data += done;
        n -= done;
    }
}

static _Noreturn void lagged(uint64_t generation, uint64_t segment) {
    errx(1, "log generation %llu segment %llu was evicted during replay",
         ULL(generation), ULL(segment));
}

// Find the retained range and open its first segment.
static int locate(int dir, uint64_t generation, uint64_t *first, struct segment *last) {
    for (;;) {
        uint64_t newest;
        int live = writer(dir, &newest) && newest == generation;
        size_t count;
        struct segment *list = scan(dir, &count);
        int found = 0;
        for (size_t i = 0; i < count; ++i) {
            if (list[i].generation > newest) newest = list[i].generation;
            if (list[i].generation != generation) continue;
            if (!found++) *first = list[i].number;
            *last = list[i];
        }
        free(list);
        if (found) {
            int fd = open_segment(dir, generation, *first);
            if (fd >= 0) return fd;
        } else if (!live) {
            if (generation <= newest)
                errx(1, "log generation %llu was evicted", ULL(generation));
            errx(1, "log generation %llu does not exist", ULL(generation));
        }
        // Rotation or the first publication raced with the scan.
        poll(NULL, 0, 1);
    }
}

static void await(int events) {
    // Also notice a reader that hung up while the container is silent. The
    // timeout covers a dead writer and missing inotify support.
    struct pollfd watch[] = {{1, 0, 0}, {events, POLLIN, 0}};
    if (poll(watch, 2, events < 0 ? 50 : 250) < 0 && errno != EINTR) err(1, "poll log");
    if (watch[0].revents) errx(1, "replay output closed");
}

void stream_replay(uint64_t generation, int follow) {
    REQUIRE(generation > 0);
    int dir = open("logs", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dir < 0 && errno == ENOENT) errx(1, "log generation %llu does not exist", ULL(generation));
    CHECK(dir);
    int events = -1;
    if (follow) {
        // Watch before the first read, so no change can be missed.
        char path[40];
        snprintf(path, sizeof path, "/proc/self/fd/%d", dir);
        events = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
        if (events >= 0 && inotify_add_watch(events, path, IN_MODIFY | IN_MOVED_TO | IN_CLOSE_WRITE) < 0) {
            close(events);
            events = -1;
        }
    }
    static char data[CHUNK];
    uint64_t segment, offset = 0;
    struct segment last;
    int fd = locate(dir, generation, &segment, &last), next = -1;
    for (;;) {
        // Sample these before reading. Anything written earlier is then
        // visible below, so a stalled read really is the end.
        int done = 0;
        if (follow) {
            char ignored[4096];
            if (events >= 0) while (read(events, ignored, sizeof ignored) > 0);
            uint64_t newest;
            done = !writer(dir, &newest) || newest != generation;
        }
        if (next < 0 && segment < UINT64_MAX) next = open_segment(dir, generation, segment + 1);

        int kind;
        uint32_t size;
        for (;;) {
            // Without follow, stop at the size seen on entry.
            if (!follow && segment == last.number && offset >= last.size) goto finish;
            kind = step(fd, &offset, data, &size);
            if (kind != 1 && kind != 2) break;
            emit(kind, data, size);
        }
        if (kind == END || (!follow && segment == last.number)) break;
        if (next < 0 && (kind == NEXT || !follow)) {
            next = open_segment(dir, generation, segment + 1);
            if (next < 0) lagged(generation, segment + 1);
        }
        if (next >= 0) {
            close(fd);
            fd = next;
            next = -1;
            ++segment;
            offset = 0;
            continue;
        }
        if (done) break;
        await(events);
    }
finish:
    if (next >= 0) close(next);
    if (events >= 0) close(events);
    close(fd);
    close(dir);
}
