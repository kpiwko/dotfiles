# OpenCode Sandbox (OpenShell)

Disposable OpenCode sandbox on the pinned OpenShell 0.1.8 gateway: inference through AgentGateway (`:4000` REST, `:4001` MCP), OTEL traces into MLflow experiment 23, and deny-by-default egress via `sandbox-policy.yaml`; read-only forge access is via opt-in providers (`providers/github-ro.yaml`, `providers/gitlab-ro.yaml`). Creating or deleting a sandbox is an explicit operator action; nothing here is applied by `deploy.sh`.

| CLI / File | Purpose |
| --- | --- |
| `sandbox-create` (`~/.local/bin/sandbox-create`) | Create sandbox from digest-pinned image, upload config, verify binaries |
| `sandbox-sync` (`~/.local/bin/sandbox-sync`) | Host worktree ↔ `/sandbox/work/<slot>` via `git bundle` |
| `zos` (`~/.local/bin/zos`) | Zellij launcher for sandbox + host tabs |
| `sandbox-policy.yaml` | Deny-by-default egress, `landlock.compatibility: hard_requirement`; GitLab/`sandbox-glab` remain host-only per ADR `0003` |
| `opencode.json` | OpenCode config: `agentgateway` + `agentgateway-gemini` providers, OTEL plugin, `tracePropagationProviders` |
| `config/` | `cli.json` (no `service.json`), `AGENTS.md`, `JIRA.md`, `agents/`, `skills/code-quality/SKILL.md`, `jira-config.example.yml` |
| `providers/jira-cloud.yaml` | One-time `jira-cloud` provider profile for Jira CLI |
| `providers/github-ro.yaml` | One-time `github-ro` read-only provider for GitHub CLI (`gh`) |
| `providers/gitlab-ro.yaml` | One-time `gitlab-ro` read-only provider for GitLab CLI (`glab`) |

## Prerequisites

- **`devcluster-k8s` gateway** — reachable at `https://127.0.0.1:17910` (see `../README.md` for deployment). All sandbox commands pin `-g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910`.
- **OpenShell 0.1.8** — `openshell` on `PATH`; override with `OPENSHELL_BIN=/path/to/openshell`.
- **`AGENTGATEWAY_API_KEY`** — exported once, never inlined:
  ```text
  set -a; . ~/.config/k8s/.env; set +a
  ```
  `sandbox-create` passes it only via `--env-from AGENTGATEWAY_API_KEY`.
- **Jira config (optional)** — host `~/.config/.jira/.config.yml` (or `JIRA_CONFIG_FILE` / `--jira-config PATH`) for `--provider jira-cloud`. One-time provider setup:
  ```text
  openshell profile lint providers/jira-cloud.yaml
  openshell profile import -f providers/jira-cloud.yaml --global
  openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 provider create --name jira-cloud --type jira-cloud --from-existing
  ```
  Non-secret host config `~/.config/.jira/.config.yml`; pass `--no-jira` to skip entirely.

## Quickstart

```text
# 1. create sandbox
set -a; . ~/.config/k8s/.env; set +a
sandbox-create

# 2. host worktree + push
sandbox-git start-worktree feat/my-feature
sandbox-sync push opencode-dev

# 3. enter sandbox
zos --here

# 4. pull, sign, publish
sandbox-sync pull --sign opencode-dev
sandbox-sync push --update opencode-dev
sandbox-git publish
```

After `sandbox-git start-worktree`, `cd`/`wt` into the new worktree — the current shell stays in the old directory.

## Creating and Managing Sandboxes

```text
sandbox-create [--name NAME] [--gateway-endpoint URL] [--gateway-name NAME]
               [--stage-dir PATH] [--config PATH] [--config-only]
               [--cpu QTY] [--memory QTY]
               [--jira-provider NAME] [--jira-config PATH] [--no-jira]
               [--github-provider [NAME]] [--gitlab-provider [NAME]] [--gitlab-host HOST]
```

