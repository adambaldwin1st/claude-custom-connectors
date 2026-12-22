"""
One Lambda, many Claude connectors. Each connector is mounted on its own path of the
API Gateway URL and has its own tools and its own shared secret:

    https://<id>.execute-api.<region>.amazonaws.com/prod/github    ->  github_spec
    https://<id>.execute-api.<region>.amazonaws.com/prod/discord   ->  discord_notes

To add a connector: write a module with TOOLS, SERVER_INFO, shared_secret() (see mcp_core.py),
import it here, add one line to CONNECTORS, and add its secret parameters in terraform/main.tf.
"""
import discord_notes
import github_spec
import mcp_core

CONNECTORS = {
    "/github": github_spec,
    "/discord": discord_notes,
}


def handler(event, context=None):
    # rawPath: Function URL / HTTP API (v2). path: REST API (v1), which already excludes the stage name.
    path = (event.get("rawPath") or event.get("path") or "/").rstrip("/") or "/"
    connector = CONNECTORS.get(path)
    if connector is None:
        return mcp_core.resp(404, {"error": "not found"})
    return mcp_core.serve(event, connector)
