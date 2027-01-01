// OCI fixture. PID 1 serves its projected UID. Each exec is a fresh client
// inside the same sandbox, including after the worker is killed.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define REQUIRE(ok) do { if (!(ok)) { dprintf(2, "probe: %s (errno %d)\n", #ok, errno); _exit(99); } } while (0)

static char uid[32];
static size_t uid_len;

static void marker(void) {
    int fd = open("/data/marker", O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd >= 0) {
        REQUIRE(write(fd, uid, uid_len) == (ssize_t)uid_len && !fsync(fd));
        close(fd);
        fd = open("/data", O_DIRECTORY | O_RDONLY);
        REQUIRE(fd >= 0 && !fsync(fd));
        close(fd);
        dprintf(2, "pid1 marker created\n");
    } else {
        REQUIRE(errno == EEXIST);
        dprintf(2, "pid1 marker retained\n");
    }
    char data[sizeof uid];
    fd = open("/data/marker", O_RDONLY);
    REQUIRE(fd >= 0);
    ssize_t n = read(fd, data, sizeof data);
    REQUIRE(n > 1 && n < (ssize_t)sizeof data && data[0] == 'u');
    close(fd);
}

static void serve(void) {
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in local = {.sin_family=AF_INET, .sin_port=htons(8080)};
    REQUIRE(inet_pton(AF_INET, "10.0.0.1", &local.sin_addr) == 1);
    REQUIRE(bind(listener, (void *)&local, sizeof local) == 0 && listen(listener, 4) == 0);
    marker();
    REQUIRE(write(1, "A\n", 2) == 2);
    struct pollfd fds[] = {{0, POLLIN, 0}, {listener, POLLIN, 0}};
    int gates = 0;
    while (gates < 2) {
        REQUIRE(poll(fds, 2, -1) > 0);
        if (fds[1].revents & POLLIN) {
            int peer = accept(listener, NULL, NULL);
            REQUIRE(peer >= 0 && send(peer, uid, uid_len, MSG_NOSIGNAL) == (ssize_t)uid_len);
            close(peer);
        }
        if (fds[0].revents) {
            char c;
            REQUIRE(read(0, &c, 1) == 1 && c == 'g');
            REQUIRE(write(1, gates++ ? "C\n" : "B\n", 2) == 2);
        }
    }
}

static void check_service(int direct) {
    const char *host = direct == 1 ? "10.0.0.1" : direct == 2 ? "10.96.0.1" : "svc.ns.svc.cluster.local.";
    struct addrinfo hints = {.ai_family=AF_INET, .ai_socktype=SOCK_STREAM}, *result;
    int rc = getaddrinfo(host, direct == 1 ? "8080" : "8081", &hints, &result);
    REQUIRE(rc == 0);
    struct sockaddr_in *address = (struct sockaddr_in *)result->ai_addr;
    REQUIRE(ntohl(address->sin_addr.s_addr) == (direct == 1 ? 0x0a000001 : 0x0a600001));
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    REQUIRE(fd >= 0 && !connect(fd, result->ai_addr, result->ai_addrlen));
    freeaddrinfo(result);
    char data[sizeof uid];
    REQUIRE(recv(fd, data, sizeof data, MSG_WAITALL) == (ssize_t)uid_len && !memcmp(uid, data, uid_len));
    close(fd);
    if (getpid() == 1) return;
    if (direct) dprintf(2, "sandbox Pod IP TCP uid=%s\n", uid);
    else dprintf(2, "sandbox DNS svc.ns.svc.cluster.local -> 10.96.0.1:8081 TCP uid=%s\n", uid);
    REQUIRE(write(1, "A\nB\nC\n", 6) == 6);
}

int main(int argc, char **argv) {
    if (getpid() != 1) alarm(15);
    // Managed slots use their own claim and no routed E lease.
    if (argc == 2 && !strcmp(argv[1], "local")) {
        char gate;
        REQUIRE(write(1, "A\n", 2) == 2);
        REQUIRE(read(0, &gate, 1) == 1 && gate == 'g');
        REQUIRE(write(1, "B\n", 2) == 2);
        REQUIRE(read(0, &gate, 1) == 1 && gate == 'g');
        REQUIRE(write(1, "C\n", 2) == 2);
        return 37;
    }
    int file = open("/uid", O_RDONLY);
    REQUIRE(file >= 0);
    uid_len = read(file, uid, sizeof uid);
    REQUIRE(uid_len > 1 && uid_len < sizeof uid && uid[0] == 'u');
    close(file);
    if (argc == 2 && !strcmp(argv[1], "inspect")) {
        REQUIRE(getpid() > 1);
        char message[49] = {0}, retained[32] = {0};
        REQUIRE(open("/config/message", O_WRONLY) < 0 && errno == EROFS);
        file = open("/config/message", O_RDONLY);
        REQUIRE(file >= 0 && read(file, message, sizeof message - 1) > 0);
        close(file);
        file = open("/data/marker", O_RDONLY);
        REQUIRE(file >= 0 && read(file, retained, sizeof retained - 1) > 0);
        close(file);
        dprintf(1, "uid=%s marker=%s config=%s\n", uid, retained, message);
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "network")) {
        alarm(5);
        REQUIRE(getpid() == 1 && access("/data/marker", F_OK) && errno == ENOENT);
        REQUIRE(access("/config/message", F_OK) && errno == ENOENT);
        check_service(1);
        check_service(2);
        check_service(0);
        dprintf(2, "peer 10.0.0.2 pod=10.0.0.1 service=10.96.0.1 dns=svc.ns.svc.cluster.local uid=%s\n", uid);
        return 0;
    }
    if (getpid() == 1) serve();
    else check_service(argc == 2 && !strcmp(argv[1], "direct"));
    return 37;
}