| Flag / Env | Default | Notes |
| --- | --- | --- |
| `--name` | `opencode-dev` | DNS-label `^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$`, max 19 chars |
| `--gateway-endpoint` / `OPENSHELL_GATEWAY_ENDPOINT` | `https://127.0.0.1:17910` | Flag wins over env |
| `--gateway-name` / `OPENSHELL_GATEWAY_NAME` | `devcluster-k8s` | |
| `--stage-dir` / `OPENSHELL_OPENCODE_DIR` | `<repo>/.config/k8s/openshell/opencode` (binary-relative) | Resolves `sandbox-policy.yaml`, `opencode.json`, `config/` |
| `--config` | `opencode.json` next to stage dir | Caller-supplied OpenCode config |
| `--config-only` | off | Skip `config/` uploads; single `opencode.json` only |
| `--cpu` | `1` | |
| `--memory` | `2Gi` | Memory request/limit (default: 2Gi) |
| `--jira-provider` / `OPENSHELL_JIRA_PROVIDER` | `jira-cloud` | |
| `--jira-config` / `JIRA_CONFIG_FILE` | `~/.config/.jira/.config.yml` | `--no-jira` skips provider + config + `jira` check but still uploads `config/JIRA.md` |
| `--github-provider [NAME]` | `github-ro` | Opt-in read-only GitHub provider |
| `--gitlab-provider [NAME]` | `gitlab-ro` | Opt-in read-only GitLab provider (repeatable) |
| `--gitlab-host` | — | `GITLAB_HOST` exported when `--gitlab-provider` is set |

Behavior: validates `AGENTGATEWAY_API_KEY`, policy/config files, `config/` assets, Jira config (with `find_embedded_secret_keys` secret-absence check), and `OPENSHELL_BIN` before any cluster call; refuses existing name via `sandbox get` pre-check; creates from `IMAGE` with `--env HOME=/sandbox --env SHELL=/bin/zsh --env AGENTGATEWAY_BASE_URL --env AGENTGATEWAY_GEMINI_BASE_URL --env AGENTGATEWAY_MCP_BASE_URL --env OPENCODE_OTLP_ENDPOINT --env-from AGENTGATEWAY_API_KEY --provider jira-cloud -- sleep infinity`; uploads in order (`opencode.json`, `cli.json`, `AGENTS.md`, `agents/`, `skills/code-quality`, `JIRA.md`, Jira config) with `--no-git-ignore` as regular files (no symlinks — OpenShell 0.1.8 preserves symlinks verbatim); verifies `/usr/local/bin/opencode` (and `/usr/local/bin/jira` unless `--no-jira`/`--config-only`); prints follow-up `exec`/`stop`/`start`/`delete` hints.

Lifecycle:

```text
openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 sandbox exec -n opencode-dev -- opencode
openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 sandbox stop opencode-dev
openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 sandbox start opencode-dev
openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 sandbox delete opencode-dev
```

Every call sends both `-g devcluster-k8s` (selects the mTLS registration) and `--gateway-endpoint https://127.0.0.1:17910` (targets the live loopback NodePort); omitting them targets the host gateway.

Changing any file under `config/` requires `sandbox delete` + recreate, or manual `sandbox upload --no-git-ignore`.

`zos` launcher: `zos`, `zos --work`, `zos --repo <slot>`, `zos --here`, `zos --fresh`, `zos --print-layout`; auto-starts `Stopped` sandboxes; `Option+1`/`Option+2` (or `Alt+1`/`Alt+2`) switches `⬡ <name>` / `HOST` tabs. Use `--tty` for `tig`/`delta` (`tig` fails without tty).

Config refresh: edit `opencode.json` or `config/` on host, delete and recreate sandbox, or `sandbox upload` the changed file.

## Working with Repositories (`sandbox-sync`)

Host linked worktrees (`~/devel/.worktrees/<rel-repo-path>/<branch-slug>`) remain the isolation and publication layer per ADR `0001`. `sandbox-sync` moves committed branches as standalone repos under `/sandbox/work/<slot>` via `git bundle` over `openshell sandbox upload/download/exec`. Host metadata lives in `~/.local/state/opencode/openshell/sandboxes/<sandbox>.json`, never inside `/sandbox`.

```text
sandbox-sync push opencode-dev                      # auto slot from repo path
sandbox-sync push opencode-dev --dest custom-slot
sandbox-sync pull opencode-dev                      # --ff-only by default
sandbox-sync pull --sign opencode-dev               # host-side SSH signing
sandbox-sync push --update opencode-dev             # sync signed HEAD back
sandbox-sync status opencode-dev [--json]
sandbox-sync list opencode-dev [--json]
sandbox-sync rm opencode-dev --dest <slot> [--force] [--recursive]
sandbox-sync stage-deps opencode-dev [--project-dir DIR] [--ecosystem auto|uv|npm] [--python 3.12] [--extra-index-url URL] [--find-links DIR]
# stage-deps primes /sandbox/.cache/{uv,npm}/<slot> via container; use UV_CACHE_DIR=/sandbox/.cache/uv/<slot> or npm_config_cache=/sandbox/.cache/npm/<slot> offline
# rm --recursive removes nested slots (e.g. workspace/bootstrap/service) under a parent slot
```

