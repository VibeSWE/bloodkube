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

static char uid[3];

static void marker(void) {
    int fd = open("/data/marker", O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd >= 0) {
        REQUIRE(!strcmp(uid, "u1"));
        REQUIRE(write(fd, uid, 2) == 2 && !fsync(fd));
        close(fd);
        fd = open("/data", O_DIRECTORY | O_RDONLY);
        REQUIRE(fd >= 0 && !fsync(fd));
        close(fd);
        dprintf(2, "pid1 marker created\n");
    } else {
        REQUIRE(errno == EEXIST);
        dprintf(2, "pid1 marker retained\n");
    }
    char data[3];
    fd = open("/data/marker", O_RDONLY);
    REQUIRE(fd >= 0 && read(fd, data, sizeof data) == 2 && !memcmp(data, "u1", 2));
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
            REQUIRE(peer >= 0 && send(peer, uid, 2, MSG_NOSIGNAL) == 2);
            close(peer);
        }
        if (fds[0].revents) {
            char c;
            REQUIRE(read(0, &c, 1) == 1 && c == 'g');
            REQUIRE(write(1, gates++ ? "C\n" : "B\n", 2) == 2);
        }
    }
}

static void check_service(void) {
    struct addrinfo hints = {.ai_family=AF_INET, .ai_socktype=SOCK_STREAM}, *result;
    int rc = getaddrinfo("svc.ns.svc.cluster.local.", "8081", &hints, &result);
    REQUIRE(rc == 0);
    struct sockaddr_in *address = (struct sockaddr_in *)result->ai_addr;
    REQUIRE(ntohl(address->sin_addr.s_addr) == 0x0a600001);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    REQUIRE(fd >= 0 && !connect(fd, result->ai_addr, result->ai_addrlen));
    freeaddrinfo(result);
    char data[2];
    REQUIRE(recv(fd, data, 2, MSG_WAITALL) == 2 && !memcmp(uid, data, 2));
    close(fd);
    dprintf(2, "sandbox DNS svc.ns.svc.cluster.local -> 10.96.0.1:8081 TCP uid=%s\n", uid);
    REQUIRE(write(1, "A\nB\nC\n", 6) == 6);
}

int main(void) {
    if (getpid() != 1) alarm(15);
    int file = open("/uid", O_RDONLY);
    REQUIRE(file >= 0 && read(file, uid, sizeof uid) == 2);
    close(file);
    if (getpid() == 1) serve();
    else check_service();
    return 37;
}
