case "$1" in
 arm64) image=sha256:65630931ba8c125ada0ab8cdfc8ee3f62f9636b139b2445c09e0c8f3840a8731 ;;
 amd64) image=sha256:69deb0bfb1a22637af0af917ab48b0c09a702b520fd186cb283edc18cc0c60ed ;;
 *) exit 2 ;;
esac
