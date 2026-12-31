// S1-style binding. One outstanding loopback request per server process.
#include <arpa/inet.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <signal.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

#if OPENSSL_VERSION_MAJOR != 3 || OPENSSL_VERSION_MINOR != 5 || \
    (OPENSSL_VERSION_PATCH != 10 && OPENSSL_VERSION_PATCH != 4)
#error "Lane F requires OpenSSL 3.5"
#endif

static SSL_CTX *ctx;
static SSL *session;
static int listener, conn;
static char cluster[64], hostname[80];

static int field(X509 *cert, int nid, char *out, size_t cap) {
    X509_NAME *name = X509_get_subject_name(cert);
    int i = X509_NAME_get_index_by_NID(name, nid, -1);
    if (i < 0 || X509_NAME_get_index_by_NID(name, nid, i) >= 0) return 0;
    ASN1_STRING *s = X509_NAME_ENTRY_get_data(X509_NAME_get_entry(name, i));
    int n = ASN1_STRING_length(s);
    if (n <= 0 || (size_t)n >= cap || memchr(ASN1_STRING_get0_data(s), 0, n)) return 0;
    memcpy(out, ASN1_STRING_get0_data(s), n);
    out[n] = 0;
    return 1;
}

static int scoped(X509 *cert, int server, char *cn) {
    char org[64];
    return cert && X509_check_ca(cert) == 0 &&
        X509_get_extended_key_usage(cert) == (server ? XKU_SSL_SERVER : XKU_SSL_CLIENT) &&
        field(cert, NID_organizationName, org, sizeof(org)) && !strcmp(org, cluster) &&
        field(cert, NID_commonName, cn, 96);
}

// Never let a credential loader prompt on the supervisor control stream.
static int no_password(char *buf, int size, int rwflag, void *user) {
    (void)buf; (void)size; (void)rwflag; (void)user;
    return 0;
}

int fh_credentials(int role, const char *id, size_t len, const char *node, size_t n) {
    int server = role == 1, admin = role == 2;
    signal(SIGPIPE, SIG_IGN);
    if (len >= sizeof(cluster) || n > 63 || !OPENSSL_init_ssl(OPENSSL_INIT_NO_LOAD_CONFIG, NULL)
        || OpenSSL_version_num() != OPENSSL_VERSION_NUMBER) return 0;
    memcpy(cluster, id, len);
    cluster[len] = 0;
    snprintf(hostname, sizeof(hostname), "%s.bk.test", cluster);
    char wanted[96], cn[96];
    snprintf(wanted, sizeof(wanted), "%s:%.*s", server ? "server" : "system:node", (int)n, node);
    if (admin) strcpy(wanted, "admin");
    SSL_CTX_free(ctx);
    ctx = SSL_CTX_new(server ? TLS_server_method() : TLS_client_method());
    if (!ctx) return 0;
    SSL_CTX_set_default_passwd_cb(ctx, no_password);
    if (!SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION) ||
        !SSL_CTX_load_verify_locations(ctx, "ca.pem", NULL) ||
        !SSL_CTX_use_certificate_file(ctx, server ? "server.pem" : admin ? "admin.pem" : "worker.pem", SSL_FILETYPE_PEM) ||
        !SSL_CTX_use_PrivateKey_file(ctx, server ? "server.key" : admin ? "admin.key" : "worker.key", SSL_FILETYPE_PEM) ||
        !SSL_CTX_check_private_key(ctx)) return 0;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER | SSL_VERIFY_FAIL_IF_NO_PEER_CERT, NULL);
    X509 *cert = SSL_CTX_get0_certificate(ctx);
    X509_STORE_CTX *v = X509_STORE_CTX_new();
    int ok = v && X509_STORE_CTX_init(v, SSL_CTX_get_cert_store(ctx), cert, NULL)
        && X509_verify_cert(v) == 1 && scoped(cert, server, cn) && !strcmp(cn, wanted)
        && (!server || X509_check_host(cert, hostname, 0,
            X509_CHECK_FLAG_NEVER_CHECK_SUBJECT | X509_CHECK_FLAG_NO_WILDCARDS, NULL) == 1);
    X509_STORE_CTX_free(v);
    return ok;
}

