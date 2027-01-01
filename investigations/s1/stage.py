"""Adapt S2 v0's standalone entry point in the temporary Blood package only."""
from pathlib import Path
import sys

src = Path(__file__).resolve().parent.parent / "s2"
out = Path(sys.argv[1])


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise SystemExit("S2 interface changed: " + old)
    return source.replace(old, new)


blood = (src / "main.blood").read_text()
blood = replace_once(blood, "namespace s2", "namespace sone")
blood = replace_once(blood, """pub fn main() fails { std.sys.IoError, std.Malformed } {
    provide { std.sys.Host, Linux } {
        let args = std.os.args()""", """fn run_oci(args: Vec<str>, current: str, stale: str, claim: str = "") needs { std.sys.Fs, std.sys.Stdio, Linux }
    fails { std.sys.IoError, std.Malformed } {
    if std.os.target() is .Linux {""")
# Extend the Linux service with owner.c and pause after the interrupted reader.
blood = replace_once(blood, '    fn park() = "s2_park"\n', """    fn park() = "s2_park"
    fn guard(cut: i32) = "s3_guard"
    fn adopted() -> i32 = "s3_adopted"
    fn owner_listen(pid: i32) = "s3_owner_listen"
    fn owner_serve(claim: [u8], record: [u8]) = "s3_owner_serve"
    fn owner_reply(record: [u8]) = "s3_owner_reply"
    fn owner_request(resume: i32, claim: [u8], id: [u8]) -> i32 = "s3_owner_request"
""")
first = '''        log.push_byte(Linux.next())
        std.sys.write_text("snapshot", "${id}|${log.to_str()?}|running")?
        Linux.worker("pod/2", 1, "${id}|A|running")
'''
blood = replace_once(blood, first, '''        if Linux.adopted() == 1 {
            // A is already consumed. Never release another byte to reconstruct it.
            if std.sys.Fs.read_text("snapshot")? != "${id}|A|running" {
                fail std.Malformed { at: 0 }
            }
            log.push_byte(65)
        } else {
''' + "".join("    " + line for line in first.splitlines(True)) + '''        }
        if !claim.is_empty() { owner_pause(claim, "${id}|A|running", pid)? }
''')
blood = replace_once(blood, '"pod/2|${pid}"', '"${current}|${pid}"')
blood = replace_once(blood, 'Linux.worker("pod/1",', 'Linux.worker(stale,')
if blood.count('Linux.worker("pod/2",') != 3:
    raise SystemExit("S2 reader interface changed")
blood = blood.replace('Linux.worker("pod/2",', 'Linux.worker(current,')
(out / "runtime.blood").write_text(blood)
native = (src / "native.c").read_text()
native = replace_once(native, "    CHECK(pipe2(output, O_CLOEXEC));", """    CHECK(pipe2(output, O_CLOEXEC));
    extern int s3_standby(int input[2], int output[2]);
    probe = s3_standby(input, output);
    if (probe > 0) return probe;""")
# An inert hook between the budget check and the first gate byte.
launched = '    fprintf(stderr, "anchor=%d probe=%d %s\\n", getpid(), probe, DIGEST);\n'
native = replace_once(native, launched, launched + """    extern void s3_launched(void);
    s3_launched();
""")
(out / "native.c").write_text(replace_once(native, '"s2", arg,', '"sone", "oci-worker", arg,'))

# Stage the shared version and DTOs without duplicating their definitions.
for name in ("lib.blood", "s3_v0.blood"):
    source = (src.parent.parent / name).read_text()
    (out / name).write_text(replace_once(source, "namespace bloodkube", "namespace sone"))
