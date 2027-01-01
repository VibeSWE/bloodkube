#!/usr/bin/python3
"""Install, supervise, back up and restore one BloodKube node as an ordinary user.

Standard library only. Nothing here calls systemctl or loginctl, needs
privileges or uses the network. See README.md for the operator procedure.
"""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import select
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile

# The first four match the binary. 69 means the host cannot run the node.
USAGE, CONFLICT, FAILED, BUSY, DENIED, UNSUPPORTED = 64, 65, 70, 75, 77, 69
PYTHON = '/usr/bin/python3'
MARK = '# Managed by bkops. Put local changes in a drop-in (systemctl --user edit).\n'
MANIFEST = 'MANIFEST.json'
# Recreated on every start, or left over from an interrupted write.
TRANSIENT = ('workload/root', 'workload/pending', 'api/store.wal.next', 'storage.id.new')
# Random name of this state directory. Archives keep it, so a restore is accepted.
MARKER = 'storage.id'
# Layout owned by lanes/F/enrollment/enroll.py. Its keys stay out of archives.
STORE = 'credentials'
PEMS = ('ca.pem', *(f'{n}.{s}' for n in ('server', 'worker', 'admin') for s in ('pem', 'key')))
CLONE_NEWUSER, CLONE_NEWNET = 0x10000000, 0x40000000


class Fail(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(ok, code, message):
    if not ok:
        raise Fail(code, message)


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def digest(path):
    with open(path, 'rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def private(path):
    """Apply the binary's own rule for a state directory, and refuse a symlink."""
    st = os.lstat(path)
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077,
            BUSY, f'{path} must be a directory owned by you with mode 0700')


def call(binary, state, *args, stdin=b''):
    try:
        return subprocess.run([binary, *args], cwd=state, env={}, input=stdin,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except OSError as e:
        raise Fail(FAILED, f'cannot execute {binary}: {e}') from None


def checked(binary, state, *args, stdin=b''):
    done = call(binary, state, *args, stdin=stdin)
    if done.returncode:
        detail = done.stderr.decode(errors='replace').strip()
        code = done.returncode if 0 < done.returncode < 126 else FAILED
        raise Fail(code, f'bloodkube {args[0]} exited {done.returncode} {detail}'.strip())
    return done.stdout.decode(errors='replace').strip()


# --- storage identity -----------------------------------------------------

# Filesystems whose statfs ID is stable for the life of the filesystem and can
# be read without privileges. btrfs also mixes in the subvolume. tmpfs draws a
# new one for each mount.
FSID = ('btrfs', 'ext2', 'ext3', 'ext4', 'overlay', 'tmpfs', 'zfs')
FS_IOC_GETFSUUID = 0x80111500       # Linux 6.9


def mounted(fd):
    """Mount ID, mount point and filesystem type of an open directory."""
    info = Path(f'/proc/self/fdinfo/{fd}').read_text()
    number = re.search(r'^mnt_id:\s*(\d+)$', info, re.M)[1]
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields = line.split(' ')
        if fields[0] == number:
            point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), fields[4])
            return number, point, fields[fields.index('-')+1]
    raise Fail(BUSY, 'the storage is no longer mounted')


def filesystem(fd):
    """Name the filesystem by its own identity, never by device or mount point."""
    kind, value = mounted(fd)[2], ''
    if kind in FSID:
        number = os.fstatvfs(fd).f_fsid
        value = f'{number:016x}' if number else ''
    else:
        reply = bytearray(17)
        try:
            fcntl.ioctl(fd, FS_IOC_GETFSUUID, reply)
            value = bytes(reply[1:1+reply[0]]).hex()
        except OSError:     # older kernel, ask udev
            device = os.fstat(fd).st_dev
            with contextlib.suppress(OSError):
                for link in Path('/dev/disk/by-uuid').iterdir():
                    if link.stat().st_rdev == device:
                        value = link.name.replace('-', '').lower()
    require(re.fullmatch('[0-9a-f]+', value), UNSUPPORTED, f'cannot identify the {kind} filesystem of the state')
    return f'{kind}:{value}'


