# OCI image provider

oci.c imports a local OCI image layout and executes its command without a
registry or runtime daemon. Link with `-larchive -ljson-c -lcrypto`.
libarchive needs built-in gzip and zstd. The kernel needs openat2 (5.6).

`oci_prepare(layout, overrides)` unpacks into the existing empty directory
`root` in the working directory. `oci_exec()` runs in a forked child after
chroot and replaces it. Failures print a message starting with `oci:`. Prepare
exits 1. Exec exits 127 if the command or its directory is missing, else 126.

## Verification

Every blob read is checked for size and SHA-256. Every layer is then
decompressed, checked against its diff_id and scanned for unsupported entries
before root is modified. A later failure, such as a full disk, can leave root
partially populated. The caller discards it.

Exactly one image must match the host: linux/amd64 (baseline) or linux/arm64
(v8). Nested indexes are followed. Other platforms and attestations are
skipped and may lack blobs. Layers may be plain, gzip or zstd tar, with OCI or
Docker media types. Entry paths and hard links containing `..` are refused.
Symlinked parents resolve inside root.

## Command

Overrides have the form `{"entrypoint":["sh"],"args":["-c","date"]}`. An empty
or missing array inherits the image's Entrypoint or Cmd. As in Kubernetes, an
entrypoint override without args does not inherit Cmd. Env and WorkingDir come
from the image. Missing PATH and HOME get defaults, and a missing WorkingDir
is created. Exec resets signal handlers, the signal mask and umask.

## Differences from a full runtime

- Everything belongs to the importing user, which is container root under a
  single-ID mapping. Recorded owners are dropped. A non-root User is refused.
- Set-ID bits are dropped. Directories always keep owner rwx so that an
  unprivileged caller can remove them. Directory times and the recorded mode
  of root itself are not applied.
- security.capability and security.selinux attributes are dropped. user.*
  attributes on files and directories are kept. All others are refused, as are
  ACLs, file flags, device nodes, sockets and AUFS metadata.
- Volumes, ExposedPorts, Healthcheck, StopSignal and Labels have no effect.
- /proc, /dev, /etc/hosts and /etc/resolv.conf are left to the caller.
- Signatures, sizes of unpacked content and durability are not handled.
