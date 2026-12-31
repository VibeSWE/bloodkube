#define _GNU_SOURCE
#include <err.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "image.h"

// Single-anchor fixture. All pipes are private and close on worker exec.
#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
static int input[2], output[2];
static pid_t probe;
static char stack[1024 * 1024] __attribute__((aligned(16)));

static void put(int fd, const void *p, size_t n) {
    if (write(fd, p, n) != (ssize_t)n) err(1, "write");
}

static void set_file(int dir, const char *name, const char *value) {
    int fd = openat(dir, name, O_WRONLY | O_CLOEXEC);
    CHECK(fd);
    put(fd, value, strlen(value));
    CHECK(close(fd));
}

static void expect(int dir, const char *name, const char *value) {
    char buf[128];
    int fd = openat(dir, name, O_RDONLY | O_CLOEXEC);
    CHECK(fd);
    ssize_t n = read(fd, buf, sizeof buf);
    CHECK(n);
    if (n != (ssize_t)strlen(value) || memcmp(buf, value, n))
        errx(1, "%s expected '%s', got '%.*s'", name, value, (int)n, buf);
    CHECK(close(fd));
}

static int launch(void *unused) {
    char go;
    close(input[1]);
    close(output[0]);
    if (read(input[0], &go, 1) != 1) _exit(100);
    if (getpid() != 1 || getuid() != 0) _exit(101);
    CHECK(mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL));
    CHECK(chroot("root"));
    CHECK(chdir("/"));
    CHECK(dup2(input[0], 0));
    CHECK(dup2(output[1], 1));
    CHECK(close_range(3, ~0U, 0));
    execle("/probe", "/probe", NULL, (char *const[]){NULL});
    err(1, "exec /probe");
}

int s2_start(void) {
    alarm(15);
    CHECK(mkdir("root", 0700));
    int fd = open("root/probe", O_CREAT | O_EXCL | O_WRONLY, 0700);
    CHECK(fd);
    put(fd, image + OFFSET, LENGTH);
    CHECK(close(fd));
    CHECK(pipe2(input, O_CLOEXEC));
    CHECK(pipe2(output, O_CLOEXEC));
    probe = clone(launch, stack + sizeof stack,
                  CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWPID | SIGCHLD, NULL);
    CHECK(probe);
    close(input[0]);
    close(output[1]);
    char path[64], value[64];
    snprintf(path, sizeof path, "/proc/%d", probe);
    int proc = open(path, O_DIRECTORY | O_CLOEXEC);
    CHECK(proc);
    set_file(proc, "setgroups", "deny");
    snprintf(value, sizeof value, "0 %u 1", getuid());
    set_file(proc, "uid_map", value);
    snprintf(value, sizeof value, "0 %u 1", getgid());
    set_file(proc, "gid_map", value);
    close(proc);

    // Only an explicitly supplied, already budgeted disposable v2 leaf.
    const char *leaf = getenv("S2_TEST_LEAF");
    if (leaf) {
        if (strncmp(leaf, "/sys/fs/cgroup/", 15)) errx(1, "expected cgroup2 path");
        int dir = open(leaf, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        CHECK(dir);
        expect(dir, "cgroup.type", "domain\n");
        expect(dir, "pids.max", "1\n");
        expect(dir, "cgroup.procs", "");
        snprintf(value, sizeof value, "%d\n", probe);
        set_file(dir, "cgroup.procs", value);
        expect(dir, "cgroup.procs", value);
        expect(dir, "pids.current", "1\n");
        fprintf(stderr, "budget verified: pid=%d pids.current=1 pids.max=1\n", probe);
        close(dir);
    } else {
        fprintf(stderr, "BLOCKED budget: S2_TEST_LEAF unset\n");
    }
    fprintf(stderr, "anchor=%d probe=%d %s\n", getpid(), probe, DIGEST);
    return probe;
}

unsigned char s2_next(void) {
    char line[2];
    put(input[1], "g", 1);
    if (read(output[0], line, 2) != 2 || line[1] != '\n') errx(1, "missing record");
    int status;
    if (line[0] != 'C' && waitpid(probe, &status, WNOHANG) != 0)
        errx(1, "probe lost");
    fprintf(stderr, "probe=%d stdout=%c\n", probe, line[0]);
    return line[0];
}

int s2_finish(void) {
    int status;
    char extra;
    if (waitpid(probe, &status, 0) != probe || !WIFEXITED(status) ||
        read(output[0], &extra, 1) != 0) errx(1, "bad exit or trailing stdout");
    close(input[1]);
    close(output[0]);
    const char *leaf = getenv("S2_TEST_LEAF");
    if (leaf) {
        int dir = open(leaf, O_DIRECTORY | O_CLOEXEC);
        CHECK(dir);
        expect(dir, "cgroup.procs", "");
        close(dir);
    }
    CHECK(unlink("root/probe"));
    CHECK(rmdir("root"));
    fprintf(stderr, "reaped probe=%d status=%d\n", probe, WEXITSTATUS(status));
    return WEXITSTATUS(status);
}

void s2_park(void) {
    alarm(10);
    for (;;) pause();
}

// Re-exec a fresh Blood reader. The first reader parks after its reply.
void s2_worker(const char *attempt, size_t len, int interrupt,
               const char *expected, size_t size) {
    int reply[2], status;
    CHECK(pipe2(reply, O_CLOEXEC));
    char arg[64];
    if (len >= sizeof arg) errx(1, "attempt too long");
    memcpy(arg, attempt, len);
    arg[len] = 0;
    pid_t worker = fork();
    CHECK(worker);
    if (!worker) {
        CHECK(dup2(reply[1], 1));
        execl("/proc/self/exe", "s2", arg, interrupt ? "park" : "read", NULL);
        _exit(127);
    }
    close(reply[1]);
    char buf[512];
    if (size > sizeof buf || read(reply[0], buf, sizeof buf) != (ssize_t)size ||
        memcmp(buf, expected, size)) errx(1, "worker reply mismatch");
    fprintf(stderr, "worker=%d request=%s reply=%.*s\n", worker, arg, (int)size, buf);
    if (interrupt) CHECK(kill(worker, SIGKILL));
    CHECK(waitpid(worker, &status, 0));
    if (interrupt ? (!WIFSIGNALED(status) || WTERMSIG(status) != SIGKILL)
                  : (!WIFEXITED(status) || WEXITSTATUS(status) != 0))
        errx(1, "worker status %d", status);
    if (read(reply[0], buf, 1) != 0) errx(1, "extra worker output");
    close(reply[0]);
    if (interrupt) fprintf(stderr, "worker=%d reaped SIGKILL\n", worker);
}
