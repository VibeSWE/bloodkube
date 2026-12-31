#include <arpa/inet.h>
#include <errno.h>
#include <openssl/ssl.h>
#include <stdint.h>
#include <stdlib.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

int32_t s1_reexec(void) {
#ifdef __APPLE__
    char path[4096];
    uint32_t n = sizeof path;
    if (_NSGetExecutablePath(path, &n)) return ENAMETOOLONG;
#else
    const char *path = "/proc/self/exe";
#endif
    execl(path, path, "child", (char *)NULL);
    return errno;
}

// Fixture only. No system trust, DNS, config file or external provider needed.
int32_t s1_tls(int32_t wrong_name) {
    const char *value = getenv("S1_PORT");
    char *end;
    long port = value ? strtol(value, &end, 10) : 0;
    if (port < 1 || port > 65535 || *end) return 64;
    struct sockaddr_in peer = { .sin_family = AF_INET, .sin_port = htons(port),
                                .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    if (!OPENSSL_init_ssl(OPENSSL_INIT_NO_LOAD_CONFIG, NULL)) return 70;
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    SSL *ssl = NULL;
    int fd = socket(AF_INET, SOCK_STREAM, 0), result = 70;
    if (!ctx || fd < 0 || !SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION) ||
        !SSL_CTX_load_verify_file(ctx, "trust.pem")) goto done;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    ssl = SSL_new(ctx);
    if (!ssl || !SSL_set1_host(ssl, wrong_name ? "wrong.invalid" : "localhost") ||
        !SSL_set_fd(ssl, fd) || connect(fd, (void *)&peer, sizeof peer)) goto done;
    if (SSL_connect(ssl) == 1) {
        if (SSL_get_verify_result(ssl) == X509_V_OK && SSL_write(ssl, "ok", 2) == 2)
            result = 0;
        SSL_shutdown(ssl);
    } else {
        long error = SSL_get_verify_result(ssl);
        if (error == X509_V_ERR_HOSTNAME_MISMATCH) result = 66;
        if (error == X509_V_ERR_DEPTH_ZERO_SELF_SIGNED_CERT) result = 67;
    }
done:
    SSL_free(ssl);
    SSL_CTX_free(ctx);
    if (fd >= 0) close(fd);
    return result;
}
