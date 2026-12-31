// Test-only PID 1 for a disk owned by a disposable VM.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#if defined(__aarch64__)
#define TARGET "linux/arm64"
#else
#define TARGET "linux/amd64"
#endif
#define ID "v0 red n1 combined " TARGET " 0.0.28"
#define BIN "/disk/bloodkube"
#define CHECK(x) do { if (!(x)) { dprintf(2, "G1 FAIL %s line=%d check=%s errno=%d\n", phase, __LINE__, #x, errno); reboot(RB_POWER_OFF); _exit(1); } } while (0)
static const char *phase = "init";

static void install_file(const char *src, const char *dest, int mode) {
    int in = open(src, O_RDONLY), out = open(dest, O_CREAT | O_EXCL | O_WRONLY, mode);
    CHECK(in >= 0 && out >= 0);
    char buf[65536];
    ssize_t n;
    while ((n = read(in, buf, sizeof buf)) > 0) CHECK(write(out, buf, n) == n);
    CHECK(!n && !fsync(out) && !close(out) && !close(in));
}

static void exited(pid_t pid, int expected) {
    int status;
    CHECK(waitpid(pid, &status, 0) == pid);
    if (!WIFEXITED(status) || WEXITSTATUS(status) != expected) {
        printf("G1 unexpected child status=%d expected=%d\n", status, expected);
        CHECK(0);
    }
}

static void run(char **args, int code, const char *expected) {
    int out[2];
    CHECK(!pipe2(out, O_CLOEXEC));
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (!pid) {
        if (dup2(out[1], 1) == 1) execv(BIN, args);
        _exit(127);
    }
    close(out[1]);
    FILE *stream = fdopen(out[0], "r");
    CHECK(stream);
    char buf[1024] = {0};
    size_t n = fread(buf, 1, sizeof buf, stream);
    CHECK(feof(stream) && n < sizeof buf);
    fclose(stream);
    exited(pid, code);
    if (n != strlen(expected) || memcmp(buf, expected, n)) {
        printf("G1 unexpected output %s\n", buf);
        CHECK(0);
    }
}

static void empty(void) {
    DIR *d = opendir(".");
    CHECK(d);
    struct dirent *e;
    errno = 0;
    while ((e = readdir(d))) CHECK(!strcmp(e->d_name, ".") || !strcmp(e->d_name, ".."));
    CHECK(!errno && !closedir(d));
}

static struct stat record(const char *name) {
    struct stat st;
    char value[128];
    int fd = open(name, O_RDONLY | O_NOFOLLOW);
    CHECK(fd >= 0 && !fstat(fd, &st) && S_ISREG(st.st_mode));
    CHECK(read(fd, value, sizeof value) == (ssize_t)strlen(ID) && !memcmp(value, ID, strlen(ID)));
    close(fd);
    return st;
}

static void unchanged(const char *name, struct stat before) {
    struct stat after = record(name);
    CHECK(before.st_ino == after.st_ino && before.st_mtim.tv_sec == after.st_mtim.tv_sec &&
          before.st_mtim.tv_nsec == after.st_mtim.tv_nsec);
}

static void install(void) {
    phase = "blank";
    CHECK(!mkdir("state", 0700) && !chdir("state"));
    empty();
    install_file("/candidate", BIN, 0700);
    puts("G1 blank");
    phase = "plan";
    run((char *[]){BIN, "plan", "red", "n1", "combined", TARGET, NULL}, 0, "install combined " TARGET " red\n");
    empty();
    puts("G1 plan");
    phase = "apply";
    char *apply[] = {BIN, "apply", "red", "n1", "combined", TARGET, NULL};
    run(apply, 0, "install combined " TARGET " red\n");
    struct stat intent = record("intent"), identity = record("identity");
    puts("G1 install " ID);
    phase = "repeat";
    run(apply, 0, "duplicate red\n");
    unchanged("intent", intent);
    unchanged("identity", identity);
    puts("G1 duplicate " ID);
    // Only test leaf credentials and public trust travel with the installer.
    const char *keys[] = {"ca.pem", "server.pem", "server.key", "worker.pem", "worker.key"};
    for (size_t i = 0; i < sizeof keys / sizeof *keys; ++i) {
        char path[64];
        snprintf(path, sizeof path, "/%s", keys[i]);
        install_file(path, keys[i], 0600);
    }
}

