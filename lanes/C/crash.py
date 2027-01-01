"""Instrument only the disposable integration build and its client."""
from pathlib import Path


def replace_once(path, original, replacement):
    file = Path(path)
    source = file.read_text()
    assert source.count(original) == 1, path
    file.write_text(source.replace(original, replacement))


# Arm after the Pending Pod has been read. Skip syncs from recovery reads.
# Consume one marker per process before SIGKILL, after durability but before
# apply_entry, publication and acknowledgment. Only the API child dies.
replace_once("lanes/A/io.c", "int bk_a_write(", """#include <signal.h>
static int c5_written;
int bk_a_write(""")
replace_once("lanes/A/io.c", "return write(fd, p, n)", """c5_written = 1;
    return write(fd, p, n)""")
replace_once("lanes/A/io.c", "int bk_a_sync(int fd) { return fsync(fd); }", """
int bk_a_sync(int fd) {
    int rc = fsync(fd);
    if (rc == 0 && c5_written) {
        c5_written = 0;
        if (!unlink("api/cut-bind") || !unlink("api/cut-ready")) {
            kill(getpid(), SIGKILL);
            _exit(99);
        }
    }
    return rc;
}""")

driver = "integration/c/verify.py"
replace_once(driver, "    claim.unlink()", """    cuts = [root/'api/cut-bind', root/'api/cut-ready']
    for cut in cuts:
        cut.touch(exist_ok=False)
    claim.unlink()
    after_bind, port = ready(group, 'server')
    assert after_bind != server and not cuts[0].exists()""")
replace_once(driver, "    p = one(PODS)\n    assert uid(pending)", """    after_ready, port = ready(group, 'server')
    assert len({server, after_bind, after_ready}) == 3 and not cuts[1].exists()
    server = after_ready
    print('PASS API SIGKILL after binding and readiness WAL syncs', after_bind, after_ready)
    p = one(PODS)
    assert uid(pending)""")
