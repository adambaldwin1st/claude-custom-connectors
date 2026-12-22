"""
Discord notes connector: lets Claude read and post in a personal Discord notes/lists
server through a Discord bot. Mounted at /discord by app.py.

Ownership convention: a bot can only edit and delete ITS OWN messages. That is enforced
here (require_own_message), not just by Discord, so a bug or a prompt cannot widen it.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from mcp_core import ToolError, get_secret

DISCORD_API = os.environ.get("DISCORD_API_URL", "https://discord.com/api/v10").rstrip("/")
USER_AGENT = "DiscordBot (https://github.com/adambaldwin1st/claude-custom-connectors, 1.0.0)"
BOT_TOKEN_PARAM = os.environ.get("DISCORD_BOT_TOKEN_PARAM", "")
SECRET_PARAM = os.environ.get("DISCORD_SHARED_SECRET_PARAM", "")

SERVER_INFO = {"name": "discord-notes", "version": "1.0.0"}

_bot_user_id = None


def shared_secret():
    return get_secret("DISCORD_SHARED_SECRET", SECRET_PARAM)


def _bot_token():
    return get_secret("DISCORD_BOT_TOKEN", BOT_TOKEN_PARAM)


# ---------------------------------------------------------------- discord
def discord(method, path, body=None, query=None):
    url = DISCORD_API + path
    if query:
        qs = urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        if qs:
            url += "?" + qs
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bot " + _bot_token())
    req.add_header("User-Agent", USER_AGENT)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        raise ToolError(f"Discord API {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise ToolError(f"Discord API unreachable: {e.reason}") from None


def bot_user_id():
    global _bot_user_id
    if _bot_user_id is None:
        _bot_user_id = discord("GET", "/users/@me")["id"]
    return _bot_user_id


def require_own_message(channel_id, message_id):
    msg = discord("GET", f"/channels/{channel_id}/messages/{message_id}")
    if msg["author"]["id"] != bot_user_id():
        raise ToolError(
            "That message was not posted by the bot, so it cannot be changed. "
            "Post a new message (or re-post the content) so the bot owns it."
        )
    return msg


def slim_message(m):
    out = {
        "id": m["id"],
        "author": m["author"].get("global_name") or m["author"]["username"],
        "author_id": m["author"]["id"],
        "is_bot_message": m["author"]["id"] == bot_user_id(),
        "content": m.get("content", ""),
        "timestamp": m["timestamp"],
        "pinned": m.get("pinned", False),
    }
    if m.get("edited_timestamp"):
        out["edited_timestamp"] = m["edited_timestamp"]
    if m.get("attachments"):
        out["attachments"] = [a["url"] for a in m["attachments"]]
    return out


def _json(obj):
    return json.dumps(obj, indent=2)


# ---------------------------------------------------------------- tools
def tool_list_channels(args):
    guild_id = args.get("guild_id")
    if not guild_id:
        guilds = discord("GET", "/users/@me/guilds")
        if len(guilds) != 1:
            return _json({"guilds": [{"id": g["id"], "name": g["name"]} for g in guilds],
                          "note": "Multiple (or no) guilds; pass guild_id to list channels."})
        guild_id = guilds[0]["id"]
    kinds = {0: "text", 2: "voice", 4: "category", 5: "announcement", 13: "stage",
             15: "forum", 16: "media"}
    channels = discord("GET", f"/guilds/{guild_id}/channels")
    return _json({"guild_id": guild_id, "channels": [
        {"id": c["id"], "name": c["name"], "type": kinds.get(c["type"], str(c["type"])),
         "parent_id": c.get("parent_id"), "topic": c.get("topic")}
        for c in sorted(channels, key=lambda c: (c.get("position", 0), c["name"]))
    ]})


def tool_read_messages(args):
    limit = max(1, min(int(args.get("limit", 25)), 100))
    msgs = discord("GET", f"/channels/{args['channel_id']}/messages",
                   query={"limit": limit, "before": args.get("before"), "after": args.get("after")})
    return _json({"messages": [slim_message(m) for m in msgs]})  # newest first


def tool_post_message(args):
    body = {"content": args["content"]}
    if args.get("reply_to_message_id"):
        body["message_reference"] = {"message_id": args["reply_to_message_id"]}
    m = discord("POST", f"/channels/{args['channel_id']}/messages", body)
    return _json({"posted": slim_message(m)})


def tool_edit_message(args):
    require_own_message(args["channel_id"], args["message_id"])
    m = discord("PATCH", f"/channels/{args['channel_id']}/messages/{args['message_id']}",
                {"content": args["content"]})
    return _json({"edited": slim_message(m)})


def tool_delete_message(args):
    require_own_message(args["channel_id"], args["message_id"])
    discord("DELETE", f"/channels/{args['channel_id']}/messages/{args['message_id']}")
    return _json({"deleted": args["message_id"]})


def tool_pin_message(args):
    # Works on any message, not just the bot's; needs the bot's Manage Messages permission.
    discord("PUT", f"/channels/{args['channel_id']}/pins/{args['message_id']}")
    return _json({"pinned": args["message_id"]})


def tool_unpin_message(args):
    discord("DELETE", f"/channels/{args['channel_id']}/pins/{args['message_id']}")
    return _json({"unpinned": args["message_id"]})


def _schema(props, required):
    return {"type": "object", "properties": props, "required": required}


_CH = {"type": "string", "description": "Discord channel ID"}
_MSG = {"type": "string", "description": "Discord message ID"}
_CONTENT = {"type": "string", "maxLength": 2000}
_DESTRUCTIVE = {"destructiveHint": True}
_IDEMPOTENT = {"idempotentHint": True}

# name -> (function, description, schema, read_only, extra_annotations)
TOOLS = {
    "list_channels": (
        tool_list_channels,
        "List channels in the Discord server. Omit guild_id if the bot is in only one server.",
        _schema({"guild_id": {"type": "string"}}, []), True),
    "read_messages": (
        tool_read_messages,
        "Read recent messages in a channel, newest first. Use `before`/`after` (message IDs) to page. "
        "Messages with is_bot_message=true can be edited.",
        _schema({"channel_id": _CH,
                 "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
                 "before": _MSG, "after": _MSG}, ["channel_id"]), True),
    "post_message": (
        tool_post_message,
        "Post a new message as the bot. The bot owns what it posts and can edit it later.",
        _schema({"channel_id": _CH, "content": _CONTENT, "reply_to_message_id": _MSG},
                ["channel_id", "content"]), False),
    "edit_message": (
        tool_edit_message,
        "Replace the content of a message the bot previously posted. Fails for messages authored by anyone else.",
        _schema({"channel_id": _CH, "message_id": _MSG, "content": _CONTENT},
                ["channel_id", "message_id", "content"]), False, {**_DESTRUCTIVE, **_IDEMPOTENT}),
    "delete_message": (
        tool_delete_message,
        "Delete a message the bot posted. Fails for messages authored by anyone else.",
        _schema({"channel_id": _CH, "message_id": _MSG}, ["channel_id", "message_id"]), False, _DESTRUCTIVE),
    "pin_message": (
        tool_pin_message,
        "Pin a message in its channel.",
        _schema({"channel_id": _CH, "message_id": _MSG}, ["channel_id", "message_id"]), False, _IDEMPOTENT),
    "unpin_message": (
        tool_unpin_message,
        "Unpin a message in its channel.",
        _schema({"channel_id": _CH, "message_id": _MSG}, ["channel_id", "message_id"]), False, _IDEMPOTENT),
}
