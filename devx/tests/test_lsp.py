"""devx-lsp protocol tests: drive the server over stdio JSON-RPC.

Covers initialize, diagnostics (set on error, cleared when fixed),
hover (declaration signature + local inferred type), definition,
completion, and the shutdown/exit handshake.
"""

import json
import subprocess
import sys
import unittest

from helpers import ROOT

DEVX_LSP = ROOT / "devx-lsp"
URI = "file:///tmp/lsp_test.devx"


class LspClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(DEVX_LSP)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, bufsize=0)

    def send(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.proc.stdin.write(
            f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
        self.proc.stdin.flush()

    def recv(self):
        headers = {}
        while True:
            line = self.proc.stdout.readline().strip()
            if not line:
                break
            key, value = line.split(b":", 1)
            headers[key.strip().lower()] = value.strip()
        length = int(headers[b"content-length"])
        return json.loads(self.proc.stdout.read(length))

    def request(self, req_id, method, params=None):
        self.send({"jsonrpc": "2.0", "id": req_id, "method": method,
                   "params": params})
        return self.recv()

    def notify(self, method, params=None):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()


SRC_BAD = ('fn add(a: i64, b: i64) -> i64 {\n    a + b\n}\n'
           'fn main() -> void {\n    let x: i64 = "s"\n'
           '    print(add(x, 1))\n}\n')
SRC_GOOD = SRC_BAD.replace('"s"', '41')


class TestLsp(unittest.TestCase):
    def setUp(self):
        self.client = LspClient()
        resp = self.client.request(1, "initialize", {})
        self.assertIn("result", resp)
        caps = resp["result"]["capabilities"]
        self.assertTrue(caps["hoverProvider"])
        self.assertTrue(caps["definitionProvider"])
        self.client.notify("initialized", {})

    def tearDown(self):
        self.client.close()

    def _open(self, text):
        self.client.notify("textDocument/didOpen", {
            "textDocument": {"uri": URI, "languageId": "devx",
                             "version": 1, "text": text}})
        return self.client.recv()

    def test_diagnostics_set_and_clear(self):
        msg = self._open(SRC_BAD)
        self.assertEqual(msg["method"], "textDocument/publishDiagnostics")
        diags = msg["params"]["diagnostics"]
        self.assertEqual(len(diags), 1)
        self.assertEqual(diags[0]["severity"], 1)
        self.assertIn("type mismatch", diags[0]["message"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 4)

        self.client.notify("textDocument/didChange", {
            "textDocument": {"uri": URI, "version": 2},
            "contentChanges": [{"text": SRC_GOOD}]})
        msg = self.client.recv()
        self.assertEqual(msg["params"]["diagnostics"], [])

    def test_hover_decl_and_local(self):
        self._open(SRC_GOOD)
        # `add` call site: line 5 (0-based), inside the word `add`.
        resp = self.client.request(2, "textDocument/hover", {
            "textDocument": {"uri": URI},
            "position": {"line": 5, "character": 12}})
        value = resp["result"]["contents"]["value"]
        self.assertIn("add(a: i64, b: i64) -> i64", value)

        # local `x` argument.
        resp = self.client.request(3, "textDocument/hover", {
            "textDocument": {"uri": URI},
            "position": {"line": 5, "character": 15}})
        value = resp["result"]["contents"]["value"]
        self.assertIn("x: i64", value)

    def test_definition_and_completion(self):
        self._open(SRC_GOOD)
        resp = self.client.request(4, "textDocument/definition", {
            "textDocument": {"uri": URI},
            "position": {"line": 5, "character": 12}})
        result = resp["result"]
        self.assertEqual(result["uri"], URI)
        self.assertEqual(result["range"]["start"], {"line": 0, "character": 0})

        resp = self.client.request(5, "textDocument/completion", {
            "textDocument": {"uri": URI},
            "position": {"line": 5, "character": 12}})
        labels = {item["label"] for item in resp["result"]}
        self.assertIn("fn", labels)
        self.assertIn("add", labels)
        self.assertIn("print", labels)

    def test_shutdown_exit_code(self):
        resp = self.client.request(6, "shutdown", None)
        self.assertIn("result", resp)
        self.client.notify("exit")
        self.assertEqual(self.client.proc.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
