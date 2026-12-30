"""Production backend for DEVX: typed AST -> C -> native binary.

The C emitter is the v0.1 stand-in for the planned LLVM backend
(see DEVX_ARCHITECTURE.md §1.2: no LLVM/Clang toolchain exists in
the development sandbox, but gcc does).  Semantics are protected by
generated runtime helpers: division/modulo check for zero, indexing
checks bounds, `unwrap` checks presence — the same failures the
interpreter reports, as clean errors instead of crashes.

Unsupported-in-C constructs (JSON values) fail with a clear
compile-time error.  Allocation goes through a bump arena
(devx_arena_alloc): blocks are freed wholesale at exit, and the
`arena {}` statement rewinds its region on block exit (the checker
forbids escapes).  Per-value ownership-driven freeing is future
work (Phase 3), not silent miscompilation.
"""

import copy

from diag import DevxError
from typesys import (
    BOOL, F64, I64, STR, VOID, is_copy, mangle, named, promote, sanitize,
    substitute, type_str,
)

MAX_ALLOC = 1_000_000

RUNTIME_PRELUDE = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <math.h>
#include <dirent.h>
#include <unistd.h>
#include <limits.h>
#include <errno.h>

static int devx_argc = 0;
static char **devx_argv = NULL;

static void devx_die(const char *msg) {
    fprintf(stderr, "devxc runtime error: %s\n", msg);
    exit(1);
}

/* -- arena allocator (v0.6.0) --
   Bump allocation over 64 KiB blocks (16-byte aligned). All runtime
   allocation routes here; individual frees are unnecessary, and
   would-be realloc copies into a fresh slot, abandoning the old
   one. devx_arena_mark/rewind implement scoped regions: the
   `arena {}` statement marks on entry and rewinds on exit (the
   checker forbids escapes across the boundary). All remaining
   blocks are freed wholesale at exit via atexit. */
typedef struct DevxArenaBlock {
    struct DevxArenaBlock *next;
    size_t cap;
    size_t used;
    char pad[8];
} DevxArenaBlock;
static DevxArenaBlock *devx_arena_head = NULL;
static void devx_arena_free_all(void) {
    while (devx_arena_head) {
        DevxArenaBlock *next = devx_arena_head->next;
        free(devx_arena_head);
        devx_arena_head = next;
    }
}
static void *devx_arena_alloc(size_t n) {
    size_t need = (n + 15) & ~(size_t)15;
    if (!devx_arena_head) atexit(devx_arena_free_all);
    if (!devx_arena_head || devx_arena_head->used + need > devx_arena_head->cap) {
        size_t cap = need > 65536 ? need : 65536;
        DevxArenaBlock *b = (DevxArenaBlock *)malloc(sizeof(DevxArenaBlock) + cap);
        if (!b) devx_die("out of memory (arena allocation)");
        b->cap = cap; b->used = 0; b->next = devx_arena_head;
        devx_arena_head = b;
    }
    void *p = (char *)(devx_arena_head + 1) + devx_arena_head->used;
    devx_arena_head->used += need;
    return p;
}
static void *devx_arena_realloc(void *ptr, size_t old_n, size_t new_n) {
    void *q;
    if (new_n <= old_n) return ptr;
    q = devx_arena_alloc(new_n);
    if (old_n > 0) memcpy(q, ptr, old_n);
    return q;
}
typedef struct { DevxArenaBlock *block; size_t used; } DevxArenaMark;
static DevxArenaMark devx_arena_mark(void) {
    DevxArenaMark m;
    m.block = devx_arena_head;
    m.used = devx_arena_head ? devx_arena_head->used : 0;
    return m;
}
static void devx_arena_rewind(DevxArenaMark m) {
    while (devx_arena_head && devx_arena_head != m.block) {
        DevxArenaBlock *next = devx_arena_head->next;
        free(devx_arena_head);
        devx_arena_head = next;
    }
    if (devx_arena_head) devx_arena_head->used = m.used;
}
static void devx_check_index(int64_t idx, int64_t size) {
    if (idx < 0 || idx >= size) {
        char buf[160];
        snprintf(buf, sizeof buf, "index %lld out of bounds (size is %lld)",
                 (long long)idx, (long long)size);
        devx_die(buf);
    }
}
static int64_t devx_div_i64(int64_t a, int64_t b) {
    if (b == 0) devx_die("division by zero");
    if (a == INT64_MIN && b == -1) devx_die("integer overflow in division");
    return a / b;
}
static int64_t devx_mod_i64(int64_t a, int64_t b) {
    if (b == 0) devx_die("division by zero (in `%`)");
    if (a == INT64_MIN && b == -1) return 0;
    return a % b;
}
static double devx_div_f64(double a, double b) {
    if (b == 0.0) devx_die("division by zero");
    return a / b;
}
static double devx_mod_f64(double a, double b) {
    if (b == 0.0) devx_die("division by zero (in `%`)");
    double r = fmod(a, b);
    if (r != 0.0 && ((r < 0) != (b < 0))) r += b;
    return r;
}
static int64_t devx_pow_i64(int64_t a, int64_t b) {
    if (b < 0) devx_die("negative exponent for integer `**` (use floats)");
    __int128 result = 1;
    __int128 base = a;
    int64_t e = b;
    while (e > 0) {
        if (e & 1) {
            result *= base;
            if (result > INT64_MAX || result < INT64_MIN) devx_die("integer overflow in `**`");
        }
        e >>= 1;
        if (e) {
            base *= base;
            if (base > INT64_MAX || base < INT64_MIN) devx_die("integer overflow in `**`");
        }
    }
    return (int64_t)result;
}
static void devx_unwrap_check(bool ok, const char *what) {
    if (!ok) devx_die(what);
}
static void devx_no_match(void) { devx_die("no match arm matched the value"); }

/* -- string builder -- */
typedef struct { char *buf; size_t len; size_t cap; } DevxSB;
static void devx_sb_init(DevxSB *sb) {
    sb->cap = 64; sb->len = 0;
    sb->buf = (char *)devx_arena_alloc(sb->cap);
    sb->buf[0] = '\0';
}
static void devx_sb_grow(DevxSB *sb, size_t need) {
    if (sb->len + need + 1 > sb->cap) {
        size_t old_cap = sb->cap;
        while (sb->len + need + 1 > sb->cap) sb->cap *= 2;
        sb->buf = (char *)devx_arena_realloc(sb->buf, old_cap, sb->cap);
    }
}
static void devx_sb_app(DevxSB *sb, const char *s) {
    size_t n = strlen(s);
    if (sb->len + n > 1000000) devx_die("string is too large");
    devx_sb_grow(sb, n);
    memcpy(sb->buf + sb->len, s, n + 1);
    sb->len += n;
}
static char *devx_xstrdup(const char *s) {
    size_t n = strlen(s) + 1;
    char *p = (char *)devx_arena_alloc(n);
    memcpy(p, s, n);
    return p;
}
static char *devx_str_cat(const char *a, const char *b) {
    DevxSB sb; devx_sb_init(&sb); devx_sb_app(&sb, a); devx_sb_app(&sb, b);
    return sb.buf;
}
static int64_t devx_str_len(const char *s) {
    int64_t n = 0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++)
        if ((*p & 0xC0) != 0x80) n++;
    return n;
}
static int devx_cp_bytes(unsigned char lead) {
    if ((lead & 0x80) == 0) return 1;
    if ((lead & 0xE0) == 0xC0) return 2;
    if ((lead & 0xF0) == 0xE0) return 3;
    if ((lead & 0xF8) == 0xF0) return 4;
    return 1;
}
static int64_t devx_str_byte_offset(const char *s, int64_t cp_index) {
    /* byte offset of codepoint cp_index, or -1 if beyond the end */
    int64_t cp = 0;
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        if (cp == cp_index) return (int64_t)(p - (const unsigned char *)s);
        p += devx_cp_bytes(*p);
        cp++;
    }
    return -1;
}
static char *devx_str_at(const char *s, int64_t idx) {
    int64_t len = devx_str_len(s);
    devx_check_index(idx, len);
    int64_t off = devx_str_byte_offset(s, idx);
    int nb = devx_cp_bytes((unsigned char)s[off]);
    char *out = (char *)devx_arena_alloc(nb + 1);
    memcpy(out, s + off, nb);
    out[nb] = '\0';
    return out;
}
static int64_t devx_str_next_idx(const char *s, int64_t byte_pos) {
    size_t sl = strlen(s);
    if (byte_pos < 0 || (size_t)byte_pos >= sl) return -1;
    return byte_pos + devx_cp_bytes((unsigned char)s[byte_pos]);
}
static char *devx_str_at_byte(const char *s, int64_t byte_pos) {
    int nb = devx_cp_bytes((unsigned char)s[byte_pos]);
    char *out = (char *)devx_arena_alloc(nb + 1);
    memcpy(out, s + byte_pos, nb);
    out[nb] = '\0';
    return out;
}
static char *devx_str_slice(const char *s, int64_t a, int64_t b, bool inclusive) {
    /* indices are codepoint indices; end follows range semantics */
    int64_t start = a, stop = b;
    if (inclusive) stop = (a <= b) ? b + 1 : b - 1;
    DevxSB sb; devx_sb_init(&sb);
    if (start <= b || inclusive) {
        for (int64_t cp = start; ; cp++) {
            if (start <= stop ? (cp >= stop) : (cp <= stop)) break;
            char *ch = devx_str_at(s, cp);
            devx_sb_app(&sb, ch);
        }
    }
    return sb.buf;
}
static char *devx_str_upper(const char *s) {
    char *out = devx_xstrdup(s);
    for (char *p = out; *p; p++) if (*p >= 'a' && *p <= 'z') *p -= 32;
    return out;
}
static char *devx_str_lower(const char *s) {
    char *out = devx_xstrdup(s);
    for (char *p = out; *p; p++) if (*p >= 'A' && *p <= 'Z') *p += 32;
    return out;
}
static char *devx_str_trim(const char *s) {
    const char *a = s;
    while (*a == ' ' || *a == '\t' || *a == '\n' || *a == '\r') a++;
    const char *e = a + strlen(a);
    while (e > a && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\n' || e[-1] == '\r')) e--;
    size_t n = (size_t)(e - a);
    char *out = (char *)devx_arena_alloc(n + 1);
    memcpy(out, a, n); out[n] = '\0';
    return out;
}
static bool devx_str_contains(const char *s, const char *sub) {
    return strstr(s, sub) != NULL;
}
static char *devx_str_replace(const char *s, const char *old, const char *nw) {
    if (old[0] == '\0') devx_die("`replace` pattern must not be empty");
    DevxSB sb; devx_sb_init(&sb);
    size_t olen = strlen(old);
    const char *p = s;
    const char *hit;
    while ((hit = strstr(p, old)) != NULL) {
        size_t pre = (size_t)(hit - p);
        char *tmp = (char *)devx_arena_alloc(pre + 1);
        memcpy(tmp, p, pre); tmp[pre] = '\0';
        devx_sb_app(&sb, tmp);
        devx_sb_app(&sb, nw);
        p = hit + olen;
    }
    devx_sb_app(&sb, p);
    return sb.buf;
}
static bool devx_str_startswith(const char *s, const char *pre) {
    return strncmp(s, pre, strlen(pre)) == 0;
}
static bool devx_str_endswith(const char *s, const char *suf) {
    size_t ls = strlen(s), lf = strlen(suf);
    return ls >= lf && strcmp(s + ls - lf, suf) == 0;
}
static char *devx_str_repeat(const char *s, int64_t n) {
    if (n < 0 || (int64_t)strlen(s) * n > 1000000) devx_die("string repeat is too large or negative");
    DevxSB sb; devx_sb_init(&sb);
    for (int64_t i = 0; i < n; i++) devx_sb_app(&sb, s);
    return sb.buf;
}
typedef struct { char **items; int64_t len; } DevxStrVec;
static DevxStrVec devx_str_split(const char *s, const char *sep) {
    if (sep[0] == '\0') devx_die("`split` needs a non-empty string separator");
    DevxStrVec v; v.items = NULL; v.len = 0;
    int64_t cap = 0;
    size_t slen = strlen(sep);
    const char *p = s;
    for (;;) {
        const char *hit = strstr(p, sep);
        size_t n = hit ? (size_t)(hit - p) : strlen(p);
        char *part = (char *)devx_arena_alloc(n + 1);
        memcpy(part, p, n); part[n] = '\0';
        if (v.len == cap) { cap = cap ? cap * 2 : 8; v.items = (char **)devx_arena_realloc(v.items, v.len * sizeof(char *), cap * sizeof(char *)); }
        v.items[v.len++] = part;
        if (!hit) break;
        p = hit + slen;
    }
    return v;
}
static DevxStrVec devx_str_chars(const char *s) {
    DevxStrVec v; v.items = NULL; v.len = 0;
    int64_t cap = 0;
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        int nb = devx_cp_bytes(*p);
        char *ch = (char *)devx_arena_alloc(nb + 1);
        memcpy(ch, p, nb); ch[nb] = '\0';
        if (v.len == cap) { cap = cap ? cap * 2 : 8; v.items = (char **)devx_arena_realloc(v.items, v.len * sizeof(char *), cap * sizeof(char *)); }
        v.items[v.len++] = ch;
        p += nb;
    }
    return v;
}

