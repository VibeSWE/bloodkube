#include <errno.h>
// Compile F once, sharing scoped(), begin(), finish() and its TLS context.
#include "tls.c"
#include <openssl/rand.h>
#include <openssl/err.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <time.h>

static int dir = -1;
int j_init(void) {
    umask(077);
    signal(SIGPIPE, SIG_IGN);
    dir = open(".", O_DIRECTORY | O_RDONLY);
    return dir >= 0 && OPENSSL_init_ssl(OPENSSL_INIT_NO_LOAD_CONFIG, NULL)
        && OpenSSL_version_num() == OPENSSL_VERSION_NUMBER;
}
int j_lock(int take) { return !flock(dir, take ? LOCK_EX : LOCK_UN); }
uint64_t j_now(void) { return time(NULL); }

// Caller holds the directory lock. Recover an unpublished temporary on retry.
int j_save(const char *name, size_t len, const char *data, size_t n) {
    char path[64];
    if (!len || len >= sizeof path) return 0;
    memcpy(path, name, len);
    path[len] = 0;
    unlink(".next");
    int fd = open(".next", O_WRONLY|O_CREAT|O_EXCL, 0600);
    if (fd < 0) return 0;
    int ok = write(fd, data, n) == (ssize_t)n && !fsync(fd);
    return !close(fd) && ok && !rename(".next", path) && !fsync(dir);
}

static int hex(const unsigned char *raw, char *out, size_t cap) {
    if (cap < 64) return 0;
    const char *digits = "0123456789abcdef";
    for (int i = 0; i < 32; ++i) {
        out[2*i] = digits[raw[i] >> 4];
        out[2*i+1] = digits[raw[i] & 15];
    }
    return 64;
}
int j_digest(const unsigned char *data, size_t n, char *out, size_t cap) {
    unsigned char raw[32];
    if (n ? !SHA256(data, n, raw) : RAND_bytes(raw, sizeof raw) != 1) return 0;
    return hex(raw, out, cap);
}

static EVP_PKEY *load_key(const char *path) {
    FILE *fp = fopen(path, "r");
    if (!fp) return NULL;
    EVP_PKEY *k = PEM_read_PrivateKey(fp, NULL, no_password, NULL);
    fclose(fp);
    return k;
}
static EVP_PKEY *key(const char *path, int type) {
    if (!access(path, F_OK)) return load_key(path);
    if (errno != ENOENT) return NULL;
    EVP_PKEY *k = EVP_PKEY_Q_keygen(NULL, NULL, type == EVP_PKEY_ED25519 ? "ED25519" : "X25519");
    BIO *b = BIO_new(BIO_s_mem());
    char *data;
    if (!k || !b || !PEM_write_bio_PrivateKey(b,k,NULL,NULL,0,NULL,NULL)
        || BIO_get_mem_data(b,&data) <= 0 || !j_save(path,strlen(path),data,BIO_pending(b))) {
        EVP_PKEY_free(k);
        k = NULL;
    }
    BIO_free(b);
    return k;
}
static int pub(EVP_PKEY *k, unsigned char *out) {
    unsigned char raw[32];
    size_t n = sizeof raw;
    return k && EVP_PKEY_get_raw_public_key(k,raw,&n) && n == 32 && EVP_EncodeBlock(out,raw,n) == 44;
}
int j_keys(int issuer, unsigned char *out, size_t cap) {
    const char *names[] = {"worker.key","serving.key","wg.key"};
    if (cap < 136) return 0;
    int n = 0;
    for (int i = issuer ? 2 : 0; i < 3; i++) {
        int type = i == 2 ? EVP_PKEY_X25519 : EVP_PKEY_ED25519;
        EVP_PKEY *k = key(names[i],type);
        if (n) out[n++] = ' ';
        int ok = k && EVP_PKEY_base_id(k) == type && pub(k,out+n);
        EVP_PKEY_free(k);
        if (!ok) return 0;
        n += 44;
    }
    return n;
}

// Hold the exact pinned object through connection setup.
static X509 *pinned;
static X509 *ca(void) {
    if (pinned) return X509_up_ref(pinned) ? pinned : NULL;
    FILE *fp = fopen("ca.pem","r");
    if (!fp) return NULL;
    X509 *x = PEM_read_X509(fp,NULL,NULL,NULL);
    fclose(fp);
    if (x && X509_up_ref(x)) pinned = x;
    return x;
}
int j_pin(char *out, size_t cap) {
    X509 *x = ca();
    unsigned char raw[32];
    int ok = x && X509_digest(x,EVP_sha256(),raw,NULL);
    X509_free(x);
    return ok ? hex(raw,out,cap) : 0;
}
static EVP_PKEY *decode_key(const unsigned char *s, size_t n) {
    unsigned char raw[33], check[45];
    if (n != 44 || EVP_DecodeBlock(raw,s,n) != 33 || EVP_EncodeBlock(check,raw,32) != 44
        || memcmp(check,s,n)) return NULL;
    return EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519,NULL,raw,32);
}

