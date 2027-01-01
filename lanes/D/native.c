#define _GNU_SOURCE
#include <dirent.h>
#include <err.h>
#include <errno.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <poll.h>
#include <sys/time.h>
#include <stdint.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "image.h"

#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
#define REQUIRE(expr) do { if (!(expr)) errx(1, "%s", #expr); } while (0)

int bkd_connected(void);
static const char resolver[] = "nameserver 10.0.0.254\n";

static void save(const char *path, const void *data, size_t len, mode_t mode) {
    int fd = open("pending", O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, mode);
    CHECK(fd);
    REQUIRE(write(fd, data, len) == (ssize_t)len);
    CHECK(fsync(fd));
    CHECK(close(fd));
    CHECK(rename("pending", path));
    if (!strncmp(path, "root/", 5)) {
        CHECK((fd = open("root", O_DIRECTORY)));
        CHECK(fsync(fd));
        CHECK(close(fd));
    }
    int dir = open(".", O_DIRECTORY);
    CHECK(dir);
    CHECK(fsync(dir));
    CHECK(close(dir));
}

static char config[49];

void bkd_configure(const char *msg, size_t len) {
    REQUIRE(len < sizeof config);
    if (len) memcpy(config, msg, len);
}

void bkd_prepare(const char *uid, size_t len) {
    CHECK(mkdir("root", 0700));
    // pack.py verified the OCI descriptors and resolved this exact extent.
    int fd = open(DIGEST, O_RDONLY | O_NOFOLLOW);
    CHECK(fd);
    unsigned char *elf = malloc(LENGTH);
    REQUIRE(elf);
    REQUIRE(pread(fd, elf, LENGTH, OFFSET) == LENGTH);
    REQUIRE(!memcmp(elf, image + OFFSET, LENGTH));
    close(fd);
    save("root/probe", elf, LENGTH, 0500);
    free(elf);
    save("root/uid", uid, len, 0400);
    CHECK(mkdir("root/etc", 0700));
    save("root/etc/resolv.conf", resolver, sizeof resolver - 1, 0400);
    CHECK(mkdir("root/data", 0700));
    if (*config) {
        CHECK(mkdir("root/config", 0700));
        save("root/config/message", config, strlen(config), 0400);
    }
}

#include <sched.h>
#include <signal.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/wait.h>

static int input[2], output[2], live;
static pid_t probe;
static char stack[1024 * 1024] __attribute__((aligned(16)));

static void discard(const char *path, int flags) {
    if (unlinkat(AT_FDCWD, path, flags) < 0 && errno != ENOENT)
        err(1, "discard %s", path);
}

// This slot belongs to a single anchor. Never traverse a symlink or
// recursively remove unknown data left by a previous process.
void bkd_collect(void) {
    int dir = open("root", O_DIRECTORY | O_NOFOLLOW);
    if (dir < 0 && errno == ENOENT) return;
    CHECK(dir);
    discard("root/probe", 0);
    discard("root/uid", 0);
    discard("root/resolv.conf", 0); // earlier fixture layout
    int etc = openat(dir, "etc", O_DIRECTORY | O_NOFOLLOW);
    if (etc >= 0) {
        if (unlinkat(etc, "resolv.conf", 0) && errno != ENOENT) err(1, "remove resolver");
        close(etc);
        discard("root/etc", AT_REMOVEDIR);
    } else if (errno != ENOENT) err(1, "open root/etc");
    int cfg = openat(dir, "config", O_DIRECTORY | O_NOFOLLOW);
    if (cfg >= 0) {
        if (unlinkat(cfg, "message", 0) && errno != ENOENT) err(1, "remove config");
        close(cfg);
        discard("root/config", AT_REMOVEDIR);
    } else if (errno != ENOENT) err(1, "open root/config");
    discard("root/data", AT_REMOVEDIR);
    close(dir);
    discard("root", AT_REMOVEDIR);
}

// Archive history is bounded by record count and by the sum of file sizes.
// RECORD_MAX is the exclusive size limit of a checkpoint. A byte budget
// can never be too small for the newest record.
enum { RECORD_MAX = 4096 };
// The boot preflight archives in its own scratch slot without bkd_init, so
// the defaults must hold before the environment is read.
static uint64_t history_count = 32, history_bytes = 65536;