/* -- scalar formatting (matches the interpreter's devx_str) -- */
static char *devx_fmt_i64(int64_t v) {
    char buf[32];
    snprintf(buf, sizeof buf, "%lld", (long long)v);
    return devx_xstrdup(buf);
}
static char *devx_fmt_bool(bool v) { return devx_xstrdup(v ? "true" : "false"); }
static char *devx_fmt_f64(double v) {
    char buf[64];
    snprintf(buf, sizeof buf, "%.15g", v);
    if (strpbrk(buf, ".eEnN") == NULL) {
        size_t n = strlen(buf);
        buf[n] = '.'; buf[n + 1] = '0'; buf[n + 2] = '\0';
    }
    return devx_xstrdup(buf);
}
static int64_t devx_parse_i64(const char *s) {
    while (*s == ' ' || *s == '\t' || *s == '\n' || *s == '\r') s++;
    char *end = NULL;
    long long v = strtoll(s, &end, 10);
    if (end == s) {
        char buf[256];
        snprintf(buf, sizeof buf, "cannot parse int from \"%s\"", s);
        devx_die(buf);
    }
    while (*end == ' ' || *end == '\t' || *end == '\n' || *end == '\r') end++;
    if (*end != '\0') {
        char buf[256];
        snprintf(buf, sizeof buf, "cannot parse int from \"%s\"", s);
        devx_die(buf);
    }
    return (int64_t)v;
}
static double devx_parse_f64(const char *s) {
    while (*s == ' ' || *s == '\t' || *s == '\n' || *s == '\r') s++;
    char *end = NULL;
    double v = strtod(s, &end);
    if (end == s) {
        char buf[256];
        snprintf(buf, sizeof buf, "cannot parse float from \"%s\"", s);
        devx_die(buf);
    }
    while (*end == ' ' || *end == '\t' || *end == '\n' || *end == '\r') end++;
    if (*end != '\0') {
        char buf[256];
        snprintf(buf, sizeof buf, "cannot parse float from \"%s\"", s);
        devx_die(buf);
    }
    return v;
}
static char *devx_read_line(const char *prompt) {
    if (prompt) { fputs(prompt, stdout); fflush(stdout); }
    char *line = NULL;
    size_t cap = 0;
    ssize_t nr = getline(&line, &cap, stdin);
    if (nr < 0) devx_die("input() reached end of input");
    while (nr > 0 && (line[nr - 1] == '\n' || line[nr - 1] == '\r')) line[--nr] = '\0';
    return line;
}
static const char *devx_env(const char *name, const char *deflt, bool has_default) {
    const char *v = getenv(name);
    if (v) return v;
    if (has_default) return deflt;
    char buf[256];
    snprintf(buf, sizeof buf, "environment variable \"%s\" is not set", name);
    devx_die(buf);
    return NULL;
}
static char *devx_read_file_all(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) {
        char buf[1024];
        snprintf(buf, sizeof buf, "cannot open \"%s\" for reading: %s", path, strerror(errno));
        devx_die(buf);
    }
    DevxSB sb; devx_sb_init(&sb);
    char chunk[8192];
    size_t nr;
    while ((nr = fread(chunk, 1, sizeof chunk, f)) > 0) {
        devx_sb_grow(&sb, nr);
        memcpy(sb.buf + sb.len, chunk, nr);
        sb.len += nr;
        sb.buf[sb.len] = '\0';
    }
    fclose(f);
    return sb.buf;
}
static void devx_write_file_all(const char *path, const char *text) {
    FILE *f = fopen(path, "w");
    if (!f) {
        char buf[1024];
        snprintf(buf, sizeof buf, "cannot open \"%s\" for writing: %s", path, strerror(errno));
        devx_die(buf);
    }
    fputs(text, f);
    fclose(f);
}
static DevxStrVec devx_split_lines(const char *text) {
    DevxStrVec v; v.items = NULL; v.len = 0;
    int64_t cap = 0;
    const char *p = text;
    while (*p) {
        const char *nl = strchr(p, '\n');
        size_t n = nl ? (size_t)(nl - p) : strlen(p);
        if (n > 0 && p[n - 1] == '\r') n--;
        char *line = (char *)devx_arena_alloc(n + 1);
        memcpy(line, p, n); line[n] = '\0';
        if (v.len == cap) { cap = cap ? cap * 2 : 8; v.items = (char **)devx_arena_realloc(v.items, v.len * sizeof(char *), cap * sizeof(char *)); }
        v.items[v.len++] = line;
        if (!nl) break;
        p = nl + 1;
    }
    return v;
}
static int devx_cmp_str(const void *a, const void *b) {
    return strcmp(*(char *const *)a, *(char *const *)b);
}
static DevxStrVec devx_list_dir(const char *path) {
    DIR *d = opendir(path);
    if (!d) {
        char buf[1024];
        snprintf(buf, sizeof buf, "cannot list directory \"%s\": %s", path, strerror(errno));
        devx_die(buf);
    }
    DevxStrVec v; v.items = NULL; v.len = 0;
    int64_t cap = 0;
    struct dirent *ent;
    while ((ent = readdir(d)) != NULL) {
        if (strcmp(ent->d_name, ".") == 0 || strcmp(ent->d_name, "..") == 0) continue;
        if (v.len == cap) { cap = cap ? cap * 2 : 8; v.items = (char **)devx_arena_realloc(v.items, v.len * sizeof(char *), cap * sizeof(char *)); }
        v.items[v.len++] = devx_xstrdup(ent->d_name);
    }
    closedir(d);
    qsort(v.items, (size_t)v.len, sizeof(char *), devx_cmp_str);
    return v;
}
"""


def c_str_literal(text):
    out = ['"']
    for ch in text:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif o < 0x20:
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


class CBackend:
    def __init__(self, info):
        self.info = info
        self.entry_name = info.get("entry")
        self.structs = info["structs"]
        self.enums = info["enums"]
        self.fns = info["fns"]
        self.param_types = set()      # parametric type tuples needed
        self.named_needed = set()     # named types reachable
        self.fn_types = set()         # ('fn', ...) typedefs needed
        self.lambda_sites = []        # closure sites: dicts from _collect_lambda_sites
        self.thunks = {}              # (c_name, sig mangle) -> thunk info
        self._register_stack = []

    # ------------------------------------------------------------------
    def generate(self, programs, instances):
        self._instances = instances
        self._collect_types(programs, instances)
        # Functions to emit: plain decls + generic instances.
        self._fn_list = []  # (c_name, decl, param_tys, ret_ty)
        for name, decl in self.fns.items():
            if decl["type_params"]:
                continue
            param_tys = [p["ty"] for p in decl["params"]]
            ret = decl["return_type"] if decl["return_type"] is not None else \
                self.info["fn_returns"].get(name, VOID)
            self._fn_list.append((self._c_fn_name(name), decl, param_tys, ret))
        for key, inst in instances.items():
            decl = inst["decl"]
            subst = inst["subst"]
            param_tys = [substitute(p["ty"], subst) for p in decl["params"]]
            c_name = self._c_fn_name(decl["name"]) + "__" + \
                "_".join(mangle(t) for t in inst["type_args"])
            self._fn_list.append((c_name, decl, param_tys, inst["ret"]))
        # Re-collect with instance param types resolved.
        for _n, decl, param_tys, ret in self._fn_list:
            for t in param_tys:
                self._ensure_type(t)
            self._ensure_type(ret)
        self._collect_lambda_sites(programs)
        lines = []
        lines.append(RUNTIME_PRELUDE)
        lines.extend(self._emit_fwd_typedefs())
        lines.extend(self._emit_fn_typedefs())
        lines.extend(self._emit_type_definitions())
        lines.extend(self._emit_clos_typedefs())
        lines.extend(self._emit_type_helpers())
        lines.extend(self._emit_consts())
        lines.extend(self._emit_prototypes())
        lines.extend(self._emit_functions())
        lines.append(self._emit_main_wrapper())
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------
    def _collect_types(self, programs, instances):
        def walk(node):
            if isinstance(node, dict):
                ty = node.get("ty")
                if isinstance(ty, tuple) and ty:
                    self._ensure_type(ty)
                et = node.get("elem_ty")
                if isinstance(et, tuple) and et:
                    self._ensure_type(et)
                dt = node.get("declared_ty")
                if isinstance(dt, tuple) and dt:
                    self._ensure_type(dt)
                for t in node.get("param_tys", []) or []:
                    if isinstance(t, tuple):
                        self._ensure_type(t)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
            elif isinstance(node, tuple):
                for v in node:
                    walk(v)

        for prog in programs:
            for decl in prog["decls"]:
                if decl["kind"] == "fn_decl" and decl.get("type_params"):
                    continue
                walk(decl)
        for inst in instances.values():
            walk(inst["decl"]["body"])
            for ta in inst["type_args"]:
                self._ensure_type(ta)

    def _ensure_type(self, ty):
        if not isinstance(ty, tuple) or not ty:
            return
        kind = ty[0]
        if kind in ("list", "option"):
            if ty not in self.param_types:
                self.param_types.add(ty)
                self._ensure_type(ty[1])
        elif kind == "result":
            if ty not in self.param_types:
                self.param_types.add(ty)
                self._ensure_type(ty[1])
                self._ensure_type(ty[2])
        elif kind == "tuple":
            if ty not in self.param_types:
                self.param_types.add(ty)
                for e in ty[1]:
                    self._ensure_type(e)
        elif kind == "named":
            if ty[1] not in self.named_needed:
                self.named_needed.add(ty[1])
                if ty[1] in self.structs:
                    for f in self.structs[ty[1]]["fields"]:
                        self._ensure_type(f["ty"])
                elif ty[1] in self.enums:
                    for payload in self.enums[ty[1]]["variants"].values():
                        for t in payload:
                            self._ensure_type(t)
        elif kind == "fn":
            if ty not in self.fn_types:
                self.fn_types.add(ty)
                for p in ty[1]:
                    self._ensure_type(p)
                self._ensure_type(ty[2])

    # ------------------------------------------------------------------
    def c_type(self, ty):
        if ty is None or ty == ("unknown",):
            return "int64_t"
        kind = ty[0]
        if kind == "void":
            return "void"
        if kind == "bool":
            return "bool"
        if kind == "i64":
            return "int64_t"
        if kind == "f64":
            return "double"
        if kind == "str":
            return "const char *"
        if kind == "named":
            return sanitize(ty[1])
        if kind == "list":
            return f"DevxList_{mangle(ty)} *"
        if kind == "option":
            return f"DevxOption_{mangle(ty)}"
        if kind == "result":
            return f"DevxResult_{mangle(ty)}"
        if kind == "tuple":
            return f"DevxTuple_{mangle(ty)}"
        if kind == "fn":
            return f"DevxFn_{mangle(ty)}"
        if kind == "var":
            return "int64_t"
        raise DevxError(f"the C backend does not support type "
                        f"{type_str(ty)} in v0.1")

    def _c_fn_name(self, devx_name):
        if devx_name == self.entry_name:
            return "devx_main"
        return devx_name.replace(".", "__")

    def _complete_deps(self, ty):
        """Types that must be fully defined before `ty` can be defined."""
        kind = ty[0]
        deps = []
        if kind == "list":
            return deps
        if kind == "option":
            inner = ty[1]
            if inner[0] in ("named", "option", "result", "tuple"):
                deps.append(inner)
            return deps
        if kind == "result":
            for inner in (ty[1], ty[2]):
                if inner[0] in ("named", "option", "result", "tuple"):
                    deps.append(inner)
            return deps
        if kind == "tuple":
            return [e for e in ty[1]
                    if e[0] in ("named", "option", "result", "tuple")]
        if kind == "named":
            name = ty[1]
            if name in self.structs:
                for f in self.structs[name]["fields"]:
                    ft = f["ty"]
                    if ft[0] in ("named", "option", "result", "tuple"):
                        deps.append(ft)
            elif name in self.enums:
                for payload in self.enums[name]["variants"].values():
                    for t in payload:
                        if t[0] in ("named", "option", "result", "tuple"):
                            deps.append(t)
            return deps
        return deps

    def _emit_fwd_typedefs(self):
        lines = []
        for name in sorted(self.named_needed):
            cn = sanitize(name)
            lines.append(f"typedef struct {cn} {cn};")
        for ty in sorted(self.param_types, key=lambda t: mangle(t)):
            base = self._param_base(ty)
            lines.append(f"typedef struct {base} {base};")
        if lines:
            lines.append("")
        return lines

    def _emit_type_definitions(self):
        lines = []
        # Topo order over all definitions.
        all_types = list(self.param_types) + [named(n) for n in self.named_needed]
        order = []
        state = {}

        def visit(ty):
            st = state.get(ty)
            if st == "done":
                return
            if st == "visiting":
                raise DevxError(
                    f"recursive type layout through {type_str(ty)} is not "
                    f"supported by the C backend in v0.1 (wrap it in a list)")
            state[ty] = "visiting"
            for dep in self._complete_deps(ty):
                visit(dep)
            state[ty] = "done"
            order.append(ty)

        for ty in all_types:
            visit(ty)
        for ty in order:
            lines.extend(self._define_type(ty))
        return lines

    def _param_base(self, ty):
        kind = ty[0]
        if kind == "list":
            return f"DevxList_{mangle(ty)}"
        if kind == "option":
            return f"DevxOption_{mangle(ty)}"
        if kind == "result":
            return f"DevxResult_{mangle(ty)}"
        if kind == "tuple":
            return f"DevxTuple_{mangle(ty)}"
        raise AssertionError(ty)

    def _define_type(self, ty):
        kind = ty[0]
        lines = []
        if kind == "list":
            elem_c = self.c_type(ty[1])
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ {elem_c} *data; int64_t len; int64_t cap; }};")
            return lines
        if kind == "option":
            elem_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ bool some; {elem_c} val; }};")
            return lines
        if kind == "result":
            ok_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            err_c = self.c_type(ty[2]) if ty[2] != VOID else "int64_t"
            base = self._param_base(ty)
            lines.append(f"struct {base} {{ bool ok; {ok_c} val; {err_c} err; }};")
            return lines
        if kind == "tuple":
            base = self._param_base(ty)
            fields = " ".join(f"{self.c_type(et)} a{i};"
                              for i, et in enumerate(ty[1]))
            lines.append(f"struct {base} {{ {fields} }};")
            return lines
        if kind == "named":
            name = ty[1]
            cname = sanitize(name)
            if name in self.structs:
                lines.append(f"struct {cname} {{")
                for f in self.structs[name]["fields"]:
                    lines.append(f"    {self.c_type(f['ty'])} {f['name']};")
                lines.append("};")
                return lines
            if name in self.enums:
                variants = self.enums[name]["order"]
                for i, v in enumerate(variants):
                    lines.append(f"enum {{ DevxTag_{cname}_{v} = {i} }};")
                lines.append(f"struct {cname} {{ int tag; union {{")
                for v in variants:
                    payload = self.enums[name]["variants"][v]
                    if payload:
                        fields = " ".join(
                            f"{self.c_type(t)} a{i};" for i, t in enumerate(payload))
                        lines.append(f"    struct {{ {fields} }} v_{v};")
                    else:
                        lines.append(f"    struct {{ int _empty; }} v_{v};")
                lines.append("} u; };")
                return lines
        return lines

    def _emit_fn_typedefs(self):
        # Every DEVX fn value is a fat closure struct {ctx, fn}: named
        # functions get ctx=NULL plus a generated thunk; lambdas point
        # ctx at their capture struct. Calls go through .fn(.ctx, ...).
        lines = []
        for ty in sorted(self.fn_types, key=lambda t: mangle(t)):
            ret = self.c_type(ty[2])
            params = ", ".join(["void *"] + [self.c_type(p) for p in ty[1]])
            lines.append(
                f"typedef struct {{ void *ctx; {ret} (*fn)({params}); }} "
                f"DevxFn_{mangle(ty)};")
        if self.fn_types:
            lines.append("")
        return lines

    def _emit_clos_typedefs(self):
        lines = []
        for sid, site in enumerate(self.lambda_sites):
            caps = site["captures"]
            if caps:
                fields = "".join(
                    f"    {self.c_type(c['ty'])} {c['name']};\n" for c in caps)
            else:
                fields = "    int64_t __unused;\n"
            lines.append(f"struct DevxClos_{sid}_s {{\n{fields}}};")
            lines.append(f"typedef struct DevxClos_{sid}_s *DevxClos_{sid};")
        if lines:
            lines.append("")
        return lines

    def _collect_lambda_sites(self, programs):
        """Pre-pass over everything that will be generated: assign an id
        to every lambda node (stamped as _site) and register a thunk for
        every named function used as a value, so typedefs and prototypes
        can be emitted before any function body is generated."""
        seen = set()
        fn_cnames = {c for c, _d, _p, _r in self._fn_list}

        def register_thunk(c_name, sig_ty, devx_name):
            key = (c_name, mangle(sig_ty))
            if key in self.thunks:
                return
            base = f"devx_thunk_{c_name}__{mangle(sig_ty)}"
            name = base
            n = 2
            taken = fn_cnames | {t["name"] for t in self.thunks.values()}
            while name in taken:
                name = f"{base}_{n}"
                n += 1
            self.thunks[key] = {"name": name, "sig": sig_ty,
                                "target": c_name, "devx_name": devx_name}

        def walk(v):
            if isinstance(v, dict):
                kind = v.get("kind")
                if kind == "lambda":
                    if id(v) not in seen:
                        seen.add(id(v))
                        v["_site"] = len(self.lambda_sites)
                        self.lambda_sites.append({
                            "node": v,
                            "captures": v.get("captures") or [],
                            "param_tys": v.get("param_tys") or [],
                            "ret": v.get("ret_ty"),
                        })
                elif kind == "name":
                    ty = v.get("ty")
                    res = v.get("resolved") or {}
                    nm = res["name"] if res.get("kind") == "fn" else v.get("name")
                    if (isinstance(ty, tuple) and ty and ty[0] == "fn"
                            and nm in self.fns
                            and not self.fns[nm].get("type_params")):
                        register_thunk(self._c_fn_name(nm), ty, nm)
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)

        for _c, decl, _pt, _r in self._fn_list:
            walk(decl)
        for prog in programs:
            for decl in prog["decls"]:
                if decl["kind"] == "const_decl":
                    walk(decl.get("value"))
        for spec in self.structs.values():
            for f in spec["fields"]:
                if f.get("default") is not None:
                    walk(f["default"])

    def _thunk_for(self, c_name, sig_ty):
        info = self.thunks.get((c_name, mangle(sig_ty)))
        if info is None:
            raise DevxError(
                "C backend: internal: function used as a value was not "
                "pre-registered for a thunk")
        return info["name"]

    def _thunk_params(self, sig_ty):
        parts = ["void *v___tctx"]
        for i, t in enumerate(sig_ty[1]):
            parts.append(self._param_decl_c(
                {"name": f"__a{i}", "mode": "own"}, t))
        return ", ".join(parts)

    @staticmethod
    def _cast_str(expr, from_ty, to_ty):
        if to_ty == F64 and from_ty == I64:
            return f"(double)({expr})"
        if to_ty == I64 and from_ty == F64:
            return f"(int64_t)({expr})"
        return expr

    # ------------------------------------------------------------------
    # Per-type helpers: clone / eq / fmt / list ops / constructors
    # ------------------------------------------------------------------
    def _clone_expr(self, expr, ty):
        if ty in (I64, F64, BOOL, STR, VOID) or ty is None:
            return expr
        if ty is not None and ty[0] == "fn":
            return expr  # fat struct copy shares capture cells
        return f"devx_clone_{mangle(ty)}({expr})"

    def _eq_expr(self, a, b, ty):
        if ty in (I64, F64, BOOL) or ty == UNKNOWN_TY:
            return f"({a} == {b})"
        if ty == STR:
            return f"(strcmp({a}, {b}) == 0)"
        if ty is not None and ty[0] == "fn":
            return f"(({a}).fn == ({b}).fn && ({a}).ctx == ({b}).ctx)"
        return f"devx_eq_{mangle(ty)}({a}, {b})"

    def _fmt_expr(self, expr, ty):
        if ty == STR:
            return expr
        if ty == I64:
            return f"devx_fmt_i64({expr})"
        if ty == F64:
            return f"devx_fmt_f64({expr})"
        if ty == BOOL:
            return f"devx_fmt_bool({expr})"
        if ty is not None and ty[0] == "fn":
            return '"<fn>"'
        return f"devx_fmt_{mangle(ty)}({expr})"

    def _emit_type_helpers(self):
        lines = []
        # Prototypes first (mutual recursion between type helpers).
        for ty in self._helper_types():
            m = mangle(ty)
            ct = self.c_type(ty)
            lines.append(f"static {ct} devx_clone_{m}({ct} v);")
            lines.append(f"static bool devx_eq_{m}({ct} a, {ct} b);")
            lines.append(f"static char *devx_fmt_{m}({ct} v);")
            if ty[0] == "list":
                base = self._param_base(ty)
                lines.append(f"static {base} *devx_{m}_new(void);")
                lines.append(f"static void devx_{m}_push({base} *xs, {self.c_type(ty[1])} v);")
        lines.append("")
        for ty in self._helper_types():
            lines.extend(self._gen_clone(ty))
            lines.extend(self._gen_eq(ty))
            lines.extend(self._gen_fmt(ty))
            if ty[0] == "list":
                lines.extend(self._gen_list_ops(ty))
        # Constructors for enums / option / result.
        for name in sorted(self.named_needed):
            if name in self.enums:
                lines.extend(self._gen_enum_ctors(name))
        for ty in sorted(self.param_types, key=lambda t: mangle(t)):
            lines.extend(self._gen_param_ctors(ty))
        return lines

    def _helper_types(self):
        types = []
        for n in sorted(self.named_needed):
            types.append(named(n))
        for ty in sorted(self.param_types, key=lambda t: mangle(t)):
            types.append(ty)
        return types

    def _gen_clone(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static {ct} devx_clone_{m}({ct} v) {{"]
        if ty[0] == "list":
            base = self._param_base(ty)
            L.append(f"    {base} *out = devx_{m}_new();")
            L.append(f"    for (int64_t i = 0; i < v->len; i++) "
                     f"devx_{m}_push(out, {self._clone_expr('v->data[i]', ty[1])});")
            L.append("    return out;")
        elif ty[0] == "option":
            L.append(f"    {ct} out; out.some = v.some;")
            if ty[1] != VOID:
                L.append(f"    out.val = {self._clone_expr('v.val', ty[1])};")
            L.append("    return out;")
        elif ty[0] == "result":
            L.append(f"    {ct} out; out.ok = v.ok;")
            if ty[1] != VOID:
                L.append(f"    out.val = {self._clone_expr('v.val', ty[1])};")
            if ty[2] != VOID:
                L.append(f"    out.err = {self._clone_expr('v.err', ty[2])};")
            L.append("    return out;")
        elif ty[0] == "tuple":
            L.append(f"    {ct} out;")
            for i, et in enumerate(ty[1]):
                L.append(f"    out.a{i} = {self._clone_expr(f'v.a{i}', et)};")
            L.append("    return out;")
        elif ty[0] == "named" and ty[1] in self.structs:
            L.append(f"    {ct} out;")
            for f in self.structs[ty[1]]["fields"]:
                L.append(f"    out.{f['name']} = {self._clone_expr('v.' + f['name'], f['ty'])};")
            L.append("    return out;")
        elif ty[0] == "named" and ty[1] in self.enums:
            L.append(f"    {ct} out; out.tag = v.tag;")
            L.append("    switch (v.tag) {")
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case DevxTag_{sanitize(ty[1])}_{vname}:")
                for i, pt in enumerate(payload):
                    L.append(f"        out.u.v_{vname}.a{i} = "
                             f"{self._clone_expr(f'v.u.v_{vname}.a{i}', pt)};")
                L.append("        break;")
            L.append("    }")
            L.append("    return out;")
        L.append("}")
        L.append("")
        return L

    def _gen_eq(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static bool devx_eq_{m}({ct} a, {ct} b) {{"]
        if ty[0] == "list":
            L.append("    if (a->len != b->len) return false;")
            L.append(f"    for (int64_t i = 0; i < a->len; i++) "
                     f"if (!{self._eq_expr('a->data[i]', 'b->data[i]', ty[1])}) return false;")
            L.append("    return true;")
        elif ty[0] == "option":
            L.append("    if (a.some != b.some) return false;")
            if ty[1] == VOID:
                L.append("    return true;")
            else:
                L.append(f"    return !a.some || {self._eq_expr('a.val', 'b.val', ty[1])};")
        elif ty[0] == "result":
            L.append("    if (a.ok != b.ok) return false;")
            conds = []
            if ty[1] != VOID:
                conds.append(self._eq_expr('a.val', 'b.val', ty[1]))
            if ty[2] != VOID:
                conds.append(self._eq_expr('a.err', 'b.err', ty[2]))
            if ty[1] != VOID and ty[2] != VOID:
                L.append(f"    if (a.ok) return {conds[0]};")
                L.append(f"    return {conds[1]};")
            elif conds:
                L.append(f"    return {conds[0]};")
            else:
                L.append("    return true;")
        elif ty[0] == "tuple":
            for i, et in enumerate(ty[1]):
                L.append(f"    if (!{self._eq_expr(f'a.a{i}', f'b.a{i}', et)}) return false;")
            L.append("    return true;")
        elif ty[0] == "named" and ty[1] in self.structs:
            for f in self.structs[ty[1]]["fields"]:
                L.append(f"    if (!{self._eq_expr('a.' + f['name'], 'b.' + f['name'], f['ty'])}) return false;")
            L.append("    return true;")
        elif ty[0] == "named" and ty[1] in self.enums:
            L.append("    if (a.tag != b.tag) return false;")
            L.append("    switch (a.tag) {")
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case DevxTag_{sanitize(ty[1])}_{vname}:")
                if not payload:
                    L.append("        return true;")
                else:
                    cond = " && ".join(
                        self._eq_expr(f'a.u.v_{vname}.a{i}', f'b.u.v_{vname}.a{i}', pt)
                        for i, pt in enumerate(payload))
                    L.append(f"        return {cond};")
            L.append("    }")
            L.append("    return false;")
        L.append("}")
        L.append("")
        return L

    def _gen_fmt(self, ty):
        m = mangle(ty)
        ct = self.c_type(ty)
        L = [f"static char *devx_fmt_{m}({ct} v) {{"]
        L.append("    DevxSB sb; devx_sb_init(&sb);")
        if ty[0] == "list":
            base = self._param_base(ty)
            L.append('    devx_sb_app(&sb, "[");')
            L.append(f"    for (int64_t i = 0; i < v->len; i++) {{")
            L.append('        if (i > 0) devx_sb_app(&sb, ", ");')
            L.append(f"        devx_sb_app(&sb, {self._fmt_expr('v->data[i]', ty[1])});")
            L.append("    }")
            L.append('    devx_sb_app(&sb, "]");')
        elif ty[0] == "option":
            if ty[1] == VOID:
                L.append('    devx_sb_app(&sb, v.some ? "Some(())" : "None");')
            else:
                L.append('    if (v.some) { devx_sb_app(&sb, "Some(");')
                L.append(f"        devx_sb_app(&sb, {self._fmt_expr('v.val', ty[1])});")
                L.append('        devx_sb_app(&sb, ")"); }')
                L.append('    else devx_sb_app(&sb, "None");')
        elif ty[0] == "result":
            L.append('    devx_sb_app(&sb, v.ok ? "Ok(" : "Err(");')
            if ty[1] != VOID and ty[2] != VOID:
                L.append(f"    devx_sb_app(&sb, {self._fmt_expr('v.val', ty[1])});")
                L.append('    if (!v.ok) { /* append err below */ }')
                # simpler: rebuild conditionally below is messy; use if/else:
                L[-2] = '    if (v.ok) { ' + \
                    f"devx_sb_app(&sb, {self._fmt_expr('v.val', ty[1])});" + ' }'
                L.append(f"    else {{ /* err already appended? */ }}")
                L[-1] = f"    else devx_sb_app(&sb, {self._fmt_expr('v.err', ty[2])});"
            elif ty[1] != VOID:
                L.append(f"    if (v.ok) devx_sb_app(&sb, {self._fmt_expr('v.val', ty[1])});")
            elif ty[2] != VOID:
                L.append(f"    if (!v.ok) devx_sb_app(&sb, {self._fmt_expr('v.err', ty[2])});")
            L.append('    devx_sb_app(&sb, ")");')
        elif ty[0] == "tuple":
            L.append('    devx_sb_app(&sb, "(");')
            for i, et in enumerate(ty[1]):
                if i:
                    L.append('    devx_sb_app(&sb, ", ");')
                L.append(f"    devx_sb_app(&sb, {self._fmt_expr(f'v.a{i}', et)});")
            if len(ty[1]) == 1:
                L.append('    devx_sb_app(&sb, ",");')
            L.append('    devx_sb_app(&sb, ")");')
        elif ty[0] == "named" and ty[1] in self.structs:
            short = ty[1].rsplit(".", 1)[-1]
            L.append(f'    devx_sb_app(&sb, "{short} {{ ");')
            fields = self.structs[ty[1]]["fields"]
            for i, f in enumerate(fields):
                if i:
                    L.append('    devx_sb_app(&sb, ", ");')
                L.append(f'    devx_sb_app(&sb, "{f["name"]}: ");')
                L.append(f"    devx_sb_app(&sb, {self._fmt_expr('v.' + f['name'], f['ty'])});")
            L.append('    devx_sb_app(&sb, " }");')
        elif ty[0] == "named" and ty[1] in self.enums:
            L.append("    switch (v.tag) {")
            short = ty[1].rsplit(".", 1)[-1]
            for vname in self.enums[ty[1]]["order"]:
                payload = self.enums[ty[1]]["variants"][vname]
                L.append(f"    case DevxTag_{sanitize(ty[1])}_{vname}:")
                if not payload:
                    L.append(f'        devx_sb_app(&sb, "{short}.{vname}");')
                else:
                    L.append(f'        devx_sb_app(&sb, "{short}.{vname}(");')
                    for i, pt in enumerate(payload):
                        if i:
                            L.append('        devx_sb_app(&sb, ", ");')
                        L.append(f"        devx_sb_app(&sb, "
                                 f"{self._fmt_expr(f'v.u.v_{vname}.a{i}', pt)});")
                    L.append('        devx_sb_app(&sb, ")");')
                L.append("        break;")
            L.append("    }")
        L.append("    return sb.buf;")
        L.append("}")
        L.append("")
        return L

    def _gen_list_ops(self, ty):
        m = mangle(ty)
        base = self._param_base(ty)
        elem_c = self.c_type(ty[1])
        L = []
        L.append(f"static {base} *devx_{m}_new(void) {{")
        L.append(f"    {base} *xs = ({base} *)devx_arena_alloc(sizeof({base}));")
        L.append("    xs->cap = 8; xs->len = 0;")
        L.append(f"    xs->data = ({elem_c} *)devx_arena_alloc(xs->cap * sizeof({elem_c}));")
        L.append("    return xs;")
        L.append("}")
        L.append(f"static void devx_{m}_push({base} *xs, {elem_c} v) {{")
        L.append("    if (xs->len == xs->cap) {")
        L.append("        int64_t old_cap = xs->cap;")
        L.append("        xs->cap = old_cap ? old_cap * 2 : 8;")
        L.append(f"        xs->data = ({elem_c} *)devx_arena_realloc(xs->data, old_cap * sizeof({elem_c}), xs->cap * sizeof({elem_c}));")
        L.append("    }")
        L.append("    xs->data[xs->len++] = v;")
        L.append("}")
        L.append(f"static {base} *devx_{m}_concat({base} *a, {base} *b) {{")
        L.append(f"    {base} *out = devx_{m}_new();")
        L.append("    for (int64_t i = 0; i < a->len; i++) devx_%s_push(out, a->data[i]);" % m)
        L.append("    for (int64_t i = 0; i < b->len; i++) devx_%s_push(out, b->data[i]);" % m)
        L.append("    return out;")
        L.append("}")
        L.append(f"static {base} *devx_{m}_repeat({base} *a, int64_t n) {{")
        L.append('    if (n < 0 || a->len * n > 1000000) devx_die("list repeat is too large or negative");')
        L.append(f"    {base} *out = devx_{m}_new();")
        L.append("    for (int64_t r = 0; r < n; r++)")
        L.append("        for (int64_t i = 0; i < a->len; i++) devx_%s_push(out, a->data[i]);" % m)
        L.append("    return out;")
        L.append("}")
        L.append(f"static {base} *devx_{m}_slice({base} *a, int64_t lo, int64_t hi, bool inclusive) {{")
        L.append(f"    {base} *out = devx_{m}_new();")
        L.append("    int64_t step = (lo <= hi) ? 1 : -1;")
        L.append("    int64_t stop = inclusive ? (step > 0 ? hi + 1 : hi - 1) : hi;")
        L.append("    for (int64_t i = lo; step > 0 ? (i < stop) : (i > stop); i += step) {")
        L.append("        devx_check_index(i, a->len);")
        L.append("        devx_%s_push(out, a->data[i]);" % m)
        L.append("    }")
        L.append("    return out;")
        L.append("}")
        if ty == ("list", STR):
            L.append(f"static char *devx_str_join({base} *xs) {{")
            L.append("    DevxSB sb; devx_sb_init(&sb);")
            L.append("    for (int64_t i = 0; i < xs->len; i++)")
            L.append("        devx_sb_app(&sb, xs->data[i]);")
            L.append("    return sb.buf;")
            L.append("}")
        # sort comparator + sort (only for sortable element types)
        if ty[1] in (I64, F64, STR, BOOL):
            em = mangle(ty[1])
            L.append(f"static int devx_elemcmp_{em}(const void *pa, const void *pb) {{")
            L.append(f"    {elem_c} a = *({elem_c} *)pa;")
            L.append(f"    {elem_c} b = *({elem_c} *)pb;")
            if ty[1] == STR:
                L.append("    return strcmp(a, b);")
            elif ty[1] == BOOL:
                L.append("    return (int)a - (int)b;")
            else:
                L.append("    return (a > b) - (a < b);")
            L.append("}")
            L.append(f"static void devx_{m}_sort({base} *xs) {{")
            L.append(f"    qsort(xs->data, (size_t)xs->len, sizeof({elem_c}), devx_elemcmp_{em});")
            L.append("}")
        L.append("")
        return L

    def _gen_enum_ctors(self, name):
        cname = sanitize(name)
        L = []
        for vname in self.enums[name]["order"]:
            payload = self.enums[name]["variants"][vname]
            params = ", ".join(f"{self.c_type(t)} a{i}" for i, t in enumerate(payload))
            L.append(f"static {cname} {cname}_{vname}({params or 'void'}) {{")
            L.append(f"    {cname} m; m.tag = DevxTag_{cname}_{vname};")
            for i in range(len(payload)):
                L.append(f"    m.u.v_{vname}.a{i} = a{i};")
            L.append("    return m;")
            L.append("}")
        L.append("")
        return L

    def _gen_param_ctors(self, ty):
        L = []
        base = self._param_base(ty)
        ct = self.c_type(ty)
        m = mangle(ty)
        if ty[0] == "option":
            elem_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            if ty[1] != VOID:
                L.append(f"static {ct} {base}_Some({elem_c} v) {{ {ct} o; o.some = true; o.val = v; return o; }}")
            else:
                L.append(f"static {ct} {base}_Some(void) {{ {ct} o; o.some = true; o.val = ({elem_c}){{0}}; return o; }}")
            L.append(f"static {ct} {base}_None(void) {{ {ct} o; o.some = false; o.val = ({elem_c}){{0}}; return o; }}")
        elif ty[0] == "result":
            ok_c = self.c_type(ty[1]) if ty[1] != VOID else "int64_t"
            err_c = self.c_type(ty[2]) if ty[2] != VOID else "int64_t"
            if ty[1] != VOID:
                L.append(f"static {ct} {base}_Ok({ok_c} v) {{ {ct} o; o.ok = true; o.val = v; o.err = ({err_c}){{0}}; return o; }}")
            else:
                L.append(f"static {ct} {base}_Ok(void) {{ {ct} o; o.ok = true; o.val = ({ok_c}){{0}}; o.err = ({err_c}){{0}}; return o; }}")
            if ty[2] != VOID:
                L.append(f"static {ct} {base}_Err({err_c} e) {{ {ct} o; o.ok = false; o.val = ({ok_c}){{0}}; o.err = e; return o; }}")
            else:
                L.append(f"static {ct} {base}_Err(void) {{ {ct} o; o.ok = false; o.val = ({ok_c}){{0}}; o.err = ({err_c}){{0}}; return o; }}")
        L.append("")
        return L

    def _emit_consts(self):
        lines = []
        for name, (ty, value) in sorted(self.info["consts"].items()):
            ct = self.c_type(ty)
            if ty == STR:
                lit = c_str_literal(value)
            elif ty == BOOL:
                lit = "true" if value else "false"
            elif ty == F64:
                lit = repr(float(value))
            else:
                lit = f"{value}LL"
            lines.append(f"static const {ct} devx_const_{sanitize(name)} = {lit};")
        if lines:
            lines.append("")
        return lines

    def _param_decl_c(self, p, ty):
        ct = self.c_type(ty)
        if p["mode"] in ("ref", "mutref"):
            if ty[0] == "list":
                return f"{ct} v_{p['name']}"
            return f"{ct} *v_{p['name']}"
        return f"{ct} v_{p['name']}"

    def _emit_prototypes(self):
        lines = []
        for c_name, decl, param_tys, ret in self._fn_list:
            ret_c = self.c_type(ret)
            params = ", ".join(self._param_decl_c(p, t)
                               for p, t in zip(decl["params"], param_tys)) or "void"
            lines.append(f"static {ret_c} {c_name}({params});")
        for _key, thunk in sorted(self.thunks.items()):
            sig = thunk["sig"]
            lines.append(f"static {self.c_type(sig[2])} {thunk['name']}"
                         f"({self._thunk_params(sig)});")
        for idx, site in enumerate(self.lambda_sites):
            node = site["node"]
            clos_param = {"name": f"__ctx{idx}", "mode": "own"}
            params = ", ".join(
                [self._param_decl_c(clos_param, ("named", f"DevxClos_{idx}"))]
                + [self._param_decl_c(prm, t)
                   for prm, t in zip(node["params"], site["param_tys"])])
            lines.append(f"static {self.c_type(site['ret'])} lambda_{idx}"
                         f"({params});")
        if lines:
            lines.append("")
        return lines

    def _emit_functions(self):
        lines = []
        for c_name, decl, param_tys, ret in self._fn_list:
            gen = _FnGen(self, decl, param_tys, ret)
            lines.extend(gen.generate(c_name))
        for _key, thunk in sorted(self.thunks.items()):
            sig = thunk["sig"]
            decl = self.fns[thunk["devx_name"]]
            decl_tys = [prm["ty"] for prm in decl["params"]]
            args = ", ".join(
                self._cast_str(f"v___a{i}", sig[1][i], decl_tys[i])
                for i in range(len(sig[1])))
            lines.append(f"static {self.c_type(sig[2])} {thunk['name']}"
                         f"({self._thunk_params(sig)}) {{")
            lines.append(f"    return {thunk['target']}({args});")
            lines.append("}")
            lines.append("")
        for idx, site in enumerate(self.lambda_sites):
            node = site["node"]
            pseudo = {
                "name": f"lambda_{idx}",
                "params": ([{"name": f"__ctx{idx}",
                             "ty": ("named", f"DevxClos_{idx}"),
                             "mode": "own", "mutable": False,
                             "default": None}]
                           + list(node["params"])),
                "body": node["body"],
                "body_is_expr": node["body_is_expr"],
            }
            ptys = [("named", f"DevxClos_{idx}")] + list(site["param_tys"])
            gen = _FnGen(self, pseudo, ptys, site["ret"],
                         captures=site["captures"], ctx_name=f"__ctx{idx}")
            lines.extend(gen.generate(f"lambda_{idx}"))
        return lines

    def _emit_main_wrapper(self):
        main_info = None
        for c_name, decl, param_tys, ret in self._fn_list:
            if decl["name"] == self.entry_name:
                main_info = (c_name, ret)
                break
        if main_info is None:
            return "int main(void) { devx_die(\"no `main` function\"); return 1; }\n"
        c_name, ret = main_info
        L = ["int main(int argc, char **argv) {"]
        L.append("    devx_argc = argc; devx_argv = argv;")
        if ret == I64:
            L.append(f"    return (int){c_name}();")
        else:
            L.append(f"    {c_name}();")
            L.append("    return 0;")
        L.append("}")
        return "\n".join(L) + "\n"

    # ------------------------------------------------------------------
    # Used by _FnGen
    # ------------------------------------------------------------------
    def fn_by_name(self, name):
        return self.fns[name]

    def instance_c_name(self, node):
        res = node.get("resolved") or {}
        if "instance" in res:
            _name, type_args = res["instance"]
            base = self._c_fn_name(_name)
            return base + "__" + "_".join(mangle(t) for t in type_args)
        return self._c_fn_name(res.get("name", ""))


UNKNOWN_TY = ("unknown",)


class _Buf:
    def __init__(self, indent):
        self.indent = indent
        self.lines = []


class _FnGen:
    """Per-function C code generation with a buffer stack."""

    def __init__(self, backend, decl, param_tys, ret_ty,
                 captures=None, ctx_name=None):
        self.b = backend
        self.captures = captures or []
        self.ctx_name = ctx_name
        self.decl = decl
        self.param_tys = param_tys
        self.ret_ty = ret_ty
        self.bufs = [_Buf(4)]
        self.scopes = [{}]  # name -> (ty, mode)
        self.temp_n = 0
        self.loop_ctx = []  # {"result_temp": str|None, "result_ty": ty}

    # -- buffer plumbing -------------------------------------------------
    def emit(self, line):
        buf = self.bufs[-1]
        buf.lines.append(" " * buf.indent + line)

    def _capture(self, fn):
        buf = _Buf(self.bufs[-1].indent + 4)
        self.bufs.append(buf)
        try:
            result = fn()
        finally:
            self.bufs.pop()
        return result, buf.lines

    def fresh(self, prefix="__t"):
        self.temp_n += 1
        return f"{prefix}{self.temp_n}"

    def error(self, message, node):
        line = node.get("line") if isinstance(node, dict) else None
        col = node.get("col") if isinstance(node, dict) else None
        fn = node.get("file") if isinstance(node, dict) else None
        return DevxError(f"C backend: {message}", line, col, fn)

    # -- scope plumbing ----------------------------------------------------
    def push_scope(self):
        self.scopes.append({})

    def pop_scope(self):
        self.scopes.pop()

    def declare_var(self, name, ty, mode="own"):
        self.scopes[-1][name] = (ty, mode)

    def lookup_var(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def generate(self, c_name):
        decl = self.decl
        ret_c = self.b.c_type(self.ret_ty)
        params = ", ".join(self.b._param_decl_c(p, t)
                           for p, t in zip(decl["params"], self.param_tys)) or "void"
        lines = [f"static {ret_c} {c_name}({params}) {{"]
        for p, t in zip(decl["params"], self.param_tys):
            mode = "ref" if p["mode"] in ("ref", "mutref") else "own"
            self.declare_var(p["name"], t, mode)
        for cap in self.captures:
            self.declare_var(cap["name"], cap["ty"], "capture")
        if decl["body_is_expr"]:
            self.gen_expr_to(decl["body"], None, self.ret_ty, as_return=True)
        else:
            self.gen_block(decl["body"], target=None, target_ty=self.ret_ty,
                           as_tail_return=True)
            if self.ret_ty == VOID:
                self.emit("return;")
        if self.ret_ty != VOID:
            self.emit('devx_die("reached end of function without return");')
            self.emit(f"return {self._zero_expr(self.ret_ty)};")
        lines.extend(self.bufs[0].lines)
        lines.append("}")
        lines.append("")
        return lines

    def _zero_expr(self, ty):
        if ty == BOOL:
            return "false"
        if ty == STR:
            return '""'
        if ty == F64:
            return "0.0"
        if ty == I64:
            return "0"
        return "(" + self.b.c_type(ty) + "){0}"

    # -- casts ---------------------------------------------------------------
    def cast(self, expr, from_ty, to_ty):
        if to_ty == F64 and from_ty == I64:
            return f"(double)({expr})"
        if to_ty == I64 and from_ty == F64:
            return f"(int64_t)({expr})"
        return expr

    def _materialize(self, expr, ty):
        t = self.fresh("__mat")
        self.emit(f"{self.b.c_type(ty)} {t} = {expr};")
        return t

    def _has_effects(self, node):
        # True if the subtree contains a call/method/assignment, i.e. it may
        # mutate state or perform I/O. (Skips checker `resolved` stamps.)
        if not isinstance(node, dict):
            return False
        if node.get("kind") in ("call", "method", "assign"):
            return True
        for k, v in node.items():
            if k == "resolved":
                continue
            if isinstance(v, dict) and self._has_effects(v):
                return True
            if isinstance(v, list) and any(
                    self._has_effects(e) for e in v if isinstance(e, dict)):
                return True
        return False

    def _seq_expr(self, node):
        # Generate `node`; if it may have side effects, materialize it into
        # a temp statement NOW. C leaves the evaluation order of sibling
        # subexpressions unspecified, but DEVX defines left-to-right order,
        # so effectful operands/arguments must be pinned to temps in order.
        value = self.gen_expr(node)
        ty = node.get("ty")
        if (ty is None or ty == VOID or not self._has_effects(node)
                or ty[0] in ("fn", "builtin", "typename", "enumctor",
                             "range", "unknown")):
            return value
        return self._materialize(value, ty)

    # -- statements ------------------------------------------------------------
    def gen_block(self, node, target=None, target_ty=None, as_tail_return=False):
        self.push_scope()
        body = node["body"]
        for i, stmt in enumerate(body):
            is_tail = i == len(body) - 1 and stmt["kind"] == "exprstmt"
            if is_tail and as_tail_return and self.ret_ty != VOID:
                self.gen_expr_to(stmt["value"], "return", self.ret_ty,
                                 as_return=True)
            elif is_tail and target is not None:
                self.gen_expr_to(stmt["value"], target, target_ty)
            else:
                self.gen_stmt(stmt)
        self.pop_scope()

    def gen_stmt(self, node):
        kind = node["kind"]
        if kind == "let":
            ty = node.get("declared_ty") or (node["init"].get("ty") or I64)
            names = node.get("names")
            if names:
                value_expr = self.gen_expr(node["init"])
                value_expr = self.cast(value_expr, node["init"].get("ty"), ty)
                tmp = self.fresh("__tup")
                self.emit(f"{self.b.c_type(ty)} {tmp} = {value_expr};")
                elem_tys = ty[1] if ty and ty[0] == "tuple" \
                    else (I64,) * len(names)
                for i, nm in enumerate(names):
                    et = elem_tys[i]
                    self.emit(f"{self.b.c_type(et)} v_{nm} = {tmp}.a{i};")
                    self.declare_var(nm, et, "own")
                return
            value_expr = self.gen_expr(node["init"])
            value_expr = self.cast(value_expr, node["init"].get("ty"), ty)
            ct = self.b.c_type(ty)
            self.emit(f"{ct} v_{node['name']} = {value_expr};")
            self.declare_var(node["name"], ty, "own")
            return
        if kind == "arena":
            mark = self.fresh("__arena_mark")
            self.emit(f"DevxArenaMark {mark} = devx_arena_mark();")
            self.gen_block(node["body"])
            self.emit(f"devx_arena_rewind({mark});")
            return
        if kind == "exprstmt":
            self.gen_value_stmt(node["value"])
            return
        if kind == "return":
            if self.ret_ty == VOID or node["value"] is None:
                self.emit("return;")
            else:
                expr = self.gen_expr(node["value"])
                expr = self.cast(expr, node["value"].get("ty"), self.ret_ty)
                self.emit(f"return {expr};")
            return
        if kind == "break":
            ctx = self.loop_ctx[-1] if self.loop_ctx else None
            if ctx and ctx.get("result_temp") and node["value"] is not None:
                expr = self.gen_expr(node["value"])
                expr = self.cast(expr, node["value"].get("ty"), ctx["result_ty"])
                self.emit(f"{ctx['result_temp']} = {expr};")
            self.emit("break;")
            return
        if kind == "continue":
            self.emit("continue;")
            return
        if kind == "while":
            self.emit("while (1) {")
            def body_gen():
                cond = self.gen_expr(node["cond"])
                self.emit(f"if (!({cond})) break;")
                self.loop_ctx.append({"result_temp": None, "result_ty": VOID})
                self.gen_block(node["body"])
                self.loop_ctx.pop()
            _, lines = self._capture(body_gen)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return
        if kind == "for":
            self.gen_for(node, None, None)
            return
        # Expression as statement.
        self.gen_value_stmt(node)

    def gen_value_stmt(self, node):
        kind = node["kind"]
        if kind == "if":
            self.gen_if(node, None, None)
        elif kind == "match":
            self.gen_match(node, None, None)
        elif kind == "block":
            self.gen_block(node)
        elif kind == "loop":
            self.gen_loop(node, None, None)
        else:
            expr = self.gen_expr(node)
            if kind in ("call", "method") and expr != "0":
                self.emit(f"{expr};")

    def gen_for(self, node, target, target_ty):
        iterable = node["iterable"]
        elem_ty = node.get("elem_ty") or I64
        var_c = f"v_{node['var']}"
        if iterable["kind"] == "range":
            start = self.gen_expr(iterable["start"])
            stop = self.gen_expr(iterable["end"])
            t_start = self.fresh("__start")
            t_stop = self.fresh("__stop")
            t_asc = self.fresh("__asc")
            self.emit(f"int64_t {t_start} = {start};")
            self.emit(f"int64_t {t_stop} = {stop};")
            self.emit(f"bool {t_asc} = {t_start} <= {t_stop};")
            if iterable["inclusive"]:
                self.emit(f"if ({t_asc}) {t_stop} = {t_stop} + 1; "
                          f"else {t_stop} = {t_stop} - 1;")
            self.emit(f"for (int64_t {var_c} = {t_start}; "
                      f"{t_asc} ? ({var_c} < {t_stop}) : ({var_c} > {t_stop}); "
                      f"{var_c} += {t_asc} ? 1 : -1) {{")
            def body_gen():
                self.push_scope()
                self.declare_var(node["var"], I64, "own")
                self.loop_ctx.append({"result_temp": None, "result_ty": VOID})
                self.gen_block_contents(node["body"])
                self.loop_ctx.pop()
                self.pop_scope()
            _, lines = self._capture(body_gen)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return
        cont_expr = self.gen_expr(iterable)
        cont_ty = iterable.get("ty")
        t_cont = self.fresh("__cont")
        ct = self.b.c_type(cont_ty)
        self.emit(f"{ct} {t_cont} = {cont_expr};")
        if cont_ty and cont_ty[0] == "list":
            self.emit(f"for (int64_t __idx = 0; __idx < {t_cont}->len; __idx++) {{")
            def body_gen():
                self.push_scope()
                elem_c = self.b.c_type(elem_ty)
                self.emit(f"{elem_c} {var_c} = {t_cont}->data[__idx];")
                self.declare_var(node["var"], elem_ty, "own")
                self.loop_ctx.append({"result_temp": None, "result_ty": VOID})
                self.gen_block_contents(node["body"])
                self.loop_ctx.pop()
                self.pop_scope()
            _, lines = self._capture(body_gen)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return
        if cont_ty == STR:
            t_b = self.fresh("__b")
            self.emit(f"int64_t {t_b} = 0;")
            self.emit(f"while ({t_b} >= 0 && {t_b} < (int64_t)strlen({t_cont})) {{")
            def body_gen():
                self.push_scope()
                self.emit(f"const char *{var_c} = devx_str_at_byte({t_cont}, {t_b});")
                self.declare_var(node["var"], STR, "own")
                self.loop_ctx.append({"result_temp": None, "result_ty": VOID})
                self.gen_block_contents(node["body"])
                self.loop_ctx.pop()
                self.pop_scope()
                self.emit(f"{t_b} = devx_str_next_idx({t_cont}, {t_b});")
            _, lines = self._capture(body_gen)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return
        raise self.error(f"for over {type_str(cont_ty)} is not supported", node)

    def gen_block_contents(self, block_node):
        body = block_node["body"]
        for stmt in body:
            self.gen_stmt(stmt)

    # -- expression-to-target ---------------------------------------------------
    def gen_expr_to(self, node, target, target_ty, as_return=False):
        kind = node["kind"]
        if as_return and target is None:
            target = "return"
            as_return = True
        if kind == "if":
            self.gen_if(node, target, target_ty, as_return)
            return
        if kind == "match":
            self.gen_match(node, target, target_ty, as_return)
            return
        if kind == "block":
            self.gen_block(node, target=target if not as_return else None,
                           target_ty=target_ty, as_tail_return=as_return)
            return
        if kind == "loop":
            self.gen_loop(node, None if as_return else target, target_ty, as_return)
            return
        expr = self.gen_expr(node)
        expr = self.cast(expr, node.get("ty"), target_ty)
        if as_return or target == "return":
            self.emit(f"return {expr};")
        elif target is not None:
            self.emit(f"{target} = {expr};")
        else:
            self.emit(f"{expr};")

    def gen_if(self, node, target, target_ty, as_return=False):
        cond = self.gen_expr(node["cond"])
        self.emit(f"if ({cond}) {{")
        def then_gen():
            self.gen_block(node["then"], target=target, target_ty=target_ty,
                           as_tail_return=as_return)
        _, lines = self._capture(then_gen)
        self.bufs[-1].lines.extend(lines)
        if node["otherwise"] is not None:
            self.emit("} else {")
            def else_gen():
                oth = node["otherwise"]
                if oth["kind"] == "if":
                    self.gen_if(oth, target, target_ty, as_return)
                else:
                    self.gen_block(oth, target=target, target_ty=target_ty,
                                   as_tail_return=as_return)
            _, lines = self._capture(else_gen)
            self.bufs[-1].lines.extend(lines)
        self.emit("}")

    def gen_loop(self, node, target, target_ty, as_return=False):
        break_ty = node.get("break_ty", VOID)
        result_temp = None
        if break_ty != VOID:
            result_temp = self.fresh("__res")
            ct = self.b.c_type(break_ty)
            self.emit(f"{ct} {result_temp} = ({ct})0;")
        self.emit("while (1) {")
        def body_gen():
            self.loop_ctx.append({"result_temp": result_temp, "result_ty": break_ty})
            self.gen_block_contents(node["body"])
            self.loop_ctx.pop()
            if result_temp is None:
                self.emit("break;")
        _, lines = self._capture(body_gen)
        self.bufs[-1].lines.extend(lines)
        self.emit("}")
        if result_temp is not None:
            if as_return:
                self.emit(f"return {result_temp};")
            elif target is not None:
                self.emit(f"{target} = {result_temp};")

    # -- match --------------------------------------------------------------------
    def gen_match(self, node, target, target_ty, as_return=False):
        scrut = self.gen_expr(node["scrutinee"])
        scrut_ty = node["scrutinee"].get("ty")
        t_scrut = self.fresh("__scrut")
        ct = self.b.c_type(scrut_ty)
        if scrut_ty == STR:
            self.emit(f"{ct} {t_scrut} = {scrut};")
        else:
            self.emit(f"{ct} {t_scrut} = {scrut};")
        self._gen_match_arms(node, 0, t_scrut, scrut_ty, target, target_ty, as_return)

    def _gen_match_arms(self, node, idx, t_scrut, scrut_ty, target, target_ty,
                        as_return):
        arms = node["arms"]
        if idx >= len(arms):
            self.emit("devx_no_match();")
            return
        arm = arms[idx]
        cond, bindings = self._pattern_code(arm["pattern"], t_scrut, scrut_ty)
        has_guard = arm.get("guard") is not None
        next_is_last = idx == len(arms) - 1
        if has_guard:
            self.emit(f"if ({cond}) {{")
            def guarded():
                self.push_scope()
                for bname, bty, bexpr in bindings:
                    bct = self.b.c_type(bty)
                    self.emit(f"{bct} v_{bname} = {bexpr};")
                    self.declare_var(bname, bty, "own")
                gexpr = self.gen_expr(arm["guard"])
                self.emit(f"if ({gexpr}) {{")
                def val_gen():
                    self.gen_expr_to(arm["value"], target, target_ty, as_return)
                _, vlines = self._capture(val_gen)
                self.bufs[-1].lines.extend(vlines)
                self.emit("} else {")
                self._gen_match_arms(node, idx + 1, t_scrut, scrut_ty, target,
                                     target_ty, as_return)
                self.emit("}")
                self.pop_scope()
            _, lines = self._capture(guarded)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return
        if next_is_last and cond == "true":
            self.push_scope()
            for bname, bty, bexpr in bindings:
                bct = self.b.c_type(bty)
                self.emit(f"{bct} v_{bname} = {bexpr};")
                self.declare_var(bname, bty, "own")
            self.gen_expr_to(arm["value"], target, target_ty, as_return)
            self.pop_scope()
            return
        self.emit(f"if ({cond}) {{")
        def branch():
            self.push_scope()
            for bname, bty, bexpr in bindings:
                bct = self.b.c_type(bty)
                self.emit(f"{bct} v_{bname} = {bexpr};")
                self.declare_var(bname, bty, "own")
            self.gen_expr_to(arm["value"], target, target_ty, as_return)
            self.pop_scope()
        _, lines = self._capture(branch)
        self.bufs[-1].lines.extend(lines)
        self.emit("} else {")
        self._gen_match_arms(node, idx + 1, t_scrut, scrut_ty, target, target_ty,
                             as_return)
        self.emit("}")

    def _pattern_code(self, pat, access, scrut_ty):
        """Return (condition_c_expr, [(name, ty, access_expr), ...])."""
        kind = pat["kind"]
        if kind == "wildcard":
            return "true", []
        if kind == "binding":
            return "true", [(pat["name"], scrut_ty, access)]
        if kind == "literal":
            val = pat["value"]
            if isinstance(val, bool):
                return f"({access} == {'true' if val else 'false'})", []
            if isinstance(val, int):
                return f"({access} == {val}LL)", []
            if isinstance(val, float):
                return f"({access} == {repr(val)})", []
            if isinstance(val, str):
                return f"(strcmp({access}, {c_str_literal(val)}) == 0)", []
            return "false", []
        if kind in ("enum", "ctor"):
            variant = pat["variant"]
            subs = pat.get("patterns") or []
            conds = []
            bindings = []
            if scrut_ty[0] == "option":
                if variant == "Some":
                    conds.append(f"{access}.some")
                    payload_tys = [scrut_ty[1]]
                    accesses = [f"{access}.val"]
                else:
                    conds.append(f"!{access}.some")
                    payload_tys = []
                    accesses = []
            elif scrut_ty[0] == "result":
                if variant == "Ok":
                    conds.append(f"{access}.ok")
                    payload_tys = [scrut_ty[1]]
                    accesses = [f"{access}.val"]
                else:
                    conds.append(f"!{access}.ok")
                    payload_tys = [scrut_ty[2]]
                    accesses = [f"{access}.err"]
            elif scrut_ty[0] == "named":
                conds.append(f"({access}.tag == DevxTag_{sanitize(scrut_ty[1])}_{variant})")
                payload_tys = self.b.enums[scrut_ty[1]]["variants"][variant]
                accesses = [f"{access}.u.v_{variant}.a{i}"
                            for i in range(len(payload_tys))]
            else:
                return "false", []
            for sub, sub_acc, sub_ty in zip(subs, accesses, payload_tys):
                sub_cond, sub_bindings = self._pattern_code(sub, sub_acc, sub_ty)
                if sub_cond != "true":
                    conds.append(sub_cond)
                bindings.extend(sub_bindings)
            return " && ".join(conds) if conds else "true", bindings
        if kind == "tuple":
            subs = pat.get("patterns") or []
            if not (isinstance(scrut_ty, tuple) and len(scrut_ty) > 1
                    and scrut_ty[0] == "tuple"
                    and len(subs) == len(scrut_ty[1])):
                return "false", []
            conds = []
            bindings = []
            for i, (sub, sub_ty) in enumerate(zip(subs, scrut_ty[1])):
                sub_cond, sub_bindings = self._pattern_code(
                    sub, f"{access}.a{i}", sub_ty)
                if sub_cond != "true":
                    conds.append(sub_cond)
                bindings.extend(sub_bindings)
            return (" && ".join(conds) if conds else "true"), bindings
        if kind == "list":
            subs = pat.get("patterns") or []
            rest = pat.get("rest")
            if not (isinstance(scrut_ty, tuple) and scrut_ty[0] == "list"):
                return "false", []
            self.b._ensure_type(scrut_ty)
            m = mangle(scrut_ty)
            n = len(subs)
            if rest is None:
                conds = [f"(({access})->len == {n})"]
            else:
                conds = [f"(({access})->len >= {n})"]
            bindings = []
            for i, sub in enumerate(subs):
                sub_cond, sub_bindings = self._pattern_code(
                    sub, f"(({access})->data[{i}])", scrut_ty[1])
                if sub_cond != "true":
                    conds.append(sub_cond)
                bindings.extend(sub_bindings)
            if rest is not None and rest.get("kind") == "binding":
                slice_expr = (f"devx_{m}_slice({access}, {n}, "
                              f"({access})->len, false)")
                bindings.append((rest["name"], scrut_ty, slice_expr))
            return " && ".join(conds), bindings
        return "false", []

    # -- expressions ---------------------------------------------------------------
    def gen_expr(self, node):
        kind = node["kind"]
        if kind in ("if", "match", "block", "loop"):
            ty = node.get("ty") or VOID
            t = self.fresh("__val")
            ct = self.b.c_type(ty) if ty != VOID else "int64_t"
            self.emit(f"{ct} {t} = ({ct})0;")
            self.gen_expr_to(node, t, ty)
            return t
        handler = getattr(self, f"gen_{kind}", None)
        if handler is None:
            raise self.error(f"unsupported expression {kind!r} in C backend", node)
        return handler(node)

    def gen_int(self, node):
        return f"{node['value']}LL"

    def gen_float(self, node):
        return repr(float(node["value"]))

    def gen_bool(self, node):
        return "true" if node["value"] else "false"

    def gen_unit(self, node):
        return "0"

    def gen_string(self, node):
        parts = node["parts"]
        if not parts:
            return '""'
        if len(parts) == 1 and parts[0]["kind"] == "lit":
            return c_str_literal(parts[0]["text"])
        exprs = []
        for part in parts:
            if part["kind"] == "lit":
                exprs.append(c_str_literal(part["text"]))
            else:
                inner = part["node"]
                value = self._seq_expr(inner)
                exprs.append(self.b._fmt_expr(value, inner.get("ty")))
        result = exprs[0]
        for e in exprs[1:]:
            result = f"devx_str_cat({result}, {e})"
        return result

    def gen_name(self, node):
        name = node["name"]
        found = self.lookup_var(name)
        if found is not None:
            ty, mode = found
            if mode == "capture":
                return f"v_{self.ctx_name}->{name}"
            if mode == "ref" and ty[0] != "list":
                return f"(*v_{name})"
            return f"v_{name}"
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "const":
            return f"devx_const_{sanitize(resolved['name'])}"
        if resolved.get("kind") == "fn":
            full = resolved["name"]
            decl = self.b.fns.get(full)
            if decl is not None:
                if decl["type_params"]:
                    raise self.error(f"generic function {full!r} used as a value", node)
                ty = node.get("ty")
                if ty is not None and ty[0] == "fn":
                    thunk = self.b._thunk_for(self.b._c_fn_name(full), ty)
                    return f"({self.b.c_type(ty)}){{NULL, {thunk}}}"
                return self.b._c_fn_name(full)
        if name in self.b.info["consts"]:
            return f"devx_const_{sanitize(name)}"
        if name in self.b.fns:
            decl = self.b.fns[name]
            if decl["type_params"]:
                raise self.error(f"generic function {name!r} used as a value", node)
            ty = node.get("ty")
            if ty is not None and ty[0] == "fn":
                thunk = self.b._thunk_for(self.b._c_fn_name(name), ty)
                return f"({self.b.c_type(ty)}){{NULL, {thunk}}}"
            return self.b._c_fn_name(name)
        if name == "None":
            ty = node.get("ty")
            if ty and ty[0] == "option":
                self.b._ensure_type(ty)
                return f"DevxOption_{mangle(ty)}_None()"
            return "0"
        raise self.error(f"unknown name {name!r} in C backend", node)

    def gen_lambda(self, node):
        site_id = node.get("_site")
        if site_id is None:
            raise self.error("lambda was not pre-registered in C backend "
                             "(internal error)", node)
        site = self.b.lambda_sites[site_id]
        clos_ty = f"DevxClos_{site_id}"
        if site["captures"]:
            ptr = self.fresh("__clos")
            self.emit(f"{clos_ty} {ptr} = ({clos_ty})devx_arena_alloc("
                      f"sizeof(struct DevxClos_{site_id}_s));")
            for cap in site["captures"]:
                fake = {"kind": "name", "name": cap["name"],
                        "ty": cap["ty"], "line": node.get("line"),
                        "col": node.get("col"), "file": node.get("file")}
                value = self.gen_expr(fake)
                value = self.cast(value, cap["ty"], cap["ty"])
                self.emit(f"{ptr}->{cap['name']} = {value};")
            ctx_expr = ptr
        else:
            ctx_expr = "NULL"
        fn_ty = node["ty"]
        ret = self.b.c_type(fn_ty[2])
        sig_params = ", ".join(["void *"] + [self.b.c_type(pt)
                                             for pt in fn_ty[1]])
        fn_ptr = f"({ret} (*)({sig_params}))lambda_{site_id}"
        return (f"({self.b.c_type(fn_ty)})"
                f"{{{ctx_expr}, {fn_ptr}}}")

    def gen_tuple(self, node):
        ty = node["ty"]
        elem_tys = ty[1]
        parts = []
        for i, el in enumerate(node["elements"]):
            value = self._seq_expr(el)
            parts.append(self.cast(value, el.get("ty"), elem_tys[i]))
        self.b._ensure_type(ty)
        return f"({self.b.c_type(ty)}){{{', '.join(parts)}}}"

    def gen_list(self, node):
        elem_ty = node.get("elem_ty")
        if elem_ty is None and node.get("ty") and node["ty"][0] == "list":
            elem_ty = node["ty"][1]
        elem_ty = elem_ty or I64
        list_ty = ("list", elem_ty)
        self.b._ensure_type(list_ty)
        m = mangle(list_ty)
        t = self.fresh("__list")
        self.emit(f"DevxList_{m} *{t} = devx_{m}_new();")
        for el in node["elements"]:
            value = self.gen_expr(el)
            value = self.cast(value, el.get("ty"), elem_ty)
            self.emit(f"devx_{m}_push({t}, {value});")
        return t

    def gen_unary(self, node):
        value = self.gen_expr(node["operand"])
        if node["op"] == "!":
            return f"(!({value}))"
        return f"(-({value}))"

    def gen_range(self, node):
        raise self.error("range used as a value (only valid in for/slice)", node)

    def gen_binop(self, node):
        op = node["op"]
        if op in ("and", "&&"):
            left = self._seq_expr(node["left"])
            t = self.fresh("__and")
            self.emit(f"bool {t} = ({left});")
            self.emit(f"if ({t}) {{")
            def rhs():
                right = self.gen_expr(node["right"])
                self.emit(f"{t} = ({right});")
            _, lines = self._capture(rhs)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return t
        if op in ("or", "||"):
            left = self._seq_expr(node["left"])
            t = self.fresh("__or")
            self.emit(f"bool {t} = ({left});")
            self.emit(f"if (!{t}) {{")
            def rhs():
                right = self.gen_expr(node["right"])
                self.emit(f"{t} = ({right});")
            _, lines = self._capture(rhs)
            self.bufs[-1].lines.extend(lines)
            self.emit("}")
            return t
        left = self._seq_expr(node["left"])
        right = self._seq_expr(node["right"])
        lt = node["left"].get("ty")
        rt = node["right"].get("ty")
        return self._binop_values(op, left, right, lt, rt, node)

    def _binop_values(self, op, left, right, lt, rt, node):
        if op in ("==", "!="):
            eq = self._eq_values(left, right, lt, rt, node)
            return eq if op == "==" else f"(!{eq})"
        if op in ("<", "<=", ">", ">="):
            if lt == STR:
                cmpv = f"strcmp({left}, {right})"
                return f"({cmpv} {op} 0)"
            l = self.cast(left, lt, F64 if F64 in (lt, rt) else lt)
            r = self.cast(right, rt, F64 if F64 in (lt, rt) else rt)
            return f"({l} {op} {r})"
        if op == "+" and lt == STR:
            return f"devx_str_cat({left}, {right})"
        if op == "+" and lt and lt[0] == "list":
            self.b._ensure_type(lt)
            return f"devx_{mangle(lt)}_concat({left}, {right})"
        if op == "*" and lt == STR and rt == I64:
            return f"devx_str_repeat({left}, {right})"
        if op == "*" and rt == STR and lt == I64:
            return f"devx_str_repeat({right}, {left})"
        if op == "*" and lt and lt[0] == "list" and rt == I64:
            self.b._ensure_type(lt)
            return f"devx_{mangle(lt)}_repeat({left}, {right})"
        if op == "*" and rt and rt[0] == "list" and lt == I64:
            self.b._ensure_type(rt)
            return f"devx_{mangle(rt)}_repeat({right}, {left})"
        both_float = F64 in (lt, rt)
        if op == "/":
            if both_float:
                l = self.cast(left, lt, F64)
                r = self.cast(right, rt, F64)
                return f"devx_div_f64({l}, {r})"
            return f"devx_div_i64({left}, {right})"
        if op == "%":
            if both_float:
                l = self.cast(left, lt, F64)
                r = self.cast(right, rt, F64)
                return f"devx_mod_f64({l}, {r})"
            return f"devx_mod_i64({left}, {right})"
        if op == "**":
            if both_float:
                l = self.cast(left, lt, F64)
                r = self.cast(right, rt, F64)
                return f"pow({l}, {r})"
            return f"devx_pow_i64({left}, {right})"
        # + - *
        l = self.cast(left, lt, F64 if both_float else lt)
        r = self.cast(right, rt, F64 if both_float else rt)
        return f"({l} {op} {r})"

    def _eq_values(self, left, right, lt, rt, node):
        if lt in (I64, F64) and rt in (I64, F64):
            if F64 in (lt, rt):
                return f"(({self.cast(left, lt, F64)}) == ({self.cast(right, rt, F64)}))"
            return f"({left} == {right})"
        if lt == BOOL and rt == BOOL:
            return f"({left} == {right})"
        if lt == STR and rt == STR:
            return f"(strcmp({left}, {right}) == 0)"
        ty = lt if lt is not None else rt
        self.b._ensure_type(ty)
        return f"devx_eq_{mangle(ty)}({left}, {right})"

    def gen_struct_lit(self, node):
        tname = node["type_name"]
        spec = self.b.structs[tname]
        t = self.fresh("__st")
        self.emit(f"{sanitize(tname)} {t};")
        provided = dict(node["fields"])
        for fname, fnode in node["fields"]:
            value = self.gen_expr(fnode)
            fty = next(f["ty"] for f in spec["fields"] if f["name"] == fname)
            value = self.cast(value, fnode.get("ty"), fty)
            self.emit(f"{t}.{fname} = {value};")
        for f in spec["fields"]:
            if f["name"] not in provided:
                self.push_scope()
                value = self.gen_expr(f["default"]) if f["default"] is not None else "0"
                value = self.cast(value, (f["default"].get("ty") if f["default"] else None),
                                  f["ty"])
                self.pop_scope()
                self.emit(f"{t}.{f['name']} = {value};")
        return t

    def gen_ctor_shorthand(self, node):
        # The checker stamps resolved={"kind": "ctor", ...} and the node
        # carries args/ty, so gen_call's ctor branch handles it directly.
        resolved = node.get("resolved") or {}
        if resolved.get("kind") != "ctor":
            raise self.error("unresolved constructor shorthand in C backend", node)
        return self.gen_call(node)

    def _ctor_call(self, enum_name, variant, arg_exprs, node):
        args = ", ".join(arg_exprs)
        if enum_name == "Option":
            return f"DevxOption_{mangle(self._expected_option_elem(node))}_Some({args})" \
                if variant == "Some" else \
                f"DevxOption_{mangle(self._expected_option_elem(node))}_None()"
        if enum_name == "Result":
            ty = node.get("ty")
            base = f"DevxResult_{mangle(ty)}"
            self.b._ensure_type(ty)
            return f"{base}_{variant}({args})"
        return f"{sanitize(enum_name)}_{variant}({args})"

    def _expected_option_elem(self, node):
        ty = node.get("ty")
        if ty and ty[0] == "option":
            self.b._ensure_type(ty)
            return ty[1]
        raise self.error("cannot determine Option element type in C backend", node)

    def gen_call(self, node):
        resolved = node.get("resolved") or {}
        args = node["args"]
        if resolved.get("kind") == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            arg_exprs = [self._seq_expr(a) for a in args]
            # casts for option/result payloads
            ty = node.get("ty")
            if enum_name == "Option" and ty and ty[0] == "option":
                self.b._ensure_type(ty)
                if variant == "Some" and arg_exprs:
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[1])
                base = f"DevxOption_{mangle(ty)}"
                if variant == "Some":
                    return f"{base}_Some({arg_exprs[0]})"
                return f"{base}_None()"
            if enum_name == "Result" and ty and ty[0] == "result":
                self.b._ensure_type(ty)
                if variant == "Ok" and arg_exprs:
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[1])
                if variant == "Err" and arg_exprs:
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[2])
                base = f"DevxResult_{mangle(ty)}"
                return f"{base}_{variant}({', '.join(arg_exprs)})"
            return f"{sanitize(enum_name)}_{variant}({', '.join(arg_exprs)})"
        if resolved.get("kind") == "builtin":
            return self._gen_builtin(node, resolved["name"], args)
        if resolved.get("kind") == "fn":
            c_name = self.b.instance_c_name(node)
            return self._gen_fn_call(node, c_name, args, node.get("param_tys"))
        # fn-typed value call: fat closure struct {ctx, fn}
        func_ty = node["func"].get("ty")
        if func_ty is None or func_ty[0] != "fn":
            raise self.error("cannot call a non-function value in C backend",
                             node)
        func_expr = self._seq_expr(node["func"])
        t_fn = self.fresh("__fnv")
        self.emit(f"{self.b.c_type(func_ty)} {t_fn} = {func_expr};")
        arg_exprs = []
        for i, a in enumerate(args):
            value = self._seq_expr(a)
            pty = func_ty[1][i] if i < len(func_ty[1]) else a.get("ty")
            arg_exprs.append(self.cast(value, a.get("ty"), pty))
        call_args = ", ".join([f"{t_fn}.ctx"] + arg_exprs)
        return f"{t_fn}.fn({call_args})"

    def _gen_fn_call(self, node, c_name, args, param_tys, receiver_expr=None,
                     receiver_param_ty=None):
        decl_name = c_name
        # Look the declaration up first: ref/mutref parameters must be
        # passed by address (regression: plain-fn ref args were passed
        # by value where the callee expects a pointer -> segfault).
        decl = None
        for nm, d, _pt, _rt in self.b._fn_list:
            if nm == c_name:
                decl = d
                break
        arg_exprs = []
        start = 0
        if receiver_expr is not None:
            arg_exprs.append(receiver_expr)
            start = 1
        for i, a in enumerate(args):
            idx = start + i
            pmode = None
            if decl is not None and idx < len(decl["params"]):
                pmode = decl["params"][idx].get("mode")
            if pmode in ("ref", "mutref"):
                arg_exprs.append(self._gen_address(a))
                continue
            value = self._seq_expr(a)
            pty = None
            if param_tys:
                if idx < len(param_tys):
                    pty = param_tys[idx]
            value = self.cast(value, a.get("ty"), pty)
            arg_exprs.append(value)
        # defaults
        if decl is not None:
            provided = len(args) + (1 if receiver_expr is not None else 0)
            for i in range(provided, len(decl["params"])):
                p = decl["params"][i]
                if p["default"] is not None:
                    self.push_scope()
                    value = self._seq_expr(p["default"])
                    value = self.cast(value, p["default"].get("ty"),
                                      param_tys[i] if param_tys else p["ty"])
                    self.pop_scope()
                    arg_exprs.append(value)
        return f"{c_name}({', '.join(arg_exprs)})"

    def _gen_builtin(self, node, name, args):
        if name == "assert":
            cond = self.gen_expr(args[0])
            loc = f"{node.get('file')}:{node.get('line')}"
            if len(args) == 2:
                msg = self.gen_expr(args[1])
                self.emit(f"if (!({cond})) devx_die(devx_str_cat("
                          f"{c_str_literal('assertion failed: ')}, {msg}));")
            else:
                self.emit(f"if (!({cond})) devx_die("
                          f"{c_str_literal('assertion failed at ' + loc)});")
            return "0"
        if name in ("assert_eq", "assert_ne"):
            a_node, b_node = args
            va = self.gen_expr(a_node)
            vb = self.gen_expr(b_node)
            at, bt = a_node.get("ty"), b_node.get("ty")
            common = promote(at, bt) or at
            ta = self._materialize(self.cast(va, at, common), common)
            tb = self._materialize(self.cast(vb, bt, common), common)
            eq = self._eq_values(ta, tb, common, common, node)
            loc = f"{node.get('file')}:{node.get('line')}"
            op_txt = "!=" if name == "assert_eq" else "=="
            fail_cond = f"!({eq})" if name == "assert_eq" else f"({eq})"
            self.emit(f"if ({fail_cond}) {{")
            fmt_text = (f"devxc runtime error: assertion failed: %s {op_txt} %s at %s\n")
            self.emit(
                f"    fprintf(stderr, {c_str_literal(fmt_text)}, "
                f"{self.b._fmt_expr(ta, common)}, "
                f"{self.b._fmt_expr(tb, common)}, "
                f"{c_str_literal(loc)});")
            self.emit("    exit(1);")
            self.emit("}")
            return "0"
        if name == "print":
            for i, a in enumerate(args):
                value = self.gen_expr(a)
                fmt = self.b._fmt_expr(value, a.get("ty"))
                if i:
                    self.emit('putchar(\' \');')
                self.emit(f'fputs({fmt}, stdout);')
            self.emit("putchar('\\n');")
            return "0"
        if name == "len":
            a = args[0]
            value = self.gen_expr(a)
            if a.get("ty") == STR:
                return f"devx_str_len({value})"
            return f"(({value})->len)"
        if name == "str_join":
            value = self.gen_expr(args[0])
            return f"devx_str_join({value})"
        if name == "str":
            a = args[0]
            value = self.gen_expr(a)
            return self.b._fmt_expr(value, a.get("ty"))
        if name in ("int", "float"):
            a = args[0]
            value = self.gen_expr(a)
            aty = a.get("ty")
            if name == "int":
                if aty == STR:
                    return f"devx_parse_i64({value})"
                if aty == F64:
                    return f"(int64_t)({value})"
                return value
            if aty == STR:
                return f"devx_parse_f64({value})"
            return f"(double)({value})"
        if name == "abs":
            a = args[0]
            value = self.gen_expr(a)
            if a.get("ty") == F64:
                return f"fabs({value})"
            return f"llabs({value})"
        if name in ("min", "max"):
            is_min = name == "min"
            op = "<" if is_min else ">"
            if len(args) == 1:
                a = args[0]
                if a.get("ty") and a["ty"][0] == "list":
                    cont = self.gen_expr(a)
                    t_cont = self.fresh("__cont")
                    t_res = self.fresh("__res")
                    elem_ty = a["ty"][1]
                    self.emit(f"{self.b.c_type(a['ty'])} {t_cont} = {cont};")
                    self.emit(f"if ({t_cont}->len == 0) devx_die(\"{name}() of an empty collection\");")
                    self.emit(f"{self.b.c_type(elem_ty)} {t_res} = {t_cont}->data[0];")
                    self.emit(f"for (int64_t __i = 1; __i < {t_cont}->len; __i++) "
                              f"if ({t_cont}->data[__i] {op} {t_res}) {t_res} = {t_cont}->data[__i];")
                    return t_res
                return self.gen_expr(a)
            result = None
            for a in args:
                value = self._seq_expr(a)
                if result is None:
                    result = value
                else:
                    t = self.fresh("__mm")
                    self.emit(f"typeof({result}) {t} = ({result} {op} {value}) ? {result} : {value};")
                    result = t
            return result
        if name == "pow":
            a, b = args
            va = self._seq_expr(a)
            vb = self._seq_expr(b)
            if F64 in (a.get("ty"), b.get("ty")):
                return f"pow({self.cast(va, a.get('ty'), F64)}, {self.cast(vb, b.get('ty'), F64)})"
            return f"devx_pow_i64({va}, {vb})"
        if name in ("sqrt", "exp", "log", "sin", "cos", "tan"):
            value = self.gen_expr(args[0])
            fn = {"sqrt": "sqrt", "exp": "exp", "log": "log",
                  "sin": "sin", "cos": "cos", "tan": "tan"}[name]
            return f"{fn}({self.cast(value, args[0].get('ty'), F64)})"
        if name in ("floor", "ceil", "round"):
            value = self.gen_expr(args[0])
            return f"{name}({self.cast(value, args[0].get('ty'), F64)})"
        if name == "input":
            prompt = "NULL"
            if args:
                prompt = self.gen_expr(args[0])
            return f"devx_read_line({prompt})"
        if name == "exit":
            code = self.gen_expr(args[0]) if args else "0"
            self.emit(f"exit((int)({code}));")
            return "0"
        if name == "args":
            list_ty = ("list", STR)
            self.b._ensure_type(list_ty)
            t = self.fresh("__args")
            self.emit(f"DevxList_{mangle(list_ty)} *{t} = devx_{mangle(list_ty)}_new();")
            self.emit("for (int __i = 1; __i < devx_argc; __i++) "
                      f"devx_{mangle(list_ty)}_push({t}, devx_argv[__i]);")
            return t
        if name == "env":
            nm = self.gen_expr(args[0])
            if len(args) == 2:
                dflt = self.gen_expr(args[1])
                return f"devx_env({nm}, {dflt}, true)"
            return f"devx_env({nm}, NULL, false)"
        if name == "cwd":
            return "({ char *__b = (char *)devx_arena_alloc(4096); if (!getcwd(__b, 4096)) devx_die(\"getcwd failed\"); __b; })"
        if name == "read_text":
            p = self.gen_expr(args[0])
            return f"devx_read_file_all({p})"
        if name == "write_text":
            p = self.gen_expr(args[0])
            tx = self.gen_expr(args[1])
            self.emit(f"devx_write_file_all({p}, {tx});")
            return "0"
        if name == "exists":
            p = self.gen_expr(args[0])
            return f"(access({p}, F_OK) == 0)"
        if name in ("read_lines", "list_dir"):
            p = self.gen_expr(args[0])
            list_ty = ("list", STR)
            self.b._ensure_type(list_ty)
            helper = "devx_read_file_all" if name == "read_lines" else None
            t = self.fresh("__vec")
            t_list = self.fresh("__list")
            m = mangle(list_ty)
            if name == "read_lines":
                self.emit(f"DevxStrVec {t} = devx_split_lines(devx_read_file_all({p}));")
            else:
                self.emit(f"DevxStrVec {t} = devx_list_dir({p});")
            self.emit(f"DevxList_{m} *{t_list} = devx_{m}_new();")
            self.emit(f"for (int64_t __i = 0; __i < {t}.len; __i++) devx_{m}_push({t_list}, {t}.items[__i]);")
            return t_list
        if name in ("json_parse", "json_stringify"):
            raise self.error(f"builtin `{name}` is not supported by the C backend "
                             f"in v0.1 (use the interpreter backend)", node)
        raise self.error(f"builtin `{name}` unsupported in C backend", node)

    def gen_method(self, node):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "fnvalue-field":
            # Call a closure stored in a struct field, through a temp.
            recv_ty = node["receiver"].get("ty")
            recv_expr = self._seq_expr(node["receiver"])
            func_ty = node.get("fn_ty")
            t_fn = self.fresh("__fnv")
            self.emit(f"{self.b.c_type(func_ty)} {t_fn} = "
                      f"(DevxFn_{mangle(func_ty)}){{0}};")
            self.emit(f"{t_fn} = ({recv_expr}).{node['name']};")
            arg_exprs = []
            for i, a in enumerate(node["args"]):
                value = self._seq_expr(a)
                pty = func_ty[1][i] if i < len(func_ty[1]) else a.get("ty")
                arg_exprs.append(self.cast(value, a.get("ty"), pty))
            call_args = ", ".join([f"{t_fn}.ctx"] + arg_exprs)
            return f"{t_fn}.fn({call_args})"
        name = node["name"]
        args = node["args"]
        recv_node = node["receiver"]
        # Constructor / type-qualified handled by checker as fn or ctor:
        if resolved.get("kind") == "ctor":
            arg_exprs = [self.gen_expr(a) for a in args]
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            ty = node.get("ty")
            if enum_name == "Option" and ty and ty[0] == "option":
                self.b._ensure_type(ty)
                base = f"DevxOption_{mangle(ty)}"
                if variant == "Some":
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[1])
                    return f"{base}_Some({arg_exprs[0]})"
                return f"{base}_None()"
            if enum_name == "Result" and ty and ty[0] == "result":
                self.b._ensure_type(ty)
                if variant == "Ok":
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[1])
                elif variant == "Err":
                    arg_exprs[0] = self.cast(arg_exprs[0], args[0].get("ty"), ty[2])
                base = f"DevxResult_{mangle(ty)}"
                return f"{base}_{variant}({', '.join(arg_exprs)})"
            return f"{sanitize(enum_name)}_{variant}({', '.join(arg_exprs)})"
        if resolved.get("kind") == "method" and resolved.get("fn"):
            # Struct method / type-qualified function. Receiver may be a
            # type name (type-qualified call): receiver is not an argument.
            full = resolved["fn"]
            decl = self.b.fns[full]
            recv_is_type = bool(resolved.get("typename")) or (
                recv_node["kind"] == "name"
                and self.lookup_var(recv_node["name"]) is None
                and recv_node["name"] in self.b.structs)
            # Zero-parameter associated constructors have no receiver value
            # even when the checker couldn't stamp the receiver as typename.
            if not decl["params"]:
                recv_is_type = True
            if recv_is_type:
                c_name = self.b.instance_c_name(node) \
                    if "instance" in resolved else self.b._c_fn_name(full)
                return self._gen_fn_call(node, c_name, args, node.get("param_tys"))
            mode = decl["params"][0]["mode"] if decl["params"] else "own"
            param_tys = node.get("param_tys")
            recv_ty = param_tys[0] if param_tys else recv_node.get("ty")
            m_name = self.b.instance_c_name(node) \
                if "instance" in resolved else self.b._c_fn_name(full)
            if mode == "own":
                recv_expr = self._seq_expr(recv_node)
                return self._gen_fn_call(node, m_name, args,
                                         param_tys, receiver_expr=recv_expr)
            # ref / mutref receiver: pass a pointer.
            recv_expr = self._gen_address(recv_node)
            return self._gen_fn_call(node, m_name, args,
                                     param_tys, receiver_expr=recv_expr)
        # Builtin-ish methods by receiver type.
        recv_ty = recv_node.get("ty")
        if recv_ty and recv_ty[0] == "list":
            return self._gen_list_method(node, recv_ty, name, args)
        if recv_ty == STR:
            return self._gen_str_method(node, name, args)
        if recv_ty and recv_ty[0] == "option":
            return self._gen_option_method(node, recv_ty, name, args)
        if recv_ty and recv_ty[0] == "result":
            return self._gen_result_method(node, recv_ty, name, args)
        raise self.error(f"method `{name}` on {type_str(recv_ty)} unsupported "
                         f"in C backend", node)

    def _gen_address(self, node):
        """C pointer expr to the lvalue denoted by node."""
        kind = node["kind"]
        if kind == "name":
            found = self.lookup_var(node["name"])
            if found is not None and found[1] == "capture":
                return f"&v_{self.ctx_name}->{node['name']}"
            if found is not None and found[1] == "ref":
                return f"v_{node['name']}"
            return f"&v_{node['name']}"
        if kind == "field":
            base = self._gen_address(node["receiver"])
            return f"&(({base})->{node['name']})"
        if kind == "index":
            cont_ty = node["container"].get("ty")
            cont = self.gen_expr(node["container"])
            idx = self.gen_expr(node["index"])
            t = self.fresh("__addr")
            ct = self.b.c_type(cont_ty)
            self.emit(f"{ct} {t} = {cont};")
            self.emit(f"devx_check_index({idx}, {t}->len);")
            return f"&({t}->data[{idx}])"
        value = self.gen_expr(node)
        t = self.fresh("__tmp")
        ty = node.get("ty")
        ct = self.b.c_type(ty)
        self.emit(f"{ct} {t} = {value};")
        return f"&{t}"

    def _gen_list_method(self, node, list_ty, name, args):
        recv_node = node["receiver"]
        cont = self.gen_expr(recv_node)
        t_cont = self.fresh("__cont")
        self.b._ensure_type(list_ty)
        m = mangle(list_ty)
        self.emit(f"DevxList_{m} *{t_cont} = {cont};")
        elem_ty = list_ty[1]
        if name == "len":
            return f"{t_cont}->len"
        if name == "is_empty":
            return f"({t_cont}->len == 0)"
        if name == "push":
            value = self._seq_expr(args[0])
            value = self.cast(value, args[0].get("ty"), elem_ty)
            self.emit(f"devx_{m}_push({t_cont}, {value});")
            return "0"
        if name == "pop":
            self.b._ensure_type(("option", elem_ty))
            t = self.fresh("__pop")
            base = f"DevxOption_{mangle(('option', elem_ty))}"
            self.emit(f"{base} {t};")
            self.emit(f"if ({t_cont}->len == 0) {{ {t} = {base}_None(); }} else {{ "
                      f"{t_cont}->len--; {t} = {base}_Some({t_cont}->data[{t_cont}->len]); }}")
            return t
        if name == "get":
            idx = self._seq_expr(args[0])
            self.b._ensure_type(("option", elem_ty))
            t = self.fresh("__get")
            base = f"DevxOption_{mangle(('option', elem_ty))}"
            self.emit(f"{base} {t};")
            self.emit(f"if ({idx} >= 0 && {idx} < {t_cont}->len) "
                      f"{t} = {base}_Some({t_cont}->data[{idx}]); "
                      f"else {t} = {base}_None();")
            return t
        if name == "clone":
            return f"devx_clone_{m}({t_cont})"
        if name == "contains":
            value = self.gen_expr(args[0])
            value = self.cast(value, args[0].get("ty"), elem_ty)
            t = self.fresh("__has")
            self.b._ensure_type(elem_ty) if elem_ty[0] in ("list", "option", "result") else None
            self.emit(f"bool {t} = false;")
            self.emit(f"for (int64_t __i = 0; __i < {t_cont}->len; __i++) "
                      f"if ({self.b._eq_expr(t_cont + '->data[__i]', value, elem_ty)}) {t} = true;")
            return t
        if name == "sort":
            if elem_ty not in (I64, F64, STR, BOOL):
                raise self.error("sort() on this list type is not supported "
                                 "by the C backend", node)
            self.emit(f"devx_{m}_sort({t_cont});")
            return "0"
        if name == "reverse":
            t_i = self.fresh("__i")
            t_j = self.fresh("__j")
            t_tmp = self.fresh("__tmp")
            elem_c = self.b.c_type(elem_ty)
            self.emit(f"for (int64_t {t_i} = 0, {t_j} = {t_cont}->len - 1; {t_i} < {t_j}; {t_i}++, {t_j}--) {{")
            self.emit(f"    {elem_c} {t_tmp} = {t_cont}->data[{t_i}];")
            self.emit(f"    {t_cont}->data[{t_i}] = {t_cont}->data[{t_j}];")
            self.emit(f"    {t_cont}->data[{t_j}] = {t_tmp};")
            self.emit("}")
            return "0"
        raise self.error(f"list method `{name}` unsupported in C backend", node)

    def _gen_str_method(self, node, name, args):
        recv = self._seq_expr(node["receiver"])
        if name == "len":
            return f"devx_str_len({recv})"
        if name == "upper":
            return f"devx_str_upper({recv})"
        if name == "lower":
            return f"devx_str_lower({recv})"
        if name == "trim":
            return f"devx_str_trim({recv})"
        if name == "split":
            sep = self._seq_expr(args[0])
            list_ty = ("list", STR)
            self.b._ensure_type(list_ty)
            t = self.fresh("__vec")
            t_list = self.fresh("__list")
            m = mangle(list_ty)
            self.emit(f"DevxStrVec {t} = devx_str_split({recv}, {sep});")
            self.emit(f"DevxList_{m} *{t_list} = devx_{m}_new();")
            self.emit(f"for (int64_t __i = 0; __i < {t}.len; __i++) devx_{m}_push({t_list}, {t}.items[__i]);")
            return t_list
        if name == "chars":
            list_ty = ("list", STR)
            self.b._ensure_type(list_ty)
            t = self.fresh("__vec")
            t_list = self.fresh("__list")
            m = mangle(list_ty)
            self.emit(f"DevxStrVec {t} = devx_str_chars({recv});")
            self.emit(f"DevxList_{m} *{t_list} = devx_{m}_new();")
            self.emit(f"for (int64_t __i = 0; __i < {t}.len; __i++) devx_{m}_push({t_list}, {t}.items[__i]);")
            return t_list
        if name == "contains":
            sub = self._seq_expr(args[0])
            return f"devx_str_contains({recv}, {sub})"
        if name == "replace":
            a = self._seq_expr(args[0])
            b = self._seq_expr(args[1])
            return f"devx_str_replace({recv}, {a}, {b})"
        if name == "startswith":
            return f"devx_str_startswith({recv}, {self._seq_expr(args[0])})"
        if name == "endswith":
            return f"devx_str_endswith({recv}, {self._seq_expr(args[0])})"
        if name == "get":
            idx = self._seq_expr(args[0])
            opt_ty = ("option", STR)
            self.b._ensure_type(opt_ty)
            base = f"DevxOption_{mangle(opt_ty)}"
            t = self.fresh("__get")
            self.emit(f"{base} {t};")
            self.emit(f"if ({idx} >= 0 && {idx} < devx_str_len({recv})) "
                      f"{t} = {base}_Some(devx_str_at({recv}, {idx})); "
                      f"else {t} = {base}_None();")
            return t
        if name == "repeat":
            return f"devx_str_repeat({recv}, {self._seq_expr(args[0])})"
        raise self.error(f"str method `{name}` unsupported in C backend", node)

    def _gen_option_method(self, node, opt_ty, name, args):
        recv = self.gen_expr(node["receiver"])
        t = self.fresh("__opt")
        ct = self.b.c_type(opt_ty)
        self.emit(f"{ct} {t} = {recv};")
        elem_ty = opt_ty[1]
        base = f"DevxOption_{mangle(opt_ty)}"
        if name == "is_some":
            return f"{t}.some"
        if name == "is_none":
            return f"(!{t}.some)"
        if name == "unwrap_or":
            dflt = self._seq_expr(args[0])
            dflt = self.cast(dflt, args[0].get("ty"), elem_ty)
            out = self.fresh("__res")
            self.emit(f"{self.b.c_type(elem_ty)} {out} = {t}.some ? {t}.val : {dflt};")
            return out
        if name == "unwrap":
            self.emit(f"devx_unwrap_check({t}.some, \"called `unwrap` on None\");")
            return f"{t}.val"
        if name == "map":
            fn_expr = self.gen_expr(args[0])
            fn_ty = args[0].get("ty")
            if fn_ty is None or fn_ty[0] != "fn":
                raise self.error("Option.map argument is not a function "
                                 "in C backend", node)
            t_fn = self.fresh("__fnv")
            self.emit(f"{self.b.c_type(fn_ty)} {t_fn} = {fn_expr};")
            ret_ty = node.get("ty")
            if not ret_ty or ret_ty[0] != "option":
                raise self.error("Option.map result type unknown in C backend", node)
            self.b._ensure_type(ret_ty)
            rbase = f"DevxOption_{mangle(ret_ty)}"
            out = self.fresh("__map")
            self.emit(f"{rbase} {out};")
            self.emit(f"if ({t}.some) {out} = {rbase}_Some({t_fn}.fn({t_fn}.ctx, {t}.val)); "
                      f"else {out} = {rbase}_None();")
            return out
        raise self.error(f"Option method `{name}` unsupported in C backend", node)

    def _gen_result_method(self, node, res_ty, name, args):
        recv = self.gen_expr(node["receiver"])
        t = self.fresh("__res")
        ct = self.b.c_type(res_ty)
        self.emit(f"{ct} {t} = {recv};")
        ok_ty = res_ty[1]
        if name == "is_ok":
            return f"{t}.ok"
        if name == "is_err":
            return f"(!{t}.ok)"
        if name == "unwrap_or":
            dflt = self._seq_expr(args[0])
            dflt = self.cast(dflt, args[0].get("ty"), ok_ty)
            out = self.fresh("__resv")
            self.emit(f"{self.b.c_type(ok_ty)} {out} = {t}.ok ? {t}.val : {dflt};")
            return out
        if name == "unwrap":
            self.emit(f"devx_unwrap_check({t}.ok, \"called `unwrap` on Err(...)\");")
            return f"{t}.val"
        raise self.error(f"Result method `{name}` unsupported in C backend", node)

    def gen_field(self, node):
        resolved = node.get("resolved") or {}
        if resolved.get("kind") == "const":
            return f"devx_const_{sanitize(resolved['name'])}"
        if resolved.get("kind") == "ctor":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            if enum_name == "Option":
                ty = node.get("ty")
                self.b._ensure_type(ty)
                return f"DevxOption_{mangle(ty)}_None()"
            return f"{sanitize(enum_name)}_{variant}()"
        if resolved.get("kind") == "ctorref":
            enum_name = resolved["enum"]
            variant = resolved["variant"]
            return f"{sanitize(enum_name)}_{variant}"
        recv_node = node["receiver"]
        ty = node.get("ty")
        recv_ty = recv_node.get("ty")
        fname = f"a{node['name']}" if recv_ty is not None \
            and recv_ty[0] == "tuple" else node["name"]
        # ref struct/tuple param: arrow access
        if recv_node["kind"] == "name":
            found = self.lookup_var(recv_node["name"])
            if found is not None and found[1] == "ref" \
                    and found[0][0] in ("named", "tuple"):
                return f"v_{recv_node['name']}->{fname}"
        recv = self.gen_expr(recv_node)
        return f"({recv}).{fname}"

    def gen_index(self, node):
        cont_ty = node["container"].get("ty")
        cont = self._seq_expr(node["container"])
        idx_node = node["index"]
        if idx_node["kind"] == "range":
            lo = self._seq_expr(idx_node["start"])
            hi = self._seq_expr(idx_node["end"])
            if cont_ty == STR:
                return f"devx_str_slice({cont}, {lo}, {hi}, {'true' if idx_node['inclusive'] else 'false'})"
            if cont_ty and cont_ty[0] == "list":
                self.b._ensure_type(cont_ty)
                return f"devx_{mangle(cont_ty)}_slice({cont}, {lo}, {hi}, {'true' if idx_node['inclusive'] else 'false'})"
            raise self.error("slice on unsupported type in C backend", node)
        idx = self._seq_expr(idx_node)
        if cont_ty == STR:
            return f"devx_str_at({cont}, {idx})"
        if cont_ty and cont_ty[0] == "list":
            self.emit(f"devx_check_index({idx}, ({cont})->len);")
            return f"(({cont})->data[{idx}])"
        raise self.error(f"indexing {type_str(cont_ty)} unsupported in C backend", node)

    def gen_assign(self, node):
        target = node["target"]
        op = node["op"]
        value_node = node["value"]
        if op == "=":
            value = self.gen_expr(value_node)
            t_val = self.fresh("__val")
            vty = target.get("ty") or node.get("target_ty") or value_node.get("ty")
            value = self.cast(value, value_node.get("ty"), vty)
            self.emit(f"{self.b.c_type(vty)} {t_val} = {value};")
            lvalue = self._gen_lvalue(target)
            self.emit(f"{lvalue} = {t_val};")
            return t_val
        current = self.gen_expr(target)
        value = self.gen_expr(value_node)
        result = self._binop_values(op[:-1], current, value,
                                    target.get("ty"), value_node.get("ty"), node)
        t_val = self.fresh("__val")
        vty = node.get("target_ty") or target.get("ty")
        result = self.cast(result, node.get("ty"), vty)
        self.emit(f"{self.b.c_type(vty)} {t_val} = {result};")
        lvalue = self._gen_lvalue(target)
        self.emit(f"{lvalue} = {t_val};")
        return t_val

    def _gen_lvalue(self, target):
        kind = target["kind"]
        if kind == "name":
            found = self.lookup_var(target["name"])
            if found is not None and found[1] == "capture":
                return f"v_{self.ctx_name}->{target['name']}"
            if found is not None and found[1] == "ref" and found[0][0] != "list":
                return f"(*v_{target['name']})"
            return f"v_{target['name']}"
        if kind == "field":
            recv_node = target["receiver"]
            if recv_node["kind"] == "name":
                found = self.lookup_var(recv_node["name"])
                if found is not None and found[1] == "ref" and found[0][0] == "named":
                    return f"v_{recv_node['name']}->{target['name']}"
            base = self._gen_lvalue(recv_node)
            return f"({base}).{target['name']}"
        if kind == "index":
            cont_ty = target["container"].get("ty")
            idx = self.gen_expr(target["index"])
            cont = self.gen_expr(target["container"])
            t = self.fresh("__cont")
            self.emit(f"{self.b.c_type(cont_ty)} {t} = {cont};")
            self.emit(f"devx_check_index({idx}, {t}->len);")
            return f"({t}->data[{idx}])"
        raise self.error("invalid lvalue in C backend", target)
