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
    time_t window;
    unsigned failures;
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

void bkd_manager(void) {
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
    s->anchor = fork();
    CHECK(s->anchor);
    if (!s->anchor) {
        // Charge the anchor, sandbox, workers and exec probes from birth
        // of the runtime, before it can create any child.
        control(dir, "cgroup.procs", "0");
        CHECK(fchdir(cwd));
        CHECK(dup2(pair[1], 0));
        CHECK(dup2(pair[1], 1));
        CHECK(setenv("BKD_PROBES", s->policy, 1));
        execl("/proc/self/exe", "worker", "pod", s->name + 4, NULL);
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

static void restart(struct slot *s) {
    int status;
    REQUIRE(waitpid(s->anchor, &status, 0) == s->anchor);
    close(s->channel);
    close(s->pidfd);
    s->pidfd = s->channel = -1;
    struct timespec now;
    CHECK(clock_gettime(CLOCK_MONOTONIC, &now));
    if (now.tv_sec - s->window >= 30) {
        s->window = now.tv_sec;
        s->failures = 0;
    }
    if (++s->failures > 5 || !drained(s)) {
        fprintf(stderr, "%s recovery suspended\n", s->name);
        return;
    }
    pid_t old = s->anchor;
    spawn(s);
    fprintf(stderr, "%s anchor=%d replacement=%d\n", s->name, old, s->anchor);
}

extern int bkd_monitor_fd(void);

int bkd_next(void) {
    // Raw reads avoid stdio read-ahead hiding a queued command from poll.
    for (;;) {
        struct pollfd fds[66] = {{0, POLLIN, 0}, {bkd_monitor_fd(), POLLIN, 0}};
        for (size_t i = 0; i < used; i++)
            fds[i+2] = (struct pollfd){slots[i].pidfd, POLLIN, 0};
        CHECK(poll(fds, used + 2, -1));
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
            if (!WIFEXITED(status) || WEXITSTATUS(status)) ok = 0;
        } else ok = 0;
        if (!drained(s)) { ok = 0; continue; }
        CHECK(unlinkat(scope, s->name, AT_REMOVEDIR));
    }
    return ok;
}