// Accept only the spelling printed by %llu, without signs or leading zeros.
static int decimal(const char *text, uint64_t *value) {
    if (*text < '1' || *text > '9') return 0;
    uint64_t n = 0;
    for (; *text; ++text) {
        if (*text < '0' || *text > '9' ||
            __builtin_mul_overflow(n, 10, &n) ||
            __builtin_add_overflow(n, *text - '0', &n)) return 0;
    }
    *value = n;
    return 1;
}

static uint64_t setting(const char *name, uint64_t fallback, uint64_t min, uint64_t max) {
    const char *text = getenv(name);
    if (!text) return fallback;
    uint64_t value;
    if (!decimal(text, &value) || value < min || value > max)
        errx(1, "%s must be an integer from %llu to %llu", name,
             (unsigned long long)min, (unsigned long long)max);
    return value;
}

void bkd_history_limits(void) {
    // Reject bad limits before touching the slot.
    history_count = setting("BKD_HISTORY_MAX_COUNT", history_count, 1, 4096);
    history_bytes = setting("BKD_HISTORY_MAX_BYTES", history_bytes, RECORD_MAX, 16777216);
}

int bkd_init(void) {
    bkd_history_limits();
    int lock = open(".", O_DIRECTORY | O_CLOEXEC);
    CHECK(lock);
    CHECK(flock(lock, LOCK_EX | LOCK_NB));
    discard("pending", 0);
    struct stat st;
    if (lstat("checkpoint", &st) == 0) {
        REQUIRE(S_ISREG(st.st_mode));
        return 1;
    }
    REQUIRE(errno == ENOENT);
    // Never silently reset a slot containing a legacy or orphan journal.
    REQUIRE(lstat("journal", &st) < 0 && errno == ENOENT);
    return 0;
}

void bkd_setup(int embedded) {
    bkd_collect();
    if (embedded) save(DIGEST, image, sizeof image, 0400);
    if (mkdir("claim", 0700) < 0 && errno != EEXIST) err(1, "claim");
    int claim = open("claim", O_DIRECTORY | O_NOFOLLOW);
    CHECK(claim);
    close(claim);
}

void bkd_commit(const char *record, size_t n) {
    // The first rename is the commit point. The second copy is a
    // replaceable view for readers, including re-executed workers.
    save("checkpoint", record, n, 0600);
    save("journal", record, n, 0600);
}

static void send_byte(int fd) {
    REQUIRE(write(fd, "g", 1) == 1);
}

static void receive_byte(int fd) {
    char c;
    REQUIRE(read(fd, &c, 1) == 1 && c == 'g');
}

static void mapping(pid_t child, const char *name, const char *value) {
    char path[80];
    snprintf(path, sizeof path, "/proc/%d/%s", child, name);
    int fd = open(path, O_WRONLY);
    CHECK(fd);
    REQUIRE(write(fd, value, strlen(value)) == (ssize_t)strlen(value));
    CHECK(close(fd));
}

void bkd_map(pid_t pid) {
    char value[64];
    mapping(pid, "setgroups", "deny");
    snprintf(value, sizeof value, "0 %u 1", getuid());
    mapping(pid, "uid_map", value);
    snprintf(value, sizeof value, "0 %u 1", getgid());
    mapping(pid, "gid_map", value);
}

static void run_image(int in, int out, int direct) {
    CHECK(dup2(in, 0));
    CHECK(dup2(out, 1));
    CHECK(close_range(3, ~0U, 0));
    if (direct < 0) execle("/probe", "/probe", "local", NULL, (char *const[]){NULL});
    else if (direct) execle("/probe", "/probe", "direct", NULL, (char *const[]){NULL});
    else execle("/probe", "/probe", NULL, (char *const[]){NULL});
    err(1, "exec");
}

