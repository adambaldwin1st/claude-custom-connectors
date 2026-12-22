# Claude connectors (one Lambda, many connectors)

One small AWS Lambda hosts all your custom Claude connectors as remote MCP servers. Each connector has its **own path, tools and secret**, and is added to claude.ai as its **own connector**. Today there is one:

| Path | Connector | What it does |
|---|---|---|
| `/github` | GitHub spec branch | Claude chat **reads** your repos and **writes only to a `spec` branch under `docs/`**. Claude Code reads the same branch. Main is never touched. |
| `/discord` | *(not migrated yet)* | Planned: move the existing Discord connector here. |

Why one Lambda: one deploy, one Terraform state, one set of logs, and back-and-forth chat traffic keeps a single warm instance instead of several cold ones. Trade-off to know: the Lambda's role can read every connector's secrets, and one bad deploy affects all of them. Per-connector secrets and path routing keep them logically separate, not isolated.

Layout: `lambda/app.py` (path router), `lambda/mcp_core.py` (shared MCP plumbing, auth, secrets), `lambda/github_spec.py` (the GitHub tools), `terraform/`.

### Adding another connector (e.g. Discord)
1. New module `lambda/discord_notes.py` exposing `TOOLS`, `SERVER_INFO`, `shared_secret()` (copy the shape of `github_spec.py`; use `mcp_core.get_secret`).
2. In `lambda/app.py`: import it and add `"/discord": discord_notes` to `CONNECTORS`.
3. In `terraform/main.tf`: add its secret slots to `local.secret_params` and its env vars (parameter names) to the function's `environment`; add its URL to `outputs.tf`.
4. Add tests, deploy, fill in secrets, add the connector in claude.ai with its own URL and secret.

## The handoff (how we use it)
1. The **`spec` branch** holds the source of truth: `docs/SPEC.md`.
2. When a Claude chat concludes with decisions, Claude reads `docs/SPEC.md` from `spec`, applies the changes, and writes the full updated file back to `spec` (in both repos, so each Claude Code session sees it locally).
3. Claude Code's first step in every session: read the spec from `origin/spec` (rule in `CLAUDE.md`, below).
4. Whenever you merge work to `main`, also merge `spec` into `main` (`git fetch && git merge origin/spec`) so main's copy catches up. Until then main's copy may be stale; **`spec` wins**.
5. Edits are a handoff, never simultaneous: chat edits the spec between Claude Code sessions. If Claude Code needs a decision changed, it tells you, and the chat updates the spec.

## What the connector can and cannot do
GitHub connector tools: `get_config`, `list_files`, `read_file`, `write_file`, `compare_with_default`.

- Only repos in `ALLOWED_REPOS`.
- `write_file` always targets `WRITE_BRANCH` (not a parameter, so a prompt cannot redirect it). It refuses to run if that branch is a repo's default branch. It creates the branch from the default branch if missing.
- Writes only under `docs/`, only `.md .txt .json .yml .yaml .sql`, max 200 KB, no `..`, no `.git`.
- No delete, no merge, no PR, no force-push. Unchanged content produces no commit. Commit messages are prefixed `docs:` (so release-please ignores them).
- Every request needs **that connector's own** shared secret (`x-api-key` or `Authorization: Bearer`). Wrong or missing gives 401, and a secret from one connector is rejected by the others. Unknown paths give 404.
- All of the above is checked in `lambda/github_spec.py` / `lambda/mcp_core.py` and covered by `lambda/test_app.py` (`cd lambda && python3 -m unittest test_app -v`; mutation-checked: weakening the path, branch, auth or secret-isolation guard makes a test fail).

**What the code cannot guard:** the GitHub token itself. A fine-grained token with Contents read/write can technically write any branch of the repos you give it. If it leaked, the server's rules would not protect you. Mitigations: scope it to just these repos, short expiry (90 days), rotate (below), and where available turn on branch protection/rulesets for `main`. **Check your plan:** branch protection on private repos may need a paid GitHub plan. If your repos are private on the free plan, assume the token's reach is "all branches of these two repos".

## Setup (order of operations)
Everything below works from a browser plus a terminal with AWS access. No GitHub credentials on your work machine.

1. **GitHub token** (browser, GitHub → Settings → Developer settings → Fine-grained tokens). Resource owner: you. Repositories: *Only select repositories* → the two repos. Permissions: **Contents: Read and write**, nothing else (Metadata read is automatic). Expiry 90 days. Copy it once; do not paste it into chat.
2. **State bucket** (once per AWS account; skip if you already have one from the Discord connector and just pick a new `key`):
   ```
   aws s3api create-bucket --bucket YOUR-UNIQUE-TFSTATE-BUCKET --region us-east-1
   aws s3api put-bucket-versioning --bucket YOUR-UNIQUE-TFSTATE-BUCKET --versioning-configuration Status=Enabled
   aws s3api put-bucket-encryption --bucket YOUR-UNIQUE-TFSTATE-BUCKET --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
   aws s3api put-public-access-block --bucket YOUR-UNIQUE-TFSTATE-BUCKET --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
   ```
   (Outside us-east-1, add `--create-bucket-configuration LocationConstraint=<region>` to the first command.)
