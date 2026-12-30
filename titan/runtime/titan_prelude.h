/* TITAN runtime prelude (v0.1).
 *
 * Included verbatim at the top of every TITAN-generated C file.
 * Allocation policy v0.1: leak (malloc, never freed) — the arena /
 * custom-allocator runtime is milestone M4+ (see ROADMAP.md).
 * Strings are NUL-terminated char*; TITAN str operations are
 * byte-based in C (ASCII parity with the interpreter; see SPEC §7).
 */
#ifndef TITAN_PRELUDE_H
#define TITAN_PRELUDE_H

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int64_t titan_argc = 0;
static char **titan_argv = NULL;

static void titan_die(const char *msg) {
    fprintf(stderr, "runtime error: %s\n", msg);
    exit(1);
}

static void *titan_alloc(size_t n) {
    void *p = malloc(n ? n : 1);
    if (!p) titan_die("out of memory");
    return p;
}

static void *titan_realloc(void *p, size_t n) {
    void *q = realloc(p, n ? n : 1);
    if (!q) titan_die("out of memory");
    return q;
}

static char *titan_str_concat(const char *a, const char *b) {
    size_t la = strlen(a), lb = strlen(b);
    char *s = (char *)titan_alloc(la + lb + 1);
    memcpy(s, a, la);
    memcpy(s + la, b, lb + 1);
    return s;
}

static char *titan_str_dup(const char *a) {
    size_t la = strlen(a);
    char *s = (char *)titan_alloc(la + 1);
    memcpy(s, a, la + 1);
    return s;
}

static int64_t titan_str_len(const char *a) {
    return (int64_t)strlen(a);
}

static int64_t titan_str_cmp(const char *a, const char *b) {
    int c = strcmp(a, b);
    return (int64_t)((c > 0) - (c < 0));
}

static char *titan_str_at(const char *a, int64_t i) {
    int64_t n = (int64_t)strlen(a);
    if (i < 0 || i >= n) titan_die("string index out of bounds");
    char *s = (char *)titan_alloc(2);
    s[0] = a[i];
    s[1] = '\0';
    return s;
}

static char *titan_str_slice(const char *a, int64_t lo, int64_t hi) {
    int64_t n = (int64_t)strlen(a);
    if (lo < 0) lo = 0;
    if (hi < lo) hi = lo;
    if (hi > n) hi = n;
    char *s = (char *)titan_alloc((size_t)(hi - lo + 1));
    memcpy(s, a + lo, (size_t)(hi - lo));
    s[hi - lo] = '\0';
    return s;
}

static char *titan_str_upper(const char *a) {
    char *s = titan_str_dup(a);
    for (size_t i = 0; s[i]; i++)
        if (s[i] >= 'a' && s[i] <= 'z') s[i] = (char)(s[i] - 'a' + 'A');
    return s;
}

static char *titan_str_lower(const char *a) {
    char *s = titan_str_dup(a);
    for (size_t i = 0; s[i]; i++)
        if (s[i] >= 'A' && s[i] <= 'Z') s[i] = (char)(s[i] - 'A' + 'a');
    return s;
}

static char *titan_str_trim(const char *a) {
    const char *s = a;
    while (*s == ' ' || *s == '\t' || *s == '\n' || *s == '\r') s++;
    size_t n = strlen(s);
    while (n > 0 && (s[n - 1] == ' ' || s[n - 1] == '\t' ||
                     s[n - 1] == '\n' || s[n - 1] == '\r'))
        n--;
    char *out = (char *)titan_alloc(n + 1);
    memcpy(out, s, n);
    out[n] = '\0';
    return out;
}

static void titan_check_index(int64_t i, int64_t len) {
    if (i < 0 || i >= len) titan_die("index out of bounds");
}

/* -- defer stack (per generated function frame) -- */
typedef void (*TitanDeferFn)(void *);

static void titan_run_defers(TitanDeferFn *fns, void **ctxs, int64_t n) {
    for (int64_t i = n - 1; i >= 0; i--) fns[i](ctxs[i]);
}

/* -- growable string builder -- */
typedef struct { char *buf; int64_t len; int64_t cap; } TitanSB;

static void titan_sb_init(TitanSB *sb) {
    sb->cap = 32;
    sb->len = 0;
    sb->buf = (char *)titan_alloc((size_t)sb->cap);
    sb->buf[0] = '\0';
}

static void titan_sb_grow(TitanSB *sb, int64_t extra) {
    if (sb->len + extra + 1 > sb->cap) {
        while (sb->len + extra + 1 > sb->cap) sb->cap *= 2;
        sb->buf = (char *)titan_realloc(sb->buf, (size_t)sb->cap);
    }
}

static void titan_sb_appn(TitanSB *sb, const char *s, int64_t n) {
    titan_sb_grow(sb, n);
    memcpy(sb->buf + sb->len, s, (size_t)n);
    sb->len += n;
    sb->buf[sb->len] = '\0';
}

static void titan_sb_app(TitanSB *sb, const char *s) {
    titan_sb_appn(sb, s, (int64_t)strlen(s));
}

static void titan_sb_app_int(TitanSB *sb, int64_t v) {
    char tmp[32];
    snprintf(tmp, sizeof(tmp), "%lld", (long long)v);
    titan_sb_app(sb, tmp);
}

static void titan_sb_app_float(TitanSB *sb, double v) {
    char tmp[64];
    /* Match the interpreter: integral floats print with one decimal;
       otherwise the shortest representation that round-trips (like
       Python repr), found by trying increasing %g precisions. */
    if (v == (double)(int64_t)v && v < 1e15 && v > -1e15) {
        snprintf(tmp, sizeof(tmp), "%.1f", v);
    } else {
        tmp[0] = '\0';
        for (int prec = 1; prec <= 17; prec++) {
            snprintf(tmp, sizeof(tmp), "%.*g", prec, v);
            if (strtod(tmp, NULL) == v) break;
        }
        if (!strchr(tmp, '.') && !strchr(tmp, 'e') && !strchr(tmp, 'E') &&
            !strstr(tmp, "inf") && !strstr(tmp, "nan"))
            strncat(tmp, ".0", sizeof(tmp) - strlen(tmp) - 1);
    }
    titan_sb_app(sb, tmp);
}

/* scalar fmt helpers (compound types get generated fmt functions) */
static char *titan_fmt_i64(int64_t v) {
    TitanSB sb; titan_sb_init(&sb); titan_sb_app_int(&sb, v);
    return sb.buf;
}
static char *titan_fmt_f64(double v) {
    TitanSB sb; titan_sb_init(&sb); titan_sb_app_float(&sb, v);
    return sb.buf;
}
static char *titan_fmt_bool(bool v) {
    TitanSB sb; titan_sb_init(&sb);
    titan_sb_app(&sb, v ? "true" : "false");
    return sb.buf;
}
static char *titan_fmt_str(const char *v) { return titan_str_dup(v); }

#endif /* TITAN_PRELUDE_H */
