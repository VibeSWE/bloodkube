// Linux transport for the Blood manager. Only enter an explicitly named,
// freshly delegated user scope. The manager stays outside all Pod budgets.
#define _GNU_SOURCE
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/magic.h>
#include <signal.h>
#include <poll.h>
#include <sys/syscall.h>
#include <time.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <sys/wait.h>
#include <unistd.h>

#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
#define REQUIRE(expr) do { if (!(expr)) errx(1, "%s", #expr); } while (0)

static int scope;
static struct slot {
    char name[80];
    pid_t anchor;
    int channel, pidfd;
    char policy[512];
    int64_t started;
    int fallback;
    unsigned failures;
    uint64_t oom_kills, oom_events;
    int64_t retry_at;
} slots[64];
static size_t used;

static void control(int dir, const char *file, const char *value) {
    int fd = openat(dir, file, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    CHECK(fd);
    REQUIRE(write(fd, value, strlen(value)) == (ssize_t)strlen(value));
    CHECK(close(fd));
}

static void limit(int dir, const char *file, uint64_t value, const char *suffix) {
    char expected[64], actual[64];
    snprintf(expected, sizeof expected, "%llu%s\n", (unsigned long long)value, suffix);
    control(dir, file, expected);
    int fd = openat(dir, file, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    CHECK(fd);
    ssize_t n = read(fd, actual, sizeof actual);
    REQUIRE(n == (ssize_t)strlen(expected) && !memcmp(actual, expected, n));
    close(fd);
}

static void membership(char line[4096]) {
    FILE *file = fopen("/proc/self/cgroup", "r");
    REQUIRE(file && fgets(line, 4096, file));
    fclose(file);
    REQUIRE(!strncmp(line, "0::/", 4));
}

void bkd_verify_slot(const char *uid, size_t len) {
    char line[4096], expected[80];
    membership(line);
    REQUIRE(len && len <= 63);
    snprintf(expected, sizeof expected, "/pod-%.*s\n", (int)len, uid);
    char *base = strrchr(line, '/');
    REQUIRE(base && !strcmp(base, expected));
    *base = 0;
    char *parent = strrchr(line, '/');
    REQUIRE(parent && !strncmp(parent, "/bkd-", 5) && strstr(parent, ".scope"));
    int type;
    socklen_t size = sizeof type;
    CHECK(getsockopt(0, SOL_SOCKET, SO_TYPE, &type, &size));
    REQUIRE(type == SOCK_STREAM);
}

extern void bkd_history_limits(void);

void bkd_manager(void) {
    bkd_history_limits();
    char line[4096];
    membership(line);
    char *base = strrchr(line, '/');
    REQUIRE(base && !strncmp(base, "/bkd-", 5) && strstr(base, ".scope\n"));
    line[strcspn(line, "\n")] = 0;
    int root = open("/sys/fs/cgroup", O_DIRECTORY | O_CLOEXEC);
    CHECK(root);
    scope = openat(root, line + 4, O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    CHECK(scope);
    close(root);
    struct statfs fs;
    CHECK(fstatfs(scope, &fs));
    REQUIRE(fs.f_type == CGROUP2_SUPER_MAGIC);
    int lock = open(".", O_DIRECTORY | O_CLOEXEC);
    CHECK(lock);
    CHECK(flock(lock, LOCK_EX | LOCK_NB));
    CHECK(mkdirat(scope, "manager", 0700));
    control(scope, "manager/cgroup.procs", "0");
    control(scope, "cgroup.subtree_control", "+cpu +memory +pids");
}

static int64_t monotonic_ms(void) {
    struct timespec now;
    CHECK(clock_gettime(CLOCK_MONOTONIC, &now));
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static uint64_t counter(struct slot *s, const char *field) {
    int dir = openat(scope, s->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(dir);
    int fd = openat(dir, "memory.events.local", O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    close(dir);
    CHECK(fd);
    FILE *events = fdopen(fd, "r");
    REQUIRE(events);
    char key[64];
    unsigned long long count;
    while (fscanf(events, "%63s %llu", key, &count) == 2) {
        if (!strcmp(key, field)) {
            fclose(events);
            return count;
        }
    }
    errx(1, "%s missing %s", s->name, field);
}

static uint64_t local_kills(struct slot *s) {
    // Global OOMs can also increment oom_kill in this leaf.
    uint64_t kills = counter(s, "oom_kill");
    return kills > s->oom_kills && counter(s, "oom") > s->oom_events
        ? kills - s->oom_kills : 0;
}

static void spawn(struct slot *s);

void bkd_slot(const char *uid, size_t len, uint64_t pids, uint64_t memory, uint64_t cpu, const char *policy, size_t size) {
    REQUIRE(used < sizeof slots / sizeof slots[0] && len && len <= 63);
    struct slot *s = &slots[used++];
    snprintf(s->name, sizeof s->name, "pod-%.*s", (int)len, uid);
    CHECK(mkdirat(scope, s->name, 0700));
    int dir = openat(scope, s->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(dir);
    limit(dir, "pids.max", pids, "");
    limit(dir, "memory.max", memory * 1048576, "");
    if (faccessat(dir, "memory.swap.max", F_OK, 0) == 0)
        limit(dir, "memory.swap.max", 0, "");
    else REQUIRE(errno == ENOENT);
    limit(dir, "cpu.max", cpu * 100, " 100000");
    control(dir, "memory.oom.group", "1");
    if (mkdir(s->name, 0700) < 0 && errno != EEXIST) err(1, "pod directory");
    close(dir);
    REQUIRE(size < sizeof s->policy);
    memcpy(s->policy, policy, size);
    spawn(s);
}

static void spawn(struct slot *s) {
    int dir = openat(scope, s->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(dir);
    int cwd = open(s->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(cwd);
    int pair[2];
    CHECK(socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair));
    s->oom_kills = counter(s, "oom_kill");
    s->oom_events = counter(s, "oom");
    s->started = monotonic_ms();
    s->retry_at = 0;
    s->anchor = fork();
    CHECK(s->anchor);
    if (!s->anchor) {
        // Charge the anchor, sandbox, workers and exec probes from birth
        // of the runtime, before it can create any child.
        control(dir, "cgroup.procs", "0");
        CHECK(fchdir(cwd));
        CHECK(dup2(pair[1], 0));
        CHECK(dup2(pair[1], 1));
        CHECK(setenv("BKD_OOM_FALLBACK", s->fallback ? "1" : "0", 1));
        CHECK(setenv("BKD_PROBES", s->policy, 1));
        execl("/proc/self/exe", "worker", "runtime", "pod", s->name + 4, NULL);
        _exit(127);
    }
    close(dir);
    close(cwd);
    close(pair[1]);
    s->channel = pair[0];
    s->pidfd = syscall(SYS_pidfd_open, s->anchor, 0);
    CHECK(s->pidfd);
}

// Wait for parent-death signals and the monitor's stop pipe to drain.
// Do not overlap generations within a leaf.
static int drained(struct slot *s) {
    int dir = openat(scope, s->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    CHECK(dir);
    int fd = openat(dir, "cgroup.events", O_RDONLY | O_CLOEXEC);
    close(dir);
    CHECK(fd);
    char buf[256] = {0};
    REQUIRE(read(fd, buf, sizeof buf - 1) > 0);
    if (strstr(buf, "populated 1")) {
        struct pollfd change = {fd, POLLPRI, 0};
        CHECK(poll(&change, 1, 5000));
        memset(buf, 0, sizeof buf);
        REQUIRE(pread(fd, buf, sizeof buf - 1, 0) > 0);
    }
    close(fd);
    return strstr(buf, "populated 0") != NULL;
}

// A hard link binds the kernel observation to the exact checkpoint
// present at death. It survives a manager exit during the backoff and
// cannot follow a later atomic checkpoint replacement.
static int same_checkpoint(int dir, const char *name) {
    struct stat saved, marker;
    return !fstatat(dir, name, &marker, AT_SYMLINK_NOFOLLOW) &&
           !fstatat(dir, "checkpoint", &saved, AT_SYMLINK_NOFOLLOW) &&
           S_ISREG(marker.st_mode) && marker.st_dev == saved.st_dev &&
           marker.st_ino == saved.st_ino;
}

int bkd_oom(void) {
    if (same_checkpoint(AT_FDCWD, "interrupted-checkpoint")) return 0;
    const char *fallback = getenv("BKD_OOM_FALLBACK");
    return same_checkpoint(AT_FDCWD, "oom-checkpoint") ||
           (fallback && !strcmp(fallback, "1"));
}

void bkd_clear_oom(void) {
    if (unlink("oom-checkpoint") < 0 && errno != ENOENT) warn("clear OOM");
    if (unlink("interrupted-checkpoint") < 0 && errno != ENOENT) warn("clear interruption");
}

static void failure(struct slot *s, uint64_t kills, int delay) {
    const char *reason = kills ? "OOMKilled" : "Interrupted";
    fprintf(stderr, "%s anchor=%d reason=%s backoff_ms=%d\n",
            s->name, s->anchor, reason, delay);
    s->fallback = kills != 0;
    int dir = open(s->name, O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0) { warn("%s diagnostics", s->name); return; }
    // Preserve the first cause if a replacement dies before recovery.
    if (!same_checkpoint(dir, "oom-checkpoint") &&
        !same_checkpoint(dir, "interrupted-checkpoint")) {
        const char *marker = kills ? "oom-checkpoint" : "interrupted-checkpoint";
        if (unlinkat(dir, marker, 0) < 0 && errno != ENOENT) warn("%s", marker);
        if (linkat(dir, "checkpoint", dir, marker, 0) < 0 && errno != ENOENT)
            warn("%s", marker);
    }
    int fd = -1;
    if (unlinkat(dir, "failure.tmp", 0) < 0 && errno != ENOENT) goto failed;
    fd = openat(dir, "failure.tmp", O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    if (fd < 0 || dprintf(fd, "{\"reason\":\"%s\",\"anchor\":%d,\"oomKills\":%llu,"
                  "\"backoffMs\":%d}\n", reason, s->anchor, (unsigned long long)kills, delay) < 0 ||
        fsync(fd) < 0 || renameat(dir, "failure.tmp", dir, "failure.json") < 0 ||
        fsync(dir) < 0) goto failed;
    close(fd);
    close(dir);
    return;
failed:
    warn("%s diagnostics", s->name);
    if (fd >= 0) close(fd);
    close(dir);
}

static void restart(struct slot *s) {
    int status;
    REQUIRE(waitpid(s->anchor, &status, 0) == s->anchor);
    close(s->channel);
    close(s->pidfd);
    s->pidfd = s->channel = -1;
    if (monotonic_ms() - s->started >= 30000) s->failures = 0;
    int empty = drained(s);
    ++s->failures;
    int delay = empty && s->failures <= 5 ? 100 << (s->failures - 1) : 0;
    failure(s, local_kills(s), delay);
    if (!delay) {
        fprintf(stderr, "%s recovery suspended\n", s->name);
        return;
    }
    s->retry_at = monotonic_ms() + delay;
}

extern int bkd_monitor_fd(void);

int bkd_manager_next(void) {
    // Raw reads avoid stdio read-ahead hiding a queued command from poll.
    for (;;) {
        struct pollfd fds[66] = {{0, POLLIN, 0}, {bkd_monitor_fd(), POLLIN, 0}};
        // A delayed retry never blocks input or another Pod's recovery.
        int timeout = -1;
        for (size_t i = 0; i < used; i++) {
            struct slot *s = &slots[i];
            if (s->retry_at) {
                int64_t left = s->retry_at - monotonic_ms();
                if (left <= 0) {
                    pid_t old = s->anchor;
                    spawn(s);
                    fprintf(stderr, "%s anchor=%d replacement=%d\n", s->name, old, s->anchor);
                } else if (timeout < 0 || left < timeout) timeout = (int)left;
            }
            fds[i+2] = (struct pollfd){s->pidfd, POLLIN, 0};
        }
        CHECK(poll(fds, used + 2, timeout));
        if (fds[1].revents) _exit(75);
        for (size_t i = 0; i < used; i++)
            if (fds[i+2].revents) restart(&slots[i]);
        if (fds[0].revents) {
            unsigned char ch;
            ssize_t n = read(0, &ch, 1);
            CHECK(n);
            return n ? ch : EOF;
        }
    }
}

// One request in flight per manager. A failed Pod cannot redirect its
// reply to another slot or trigger a retry against another UID.
int bkd_route(uint64_t index, const char *event, size_t len) {
    REQUIRE(index < used);
    int fd = slots[index].channel;
    if (send(fd, event, len, MSG_NOSIGNAL) != (ssize_t)len) return 0;
    char reply[4096];
    for (size_t i = 0; i < sizeof reply; ++i) {
        if (read(fd, reply + i, 1) != 1) return 0;
        if (reply[i] == '\n') {
            REQUIRE(write(1, reply, i + 1) == (ssize_t)i + 1);
            return 1;
        }
    }
    return 0;
}

int bkd_shutdown(void) {
    int ok = 1;
    for (size_t i = 0; i < used; ++i) close(slots[i].channel);
    for (size_t i = 0; i < used; ++i) {
        struct slot *s = &slots[i];
        int status;
        if (s->pidfd >= 0) {
            REQUIRE(waitpid(s->anchor, &status, 0) == s->anchor);
            close(s->pidfd);
            if (!WIFEXITED(status) || WEXITSTATUS(status)) {
                failure(s, local_kills(s), 0);
                ok = 0;
            }
        } else if (!s->retry_at) ok = 0;
        if (!drained(s)) { ok = 0; continue; }
        CHECK(unlinkat(scope, s->name, AT_REMOVEDIR));
    }
    return ok;
}

// The OCI provider needs libarchive, json-c and libcrypto, which the combined
// offline executable must not load. These weak definitions let it link without
// the provider. A Pod with image.json then gets imageError, never the embedded
// fixture. workload.c overrides all four in the standalone package.
#define OPTIONAL __attribute__((weak))

OPTIONAL int bkd_image_start(const char *layout, size_t n, const char *config, size_t len,
                             uint64_t generation, uint64_t bytes, uint64_t segments) {
    (void)layout, (void)n, (void)config, (void)len;
    (void)generation, (void)bytes, (void)segments;
    warnx("this executable was built without the OCI image provider");
    return 0;
}

OPTIONAL int bkd_image_wait(void) { return 0; }

OPTIONAL int bkd_image_finish(int stop) {
    (void)stop;
    errx(1, "no active workload");
}

OPTIONAL void bkd_image_logs(uint64_t generation, int follow) {
    (void)generation, (void)follow;
    errx(1, "this executable was built without the OCI image provider");
}
