#!/bin/sh
set -eu
if [ "$(id -u)" = 0 ]; then
    if [ -e /mmio.ko ]; then insmod /mmio.ko; fi
    mount -t ext4 /dev/vda /disk
    if grep -qw recovery=1 /proc/cmdline; then
        setuidgid tester sh /resilience recover
        umount /disk
    else
        # Initialize the disposable guest clock when no RTC driver is present.
        if [ "$(date +%s)" -lt 1000000000 ]; then date -u -s "@$(cat /boot-time)"; fi
        ip link set lo up
        chown -R 1000:1000 /tls /disk
        setuidgid tester sh /resilience first
        exit 1
    fi
    exit 0
fi
test "$(id -u)" = 1000
if [ "$1" = recover ]; then
    cd /disk
    printf alpha | cmp - service/identity
    printf gamma | cmp - fresh/identity
    test "$(ls -A fresh)" = identity
    cd fresh
    rc=0
    /s2 start beta </dev/null || rc=$?
    test "$rc" = 65
    printf gamma | cmp - identity
    /s2 start gamma </dev/null > result
    grep -qx 'ready gamma' result
    echo POWER_RECOVERY_PASS
    exit 0
fi

cd /tls
date -u
/peer &
peer=$!
until test -f listening; do sleep 0.05; done
export S1_PORT=18443
/s2 tls
rc=0
/s2 wrong-name || rc=$?
test "$rc" = 66
rc=0
G0_NO_CLIENT=1 /s2 tls || rc=$?
test "$rc" = 70
wait "$peer"
echo TLS_PASS

cd /disk
mkdir service fresh
mkfifo gate
cat > service/run <<'RUN'
#!/bin/sh
echo $$ > ../pid
exec /s2 start alpha <>../gate >>../events
RUN
chmod +x service/run
runsv service &
supervisor=$!
until grep -qx 'ready alpha' events 2>/dev/null; do sleep 0.05; done
old=$(cat pid)
printf alpha | cmp - service/identity
sv kill ./service
until test "$(wc -l < events)" = 2; do sleep 0.05; done
new=$(cat pid)
test "$old" != "$new"
test ! -d "/proc/$old"
test "$(readlink "/proc/$new/exe")" = /s2
printf 'ready alpha\nready alpha\n' | cmp - events
printf alpha | cmp - service/identity
sv exit ./service
wait "$supervisor"
echo "SERVICE_RESTART_PASS $old -> $new"

# No guest shutdown or extra sync between this readiness line and the cut.
cd fresh
exec /s2 start gamma <>../gate
