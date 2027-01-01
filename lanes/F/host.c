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
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>

#include <sys/socket.h>

// The supervisor owns the control socket. The anchor owns the sandbox,
// pipes, journal and E process, and passes only a pidfd back to F.
static pid_t anchor;
static int control = -1, sandbox = -1, lease = -1;

// This socket belongs to the supervisor, so replacing a server need not
// replace a sandbox. The new server relists and reasserts its desired UID.
enum { SERVER_LINK = 101 };
static int dynamic, bridge = -1, routed;
static char bound[32], binding_revision[24], config[49];

static int test_link;

// Every wait is bounded, and each limit outlasts the ones beneath it.
// READY exceeds the probe's own 15 second alarm, so a slow probe (one lost
// DNS reply costs glibc 5 seconds) ends in a verdict rather than a guess.
// SYNC covers a worker restart already under way, then a whole command.
// A command or restart followed by shutdown fits the unit's 45 seconds.
enum { READY_MS = 18000, SANDBOX_MS = 15000, DRAIN_MS = 15000, REPLY_MS = 20000,
       QUERY_MS = 5000, COMMAND_MS = 25000, SYNC_MS = 45000 };
static int64_t command_end;

static int64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

// Steps of one command share its deadline.
static int64_t deadline(int ms) {
    int64_t end = now_ms() + ms;
    return command_end && command_end < end ? command_end : end;
}

// Returns the ready events, or zero once the deadline has passed.
static int await(int fd, int64_t end) {
    struct pollfd p = {fd, POLLIN, 0};
    for (;;) {
        int64_t left = end - now_ms();
        int rc = poll(&p, 1, left > 0 ? (int)left : 0);
        if (rc > 0) return p.revents;
        if (!rc || errno != EINTR) return 0;
    }
}

// Replies arrive in order, one per request. A query that timed out is still
// owed its reply, which must not be taken for the answer to a later request.
// Each process requests on one socket: the supervisor on control, the server
// on SERVER_LINK.
static int owed;

static int discard(int fd, int events) {
    char byte;
    if (!owed || !(events & POLLIN)) return 0;
    ssize_t n = recv(fd, &byte, 1, MSG_DONTWAIT | MSG_TRUNC);
    // An empty reply is legal. With a hangup it means the peer is gone.
    if (n < 0 || (!n && (events & POLLHUP))) return 0;
    --owed;
    return 1;
}

static ssize_t request(int fd, const char *msg, size_t n, char *out, size_t cap, int ms) {
    int64_t end = deadline(ms);
    if (send(fd, msg, n, MSG_NOSIGNAL) != (ssize_t)n) return -1;
    for (;;) {
        int events = await(fd, end);
        if (!events) { ++owed; return -1; }
        if (!owed) return recv(fd, out, cap, MSG_TRUNC);
        if (!discard(fd, events)) return -1;
    }
}

int fh_enable(int enable_test_link) {
    test_link = enable_test_link;
    if (mkdir("workload", 0700) && errno != EEXIST) return 0;
    dynamic = 1;
    return 1;
}

int fh_linked(void) {
    int type;
    socklen_t len = sizeof type;
    return !getsockopt(SERVER_LINK, SOL_SOCKET, SO_TYPE, &type, &len) && type == SOCK_SEQPACKET;
}

static int exchange(int fd, const char *bytes, size_t n, int ms) {
    char answer;
    return request(fd, bytes, n, &answer, 1, ms) == 1 && answer == 'K';
}

int fh_sync(const char *bytes, size_t n) {
    return n > 0 && n < 4096 && exchange(SERVER_LINK, bytes, n, SYNC_MS);
}

static int query(int fd, const char *msg, size_t n, char *out, size_t cap) {
    ssize_t got = request(fd, msg, n, out, cap, QUERY_MS);
    return got > 0 && (size_t)got <= cap ? (int)got : -1;
}

