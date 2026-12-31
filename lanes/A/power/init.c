// Test-only PID 1 in a disposable initramfs. Never run on the host.
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/wait.h>
#include <unistd.h>

static void check(int ok, const char *what) {
    if (!ok) {
        perror(what);
        _exit(1);
    }
}

static void batch(const char *name, const char *input) {
    int pid = fork();
    check(pid >= 0, "fork");
    if (!pid) {
        int fd = open(input, O_RDONLY);
        check(fd >= 0 && dup2(fd, 0) == 0, input);
        execl(name, name, "/data", NULL);
        check(0, name);
    }
    int status;
    check(waitpid(pid, &status, 0) == pid, "waitpid");
    if (status) { dprintf(2, "%s status %d\n", name, status); _exit(1); }
}

int main(int argc, char **argv) {
    if (getpid() != 1 || argc != 3) return 1;
    check(!mount("devtmpfs", "/dev", "devtmpfs", 0, NULL), "devtmpfs");
    int serial = open("/dev/ttyS0", O_RDWR);
    for (int i = 0; i < 3; i++) check(dup2(serial, i) == i, "serial");
    check(!mount("proc", "/proc", "proc", 0, NULL), "proc");
    check(!mount("/dev/vda", "/data", "ext4", 0, "errors=remount-ro"), "mount ext4");
    if (!strcmp(argv[2], "recover")) {
        int wal = open("/data/store.wal", O_RDONLY);
        char magic[8];
        check(wal >= 0 && read(wal, magic, sizeof magic) == sizeof magic, "WAL header");
        close(wal);
        dprintf(1, "IMAGE %s\n", !memcmp(magic, "BKAPACK2", 8) ? "v2" : "legacy");
        batch("/provider", argv[1]);
        dprintf(1, "DONE\n");
    } else {
        batch("/provider", "/prefix");
        setenv("POWER_CUT", argv[2], 1);
        batch(!strcmp(argv[2], "ack") ? "/provider" : "/instrumented", argv[1]);
        dprintf(1, "CUT ack\n");
    }
    for (;;) pause();
}
