// Offline OCI image layout import and execution. See OCI.md for limits.
#define _GNU_SOURCE
#include <archive.h>
#include <archive_entry.h>
#include <dirent.h>
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <json-c/json.h>
#include <linux/openat2.h>
#include <openssl/evp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/xattr.h>
#include <unistd.h>
#include "oci.h"

#if defined(__x86_64__)
#define HOST_ARCH "amd64"
#define HOST_VARIANT "v1"
#elif defined(__aarch64__)
#define HOST_ARCH "arm64"
#define HOST_VARIANT "v8"
#else
#error "oci.c supports Linux amd64 and arm64 only"
#endif

#define FAIL(...) errx(1, "oci: " __VA_ARGS__)
#define SYS_FAIL(...) err(1, "oci: " __VA_ARGS__)
#define DEFAULT_PATH "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

enum { JSON_MAX = 16 << 20, CHUNK = 128 << 10, HEX = 64, INDEX_DEPTH = 8 };

// The prepared process. Inherited by the forked child that calls oci_exec.
struct list { char **at; size_t n; };
static struct list command, environment;
static char *workdir;

static int layout_fd = -1, root_fd = -1;

static void *need(void *p) {
    if (!p) FAIL("out of memory");
    return p;
}

// Lists stay NULL-terminated so they can serve as argv and envp.
static void push(struct list *l, const char *s) {
    l->at = need(reallocarray(l->at, l->n + 2, sizeof *l->at));
    l->at[l->n++] = need(strdup(s));
    l->at[l->n] = NULL;
}

static void clear(struct list *l) {
    for (size_t i = 0; i < l->n; ++i) free(l->at[i]);
    free(l->at);
    *l = (struct list){0};
}

// ---- JSON -----------------------------------------------------------------

static json_object *parse(const char *text, size_t n, const char *what) {
    json_tokener *t = need(json_tokener_new());
    json_tokener_set_flags(t, JSON_TOKENER_STRICT | JSON_TOKENER_VALIDATE_UTF8);
    // Passing the terminating NUL makes a truncated document an error.
    json_object *o = json_tokener_parse_ex(t, text, n + 1);
    if (json_tokener_get_error(t) != json_tokener_success)
        FAIL("%s: invalid JSON: %s", what, json_tokener_error_desc(json_tokener_get_error(t)));
    if (json_tokener_get_parse_end(t) < n || !json_object_is_type(o, json_type_object))
        FAIL("%s: expected one JSON object", what);
    json_tokener_free(t);
    return o;
}

// Return a member of the given type. A missing or null member is NULL.
static json_object *get(json_object *o, const char *key, json_type type, const char *what) {
    json_object *v = NULL;
    if (!json_object_object_get_ex(o, key, &v) || !v) return NULL;
    if (!json_object_is_type(v, type))
        FAIL("%s: %s must be of type %s", what, key, json_type_to_name(type));
    return v;
}

static json_object *require(json_object *o, const char *key, json_type type, const char *what) {
    json_object *v = get(o, key, type, what);
    if (!v) FAIL("%s: missing %s", what, key);
    return v;
}

static const char *text(json_object *v, const char *what) {
    if (!json_object_is_type(v, json_type_string)) FAIL("%s: expected a string", what);
    const char *s = json_object_get_string(v);
    if (strlen(s) != (size_t)json_object_get_string_len(v)) FAIL("%s: string contains NUL", what);
    return s;
}

static const char *string(json_object *o, const char *key, const char *what) {
    json_object *v = get(o, key, json_type_string, what);
    return v ? text(v, what) : "";
}

static struct list strings(json_object *o, const char *key, const char *what) {
    struct list l = {0};
    json_object *a = get(o, key, json_type_array, what);
    for (size_t i = 0; a && i < json_object_array_length(a); ++i)
        push(&l, text(json_object_array_get_idx(a, i), what));
    return l;
}

static int among(const char *s, const char *const *set) {
    for (; *set; ++set) if (!strcmp(s, *set)) return 1;
    return 0;
}

// ---- Content-addressed blobs ----------------------------------------------

