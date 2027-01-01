// Private IPC for one live S3 attempt. The owner is the probe's parent and the
// Pod lock holder. Clients only hold a connection, so losing one is harmless.
#define _GNU_SOURCE
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/prctl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHECK(expr) do { if ((expr) < 0) err(1, "%s", #expr); } while (0)
enum { PAUSE = 60, FINISH = 30, REPLY = 10, TERMINAL = 45, REQUEST_MS = 1000,
       ABANDON = 5, ATTACHED = 16, MESSAGE = 4096, UNRESOLVED = 75, PIDFD = 3 };
static const struct sockaddr_un address = { .sun_family = AF_UNIX, .sun_path = "owner.sock" };
static volatile sig_atomic_t owner, bound;
static int probe = -1, listener = -1, resumed = -1;

// Opt-in standby. Fork before clone so the standby already has both pipes
// and the locked Pod state. Only the active owner reads or writes the pipes.
static int guarded, launch_cut, checkpoint = -1, adopted;
static void expired(int signal);

// Only the s4-guard test command sets cut.
void s3_guard(int32_t cut) {
    guarded = 1;
    launch_cut = cut;
}
int32_t s3_adopted(void) { return adopted; }

// Called with SIGPIPE ignored. EPIPE means the standby is gone. This owner still
// holds the Pod lock and both pipes, so it continues without takeover cover.
static void mark(pid_t pid) {
    if (checkpoint < 0) return;
    ssize_t n;
    do { n = write(checkpoint, &pid, sizeof pid); } while (n < 0 && errno == EINTR);
    if (n == sizeof pid) return;
    if (n >= 0 || errno != EPIPE) err(1, "owner checkpoint");
    close(checkpoint);
    checkpoint = -1;
}

// Called from the staged launcher once the probe is budgeted but still gated.
// The supervisor kills the parked active owner before it can send a byte.
void s3_launched(void) {
    extern void s2_park(void);
    static const char text[] = "launched\n";
    if (!launch_cut) return;
    if (write(1, text, sizeof text - 1) != sizeof text - 1) err(1, "launch barrier");
    s2_park();
}

// SIGKILL and reap everything the dead owner left to this subreaper. Our own
// unreaped children cannot have recycled PIDs. Closing the gate has already told
// the probe to exit, so an unreadable children file only costs the fast path.
static int reap_adopted(void) {
    int reaped = 0;
    char path[64];
    snprintf(path, sizeof path, "/proc/self/task/%d/children", getpid());
    for (;;) {
        FILE *children = fopen(path, "re");
        if (children) {
            int pid;
            while (fscanf(children, "%d", &pid) == 1) kill(pid, SIGKILL);
            fclose(children);
        }
        pid_t done = waitpid(-1, NULL, 0);
        if (done > 0) reaped++;
        else if (errno != EINTR) return reaped;
    }
}

// Called once from the staged S2 launcher before it creates the probe.
int s3_standby(int input[2], int output[2]) {
    if (!guarded) return 0;
    CHECK(prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0));
    int channel[2];
    CHECK(pipe2(channel, O_CLOEXEC));
    // A probe that has not reached exec still holds the write end, so the owner's
    // death alone does not produce EOF. Never wait for a marker.
    int flags = fcntl(channel[0], F_GETFL);
    CHECK(flags);
    CHECK(fcntl(channel[0], F_SETFL, flags | O_NONBLOCK));
    pid_t active = fork();
    CHECK(active);
    if (!active) {
        close(channel[0]);
        checkpoint = channel[1];
        alarm(15);
        return 0;
    }
    alarm(0);
    close(channel[1]);
    close(input[0]);
    close(output[1]);
    int status;
    pid_t done;
    do { done = waitpid(active, &status, 0); } while (done < 0 && errno == EINTR);
    CHECK(done);
    if (WIFEXITED(status) && !WEXITSTATUS(status)) _exit(0);
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : UNRESOLVED;

    // Exactly one PID means the owner published A but never accepted resume.
    // A second marker invalidates takeover before the first irreversible step.
    pid_t marks[2];
    ssize_t n = read(channel[0], marks, sizeof marks);
    close(channel[0]);
    if (WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL &&
        n == sizeof(pid_t) && marks[0] > 1 && waitpid(marks[0], &status, WNOHANG) == 0) {
        adopted = 1;
        fprintf(stderr, "standby=%d adopted probe=%d after owner=%d died\n",
                getpid(), marks[0], active);
        alarm(15);
        return marks[0];
    }
    // No verified pause. Closing the gate lets the fixture exit on EOF. Keep the
    // Pod lock until the probe is reaped, but never beyond the deadline.
    if (signal(SIGALRM, expired) == SIG_ERR) err(1, "SIGALRM");
    alarm(ABANDON);
    close(input[1]);
    close(output[0]);
    int reaped = reap_adopted();
    // These paths are ours while the attempt is unresolved. After an accepted
    // resume with no child left, a later attempt could already own them.
    if (reaped || n != sizeof marks) {
        unlink(address.sun_path);
        unlink("root/probe");
        rmdir("root");
    }
    fprintf(stderr, "standby=%d unresolved owner=%d reaped=%d\n", getpid(), active, reaped);
    _exit(code);
}

// Idempotent and async-signal-safe. The pidfd cannot name a recycled PID.
static void cleanup(void) {
    if (!owner || getpid() != owner) return;
    if (bound) unlink(address.sun_path);
    siginfo_t info;
    syscall(SYS_pidfd_send_signal, probe, SIGKILL, NULL, 0);
    waitid(PIDFD, probe, &info, WEXITED);
    unlink("root/probe");
    rmdir("root");
}

static void expired(int signal) {
    (void)signal;
    static const char text[] = "owner: deadline exceeded\n";
    ssize_t n = write(2, text, sizeof text - 1);
    (void)n;
    cleanup();
    _exit(UNRESOLVED);
}

static int same_user(int fd) {
    struct ucred peer;
    socklen_t size = sizeof peer;
    return !getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &size) && peer.uid == geteuid();
}

