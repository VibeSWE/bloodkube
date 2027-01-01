// Test-only LD_PRELOAD errno injection for the unmodified provider binary.
// Only calls naming store.wal, store.wal.next or a directory can be touched.
// BK_FAULT is a comma list of op:target:nth:errno[:half]. A nth ending in +
// keeps failing from that call onward. half lets half of the write land.
// BK_TRACE records every store call as "op target ok|injected".
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define REAL(name) ((__typeof__(&name))dlsym(RTLD_NEXT, #name))
enum { NONE, FAIL, HALF };
static int seen[16];

static const char *base(const char *path) {
    const char *slash = strrchr(path, '/');
    path = slash ? slash + 1 : path;
    return !strcmp(path, "store.wal") || !strcmp(path, "store.wal.next") ? path : NULL;
}
static const char *of(int fd, char *buf, size_t n) {
    char link[64];
    struct stat st;
    if (fstat(fd, &st)) return NULL;
    if (S_ISDIR(st.st_mode)) return "dir";
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t k = readlink(link, buf, n - 1);
    if (k < 0) return NULL;
    buf[k] = 0;
    return base(buf);
}
static void trace(const char *op, const char *target, const char *how) {
    const char *path = getenv("BK_TRACE");
    if (!path) return;
    int fd = REAL(open)(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
    char line[128];
    int n = snprintf(line, sizeof line, "%s %s %s\n", op, target, how);
    if (fd < 0 || REAL(write)(fd, line, n) != n) abort();
    close(fd);
}
static int fault(const char *op, const char *target) {
    if (!target) return NONE;
    int hit = NONE, code = 0;
    const char *rule = getenv("BK_FAULT");
    for (int i = 0; rule && *rule; i++) {
        char o[16], t[32], nth[16], mode[16] = "";
        int err;
        if (i == 16 || sscanf(rule, "%15[^:]:%31[^:]:%15[^:]:%d:%15[^,]", o, t, nth, &err, mode) < 4)
            abort();
        if (!strcmp(o, op) && !strcmp(t, target)) {
            int want = atoi(nth);
            seen[i]++;
            if (seen[i] == want || (strchr(nth, '+') && seen[i] > want)) {
                hit = *mode ? HALF : FAIL;
                code = err;
            }
        }
        rule = strchr(rule, ',');
        if (rule) rule++;
    }
    trace(op, target, hit ? "injected" : "ok");
    if (hit) errno = code;
    return hit;
}
ssize_t write(int fd, const void *p, size_t n) {
    char buf[4096];
    int saved = errno;
    const char *target = of(fd, buf, sizeof buf);
    errno = saved;
    int f = fault("write", target);
    if (f == FAIL) return -1;
    return REAL(write)(fd, p, f == HALF ? n / 2 : n);
}
ssize_t pwrite(int fd, const void *p, size_t n, off_t at) {
    char buf[4096];
    int f = fault("rewrite", of(fd, buf, sizeof buf));
    if (f == FAIL) return -1;
    return REAL(pwrite)(fd, p, f == HALF ? n / 2 : n, at);
}
ssize_t pread(int fd, void *p, size_t n, off_t at) {
    char buf[4096];
    return fault("read", of(fd, buf, sizeof buf)) ? -1 : REAL(pread)(fd, p, n, at);
}
int fsync(int fd) {
    char buf[4096];
    return fault("fsync", of(fd, buf, sizeof buf)) ? -1 : REAL(fsync)(fd);
}
int ftruncate(int fd, off_t n) {
    char buf[4096];
    return fault("trim", of(fd, buf, sizeof buf)) ? -1 : REAL(ftruncate)(fd, n);
}
int openat(int dir, const char *path, int flags, ...) {
    va_list ap;
    va_start(ap, flags);
    mode_t mode = flags & O_CREAT ? va_arg(ap, mode_t) : 0;
    va_end(ap);
    return fault("open", base(path)) ? -1 : REAL(openat)(dir, path, flags, mode);
}
int renameat(int from, const char *a, int to, const char *b) {
    return fault("rename", base(a)) ? -1 : REAL(renameat)(from, a, to, b);
}
int unlinkat(int dir, const char *path, int flags) {
    return fault("unlink", base(path)) ? -1 : REAL(unlinkat)(dir, path, flags);
}