static const char *const INDEX_TYPES[] = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json", NULL};
static const char *const MANIFEST_TYPES[] = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json", NULL};
static const char *const CONFIG_TYPES[] = {
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json", NULL};
static const char *const TAR_TYPES[] = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.docker.image.rootfs.diff.tar", NULL};
static const char *const GZIP_TYPES[] = {
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar.gzip", NULL};
static const char *const ZSTD_TYPES[] = {
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.docker.image.rootfs.diff.tar.zstd", NULL};

struct hash { EVP_MD_CTX *ctx; };

static struct hash hash_start(void) {
    struct hash h = {need(EVP_MD_CTX_new())};
    if (EVP_DigestInit_ex(h.ctx, EVP_sha256(), NULL) != 1) FAIL("SHA-256 is unavailable");
    return h;
}

static void hash_add(struct hash h, const void *p, size_t n) {
    if (EVP_DigestUpdate(h.ctx, p, n) != 1) FAIL("SHA-256 failed");
}

static void hash_check(struct hash h, const char *hex, const char *what) {
    unsigned char sum[EVP_MAX_MD_SIZE];
    char actual[HEX + 1];
    if (EVP_DigestFinal_ex(h.ctx, sum, NULL) != 1) FAIL("SHA-256 failed");
    EVP_MD_CTX_free(h.ctx);
    for (int i = 0; i < HEX / 2; ++i) sprintf(actual + 2 * i, "%02x", sum[i]);
    if (strcmp(actual, hex)) FAIL("%s mismatch: expected sha256:%s, got sha256:%s", what, hex, actual);
}

// Return the hex part. Its strict alphabet also makes it safe as a file name.
static const char *digest_hex(const char *digest, const char *what) {
    if (strncmp(digest, "sha256:", 7)) FAIL("%s: unsupported digest \"%s\"", what, digest);
    const char *hex = digest + 7;
    if (strlen(hex) != HEX || strspn(hex, "0123456789abcdef") != HEX)
        FAIL("%s: malformed digest \"%s\"", what, digest);
    return hex;
}

static ssize_t read_some(int fd, void *buf, size_t n, const char *what) {
    ssize_t got;
    do got = read(fd, buf, n); while (got < 0 && errno == EINTR);
    if (got < 0) SYS_FAIL("read %s", what);
    return got;
}

static int open_layout(const char *path, off_t *size) {
    struct stat st;
    int fd = openat(layout_fd, path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) SYS_FAIL("open %s", path);
    if (fstat(fd, &st) < 0) SYS_FAIL("stat %s", path);
    if (!S_ISREG(st.st_mode)) FAIL("%s is not a regular file", path);
    *size = st.st_size;
    return fd;
}

// Open a descriptor's blob at offset zero after checking its size and digest.
static int open_blob(json_object *descriptor, const char *what) {
    const char *hex = digest_hex(text(require(descriptor, "digest", json_type_string, what), what), what);
    int64_t size = json_object_get_int64(require(descriptor, "size", json_type_int, what));
    char path[sizeof "blobs/sha256/" + HEX];
    snprintf(path, sizeof path, "blobs/sha256/%s", hex);
    off_t actual;
    int fd = open_layout(path, &actual);
    if (actual != size)
        FAIL("%s size mismatch: expected %lld, got %lld", what, (long long)size, (long long)actual);
    char *buf = need(malloc(CHUNK));
    struct hash h = hash_start();
    for (ssize_t n; (n = read_some(fd, buf, CHUNK, path)); ) hash_add(h, buf, n);
    free(buf);
    hash_check(h, hex, what);
    if (lseek(fd, 0, SEEK_SET) < 0) SYS_FAIL("seek %s", path);
    return fd;
}

// Read and close. hex is NULL for the two files that have no digest.
static json_object *read_json(int fd, off_t size, const char *hex, const char *what) {
    if (size > JSON_MAX) FAIL("%s is larger than %d bytes", what, JSON_MAX);
    char *buf = need(malloc(size + 1));
    size_t used = 0;
    for (ssize_t n; used < (size_t)size && (n = read_some(fd, buf + used, size - used, what)); ) used += n;
    if (used != (size_t)size) FAIL("%s changed while being read", what);
    close(fd);
    buf[used] = 0;
    if (hex) {
        // These are the bytes that get parsed, so hash them again.
        struct hash h = hash_start();
        hash_add(h, buf, used);
        hash_check(h, hex, what);
    }
    json_object *o = parse(buf, used, what);
    free(buf);
    return o;
}

static json_object *read_layout_json(const char *path) {
    off_t size;
    int fd = open_layout(path, &size);
    return read_json(fd, size, NULL, path);
}

static json_object *read_blob_json(json_object *descriptor, const char *what) {
    int fd = open_blob(descriptor, what);
    return read_json(fd, json_object_get_int64(json_object_object_get(descriptor, "size")),
                     string(descriptor, "digest", what) + 7, what);
}

// ---- Image selection ------------------------------------------------------

static void check_document(json_object *o, const char *type, const char *const *types, const char *what) {
    if (json_object_get_int64(require(o, "schemaVersion", json_type_int, what)) != 2)
        FAIL("%s: unsupported schemaVersion", what);
    const char *own = string(o, "mediaType", what);
    if (*own && (type ? strcmp(own, type) : !among(own, types)))
        FAIL("%s: unexpected mediaType \"%s\"", what, own);
}

static int host_platform(json_object *p, const char *what) {
    const char *variant = string(p, "variant", what);
    json_object *features = get(p, "os.features", json_type_array, what);
    return !strcmp(string(p, "os", what), "linux") &&
           !strcmp(string(p, "architecture", what), HOST_ARCH) &&
           (!*variant || !strcmp(variant, HOST_VARIANT)) &&
           (!features || !json_object_array_length(features));
}

struct image { char *digest; json_object *manifest, *config; };

static void select_image(json_object *index, struct image *found, int depth) {
    json_object *all = require(index, "manifests", json_type_array, "index");
    for (size_t i = 0; i < json_object_array_length(all); ++i) {
        json_object *d = json_object_array_get_idx(all, i);
        if (!json_object_is_type(d, json_type_object)) FAIL("index: descriptor must be an object");
        const char *type = string(d, "mediaType", "index");
        // Other platforms and attestations may legitimately lack local blobs.
        json_object *platform = get(d, "platform", json_type_object, "index");
        if (platform && !host_platform(platform, "index platform")) continue;
        if (among(type, INDEX_TYPES)) {
            if (depth == INDEX_DEPTH) FAIL("index: nested too deeply");
            json_object *nested = read_blob_json(d, "index");
            check_document(nested, type, NULL, "index");
            select_image(nested, found, depth + 1);
            json_object_put(nested);
            continue;
        }
        if (!among(type, MANIFEST_TYPES)) {
            if (platform) FAIL("index: unsupported manifest mediaType \"%s\"", type);
            continue;
        }
        json_object *manifest = read_blob_json(d, "manifest");
        check_document(manifest, type, NULL, "manifest");
        json_object *cd = require(manifest, "config", json_type_object, "manifest");
        const char *config_type = string(cd, "mediaType", "manifest config");
        if (!among(config_type, CONFIG_TYPES)) {
            if (platform) FAIL("manifest: unsupported config mediaType \"%s\"", config_type);
            json_object_put(manifest);  // Some other kind of artifact.
            continue;
        }
        json_object *config = read_blob_json(cd, "config");
        if (!host_platform(config, "config")) {
            if (platform) FAIL("config: platform contradicts the index");
            json_object_put(config);
            json_object_put(manifest);
            continue;
        }
        const char *digest = string(d, "digest", "index");
        if (found->digest) {
            if (strcmp(found->digest, digest))
                FAIL("layout has several linux/" HOST_ARCH " images: %s and %s", found->digest, digest);
            json_object_put(config);
            json_object_put(manifest);
            continue;
        }
        *found = (struct image){need(strdup(digest)), manifest, config};
    }
}

// ---- Root filesystem ------------------------------------------------------

// Normalize an archive path to a relative one without empty or dot components.
// The root itself becomes "". Parent components are refused, never resolved.
static char *normalize(const char *path, const char *what) {
    char *out = need(malloc(strlen(path) + 1)), *end = out;
    for (const char *p = path; *p; ) {
        size_t n = strcspn(p, "/");
        if (n == 2 && !memcmp(p, "..", 2)) FAIL("%s: unsafe path \"%s\"", what, path);
        if (n && !(n == 1 && *p == '.')) {
            if (end != out) *end++ = '/';
            memcpy(end, p, n);
            end += n;
        }
        p += n;
        p += strspn(p, "/");
    }
    *end = 0;
    return out;
}

// Split a normalized non-root path into its parent ("." at the top) and name.
static const char *split(char *path, const char **parent) {
    char *slash = strrchr(path, '/');
    *parent = slash ? path : ".";
    if (!slash) return path;
    *slash = 0;
    return slash + 1;
}

// Open a directory with the root acting as / for every symlink on the way.
static int open_dir(const char *path, uint64_t extra) {
    struct open_how how = {
        .flags = O_RDONLY | O_DIRECTORY | O_CLOEXEC,
        .resolve = RESOLVE_IN_ROOT | RESOLVE_NO_MAGICLINKS | extra,
    };
    int fd;
    do fd = syscall(SYS_openat2, root_fd, *path ? path : ".", &how, sizeof how);
    while (fd < 0 && (errno == EAGAIN || errno == EINTR));
    return fd;
}

// Open a directory, creating the missing components with mode 0755.
static int make_dir(const char *path) {
    int fd = open_dir(path, 0);
    if (fd >= 0) return fd;
    if (errno != ENOENT) SYS_FAIL("open directory /%s", path);
    char *copy = need(strdup(path));
    const char *parent, *name = split(copy, &parent);
    int dir = make_dir(parent);
    // A dangling symlink reports EEXIST here instead of being followed.
    if (mkdirat(dir, name, 0755) < 0 || fchmodat(dir, name, 0755, 0) < 0)
        SYS_FAIL("create directory /%s", path);
    close(dir);
    free(copy);
    if ((fd = open_dir(path, 0)) < 0) SYS_FAIL("open directory /%s", path);
    return fd;
}

static void remove_at(int dir, const char *name);

// Empty a directory and consume its descriptor.
static void empty_dir(int fd) {
    DIR *d = fdopendir(fd);
    if (!d) SYS_FAIL("read directory");
    for (;;) {
        errno = 0;
        struct dirent *e = readdir(d);
        if (!e) break;
        if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) remove_at(fd, e->d_name);
    }
    if (errno) SYS_FAIL("read directory");
    closedir(d);
}

// Remove a name and everything below it. Symlinks are removed, not followed.
static void remove_at(int dir, const char *name) {
    if (!unlinkat(dir, name, 0) || errno == ENOENT || errno == ENOTDIR) return;
    if (errno != EISDIR) SYS_FAIL("remove %s", name);
    int fd = openat(dir, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) SYS_FAIL("remove %s", name);
    empty_dir(fd);
    if (unlinkat(dir, name, AT_REMOVEDIR) < 0) SYS_FAIL("remove %s", name);
}

// ---- Layers ---------------------------------------------------------------

struct layer {
    json_object *descriptor;
    const char *diff;        // Hex digest of the uncompressed tar.
    int filter;              // Expected libarchive filter code.
    struct list whiteouts;   // Normalized paths, marker prefix included.
};

// An uncompressed layer stream, hashed and then passed to the tar reader.
// libarchive normalizes UTF-8 names in pax headers, which would silently rename
// files. Adding hdrcharset=BINARY to each pax header keeps the exact bytes. That
// requires following the archive's block structure, but none of its semantics.
enum { BLOCK = 512, PAX_MAX = 1 << 20 };
static const char BINARY[] = "21 hdrcharset=BINARY\n";

struct stream {
    struct archive *raw;
    struct hash hash;
    const char *at;          // Unconsumed input.
    size_t left;
    int ended, opaque;       // Opaque means everything else passes unchanged.
    uint64_t pass;           // Body bytes, padding included, before a header.
    int sparse;              // A GNU sparse map continues in the next block.
    int64_t size;            // Body size from a pax header, or -1.
    char *buf;               // Holds one header block or a rewritten header.
};

// Make input available. Zero means the end of the stream.
static size_t fill(struct stream *s) {
    while (!s->left && !s->ended) {
        const void *p;
        la_int64_t offset;
        int r = archive_read_data_block(s->raw, &p, &s->left, &offset);
        if (r == ARCHIVE_EOF) {
            s->ended = 1;
            s->left = 0;
        } else if (r != ARCHIVE_OK) {
            FAIL("layer: %s", archive_error_string(s->raw));
        } else {
            s->at = p;
            hash_add(s->hash, p, s->left);
        }
    }
    return s->left;
}

static void take(struct stream *s, char *to, size_t n) {
    while (n) {
        size_t part = fill(s);
        if (!part) FAIL("layer: truncated tar");
        if (part > n) part = n;
        memcpy(to, s->at, part);
        s->at += part;
        s->left -= part;
        to += part;
        n -= part;
    }
}

static uint64_t padded(uint64_t n) { return (n + BLOCK - 1) / BLOCK * BLOCK; }

static unsigned checksum(const char *h) {
    unsigned sum = 8 * ' ';
    for (int i = 0; i < BLOCK; ++i) if (i < 148 || i >= 156) sum += (unsigned char)h[i];
    return sum;
}

static uint64_t octal(const char *p, size_t n) {
    uint64_t v = 0;
    while (n && *p == ' ') ++p, --n;
    for (; n && *p >= '0' && *p <= '7'; ++p, --n) v = v * 8 + (*p - '0');
    return v;
}

static uint64_t body_size(const char *h) {
    const unsigned char *p = (const unsigned char *)h + 124;
    if (!(*p & 0x80)) return octal(h + 124, 12);
    // GNU base-256. Sizes beyond 63 bits and negative ones are nonsense.
    uint64_t v = 0;
    for (int i = 1; i < 12; ++i) {
        if (*p != 0x80 || v >> 55) FAIL("layer: invalid tar entry size");
        v = v << 8 | p[i];
    }
    return v;
}

// Check the records and remember a size that overrides the next header's.
static void scan_pax(struct stream *s, const char *p, size_t n) {
    while (n) {
        size_t length = 0, digits = 0;
        while (digits < n && digits < 8 && p[digits] >= '0' && p[digits] <= '9')
            length = length * 10 + (p[digits++] - '0');
        if (!digits || length < digits + 3 || length > n || p[digits] != ' ' || p[length - 1] != '\n')
            FAIL("layer: malformed pax header");
        const char *key = p + digits + 1, *end = p + length - 1;
        const char *eq = memchr(key, '=', end - key);
        if (!eq) FAIL("layer: malformed pax header");
        const char *value = eq + 1;
        size_t k = eq - key;
        if (k == 4 && !memcmp(key, "size", 4)) {
            s->size = 0;
            if (value == end) FAIL("layer: invalid tar entry size");
            for (; value < end; ++value)
                if (*value < '0' || *value > '9' || __builtin_mul_overflow(s->size, 10, &s->size) ||
                    __builtin_add_overflow(s->size, *value - '0', &s->size))
                    FAIL("layer: invalid tar entry size");
        } else if (((k == 4 && !memcmp(key, "path", 4)) || (k == 8 && !memcmp(key, "linkpath", 8))) &&
                   memchr(value, 0, end - value)) {
            FAIL("layer: path contains NUL");
        }
        p += length;
        n -= length;
    }
}

static la_ssize_t stream_read(struct archive *tar, void *data, const void **out) {
    (void)tar;
    struct stream *s = data;
    *out = NULL;
    if (!fill(s)) {
        if (s->pass || s->sparse) FAIL("layer: truncated tar");
        return 0;
    }
    if (s->pass || s->opaque) {
        size_t n = s->left;
        if (!s->opaque) {
            if (n > s->pass) n = s->pass;
            s->pass -= n;
        }
        *out = s->at;
        s->at += n;
        s->left -= n;
        return n;
    }
    char *h = s->buf;
    take(s, h, BLOCK);
    *out = h;
    if (s->sparse) {
        s->sparse = h[504];
        if (!s->sparse) { s->pass = s->size; s->size = -1; }
        return BLOCK;
    }
    static const char zero[BLOCK];
    if (!memcmp(h, zero, BLOCK)) {
        s->opaque = 1;
        return BLOCK;
    }
    if (octal(h + 148, 8) != checksum(h)) FAIL("layer: malformed tar header");
    uint64_t size = body_size(h);
    char type = h[156];
    if (type == 'x' || type == 'X') {
        if (size > PAX_MAX) FAIL("layer: pax header is too large");
        take(s, h + BLOCK, padded(size));
        scan_pax(s, h + BLOCK, size);
        memcpy(h + BLOCK + size, BINARY, sizeof BINARY - 1);
        size += sizeof BINARY - 1;
        memset(h + BLOCK + size, 0, padded(size) - size);
        snprintf(h + 124, 12, "%011llo", (unsigned long long)size);
        snprintf(h + 148, 8, "%06o", checksum(h));
        h[155] = ' ';
        return BLOCK + padded(size);
    }
    if (type == 'g' || type == 'L' || type == 'K') {
        s->pass = padded(size);  // Describes another entry. Keep its pax size.
        return BLOCK;
    }
    if (s->size >= 0) size = s->size;
    s->size = -1;
    // Readers disagree on whether such a hard link has a body.
    if (type == '1' && size) FAIL("layer: hard link with a body is unsupported");
    if (type >= '2' && type <= '6') size = 0;
    if (size > INT64_MAX - BLOCK) FAIL("layer: invalid tar entry size");
    if (type == 'S' && h[482]) {
        s->sparse = 1;
        s->size = padded(size);
    } else {
        s->pass = padded(size);
    }
    return BLOCK;
}

static const char WHITEOUT[] = ".wh.", OPAQUE[] = ".wh..wh..opq";
enum { MARK = sizeof WHITEOUT - 1 };

static const char *base(const char *path) {
    const char *slash = strrchr(path, '/');
    return slash ? slash + 1 : path;
}

// Refuse anything that could not be reproduced, before the root is touched.
static void check_entry(struct archive_entry *e, const char *path) {
    for (const char *p = path; (p = strchr(p, '/')); ) {
        const char *start = p;
        while (start > path && start[-1] != '/') --start;
        if (!strncmp(start, WHITEOUT, MARK)) FAIL("layer: path below a whiteout: /%s", path);
        ++p;
    }
    const char *name = base(path);
    if (!strncmp(name, WHITEOUT, MARK)) {
        const char *victim = name + MARK;
        if (strcmp(name, OPAQUE) && (!*victim || !strcmp(victim, ".") || !strcmp(victim, "..") ||
                                     !strncmp(victim, WHITEOUT, MARK)))
            FAIL("layer: unsupported whiteout /%s", path);
        if (archive_entry_filetype(e) == AE_IFDIR) FAIL("layer: whiteout is a directory: /%s", path);
        return;
    }
    if (archive_entry_hardlink(e)) {
        if (!*path) FAIL("layer: root is not a directory");
        return;
    }
    switch (archive_entry_filetype(e)) {
    case AE_IFDIR: break;
    case AE_IFREG: case AE_IFLNK: case AE_IFIFO:
        if (!*path) FAIL("layer: root is not a directory");
        break;
    case AE_IFCHR: case AE_IFBLK: FAIL("layer: device nodes are unsupported: /%s", path);
    default: FAIL("layer: unsupported file type: /%s", path);
    }
    if (archive_entry_acl_types(e)) FAIL("layer: ACLs are unsupported: /%s", path);
    if (archive_entry_fflags_text(e)) FAIL("layer: file flags are unsupported: /%s", path);
    const char *key;
    const void *value;
    size_t n;
    archive_entry_xattr_reset(e);
    while (archive_entry_xattr_next(e, &key, &value, &n) == ARCHIVE_OK) {
        // Container root already holds every capability in its namespace and
        // labels belong to the build host. Neither can be set unprivileged.
        if (!strcmp(key, "security.capability") || !strcmp(key, "security.selinux")) continue;
        mode_t type = archive_entry_filetype(e);
        if (strncmp(key, "user.", 5) || (type != AE_IFREG && type != AE_IFDIR))
            FAIL("layer: unsupported extended attribute %s: /%s", key, path);
    }
}

static void set_xattrs(int fd, struct archive_entry *e, const char *path) {
    const char *key;
    const void *value;
    size_t n;
    archive_entry_xattr_reset(e);
    while (archive_entry_xattr_next(e, &key, &value, &n) == ARCHIVE_OK)
        if (!strncmp(key, "user.", 5) && fsetxattr(fd, key, value, n, 0) < 0)
            SYS_FAIL("set %s on /%s", key, path);
}

static void write_file(struct archive *tar, struct archive_entry *e, int fd, const char *path) {
    const void *buf;
    size_t n;
    la_int64_t offset;
    int r;
    while ((r = archive_read_data_block(tar, &buf, &n, &offset)) == ARCHIVE_OK) {
        for (const char *p = buf; n; ) {
            ssize_t w = pwrite(fd, p, n, offset);
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) SYS_FAIL("write /%s", path);
            p += w;
            n -= w;
            offset += w;
        }
    }
    if (r != ARCHIVE_EOF) FAIL("layer: /%s: %s", path, archive_error_string(tar));
    // Also covers a trailing hole in a sparse file.
    if (ftruncate(fd, archive_entry_size(e)) < 0) SYS_FAIL("resize /%s", path);
}

static void extract(struct archive *tar, struct archive_entry *e, const char *path) {
    // The caller owns the mode of root itself.
    if (!*path || !strncmp(base(path), WHITEOUT, MARK)) return;
    char *copy = need(strdup(path));
    const char *parent, *name = split(copy, &parent);
    int dir = make_dir(parent);
    struct stat old;
    int exists = fstatat(dir, name, &old, AT_SYMLINK_NOFOLLOW) == 0;
    if (!exists && errno != ENOENT) SYS_FAIL("stat /%s", path);

    const char *link = archive_entry_hardlink(e);
    mode_t type = archive_entry_filetype(e);
    // Set-ID bits would grant the importing host user's identity.
    mode_t mode = archive_entry_perm(e) & 01777;
    struct timespec times[2] = {{.tv_nsec = UTIME_OMIT}, {.tv_nsec = UTIME_OMIT}};
    if (archive_entry_mtime_is_set(e))
        times[1] = (struct timespec){archive_entry_mtime(e), archive_entry_mtime_nsec(e)};

    if (link) {
        char *target = normalize(link, "hard link");
        if (!*target) FAIL("layer: hard link to root: /%s", path);
        const char *target_parent, *target_name = split(target, &target_parent);
        int from = open_dir(target_parent, 0);
        struct stat st;
        if (from < 0 || fstatat(from, target_name, &st, AT_SYMLINK_NOFOLLOW) < 0)
            SYS_FAIL("hard link /%s to %s", path, link);
        if (S_ISDIR(st.st_mode)) FAIL("layer: hard link to a directory: /%s", path);
        // Replacing a name with itself would delete the only copy.
        if (!exists || st.st_ino != old.st_ino || st.st_dev != old.st_dev) {
            if (exists) remove_at(dir, name);
            if (linkat(from, target_name, dir, name, 0) < 0) SYS_FAIL("hard link /%s to %s", path, link);
        }
        close(from);
        free(target);
    } else if (type == AE_IFDIR) {
        // Lower contents survive a directory entry but nothing else does.
        if (exists && !S_ISDIR(old.st_mode)) {
            remove_at(dir, name);
            exists = 0;
        }
        if (!exists && mkdirat(dir, name, 0700) < 0) SYS_FAIL("create directory /%s", path);
        int fd = openat(dir, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        if (fd < 0) SYS_FAIL("open directory /%s", path);
        set_xattrs(fd, e, path);
        // Later entries and the eventual cleanup run without privileges.
        if (fchmod(fd, mode | 0700) < 0) SYS_FAIL("chmod /%s", path);
        close(fd);
    } else {
        if (exists) remove_at(dir, name);
        if (type == AE_IFREG) {
            int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
            if (fd < 0) SYS_FAIL("create /%s", path);
            write_file(tar, e, fd, path);
            set_xattrs(fd, e, path);
            if (fchmod(fd, mode) < 0 || futimens(fd, times) < 0) SYS_FAIL("set metadata of /%s", path);
            if (close(fd) < 0) SYS_FAIL("close /%s", path);
        } else {
            if (type == AE_IFLNK) {
                const char *to = archive_entry_symlink(e);
                if (!to) FAIL("layer: symlink without a target: /%s", path);
                if (symlinkat(to, dir, name) < 0) SYS_FAIL("symlink /%s", path);
            } else if (mkfifoat(dir, name, 0600) < 0 || fchmodat(dir, name, mode, 0) < 0) {
                SYS_FAIL("create FIFO /%s", path);
            }
            if (utimensat(dir, name, times, AT_SYMLINK_NOFOLLOW) < 0) SYS_FAIL("set time of /%s", path);
        }
    }
    close(dir);
    free(copy);
}

// Read a whole layer. The first pass only checks it and collects whiteouts.
static void read_layer(struct layer *l, int extracting) {
    int fd = open_blob(l->descriptor, "layer");
    struct stream s = {.raw = need(archive_read_new()), .hash = hash_start(), .size = -1,
                       .buf = need(malloc(PAX_MAX + 3 * BLOCK))};
    struct archive *tar = need(archive_read_new());
    int filter = ARCHIVE_OK;
    if (l->filter == ARCHIVE_FILTER_GZIP) filter = archive_read_support_filter_gzip(s.raw);
    if (l->filter == ARCHIVE_FILTER_ZSTD) filter = archive_read_support_filter_zstd(s.raw);
    // ARCHIVE_WARN means libarchive would run an external program.
    if (filter != ARCHIVE_OK) FAIL("libarchive lacks built-in support for this layer compression");
    struct archive_entry *e;
    if (archive_read_support_format_raw(s.raw) != ARCHIVE_OK ||
        archive_read_support_format_empty(s.raw) != ARCHIVE_OK ||
        archive_read_open_fd(s.raw, fd, CHUNK) != ARCHIVE_OK)
        FAIL("layer: %s", archive_error_string(s.raw));
    int r = archive_read_next_header(s.raw, &e);
    if (r == ARCHIVE_EOF) s.ended = 1;
    else if (r != ARCHIVE_OK) FAIL("layer: %s", archive_error_string(s.raw));
    if (archive_filter_code(s.raw, 0) != l->filter)
        FAIL("layer: compression does not match its mediaType");

    if (archive_read_support_format_tar(tar) != ARCHIVE_OK ||
        archive_read_support_format_empty(tar) != ARCHIVE_OK ||
        archive_read_open(tar, &s, NULL, stream_read, NULL) != ARCHIVE_OK)
        FAIL("layer: %s", archive_error_string(tar));
    while ((r = archive_read_next_header(tar, &e)) == ARCHIVE_OK) {
        const char *raw = archive_entry_pathname(e);
        if (!raw) FAIL("layer: entry without a readable path");
        char *path = normalize(raw, "layer");
        if (extracting) {
            extract(tar, e, path);
        } else {
            check_entry(e, path);
            if (!strncmp(base(path), WHITEOUT, MARK)) push(&l->whiteouts, path);
        }
        free(path);
    }
    if (r != ARCHIVE_EOF) FAIL("layer: %s", archive_error_string(tar));
    // The diff_id also covers padding that the tar reader had no need for.
    s.opaque = 1;
    for (const void *rest; stream_read(tar, &s, &rest); ) {}
    hash_check(s.hash, l->diff, "layer diff_id");
    archive_read_free(tar);
    archive_read_free(s.raw);
    free(s.buf);
    close(fd);
}

// Whiteouts only hide lower layers, so apply them all before extracting. A
// parent reached through a symlink is left alone: this layer may be about to
// replace that link with a directory. check_whiteouts verifies that it did.
static void apply_whiteouts(const struct list *l) {
    for (size_t i = 0; i < l->n; ++i) {
        char *copy = need(strdup(l->at[i]));
        const char *parent, *name = split(copy, &parent);
        int dir = open_dir(parent, RESOLVE_NO_SYMLINKS);
        if (dir < 0) {
            if (errno != ENOENT && errno != ENOTDIR && errno != ELOOP) SYS_FAIL("whiteout /%s", l->at[i]);
        } else if (!strcmp(name, OPAQUE)) {
            empty_dir(dir);
        } else {
            remove_at(dir, name + MARK);
            close(dir);
        }
        free(copy);
    }
}

static void check_whiteouts(const struct list *l) {
    for (size_t i = 0; i < l->n; ++i) {
        char *copy = need(strdup(l->at[i]));
        const char *parent;
        split(copy, &parent);
        int dir = open_dir(parent, RESOLVE_NO_SYMLINKS);
        if (dir >= 0) close(dir);
        else if (errno == ELOOP) FAIL("layer: whiteout through a symlink: /%s", l->at[i]);
        free(copy);
    }
}

static void unpack(struct image *image) {
    json_object *layers = require(image->manifest, "layers", json_type_array, "manifest");
    json_object *rootfs = require(image->config, "rootfs", json_type_object, "config");
    if (strcmp(string(rootfs, "type", "config rootfs"), "layers")) FAIL("config: rootfs type must be layers");
    struct list diffs = strings(rootfs, "diff_ids", "config diff_ids");
    size_t n = json_object_array_length(layers);
    if (n != diffs.n) FAIL("config has %zu diff_ids for %zu layers", diffs.n, n);

    struct layer *all = need(calloc(n + 1, sizeof *all));
    for (size_t i = 0; i < n; ++i) {
        json_object *d = json_object_array_get_idx(layers, i);
        if (!json_object_is_type(d, json_type_object)) FAIL("manifest: layer must be an object");
        const char *type = string(d, "mediaType", "layer");
        int filter = among(type, TAR_TYPES) ? ARCHIVE_FILTER_NONE
                   : among(type, GZIP_TYPES) ? ARCHIVE_FILTER_GZIP
                   : among(type, ZSTD_TYPES) ? ARCHIVE_FILTER_ZSTD : -1;
        if (filter < 0) FAIL("unsupported layer mediaType \"%s\"", type);
        all[i] = (struct layer){d, digest_hex(diffs.at[i], "diff_id"), filter, {0}};
    }
    for (size_t i = 0; i < n; ++i) read_layer(&all[i], 0);
    for (size_t i = 0; i < n; ++i) {
        apply_whiteouts(&all[i].whiteouts);
        read_layer(&all[i], 1);
        check_whiteouts(&all[i].whiteouts);
        clear(&all[i].whiteouts);
    }
    free(all);
    clear(&diffs);
}

// ---- Process --------------------------------------------------------------

static void set_env(const char *entry) {
    const char *eq = strchr(entry, '=');
    if (!eq || eq == entry) FAIL("config: malformed Env entry \"%s\"", entry);
    size_t n = eq - entry + 1;
    for (size_t i = 0; i < environment.n; ++i) {
        if (strncmp(environment.at[i], entry, n)) continue;
        free(environment.at[i]);
        environment.at[i] = need(strdup(entry));
        return;
    }
    push(&environment, entry);
}

static int has_env(const char *prefix) {
    for (size_t i = 0; i < environment.n; ++i)
        if (!strncmp(environment.at[i], prefix, strlen(prefix))) return 1;
    return 0;
}

static void append(struct list *to, struct list *from) {
    for (size_t i = 0; i < from->n; ++i) push(to, from->at[i]);
    clear(from);
}

static void check_user(json_object *image) {
    static const char *const ROOT_USERS[] = {"", "0", "root", "0:0", "root:root", "0:root", "root:0", NULL};
    json_object *config = get(image, "config", json_type_object, "config");
    const char *user = config ? string(config, "User", "config User") : "";
    if (!among(user, ROOT_USERS)) FAIL("config: unsupported User \"%s\": only root is mapped", user);
}

static void configure(json_object *image, json_object *overrides) {
    clear(&command);
    clear(&environment);
    free(workdir);

    json_object *config = get(image, "config", json_type_object, "config");
    json_object *none = config ? NULL : need(json_object_new_object());
    if (!config) config = none;

    struct list entrypoint = strings(overrides, "entrypoint", "overrides");
    struct list args = strings(overrides, "args", "overrides");
    // As in Kubernetes, the image's Cmd belongs to the image's Entrypoint. It
    // is not passed to a replacement entrypoint.
    if (!entrypoint.n) {
        entrypoint = strings(config, "Entrypoint", "config Entrypoint");
        if (!args.n) args = strings(config, "Cmd", "config Cmd");
    }
    append(&command, &entrypoint);
    append(&command, &args);
    if (!command.n || !*command.at[0]) FAIL("no command: image and overrides have no entrypoint or args");

    struct list env = strings(config, "Env", "config Env");
    for (size_t i = 0; i < env.n; ++i) set_env(env.at[i]);
    clear(&env);
    if (!has_env("PATH=")) push(&environment, DEFAULT_PATH);
    if (!has_env("HOME=")) {
        int home = open_dir("root", 0);
        push(&environment, home < 0 ? "HOME=/" : "HOME=/root");
        if (home >= 0) close(home);
    }

    const char *cwd = string(config, "WorkingDir", "config WorkingDir");
    if (*cwd && *cwd != '/') FAIL("config: WorkingDir \"%s\" is not absolute", cwd);
    char *relative = normalize(cwd, "config WorkingDir");
    close(make_dir(relative));
    if (asprintf(&workdir, "/%s", relative) < 0) FAIL("out of memory");
    free(relative);
    json_object_put(none);
}

int oci_prepare(const char *layout, const char *overrides) {
    json_object *over = parse(overrides, strlen(overrides), "overrides");
    json_object_object_foreach(over, key, value) {
        (void)value;
        if (strcmp(key, "entrypoint") && strcmp(key, "args")) FAIL("overrides: unknown key \"%s\"", key);
    }
    layout_fd = open(layout, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (layout_fd < 0) SYS_FAIL("open layout %s", layout);
    root_fd = open("root", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (root_fd < 0) SYS_FAIL("open root");
    DIR *dir = fdopendir(openat(root_fd, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC));
    if (!dir) SYS_FAIL("read root");
    for (struct dirent *e; (e = readdir(dir)); )
        if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) FAIL("root is not empty");
    closedir(dir);

    json_object *marker = read_layout_json("oci-layout");
    if (strcmp(string(marker, "imageLayoutVersion", "oci-layout"), "1.0.0"))
        FAIL("oci-layout: unsupported imageLayoutVersion");
    json_object *index = read_layout_json("index.json");
    check_document(index, NULL, INDEX_TYPES, "index.json");
    struct image image = {0};
    select_image(index, &image, 0);
    if (!image.digest) FAIL("layout has no linux/" HOST_ARCH " image");

    check_user(image.config);
    unpack(&image);
    configure(image.config, over);

    free(image.digest);
    json_object_put(image.config);
    json_object_put(image.manifest);
    json_object_put(index);
    json_object_put(marker);
    json_object_put(over);
    close(root_fd);
    close(layout_fd);
    root_fd = layout_fd = -1;
    return 0;
}

// Skip the exit handlers and stdio buffers inherited from the parent.
static _Noreturn void exec_failed(const char *action, const char *path) {
    int status = errno == ENOENT ? 127 : 126;
    dprintf(2, "oci: %s %s: %s\n", action, path, strerror(errno));
    _exit(status);
}

void oci_exec(void) {
    if (!command.n) {
        errno = EINVAL;
        exec_failed("exec", "before oci_prepare");
    }
    // Ignored signals and the mask would otherwise leak from the host runtime.
    for (int sig = 1; sig < NSIG; ++sig) signal(sig, SIG_DFL);
    sigset_t unblocked;
    sigemptyset(&unblocked);
    sigprocmask(SIG_SETMASK, &unblocked, NULL);
    umask(022);
    if (chdir(workdir) < 0) exec_failed("chdir", workdir);
    // execvp searches the PATH of the current environment.
    environ = environment.at;
    execvp(command.at[0], command.at);
    exec_failed("exec", command.at[0]);
}