static void listener(const char *file, int expected, int link) {
    FILE *f = fopen(file, "r");
    if (!f && !expected && errno == ENOENT) return;
    CHECK(f);
    char line[1024], address[40];
    int count = 0, external = 0;
    CHECK(fgets(line, sizeof line, f));
    while (fgets(line, sizeof line, f)) {
        unsigned port, state;
        CHECK(sscanf(line, "%*d: %39[0-9A-Fa-f]:%x %*s %x", address, &port, &state) == 3);
        if (state != 10) continue;
        if (link && !strcmp(address, "020200C0") && port == 6443) {
            external++;
            continue;
        }
        CHECK(expected && !strcmp(address, "0100007F") && port == (unsigned)expected);
        count++;
    }
    CHECK(feof(f) && count == !!expected && external == link);
    fclose(f);
}

static void same_executable(pid_t pid) {
    char path[64];
    struct stat binary, live;
    snprintf(path, sizeof path, "/proc/%d/exe", pid);
    CHECK(!stat(BIN, &binary) && !stat(path, &live));
    CHECK(binary.st_dev == live.st_dev && binary.st_ino == live.st_ino);
}

// No gateway, bridge, DNS server or second uplink. The host owns .1.
static void test_nic(void) {
    phase = "test-nic";
    for (int i = 0; ; i++) {
        char name[40];
        snprintf(name, sizeof name, "/net-%d.ko", i);
        int fd = open(name, O_RDONLY);
        if (fd < 0 && errno == ENOENT) break;
        CHECK(fd >= 0 && !syscall(SYS_finit_module, fd, "", 0));
        close(fd);
    }
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(sock >= 0);
    struct ifreq eth = {.ifr_name = "eth0"};
    struct sockaddr_in ip = {.sin_family = AF_INET};
    CHECK(inet_pton(AF_INET, "192.0.2.2", &ip.sin_addr) == 1);
    memcpy(&eth.ifr_addr, &ip, sizeof ip);
    CHECK(!ioctl(sock, SIOCSIFADDR, &eth));
    CHECK(inet_pton(AF_INET, "255.255.255.252", &ip.sin_addr) == 1);
    memcpy(&eth.ifr_netmask, &ip, sizeof ip);
    CHECK(!ioctl(sock, SIOCSIFNETMASK, &eth));
    eth.ifr_flags = IFF_UP;
    CHECK(!ioctl(sock, SIOCSIFFLAGS, &eth));
    close(sock);
    struct if_nameindex *ifs = if_nameindex();
    CHECK(ifs && ifs[0].if_index && ifs[1].if_index && !ifs[2].if_index);
    if_freenameindex(ifs);
    puts("G1 interfaces lo eth0 192.0.2.2/30");
}

static void client_barrier(const char *event) {
    phase = event;
    printf("G1 %s\n", event);
    char line[16];
    CHECK(fgets(line, sizeof line, stdin) && !strcmp(line, "ok\n"));
}

static void serve(int link) {
    phase = "supervisor";
    int control[2], ready[2];
    CHECK(!pipe2(control, O_CLOEXEC) && !pipe2(ready, O_CLOEXEC));
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (!pid) {
        if (dup2(control[0], 0) == 0 && dup2(ready[1], 1) == 1)
            execl(BIN, BIN, "start", "--controllers", link ? "--test-link" : NULL, NULL);
        _exit(127);
    }
    close(control[0]);
    close(ready[1]);
    FILE *stream = fdopen(ready[0], "r");
    int server, worker, port, zero;
    CHECK(stream && fscanf(stream, "ready server %d %d", &server, &port) == 2);
    CHECK(fscanf(stream, " ready worker %d %d", &worker, &zero) == 2);
    CHECK(server > 1 && worker > 1 && server != worker && port > 0 && port <= 65535 && !zero);
    run((char *[]){BIN, "doctor", NULL}, 0, ID "\nserver running\nworker running\nidentity and credentials ok\n");
    same_executable(pid);
    same_executable(server);
    same_executable(worker);
    printf("G1 processes %d %d %d\n", pid, server, worker);
    phase = "listener";
    listener("/proc/net/tcp", port, link);
    listener("/proc/net/tcp6", 0, 0);
    printf("G1 loopback 127.0.0.1:%d\n", port);
    phase = "mtls";
    char number[12];
    snprintf(number, sizeof number, "%d", port);
    // An authenticated worker has no assignment in this empty cluster.
    run((char *[]){BIN, "kubectl", "get", "pod", "ns/absent", number, NULL}, 77, "");
    puts("G1 unassigned-denied");
    client_barrier(link ? "test-link 192.0.2.2:6443" : "local-only");
    phase = "stop";
    CHECK(write(control[1], "q", 1) == 1);
    close(control[1]);
    exited(pid, 0);
    fclose(stream);
    listener("/proc/net/tcp", 0, 0);
    run((char *[]){BIN, "status", NULL}, 0, ID "\nserver stopped\nworker stopped\n");
    puts("G1 stopped");
}

