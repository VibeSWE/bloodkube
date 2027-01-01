// One bounded HTTP/1.1 request per authenticated F connection. Blood
// validates the headers and authorizes the request before registering a watch.
#define _GNU_SOURCE
#include <openssl/ssl.h>
#include <poll.h>
#include <string.h>
#include <unistd.h>

extern SSL *fh_session(void);
extern int fh_receive(char *, size_t);
extern int fh_reply(const char *, size_t);

int fh_head(char *out, size_t cap) {
    int n = fh_receive(out, cap);
    if (n <= 0) return n;
    SSL *s = fh_session();
    while ((size_t)n < cap && SSL_read(s, out+n, 1) == 1) {
        n++;
        if (n >= 4 && !memcmp(out+n-4, "\r\n\r\n", 4))
            return memchr(out, 0, n) ? 1 : n;
    }
    return 1; // malformed, still owns the connection for a 400
}

int fh_body(char *out, size_t len) {
    while (len) {
        int n = SSL_read(fh_session(), out, len);
        if (n <= 0 || memchr(out, 0, n)) return 0;
        len -= n;
        out += n;
    }
    return 1;
}

// kubectl create --raw streams stdin. Only plain hex lengths and a final
// empty trailer are supported. Bound framing work as well as decoded bytes.
int fh_chunks(char *out, size_t cap) {
    size_t total = 0;
    for (int count = 0; count <= 256; count++) {
        size_t size = 0;
        char b, term[2];
        for (int i = 0; ; i++) {
            if (!fh_body(&b, 1)) return -1;
            if (b == '\r' && i) break;
            if (i >= 8) return -1;
            if (b >= '0' && b <= '9') size = size * 16 + b - '0';
            else if (b >= 'a' && b <= 'f') size = size * 16 + b - 'a' + 10;
            else if (b >= 'A' && b <= 'F') size = size * 16 + b - 'A' + 10;
            else return -1;
            if (size > cap - total) return -1;
        }
        if (!fh_body(&b, 1) || b != '\n' || !fh_body(out+total, size) ||
            !fh_body(term, 2) || memcmp(term, "\r\n", 2)) return -1;
        if (!size) return total;
        total += size;
    }
    return -1;
}

// A close-delimited response with a bounded number of subscribers. The server
// serializes replay, subscription and publication. A lagging reader reconnects
// at the last complete event, just as it does after a service restart.
struct follower {
    SSL *tls;
    char path[256];
    int proto;
};
static struct follower clients[8];

static void drop(struct follower *c) {
    int fd = SSL_get_fd(c->tls);
    SSL_free(c->tls);
    close(fd);
    c->tls = NULL;
}

static int active(struct follower *c) {
    if (!c->tls) return 0;
    struct pollfd p = { .fd = SSL_get_fd(c->tls), .events = POLLRDHUP };
    if (poll(&p, 1, 0) > 0 && p.revents) drop(c);
    return c->tls != NULL;
}

int fh_follow(const char *path, size_t len, int proto, const char *msg, size_t n) {
    for (size_t i = 0; i < sizeof clients / sizeof *clients; i++) {
        struct follower *c = &clients[i];
        if (len >= sizeof c->path || active(c)) continue;
        c->tls = fh_session();
        c->proto = proto;
        memcpy(c->path, path, len);
        c->path[len] = 0;
        if (SSL_write(c->tls, msg, n) != (int)n) drop(c);
        return c->tls != NULL;
    }
    static const char full[] = "HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
    return fh_reply(full, sizeof full - 1);
}

void fh_publish(const char *path, size_t len, int proto, const char *data, size_t n) {
    for (size_t i = 0; i < sizeof clients / sizeof *clients; i++) {
        struct follower *c = &clients[i];
        if (active(c) && c->proto == proto && strlen(c->path) == len &&
            !memcmp(c->path, path, len) && SSL_write(c->tls, data, n) != (int)n)
            drop(c);
    }
}

// Kubernetes v5.channel.k8s.io over RFC 6455. No stdin, TTY or continuing
// stream. Emit one bounded stdout message, a success status and normal close.
static size_t frame(unsigned char *dst, int channel, const char *data, size_t n) {
    unsigned char *p = dst;
    *p++ = 0x82;
    if (n < 125) *p++ = (unsigned char)(n+1);
    else {
        *p++ = 126;
        *p++ = (unsigned char)((n+1) >> 8);
        *p++ = (unsigned char)(n+1);
    }
    *p++ = (unsigned char)channel;
    memcpy(p, data, n);
    return (size_t)(p-dst) + n;
}

int fh_upgrade(const char *key, size_t len, const char *data, size_t n) {
    static const char guid[] = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    static const char status[] = "{\"kind\":\"Status\",\"apiVersion\":\"v1\",\"status\":\"Success\"}";
    unsigned char input[24 + sizeof guid - 1], digest[EVP_MAX_MD_SIZE], accept[32], out[768];
    unsigned int size;
    if (len != 24 || n > 256) return 0;
    memcpy(input, key, len);
    memcpy(input+len, guid, sizeof guid - 1);
    if (!EVP_Digest(input, sizeof input, digest, &size, EVP_sha1(), NULL) || size != 20 ||
        EVP_EncodeBlock(accept, digest, size) != 28) return 0;
    size_t used = snprintf((char *)out, sizeof out,
        "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
        "Sec-WebSocket-Accept: %s\r\nSec-WebSocket-Protocol: v5.channel.k8s.io\r\n\r\n", accept);
    used += frame(out+used, 1, data, n);
    used += frame(out+used, 3, status, sizeof status-1);
    memcpy(out+used, "\x88\x02\x03\xe8", 4);
    return fh_reply((const char *)out, used+4);
}
