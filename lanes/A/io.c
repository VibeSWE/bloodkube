// Linux descriptor operations. The caller owns an existing private directory.
#define _GNU_SOURCE
#include <stdio.h>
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
    // Keep a stable lock across inode replacement, including failed installs.
    if (dir < 0) return -1;
    if (flock(dir, LOCK_EX | LOCK_NB)) {
        close(dir);
        return -1;
    }
    return dir;
}
int bk_a_wal(int dir) {
    int fd = openat(dir, "store.wal", O_RDWR | O_CREAT | O_APPEND |
                    O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd >= 0 && (flock(fd, LOCK_EX | LOCK_NB) || fsync(dir))) {
        close(fd);
        fd = -1;
    }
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
// Linux pwrite honors O_APPEND. The open description is private under
// the store lock. Restore its flags before allowing another proposal.
int bk_a_rewrite(int fd, uint64_t pos, const char *p, size_t n) {
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags & ~O_APPEND)) return -1;
    ssize_t written = pwrite(fd, p, n, pos);
    if (fcntl(fd, F_SETFL, flags)) return -1;
    return written == (ssize_t)n ? 0 : -1;
}
int bk_a_trim(int fd, uint64_t n) { return ftruncate(fd, n); }
int bk_a_write(int fd, const char *p, size_t n) {
    return write(fd, p, n) == (ssize_t)n ? 0 : -1;
}
int bk_a_sync(int fd) { return fsync(fd); }

// Before rename, only the old inode is authoritative. After rename both
// images describe the same committed state until the directory is durable.
int bk_a_install(int dir, int fd, const char *data, size_t n) {
    const char *tmp = "store.wal.next";
    unlinkat(dir, tmp, 0);
    int next = openat(dir, tmp, O_RDWR | O_CREAT | O_EXCL | O_APPEND |
                      O_CLOEXEC | O_NOFOLLOW, 0600);
    if (next < 0) return -1;
    int ok = 0;
    if (flock(next, LOCK_EX | LOCK_NB)) goto done;
    if (write(next, data, n) != (ssize_t)n) goto done;
    if (fsync(next)) goto done;
    if (renameat(dir, tmp, dir, "store.wal")) goto done;
    if (fsync(dir)) goto done;
    if (dup3(next, fd, O_CLOEXEC) < 0) goto done;
    ok = 1;
done:
    close(next);
    if (!ok) unlinkat(dir, tmp, 0);
    return ok ? 0 : -1;
}
