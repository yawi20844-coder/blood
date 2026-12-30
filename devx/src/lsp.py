"""devx-lsp — a small Language Server for DEVX (JSON-RPC over stdio).

Features (v0.1):
  * diagnostics: parse + type-check errors for open documents, published
    on open/change/save. Open documents are checked together as one
    program, so multi-file projects work.
  * hover: declaration signatures, and inferred types for locals (from
    the checker's stamped types).
  * completion: DEVX keywords, builtin functions, and the declarations
    present in the open documents.
  * definition: jump to a name's declaration.

Positions follow LSP (0-based line/character). DEVX tracks character
columns; for non-ASCII sources the mapping to LSP UTF-16 code units is
approximate (documented limitation of this bootstrap server).
"""

import json
import sys

from checker import BUILTIN_FNS, Checker
from diag import DevxError
from parser import parse_source
from typesys import type_str

VERSION = "0.1.0"

KEYWORDS = ["module", "fn", "let", "mut", "ref", "move", "type", "enum",
            "const", "if", "else", "while", "for", "in", "loop", "break",
            "continue", "return", "match", "true", "false", "and", "or",
            "not"]


def _fn_signature(decl):
    modes = {"own": "", "ref": "ref ", "mutref": "mut ref ",
             "move": "move "}
    params = []
    for p in decl.get("params", []):
        prefix = modes.get(p.get("mode", "own"), "")
        if p.get("mutable") and p.get("mode") == "own":
            prefix = "mut " + prefix
        params.append(f"{prefix}{p['name']}: {type_str(p['ty'])}")
    sig = decl["name"]
    if decl.get("type_params"):
        sig += "<" + ", ".join(decl["type_params"]) + ">"
    sig += "(" + ", ".join(params) + ")"
    if decl.get("return_type") is not None:
        sig += f" -> {type_str(decl['return_type'])}"
    return sig


def _decl_hover_text(decl):
    kind = decl.get("kind")
    if kind == "fn_decl":
        return f"```devx\n{_fn_signature(decl)}\n```"
    if kind == "struct_decl":
        fields = ", ".join(f"{f['name']}: {type_str(f['ty'])}"
                            for f in decl.get("fields", []))
        return f"```devx\ntype {decl['name']} {{ {fields} }}\n```"
    if kind == "enum_decl":
        parts = []
        for var in decl.get("variants", []):
            payload = var.get("payload") or []
            if payload:
                parts.append(var['name'] + "("
                             + ", ".join(type_str(t) for t in payload) + ")")
            else:
                parts.append(var["name"])
        return f"```devx\nenum {decl['name']} {{ {', '.join(parts)} }}\n```"
    if kind == "const_decl":
        ty = decl.get("ty")
        return (f"```devx\nconst {decl['name']}"
                + (f": {type_str(ty)}" if ty else "") + "\n```")
    return f"`{decl.get('name', '')}`"


class _MethodNotFound(Exception):
    pass


