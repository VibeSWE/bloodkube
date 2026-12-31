// Linux descriptor operations. The caller owns an existing private directory.
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

int bk_a_open(const char *path, size_t n) {
    char name[4096];
    if (!n || n >= sizeof name || memchr(path, 0, n)) return -1;
    memcpy(name, path, n);
    name[n] = 0;
    int dir = open(name, O_DIRECTORY | O_RDONLY | O_CLOEXEC);
    if (dir < 0) return -1;
    int fd = openat(dir, "store.wal", O_RDWR | O_CREAT | O_APPEND |
                    O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd >= 0 && (flock(fd, LOCK_EX | LOCK_NB) || fsync(dir))) {
        close(fd);
        fd = -1;
    }
    close(dir);
    return fd;
}
void bk_a_close(int fd) { close(fd); }
int64_t bk_a_read(int fd, uint64_t pos, char *p, size_t n) {
    size_t done = 0;
    while (done < n) {
        ssize_t k = pread(fd, p + done, n - done, pos + done);
        if (k < 0) return -1;
        if (!k) break;
        done += k;
    }
    return done;
}
int bk_a_trim(int fd, uint64_t n) { return ftruncate(fd, n); }
int bk_a_write(int fd, const char *p, size_t n) {
    return write(fd, p, n) == (ssize_t)n ? 0 : -1;
}
int bk_a_sync(int fd) { return fsync(fd); }
