// Test-only WAL wrapper. Ignore recovery syncs and arm each cut once.
#define bk_a_write provider_write
#define bk_a_sync provider_sync
#include "provider_io.h"
#undef bk_a_write
#undef bk_a_sync
#include <signal.h>

static int dirty_fd = -1;
int bk_a_write(int fd, const char *p, size_t n) {
    int rc = provider_write(fd, p, n);
    if (!rc) dirty_fd = fd;
    return rc;
}
int bk_a_sync(int fd) {
    int rc = provider_sync(fd);
    if (!rc && dirty_fd == fd) {
        dirty_fd = -1;
        if (!unlink("api/cut-bind") || !unlink("api/cut-ready")) {
            kill(getpid(), SIGKILL);
            _exit(99);
        }
    }
    return rc;
}
