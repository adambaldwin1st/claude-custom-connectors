"""Run: python3 -m unittest discover -s . -v   (no network, no AWS needed)"""
import json, os, unittest
from unittest import mock

os.environ.setdefault("GITHUB_SHARED_SECRET", "gh-secret")
os.environ["DISCORD_SHARED_SECRET"] = "dc-secret"
os.environ["DISCORD_BOT_TOKEN"] = "fake-bot-token"
import app, discord_notes, mcp_core  # noqa: E402

BOT, HUMAN = "bot-1", "human-1"


def msg(mid, author, content="x"):
    return {"id": mid, "author": {"id": author, "username": "u" + author}, "content": content,
            "timestamp": "2026-01-01T00:00:00Z"}


class FakeDiscord:
    """Records calls; GET /users/@me is the bot; messages dict maps id -> message."""
    def __init__(self, messages=None):
        self.calls, self.messages = [], messages or {}

    def __call__(self, method, path, body=None, query=None):
        self.calls.append((method, path, body, query))
        if path == "/users/@me":
            return {"id": BOT}
        if method == "GET" and "/messages/" in path:
            return self.messages[path.rsplit("/", 1)[1]]
        if method == "GET" and path.endswith("/messages"):
            return list(self.messages.values())
        if method in ("POST", "PATCH"):
            return msg("new", BOT, (body or {}).get("content", ""))
        return None


def rpc(name, args=None, secret="dc-secret", path="/discord", event_style="v2", method="tools/call"):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": {"name": name, "arguments": args or {}}})
    ev = {"headers": {"x-api-key": secret}, "body": body}
    if event_style == "v2":
        ev.update({"rawPath": path, "requestContext": {"http": {"method": "POST"}}})
    else:  # REST API (v1) proxy event, as API Gateway sends it
        ev.update({"path": path, "httpMethod": "POST"})
    return app.handler(ev)


def result(r):
    out = json.loads(r["body"])
    return out["result"]["isError"], out["result"]["content"][0]["text"]


class DiscordTests(unittest.TestCase):
    def setUp(self):
        discord_notes._bot_user_id = None
        self.fake = FakeDiscord({"mine": msg("mine", BOT), "theirs": msg("theirs", HUMAN)})
        p = mock.patch.object(discord_notes, "discord", self.fake)
        p.start()
        self.addCleanup(p.stop)

    def test_auth_and_secret_isolation(self):
        self.assertEqual(rpc("x", method="ping", secret="")["statusCode"], 401)
        self.assertEqual(rpc("x", method="ping", secret="wrong")["statusCode"], 401)
        self.assertEqual(rpc("x", method="ping", secret="gh-secret")["statusCode"], 401)   # github secret rejected
        self.assertEqual(rpc("x", method="ping", path="/github", secret="dc-secret")["statusCode"], 401)
        self.assertEqual(rpc("x", method="ping")["statusCode"], 200)

    def test_rest_api_v1_events_route_too(self):
        self.assertEqual(rpc("x", method="ping", event_style="v1")["statusCode"], 200)
        self.assertEqual(rpc("x", method="ping", event_style="v1", path="/nope")["statusCode"], 404)
        self.assertEqual(app.handler({"path": "/discord", "httpMethod": "GET",
                                      "headers": {"x-api-key": "dc-secret"}})["statusCode"], 405)

    def test_tools_list_annotations(self):
        out = json.loads(rpc("x", method="tools/list")["body"])["result"]["tools"]
        by = {t["name"]: t["annotations"] for t in out}
        self.assertEqual(set(by), {"list_channels", "read_messages", "post_message", "edit_message",
                                   "delete_message", "pin_message", "unpin_message"})
        self.assertTrue(by["read_messages"]["readOnlyHint"])
        self.assertTrue(by["delete_message"]["destructiveHint"])
        self.assertFalse(by["post_message"]["destructiveHint"])

    def test_edit_and_delete_refuse_others_messages(self):
        for name, extra in (("edit_message", {"content": "x"}), ("delete_message", {})):
            err, txt = result(rpc(name, {"channel_id": "1", "message_id": "theirs", **extra}))
            self.assertTrue(err)
            self.assertIn("not posted by the bot", txt)
        self.assertFalse([c for c in self.fake.calls if c[0] in ("PATCH", "DELETE")])

    def test_edit_and_delete_own_messages(self):
        err, _ = result(rpc("edit_message", {"channel_id": "1", "message_id": "mine", "content": "new"}))
        self.assertFalse(err)
        err, _ = result(rpc("delete_message", {"channel_id": "1", "message_id": "mine"}))
        self.assertFalse(err)
        methods = [c[0] for c in self.fake.calls]
        self.assertIn("PATCH", methods)
        self.assertIn("DELETE", methods)

    def test_read_marks_bot_messages_and_clamps_limit(self):
        err, txt = result(rpc("read_messages", {"channel_id": "1", "limit": 5000}))
        self.assertFalse(err)
        flags = {m["id"]: m["is_bot_message"] for m in json.loads(txt)["messages"]}
        self.assertEqual(flags, {"mine": True, "theirs": False})
        read = [c for c in self.fake.calls if c[1] == "/channels/1/messages"][0]
        self.assertEqual(read[3]["limit"], 100)

    def test_post_reply_and_pin(self):
        err, _ = result(rpc("post_message", {"channel_id": "1", "content": "hi", "reply_to_message_id": "theirs"}))
        self.assertFalse(err)
        post = [c for c in self.fake.calls if c[0] == "POST"][0]
        self.assertEqual(post[2]["message_reference"], {"message_id": "theirs"})
        self.assertFalse(result(rpc("pin_message", {"channel_id": "1", "message_id": "theirs"}))[0])

    def test_missing_and_bad_arguments(self):
        out = json.loads(rpc("post_message", {})["body"])
        self.assertEqual(out["error"]["code"], -32602)
        err, txt = result(rpc("read_messages", {"channel_id": "1", "limit": "lots"}))
        self.assertTrue(err)
        self.assertIn("Bad arguments", txt)

    def test_discord_error_is_reported_without_token(self):
        def boom(*a, **k):
            raise mcp_core.ToolError("Discord API 403: Missing Permissions")
        with mock.patch.object(discord_notes, "discord", boom):
            err, txt = result(rpc("list_channels"))
        self.assertTrue(err)
        self.assertNotIn("fake-bot-token", txt)


if __name__ == "__main__":
    unittest.main()
