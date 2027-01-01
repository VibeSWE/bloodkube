# Sourced by vm.sh inside its private build directory.
cc -Ivendor/include resilience/peer.c vendor/lib/libs1{ssl,crypto}.a -pthread -ldl -o guest/peer
mkdir guest/tls guest/disk
(
    cd guest/tls
    since=$(date -u -d "10 minutes ago" +%Y%m%d%H%M%SZ)
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -subj /CN=fixture -not_before "$since" -days 2 -keyout ca.key -out trust.pem
    for name in server client; do
        openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
            -subj "/CN=$name" -keyout "$name.key" -out req
        echo "extendedKeyUsage=${name}Auth" > extensions
        if [[ $name == server ]]; then echo subjectAltName=DNS:localhost >> extensions; fi
        openssl x509 -req -in req -CA trust.pem -CAkey ca.key -not_before "$since" -days 1 \
            -extfile extensions -out "$name.pem"
    done
    rm ca.key req extensions
)
date -u +%s > guest/boot-time
cp resilience/guest.sh guest/resilience
if [[ $console == ttyAMA0 ]]; then
    cp "${VIRTIO_MMIO:-/usr/lib/modules/$(uname -r)/kernel/drivers/virtio/virtio_mmio.ko}" guest/mmio.ko
fi
truncate -s 64M disk.raw
mkfs.ext4 -q -E lazy_itable_init=0,lazy_journal_init=0 disk.raw