static int launch(void *unused) {
    (void)unused;
    close(input[1]);
    close(output[0]);
    CHECK(prctl(PR_SET_PDEATHSIG, SIGKILL));
    char gate;
    if (read(input[0], &gate, 1) != 1 || gate != 'g') return 1;
    REQUIRE(getuid() == 0 && getpid() == 1);
    CHECK(mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL));
    CHECK(mount("claim", "root/data", NULL, MS_BIND, NULL));
    if (*config) {
        CHECK(mount("root/config", "root/config", NULL, MS_BIND, NULL));
        CHECK(mount(NULL, "root/config", NULL, MS_REMOUNT | MS_BIND | MS_RDONLY, NULL));
    }
    CHECK(chroot("root"));
    CHECK(chdir("/"));
    run_image(input[0], output[1], bkd_connected() ? 0 : -1);
    return 1;
}

static pid_t new_sandbox(int (*entry)(void *)) {
    int flags = CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNS | SIGCHLD;
    int node = -1;
    if (bkd_connected()) {
        // E only manages netns owned by the disposable node user namespace.
        // The gated child inherits that netns before entering its own userns.
        node = open("/proc/self/ns/net", O_RDONLY | O_CLOEXEC);
        CHECK(node);
        CHECK(unshare(CLONE_NEWNET));
    } else flags |= CLONE_NEWNET;
    pid_t child = clone(entry, stack + sizeof stack, flags, NULL);
    if (node >= 0) {
        CHECK(setns(node, CLONE_NEWNET));
        close(node);
    }
    CHECK(child);
    bkd_map(child);
    return child;
}

int bkd_start(void) {
    CHECK(pipe2(input, O_CLOEXEC));
    CHECK(pipe2(output, O_CLOEXEC));
    probe = new_sandbox(launch);
    close(input[0]);
    close(output[1]);
    live = syscall(SYS_pidfd_open, probe, 0);
    CHECK(live);
    return probe;
}

// A rejected lease must never release the child through the start gate.
void bkd_cancel(void) {
    close(input[1]);
    close(output[0]);
    close(live);
    while (waitpid(probe, NULL, 0) < 0 && errno == EINTR) {}
    bkd_collect();
}

void bkd_go(void) { send_byte(input[1]); }

unsigned char bkd_record(void) {
    char line[2];
    REQUIRE(read(output[0], line, 2) == 2 && line[1] == '\n');
    fprintf(stderr, "pid=%d stdout=%c\n", probe, line[0]);
    return line[0];
}

static int reap(pid_t pid) {
    int status;
    REQUIRE(waitpid(pid, &status, 0) == pid && WIFEXITED(status));
    return WEXITSTATUS(status);
}

void bkd_release(void) {
    send_byte(input[1]);
}

int bkd_finish(void) {
    int status = reap(probe);
    close(input[1]);
    close(output[0]);
    close(live);
    fprintf(stderr, "pid=%d exit=%d\n", probe, status);
    return status;
}

static void sync_slot(void) {
    int fd = open(".", O_DIRECTORY | O_CLOEXEC);
    CHECK(fd);
    CHECK(fsync(fd));
    CHECK(close(fd));
}

struct entry { uint64_t generation, size; };

static int newest_first(const void *a, const void *b) {
    uint64_t x = ((const struct entry *)a)->generation;
    uint64_t y = ((const struct entry *)b)->generation;
    return (x < y) - (x > y);
}