static void restart(void) {
    phase = "recover";
    CHECK(access("/candidate", F_OK) && errno == ENOENT);
    CHECK(!chdir("state"));
    struct stat intent = record("intent"), identity = record("identity");
    run((char *[]){BIN, "apply", "red", "n2", "combined", TARGET, NULL}, 65, "");
    unchanged("intent", intent);
    unchanged("identity", identity);
    run((char *[]){BIN, "status", NULL}, 0, ID "\nserver stopped\nworker stopped\n");
    puts("G1 recovered " ID);
    puts("G1 conflicting-node-denied");
    test_nic();
    serve(0);
    serve(1);
    client_barrier("link-closed");
}

int main(int argc, char **argv) {
    if (getpid() != 1 || argc != 3 || (strcmp(argv[1], "install") && strcmp(argv[1], "restart"))) return 1;
    setbuf(stdout, NULL);
    CHECK(!mount("devtmpfs", "/dev", "devtmpfs", 0, NULL));
    int console = open("/dev/console", O_RDWR);
    for (int i = 0; i < 3; ++i) CHECK(dup2(console, i) == i);
    if (console > 2) close(console);
    CHECK(!mount("proc", "/proc", "proc", 0, NULL));
    CHECK(!mount("sysfs", "/sys", "sysfs", 0, NULL));
    // Some minimal ARM kernels have no built-in RTC.
    struct timespec now = {.tv_sec = atol(argv[2])};
    CHECK(!clock_settime(CLOCK_REALTIME, &now));
    char uuid[64];
    FILE *id = fopen("/proc/sys/kernel/random/boot_id", "r");
    CHECK(id && fscanf(id, "%63s", uuid) == 1);
    fclose(id);
    printf("G1 boot %s %s\n", argv[1], uuid);
    int module = open("/virtio_mmio.ko", O_RDONLY);
    if (module >= 0) {
        CHECK(!syscall(SYS_finit_module, module, "", 0));
        close(module);
    }
    struct if_nameindex *ifs = if_nameindex();
    CHECK(ifs && ifs[0].if_index && !strcmp(ifs[0].if_name, "lo"));
    if (ifs[1].if_index)
        CHECK(!strcmp(argv[1], "restart") && !strcmp(ifs[1].if_name, "eth0") && !ifs[2].if_index);
    if_freenameindex(ifs);
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    struct ifreq lo = {.ifr_name = "lo", .ifr_flags = IFF_UP};
    CHECK(sock >= 0 && !ioctl(sock, SIOCSIFFLAGS, &lo));
    close(sock);
    puts(!strcmp(argv[1], "install") ? "G1 interfaces lo" : "G1 loopback up");
    phase = "ext4";
    for (int i = 0; i < 100 && access("/dev/vda", F_OK); ++i) usleep(20000);
    CHECK(!mount("/dev/vda", "/disk", "ext4", 0, "errors=remount-ro") && !chdir("/disk"));
    int first = !strcmp(argv[1], "install");
    if (first) install(); else restart();
    phase = "unmount";
    CHECK(!chdir("/") && !umount("/disk"));
    printf("G1 complete %s\n", argv[1]);
    reboot(first ? RB_AUTOBOOT : RB_POWER_OFF);
    return 1;
}
