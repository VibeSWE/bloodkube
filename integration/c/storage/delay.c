// Test-only LD_PRELOAD. Delays fsync and fdatasync in the unmodified node and logs every call.
// BK_SYNC_DIR/arm holds "role target milliseconds skip" and is consumed by one sync.
// skip counts matching syncs in that process to let through first.
// Target is the file name, "dir", or "hidden" where /proc is not mounted.
// The real fsync runs after the delay, so its result and durability are kept.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int control = -1, out = -1;
static char role[32] = "other";

static int keep(int fd) {
    // Stay clear of the node's fixed descriptors (3, 4, 100 and 101).
    int high = fcntl(fd, F_DUPFD_CLOEXEC, 600);
    close(fd);
    return high;
}
__attribute__((constructor)) static void setup(int argc, char **argv) {
    const char *dir = getenv("BK_SYNC_DIR");
    if (!dir) return;
    if (argc > 2) snprintf(role, sizeof role, "%.15s-%.15s", argv[1], argv[2]);
    int fd = open(dir, O_DIRECTORY | O_RDONLY);
    if (fd >= 0) control = keep(fd);
    fd = control < 0 ? -1 : openat(control, "log", O_WRONLY | O_CREAT | O_APPEND, 0600);
    if (fd >= 0) out = keep(fd);
}
static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static void record(const char *event, const char *target, int ms, int rc) {
    char line[256];
    int n = snprintf(line, sizeof line, "%.6f %s %s %d %s %d %d\n", now(), event, role, getpid(), target, ms, rc);
    if (out >= 0 && write(out, line, n) != n) abort();
}
static int armed(const char *target) {
    static int matched;
    char line[96] = "", r[32], t[32];
    int ms, skip, fd = control < 0 ? -1 : openat(control, "arm", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, line, sizeof line - 1);
    close(fd);
    if (n <= 0 || sscanf(line, "%31s %31s %d %d", r, t, &ms, &skip) != 4 || strcmp(r, role) || strcmp(t, target)) return 0;
    if (matched++ < skip) return 0;
    // Only the process whose unlink succeeds takes the delay.
    return unlinkat(control, "arm", 0) ? 0 : ms;
}
static int delayed(const char *name, int fd) {
    int (*real)(int) = (int (*)(int))dlsym(RTLD_NEXT, name);
    char link[64], path[PATH_MAX];
    struct stat st;
    const char *target = "hidden";
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(link, path, sizeof path - 1);
    if (!fstat(fd, &st) && S_ISDIR(st.st_mode)) target = "dir";
    else if (n > 0) {
        path[n] = 0;
        char *slash = strrchr(path, '/');
        target = slash ? slash + 1 : path;
        for (char *p = (char *)target; *p; p++) if (*p == ' ') *p = '_';
    }
    int ms = armed(target);
    record("begin", target, ms, 0);
    // A process in a slow fsync normally sits in uninterruptible sleep, so hold
    // signals such as the readiness helper's alarm until the call returns.
    // SIGKILL cannot be held here.
    sigset_t all, old;
    sigfillset(&all);
    if (ms) sigprocmask(SIG_SETMASK, &all, &old);
    for (struct timespec left = {ms / 1000, ms % 1000 * 1000000L}; ms && nanosleep(&left, &left) && errno == EINTR;) {}
    int rc = real(fd), saved = errno;
    record("end", target, ms, rc);
    if (ms) sigprocmask(SIG_SETMASK, &old, NULL);
    errno = saved;
    return rc;
}
int fsync(int fd) { return delayed("fsync", fd); }
int fdatasync(int fd) { return delayed("fdatasync", fd); }