// Recognize only regular files that this lane could have archived: a
// canonical name, a bounded size and a record naming the same generation.
static int archived(const char *name, struct entry *e) {
    struct stat st;
    if (strncmp(name, "exit-", 5) || !decimal(name + 5, &e->generation)) return 0;
    if (lstat(name, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size >= RECORD_MAX) return 0;
    int fd = open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return 0;
    char expected[64], actual[64];
    int n = snprintf(expected, sizeof expected, "{\"generation\":%llu,",
                     (unsigned long long)e->generation);
    int match = read(fd, actual, n) == n && !memcmp(actual, expected, n);
    close(fd);
    e->size = st.st_size;
    return match;
}

// Keep the longest run of newest archives within both limits. Entries newer
// than the checkpoint are inconsistent state, left for the exclusive link
// to reject rather than erased. The current archive is thus always first.
static void prune(uint64_t current) {
    DIR *dir = opendir(".");
    REQUIRE(dir);
    struct entry *entries = NULL;
    size_t count = 0, capacity = 0, keep = 0;
    for (;;) {
        errno = 0;
        struct dirent *d = readdir(dir);
        if (!d) {
            REQUIRE(errno == 0);
            break;
        }
        struct entry e;
        if (!archived(d->d_name, &e) || e.generation > current) continue;
        if (count == capacity) {
            capacity = capacity ? capacity * 2 : 64;
            entries = reallocarray(entries, capacity, sizeof *entries);
            REQUIRE(entries);
        }
        entries[count++] = e;
    }
    closedir(dir);
    if (count) qsort(entries, count, sizeof *entries, newest_first);
    for (uint64_t bytes = 0; keep < count && keep < history_count; ++keep) {
        bytes += entries[keep].size;
        if (bytes > history_bytes) break;
    }
    // Remove oldest first so an interrupted sweep leaves no gap. The next
    // archive call, including terminal replay, finishes it.
    for (size_t i = count; i > keep; --i) {
        char name[64];
        snprintf(name, sizeof name, "exit-%llu", (unsigned long long)entries[i-1].generation);
        discard(name, 0);
    }
    if (count > keep) sync_slot();
    free(entries);
}

void bkd_archive(uint64_t generation) {
    char name[64];
    snprintf(name, sizeof name, "exit-%llu", (unsigned long long)generation);
    // Keep history independent of both mutable paths. Never overwrite an
    // existing generation even if the recovered cursor is inconsistent.
    int source = open("checkpoint", O_RDONLY | O_NOFOLLOW);
    CHECK(source);
    char record[RECORD_MAX];
    ssize_t count = read(source, record, sizeof record);
    REQUIRE(count > 0 && (size_t)count < sizeof record);
    close(source);
    int tmp = open("pending", O_WRONLY | O_CREAT | O_EXCL, 0600);
    CHECK(tmp);
    REQUIRE(write(tmp, record, count) == count);
    CHECK(fsync(tmp));
    CHECK(close(tmp));
    if (link("pending", name) < 0) {
        // Recovery can repeat the archive step after its directory sync.
        REQUIRE(errno == EEXIST);
        int a = open(name, O_RDONLY | O_NOFOLLOW);
        CHECK(a);
        char old[sizeof record];
        REQUIRE(read(a, old, sizeof old) == count && !memcmp(old, record, count));
        close(a);
    }
    CHECK(unlink("pending"));
    // Make the new archive durable before removing any older one.
    sync_slot();
    prune(generation);
}

// Only the anchor hands out descriptors. A worker never looks up a
// process from the journal's numeric PID alone.
enum { LIVE = 100, READY, STOP };
static pid_t monitor;
static int stop_fd, monitor_fd = -1;

int bkd_monitor_fd(void) { return monitor_fd; }

static struct policy {
    int period, timeout, deadline, startup, ready, unready, dead;
} policy = {50, 2000, 10000, 3, 1, 1, 0};

void bkd_probe_policy(uint64_t period, uint64_t timeout, uint64_t deadline,
                      uint64_t startup, uint64_t ready, uint64_t unready, uint64_t dead) {
    policy = (struct policy){period, timeout, deadline, startup, ready, unready, dead};
}

static int target(int pid, const char *suffix) {
    char path[80];
    snprintf(path, sizeof path, "/proc/%d/%s", pid, suffix);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    CHECK(fd);
    return fd;
}

static void verify(const char *path, const char *expected, size_t n) {
    char buf[256];
    int fd = open(path, O_RDONLY | O_NOFOLLOW);
    CHECK(fd);
    REQUIRE(n < sizeof buf && read(fd, buf, sizeof buf) == (ssize_t)n &&
            !memcmp(buf, expected, n));
    close(fd);
}

// Enter namespaces in a single-threaded helper. PID membership takes
// effect on fork. Execute the image entrypoint again as a readiness probe.
static void enter(int pid, const char *uid, size_t len, const char *marker, size_t size, int create, int connected) {
    int root = target(pid, "root");
    // E owns the routed netns in the parent user namespace. Join that
    // first. A local sandbox owns its netns in the child user namespace.
    if (connected) CHECK(setns(LIVE, CLONE_NEWNET));
    int flags = CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWPID;
    if (!connected) flags |= CLONE_NEWNET;
    CHECK(setns(LIVE, flags));
    CHECK(fchdir(root));
    CHECK(chroot("."));
    CHECK(chdir("/"));
    verify("/uid", uid, len);
    verify("/etc/resolv.conf", resolver, sizeof resolver - 1);
    if (!connected && create && access("/data/marker", F_OK) != 0 && errno == ENOENT) {
        CHECK(chdir("/data"));
        discard("pending", 0);
        save("marker", marker, size, 0600);
        CHECK(chdir("/"));
    }
    verify("/data/marker", marker, size);
    int in[2], out[2];
    CHECK(pipe(in));
    CHECK(pipe(out));
    pid_t child = fork();
    CHECK(child);
    if (!child) {
        CHECK(prctl(PR_SET_PDEATHSIG, SIGKILL));
        REQUIRE(getpid() > 1);
        run_image(in[0], out[1], connected ? connected == 2 : -1);
    }
    close(in[0]);
    close(out[1]);
    send_byte(in[1]);
    send_byte(in[1]);
    close(in[1]);
    REQUIRE(reap(child) == 37);
    char buf[8];
    REQUIRE(read(out[0], buf, sizeof buf) == 6 && !memcmp(buf, "A\nB\nC\n", 6));
    _exit(0);
}

void bkd_adopt(int pid, const char *uid, size_t len, const char *marker, size_t size, int create, int connected) {
    char info[512], match[64];
    int fd = open("/proc/self/fdinfo/100", O_RDONLY);
    CHECK(fd);
    ssize_t n = read(fd, info, sizeof info - 1);
    CHECK(n);
    close(fd);
    info[n] = 0;
    snprintf(match, sizeof match, "\nPid:\t%d\n", pid);
    REQUIRE(strstr(info, match));
    CHECK(syscall(SYS_pidfd_send_signal, LIVE, 0, NULL, 0));
    // F owns the attached worker lifetime. Its protocol requires one
    // successful routed probe before the worker announces readiness.
    if (connected) {
        pid_t helper = fork();
        CHECK(helper);
        if (!helper) enter(pid, uid, len, marker, size, 0, connected);
        REQUIRE(reap(helper) == 0);
        CHECK(syscall(SYS_pidfd_send_signal, LIVE, 0, NULL, 0));
        fprintf(stderr, "worker=%d adopted=%d exec=ABC/37 marker=verified\n", getpid(), pid);
        if (create == 2) {
            REQUIRE(write(STDOUT_FILENO, "0\n", 2) == 2);
            for (;;) pause();
        }
        send_byte(READY);
        close(READY);
        struct pollfd fds[] = {{STOP, POLLIN, 0}, {LIVE, POLLIN, 0}};
        CHECK(poll(fds, 2, -1));
        return;
    }
    struct pollfd watch[] = {{STOP, POLLIN, 0}, {LIVE, POLLIN, 0}};
    int last = -1, started = 0, successes = 0, failures = 0;
    for (;;) {
        pid_t helper = fork();
        CHECK(helper);
        if (!helper) {
            struct itimerval timer = {.it_value = {
                policy.timeout / 1000, (policy.timeout % 1000) * 1000}};
            CHECK(setitimer(ITIMER_REAL, &timer, NULL));
            enter(pid, uid, len, marker, size, create, 0);
        }
        int status;
        REQUIRE(waitpid(helper, &status, 0) == helper);
        int healthy = WIFEXITED(status) && WEXITSTATUS(status) == 0;
        CHECK(poll(watch, 2, 0));
        if (watch[0].revents || watch[1].revents) return;
        if (healthy) create = 0;
        successes = healthy ? (successes < 1000 ? successes + 1 : successes) : 0;
        failures = healthy ? 0 : (failures < 1000 ? failures + 1 : failures);
        if (!started && successes >= policy.startup) {
            started = 1;
            fprintf(stderr, "pid=%d samples=%d\n", pid, successes);
            send_byte(READY);
            close(READY);
        }
        // The original lifetime fixture needs a pre-start attachment
        // notification. Managed workloads suppress readiness until startup.
        if (started || !policy.dead) {
            int ready = successes >= policy.ready ? 1 : failures >= policy.unready ? 0 : last;
            if (ready != last) {
                fprintf(stderr, "worker=%d adopted=%d ready=%d\n", getpid(), pid, ready);
                last = ready;
            }
            if (policy.dead && failures >= policy.dead) {
                fprintf(stderr, "pid=%d liveness failures=%d\n", pid, failures);
                _exit(75);
            }
        }
        // Wait between completed probes, with immediate cancellation on
        // anchor disconnect or pidfd exit. Never overlap namespace helpers.
        CHECK(poll(watch, 2, policy.period));
        if (watch[0].revents || watch[1].revents) return;
    }
}

void bkd_stop(void) {
    if (!monitor) return;
    close(stop_fd);
    REQUIRE(reap(monitor) == 0);
    close(monitor_fd);
    monitor_fd = -1;
    monitor = 0;
}

void bkd_worker(const char *id, size_t len, int mode) {
    REQUIRE(!monitor);
    int stop[2];
    CHECK(pipe2(stop, O_CLOEXEC));
    char request[256];
    REQUIRE(len < sizeof request && !memchr(id, 0, len));
    memcpy(request, id, len);
    request[len] = 0;
    int ready[2];
    CHECK(pipe2(ready, O_CLOEXEC));
    pid_t worker = fork();
    CHECK(worker);
    if (!worker) {
        CHECK(dup2(live, LIVE));
        CHECK(dup2(ready[1], READY));
        CHECK(dup2(stop[0], STOP));
        execl("/proc/self/exe", "worker", "runtime", mode == 1 ? "first" : mode == 2 ? "create" : "resume", request, NULL);
        _exit(127);
    }
    close(stop[0]);
    close(ready[1]);
    struct pollfd startup = {ready[0], POLLIN, 0};
    REQUIRE(poll(&startup, 1, policy.deadline) == 1);
    receive_byte(ready[0]);
    close(ready[0]);
    if (mode == 1) {
        CHECK(kill(worker, SIGKILL));
        int status;
        REQUIRE(waitpid(worker, &status, 0) == worker && WIFSIGNALED(status) &&
                WTERMSIG(status) == SIGKILL);
        fprintf(stderr, "worker=%d reaped SIGKILL\n", worker);
        close(stop[1]);
    } else {
        monitor = worker;
        monitor_fd = syscall(SYS_pidfd_open, monitor, 0);
        CHECK(monitor_fd);
        stop_fd = stop[1];
        send_byte(input[1]);
    }
    int status;
    REQUIRE(waitpid(probe, &status, WNOHANG) == 0);
}

#include <sys/socket.h>
#include <poll.h>

int bkd_network_watch(void);

// Only the anchor holds the gates. F passes the live handle to each
// credential-checked worker. Closing the control socket requests drain.
void bkd_offer(void) {
    char token = 'P';
    struct iovec data = {&token, 1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } buf = {0};
    struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1,
                         .msg_control = buf.bytes, .msg_controllen = sizeof buf.bytes};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof live);
    memcpy(CMSG_DATA(c), &live, sizeof live);
    REQUIRE(sendmsg(STDOUT_FILENO, &msg, MSG_NOSIGNAL) == 1);
}

