"""
Shared MCP plumbing (JSON-RPC over Streamable HTTP, JSON responses) used by every connector.
A connector is a module exposing:  TOOLS (dict), SERVER_INFO (dict), shared_secret() -> str
TOOLS maps name -> (function(args) -> str, description, json_schema, read_only_bool[, extra_annotations_dict])
"""
import base64
import hmac
import json
import os
import time

SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
_cache = {}  # param name -> (expires_at, value)


class ToolError(Exception):
    """An error whose message is safe to show to the model/user."""


def get_secret(env_name, param_name):
    """env var override is for local tests only; Terraform never sets it. Otherwise SSM, cached 5 min."""
    direct = os.environ.get(env_name)
    if direct:
        return direct
    hit = _cache.get(param_name)
    if hit and hit[0] > time.time():
        return hit[1]
    if not param_name:
        raise ToolError("server is not configured (missing parameter name)")
    import boto3  # imported lazily so local tests do not need it
    value = boto3.client("ssm").get_parameter(Name=param_name, WithDecryption=True)["Parameter"]["Value"]
    _cache[param_name] = (time.time() + 300, value)
    return value


def tools_list(tools):
    out = []
    for name, (_, desc, schema, read_only, *extra) in tools.items():
        annotations = {"readOnlyHint": read_only, "destructiveHint": False, "openWorldHint": True}
        annotations.update(extra[0] if extra else {})
        out.append({"name": name, "description": desc, "inputSchema": schema, "annotations": annotations})
    return out


def handle_rpc(msg, connector):
    """Returns a JSON-RPC response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if mid is None:  # notification
        return None
    try:
        if method == "initialize":
            wanted = params.get("protocolVersion")
            version = wanted if wanted in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            result = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": connector.SERVER_INFO}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools_list(connector.TOOLS)}
        elif method == "tools/call":
            name = params.get("name")
            if name not in connector.TOOLS:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
            args = params.get("arguments") or {}
            missing = [k for k in connector.TOOLS[name][2].get("required", []) if k not in args]
            if missing:
                return {"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32602, "message": "missing required argument(s): " + ", ".join(missing)}}
            try:
                text = connector.TOOLS[name][0](args)
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            except ToolError as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            except (ValueError, TypeError) as e:
                result = {"content": [{"type": "text", "text": f"Bad arguments: {e}"}], "isError": True}
            except Exception:  # never leak internals or secrets
                print("unexpected error in tool", name)
                result = {"content": [{"type": "text", "text": "unexpected server error"}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    except Exception:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": "internal error"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def resp(status, body=None):
    return {"statusCode": status, "headers": {"content-type": "application/json"},
            "body": json.dumps(body) if body is not None else ""}


def authorized(headers, connector):
    supplied = headers.get("x-api-key", "")
    if not supplied:
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
    if not supplied:
        return False
    try:
        return hmac.compare_digest(supplied.encode(), connector.shared_secret().encode())
    except Exception:
        return False


def serve(event, connector):
    """Handle one HTTP request for one connector (path routing happens in app.py)."""
    # Function URL / HTTP API (v2) events carry requestContext.http.method; REST API (v1) carries httpMethod.
    method = (event.get("httpMethod") or event.get("requestContext", {}).get("http", {}).get("method")
              or "POST").upper()
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if not authorized(headers, connector):
        return resp(401, {"error": "unauthorized"})
    if method != "POST":
        return {"statusCode": 405, "headers": {"allow": "POST"}, "body": ""}
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", errors="replace")
    try:
        payload = json.loads(raw)
    except ValueError:
        return resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
    if isinstance(payload, list):
        replies = [r for r in (handle_rpc(m, connector) for m in payload if isinstance(m, dict)) if r is not None]
        return resp(200, replies) if replies else resp(202)
    if not isinstance(payload, dict):
        return resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})
    reply = handle_rpc(payload, connector)
    return resp(200, reply) if reply is not None else resp(202)