// Both keys must sign this request on this connection.
static int proof(int sign, const char *msg, size_t n, const unsigned char *keys,
                 unsigned char *sig) {
    unsigned char challenge[32];
    if (!SSL_export_keying_material(session,challenge,32,"EXPORTER-BK-J",13,
                                    (const unsigned char *)msg,n,1)) return 0;
    for (int i = 0; i < 2; i++) {
        EVP_PKEY *k = sign ? load_key(i ? "serving.key" : "worker.key") : decode_key(keys+45*i,44);
        EVP_MD_CTX *m = EVP_MD_CTX_new();
        size_t len = 64;
        int ok = k && m && (sign ?
            EVP_DigestSignInit(m,NULL,NULL,NULL,k) == 1 &&
            EVP_DigestSign(m,sig,&len,challenge,32) == 1 && len == 64 :
            EVP_DigestVerifyInit(m,NULL,NULL,NULL,k) == 1 &&
            EVP_DigestVerify(m,sig,len,challenge,32) == 1);
        EVP_MD_CTX_free(m);
        EVP_PKEY_free(k);
        if (!ok) return 0;
        sig += 64;
    }
    return 1;
}
int j_verify(const char *msg, size_t n, const unsigned char *keys, size_t len) {
    unsigned char sig[128];
    size_t used = 0;
    while (used < sizeof sig) {
        int nread = SSL_read(session,sig+used,sizeof sig-used);
        if (nread <= 0) return 0;
        used += nread;
    }
    return len == 134 && memcmp(keys,keys+45,44) && memcmp(keys,keys+90,44)
        && memcmp(keys+45,keys+90,44) && proof(0,msg,n,keys,sig);
}

static int pack(X509 *x, unsigned char *out, size_t cap) {
    unsigned char *der = NULL;
    int n = i2d_X509(x,&der);
    int len = n > 0 && cap > 4u*((n+2)/3) ? EVP_EncodeBlock(out,der,n) : 0;
    OPENSSL_free(der);
    return len;
}
static X509 *unpack(const unsigned char *s, size_t n) {
    unsigned char der[3072];
    const unsigned char *p = der;
    if (!n || n > 4096 || n%4) return NULL;
    int len = EVP_DecodeBlock(der,s,n);
    if (len <= 0) return NULL;
    return d2i_X509(NULL,&p,len);
}
static int ext(X509 *x, int nid, const char *value) {
    X509_EXTENSION *e = X509V3_EXT_conf_nid(NULL,NULL,nid,value);
    int ok = e && X509_add_ext(x,e,-1);
    X509_EXTENSION_free(e);
    return ok;
}
static int authority(X509 *x, X509 *root) {
    X509V3_CTX v;
    X509V3_set_ctx(&v,root,x,NULL,NULL,0);
    X509_EXTENSION *e = X509V3_EXT_conf_nid(NULL,&v,NID_authority_key_identifier,"keyid,issuer");
    int ok = e && X509_add_ext(x,e,-1);
    X509_EXTENSION_free(e);
    return ok;
}
static const char *subject[] = {"system:node:n2","serving:n2"};
int j_issue(int serving, const unsigned char *s, size_t n, unsigned char *out, size_t cap) {
    X509 *root = ca(), *x = X509_new();
    EVP_PKEY *issuer = load_key("ca.key"), *k = decode_key(s,n);
    X509_NAME *name = x ? X509_get_subject_name(x) : NULL;
    unsigned char serial[16];
    BIGNUM *bn = NULL;
    int ok = root && name && issuer && k && X509_check_private_key(root,issuer)
        && RAND_bytes(serial,sizeof serial) == 1 && (bn = BN_bin2bn(serial,sizeof serial,NULL))
        && BN_to_ASN1_INTEGER(bn,X509_get_serialNumber(x))
        && X509_set_version(x,2) && X509_set_issuer_name(x,X509_get_subject_name(root))
        && X509_gmtime_adj(X509_getm_notBefore(x),-30)
        && X509_gmtime_adj(X509_getm_notAfter(x),3600)
        && X509_NAME_add_entry_by_txt(name,"O",MBSTRING_ASC,(unsigned char *)"red",-1,-1,0)
        && X509_NAME_add_entry_by_txt(name,"CN",MBSTRING_ASC,(const unsigned char *)subject[serving],-1,-1,0)
        && X509_set_pubkey(x,k) && authority(x,root) && ext(x,NID_basic_constraints,"critical,CA:FALSE")
        && ext(x,NID_key_usage,"critical,digitalSignature")
        && ext(x,NID_ext_key_usage,serving ? "critical,serverAuth" : "critical,clientAuth")
        && (!serving || ext(x,NID_subject_alt_name,"DNS:n2.red.bk.test"))
        && X509_sign(x,issuer,EVP_sha256()) > 0;
    int len = ok ? pack(x,out,cap) : 0;
    BN_free(bn);
    X509_free(x);
    X509_free(root);
    EVP_PKEY_free(issuer);
    EVP_PKEY_free(k);
    return len;
}
int j_check(int serving, const unsigned char *s, size_t n) {
    X509 *x = unpack(s,n);
    EVP_PKEY *k = load_key(serving ? "serving.key" : "worker.key");
    X509_STORE_CTX *v = X509_STORE_CTX_new();
    char cn[96];
    int ok = x && k && v && X509_STORE_CTX_init(v,SSL_CTX_get_cert_store(ctx),x,NULL)
        && X509_verify_cert(v) == 1 && X509_check_private_key(x,k)
        && scoped(x,serving,cn) && !strcmp(cn,subject[serving])
        && (!serving || X509_check_host(x,"n2.red.bk.test",0,
            X509_CHECK_FLAG_NEVER_CHECK_SUBJECT|X509_CHECK_FLAG_NO_WILDCARDS,NULL) == 1);
    X509_STORE_CTX_free(v);
    EVP_PKEY_free(k);
    X509_free(x);
    return ok;
}

