// Single node event loop. Blood owns membership, lease and DNS decisions.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>

static int udp = -1, tcp = -1, vip = -1, client = -1;
static struct sockaddr_in remote;

static struct sockaddr_in addr(uint32_t ip, uint16_t port) {
    return (struct sockaddr_in){.sin_family=AF_INET, .sin_addr.s_addr=htonl(ip),
                                .sin_port=htons(port)};
}

static int listener(uint32_t ip, uint16_t port, int type) {
    int fd = socket(AF_INET, type | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    int yes = 1;
    struct sockaddr_in local = addr(ip, port);
    if (type == SOCK_STREAM)
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes);
    if (bind(fd, (void *)&local, sizeof local) || (type == SOCK_STREAM && listen(fd, 32))) {
        perror("listener");
        close(fd);
        return -1;
    }
    return fd;
}

int e_dns(void) {
    udp = listener(0x0a0000fe, 53, SOCK_DGRAM);
    tcp = listener(0x0a0000fe, 53, SOCK_STREAM);
    return udp < 0 || tcp < 0;
}

int e_service(uint16_t port) {
    int next = port ? listener(0x0a600001, port, SOCK_STREAM) : -1;
    if (port && next < 0) return -1;
    if (vip >= 0) close(vip);
    vip = next;
    return 0;
}

static void timeout_io(int fd) {
    struct timeval t = {.tv_sec=2};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof t);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &t, sizeof t);
}

static int send_all(int fd, const unsigned char *p, size_t len) {
    while (len) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n <= 0) return -1;
        p += n;
        len -= n;
    }
    return 0;
}

static void relay(int user, int backend) {
    struct pollfd pair[] = {{user, POLLIN, 0}, {backend, POLLIN, 0}};
    unsigned char data[16384];
    while ((pair[0].fd >= 0 || pair[1].fd >= 0) && poll(pair, 2, 10000) > 0) {
        for (int i=0; i<2; i++) {
            if (!pair[i].revents) continue;
            int dest = i ? user : backend;
            ssize_t n = recv(pair[i].fd, data, sizeof data, 0);
            if (n < 0) return;
            if (!n) {
                shutdown(dest, SHUT_WR);
                pair[i].fd = -1;
            } else if (send_all(dest, data, n)) return;
        }
    }
}

int e_forward(int slot, uint16_t port) {
    int fd = accept(vip, NULL, NULL);
    if (fd < 0) return -1;
    pid_t parent = getpid();
    pid_t child = slot ? fork() : -1;
    if (!child) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent) _exit(1);
        close(vip); close(udp); close(tcp); close(0); close(1);
        int backend = socket(AF_INET, SOCK_STREAM, 0);
        struct sockaddr_in dst = addr(0x0a000000 + slot, port);
        timeout_io(fd);
        timeout_io(backend);
        if (!connect(backend, (void *)&dst, sizeof dst)) relay(fd, backend);
        _exit(0);
    }
    close(fd);
    return slot && child < 0 ? -1 : 0;
}

// Return event kind and payload length. Control records are newline framed.
int e_next(unsigned char *buf, size_t cap, uint64_t *length) {
    for (;;) {
        while (waitpid(-1, NULL, WNOHANG) > 0) {}
        struct pollfd p[] = {{0,POLLIN,0},{vip,POLLIN,0},{udp,POLLIN,0},{tcp,POLLIN,0}};
        int count = poll(p, 4, 250);
        if (!count || (count < 0 && errno == EINTR)) continue;
        if (count < 0) return -1;
        if (p[0].revents) {
            for (size_t i=0; i<cap; i++) {
                if (read(0, buf+i, 1) != 1) return 0;
                if (buf[i] == '\n') { *length=i; return 1; }
            }
            return -1;
        }
        if (p[1].revents) return 2;
        if (p[2].revents) {
            socklen_t size = sizeof remote;
            ssize_t n = recvfrom(udp, buf, cap, MSG_TRUNC, (void *)&remote, &size);
            if (n < 0 || (size_t)n > cap) continue;
            *length = n;
            return 3;
        }
        client = accept(tcp, NULL, NULL);
        if (client < 0) continue;
        timeout_io(client);
        uint16_t size;
        if (recv(client, &size, 2, MSG_WAITALL) == 2 && ntohs(size) <= cap &&
            recv(client, buf, ntohs(size), MSG_WAITALL) == ntohs(size)) {
            *length = ntohs(size);
            return 4;
        }
        close(client);
    }
}

int e_answer(int kind, const unsigned char *data, size_t len) {
    if (kind == 3) return len && sendto(udp, data, len, 0, (void *)&remote, sizeof remote) < 0;
    uint16_t size = htons(len);
    int failed = len && (send_all(client, (void *)&size, 2) || send_all(client, data, len));
    close(client);
    return failed;
}
