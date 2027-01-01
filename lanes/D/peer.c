// Private control pipe to the network role of the same executable.
#define _GNU_SOURCE
#include <err.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static pid_t peer;
static int commands, replies;

int bkd_connected(void) { return peer > 0; }

static int line(char *p, size_t capacity) {
    for (size_t i = 0; i < capacity; i++) {
        if (read(replies, p + i, 1) != 1) errx(1, "network role disconnected");
        if (p[i] == '\n') return (int)i;
    }
    errx(1, "network reply too long");
}

void bkd_network(int start) {
    if (!start) {
        close(commands);
        close(replies);
        int status;
        if (waitpid(peer, &status, 0) != peer || status != 0)
            errx(1, "network shutdown failed");
        peer = 0;
        return;
    }
    int in[2], out[2];
    if (pipe2(in, O_CLOEXEC) || pipe2(out, O_CLOEXEC)) err(1, "network pipes");
    peer = fork();
    if (peer < 0) err(1, "fork network");
    if (!peer) {
        if (dup2(in[0], 0) < 0 || dup2(out[1], 1) < 0) _exit(126);
        execl("/proc/self/exe", "bloodkube", "network", NULL);
        _exit(127);
    }
    close(in[0]);
    close(out[1]);
    commands = in[1];
    replies = out[0];
    char hello[32];
    if (line(hello, sizeof hello) != 5 || memcmp(hello, "ready", 5))
        errx(1, "network role failed to initialize");
}

int32_t bkd_request(const char *request, size_t n, char *out, size_t cap) {
    if (!peer || n >= 4096 || memchr(request, '\n', n)) errx(1, "invalid network command");
    if (write(commands, request, n) != (ssize_t)n || write(commands, "\n", 1) != 1)
        err(1, "network command");
    int count = line(out, cap);
    fprintf(stderr, "network %.*s -> %.*s\n", (int)n, request, count, out);
    return count;
}

// The private reply pipe becomes readable on E shutdown.
int bkd_network_watch(void) { return replies; }