static struct sockaddr_in endpoint(int link, int port) {
    struct sockaddr_in addr = local(port);
    if (link) addr.sin_addr.s_addr = htonl(0xc0000201);
    return addr;
}
int j_listen(int link, int port) {
    if (!fh_credentials(1,"red",3,"n1",2)) return 0;
    SSL_CTX_set_verify(ctx,SSL_VERIFY_PEER,NULL);
    SSL_CTX_set_num_tickets(ctx,0);
    struct sockaddr_in addr = endpoint(link,port);
    int one = 1;
    listener = socket(AF_INET,SOCK_STREAM,0);
    return listener >= 0 && !setsockopt(listener,SOL_SOCKET,SO_REUSEADDR,&one,sizeof one)
        && !bind(listener,(void *)&addr,sizeof addr) && !listen(listener,8);
}
int j_receive(int link, char *out, size_t cap) {
    struct sockaddr_in peer;
    socklen_t len = sizeof peer;
    conn = accept(listener,(void *)&peer,&len);
    if (conn < 0) return -1;
    ERR_clear_error();
    if ((!link || ntohl(peer.sin_addr.s_addr) == 0xc0000202) && begin() && SSL_accept(session) == 1) {
        size_t n = 0;
        while (n < cap && SSL_read(session,out+n,1) == 1) {
            if (out[n] == '\n' && n) return n;
            if (out[n] < 32 || out[n] > 126) break;
            n++;
        }
    }
    finish();
    return 0;
}
int j_peer(unsigned char *out, size_t cap) {
    X509 *x = SSL_get0_peer_certificate(session);
    char cn[96];
    return scoped(x,0,cn) && !strcmp(cn,subject[0]) ? pack(x,out,cap) : 0;
}
int j_send(const char *line, size_t n) {
    return SSL_write(session,line,n) == (int)n;
}
int j_call(int link, int port, const unsigned char *cert, size_t size,
           const char *msg, size_t n, char *out, size_t cap) {
    strcpy(cluster,"red");
    strcpy(hostname,"red.bk.test");
    ctx = SSL_CTX_new(TLS_client_method());
    X509 *root = ca();
    int ok = ctx && root && SSL_CTX_set_min_proto_version(ctx,TLS1_3_VERSION)
        && X509_STORE_add_cert(SSL_CTX_get_cert_store(ctx),root);
    X509_free(root);
    if (!ok) return 0;
    SSL_CTX_set_verify(ctx,SSL_VERIFY_PEER,NULL);
    if (size) {
        X509 *x = unpack(cert,size);
        EVP_PKEY *k = load_key("worker.key");
        ok = x && k && SSL_CTX_use_certificate(ctx,x) && SSL_CTX_use_PrivateKey(ctx,k);
        X509_free(x);
        EVP_PKEY_free(k);
        if (!ok) return 0;
    }
    conn = socket(AF_INET,SOCK_STREAM,0);
    struct sockaddr_in addr = endpoint(link,port);
    char cn[96];
    if (link) {
        struct sockaddr_in source = local(0);
        source.sin_addr.s_addr = htonl(0xc0000202);
        if (bind(conn,(void *)&source,sizeof source)) return 0;
    }
    if (conn < 0 || !begin() || connect(conn,(void *)&addr,sizeof addr)) return 0;
    SSL_set_hostflags(session,X509_CHECK_FLAG_NEVER_CHECK_SUBJECT|X509_CHECK_FLAG_NO_WILDCARDS);
    unsigned char sig[128];
    if (!SSL_set1_host(session,hostname) || SSL_connect(session) != 1 ||
        !scoped(SSL_get0_peer_certificate(session),1,cn) || strcmp(cn,"server:n1") ||
        !j_send(msg,n) || !j_send("\n",1) ||
        (!size && (!proof(1,msg,n,NULL,sig) || SSL_write(session,sig,sizeof sig) != sizeof sig))) return 0;
    size_t used = 0;
    while (used < cap) {
        int r = SSL_read(session,out+used,cap-used);
        if (r <= 0) return SSL_get_error(session,r) == SSL_ERROR_ZERO_RETURN ? (int)used : 0;
        used += r;
    }
    return 0;
}
