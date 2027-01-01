// Single-use guest-side mTLS test peer for the G0 client protocol.
#include <arpa/inet.h>
#include <assert.h>
#include <fcntl.h>
#include <openssl/ssl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    alarm(20);
    signal(SIGPIPE, SIG_IGN);
    SSL_CTX *ctx = SSL_CTX_new(TLS_server_method());
    assert(ctx && SSL_CTX_use_certificate_chain_file(ctx, "server.pem"));
    assert(SSL_CTX_use_PrivateKey_file(ctx, "server.key", SSL_FILETYPE_PEM));
    assert(SSL_CTX_load_verify_file(ctx, "trust.pem"));
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER | SSL_VERIFY_FAIL_IF_NO_PEER_CERT, NULL);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {.sin_family=AF_INET, .sin_port=htons(18443),
                              .sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
    assert(bind(fd, (void *)&addr, sizeof addr) == 0 && listen(fd, 4) == 0);
    assert(close(creat("listening", 0600)) == 0);
    for (int i = 0; i < 3; i++) {
        int conn = accept(fd, NULL, NULL);
        SSL *s = SSL_new(ctx);
        assert(conn >= 0 && s && SSL_set_fd(s, conn));
        int ok = SSL_accept(s);
        if (i == 0) {
            char msg[2];
            assert(ok == 1 && SSL_get_verify_result(s) == X509_V_OK);
            assert(SSL_read(s, msg, 2) == 2 && !memcmp(msg, "ok", 2));
            assert(SSL_write(s, "\1", 1) == 1);
            printf("mutual TLS %s\n", SSL_get_version(s));
            SSL_shutdown(s);
        } else {
            assert(ok != 1);
            if (i == 2) assert(!SSL_get0_peer_certificate(s));
        }
        SSL_free(s);
        close(conn);
    }
    SSL_CTX_free(ctx);
    close(fd);
}
