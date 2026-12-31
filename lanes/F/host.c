#define _GNU_SOURCE
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

// Lock the private data directory itself. Planning and duplicates create no files.
int fh_lock(int exclusive) {
    umask(077);
    int fd = open(".", O_DIRECTORY | O_CLOEXEC | O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || st.st_uid != geteuid() || (st.st_mode & 077))
        return 0;
    // A committed pair is immutable. Concurrent applies can only compare it.
    if (flock(fd, LOCK_SH | LOCK_NB)) return 0;
    if (!exclusive || !faccessat(fd, "identity", F_OK, 0)) return 1;
    return !flock(fd, LOCK_EX | LOCK_NB);
}

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/wait.h>

#include <sys/socket.h>

// The supervisor owns the control socket. The anchor owns the sandbox,
// pipes, journal and E process, and passes only a pidfd back to F.
static pid_t anchor;
static int control = -1, sandbox = -1, lease = -1;

static int receive_sandbox(void) {
    struct pollfd p = {control, POLLIN, 0};
    if (poll(&p, 1, 8000) <= 0) return -1;
    char token;
    struct iovec data = {&token, 1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } buf;
    struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1,
                         .msg_control = buf.bytes, .msg_controllen = sizeof buf.bytes};
    if (recvmsg(control, &msg, MSG_CMSG_CLOEXEC) != 1 || token != 'P' ||
        (msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC))) return -1;
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c || c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS ||
        c->cmsg_len != CMSG_LEN(sizeof(int))) return -1;
    int fd;
    memcpy(&fd, CMSG_DATA(c), sizeof fd);
    return fd;
}

static int drain_anchor(void) {
    if (sandbox >= 0) close(sandbox);
    if (control >= 0) close(control);
    control = sandbox = -1;
    if (!anchor) return 0;
    int status;
    for (int i = 0; i < 500; ++i) {
        pid_t rc = waitpid(anchor, &status, WNOHANG);
        if (rc == anchor || (rc < 0 && errno == ECHILD)) {
            anchor = 0;
            return rc > 0 && status == 0;
        }
        usleep(10000);
    }
    kill(anchor, SIGKILL);
    while (waitpid(anchor, NULL, 0) < 0 && errno == EINTR) {}
    anchor = 0;
    return 0;
}

static int workload_dir(void) {
    int fd = open("workload", O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || st.st_uid != geteuid() || (st.st_mode & 077)) return 0;
    return fchdir(fd) == 0;
}

int fh_anchor(int start) {
    if (!start) return drain_anchor();
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair)) return 0;
    pid_t pid = fork();
    if (!pid) {
        if (!workload_dir() || dup2(pair[1], STDOUT_FILENO) < 0) _exit(70);
        execl("/proc/self/exe", "bk", "runtime", "anchor", NULL);
        _exit(70);
    }
    close(pair[1]);
    if (pid < 0) { close(pair[0]); return 0; }
    control = pair[0];
    anchor = pid;
    sandbox = receive_sandbox();
    if (sandbox >= 0) return 1;
    drain_anchor();
    return 0;
}

// Preserve the worker lease across the transition from credential check
// to runtime adoption. Neither descriptor is needed by the server.
int fh_attach(void) {
    if (lease < 0 || fcntl(100, F_GETFD) < 0 || !workload_dir() ||
        fcntl(lease, F_SETFD, 0) < 0) return 0;
    execl("/proc/self/exe", "bk", "runtime", "attach", NULL);
    return 0;
}

// Each service holds one immutable journal inode for its lifetime.
int fh_claim(int server) {
    int fd = open(server ? "intent" : "identity", O_RDONLY | O_CLOEXEC);
    if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB)) return 0;
    lease = fd;
    return 1;
}

static pid_t children[2];

void fh_stop(int server) {
    pid_t pid = children[server];
    if (pid > 0) {
        kill(pid, SIGTERM);
        // Bound shutdown even if the child was stopped by a debugger.
        for (int i = 0; i < 50; ++i) {
            int rc = waitpid(pid, NULL, WNOHANG);
            if (rc == pid || (rc < 0 && errno == ECHILD)) {
                children[server] = 0;
                return;
            }
            usleep(10000);
        }
        kill(pid, SIGKILL);
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
        children[server] = 0;
    }
}

// Child reports its port (zero for worker) only after local preflight.
int fh_start(int server) {
    int p[2];
    if (pipe(p)) return -1;
    pid_t owner = getpid(), pid = fork();
    if (pid == 0) {
        close(p[0]);
        if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() != owner ||
            dup2(p[1], STDOUT_FILENO) < 0) _exit(70);
        close(p[1]);
        if (!server && sandbox >= 0) {
            if (dup2(sandbox, 100) < 0) _exit(70);
            execl("/proc/self/exe", "bk", "service", "worker", "managed", NULL);
            _exit(70);
        }
        execl("/proc/self/exe", "bk", "service", server ? "server" : "worker", NULL);
        _exit(70);
    }
    close(p[1]);
    if (pid < 0) { close(p[0]); return -1; }
    children[server] = pid;
    struct pollfd fd = {p[0], POLLIN, 0};
    char buf[16] = {0};
    int n = poll(&fd, 1, 5000) > 0 ? read(p[0], buf, sizeof(buf)-1) : -1;
    close(p[0]);
    if (n < 2 || buf[n-1] != '\n') { fh_stop(server); return -1; }
    char *end;
    long parsed = strtol(buf, &end, 10);
    if (end != buf+n-1 || parsed > 65535 || (server ? parsed < 1 : parsed != 0)) {
        fh_stop(server);
        return -1;
    }
    int port = (int)parsed;
    printf("ready %s %d %d\n", server ? "server" : "worker", pid, port);
    fflush(stdout);
    return port;
}

void fh_idle(void) { for (;;) pause(); }

// stdin: s/w restart a service, q or EOF drains the group.
int fh_event(void) {
    for (;;) {
        for (int i = 0; i < 2; ++i) {
            if (children[i] && waitpid(children[i], NULL, WNOHANG) == children[i]) {
                children[i] = 0;
                return i + 2;
            }
        }
        struct pollfd fds[] = {{0, POLLIN, 0}, {control, POLLIN, 0}, {sandbox, POLLIN, 0}};
        int rc = poll(fds, 3, 100);
        if (rc > 0 && (fds[1].revents || fds[2].revents)) return -2;
        if (rc < 0 && errno != EINTR) return -2;
        if (rc > 0) {
            char c;
            if (read(0, &c, 1) != 1 || c == 'q') return -1;
            if (c == 's') return 1;
            if (c == 'w') return 0;
        }
    }
}

// Probe without acquiring a lasting service lease.
int fh_running(int server) {
    int fd = open(server ? "intent" : "identity", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    int state = !flock(fd, LOCK_SH | LOCK_NB) ? 0 : errno == EWOULDBLOCK ? 1 : -1;
    close(fd);
    return state;
}