int bkd_next(char *out, size_t cap) {
    alarm(0);
    struct pollfd fds[] = {{STDOUT_FILENO, POLLIN, 0}, {live, POLLIN, 0},
                           {bkd_network_watch(), POLLIN, 0}};
    int rc;
    do { rc = poll(fds, 3, -1); } while (rc < 0 && errno == EINTR);
    alarm(30);
    REQUIRE(rc > 0 && fds[0].revents && !fds[1].revents && !fds[2].revents);
    ssize_t n = recv(STDOUT_FILENO, out, cap, MSG_TRUNC);
    REQUIRE(n >= 0 && (size_t)n < cap);
    return n;
}

void bkd_ack(void) {
    // A server restart may close the request path during teardown.
    (void)send(STDOUT_FILENO, "K", 1, MSG_NOSIGNAL);
}

// A private, disposable slot. Never sweep the installed workload directory.
static char scratch[] = ".preflight-XXXXXX";
static int parent_dir;
void bkd_preflight_begin(void) {
    parent_dir = open(".", O_DIRECTORY | O_CLOEXEC);
    CHECK(parent_dir);
    REQUIRE(mkdtemp(scratch));
    CHECK(chdir(scratch));
}

void bkd_preflight_check(int pid) {
    const char *names[] = {"user", "pid", "mnt", "net"};
    for (size_t i = 0; i < sizeof names / sizeof *names; i++) {
        char path[80];
        struct stat host, child;
        snprintf(path, sizeof path, "/proc/self/ns/%s", names[i]);
        CHECK(stat(path, &host));
        snprintf(path, sizeof path, "/proc/%d/ns/%s", pid, names[i]);
        CHECK(stat(path, &child));
        REQUIRE(host.st_ino != child.st_ino);
    }
}

