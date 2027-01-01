// Drives host.c against real child processes whose timing the test controls.
// host.c re-executes /proc/self/exe, so this program is also the fake child.
#ifndef HOST
#define HOST "../host.c"
#endif
#define _GNU_SOURCE
#include <fcntl.h>
#include HOST
#include <time.h>

#define REQUIRE(ok) do { if (!(ok)) { fprintf(stderr, "%s:%d: %s\n", mode, __LINE__, #ok); _exit(1); } } while (0)

static const char *mode;
static int is(const char *name) { return !strcmp(mode, name); }

static double seconds(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static int worker(void) {
    if (is("worker-slow")) sleep(6);
    if (is("worker-failed")) return 70;
    if (is("worker-hung")) for (;;) pause();
    REQUIRE(write(1, "0\n", 2) == 2);
    for (;;) pause();
}

static int fake_anchor(const char *uid) {
    alarm(60);
    if (is("sandbox-slow")) sleep(9);
    if (is("sandbox-failed")) return 70;
    if (is("command-budget") && !strcmp(uid, "u2")) for (;;) pause();
    char token = 'P';
    struct iovec data = {&token, 1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } buf = {0};
    struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1,
                         .msg_control = buf.bytes, .msg_controllen = sizeof buf.bytes};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    int pipes[2];
    REQUIRE(!pipe(pipes));
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(c), pipes, sizeof(int));
    REQUIRE(sendmsg(1, &msg, 0) == 1);
    char line[4096];
    int queries = 0;
    for (ssize_t n; (n = recv(1, line, sizeof line - 1, 0)) > 0;) {
        line[n] = 0;
        if (strcmp(line, "logs")) { send(1, "K", 1, MSG_NOSIGNAL); continue; }
        if (is("anchor-lost")) return 70;
        if (!queries++) {
            sleep(7);
            // The real anchor also sends an empty reply when a probe fails.
            send(1, "stale", is("late-empty") ? 0 : 5, MSG_NOSIGNAL);
        } else send(1, "fresh", 5, MSG_NOSIGNAL);
    }
    if (is("drain-failed")) return 70;
    if (is("drain-hung")) for (;;) pause();
    if (is("drain-slow")) sleep(6);
    if (is("command-budget")) sleep(12);
    int fd = open("archived", O_CREAT | O_WRONLY, 0600);
    REQUIRE(fd >= 0 && !close(fd));
    return 0;
}

// The server side of the bridge, making the same calls as the API server.
static int client(void) {
    char out[64];
    if (is("command-budget")) { (void)fh_sync("prepare u2 2 ", 13); return 0; }
    REQUIRE(fh_query("query logs u1", 13, out, sizeof out) == -1);
    if (is("anchor-lost")) return 0;
    if (!is("late-busy")) sleep(4);     // let the late reply reach an idle supervisor
    REQUIRE(fh_sync("service x", 9));
    REQUIRE(fh_query("query logs u1", 13, out, sizeof out) == 5 && !memcmp(out, "fresh", 5));
    return 0;
}

int main(int argc, char **argv) {
    mode = getenv("FAKE");
    if (argc > 2 && !strcmp(argv[1], "service")) return worker();
    if (argc > 3 && !strcmp(argv[1], "runtime")) return fake_anchor(argv[3]);
    REQUIRE(fh_enable(0));
    strcpy(bound, "u1");
    strcpy(binding_revision, "1");
    double began = seconds();
    if (!strncmp(mode, "worker-", 7)) {
        int ok = fh_start(0) == 0;
        REQUIRE(ok == is("worker-slow"));
        REQUIRE(!children[0] == !ok);
        fh_stop(0);
        double took = seconds() - began;
        if (is("worker-failed")) REQUIRE(took < 4);
        if (is("worker-hung")) REQUIRE(took > 15 && took < 21);
    } else if (!strncmp(mode, "sandbox-", 8)) {
        REQUIRE(fh_anchor(1) == is("sandbox-slow"));
        if (is("sandbox-failed")) REQUIRE(seconds() - began < 4);
        else REQUIRE(fh_anchor(0));
    } else {
        REQUIRE(fh_anchor(1));
        if (!strncmp(mode, "drain-", 6)) {
            REQUIRE(fh_anchor(0) == is("drain-slow"));
            REQUIRE((access("workload/archived", F_OK) == 0) == is("drain-slow"));
            double took = seconds() - began;
            if (is("drain-failed")) REQUIRE(took < 4);
            if (is("drain-hung")) REQUIRE(took < 18);
        } else {
            int link[2], input[2], status;
            REQUIRE(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, link) && !pipe(input));
            REQUIRE(dup2(input[0], 0) == 0);
            pid_t pid = fork();
            if (!pid) {
                close(0); close(input[0]); close(link[0]); close(control);
                REQUIRE(dup2(link[1], SERVER_LINK) == SERVER_LINK);
                close(link[1]);
                int rc = client();
                // EOF on the last copy of this pipe ends the supervisor loop.
                _exit(rc);
            }
            close(link[1]); close(input[1]);
            bridge = link[0];
            int event = fh_event();
            if (is("anchor-lost") || is("command-budget")) REQUIRE(event == -2);
            else REQUIRE(event == -1);
            double took = seconds() - began;
            if (is("anchor-lost")) REQUIRE(took < 4);
            if (is("command-budget")) REQUIRE(took > 20 && took < 29);
            else REQUIRE(fh_anchor(0) == !is("anchor-lost"));
            close(bridge);
            REQUIRE(waitpid(pid, &status, 0) == pid && status == 0);
        }
    }
    REQUIRE(waitpid(-1, NULL, WNOHANG) < 0 && errno == ECHILD);
    return 0;
}