3. **Deploy:**
   ```
   cd terraform
   cp backend.hcl.example backend.hcl   # edit bucket name
   terraform init -backend-config=backend.hcl
   terraform plan
   terraform apply
   ```
   Note the `connector_urls` output (the GitHub one ends in `/github`).
4. **Put the secrets in** (once; Terraform created placeholder slots and ignores later changes):
   ```
   aws ssm put-parameter --overwrite --type SecureString --name /claude-connectors/github/token         --value 'PASTE_GITHUB_TOKEN'
   aws ssm put-parameter --overwrite --type SecureString --name /claude-connectors/github/shared-secret --value "$(openssl rand -hex 32)"
   aws ssm get-parameter --with-decryption --name /claude-connectors/github/shared-secret --query Parameter.Value --output text
   ```
   The last command prints the shared secret so you can paste it into claude.ai in step 5. The Lambda caches secrets for 5 minutes.
5. **Add to claude.ai:** Settings → Connectors → Add custom connector. Name `GitHub spec`, URL = the `connector_urls.github` output. For authentication, use the option that sends a static header or API key, with the shared secret. **I have not confirmed which auth options your account's form offers** (same open question as the Discord connector). If the form only offers OAuth, this server needs an OAuth layer added, which is not built.
6. **One-time `CLAUDE.md` edit** on `main` of each repo, via the GitHub website (snippet below).
7. **Smoke test in chat:** ask Claude to run `get_config`, then `compare_with_default` for each repo, then write `docs/SPEC.md` from the Project's `claude/SPEC.md`. That write creates the `spec` branch, so no manual upload is needed.

If Terraform rejects `invoked_via_function_url`, run `terraform init -upgrade`; if it is still rejected, delete that resource from `main.tf` and run:
```
aws lambda add-permission --function-name claude-connectors --statement-id AllowPublicInvokeViaFunctionUrl \
  --action lambda:InvokeFunction --principal '*' --invoked-via-function-url
```

## `CLAUDE.md` snippet (add to both repos on main)
```
## Spec handoff (read first)
The source of truth for architecture and product decisions is `docs/SPEC.md` on the `spec` branch, not on main.
At the start of every session, before planning or coding:
  git fetch origin spec && git show origin/spec:docs/SPEC.md
Read it fully. If it conflicts with main or any other doc, the spec branch wins.
Do not edit the spec on main. If a decision needs to change, tell Adam; the spec is updated from Claude chat.
When Adam merges work into main, also run: git fetch origin spec && git merge origin/spec (docs only) so main catches up.
```

## Text for the Claude Project's custom instructions
```
When a conversation produces or changes a decision, before ending: use the GitHub spec connector to read docs/SPEC.md from the spec branch in the fpl-ultimate-api repo, apply the changes, and write the full updated file back with write_file. Write the same file to fpl-ultimate-frontend. Tell me which decisions changed. Treat the spec branch as the source of truth; if it differs from the Project's claude/SPEC.md, the spec branch wins.
```

## Operating notes
- **Rotate the GitHub token:** create a new fine-grained token, `put-parameter --overwrite` it (step 4), delete the old one on GitHub. **Rotate the shared secret:** overwrite it, then update the connector in claude.ai.
- **Cost:** a handful of requests a day is effectively free (Lambda, a few SSM reads, CloudWatch logs). Check current AWS pricing for your account.
- **Optional hardening:** if you can allowlist Anthropic's outbound IPs, put them in front (WAF or API Gateway; Function URLs do not support IP rules directly). I have not looked up the current ranges. The shared secret is the main control.
- **Logs:** CloudWatch group `/aws/lambda/claude-connectors`. Tool errors are returned to Claude as messages; unexpected errors are logged without secrets.

## Not verified
- Terraform was **not** run (not installable in the build workspace). Files passed a bracket/quote sanity check only. Run `terraform validate` first.
- `archive_file` with `source_dir` + `excludes` is used to skip the tests; confirm the zip contains `app.py`, `mcp_core.py`, `github_spec.py` and no `test_app.py` (`unzip -l terraform/build/lambda.zip`).
- The Lambda was tested against a fake GitHub that mimics the Contents/Refs/Compare APIs, not the real GitHub.
- MCP behaviour was tested against the protocol shape (initialize, tools/list, tools/call, notifications), not against claude.ai itself.
- Whether claude.ai's custom connector form accepts a static header or API key for your account.
