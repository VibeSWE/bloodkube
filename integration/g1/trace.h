// Disposable guest only. Filter PID 1 before launching any BloodKube process.
// The observer logs destinations at syscall entry, including failed connects.
// This is an observation mechanism, not a security boundary.
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <poll.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/uio.h>

static int end_trace;
static pid_t observer;

static void copy_arg(pid_t pid, uintptr_t at, void *out, size_t size) {
    struct iovec local = {out, size}, remote = {(void *)at, size};
    CHECK(process_vm_readv(pid, &local, 1, &remote, 1, 0) == (ssize_t)size);
}

static void destination(FILE *log, int pid, const char *op, uintptr_t at, size_t size) {
    if (!at || !size) return; // already connected or local IPC
    struct sockaddr_storage addr = {0};
    CHECK(size >= sizeof(sa_family_t) && size <= sizeof addr);
    copy_arg(pid, at, &addr, size);
    if (addr.ss_family == AF_UNIX || addr.ss_family == AF_NETLINK) return;
    char ip[INET6_ADDRSTRLEN];
    const void *bytes;
    if (addr.ss_family == AF_INET) {
        CHECK(size >= sizeof(struct sockaddr_in));
        bytes = &((struct sockaddr_in *)&addr)->sin_addr;
    } else {
        CHECK(addr.ss_family == AF_INET6 && size >= sizeof(struct sockaddr_in6));
        bytes = &((struct sockaddr_in6 *)&addr)->sin6_addr;
    }
    CHECK(inet_ntop(addr.ss_family, bytes, ip, sizeof ip));
    unsigned port = ntohs(((struct sockaddr_in *)&addr)->sin_port);
    CHECK(fprintf(log, "NET %d %s %s %u\n", pid, op, ip, port) > 0);
}

static void observe_network(int fd, int stop) {
    FILE *log = fopen("/attempts", "w");
    CHECK(log);
    struct pollfd wait[] = {{fd, POLLIN, 0}, {stop, POLLIN, 0}};
    int count = 0;
    for (;;) {
        CHECK(poll(wait, 2, -1) > 0);
        if (wait[1].revents) break;
        struct seccomp_notif req = {0};
        if (ioctl(fd, SECCOMP_IOCTL_NOTIF_RECV, &req)) {
            if (errno == ENOENT || errno == EINTR) continue;
            CHECK(0);
        }
        const struct seccomp_data *d = &req.data;
        if (d->nr == SYS_connect)
            destination(log, req.pid, "connect", d->args[1], d->args[2]);
        else if (d->nr == SYS_sendto)
            destination(log, req.pid, "sendto", d->args[4], d->args[5]);
        else {
            CHECK(d->nr == SYS_sendmsg || d->nr == SYS_sendmmsg);
            size_t n = d->nr == SYS_sendmsg ? 1 : d->args[2];
            CHECK(n <= 1024);
            for (size_t i = 0; i < n; i++) {
                struct msghdr msg;
                copy_arg(req.pid, d->args[1]+i*sizeof(struct mmsghdr), &msg, sizeof msg);
                destination(log, req.pid, d->nr == SYS_sendmsg ? "sendmsg" : "sendmmsg",
                            (uintptr_t)msg.msg_name, msg.msg_namelen);
            }
        }
        struct seccomp_notif_resp reply = {.id = req.id, .flags = SECCOMP_USER_NOTIF_FLAG_CONTINUE};
        CHECK(!ioctl(fd, SECCOMP_IOCTL_NOTIF_SEND, &reply) || errno == ENOENT);
        count++;
    }
    CHECK(count >= 2 && !fclose(log));
    _exit(0);
}

static void trace_begin(void) {
    phase = "network-tracer";
#define OBSERVE(nr) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, nr, 0, 1), \
                    BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_USER_NOTIF)
    struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        OBSERVE(SYS_connect), OBSERVE(SYS_sendto), OBSERVE(SYS_sendmsg),
        OBSERVE(SYS_sendmmsg), OBSERVE(SYS_io_uring_setup),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)
    };
#undef OBSERVE
    struct sock_fprog filter = {sizeof code / sizeof *code, code};
    int pipefd[2];
    CHECK(!pipe2(pipefd, O_CLOEXEC));
    int fd = syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_NEW_LISTENER, &filter);
    CHECK(fd >= 0);
    observer = fork();
    CHECK(observer >= 0);
    if (!observer) observe_network(fd, pipefd[0]);
    close(fd);
    close(pipefd[0]);
    end_trace = pipefd[1];
    // No NIC is up yet. Prove both paths see unroutable attempts before
    // testing the candidate. Only PID 1 makes these two control calls.
    struct sockaddr_in dst = {.sin_family=AF_INET, .sin_addr.s_addr=htonl(0xcb007101), .sin_port=htons(443)};
    int tcp = socket(AF_INET, SOCK_STREAM, 0), udp = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(tcp >= 0 && udp >= 0);
    CHECK(connect(tcp, (void *)&dst, sizeof dst) < 0 && errno == ENETUNREACH);
    dst.sin_port = htons(53);
    CHECK(sendto(udp, "x", 1, 0, (void *)&dst, sizeof dst) < 0 && errno == ENETUNREACH);
    close(tcp);
    close(udp);
}

static void trace_end(void) {
    CHECK(write(end_trace, "q", 1) == 1);
    close(end_trace);
    exited(observer, 0);
    FILE *file = fopen("/attempts", "r");
    CHECK(file);
    char line[160];
    int count = 0;
    while (fgets(line, sizeof line, file)) {
        fputs(line, stdout);
        count++;
    }
    CHECK(feof(file) && !fclose(file));
    printf("NET end %d\n", count);
}
