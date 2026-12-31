# S1 host spike · fixture v0

**One ELF per glibc target works for this probe.** Both link OpenSSL statically and run offline. They still need the system ELF loader, glibc and mounted procfs for self-exec. S1's clean-host gate remains open on native amd64. No G0, service manager, OCI runtime or production TLS qualification is implied.

| Evidence | arm64 | amd64 |
|---|---|---|
| macOS cross-build, two matching builds each | [manifest](evidence/arm64.manifest), GLIBC through 2.38 | [manifest](evidence/amd64.manifest), GLIBC through 2.34 |
| Linux 6.17.8 OrbStack VM on Apple silicon | [native ISA](evidence/arm64.log) | [translated](evidence/amd64.log) |
| Target syscalls in a separate Ubuntu container | [arm64 trace](evidence/arm64.strace) | unavailable, no native CPU or x86 strace in the tested images |

Version requirements come from ELF symbol versions. Older distributions and musl remain untested. The VM used tmpfs. A process restart here does not establish persistence over power loss, filesystem failure or reboot.

## Reproduce on the Pro

From the repository root on macOS 26.6.2 arm64, with Blood 0.0.28 (#43475fb3, store vintage #b6a0044a), Homebrew LLVM and LLD 23.1.7, existing OrbStack and cached images only. The scripts use the installed absolute Blood path (override with BLOOD), require the exact version and stage the nested package with local archives in an ignored temporary directory. Run the nested tests through build.sh so those inputs are present. No dependency fetch or image pull. Use a fresh sysroot destination for each extraction.

```sh
"$HOME/.blood/bin/blood" check
BLOOD_NO_VERDICT_CACHE=1 "$HOME/.blood/bin/blood" test
cd investigations/s1
set -e
for arch in arm64 amd64; do
  ./sysroot.sh "$arch" ".blood/clean/$arch"
  ./build.sh "$arch" ".blood/clean/$arch"
  /opt/homebrew/opt/llvm/bin/llvm-readelf -dV ".blood/work/$arch-host"
  ./exercise.sh "$arch"
done
./trace-arm.sh
./build.sh darwin
python3 probe.py .blood/work/darwin-host
```

Root check and test passed (1 executed uncached). The native Darwin build ran nested blood check and blood test (1 executed, passed) and the [Darwin harness](evidence/darwin.log) passed with TLS 1.2. Its Homebrew openssl@3.5 objects warned about macOS 26 vs the 15 deployment target. This only covers the current Mac. Linux tests ran the actual cross-built executables. No Linux Blood compiler ran here.

Build inputs in images.sh are local image IDs for rust:1-trixie and tinybirdco/tinybird-local:latest. The latter supplies Ubuntu development files for this experiment only. The trace uses the pinned local exeuntu image in trace-arm.sh. Binary outputs stay in .blood/work. Package input details and SHA-256 values are in each manifest. The first direct cross-link of even `namespace sone` with `pub fn main() {}` and `blood build sone.main --offline --target aarch64-unknown-linux-gnu -o host` failed with missing Scrt1.o and -lc, likewise x86_64-unknown-linux-gnu. The BLOOD_CC clang wrapper supplies the extracted sysroot. Omitting arm64's extra static archives reproduces undefined inflate and ZSTD symbols.

## Expected and observed

The harness uses a private temporary working directory, umask 077 and a single writer. The supervisor supplies the cluster ID. It generates disposable TLS material outside the target using the OpenSSL CLI and serves only 127.0.0.1 on an ephemeral port. Python, CLI and strace are test tools. The target receives only absent PATH, HOME, cache and OpenSSL paths plus the TLS port when needed. Docker disables external networking, drops capabilities, uses uid 65534, a read-only root, an empty loader cache and writable temporary storage. No service is registered.

* `exec` must become `child` with the same PID. Both Linux logs match. The Linux bridge uses execl on /proc/self/exe. Darwin resolves its own path separately.
* `start alpha` writes exact bytes before readiness and blocks on supervisor stdin. SIGKILL after readiness, then start again. Both runs preserved alpha, replaced the inode while the old descriptor still read alpha and left no temp sibling. Blood's Fs.write_durable with Stable stages an exclusive sibling. The arm trace confirms successful file fsync, close, renameat and parent fsync in order. A post-rename sync failure could leave a published file. There is no concurrent bootstrap arbitration or hostile-directory protection.
* `start beta` twice must exit 65 with identity mismatch and leave alpha and its inode intact. Both did. This fixture stores a non-secret identifier only.
* `tls` must deliver “ok” to the trusted peer. Both Linux runs negotiated TLS 1.3. `wrong-name` with the same trusted certificate returned 66 (hostname mismatch). Replacing trust.pem with an unrelated certificate returned 67 (self-signed peer untrusted). Setup failures return 70 and cannot satisfy either assertion.
* The arm trace contains nine target launches, one self-exec, no fork/clone/helper, and three loopback connects only. The loader probes preload and opens the empty cache, then loads system libc. TLS also opens trust.pem and may read /etc/localtime. No downloaded data, module or user cache was needed. The amd64 sandbox shows offline operation but cannot exclude absolute helper paths without tracing.

## Second host and remaining S1 checks

On each disconnected clean Linux machine with loopback, procfs, compatible glibc, Python 3 with ssl, OpenSSL 3 CLI, binutils and strace already available, place the corresponding ELF in .blood/work alongside this fixture as on the Pro. No compiler or provider development files are needed to exercise it. Run as an ordinary user from investigations/s1 on a local disk. The trace requires permission to trace one's own children.

```sh
set -eu
case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64 ;;
  *) exit 2 ;;
esac
host=".blood/work/$arch-host"
grep "  $host$" "evidence/$arch.manifest" | sha256sum -c -
readelf -lWdV "$host"
mkdir -p .blood/disk
TMPDIR="$PWD/.blood/disk" ./trace.sh "$host" > ".blood/$arch.native"
cat ".blood/$arch.native"
```

Compare against the assertions above. Inspect every exec, clone/fork, open, sync, rename and connection. trace.sh selects target PID logs after exec and omits harness setup. Any additional child creation requires inspecting its full trace before accepting. Record kernel, CPU, libc, mount and results separately. For an independent native build with the same Blood revision, clang, file, glibc headers and static development archives already present, run `./build.sh "$arch"` then `python3 probe.py ".blood/work/$arch-host"`. This native build path is unverified. It assumes Debian multiarch library directories (override LIBDIR) and the compression dependencies in the manifests. Compare shipped digests before rebuilding.

## Provider and S2 handoff

S1 used the documented Blood Ffi Link c_sources, lib_dirs and libs plus two allowlisted extern service calls. Local uniquely named .a copies prevent accidentally selecting shared libssl or libcrypto. The C client binds TCP, OpenSSL initialization without config, context and session lifetime, explicit trust, peer and DNS-name verification, handshake, write, error mapping and cleanup. No Blood pre-alpha TLS or new crypto. TLS server bindings, client authentication, key rotation, SNI for virtual hosts, deadlines and production error handling remain with S1/F.

The cached OpenSSL 3.5.7 and Ubuntu 3.0.2 builds prove the link path only. Before shipping, F should select one supported patched provider line for both targets, verify sources and archive hashes, record build options and an SBOM, review Apache-2.0 license and notices for OpenSSL, zlib and zstd redistribution terms, Blood runtime notices and system glibc obligations. Track upstream and distro advisories, rebuild and redistribute both ELFs on security updates, then rerun rejection, dependency and native trace checks. System libssl updates cannot patch these embedded copies.

For S2, `oci CLUSTER` uses the same identity check and calls `sone.embedded_oci(cluster: str) -> u8` in process with the private data directory as cwd. Exit 78 means unavailable and is asserted today. Replace that body with the architecture-specific embedded probe, include its Blood source in the staged package, declare any needed effects at the entry point, and record the embedded image digest in each manifest. Return 0 on successful completion and propagate failures. Replace the stub assertion with S2's log, exit and cleanup checks and rerun both architectures before integration.
