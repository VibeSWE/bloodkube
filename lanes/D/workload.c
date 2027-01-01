#define _GNU_SOURCE
#include <errno.h>
#include <err.h>
#include <fcntl.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>
#include "oci.h"
#include "stream.h"

#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
extern void bkd_map(pid_t pid);

// One instance per managed slot. The anchor alone owns stream files.
static struct workload {
    pid_t pid;
    int live, gate[2], handshake[2], output[2][2];
    char *layout, *config;
} app;
static char stack[2 * 1024 * 1024] __attribute__((aligned(16)));

static char *copy_arg(const char *data, size_t n) {
    if (memchr(data, 0, n)) errx(1, "embedded NUL");
    char *arg = strndup(data, n);
    if (!arg) err(1, "strndup");
    return arg;
}

// FD 3 closes atomically on successful exec. Report libc exit failures
// after preparation separately from legitimate application exit codes.
static void exec_failed(void) {
    if (write(3, "E", 1) < 0) _exit(126);
}

static int sandbox(void *unused) {
    (void)unused;
    close(app.gate[1]);
    CHECK(prctl(PR_SET_PDEATHSIG, SIGKILL));
    char go;
    if (read(app.gate[0], &go, 1) != 1 || getpid() != 1 || getuid() != 0) _exit(126);
    CHECK(mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL));
    // Unpacked files never persist or share the anchor's mount namespace.
    CHECK(mount("tmpfs", "root", "tmpfs", MS_NOSUID | MS_NODEV, "mode=0700"));
    CHECK(chdir("root"));
    CHECK(mkdir("root", 0700));
    int nullfd = open("/dev/null", O_RDWR | O_CLOEXEC);
    CHECK(nullfd);
    CHECK(dup2(nullfd, 0));
    CHECK(dup2(nullfd, 1));
    if (oci_prepare(app.layout, app.config)) _exit(126);
    if (mkdir("root/data", 0700) < 0 && errno != EEXIST) err(1, "volume path");
    struct stat st;
    CHECK(lstat("root/data", &st));
    if (!S_ISDIR(st.st_mode)) errx(1, "invalid volume path");
    CHECK(mount("../claim", "root/data", NULL, MS_BIND, NULL));
    CHECK(chroot("root"));
    CHECK(chdir("/"));
    CHECK(dup2(app.output[0][1], 1));
    CHECK(dup2(app.output[1][1], 2));
    CHECK(dup3(app.handshake[1], 3, O_CLOEXEC));
    CHECK(close_range(4, ~0U, 0));
    if (atexit(exec_failed) || write(3, "P", 1) != 1) _exit(126);
    oci_exec();
    exec_failed();
    _exit(126);
}

int bkd_image_start(const char *layout, size_t n, const char *config, size_t len,
                    uint64_t generation, uint64_t bytes, uint64_t segments) {
    if (app.pid) errx(1, "workload already active");
    app.layout = copy_arg(layout, n);
    app.config = copy_arg(config, len);
    CHECK(mkdir("root", 0700));
    CHECK(pipe2(app.gate, O_CLOEXEC));
    CHECK(pipe2(app.handshake, O_CLOEXEC));
    for (int i = 0; i < 2; ++i) CHECK(pipe2(app.output[i], O_CLOEXEC));
    app.pid = clone(sandbox, stack + sizeof stack, CLONE_NEWUSER | CLONE_NEWPID |
                    CLONE_NEWNS | CLONE_NEWNET | SIGCHLD, NULL);
    CHECK(app.pid);
    free(app.layout);
    free(app.config);
    close(app.gate[0]);
    close(app.handshake[1]);
    for (int i = 0; i < 2; ++i) close(app.output[i][1]);
    bkd_map(app.pid);
    app.live = syscall(SYS_pidfd_open, app.pid, 0);
    CHECK(app.live);
    CHECK(write(app.gate[1], "g", 1));
    close(app.gate[1]);
    char status;
    int ok = read(app.handshake[0], &status, 1) == 1 && status == 'P' &&
             read(app.handshake[0], &status, 1) == 0;
    close(app.handshake[0]);
    if (!ok) {
        CHECK(waitpid(app.pid, NULL, 0));
        for (int i = 0; i < 2; ++i) close(app.output[i][0]);
        close(app.live);
        app.pid = 0;
        CHECK(rmdir("root"));
        return 0;
    }
    stream_open(generation, bytes, segments);
    return app.pid;
}

// Service both pipes even while idle between manager commands. Reading a
// single chunk per ready fd keeps a busy channel from starving its peer.
static int pump(int commands) {
    struct pollfd fds[4] = {{commands ? 0 : -1, POLLIN, 0}, {app.live, POLLIN, 0},
                            {app.output[0][0], POLLIN, 0}, {app.output[1][0], POLLIN, 0}};
    CHECK(poll(fds, 4, -1));
    for (int i = 0; i < 2; ++i) {
        if (!fds[i+2].revents) continue;
        char data[16384];
        ssize_t n = read(fds[i+2].fd, data, sizeof data);
        CHECK(n);
        if (n) stream_write(i+1, data, (size_t)n);
        else {
            close(fds[i+2].fd);
            app.output[i][0] = -1;
        }
    }
    if (fds[1].revents && app.output[0][0] < 0 && app.output[1][0] < 0) return -1;
    return fds[0].revents != 0;
}

int bkd_image_wait(void) {
    if (!app.pid) return 0;
    int event;
    do event = pump(1); while (!event);
    return event < 0;
}

int bkd_image_finish(int stop) {
    if (!app.pid) errx(1, "no active workload");
    if (stop && syscall(SYS_pidfd_send_signal, app.live, SIGKILL, NULL, 0) < 0 &&
        errno != ESRCH) err(1, "stop workload");
    while (pump(0) >= 0) {}
    int status;
    CHECK(waitpid(app.pid, &status, 0));
    close(app.live);
    app.pid = 0;
    stream_close();
    CHECK(rmdir("root"));
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

void bkd_image_logs(uint64_t generation, int follow) {
    stream_replay(generation, follow);
}