def marker(fd):
    """The name stored in a state directory, or None if it has none."""
    try:
        file = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
    except FileNotFoundError:
        return None
    with open(file, 'rb') as source:
        st, text = os.fstat(file), source.read(64)
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and re.fullmatch(rb'[0-9a-f]{32}\n', text),
            CONFLICT, f'{MARKER} is damaged')
    return text.decode().strip()


@contextlib.contextmanager
def opened(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        yield fd
    finally:
        os.close(fd)


def usable(fd):
    """One writable filesystem must hold the whole state.

    The identity below covers only that filesystem. A separate mount further
    down could go missing unnoticed and leave an empty directory behind.
    """
    require(not os.fstatvfs(fd).f_flag & os.ST_RDONLY, BUSY, 'the state storage is read-only')
    top = mounted(fd)[0]
    for name in ('api', 'workload', 'workload/claim'):
        try:
            part = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        except FileNotFoundError:
            continue
        try:
            require(mounted(part)[0] == top, CONFLICT, f'{name} is a separate mount, mount the whole state instead')
        finally:
            os.close(part)


def guard(fd, expected):
    """Refuse any directory except the recorded one on its recorded filesystem.

    BUSY means that the storage is not here now, so the service tries again.
    The filesystem goes first because an old copy may lie under the mount point.
    """
    name, _, kind = expected.partition(':')
    found = filesystem(fd)
    require(found == kind, BUSY, f'the state storage is missing or swapped: expected {kind}, found {found}')
    actual = marker(fd)
    require(actual, BUSY, f'the state storage is missing: no {MARKER} in this directory')
    require(actual == name, CONFLICT, f'another state directory is mounted here: expected {name}, found {actual}')
    usable(fd)


def label(state):
    """Return the recorded identity of a state directory, naming it if needed."""
    with opened(state) as fd:
        usable(fd)
        kind = filesystem(fd)
        if not marker(fd):
            temp = state/f'{MARKER}.new'
            temp.unlink(missing_ok=True)
            with open(temp, 'x') as file:
                file.write(secrets.token_hex(16)+'\n')
                file.flush()
                os.fsync(file.fileno())
            os.rename(temp, state/MARKER)
            os.fsync(fd)
        return f'{marker(fd)}:{kind}'


# --- installation ---------------------------------------------------------

def xdg(name, fallback):
    value = os.environ.get(name, '')
    return Path(value) if value.startswith('/') else Path.home()/fallback


def make(path):
    """Create private directories, and make each one durable."""
    if not path.is_dir():
        make(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
        sync(path.parent)


def recorded(text):
    """The storage identity in a unit. None for units that predate it."""
    found = re.search(r'^ExecStart=.* run --storage (\S+) ', text, re.M)
    return found and found[1]


def unit_text(release, state, mode, storage):
    tool = f'{PYTHON} -I -B {release}/bkops.py'
    return f'''{MARK}[Unit]
Description=BloodKube node
# Keep retrying after a loss. Permanent errors are excluded below.
StartLimitIntervalSec=0

[Service]
Type=exec
WorkingDirectory={state}
RuntimeDirectory=%N
RuntimeDirectoryMode=0700
UMask=0077
ExecStart={tool} run --storage {storage} {release}/bloodkube {mode}
ExecStop={tool} stop
# The supervisor does not handle SIGTERM, so systemd counts losing it that way
# as a clean exit. Only "always" restarts it. systemctl stop still stops it.
Restart=always
RestartSec=2
# Usage, identity conflict, unsupported host and bad credentials need a person.
# Missing storage (75) is retried, because it may be mounted later.
RestartPreventExitStatus={USAGE} {CONFLICT} {UNSUPPORTED} {DENIED}
# After a lost supervisor, clear its children before the next one starts.
KillMode=control-group
TimeoutStopSec=45
NoNewPrivileges=yes
LimitCORE=0

[Install]
WantedBy=default.target
'''


def publish(path, text):
    """Replace a file atomically. Leave identical content untouched."""
    if path.exists() and path.read_text() == text:
        return False
    for stale in path.parent.glob(f'.bkops-{path.name}.*'):
        stale.unlink()      # left by an interrupted install, the caller holds the lock
    fd, temp = tempfile.mkstemp(prefix=f'.bkops-{path.name}.', dir=path.parent)
    try:
        with open(fd, 'w') as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp, 0o644)
        os.rename(temp, path)
    except BaseException:
        os.unlink(temp)
        raise
    sync(path.parent)
    return True


@contextlib.contextmanager
def changing(library):
    """Allow one installation at a time."""
    make(library)
    with opened(library.resolve()) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def add_release(library, binary):
    """Copy the binary and this tool into a directory named by their content.

    A running node keeps its own release because upgrades never touch it.
    """
    sources = {'bloodkube': Path(binary), 'bkops.py': Path(__file__)}
    for stale in library.glob('.new-*'):
        shutil.rmtree(stale)
    staging = Path(tempfile.mkdtemp(prefix='.new-', dir=library))
    try:
        hashes = []
        for name, source in sources.items():
            shutil.copyfile(source, staging/name)
            os.chmod(staging/name, 0o500)
            sync(staging/name)
            hashes.append(digest(staging/name))
        release = library/hashlib.sha256(' '.join(hashes).encode()).hexdigest()[:16]
        if release.exists():
            require([digest(release/name) for name in sources] == hashes, CONFLICT,
                    f'{release} was modified, move it aside and install again')
            return release
        sync(staging)
        os.rename(staging, release)
        sync(library)
        return release
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def install(a):
    target = {'x86_64': 'linux/amd64', 'aarch64': 'linux/arm64'}.get(platform.machine())
    require(target, UNSUPPORTED, f'unsupported machine {platform.machine()}')
    require(os.geteuid() != 0, USAGE, 'run as the ordinary user that will own the node')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', a.unit), USAGE, 'invalid unit name')
    require(os.access(PYTHON, os.X_OK), UNSUPPORTED, f'{PYTHON} is required')
    binary = Path(a.binary).resolve()
    require(binary.is_file(), USAGE, f'{binary} is not a file')
    controllers = a.role == 'combined' and not a.api_only
    require(not controllers or a.node == 'n1', USAGE,
            'the controller profile only supports node n1 (or pass --api-only)')
    mode = '--controllers' if controllers else '--plain'

    state = Path(os.path.abspath(a.state or xdg('XDG_STATE_HOME', '.local/state')/'bloodkube'))
    library = Path(os.path.abspath(a.library or Path.home()/'.local/lib/bloodkube'))
    units = xdg('XDG_CONFIG_HOME', '.config')/'systemd/user'
    unit = units/f'{a.unit}.service'
    for path in (state, library):
        # Avoid systemd quoting, specifiers and variable expansion altogether.
        require(re.fullmatch(r'/[A-Za-z0-9/._@+-]+', str(path)), USAGE,
                f'{path} contains characters that are not supported in a unit')
    # Check what is already installed before changing anything.
    require(not unit.is_symlink(), CONFLICT, f'{unit} is a symlink')
    if unit.exists():
        old = unit.read_text()
        require(old.startswith(MARK), CONFLICT, f'{unit} was not written by bkops')
        require(f'\nWorkingDirectory={state}\n' in old, CONFLICT, f'{unit} uses another state directory')
        require(f'/bloodkube {mode}\n' in old, CONFLICT, f'{unit} uses another profile')
        # The unit is written last, so its state was complete. Never start over
        # in whatever directory is left when the storage is away.
        require(os.path.lexists(state/'identity'), BUSY, f'{state} is not initialized, is its storage mounted?')
        if recorded(old) and not a.accept_storage:
            with opened(state) as fd:
                guard(fd, recorded(old))
    if a.mount:
        # Find the nearest existing directory without creating any.
        nearest = next(path for path in (state, *state.parents) if os.path.lexists(path))
        with opened(nearest.resolve()) as fd:
            point = mounted(fd)[1]
        require(point == os.path.abspath(a.mount), BUSY,
                f'{state} would be stored on the mount {point}, not {a.mount}')

    make(state)
    private(state)
    with opened(state) as fd:
        usable(fd)
        filesystem(fd)
    identity = (a.cluster, a.node, a.role, target)
    checked(binary, state, 'plan', *identity)
    with changing(library):
        release = add_release(library, binary)
        print(checked(release/'bloodkube', state, 'apply', *identity))
        storage = label(state)
        make(units)
        changed = publish(unit, unit_text(release, state, mode, storage))

    print(f'state   {state}\nstorage {storage}\nrelease {release}\nunit    {unit} ({"written" if changed else "unchanged"})')
    ready = call(release/'bloodkube', state, 'doctor').returncode == 0
    if not ready:
        print(f'credentials are missing or invalid, enroll this node into {state} before starting')
    print(f'''next
  systemctl --user daemon-reload
  systemctl --user enable {a.unit}.service
  systemctl --user restart {a.unit}.service
  loginctl enable-linger        # once, so the node starts at boot without a login
  {PYTHON} -I -B {release}/bkops.py boot-check --unit {a.unit}''')


def boot_check(a):
    """Read what decides whether the node starts at boot. Changes nothing."""
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', a.unit), USAGE, 'invalid unit name')
    units = xdg('XDG_CONFIG_HOME', '.config')/'systemd/user'
    unit = units/f'{a.unit}.service'
    user = pwd.getpwuid(os.geteuid()).pw_name
    found = {}

    def installed():
        text = unit.read_text()
        require(text.startswith(MARK) and recorded(text), CONFLICT, f'{unit} has no storage guard, install again')
        found['state'] = Path(re.search(r'^WorkingDirectory=(.*)$', text, re.M)[1])
        found['storage'] = recorded(text)
        found['binary'] = Path(re.search(r'^ExecStart=.* (/\S+/bloodkube) ', text, re.M)[1])

    def release():
        folder = found['binary'].parent
        hashes = ' '.join(digest(folder/name) for name in ('bloodkube', 'bkops.py'))
        require(hashlib.sha256(hashes.encode()).hexdigest()[:16] == folder.name, CONFLICT, f'{folder} was modified')

    def storage():
        private(found['state'])
        with opened(found['state']) as fd:
            guard(fd, found['storage'])

    def credentials():
        checked(found['binary'], found['state'], 'doctor')

    def enabled():
        link = units/'default.target.wants'/unit.name
        require(link.is_symlink() and link.resolve() == unit.resolve(), BUSY, f'run systemctl --user enable {unit.name}')

    def lingering():
        require(Path('/var/lib/systemd/linger', user).exists(), BUSY, 'run loginctl enable-linger')

    failed = False
    for check in (installed, release, storage, credentials, enabled, lingering):
        try:
            check()
            print(f'ok      {check.__name__}')
        except (Fail, OSError) as e:
            failed = True
            print(f'failed  {check.__name__}: {e}')
            if check is installed:
                break
    require(not failed, BUSY, 'the node is not ready to start at boot')

# --- service entry points -------------------------------------------------

def control_path():
    directory = os.environ.get('RUNTIME_DIRECTORY', '')
    require(directory.startswith('/') and ':' not in directory, USAGE,
            'RUNTIME_DIRECTORY is not set, use this command through the unit')
    return Path(directory)/'control'


def isolate():
    """Give the node its own user and network namespaces with loopback up.

    The data plane refuses to program a network it does not own.
    """
    uid, gid = os.geteuid(), os.getegid()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        if libc.unshare(CLONE_NEWUSER | CLONE_NEWNET):
            raise OSError(ctypes.get_errno(), 'unshare')
        for name, value in (('setgroups', 'deny'), ('uid_map', f'0 {uid} 1'), ('gid_map', f'0 {gid} 1')):
            Path('/proc/self', name).write_text(value)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            request = struct.pack('16sH14x', b'lo', 0)
            flags = struct.unpack('16sH14x', fcntl.ioctl(s, 0x8913, request))[1]   # SIOCGIFFLAGS
            fcntl.ioctl(s, 0x8914, struct.pack('16sH14x', b'lo', flags | 1))       # SIOCSIFFLAGS, IFF_UP
    except OSError as e:
        raise Fail(UNSUPPORTED, f'unprivileged user and network namespaces are required: {e}') from None


def run(a):
    """Become the supervisor. exec keeps the PID, so systemd watches it directly."""
    require(os.geteuid() != 0, USAGE, 'run as an ordinary user')
    private('.')
    # The node uses only this working directory, which exec keeps. A later
    # mount or unmount at its path cannot redirect it.
    with opened('.') as fd:
        guard(fd, a.storage)
    control = control_path()
    control.unlink(missing_ok=True)
    os.mkfifo(control, 0o600)
    # EOF on stdin drains the node. Holding both ends open prevents that and
    # gives stop a way to reach the supervisor.
    fd = os.open(control, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    isolate()
    os.dup2(fd, 0)
    args = [a.binary, 'start'] + (['--controllers'] if a.controllers else [])
    os.execve(a.binary, args, {})


def drain():
    """Send the supervisor's quit command. False if none is listening."""
    try:
        fd = os.open(control_path(), os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:     # ENXIO with no reader, ENOENT before the first start
        return False
    try:
        return os.write(fd, b'q') == 1
    finally:
        os.close(fd)


def stop(_):
    """Drain, then wait. systemd kills the group as soon as ExecStop returns."""
    pid = os.environ.get('MAINPID', '')
    if not pid:
        return      # the supervisor is already gone
    try:
        fd = os.pidfd_open(int(pid))
    except ProcessLookupError:
        return
    if drain():
        select.select([fd], [], [])     # bounded by TimeoutStopSec


# --- backup and restore ---------------------------------------------------

@contextlib.contextmanager
def quiesced(state):
    """Hold the locks used by F, A and D. Nothing can run or start meanwhile."""
    held = []
    try:
        for path in (state, state/'api', state/'workload'):
            if path != state and not os.path.lexists(path):
                continue
            private(path)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            held.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fail(BUSY, f'{path} is in use, stop the node first') from None
        yield
    finally:
        for fd in held:
            os.close(fd)


def managed(state, name):
    """Recognize exactly the entries that enroll.py creates, without following them."""
    path = state/name
    if name in PEMS and path.is_symlink():
        return os.readlink(path) == f'{STORE}/current/{name}'
    if name != STORE or path.is_symlink() or not path.is_dir():
        return False
    for entry in path.iterdir():
        known = entry.is_symlink() if entry.name in ('current', 'current.new') else \
            re.fullmatch(r'gen-[0-9a-f]{32}', entry.name) and entry.is_dir() and not entry.is_symlink()
        require(known, CONFLICT, f'{name}/{entry.name} is not an enrollment file, move it elsewhere')
    return True


def inventory(state):
    """Return directories, files, omitted credentials and skipped leftovers.

    Anything else, including any other symlink, refuses the whole backup.
    """
    dirs, files, omitted, skipped = [], [], [], []

    def walk(prefix):
        with os.scandir(state/prefix) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                name = f'{prefix}/{entry.name}' if prefix else entry.name
                if name in TRANSIENT or name.startswith('.preflight-'):
                    skipped.append(name)
                elif managed(state, name):
                    omitted.append(name)
                elif entry.is_dir(follow_symlinks=False):
                    dirs.append(name)
                    walk(name)
                elif entry.is_file(follow_symlinks=False):
                    files.append(name)
                else:
                    raise Fail(CONFLICT, f'{name} is a symlink or special file, which a backup cannot hold')
    walk('')
    require(MANIFEST not in files, CONFLICT, f'{MANIFEST} is a reserved name')
    return dirs, files, omitted, skipped


def identity_of(state):
    try:
        intent, identity = ((state/name).read_text() for name in ('intent', 'identity'))
    except (FileNotFoundError, UnicodeDecodeError):
        intent = identity = ''
    require(identity and intent == identity, CONFLICT, 'the identity is missing, incomplete or inconsistent')
    return identity


class Hashing:
    """Hash exactly the bytes that pass through read."""
    def __init__(self, file):
        self.file, self.hash, self.size = file, hashlib.sha256(), 0

    def read(self, n=-1):
        data = self.file.read(n)
        self.hash.update(data)
        self.size += len(data)
        return data


def member(name, kind, mode, mtime=0, size=0):
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.mtime, info.size = kind, mode, mtime, size
    return info


def backup(a):
    state, output = Path(a.state).resolve(), Path(os.path.abspath(a.archive))
    parent = output.parent.resolve()
    require(state != parent and state not in parent.parents, USAGE, 'write the archive outside the state directory')
    require(not os.path.lexists(output), CONFLICT, f'{output} already exists')
    with quiesced(state):
        dirs, files, omitted, skipped = inventory(state)
        manifest = dict(format=1, identity=identity_of(state), omitted=omitted, dirs={}, files={})
        fd, temp = tempfile.mkstemp(prefix='.bkops-', dir=parent)   # mode 0600
        try:
            with open(fd, 'wb') as raw:
                with tarfile.open(fileobj=raw, mode='w', format=tarfile.PAX_FORMAT) as tar:
                    for name in dirs:
                        mode = stat.S_IMODE(os.lstat(state/name).st_mode) & 0o777
                        manifest['dirs'][name] = mode
                        tar.addfile(member(name, tarfile.DIRTYPE, mode))
                    for name in files:
                        source = os.open(state/name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                        with open(source, 'rb') as file:
                            st, data = os.fstat(source), Hashing(file)
                            mode = stat.S_IMODE(st.st_mode) & 0o777
                            tar.addfile(member(name, tarfile.REGTYPE, mode, int(st.st_mtime), st.st_size), data)
                        manifest['files'][name] = dict(mode=mode, size=data.size, sha256=data.hash.hexdigest())
                    # Written last, so a truncated archive has no manifest.
                    body = json.dumps(manifest, indent=1, sort_keys=True).encode()
                    tar.addfile(member(MANIFEST, tarfile.REGTYPE, 0o600, size=len(body)), io.BytesIO(body))
                raw.flush()
                os.fsync(raw.fileno())
            os.link(temp, output)       # unlike rename, never replaces a file
        finally:
            os.unlink(temp)
        sync(parent)
    for name in skipped:
        print(f'skipped transient {name}')
    print(f'backup {manifest["identity"]}\n{len(files)} files sha256:{digest(output)}\n{output}')
    for name in omitted:
        print(f'omitted credential {name}')
    if any(name.endswith('.key') for name in files):
        print('this archive contains private keys')


def unpack(archive, root):
    """Extract into an empty private directory and prove it matches the manifest."""
    dirs, files, manifest = {}, {}, None
    with tarfile.open(archive, mode='r:') as tar:
        for info in tar:
            name = info.name
            require(manifest is None, CONFLICT, 'data after the manifest')
            require(name and all(part not in ('', '.', '..') for part in name.split('/')) and '\0' not in name,
                    CONFLICT, f'unsafe path {name!r}')
            require(name not in dirs and name not in files, CONFLICT, f'repeated path {name!r}')
            if name == MANIFEST and info.isreg():
                require(info.size <= 64 << 20, CONFLICT, 'oversized manifest')
                manifest = json.loads(tar.extractfile(info).read())
            elif info.isdir():
                (root/name).mkdir(mode=0o700)
                dirs[name] = info.mode
            elif info.type == tarfile.REGTYPE and not info.issparse():
                # Parents must already exist as directories made above.
                with open(root/name, 'xb') as out:
                    data = Hashing(tar.extractfile(info))
                    shutil.copyfileobj(data, out)
                    out.flush()
                    os.fchmod(out.fileno(), info.mode & 0o777)
                    os.utime(out.fileno(), (info.mtime, info.mtime))
                    os.fsync(out.fileno())
                files[name] = dict(mode=info.mode, size=data.size, sha256=data.hash.hexdigest())
            else:
                raise Fail(CONFLICT, f'unsupported entry {name!r}')
    require(isinstance(manifest, dict), CONFLICT, 'the archive is incomplete')
    require(manifest.get('format') == 1, CONFLICT, 'unknown archive format')
    require(manifest.get('dirs') == dirs and manifest.get('files') == files, CONFLICT,
            'the archive does not match its manifest')
    require(identity_of(root) == manifest.get('identity'), CONFLICT, 'the archive identity is inconsistent')
    return dirs


def validate(root, binary):
    """Let the binary check identity and replay the WAL in the unpacked copy."""
    checked(binary, root, 'status')
    if (root/'api/store.wal').exists():
        checked(binary, root, 'store', 'api', stdin=b'[]')
    if call(binary, root, 'doctor').returncode:
        print('warning: credentials are missing, expired or invalid, enroll the node before starting',
              file=sys.stderr)


@contextlib.contextmanager
def unpacked(archive, binary, parent):
    staging = Path(tempfile.mkdtemp(prefix='.bkops-', dir=parent))      # mode 0700
    try:
        try:
            dirs = unpack(archive, staging)
        except (tarfile.TarError, EOFError, ValueError, KeyError, OSError) as e:
            raise Fail(CONFLICT, f'cannot read the archive: {e}') from None
        validate(staging, binary)
        for name in sorted(dirs, reverse=True):
            os.chmod(staging/name, dirs[name] & 0o777)
            sync(staging/name)
        sync(staging)
        yield staging
    finally:
        if staging.exists():
            for directory, _, _ in os.walk(staging):
                os.chmod(directory, 0o700)
            shutil.rmtree(staging)


def verify(a):
    with unpacked(a.archive, Path(a.binary).resolve(), None) as root:
        print(f'valid {identity_of(root)}')


def restore(a):
    state = Path(os.path.abspath(a.state))
    exists = os.path.lexists(state)
    if exists:
        private(state)
    require(not exists or not os.listdir(state), CONFLICT,
            f'{state} is not empty, move it aside before restoring')
    with unpacked(a.archive, Path(a.binary).resolve(), state.parent) as root:
        try:
            os.rename(root, state)      # replaces only an empty directory
        except OSError as e:
            raise Fail(CONFLICT, f'cannot publish {state}: {e}') from None
        sync(state.parent)
        print(f'restored {identity_of(state)}\n{state}')


def main():
    parser = argparse.ArgumentParser(prog='bkops', description=__doc__.split('\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)

    p = commands.add_parser('install', help='install or upgrade, safe to repeat')
    p.add_argument('binary')
    p.add_argument('cluster')
    p.add_argument('node')
    p.add_argument('role', choices=('combined', 'server', 'worker'))
    p.add_argument('--api-only', action='store_true', help='combined role without the controllers')
    p.add_argument('--state', help='default ~/.local/state/bloodkube')
    p.add_argument('--library', help='default ~/.local/lib/bloodkube')
    p.add_argument('--unit', default='bloodkube', help='unit name, default bloodkube')
    p.add_argument('--mount', metavar='DIR', help='refuse unless the state is stored on the mount at DIR')
    p.add_argument('--accept-storage', action='store_true',
                   help='record the current storage after moving the state on purpose')
    p.set_defaults(entry=install)
    p = commands.add_parser('boot-check', help='check that an installed node can start at boot')
    p.add_argument('--unit', default='bloodkube', help='unit name, default bloodkube')
    p.set_defaults(entry=boot_check)

    p = commands.add_parser('backup', help='archive a stopped node')
    p.add_argument('state')
    p.add_argument('archive')
    p.set_defaults(entry=backup)
    p = commands.add_parser('verify', help='test an archive without restoring it')
    p.add_argument('binary')
    p.add_argument('archive')
    p.set_defaults(entry=verify)
    p = commands.add_parser('restore', help='restore into a new or empty state directory')
    p.add_argument('binary')
    p.add_argument('archive')
    p.add_argument('state')
    p.set_defaults(entry=restore)

    p = commands.add_parser('run', help='used by the unit')
    p.add_argument('--storage', required=True)
    p.add_argument('binary')
    p.add_argument('--controllers', action='store_true')
    p.add_argument('--plain', dest='controllers', action='store_false')
    p.set_defaults(entry=run)
    p = commands.add_parser('stop', help='used by the unit')
    p.set_defaults(entry=stop)

    a = parser.parse_args()
    os.umask(0o077)
    try:
        a.entry(a)
    except Fail as e:
        print(f'bkops: {e}', file=sys.stderr)
        return e.code
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f'bkops: {e}', file=sys.stderr)
        return FAILED
    return 0


if __name__ == '__main__':
    sys.exit(main())