// Called with the Pod lock held, so any existing socket belongs to a dead owner.
void s3_owner_listen(int32_t pid) {
    probe = syscall(SYS_pidfd_open, pid, 0);
    CHECK(probe);
    owner = getpid();
    if (atexit(cleanup)) errx(1, "atexit");
    struct sigaction action = { .sa_handler = expired };
    CHECK(sigaction(SIGALRM, &action, NULL));
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR) err(1, "SIGPIPE");
    alarm(PAUSE + FINISH);
    if (unlink(address.sun_path) && errno != ENOENT) err(1, "stale socket");
    listener = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    CHECK(listener);
    mode_t mask = umask(0177);
    CHECK(bind(listener, (const void *)&address, sizeof address));
    umask(mask);
    bound = 1;
    CHECK(listen(listener, ATTACHED));
    mark(pid);
}

static int64_t now_ms(void) {
    struct timespec t;
    CHECK(clock_gettime(CLOCK_MONOTONIC, &t));
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

// One packet: 'a' or 'r' followed by the owner's canonical claim.
static char request(int fd, const char *claim, size_t size) {
    char buf[MESSAGE];
    struct pollfd p = { .fd = fd, .events = POLLIN };
    if (!same_user(fd) || poll(&p, 1, REQUEST_MS) != 1) return 0;
    ssize_t n = recv(fd, buf, sizeof buf, MSG_DONTWAIT | MSG_TRUNC);
    if (n < 1 || (size_t)n > sizeof buf || (size_t)n != size + 1 ||
        memcmp(buf + 1, claim, size)) return 0;
    return buf[0] == 'a' || buf[0] == 'r' ? buf[0] : 0;
}

// Return only after an exact resume request has received the running record.
void s3_owner_serve(const char *claim, size_t size, const char *record, size_t len) {
    struct pollfd p[2 + ATTACHED] = { { .fd = listener, .events = POLLIN },
                                      { .fd = probe, .events = POLLIN } };
    int n = 2;
    int64_t deadline = now_ms() + PAUSE * 1000;
    for (;;) {
        int64_t left = deadline - now_ms();
        if (left <= 0) expired(0);
        int ready = poll(p, n, (int)left);
        if (ready < 0 && errno == EINTR) continue;
        CHECK(ready);
        if (p[1].revents) {
            fprintf(stderr, "owner: probe exited while paused\n");
            exit(UNRESOLVED);
        }
        for (int i = n - 1; i >= 2; i--) {
            if (!p[i].revents) continue;
            close(p[i].fd);
            p[i] = p[--n];
            fprintf(stderr, "owner: client disconnected\n");
        }
        if (!p[0].revents) continue;
        int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EAGAIN || errno == EINTR || errno == ECONNABORTED) continue;
            err(1, "accept4");
        }
        char mode = request(fd, claim, size);
        if (mode == 'r') mark(0);
        if (!mode || (mode == 'a' && n == 2 + ATTACHED) ||
            send(fd, record, len, MSG_NOSIGNAL | MSG_DONTWAIT) != (ssize_t)len) {
            fprintf(stderr, "owner: request refused\n");
            close(fd);
            continue;
        }
        if (mode == 'a') {
            p[n++] = (struct pollfd){ .fd = fd, .events = POLLIN };
            continue;
        }
        resumed = fd;
        CHECK(unlink(address.sun_path));
        bound = 0;
        close(listener);
        alarm(FINISH);
        return;
    }
}