static struct sockaddr_in local(int port) {
    return (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(port),
                                .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
}

// The test link is a two-host documentation subnet inside the G1 VM.
// Never use a wildcard or fall back to another interface.
static int test_listener = -1;

int fh_listen(int test_link) {
    if (test_link) {
        struct sockaddr_in test = local(6443);
        test.sin_addr.s_addr = htonl(0xc0000202);
        test_listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
        int one = 1;
        if (test_listener < 0 ||
            setsockopt(test_listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) ||
            setsockopt(test_listener, SOL_SOCKET, SO_BINDTODEVICE, "eth0", sizeof("eth0")) ||
            bind(test_listener, (void *)&test, sizeof test) || listen(test_listener, 8))
            return -1;
    }
    struct sockaddr_in addr = local(0);
    socklen_t n = sizeof(addr);
    listener = socket(AF_INET, SOCK_STREAM, 0);
    if (listener < 0 || bind(listener, (void *)&addr, n) || listen(listener, 8) ||
        getsockname(listener, (void *)&addr, &n)) return -1;
    return ntohs(addr.sin_port);
}

static int begin(void) {
    struct timeval t = {2, 0};
    session = SSL_new(ctx);
    return session && !setsockopt(conn, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof(t))
        && !setsockopt(conn, SOL_SOCKET, SO_SNDTIMEO, &t, sizeof(t))
        && SSL_set_fd(session, conn);
}

static void finish(void) {
    SSL_free(session);
    close(conn);
}

static int incoming(int timeout) {
    struct pollfd fds[] = {{listener, POLLIN, 0}, {test_listener, POLLIN, 0}};
    int rc = poll(fds, 2, timeout);
    if (rc <= 0) return rc;
    if (fds[0].revents & POLLIN) return listener;
    if (fds[1].revents & POLLIN) return test_listener;
    return -1;
}

int fh_receive(char *out, size_t cap) {
    int fd = incoming(-1);
    if (fd < 0) return -1;
    struct sockaddr_in peer;
    socklen_t len = sizeof peer;
    conn = accept(fd, (void *)&peer, &len);
    if (conn >= 0 && fd == test_listener && peer.sin_addr.s_addr != htonl(0xc0000201)) {
        close(conn);
        return 0;
    }
    if (conn < 0) return -1;
    char cn[96];
    if (begin() && SSL_accept(session) == 1 &&
        scoped(SSL_get0_peer_certificate(session), 0, cn)) {
        size_t n = strlen(cn);
        if (n < cap && !strpbrk(cn, " \r\n\t")) {
            memcpy(out, cn, n);
            out[n++] = 32;
            while (n < cap && SSL_read(session, out+n, 1) == 1) {
                if (out[n++] == '\n') return n;
            }
        }
    }
    finish();
    return 0;
}

// Transfer this verified connection to the integrated watch loop.
SSL *fh_session(void) { return session; }

int fh_reply(const char *msg, size_t n) {
    int ok = SSL_write(session, msg, n) == (int)n;
    SSL_shutdown(session);
    finish();
    return ok;
}

// The loopback client shares worker and admin transport verification.
static int connected(int port) {
    char cn[96];
    struct sockaddr_in addr = local(port);
    if (!begin() || connect(conn, (void *)&addr, sizeof addr)) return 0;
    SSL_set_hostflags(session, X509_CHECK_FLAG_NEVER_CHECK_SUBJECT | X509_CHECK_FLAG_NO_WILDCARDS);
    return SSL_set1_host(session, hostname) && SSL_connect(session) == 1 &&
        scoped(SSL_get0_peer_certificate(session), 1, cn) && !strncmp(cn, "server:", 7);
}

// Read complete responses, or stop a bounded watch on an event boundary.
static int response(char *out, size_t cap, int count) {
    size_t used = 0, scan = 0;
    int body = 0;
    while (used < cap) {
        int n = SSL_read(session, out+used, cap-used);
        if (n <= 0) {
            if (SSL_get_error(session, n) != SSL_ERROR_ZERO_RETURN) return -1;
            if (count > 0 && used >= 13 && !memcmp(out, "HTTP/1.1 200 ", 13)) return -1;
            return (int)used;
        }
        used += n;
        if (count <= 0) continue;
        for (; scan < used; scan++) {
            if (!body) {
                if (scan >= 3 && !memcmp(out+scan-3, "\r\n\r\n", 4)) body = 1;
            } else if (out[scan] == '\n' && !--count) return (int)scan+1;
        }
    }
    return -1;
}

#include <openssl/rand.h>

// Decode the packaged command's bounded v5 stdout and success frames.
// Keep the HTTP header for the Blood client's normal error handling.
static int inspection(char *out, size_t n, const char *key) {
    if (n < 13 || memcmp(out, "HTTP/1.1 101 ", 13)) return (int)n;
    char *end = strstr(out, "\r\n\r\n");
    if (!end) return -1;
    char challenge[80], line[80];
    unsigned char hash[EVP_MAX_MD_SIZE], accept[32];
    unsigned int size;
    int len = snprintf(challenge, sizeof challenge, "%s258EAFA5-E914-47DA-95CA-C5AB0DC85B11", key);
    if (len != 60 || !EVP_Digest(challenge, len, hash, &size, EVP_sha1(), NULL) || size != 20 ||
        EVP_EncodeBlock(accept, hash, size) != 28) return -1;
    snprintf(line, sizeof line, "\r\nSec-WebSocket-Accept: %s\r\n", accept);
    if (!strstr(out, line) || !strstr(out, "\r\nSec-WebSocket-Protocol: v5.channel.k8s.io\r\n")) return -1;
    unsigned char *p = (unsigned char *)(end+4);
    size_t header = (size_t)(end+4-out);
    static const char status[] = "{\"kind\":\"Status\",\"apiVersion\":\"v1\",\"status\":\"Success\"}";
    if (n < header+3 || p[0] != 0x82 || p[1] < 2 || p[1] > 125 || p[2] != 1) return -1;
    size_t bytes = p[1]-1;
    if (n != header+3+bytes+3+sizeof status-1+4) return -1;
    unsigned char *s = p+3+bytes;
    if (s[0] != 0x82 || s[1] != sizeof status || s[2] != 3 ||
        memcmp(s+3, status, sizeof status-1) || memcmp(out+n-4, "\x88\x02\x03\xe8", 4)) return -1;
    memmove(p, p+3, bytes);
    return (int)(header+bytes);
}

int fh_request(int port, const char *method, size_t m, const char *path, size_t len,
               const char *data, size_t bytes, int mode, char *out, size_t cap) {
    char request[1024], upgrade[256] = "", key[25] = "";
    if (mode == -1) {
        unsigned char nonce[16];
        if (RAND_bytes(nonce, sizeof nonce) != 1 ||
            EVP_EncodeBlock((unsigned char *)key, nonce, sizeof nonce) != 24) return -1;
        snprintf(upgrade, sizeof upgrade, "Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                 "Sec-WebSocket-Protocol: v5.channel.k8s.io\r\nSec-WebSocket-Key: %s\r\n", key);
    }
    int size = snprintf(request, sizeof request,
        "%.*s %.*s HTTP/1.1\r\nHost: %s\r\nConnection: %s\r\n%s"
        "Content-Type: application/json\r\nContent-Length: %zu\r\n\r\n",
        (int)m, method, (int)len, path, hostname, mode == -1 ? "Upgrade" : "close", upgrade, bytes);
    if (size <= 0 || (size_t)size >= sizeof request || cap < 2) return -1;
    conn = socket(AF_INET, SOCK_STREAM, 0);
    if (conn < 0) return -1;
    int result = -1;
    if (connected(port) && SSL_write(session, request, size) == size &&
        (!bytes || SSL_write(session, data, bytes) == (int)bytes)) {
        result = response(out, cap-1, mode);
        if (result > 0 && mode == -1) {
            out[result] = 0;
            result = inspection(out, result, key);
        }
    }
    finish();
    return result;
}

int fh_get(int port, const char *path, size_t len, char *out, size_t cap) {
    return fh_request(port, "GET", 3, path, len, NULL, 0, 0, out, cap);
}

// Permit a pending scheduler to retry without an incoming API request.
int fh_incoming(void) {
    return incoming(500);
}