void bkd_preflight_end(void) {
    CHECK(unlink("claim/marker"));
    CHECK(rmdir("claim"));
    CHECK(unlink("exit-1"));
    CHECK(unlink("journal"));
    CHECK(unlink("checkpoint"));
    CHECK(unlink(DIGEST));
    CHECK(fchdir(parent_dir));
    CHECK(close(parent_dir));
    CHECK(rmdir(scratch));
}

// A short-lived client owns the second veth. The image is shared, but the
// workload's bind mount only exists in the workload's mount namespace.
static int gate[2];

static int peer_main(void *unused) {
    (void)unused;
    close(gate[1]);
    CHECK(prctl(PR_SET_PDEATHSIG, SIGKILL));
    receive_byte(gate[0]);
    REQUIRE(getpid() == 1 && !getuid());
    CHECK(mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL));
    // The client gets a read-only view of the image without the projected settings.
    CHECK(mount("root/data", "root/config", NULL, MS_BIND, NULL));
    CHECK(mount("root", "root", NULL, MS_BIND | MS_REC, NULL));
    CHECK(mount(NULL, "root", NULL, MS_REMOUNT | MS_BIND | MS_RDONLY, NULL));
    CHECK(mount(NULL, "root/config", NULL, MS_REMOUNT | MS_BIND | MS_RDONLY, NULL));
    CHECK(chroot("root"));
    CHECK(chdir("/"));
    CHECK(close_range(3, ~0U, 0));
    CHECK(dup2(2, 1));
    execle("/probe", "/probe", "network", NULL, (char *const[]){NULL});
    return 1;
}

