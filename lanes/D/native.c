#define _GNU_SOURCE
#include <err.h>
#include <errno.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <poll.h>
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
    discard("root/data", AT_REMOVEDIR);
    close(dir);
    discard("root", AT_REMOVEDIR);
}

int bkd_init(void) {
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

void bkd_setup(void) {
    bkd_collect();
    save(DIGEST, image, sizeof image, 0400);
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

static void mapping(const char *name, const char *value) {
    char path[80];
    snprintf(path, sizeof path, "/proc/%d/%s", probe, name);
    int fd = open(path, O_WRONLY);
    CHECK(fd);
    REQUIRE(write(fd, value, strlen(value)) == (ssize_t)strlen(value));
    CHECK(close(fd));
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
    CHECK(chroot("root"));
    CHECK(chdir("/"));
    run_image(input[0], output[1], bkd_connected() ? 0 : -1);
    return 1;
}

int bkd_start(void) {
    CHECK(pipe2(input, O_CLOEXEC));
    CHECK(pipe2(output, O_CLOEXEC));
    int flags = CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNS | SIGCHLD;
    int node = -1;
    if (bkd_connected()) {
        // E only manages netns owned by the disposable node user namespace.
        // The gated child inherits that netns before entering its own userns.
        node = open("/proc/self/ns/net", O_RDONLY | O_CLOEXEC);
        CHECK(node);
        CHECK(unshare(CLONE_NEWNET));
    } else flags |= CLONE_NEWNET;
    probe = clone(launch, stack + sizeof stack, flags, NULL);
    if (node >= 0) {
        CHECK(setns(node, CLONE_NEWNET));
        close(node);
    }
    CHECK(probe);
    close(input[0]);
    close(output[1]);
    char value[64];
    mapping("setgroups", "deny");
    snprintf(value, sizeof value, "0 %u 1", getuid());
    mapping("uid_map", value);
    snprintf(value, sizeof value, "0 %u 1", getgid());
    mapping("gid_map", value);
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

void bkd_archive(uint64_t generation) {
    char name[64];
    snprintf(name, sizeof name, "exit-%llu", (unsigned long long)generation);
    // Keep history independent of both mutable paths. Never overwrite an
    // existing generation even if the recovered cursor is inconsistent.
    int source = open("checkpoint", O_RDONLY | O_NOFOLLOW);
    CHECK(source);
    char record[4096];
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
    int fd = open(".", O_DIRECTORY);
    CHECK(fd);
    CHECK(fsync(fd));
    close(fd);
}

// Only the anchor hands out descriptors. A worker never looks up a
// process from the journal's numeric PID alone.
enum { LIVE = 100, READY, STOP };
static pid_t monitor;
static int stop_fd;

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
    int last = -1, samples = 0;
    for (;;) {
        pid_t helper = fork();
        CHECK(helper);
        if (!helper) {
            alarm(2);
            enter(pid, uid, len, marker, size, create, 0);
        }
        int status;
        REQUIRE(waitpid(helper, &status, 0) == helper);
        int healthy = WIFEXITED(status) && WEXITSTATUS(status) == 0;
        CHECK(poll(watch, 2, 0));
        if (watch[0].revents || watch[1].revents) return;
        if (healthy != last) {
            fprintf(stderr, "worker=%d adopted=%d ready=%d\n", getpid(), pid, healthy);
            last = healthy;
        }
        if (healthy) create = 0;
        if (samples < 3) {
            samples = healthy ? samples + 1 : 0;
            if (samples == 3) {
                fprintf(stderr, "pid=%d samples=3\n", pid);
                send_byte(READY);
                close(READY);
            }
        }
        // Wait between completed probes, with immediate cancellation on
        // anchor disconnect or pidfd exit. Never overlap namespace helpers.
        CHECK(poll(watch, 2, 50));
        if (watch[0].revents || watch[1].revents) return;
    }
}

void bkd_stop(void) {
    if (!monitor) return;
    close(stop_fd);
    REQUIRE(reap(monitor) == 0);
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
    REQUIRE(poll(&startup, 1, 10000) == 1);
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
