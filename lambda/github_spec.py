"""
GitHub spec-branch connector: tools that let Claude chat read and write a dedicated
"spec" branch of a few GitHub repos. Mounted at /github by app.py.

Safety model, enforced HERE (not only by the token):
  * only repos in ALLOWED_REPOS
  * writes go to exactly one branch (WRITE_BRANCH), never a parameter, never the default branch
  * writes only under WRITE_PATH_PREFIXES (default docs/), text extensions only, size capped
  * no delete, no force-push, no merge, no PR tools
  * every request must carry this connector's own shared secret (checked in mcp_core)
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

GITHUB_API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
ALLOWED_REPOS = [r.strip().lower() for r in os.environ.get("ALLOWED_REPOS", "").split(",") if r.strip()]
WRITE_BRANCH = os.environ.get("WRITE_BRANCH", "spec").strip()
WRITE_PREFIXES = tuple(p.strip() for p in os.environ.get("WRITE_PATH_PREFIXES", "docs/").split(",") if p.strip())
ALLOWED_EXTS = (".md", ".txt", ".json", ".yml", ".yaml", ".sql")
MAX_WRITE_BYTES = int(os.environ.get("MAX_WRITE_BYTES", "200000"))
TOKEN_PARAM = os.environ.get("GITHUB_TOKEN_PARAM", "")
SECRET_PARAM = os.environ.get("GITHUB_SHARED_SECRET_PARAM", "")

SERVER_INFO = {"name": "github-spec-branch", "version": "1.0.0"}

from mcp_core import ToolError, get_secret  # noqa: E402


def shared_secret():
    return get_secret("GITHUB_SHARED_SECRET", SECRET_PARAM)


def _github_token():
    return get_secret("GITHUB_TOKEN", TOKEN_PARAM)


# ---------------------------------------------------------------- GitHub
def gh(method, path, body=None):
    """Returns (status, parsed_json). 404 is returned, other errors raise ToolError."""
    url = GITHUB_API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + _github_token(),
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "fpl-ultimate-spec-connector",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        if e.code == 404:
            return 404, payload
        msg = payload.get("message", "") if isinstance(payload, dict) else ""
        if e.code in (401, 403):
            raise ToolError("GitHub rejected the token (HTTP %d). %s Check the token's repo access and Contents permission."
                            % (e.code, msg))
        if e.code in (409, 422):
            raise ToolError("GitHub refused the change (HTTP %d): %s" % (e.code, msg))
        raise ToolError("GitHub error HTTP %d: %s" % (e.code, msg))
    except urllib.error.URLError as e:
        raise ToolError("could not reach GitHub: %s" % e.reason)


# ---------------------------------------------------------------- validation
def check_repo(repo):
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ToolError("repo must look like owner/name")
    if repo.lower() not in ALLOWED_REPOS:
        raise ToolError("repo %r is not allowed. Allowed: %s" % (repo, ", ".join(ALLOWED_REPOS) or "(none)"))
    return repo


def check_read_path(path):
    if path in ("", "/", "."):
        return ""
    if not isinstance(path, str) or len(path) > 200 or path.startswith("/") or "\\" in path:
        raise ToolError("invalid path")
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.lower() == ".git" for p in parts):
        raise ToolError("invalid path")
    return path


def check_write_path(path):
    path = check_read_path(path)
    if not path or not path.startswith(WRITE_PREFIXES):
        raise ToolError("writes are only allowed under: %s" % ", ".join(WRITE_PREFIXES))
    if not path.lower().endswith(ALLOWED_EXTS):
        raise ToolError("only these file types can be written: %s" % ", ".join(ALLOWED_EXTS))
    return path


def check_ref(ref):
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", ref) or ".." in ref:
        raise ToolError("invalid ref")
    return ref


def q(path):
    return urllib.parse.quote(path, safe="/")


def default_branch(repo):
    status, info = gh("GET", "/repos/%s" % repo)
    if status == 404:
        raise ToolError("repo not found, or the token cannot see it: %s" % repo)
    return info["default_branch"]


def ensure_write_branch(repo):
    """Create WRITE_BRANCH from the default branch if it does not exist. Returns True if created."""
    base = default_branch(repo)
    if WRITE_BRANCH == base:
        raise ToolError("refusing to write: WRITE_BRANCH equals the default branch (%s)" % base)
    status, _ = gh("GET", "/repos/%s/git/ref/heads/%s" % (repo, q(WRITE_BRANCH)))
    if status == 200:
        return False
    status, ref = gh("GET", "/repos/%s/git/ref/heads/%s" % (repo, q(base)))
    if status != 200:
        raise ToolError("could not find the default branch %s" % base)
    gh("POST", "/repos/%s/git/refs" % repo, {"ref": "refs/heads/" + WRITE_BRANCH, "sha": ref["object"]["sha"]})
    return True


def get_file(repo, path, ref):
    status, info = gh("GET", "/repos/%s/contents/%s?ref=%s" % (repo, q(path), urllib.parse.quote(ref, safe="")))
    return status, info


# ---------------------------------------------------------------- tools
def tool_config(args):
    return json.dumps({
        "allowed_repos": ALLOWED_REPOS,
        "write_branch": WRITE_BRANCH,
        "write_path_prefixes": list(WRITE_PREFIXES),
        "writable_extensions": list(ALLOWED_EXTS),
        "max_write_bytes": MAX_WRITE_BYTES,
        "note": "Writes only ever go to the write branch. Reads default to the write branch; pass ref to read another branch.",
    }, indent=2)


def tool_list_files(args):
    repo = check_repo(args.get("repo"))
    path = check_read_path(args.get("path", "docs"))
    ref = check_ref(args.get("ref") or WRITE_BRANCH)
    status, info = get_file(repo, path, ref)
    if status == 404:
        raise ToolError("not found: %s on %s (the branch or folder may not exist yet)" % (path or "/", ref))
    if isinstance(info, dict):
        raise ToolError("%s is a file, not a folder; use read_file" % path)
    return json.dumps([{"name": i["name"], "path": i["path"], "type": i["type"], "size": i.get("size")} for i in info], indent=2)


def tool_read_file(args):
    repo = check_repo(args.get("repo"))
    path = check_read_path(args.get("path"))
    if not path:
        raise ToolError("path is required")
    ref = check_ref(args.get("ref") or WRITE_BRANCH)
    status, info = get_file(repo, path, ref)
    if status == 404:
        raise ToolError("not found: %s on %s (the branch or file may not exist yet)" % (path, ref))
    if isinstance(info, list):
        raise ToolError("%s is a folder; use list_files" % path)
    if info.get("encoding") != "base64" or ("content" not in info):
        raise ToolError("file is too large or not readable through this tool (limit about 1 MB)")
    text = base64.b64decode(info["content"]).decode("utf-8", errors="replace")
    return "ref: %s\nsha: %s\n---\n%s" % (ref, info["sha"], text)


def tool_write_file(args):
    repo = check_repo(args.get("repo"))
    path = check_write_path(args.get("path"))
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("content must be a string")
    raw = content.encode("utf-8")
    if len(raw) > MAX_WRITE_BYTES:
        raise ToolError("content is %d bytes; limit is %d" % (len(raw), MAX_WRITE_BYTES))
    message = (args.get("message") or "update spec").strip().splitlines()[0][:200]
    if not re.match(r"^(docs|chore)(\(.+\))?!?:", message):
        message = "docs: " + message
    created = ensure_write_branch(repo)
    status, existing = get_file(repo, path, WRITE_BRANCH)
    body = {"message": message, "content": base64.b64encode(raw).decode(), "branch": WRITE_BRANCH}
    if status == 200 and isinstance(existing, dict):
        if base64.b64decode(existing.get("content", "")) == raw:
            return "No change: %s on %s already has exactly this content." % (path, WRITE_BRANCH)
        body["sha"] = existing["sha"]
    elif status != 404:
        raise ToolError("%s is not a file" % path)
    _, result = gh("PUT", "/repos/%s/contents/%s" % (repo, q(path)), body)
    commit = result.get("commit", {})
    return "Committed %s to branch %s%s.\ncommit: %s\n%s" % (
        path, WRITE_BRANCH, " (branch created from the default branch)" if created else "",
        commit.get("sha", "?"), commit.get("html_url", ""))


def tool_compare(args):
    repo = check_repo(args.get("repo"))
    base = default_branch(repo)
    status, cmp_ = gh("GET", "/repos/%s/compare/%s...%s" % (repo, urllib.parse.quote(base, safe=""), urllib.parse.quote(WRITE_BRANCH, safe="")))
    if status == 404:
        return "Branch %s does not exist yet in %s. The first write_file will create it from %s." % (WRITE_BRANCH, repo, base)
    files = [{"file": f["filename"], "status": f["status"]} for f in cmp_.get("files", [])][:50]
    return json.dumps({
        "default_branch": base, "spec_branch": WRITE_BRANCH, "status": cmp_.get("status"),
        "spec_ahead_of_default_by": cmp_.get("ahead_by"), "spec_behind_default_by": cmp_.get("behind_by"),
        "files_changed_vs_default": files,
    }, indent=2)


REPO_PROP = {"type": "string", "description": "owner/name, one of the allowed repos"}
TOOLS = {
    "get_config": (tool_config, "Show which repos, branch and folders this connector can use.",
                   {"type": "object", "properties": {}}, True),
    "list_files": (tool_list_files, "List a folder in a repo on the spec branch (or another ref).",
                   {"type": "object", "properties": {"repo": REPO_PROP, "path": {"type": "string", "description": "folder, default docs"},
                                                     "ref": {"type": "string", "description": "branch, default is the spec branch"}},
                    "required": ["repo"]}, True),
    "read_file": (tool_read_file, "Read a text file from a repo. Defaults to the spec branch; pass ref=main to read main.",
                  {"type": "object", "properties": {"repo": REPO_PROP, "path": {"type": "string"}, "ref": {"type": "string"}},
                   "required": ["repo", "path"]}, True),
    "write_file": (tool_write_file, "Create or replace a text file on the spec branch only (creates the branch from main if missing). "
                                    "Restricted to docs/. Replaces the whole file, so read it first and send the complete updated content.",
                   {"type": "object", "properties": {"repo": REPO_PROP, "path": {"type": "string", "description": "e.g. docs/SPEC.md"},
                                                     "content": {"type": "string", "description": "complete new file content"},
                                                     "message": {"type": "string", "description": "commit message, auto-prefixed with 'docs: '"}},
                    "required": ["repo", "path", "content"]}, False),
    "compare_with_default": (tool_compare, "Show how far the spec branch is ahead of or behind the default branch, and which files differ.",
                             {"type": "object", "properties": {"repo": REPO_PROP}, "required": ["repo"]}, True),
}