// The terminal Pod is durable and unlocked. Delivery is best effort.
void s3_owner_reply(const char *record, size_t len) {
    alarm(0);
    owner = 0;
    if (send(resumed, record, len, MSG_NOSIGNAL | MSG_DONTWAIT) != (ssize_t)len)
        fprintf(stderr, "owner: terminal reply not delivered\n");
    close(resumed);
}

static void receive_timeout(int fd, int seconds) {
    struct timeval t = { .tv_sec = seconds };
    CHECK(setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof t));
}

static void print(const char *p, size_t n) {
    while (n) {
        ssize_t done = write(1, p, n);
        if (done < 0 && errno == EINTR) continue;
        CHECK(done);
        p += done;
        n -= done;
    }
}

int32_t s3_owner_request(int32_t resume, const char *claim, size_t size,
                         const char *id, size_t id_len) {
    static const char running[] = "A|running\n", terminal[] = "ABC|37\n";
    char out[MESSAGE], first[256], last[256], expected[256];
    if (size >= sizeof out) return 65;
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    CHECK(fd);
    struct timeval t = { .tv_sec = REPLY };
    CHECK(setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &t, sizeof t));
    receive_timeout(fd, REPLY);
    if (connect(fd, (const void *)&address, sizeof address) || !same_user(fd))
        return UNRESOLVED;
    out[0] = resume ? 'r' : 'a';
    memcpy(out + 1, claim, size);
    if (send(fd, out, size + 1, MSG_NOSIGNAL) != (ssize_t)size + 1) return UNRESOLVED;

    // ID|PID|A|running. The terminal record must repeat the same ID and PID.
    ssize_t n = recv(fd, first, sizeof first, 0);
    size_t tail = sizeof running - 1;
    if (n < 0 || (size_t)n < id_len + 3 + tail || memcmp(first, id, id_len) ||
        first[id_len] != '|' || memcmp(first + n - tail, running, tail) ||
        first[n - tail - 1] != '|') return UNRESOLVED;
    size_t prefix = n - tail;
    for (size_t i = id_len + 1; i < prefix - 1; i++)
        if (first[i] < '0' || first[i] > '9') return UNRESOLVED;
    print(first, n);

    receive_timeout(fd, resume ? TERMINAL : 0);
    n = recv(fd, last, sizeof last, 0);
    if (!resume || n < 0 || prefix + sizeof terminal > sizeof expected) return UNRESOLVED;
    memcpy(expected, first, prefix);
    memcpy(expected + prefix, terminal, sizeof terminal - 1);
    if ((size_t)n != prefix + sizeof terminal - 1 || memcmp(last, expected, n)) return UNRESOLVED;
    print(last, n);
    return 0;
}
