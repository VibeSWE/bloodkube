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

// Each service holds one immutable journal inode for its lifetime.
int fh_claim(int server) {
    int fd = open(server ? "intent" : "identity", O_RDONLY | O_CLOEXEC);
    return fd >= 0 && !flock(fd, LOCK_EX | LOCK_NB);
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
    int port = atoi(buf);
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
        struct pollfd fd = {0, POLLIN, 0};
        int rc = poll(&fd, 1, 100);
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