int fh_query(const char *msg, size_t n, char *out, size_t cap) {
    return query(SERVER_LINK, msg, n, out, cap);
}

static int receive_sandbox(void) {
    if (!await(control, deadline(SANDBOX_MS))) return -1;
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
    owed = 0;
    if (!anchor) return 1;
    int status;
    // The anchor syncs its final journal and archive here.
    for (int64_t end = deadline(DRAIN_MS); now_ms() < end;) {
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
        // Keep the node data plane off the guest management interface.
        if ((test_link || config[0]) && unshare(CLONE_NEWNET)) _exit(70);
        if (dynamic)
            execl("/proc/self/exe", "bk", "runtime", "bound", bound, binding_revision, config, NULL);
        else execl("/proc/self/exe", "bk", "runtime", "anchor", NULL);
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
int fh_attach(const char *uid, size_t n, int route) {
    if (lease < 0 || fcntl(100, F_GETFD) < 0 || !workload_dir() ||
        fcntl(lease, F_SETFD, 0) < 0) return 0;
    if (n) {
        if (n >= sizeof bound) return 0;
        memcpy(bound, uid, n);
        bound[n] = 0;
        execl("/proc/self/exe", "bk", "runtime", "adopt", bound, route ? "service" : "direct", NULL);
    } else execl("/proc/self/exe", "bk", "runtime", "attach", NULL);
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
    if (server && bridge >= 0) { close(bridge); bridge = -1; }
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
    int channel[2] = {-1, -1};
    if (dynamic && server && socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, channel)) {
        close(p[0]); close(p[1]); return -1;
    }
    pid_t owner = getpid(), pid = fork();
    if (pid == 0) {
        close(p[0]);
        if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() != owner ||
            dup2(p[1], STDOUT_FILENO) < 0) _exit(70);
        close(p[1]);
        if (channel[1] >= 0 && dup2(channel[1], SERVER_LINK) < 0) _exit(70);
        if (!server && sandbox >= 0) {
            if (dup2(sandbox, 100) < 0) _exit(70);
            if (dynamic) execl("/proc/self/exe", "bk", "service", "worker", "bound",
                               bound, routed ? "service" : "direct", NULL);
            else execl("/proc/self/exe", "bk", "service", "worker", "managed", NULL);
            _exit(70);
        }
        if (server && test_link) {
            execl("/proc/self/exe", "bk", "service", "server", "--test-link", NULL);
            _exit(70);
        }
        execl("/proc/self/exe", "bk", "service", server ? "server" : "worker", NULL);
        _exit(70);
    }
    close(p[1]);
    if (channel[1] >= 0) {
        close(channel[1]);
        bridge = channel[0];
    }
    if (pid < 0) { close(p[0]); return -1; }
    children[server] = pid;
    // A child that fails closes the pipe, so only a slow one waits this long.
    char buf[16] = {0};
    int n = await(p[0], deadline(READY_MS)) ? read(p[0], buf, sizeof(buf)-1) : -1;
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

// Commands are serialized with service restarts. P waits for D readiness,
// network commands wait for E, W waits for the authenticated worker probe.
static int reconcile_command(char *msg) {
    if (!strcmp(msg, "stop")) {
        if (!bound[0]) return 1;
        fh_stop(0);
        if (!drain_anchor()) return 0;
        bound[0] = 0;
        return fh_start(0) == 0;
    }
    if (!strncmp(msg, "prepare ", 8)) {
        char uid[32], revision[24], message[49] = {0}, tail;
        int fields = sscanf(msg+8, "%31s %23[0-9] %48[A-Za-z0-9_-]%c", uid, revision, message, &tail);
        if ((fields != 2 && fields != 3) ||
            uid[0] != 'u' || !uid[1] || strspn(uid+1, "0123456789") != strlen(uid+1)) return 0;
        if (!strcmp(bound, uid)) return sandbox >= 0;
        fh_stop(0);
        if (!drain_anchor()) return 0;
        strcpy(bound, uid);
        strcpy(binding_revision, revision);
        strcpy(config, message);
        return fh_anchor(1);
    }
    if (sandbox < 0) return 0;
    if (!strncmp(msg, "service ", 8) || !strncmp(msg, "endpoint ", 9))
        return exchange(control, msg, strlen(msg), REPLY_MS);
    if (strcmp(msg, "direct") && strcmp(msg, "routed")) return 0;
    int via_service = !strcmp(msg, "routed");
    if (children[0] && routed == via_service) return 1;
    fh_stop(0);
    routed = via_service;
    return fh_start(0) == 0;
}

// stdin: s/w restart a service, q or EOF drains the group.
int fh_event(void) {
    for (;;) {
        for (int i = 0; i < 2; ++i) {
            if (children[i] && waitpid(children[i], NULL, WNOHANG) == children[i]) {
                children[i] = 0;
                return i + 2;
            }
        }
        struct pollfd fds[] = {{0, POLLIN, 0}, {control, POLLIN, 0}, {sandbox, POLLIN, 0}, {bridge, POLLIN, 0}};
        int rc = poll(fds, 4, 100);
        if (rc > 0 && !fds[2].revents && discard(control, fds[1].revents)) continue;
        if (rc > 0 && (fds[1].revents || fds[2].revents)) return -2;
        if (rc < 0 && errno != EINTR) return -2;
        if (rc > 0 && fds[3].revents) {
            char msg[4096];
            ssize_t n = recv(bridge, msg, sizeof msg, MSG_TRUNC);
            if (n <= 0) { close(bridge); bridge = -1; continue; }
            if ((size_t)n >= sizeof msg) return -2;
            msg[n] = 0;
            if (!strncmp(msg, "query ", 6)) {
                char result[256], *uid = strchr(msg+6, ' ');
                if (uid) *uid++ = 0;
                const char *op = msg+6;
                int got = uid && sandbox >= 0 && !strcmp(uid, bound) &&
                    (!strcmp(op, "inspect") || !strcmp(op, "logs"))
                    ? query(control, op, strlen(op), result, sizeof result) : -1;
                (void)send(bridge, result, got > 0 ? (size_t)got : 0, MSG_NOSIGNAL);
                continue;
            }
            command_end = now_ms() + COMMAND_MS;
            int done = reconcile_command(msg);
            command_end = 0;
            if (!done) return -2;
            (void)send(bridge, "K", 1, MSG_NOSIGNAL);
            continue;
        }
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

// A local slot requires an authenticated worker lease and room for the
// private claim. Check without changing a user-supplied path.
int fh_feasible(void) {
    if (fh_running(0) != 1) return 0;
    int dir = open("workload", O_DIRECTORY | O_NOFOLLOW | O_RDONLY | O_CLOEXEC);
    if (dir < 0) return 0;
    struct stat st;
    int ok = !fstat(dir, &st) && st.st_uid == geteuid() && !(st.st_mode & 077)
        && !faccessat(dir, ".", W_OK | X_OK, 0);
    int claim = openat(dir, "claim", O_DIRECTORY | O_NOFOLLOW | O_RDONLY | O_CLOEXEC);
    if (claim >= 0) {
        ok = ok && !fstat(claim, &st) && st.st_uid == geteuid() && !(st.st_mode & 077)
            && !faccessat(claim, ".", W_OK | X_OK, 0);
        close(claim);
    } else if (errno != ENOENT) ok = 0;
    close(dir);
    return ok;
}

// The packaged local volume is retained across claim and Pod deletion.
int fh_provision(void) {
    if (!fh_feasible()) return 0;
    int dir = open("workload", O_DIRECTORY | O_NOFOLLOW | O_RDONLY | O_CLOEXEC);
    if (dir < 0) return 0;
    int ok = !mkdirat(dir, "claim", 0700) || errno == EEXIST;
    close(dir);
    return ok && fh_feasible();
}