Inside `/sandbox`: plain offline `git` only (no `sandbox-git`, no forge creds); `origin/<base>` is a local baseline ref for `git diff origin/<base>...HEAD`. Outside: `sandbox-git start-worktree` and `sandbox-git publish`.

Host-side SSH signing: sandbox sets `commit.gpgsign = false`; `pull --sign` signs via `git rebase --gpg-sign` tracking `last_pulled_sandbox_oid` separately from `last_pulled_oid`. Verify with `gpg.ssh.allowedSignersFile`. After `pull --sign`, run `push --update`.

7-stage outbound verification on every `pull`: regular-file/size cap, single-ref bundle check (`refs/heads/<branch>`), `git bundle verify`, `git fetch` with `fsckObjects` + `core.hooksPath=/dev/null`, ancestry check (`--ff-only`), symlink/`.gitmodules` audit, merge into non-protected branch only.

PVC sizing: `workspaceDefaultStorageSize: 8Gi` on `local-path` (no volume expansion; applies to newly created sandboxes and does not expand existing PVCs); grow by raising value and redeploying for future sandboxes.

## Integrations (Models, MCP, Jira, Telemetry)

**Models:** `opencode.json` defines `agentgateway` (`worker`, `illusionist`, `reviewer`, `supercoder`) + `agentgateway-gemini` (`omnipower`, `architect`, `spade`). 6 sandbox-native agents under `config/agents/` and `code-quality` skill (`config/skills/code-quality/SKILL.md`) are regular files (no symlinks).

**MCP (`:4001`):** AgentGateway-mediated MCP on `agentgateway.ai-dev.svc.cluster.local:4001` with `protocol: mcp`, routes `/mcp/context7`, `/mcp/notebooklm`, `/mcp/workspace`, `allow_all_known_mcp_methods: true`. Zero upstream MCP credentials in `/sandbox` beyond `AGENTGATEWAY_API_KEY` reference; separate from `:4000` REST. Per-agent tool permissions in `config/agents/*.md` (`reviewer`/`worker` deny all MCP; others scoped).

**Jira CLI:** OpenShell `jira-cloud` provider profile — `jira` pinned to `/usr/local/bin/jira`, Basic-auth placeholder rewrite (zero raw `JIRA_API_TOKEN` in `/sandbox`), secret-absence guard via `find_embedded_secret_keys`, per ADR `0004`.

**Forge CLIs (opt-in read-only):** Default OFF — zero GitHub/GitLab egress unless explicitly enabled. `GET`/`HEAD`-only REST enforcement (`api.github.com` for `/usr/local/bin/gh`, `/api/v4/**` for `/usr/local/bin/glab`), zero GraphQL/write methods, zero raw tokens in `/sandbox`. One-time setup: `openshell profile lint providers/<name>.yaml && openshell profile import -f providers/<name>.yaml --global && openshell -g devcluster-k8s --gateway-endpoint https://127.0.0.1:17910 provider create --name <name> --type <name> --from-existing`. Multi-instance GitLab: OpenShell 0.1.8 pins one literal `host:` per provider profile; for additional self-hosted GitLab instances, copy `providers/gitlab-ro.yaml` with a distinct `id:` and `host:`, import/create a provider, and attach with `--gitlab-provider <name> --gitlab-host <host>` (repeatable).

**Telemetry:** Baked-in `/usr/local/share/opencode/plugins/opencode-plugin-otel` (directory under read-only `/usr`, not npm), `OPENCODE_OTLP_ENDPOINT` as collector base URL, plugin appends `POST /v1/traces` to `otel-collector.ai-dev.svc.cluster.local:4318`, MLflow experiment 23, `tracePropagationProviders: ["agentgateway", "agentgateway-gemini"]`.

## Security Posture & Policy

Deny-by-default with `enforcement: enforce`, `landlock.compatibility: hard_requirement` — never `best_effort` (do not relax to `best_effort` to make a run succeed). Binary pinning: `/usr/local/bin/opencode` must equal `sandbox-policy.yaml` `binaries[].path`. Main process `sleep infinity` + `--restart-policy never`.

| Endpoint | Allowed |
| --- | --- |
| `agentgateway.ai-dev.svc.cluster.local:4000` | `POST /v1/chat/completions`, `POST /v1/responses`, `GET /v1/models`, `POST /v1beta/models/{omnipower,architect,spade}:{streamGenerateContent,generateContent}` |
| `agentgateway.ai-dev.svc.cluster.local:4001` | `protocol: mcp` → `/mcp/{context7,notebooklm,workspace}` |
| `otel-collector.ai-dev.svc.cluster.local:4318` | `POST /v1/traces` |

