// PID 1 for a disposable guest. Only the scratch disk holds persistent data.
#include <grp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef S4_INITRAMFS
#include <errno.h>
#include <fcntl.h>
#include <sys/syscall.h>
#define DATA_DEVICE "/dev/vda"
#else
#define DATA_DEVICE "/dev/vdb"
#endif

#define WAL "/data/store.wal"
static void die(const char *why) {
    perror(why);
    puts("S4-FAILED");
    for (;;) pause();
}

static void dump(const char *label) {
    FILE *f = fopen(WAL, "rb");
    if (!f) die("read WAL");
    printf("%s ", label);
    int c;
    while ((c = fgetc(f)) != EOF) printf("%02x", c);
    if (ferror(f)) die("WAL bytes");
    fclose(f);
    puts("");
}

static void worker(const char *mode) {
    pid_t pid = fork();
    if (pid < 0) die("fork");
    if (!pid) {
        execl("/worker", "worker", WAL, mode, (char *)0);
        perror("exec");
        _exit(1);
    }
    int status;
    if (waitpid(pid, &status, 0) != pid || status) die("worker");
    puts("");
}

int main(int argc, char **argv) {
    setbuf(stdout, NULL);
    if (argc != 2) die("mode");
    if (access("/dev/null", F_OK) && mount("devtmpfs", "/dev", "devtmpfs", 0, NULL)) die("dev");
#ifdef S4_INITRAMFS
    // Only the disposable guest loads these local, matching kernel modules.
    for (unsigned i = 0; ; i++) {
        char name[64];
        snprintf(name, sizeof name, "/module-%u.ko", i);
        int fd = open(name, O_RDONLY);
        if (fd < 0 && errno == ENOENT) break;
        if (fd < 0 || (syscall(SYS_finit_module, fd, "", 0) && errno != EEXIST)) die(name);
        close(fd);
    }
#endif
    if (mount("proc", "/proc", "proc", 0, NULL)) die("proc");
    if (mount(DATA_DEVICE, "/data", "ext4", MS_NOATIME, NULL)) die("mount");
    if (chown("/data", 65534, 65534) || setgroups(0, NULL) || setgid(65534) || setuid(65534)) die("identity");
    struct utsname u;
    uname(&u);
    char id[64];
    FILE *boot = fopen("/proc/sys/kernel/random/boot_id", "r");
    if (!boot || !fgets(id, sizeof id, boot)) die("boot id");
    fclose(boot);
    printf("S4-BOOT %s %s %d %s", u.release, u.machine, getuid(), id);
    if (!strcmp(argv[1], "pending") || !strcmp(argv[1], "answered")) {
        dump("BEFORE");
        printf("BATCH ");
        worker("recover");
        dump("RECOVERED");
        if (!strcmp(argv[1], "pending")) {
            printf("REPLY ");
            worker("retry");
        }
        dump("FINAL");
        puts("S4-DONE");
    } else {
        printf("S4-CUT ");
        worker(argv[1]);
        die("barrier returned");
    }
    for (;;) pause();
}