class Server:
    def __init__(self, rstream, wstream):
        self.rstream = rstream
        self.wstream = wstream
        self.docs = {}        # uri -> text
        self.programs = []    # last successfully parsed+checked programs
        self.shutdown = False
        self.next_id = None

    # -- transport -------------------------------------------------------
    def read_message(self):
        headers = {}
        while True:
            line = self.rstream.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            if b":" in line:
                key, value = line.split(b":", 1)
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get(b"content-length", b"0"))
        if length <= 0:
            return None
        body = self.rstream.read(length)
        if not body or len(body) < length:
            return None
        return json.loads(body.decode("utf-8"))

    def write_message(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.wstream.write(
            f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
        self.wstream.write(body)
        self.wstream.flush()

    def notify(self, method, params):
        self.write_message({"jsonrpc": "2.0", "method": method,
                            "params": params})

    def respond(self, msg_id, result=None, error=None):
        payload = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = result
        self.write_message(payload)

    # -- diagnostics -----------------------------------------------------
    @staticmethod
    def _diag(exc):
        line = (exc.line or 1) - 1
        char = (exc.col or 1) - 1
        return {
            "range": {
                "start": {"line": line, "character": char},
                "end": {"line": line, "character": char + 1},
            },
            "severity": 1,
            "source": "devx",
            "message": exc.message,
        }

    def recheck(self):
        diags = {uri: [] for uri in self.docs}
        programs = []
        parse_failed = False
        self.programs = []
        for uri, text in self.docs.items():
            try:
                programs.append(parse_source(text, filename=uri))
            except DevxError as exc:
                parse_failed = True
                diags[uri].append(self._diag(exc))
        if not parse_failed and programs:
            checker = Checker(programs)
            try:
                checker.check()
                self.programs = programs
            except DevxError as exc:
                target = exc.filename if exc.filename in diags else None
                if target is None and diags:
                    target = next(iter(diags))
                if target is not None:
                    diags[target].append(self._diag(exc))
        for uri, ds in diags.items():
            self.notify("textDocument/publishDiagnostics",
                        {"uri": uri, "diagnostics": ds})

    # -- document helpers ------------------------------------------------
    def _word_at(self, uri, pos):
        text = self.docs.get(uri)
        if text is None:
            return "", 0, 0
        lines = text.splitlines()
        line_no = pos.get("line", 0)
        char_no = pos.get("character", 0)
        if line_no >= len(lines):
            return "", 0, 0
        s = lines[line_no]

        def ident(ch):
            return ch.isalnum() or ch == "_"

        start = min(char_no, len(s))
        while start > 0 and ident(s[start - 1]):
            start -= 1
        end = min(char_no, len(s))
        while end < len(s) and ident(s[end]):
            end += 1
        return s[start:end], start, end

    def _all_decls(self):
        decls = []
        for prog in self.programs:
            decls.extend(prog.get("decls", []))
        return decls

    def _find_decl(self, word):
        decls = self._all_decls()
        for decl in decls:
            if decl.get("name") == word:
                return decl
        for decl in decls:
            name = decl.get("name", "")
            if name.split(".")[-1] == word:
                return decl
        return None

    def _local_type_at(self, word, pos):
        line1 = pos.get("line", 0) + 1
        char0 = pos.get("character", 0)
        found = []

        def walk(v):
            if found:
                return
            if isinstance(v, dict):
                if (v.get("kind") == "name" and v.get("name") == word
                        and v.get("line") == line1
                        and v.get("ty") is not None):
                    col0 = (v.get("col") or 1) - 1
                    if col0 <= char0 <= col0 + len(word):
                        found.append(v["ty"])
                        return
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)

        for prog in self.programs:
            walk(prog)
            if found:
                break
        if not found:
            return None
        ty = found[0]
        if ty == ("unknown",):
            return None
        return ty

    # -- requests --------------------------------------------------------
    def handle_request(self, msg):
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            return {
                "capabilities": {
                    "textDocumentSync": 1,  # Full
                    "hoverProvider": True,
                    "completionProvider": {"resolveProvider": False},
                    "definitionProvider": True,
                },
                "serverInfo": {"name": "devx-lsp", "version": VERSION},
            }
        if method == "shutdown":
            self.shutdown = True
            return None
        if method == "textDocument/hover":
            return self._hover(params)
        if method == "textDocument/completion":
            return self._completion(params)
        if method == "textDocument/definition":
            return self._definition(params)
        raise _MethodNotFound(method)

    def _text_pos(self, params):
        td = params.get("textDocument") or {}
        return td.get("uri", ""), params.get("position") or {}

    def _hover(self, params):
        uri, pos = self._text_pos(params)
        word, _, _ = self._word_at(uri, pos)
        if not word:
            return None
        ty = self._local_type_at(word, pos)
        if ty is not None:
            return {"contents": {"kind": "markdown",
                                 "value": f"`{word}: {type_str(ty)}`"}}
        decl = self._find_decl(word)
        if decl is not None:
            return {"contents": {"kind": "markdown",
                                 "value": _decl_hover_text(decl)}}
        if word in BUILTIN_FNS:
            return {"contents": {"kind": "markdown",
                                 "value": f"builtin function `{word}`"}}
        return None

    def _completion(self, params):
        items = [{"label": kw, "kind": 14} for kw in KEYWORDS]
        items += [{"label": name, "kind": 3}
                  for name in sorted(BUILTIN_FNS)]
        for decl in self._all_decls():
            kind = decl.get("kind")
            name = decl.get("name", "")
            if kind == "fn_decl":
                items.append({"label": name.split(".")[-1], "kind": 3})
            elif kind in ("struct_decl", "enum_decl"):
                items.append({"label": name, "kind": 7})
            elif kind == "const_decl":
                items.append({"label": name, "kind": 21})
        seen = set()
        unique = []
        for it in items:
            if it["label"] not in seen:
                seen.add(it["label"])
                unique.append(it)
        return unique

    def _definition(self, params):
        uri, pos = self._text_pos(params)
        word, _, _ = self._word_at(uri, pos)
        if not word:
            return None
        decl = self._find_decl(word)
        if decl is None or decl.get("line") is None:
            return None
        line0 = decl["line"] - 1
        col0 = (decl.get("col") or 1) - 1
        return {
            "uri": decl.get("file", uri),
            "range": {
                "start": {"line": line0, "character": col0},
                "end": {"line": line0, "character": col0 + len(word)},
            },
        }

    # -- notifications ---------------------------------------------------
    def handle_notification(self, msg):
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "exit":
            raise SystemExit(0 if self.shutdown else 1)
        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            if td.get("uri") is not None:
                self.docs[td["uri"]] = td.get("text", "")
                self.recheck()
        elif method == "textDocument/didChange":
            td = params.get("textDocument") or {}
            uri = td.get("uri")
            changes = params.get("contentChanges") or []
            if uri is not None and changes:
                self.docs[uri] = changes[-1].get("text", "")
                self.recheck()
        elif method == "textDocument/didClose":
            td = params.get("textDocument") or {}
            uri = td.get("uri")
            if uri in self.docs:
                del self.docs[uri]
                self.recheck()
                self.notify("textDocument/publishDiagnostics",
                            {"uri": uri, "diagnostics": []})
        elif method == "textDocument/didSave":
            self.recheck()
        # initialized / $/cancelRequest / unknown notifications: ignore.

    # -- main loop -------------------------------------------------------
    def serve(self):
        while True:
            msg = self.read_message()
            if msg is None:
                return 0 if self.shutdown else 1
            if "method" not in msg:
                continue
            if "id" in msg:
                try:
                    result = self.handle_request(msg)
                    self.respond(msg["id"], result=result)
                except _MethodNotFound:
                    self.respond(msg["id"], error={
                        "code": -32601,
                        "message": f"method not found: {msg.get('method')}",
                    })
            else:
                self.handle_notification(msg)


def main(argv=None):
    sys.setrecursionlimit(60000)
    server = Server(sys.stdin.buffer, sys.stdout.buffer)
    try:
        return server.serve()
    except BrokenPipeError:
        return 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0


if __name__ == "__main__":
    sys.exit(main())
