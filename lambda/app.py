"""
One Lambda, many Claude connectors. Each connector is mounted on its own path of the
Function URL and has its own tools and its own shared secret:

    https://<id>.lambda-url.<region>.on.aws/github   ->  github_spec

To add a connector: write a module with TOOLS, SERVER_INFO, shared_secret() (see mcp_core.py),
import it here, add one line to CONNECTORS, and add its secret parameters in terraform/main.tf.
"""
import github_spec
import mcp_core

CONNECTORS = {
    "/github": github_spec,
    # "/discord": discord_notes,   # migrate the existing Discord connector here when ready
}


def handler(event, context=None):
    path = (event.get("rawPath") or "/").rstrip("/") or "/"
    connector = CONNECTORS.get(path)
    if connector is None:
        return mcp_core.resp(404, {"error": "not found"})
    return mcp_core.serve(event, connector)