Policy editing:

1. Edit endpoint/rule deliberately with reason comment; no wildcard hosts/CIDRs or `access` presets.
2. Keep `binaries[].path` equal to `sandbox-create` `OPENCODE_BINARY`.
3. Delete and recreate sandbox (`--policy` is create-time only).
4. If image lacks a `filesystem_policy` path, delete that single path — never lower `landlock.compatibility` to `best_effort`.

**Not included:** no mounted host repositories/shared `.git`/`$HOME`; no raw GitHub/GitLab credentials/SSH agent in `/sandbox` (opt-in read-only proxy providers only, never raw tokens); no Dex/OIDC; no Caddy SSH; no workspace persistence beyond disposable `/sandbox`.

## Workload Image & Upgrades

| Property | Value |
| --- | --- |
| Image | `ghcr.io/kpiwko/opencode-sandbox@sha256:b3fb08e87e488267b7fb5602e4d11fd0ae1da9c77f8af211dd81d8ba2bcce80e` |
| Base | Red Hat UBI9, pinned by digest |
| OpenCode | `2.5.1` at `/usr/local/bin/opencode` |
| OTEL plugin | `2.1.0` at `/usr/local/share/opencode/plugins/opencode-plugin-otel` |
| Workdir | `/sandbox` (runtime UID `10001`, not image `USER sandbox` 998) |
| Platforms | `linux/amd64`, `linux/arm64` |
| Extras | `zsh`, `git`, `gh`, `glab`, `tig`, `delta`, `jira` (1.7.0), `make`, `python3.11`, `python3` (3.12), `node` 24 / `npm`, `uv` 0.13.17 (`uvx`), `jq` 1.8.2, `pytest` |

Offline defaults (ADR `0005`): `SANDBOX_ENV` sets `UV_OFFLINE=1`, `UV_PYTHON_DOWNLOADS=never`, `UV_NO_MANAGED_PYTHON=1`, and `PYTEST_WORKERS=2`; toolchains come from `/sandbox/.cache/{wheelhouse,npm}/<slot>/` caches (see ADR `0005`). For larger multi-repo or typecheck workloads, bump to `--cpu 2 --memory 4Gi`.

No automatic fallback — fails closed. If image is unusable, fix digest in `~/.local/bin/sandbox-create` (`IMAGE`) and keep `sandbox-policy.yaml` `binaries[].path` and `opencode.json` plugin path aligned. Image builds from NVIDIA community sandbox base.

## Troubleshooting

- **Every request is denied** → check binary path:
  ```text
  openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox exec -n opencode-dev -- sh -c 'command -v opencode'
  ```
  Compare with `/usr/local/bin/opencode` and `binaries[].path`; fix policy or image.

- **No traces in MLflow experiment 23** → check `opencode.log` for `failed to load plugin` WARN (npm-named plugin blocked by deny-by-default), then verify `POST /v1/traces` is allowed on `otel-collector.ai-dev.svc.cluster.local:4318`.

- **Sandbox suspended / `Stopped`** → main process (`sleep infinity`) exited; `--restart-policy never` leaves crash visible. Inspect log, delete, recreate.

- **Startup aborts naming a Landlock path** → remove only that path from `filesystem_policy`; never set `best_effort`.

- **`sandbox-create: error: sandbox 'opencode-dev' already exists`** → delete or pass `--name`.
- **`sandbox-create: error: AGENTGATEWAY_API_KEY is empty`** → `set -a; . ~/.config/k8s/.env; set +a`.
- **Jira config missing / secret rejected** → check `JIRA_CONFIG_FILE` / `--jira-config`, remove `api_token`/`access_token`/`auth_token`/`token`/`password`/`passwd`/`secret` keys, or use `--no-jira`.

## Known Limitations

- Interactive `zos` attach (`zos` without `--print-layout`) and unused model aliases (`omnipower`, `spade`, `supercoder`) remain live-unverified.
- Single-`trace_id` join blocked upstream (`anomalyco/opencode#49038`); correlated via `mlflow.trace.session`.
- Duplicate-name CLI behavior unverified beyond `sandbox get` pre-check; `sandbox-create` refuses before `sandbox create`.
- Offline contracts in `.config/dotfiles/tests/test_sandbox_create.py` and `.config/dotfiles/tests/test_openshell_opencode_sandbox.py`; live evals in `evals/agent-workflows/README.md`.
