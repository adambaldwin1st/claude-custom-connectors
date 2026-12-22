"""Run: python3 -m unittest test_app -v   (no network, no AWS needed)"""
import base64, hashlib, json, os, re, threading, unittest, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

REPO = "adambaldwin1st/fpl-ultimate-api"
OTHER = "adambaldwin1st/fpl-ultimate-frontend"

# ---- fake GitHub -----------------------------------------------------------
STORE = {}  # repo -> {"branches": {name: {path: bytes}}, "default": "main", "log": []}

def sha(b): return hashlib.sha1(b).hexdigest()

class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def _auth(self):
        if self.headers.get("Authorization") != "Bearer ghp_fake":
            self._send(401, {"message": "Bad credentials"}); return False
        return True
    def do_GET(self):
        if not self._auth(): return
        u = urllib.parse.urlparse(self.path); p = urllib.parse.unquote(u.path); qs = urllib.parse.parse_qs(u.query)
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)", p)
        if m:
            r = STORE.get(m.group(1));  return self._send(200, {"default_branch": r["default"]}) if r else self._send(404, {"message": "Not Found"})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/git/ref/heads/(.+)", p)
        if m:
            r = STORE[m.group(1)]; b = r["branches"].get(m.group(2))
            return self._send(200, {"object": {"sha": sha(m.group(2).encode())}}) if b is not None else self._send(404, {"message": "Not Found"})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/contents/(.+)", p)
        if m:
            r = STORE[m.group(1)]; path = m.group(2); ref = qs.get("ref", [r["default"]])[0]
            b = r["branches"].get(ref)
            if b is None: return self._send(404, {"message": "No commit found for the ref " + ref})
            if path in b:
                return self._send(200, {"type": "file", "encoding": "base64", "content": base64.b64encode(b[path]).decode(), "sha": sha(b[path]), "size": len(b[path])})
            kids = sorted({k[len(path) + 1:].split("/")[0] for k in b if k.startswith(path + "/")})
            if kids: return self._send(200, [{"name": k, "path": path + "/" + k, "type": "file", "size": 1} for k in kids])
            return self._send(404, {"message": "Not Found"})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/compare/(.+)\.\.\.(.+)", p)
        if m:
            r = STORE[m.group(1)]; a, b = m.group(2), m.group(3)
            if b not in r["branches"]: return self._send(404, {"message": "Not Found"})
            diff = [k for k in r["branches"][b] if r["branches"][a].get(k) != r["branches"][b][k]]
            return self._send(200, {"status": "ahead" if diff else "identical", "ahead_by": len(r["log"]), "behind_by": 0,
                                    "files": [{"filename": k, "status": "added"} for k in diff]})
        self._send(404, {"message": "Not Found"})
    def _body(self): return json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
    def do_POST(self):
        if not self._auth(): return
        p = urllib.parse.unquote(self.path); b = self._body()
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/git/refs", p)
        if m:
            r = STORE[m.group(1)]; name = b["ref"].replace("refs/heads/", "")
            r["branches"][name] = dict(r["branches"][r["default"]])  # branch from default
            return self._send(201, {"ref": b["ref"]})
        self._send(404, {"message": "Not Found"})
    def do_PUT(self):
        if not self._auth(): return
        p = urllib.parse.unquote(self.path); b = self._body()
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/contents/(.+)", p)
        if not m: return self._send(404, {"message": "Not Found"})
        r = STORE[m.group(1)]; path = m.group(2); br = r["branches"].get(b["branch"])
        if br is None: return self._send(404, {"message": "Branch not found"})
        if path in br and b.get("sha") != sha(br[path]):
            return self._send(409, {"message": "%s does not match" % path})
        br[path] = base64.b64decode(b["content"]); r["log"].append((b["branch"], path, b["message"]))
        self._send(201, {"commit": {"sha": sha(br[path]), "html_url": "https://example.test/commit/x"}, "content": {"sha": sha(br[path])}})

srv = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()

os.environ.update({
    "GITHUB_API_URL": "http://127.0.0.1:%d" % srv.server_port, "GITHUB_TOKEN": "ghp_fake", "GITHUB_SHARED_SECRET": "s3cret",
    "ALLOWED_REPOS": REPO + "," + OTHER, "WRITE_BRANCH": "spec", "WRITE_PATH_PREFIXES": "docs/",
})
import app, github_spec, mcp_core  # noqa: E402