int bkd_peer_start(void) {
    CHECK(pipe2(gate, O_CLOEXEC));
    int child = new_sandbox(peer_main);
    close(gate[0]);
    return child;
}

int bkd_peer_finish(int child) {
    send_byte(gate[1]);
    close(gate[1]);
    return reap(child) == 0;
}

void bkd_output(const char *msg, size_t n) {
    (void)send(STDOUT_FILENO, msg, n, MSG_NOSIGNAL);
}

// The anchor owns the pidfd. Only the fixed, noninteractive probe command
// is accepted. Never execute command text supplied by a remote caller.
void bkd_inspect(void) {
    int out[2];
    CHECK(pipe2(out, O_CLOEXEC));
    pid_t helper = fork();
    CHECK(helper);
    if (!helper) {
        alarm(3);
        int root = target(probe, "root");
        CHECK(setns(live, CLONE_NEWNET));
        CHECK(setns(live, CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWPID));
        CHECK(fchdir(root));
        CHECK(chroot("."));
        CHECK(chdir("/"));
        pid_t child = fork();
        CHECK(child);
        if (!child) {
            CHECK(prctl(PR_SET_PDEATHSIG, SIGKILL));
            CHECK(dup2(out[1], 1));
            CHECK(close_range(3, ~0U, 0));
            execle("/probe", "/probe", "inspect", NULL, (char *const[]){NULL});
            _exit(127);
        }
        _exit(reap(child));
    }
    close(out[1]);
    int status;
    char buf[256];
    ssize_t n = 0;
    if (waitpid(helper, &status, 0) == helper && status == 0)
        n = read(out[0], buf, sizeof buf);
    close(out[0]);
    bkd_output(buf, n > 0 && n < (ssize_t)sizeof buf ? (size_t)n : 0);
}