def reset():
    STORE.clear()
    for r in (REPO, OTHER):
        STORE[r] = {"default": "main", "branches": {"main": {"README.md": b"hi", "CLAUDE.md": b"main claude"}}, "log": []}

def call(method_name, params=None, secret="s3cret", header="x-api-key", http="POST", mid=1, raw=None, path="/github"):
    h = {header: secret} if secret else {}
    body = raw if raw is not None else json.dumps({"jsonrpc": "2.0", "id": mid, "method": method_name, "params": params or {}})
    return app.handler({"rawPath": path, "requestContext": {"http": {"method": http}}, "headers": h, "body": body})

def tool(name, **args):
    r = call("tools/call", {"name": name, "arguments": args}); out = json.loads(r["body"])["result"]
    return out["isError"], out["content"][0]["text"]

class T(unittest.TestCase):
    def setUp(self): reset()

    def test_auth(self):
        self.assertEqual(call("ping", secret=None)["statusCode"], 401)
        self.assertEqual(call("ping", secret="wrong")["statusCode"], 401)
        self.assertEqual(call("ping")["statusCode"], 200)
        self.assertEqual(call("ping", secret="s3cret", header="authorization")["statusCode"], 401)  # needs "Bearer "
        self.assertEqual(call("ping", secret="Bearer s3cret", header="authorization")["statusCode"], 200)
        self.assertEqual(call("ping", http="GET")["statusCode"], 405)

    def test_routing_and_per_connector_secrets(self):
        self.assertEqual(call("ping", path="/nope")["statusCode"], 404)
        self.assertEqual(call("ping", path="/github/")["statusCode"], 200)  # trailing slash ok
        self.assertEqual(call("ping", path="/")["statusCode"], 404)

        class Other:  # a second connector with its own secret, mounted temporarily
            SERVER_INFO = {"name": "other", "version": "0"}
            TOOLS = {"hello": (lambda a: "hi", "d", {"type": "object", "properties": {}}, True)}
            @staticmethod
            def shared_secret(): return "other-secret"
        app.CONNECTORS["/other"] = Other
        try:
            self.assertEqual(call("ping", path="/other", secret="s3cret")["statusCode"], 401)   # github secret rejected
            self.assertEqual(call("ping", path="/github", secret="other-secret")["statusCode"], 401)  # and vice versa
            self.assertEqual(call("ping", path="/other", secret="other-secret")["statusCode"], 200)
            r = json.loads(call("tools/call", {"name": "hello", "arguments": {}}, path="/other", secret="other-secret")["body"])
            self.assertEqual(r["result"]["content"][0]["text"], "hi")
            r = json.loads(call("tools/call", {"name": "read_file", "arguments": {}}, path="/other", secret="other-secret")["body"])
            self.assertIn("error", r)  # github tools are not reachable through the other connector
        finally:
            del app.CONNECTORS["/other"]

    def test_handshake(self):
        r = json.loads(call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t"}})["body"])
        self.assertEqual(r["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", r["result"]["capabilities"])
        n = app.handler({"rawPath": "/github", "requestContext": {"http": {"method": "POST"}}, "headers": {"x-api-key": "s3cret"},
                         "body": json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})})
        self.assertEqual(n["statusCode"], 202)
        names = [t["name"] for t in json.loads(call("tools/list")["body"])["result"]["tools"]]
        self.assertEqual(sorted(names), ["compare_with_default", "get_config", "list_files", "read_file", "write_file"])
        self.assertEqual(json.loads(call("nope")["body"])["error"]["code"], -32601)
        self.assertEqual(call("x", raw="{not json")["statusCode"], 400)

    def test_write_creates_branch_and_roundtrips(self):
        err, txt = tool("write_file", repo=REPO, path="docs/SPEC.md", content="# spec v1\n", message="first spec")
        self.assertFalse(err, txt); self.assertIn("branch created", txt)
        self.assertIn("spec", STORE[REPO]["branches"])
        self.assertEqual(STORE[REPO]["log"][-1], ("spec", "docs/SPEC.md", "docs: first spec"))
        self.assertNotIn("docs/SPEC.md", STORE[REPO]["branches"]["main"])  # main untouched
        err, txt = tool("read_file", repo=REPO, path="docs/SPEC.md"); self.assertFalse(err); self.assertTrue(txt.endswith("# spec v1\n"))
        err, txt = tool("write_file", repo=REPO, path="docs/SPEC.md", content="# spec v2\n", message="docs(spec): v2")
        self.assertFalse(err, txt); self.assertNotIn("branch created", txt)
        self.assertEqual(STORE[REPO]["log"][-1][2], "docs(spec): v2")  # existing conventional prefix kept
        err, txt = tool("write_file", repo=REPO, path="docs/SPEC.md", content="# spec v2\n"); self.assertIn("No change", txt)
        self.assertEqual(len(STORE[REPO]["log"]), 2)  # no empty commit
        err, txt = tool("read_file", repo=REPO, path="docs/SPEC.md", ref="main"); self.assertTrue(err)  # not on main
        err, txt = tool("list_files", repo=REPO, path="docs"); self.assertFalse(err); self.assertIn("SPEC.md", txt)

    def test_write_restrictions(self):
        bad = [dict(path="CLAUDE.md"), dict(path="src/Main.java"), dict(path="docs/../CLAUDE.md"), dict(path="/docs/x.md"),
               dict(path="docs/a.sh"), dict(path="docs/.git/x.md"), dict(path="docs//x.md"), dict(path="docs\\x.md"), dict(path="")]
        for b in bad:
            err, txt = tool("write_file", repo=REPO, content="x", **b); self.assertTrue(err, b)
        err, txt = tool("write_file", repo="someone/else", path="docs/x.md", content="x"); self.assertTrue(err)
        err, txt = tool("write_file", repo=REPO, path="docs/x.md", content="x" * (github_spec.MAX_WRITE_BYTES + 1)); self.assertTrue(err)
        err, txt = tool("write_file", repo=REPO, path="docs/x.md", content="x", branch="main")  # extra arg ignored
        self.assertFalse(err); self.assertNotIn("docs/x.md", STORE[REPO]["branches"]["main"])
        self.assertEqual({b for b, _, _ in STORE[REPO]["log"]}, {"spec"})
        self.assertEqual(STORE[REPO]["branches"]["main"]["CLAUDE.md"], b"main claude")

    def test_refuses_if_write_branch_is_default(self):
        old = github_spec.WRITE_BRANCH; github_spec.WRITE_BRANCH = "main"
        try:
            err, txt = tool("write_file", repo=REPO, path="docs/x.md", content="x"); self.assertTrue(err); self.assertIn("default branch", txt)
        finally: github_spec.WRITE_BRANCH = old

    def test_reads_and_compare(self):
        err, txt = tool("read_file", repo=REPO, path="README.md", ref="main"); self.assertFalse(err); self.assertIn("hi", txt)
        err, txt = tool("read_file", repo=REPO, path="docs/SPEC.md"); self.assertTrue(err); self.assertIn("not found", txt)  # no spec branch yet
        err, txt = tool("compare_with_default", repo=REPO); self.assertFalse(err); self.assertIn("does not exist yet", txt)
        tool("write_file", repo=REPO, path="docs/SPEC.md", content="a")
        err, txt = tool("compare_with_default", repo=REPO); self.assertIn("docs/SPEC.md", txt)
        err, txt = tool("read_file", repo="x/../etc", path="a"); self.assertTrue(err)
        err, txt = tool("read_file", repo=REPO, path="../x"); self.assertTrue(err)
        err, txt = tool("read_file", repo=REPO, path="README.md", ref="a..b"); self.assertTrue(err)

    def test_bad_token_is_reported_without_leaking(self):
        os.environ["GITHUB_TOKEN"] = "wrong"
        try:
            err, txt = tool("read_file", repo=REPO, path="README.md", ref="main")
            self.assertTrue(err); self.assertIn("rejected the token", txt); self.assertNotIn("wrong", txt)
        finally: os.environ["GITHUB_TOKEN"] = "ghp_fake"

if __name__ == "__main__":
    unittest.main()
