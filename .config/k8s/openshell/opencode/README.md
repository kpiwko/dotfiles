# OpenCode sandbox (OpenShell stage)

The first workload stage on the pinned OpenShell 0.1.8 gateway: one disposable
sandbox running [OpenCode](https://opencode.ai) with `illusionist` inference
through AgentGateway and OTEL traces into MLflow experiment 23, under a
deny-by-default egress policy.

The gateway stage README in this directory (currently uncommitted) describes the
gateway itself; this file covers only the OpenCode sandbox. This stage exists to
prove transport, policy, and telemetry. It carries no real repositories, no forge
credentials, and no host `$HOME`. Nothing here is applied by the gateway's
deployment script: creating a sandbox is a separate, explicit operator action,
and deleting it is the documented reset.

| Path | Purpose |
| --- | --- |
| `sandbox-policy.yaml` | Deny-by-default egress policy, hard Landlock requirement — `sandbox-glab` and GitLab credentials likewise remain host-only per ADR `0003` (`~/.config/dotfiles/docs/adr/0003-read-only-gitlab-wrapper-and-agent-permission-boundary.md`) and are never added to `sandbox-policy.yaml` |
| `opencode.json` | Stage 2 sandbox OpenCode config — `agentgateway` (`worker`, `illusionist`, `reviewer`, `supercoder`) + `agentgateway-gemini` (`omnipower`, `architect`, `spade`), OTEL `tracePropagationProviders: ["agentgateway", "agentgateway-gemini"]`, `default_agent: orchestrator`, `model: agentgateway-gemini/architect` |
| `create-sandbox.sh` | Precondition checks (including `$CONFIG_DIR/cli.json` when not `--config-only`), create (`--cpu 1 --memory 2Gi --config --config-only`), 5-step config upload, binary-path verification |
| `config/cli.json` | Regular-file copy of host `~/.config/opencode/cli.json` — solarized theme, `tabs.scope: "cwd"`, mouse/scroll/diff settings, notifications disabled via `plugins: ["*", "-opencode.notifications"]`; never `service.json` (host-only credentials) |
| `config/AGENTS.md` | Sandbox-native instructions (offline `git`, Landlock, deny-by-default) |
| `config/agents/` | 6 sandbox-native agents (regular files, zero symlinks) |
| `config/skills/code-quality/SKILL.md` | Regular-file copy of `code-quality` skill (not a symlink) |

## Posture

- **deny-by-default.** Traffic is permitted only from `/usr/local/bin/opencode` to
  two internal endpoints, and only for the method/path pairs below. There are no
  wildcard hosts, no blanket private CIDRs, and no extra egress. A denied request
  is evidence the policy works, not a defect to widen away.
- Every endpoint is `protocol: rest` with `enforcement: enforce`, so a request
  outside the allow list is blocked rather than merely logged.
- `landlock.compatibility: hard_requirement`. Every path in `filesystem_policy`
  is a startup requirement: a missing path or an unavailable Landlock ABI aborts
  sandbox startup instead of silently degrading isolation. Never replace this
  with `best_effort` to make a run succeed.
- The main process is `sleep infinity`. OpenCode runs only inside
  `sandbox exec`, so nothing executes and nothing can egress until an operator
  asks for it. `--restart-policy never` keeps a crash visible instead of hiding
  it behind a restart loop.

| Endpoint | Allowed requests |
| --- | --- |
| `agentgateway.ai-dev.svc.cluster.local:4000` | `POST /v1/chat/completions`, `POST /v1/responses`, `GET /v1/models`, `POST /v1beta/models/{omnipower,architect,spade}:{streamGenerateContent,generateContent}` (6 exact literal Gemini REST rules, zero wildcards) |
| `agentgateway.ai-dev.svc.cluster.local:4001` | `protocol: mcp`, `enforcement: enforce`, `path: /mcp/{context7,notebooklm,workspace}`, `versions: ["2025-03-26","2025-06-18","2025-11-25","2026-07-28"]`, `allow_all_known_mcp_methods: true` |
| `otel-collector.ai-dev.svc.cluster.local:4318` | `POST /v1/traces` |

Upstream model credentials stay in AgentGateway; the sandbox holds only the
AgentGateway key, and only by reference (see below).

## Prerequisites

1. The gateway and its API are reachable — the gateway stage README in this
   directory (currently uncommitted) documents that deployment. The wrapper names
   the gateway endpoint on every call; it never relies on whichever registration
   the CLI happens to have current (see below).
2. An OpenShell CLI, 0.1.8. `create-sandbox.sh` looks for `openshell` on `PATH`;
   set `OPENSHELL_BIN=/path/to/openshell` to use another binary.
3. `AGENTGATEWAY_API_KEY` in the environment, exported once:

   ```text
   set -a; . ~/.config/k8s/.env; set +a
   ```

Every `openshell` invocation the wrapper makes — the `sandbox get` existence
probe, `sandbox create`, `sandbox upload`, and the `sandbox exec` binary check —
carries `--gateway-endpoint`, defaulting to `https://127.0.0.1:17910`: the
verified loopback NodePort of the Kubernetes gateway, using the internal-mTLS
registration already in place. The flag is not optional in spirit: left to
itself, `openshell` operates on whatever gateway is *current* for the operator —
on this machine the host gateway on `https://localhost:17670` — which would
create the sandbox in the wrong place. Override per run with `--gateway-endpoint
URL`, or for the whole shell with `OPENSHELL_GATEWAY_ENDPOINT=<url>`; the flag
wins over the variable.

## Create

```text
~/.config/k8s/openshell/opencode/create-sandbox.sh
```

The default name is `opencode-dev`; use `--name` for a second sandbox:

```text
~/.config/k8s/openshell/opencode/create-sandbox.sh --name opencode-scratch
```

`create-sandbox.sh [--name NAME] [--gateway-endpoint URL] [--config PATH]` does the following, in order:

1. **Preconditions, before any cluster contact.** The policy and config files
   exist next to the script (`--config PATH` overrides `opencode.json` with a caller-supplied file, validated before any cluster contact; defaults to `opencode.json` next to the script), `AGENTGATEWAY_API_KEY` is non-empty, and the CLI was
   found. A missing input fails here, cheaply, instead of mid-create.
2. **Refuses an existing name.** A name already taken is reported with the
   delete command; the script never creates a second sandbox silently and never
   deletes anything. (Whether the CLI's own create rejects duplicates is
   unverified; the wrapper probes with `sandbox get` instead of relying on it.)
3. **Creates** from a digest-pinned image:

   ```text
   ghcr.io/kpiwko/opencode-sandbox@sha256:166d4087b334cacb61af18301da9c69be059e79400ca321e0af11d3dd427cb68
   ```

   Pinned by digest, never by tag: a retagged image could move the binary path
   the policy matches on, which would turn every request into a denial. Flags are
   `--cpu 1 --memory 2Gi` (Guaranteed QoS; `2Gi` default leaves >3 GiB headroom on the 4 vCPU / 7.4 GiB devcluster node, `1Gi` risked OOMKill), `--detach --restart-policy never --policy
   sandbox-policy.yaml`, with `HOME=/sandbox`, `AGENTGATEWAY_BASE_URL`, `AGENTGATEWAY_GEMINI_BASE_URL`, and
   `OPENCODE_OTLP_ENDPOINT`, `AGENTGATEWAY_MCP_BASE_URL` supplied as non-secret `--env` values, and the main
   process `-- sleep infinity`. Override with `--cpu QTY` / `--memory QTY`; use `--config PATH` and `--config-only` per below.
4. **Passes the key by reference.** `--env-from AGENTGATEWAY_API_KEY` copies the
   variable from the operator's environment into the sandbox. The value never
   enters the script's argv, its output, or any file in this repository. Do not
   "helpfully" pass it with `--env`: that would expose the credential to process
   listings and logs.
5. **Uploads config in order** (all with `--no-git-ignore` and `-g devcluster-k8s --gateway-endpoint`): `opencode.json` -> `/sandbox/.config/opencode/opencode.json`, then `config/cli.json` -> `/sandbox/.config/opencode/cli.json`, `config/AGENTS.md` -> `/sandbox/.config/opencode/AGENTS.md`, `config/agents/` -> `/sandbox/.config/opencode`, `config/skills/code-quality/` -> `/sandbox/.config/opencode`. `--config-only` skips the `config/` preconditions/uploads (single-file minimal mode). No symlinks in `config/` — OpenShell `0.1.8` preserves symlinks verbatim, which would create broken `/Users/kpiwko/...` links inside `/sandbox`.
6. **Verifies the binary path.** It resolves `command -v opencode` inside the
   sandbox and fails unless it equals `/usr/local/bin/opencode`, naming the path
   it actually found. Without this check a path mismatch would present as every
   request being denied.
7. Prints the follow-up commands.

## Everyday use

```text
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox exec -n opencode-dev -- opencode
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox exec -n opencode-dev -- opencode run "reply with the word ready"

# suspend; identity and workspace are kept
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox stop opencode-dev
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox start opencode-dev

# reset; the next create starts clean
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox delete opencode-dev
```

Every command there names the gateway for the same reason the wrapper does: an
endpoint left implicit is resolved from the CLI's *current* registration, which on
this machine is the host gateway, not the Kubernetes one.

### Zellij launcher (`zos`)

`~/.local/bin/zos` wraps the sandbox in a Zellij session with a top `zellij:tab-bar` (automatically starting `Stopped` sandboxes and failing fast on other non-`Ready` phases):

- `Option+1` — sandbox tab (`⬡ <name>`): top 70% `opencode`, bottom 30% in-sandbox shell (`PS1="[openshell:<name>] %~ %# "` via `zsh -f`, which imports `PS1` into `PROMPT`) via `sandbox exec`.
- `Option+2` — `HOST` tab with a host `/bin/zsh` in the directory where `zos` was invoked.

Tab 1 (`⬡ <name>`) and Tab 2 (`HOST`) switching via `Alt+1`/`Alt+2` (`Option+1`/`Option+2` on macOS) relies on this dotfiles repo's `~/.config/zellij/config.kdl` bindings, not keybinds inside the generated KDL layout.

```text
zos                                        # opencode-dev @ /sandbox
zos opencode-stage2                        # named sandbox @ /sandbox
zos opencode-stage2 /sandbox/my-repo       # named sandbox @ subdirectory (session: openshell-opencode-stage2-my-repo)
zos --name opencode-stage2 --dir /sandbox/my-repo --print-layout  # --work / --repo <slot> / --here also available (Stage 3)  # print KDL without launching
```

The sandbox's HOME is `/sandbox`, so OpenCode state and session data are expected
under `/sandbox/.local/share/opencode`. That XDG path is expected, not observed:
treat it as unverified until a real run confirms it. Persistence of that state
and the workspace across `sandbox stop` / `sandbox start`, and a real model
response, are live acceptance checks of this stage and remain unverified until
they are actually observed.

Because the wrapper refuses an existing name, changing `opencode.json` means
deleting the sandbox on that same gateway, then re-creating it:

```text
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox delete opencode-dev
```

The upload step in the fresh `create-sandbox.sh` run then ships the edited file.
The wrapper never reconfigures a sandbox it did not create in the same run. After editing any file under `config/` (e.g. `cli.json` `tips: false`), either recreate the sandbox or re-upload the file (`openshell sandbox upload -n <name> config/cli.json /sandbox/.config/opencode/cli.json --no-git-ignore`) and restart opencode inside the sandbox.

### Interactive tools (`tig`, `delta`)

`zos` allocates a tty (`sandbox exec --tty --workdir`) so `tig status` and other interactive tools work in the zos shell pane. A bare `openshell sandbox exec -n <name> -- tig` without `--tty` fails with "Failed to open tty". Always use `openshell sandbox exec --tty -n <name> -- tig` (and `TERM=xterm-256color` if colours are wrong).

## Telemetry

`opencode.json` configures exactly one plugin, `@devtheops/opencode-plugin-otel`
(version `2.1.0`), with `protocol: http/protobuf`,
`endpoint: {env:OPENCODE_OTLP_ENDPOINT}`, headers
`x-mlflow-experiment-id=23`, trace propagation for the `agentgateway` provider,
and trace propagation for `agentgateway` + `agentgateway-gemini` (`tracePropagationProviders: ["agentgateway", "agentgateway-gemini"]`), cost metrics disabled. The variable carries the collector base URL
(`http://otel-collector.ai-dev.svc.cluster.local:4318`). A live run confirmed the
plugin appends `/v1/traces` itself: the trace for the prompt that was executed
arrived in experiment 23, which is only possible if the collector accepted the
post at the path the policy allows. If a future plugin release changes that path,
telemetry is denied while inference keeps working — check the policy against the
path actually requested rather than widening the endpoint.

The plugin entry is a **directory**, `/usr/local/share/opencode/plugins/opencode-plugin-otel`,
not an npm package name. Naming the package makes OpenCode run `npm install` at
startup; the policy denies `registry.npmjs.org`, so the plugin fails to load with
only a `WARN` in `opencode.log` and telemetry silently disappears. The image
installs the pinned plugin in a build stage, dependencies included, so loading it
needs no network. `/usr` is `read_only` in the policy, which is what lets the
sandbox read it. The `node:24-slim` stage only exists to run `npm install`; the
runtime's own `node` binary comes from the OpenShell base image and is unrelated
to it.

## Editing the policy

`sandbox-policy.yaml` is the only place egress is decided. To change it:

1. Edit the endpoint or rule deliberately, with the reason in a comment. Never
   add a wildcard host, a blanket CIDR, or an `access` preset to make a call
   succeed.
2. Keep `binaries[].path` equal to the wrapper's `OPENCODE_BINARY`
   (`/usr/local/bin/opencode`); a test pins that equality.
3. Delete and re-create the sandbox. The policy is passed with `--policy` at
   create time, and this stage documents no in-place policy update.
4. If a real image genuinely lacks a path listed in `filesystem_policy`, delete
   that single path. Do not lower `landlock.compatibility`.

## Verified and unverified

Verified offline, with a stand-in CLI injected through `OPENSHELL_BIN`: the
wrapper's ordering, refuse-on-missing-input behaviour, digest pin, `--env` and
`--env-from` handling, config upload, and binary-path check
(`.config/dotfiles/tests/test_openshell_opencode_sandbox.py`).

Verified in a live run on 2026-11-23 against the devcluster gateway (sandbox
`opencode-dev`, image pinned in `create-sandbox.sh`):

- **CLI 0.1.8 surface.** `sandbox create --from --name --cpu --memory --detach
  --restart-policy --policy --env --env-from -- sleep infinity`,
  `sandbox upload … --no-git-ignore`, `sandbox exec -n`, and
  `--gateway-endpoint` before the subcommand all worked as written.
- **Main process.** `-- sleep infinity` became the sandbox's main process and it
  stayed `Ready`. This is also why the image clears the base `ENTRYPOINT`: with
  `/bin/bash` inherited, bash read `sleep` as a script path and the process died.
- **Binary location.** `/usr/local/bin/opencode` was observed in the sandbox and
  the wrapper's check passed.
- **Landlock at startup.** Sandbox start succeeded with
  `landlock.compatibility: hard_requirement`, so the ABI and every listed path
  are satisfied by this image.
- **Inference.** `opencode run "reply with the word ready"` answered through
  `agentgateway/illusionist`.
- **OTLP endpoint shape.** A trace for that exact prompt (`request_preview`,
  `os.type=linux`) landed in MLflow experiment 23 with `state=OK`, so the plugin
  does post to `POST /v1/traces` when the variable is the bare collector base
  URL.
- **OpenCode state location.** `/sandbox/.local/share/opencode` exists, with
  `log/`, `opencode.db`, and the plugin's own warnings.
- **Deny-by-default.** A request from the sandbox to `registry.npmjs.org` fails
  at connect, and the OTEL plugin only loads because it is baked into the image.

Verified in a live run on 2026-12-10 against the devcluster gateway (sandbox
`opencode-stage2`, `devcluster-k8s` / `https://127.0.0.1:17910`, prior `98e59336…` / `2.4.1` image, 9 files, `git-absent`, full delegation / `stop`/`start` persistence / Landlock / MLflow Exp 23 checks):

- **Stage 2 config upload & layout (F3 settled).** All 9 files (`opencode.json`, `AGENTS.md`, 6 `agents/*.md`, `skills/code-quality/SKILL.md`) landed in the expected `/sandbox/.config/opencode/` hierarchy as regular files (no symlinks), confirming `sandbox upload` preserves directory basenames (`agents/`, `skills/`) when `/sandbox/.config/opencode` already exists. `command -v opencode` resolved to `/usr/local/bin/opencode`.
- **Image `git` at that point.** `command -v git` returned `git-absent` in the then-pinned UBI9 image.
- **Native Gemini & OpenAI-compatible inference.** `opencode run --model agentgateway-gemini/architect "reply with the single word ready"` succeeded (`ready`, exit 0; OCSF/sandbox log showed `ALLOWED POST .../v1beta/models/architect:streamGenerateContent`). `opencode run --model agentgateway/reviewer "reply with the single word ready"` succeeded (`ready`, exit 0; `ALLOWED POST .../v1/chat/completions`). No `policy_denied` for allowed paths; expected denials observed only for unallowed `models.opencode.ai:443` and OTel `/v1/logs` & `/v1/metrics`.
- **Multi-agent delegation (`orchestrator -> worker`).** Default `orchestrator` (`agentgateway-gemini/architect`) delegated to `@worker` (`agentgateway/worker`), creating `/sandbox/stage2-check.txt` containing `stage2-ok`.
- **`sandbox stop` / `sandbox start` persistence.** `opencode.json`, `AGENTS.md`, `/sandbox/.local/share/opencode/opencode.db`, and `/sandbox/stage2-check.txt` persisted across `Stopped` -> `Ready`, and post-restart inference succeeded (`agentgateway/worker` -> `persisted`). Note: `agentgateway/illusionist` returned AgentGateway RBAC `Error: model is not authorized for this user` (not a sandbox policy denial).
- **Hard Landlock & deny-by-default negative checks.** `sandbox get` confirmed `landlock.compatibility: hard_requirement`, `enforcement: enforce`, and 2 endpoints; `curl https://registry.npmjs.org` failed (exit 7); writes to `/usr/local/bin` and `/etc` failed (`Permission denied`); unconfigured `agentgateway-gemini/nonexistent` failed closed (`Model unavailable`).
- **MLflow Experiment 23 telemetry.** Both OpenCode (`os.type=linux`) and paired AgentGateway traces (`architect`/`reviewer`/`worker`) landed in Experiment 23 and correlated via `mlflow.trace.session`.

Verified in a live run on 2026-12-11 against the devcluster gateway (recreated `opencode-stage2`, `sha256:200e2bb3be82c0c980901c97f6365bf748ade23c4aa2855c31efff71225b1eaf`, OpenCode `v2.5.1`):

- **All 10 regular files uploaded** (including `cli.json` with `highlights: false`, `prompt.hints: false`).
- **User identity.** `id -un` is `openshell` (`uid=10001(openshell)`), zero `cannot find name for user ID` warning.
- **Installed tools.** `opencode v2.5.1`, `zsh 5.8`, `git 2.52.1`, `gh 2.107.0`, `glab 1.138.0`, `tig 2.5.12` (distro package, version approximate), `delta 0.23.0`, `pytest 9.2.0`.
- **Native shell.** `openshell sandbox exec --tty --workdir /sandbox --env SHELL=/bin/zsh --env "PS1=[openshell:opencode-stage2] %~ %# " -- zsh -f` verified (`SHELL=/bin/zsh`, `ZSH=5.8`, `PROMPT` populated from `PS1`).
- **Inference & deny-by-default.** `> orchestrator · architect` → `ready` and `curl https://registry.npmjs.org` exit `7` re-verified on `2.5.1`.

Verified offline Stage 3 (2026-12-11): `bash -n create-sandbox.sh`, `py_compile sandbox-sync`, `pytest --binary sandbox-sync` and `--binary zos` all pass; `sandbox-sync push/pull --sign/status/list/rm` + `zos --work/--repo/--here` verified via offline fake-openshell harness.

Verified Stage 3 live (2026-12-11) against `opencode-stage2` (`devcluster-k8s` / `https://127.0.0.1:17910`, `sha256:200e2bb3be82c0c980901c97f6365bf748ade23c4aa2855c31efff71225b1eaf`, isolated `SANDBOX_SYNC_STATE_DIR`, disposable scratch repos under `/private/var/folders/9m/5dhpkvg51750wz6ypg9nz25m0000gn/T/opencode/stage3-live-verify`):

- **Multi-repo `sandbox-sync push`.** Two scratch repos (`alpha`/`beta`, `feat/stage3-alpha`/`feat/stage3-beta`) pushed to `/sandbox/work/stage3-alpha` and `/sandbox/work/stage3-beta` as standalone git dirs (not symlinks); sandbox `git config` verified `core.hookspath=/dev/null`, `commit.gpgsign=false`, `user.name`/`user.email` present, zero remote URLs, zero `/Users/kpiwko` host paths; `refs/remotes/origin/main` resolvable offline; zero `.bundle` left in `/sandbox/.cache/sandbox-sync/`.
- **In-sandbox commit + egress deny + `status` + `zos`.** `sandbox.txt` committed in `stage3-alpha`; `git ls-remote https://github.com/kpiwko/dotfiles.git` failed (exit 128, egress denied); `sandbox-sync status --json` showed `stage3-alpha ahead==1` with `df`/`du` PVC usage; `zos --here --print-layout` from `wt-alpha` targeted `/sandbox/work/stage3-alpha`; `zos --work --print-layout` targeted `/sandbox/work`.
- **`pull --sign` + repeat no-op + clean `push --update`.** `sandbox-sync pull --sign` landed commit with `-----BEGIN SSH SIGNATURE-----` (ed25519), zero bundles; repeat `pull` returned `already up to date`; `push --update` (without `--force-reset`) synced signed host HEAD to sandbox (HEAD match via clean reset note).
- **`rm` safety + cleanup.** `rm --dest stage3-beta` refused without `--force` (unpulled commit); `rm --dest stage3-alpha` and `rm --dest stage3-beta --force` removed slots; `/sandbox/work/stage3-*` absent; host scratch dir deleted.

Verified Stage 4 live (2026-12-15) against `devcluster-k8s` / gateway `agentgateway.ai-dev` (AgentGateway `v1.6.0`, sandbox `opencode-stage4`, `sha256:166d4087b334cacb61af18301da9c69be059e79400ca321e0af11d3dd427cb68`, OpenCode `v2.5.1`, `jira-cli v1.7.0` via OpenShell `jira-cloud` provider profile):

- **AgentGateway `v1.6.0` rollout.** `bind/4000` (LLM) and `bind/4001` (3 MCP routes: `/mcp/context7`, `/mcp/notebooklm`, `/mcp/workspace`; `/mcp/atlassian` and `ATLASSIAN_MCP_BASIC_AUTH` removed) after `devcluster up`; `agentgateway-secrets` carries `CONTEXT7_API_KEY` as the sole additional optional MCP credential (`notebooklm-mcp` and `workspace-mcp` hold their own in-cluster session/OAuth state; Jira uses the OpenShell `jira-cloud` provider profile) — covering the 3 MCP routes (zero upstream MCP creds in `/sandbox` beyond `AGENTGATEWAY_API_KEY` reference).
- **OpenShell `0.1.8` provider profile.** `openshell profile lint` + `openshell profile import --global` of `providers/jira-cloud.yaml` and `openshell provider create --name jira-cloud --type jira-cloud --from-existing` succeeded on `devcluster-k8s`.
- **Disposable sandbox `opencode-stage4`.** `create-sandbox.sh --name opencode-stage4` attached `--provider jira-cloud` by default, uploaded `/sandbox/.config/opencode/JIRA.md` and `/sandbox/.config/.jira/.config.yml` (from host `$JIRA_CONFIG_FILE`), and verified `/usr/local/bin/opencode` and `/usr/local/bin/jira` are present; `landlock.compatibility: hard_requirement`, `protocol: mcp` on `:4001` (`versions: ["2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]`; `2026-07-28` probed first by OpenCode `v2.5.1`), `AGENTGATEWAY_MCP_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4001/mcp`.
- **Credential boundary.** Inside `/sandbox`, `JIRA_API_TOKEN` is a 58-char `openshell:` opaque placeholder (never the 192-char host token); `CONTEXT7_API_KEY`, `ATLASSIAN_MCP_BASIC_AUTH`, and `JIRA_EMAIL` are absent.
- **Jira CLI over verified HTTPS.** `jira version` (`1.7.0`), `jira me` (`kpiwko@redhat.com`), and `jira issue list -q "project = JIRAPLAY" --plain --no-truncate` succeeded via OpenShell's Basic-auth proxy placeholder rewrite.
- **End-to-end MCP through `opencode run`.** Exact 3 MCP servers (`context7` 2 tools with `resolve-library-id("pytest")` → `/pytest-dev/pytest`, `notebooklm` 53 tools, `workspace` 98 tools; zero `Atlassian` MCP) and `orchestrator` → `@worker` delegation running `jira me` + `jira issue list` cleanly inside the sandbox.
- **Negative security checks.** `curl` to `https://redhat.atlassian.net/rest/api/3/myself`, `https://mcp.context7.com/mcp`, and `http://agentgateway.ai-dev.svc.cluster.local:4001/mcp/context7` all failed closed (exit 7, binary pinning & deny-by-default egress enforced); AgentGateway `:4001` returned HTTP 200 on the 3 MCP routes and zero `/mcp/atlassian`; MLflow Experiment 23 traces confirmed.

Behavioral eval suites `stage4-jira-cli-v1` (5 cases) and `stage4-mcp-v1` (3 cases) in `~/.config/dotfiles/evals/agent-workflows/` exercise the Stage 4 Jira CLI and MCP wiring offline via stubs: `uv run --project ~/.config/dotfiles pytest ~/.config/dotfiles/evals/agent-workflows/tests -c ~/.config/dotfiles/pyproject.toml --rootdir ~/.config/dotfiles -v` and live via `pytest -m live_eval -k stage4` (requires `devcluster-k8s` and `AGENTGATEWAY_API_KEY`).

Still unverified:

- **Interactive Zellij attach** (`zos` without `--print-layout`) remains unverified.
- **Stage 2 unused model aliases** (`omnipower`, `spade`, `supercoder`) remain unverified.
- **Traceparent upstream linkage `#49038`** remains unverified (single `trace_id` join blocked upstream; correlated via `mlflow.trace.session`).
- **Optional future host OpenCode MCP consolidation onto AgentGateway** remains unverified.

- **Duplicate-name create behaviour.** The CLI's own response to an existing
  name has not been exercised; the wrapper's `sandbox get` pre-check is what
  refuses the case.
- **Additional Stage 2 model aliases.** Individual live runs of the remaining non-exercised model aliases (`omnipower`, `spade`, `supercoder`) and `sandbox-git`/Stage 3 bundle sync remain unverified.
- **Trace linkage between OpenCode and AgentGateway spans.** Single-`trace_id` joining between OpenCode and AgentGateway is blocked upstream by `anomalyco/opencode#49038` — one run still becomes two traces correlated via `mlflow.trace.session`. The gateway is not the cause: a direct request carrying `traceparent: 00-<trace-id>-<span-id>-01` is stored under exactly that trace id. The plugin option `tracePropagationProviders: ["agentgateway", "agentgateway-gemini"]` is set, so the missing injection sits in the plugin or in what OpenCode hands it.

## Image fallback (manual, not automatic)

There is no automatic fallback. If the pinned image is unusable — no shell, no
`opencode` binary at the pinned path, or an incompatible Landlock surface — the
wrapper fails closed and prints what it observed. Do not widen the policy to make
a mismatched image work, and do not switch to `best_effort`.

The image's own repository builds from the NVIDIA community sandbox base, so that
base is not a separate fallback: it is the image's foundation, with OpenCode and
the OTEL plugin added on top. If a base bump breaks something, change the digest
in that repo's `Containerfile`
(https://github.com/kpiwko/opencode-sandbox), let CI rebuild, and re-pin the
resulting digest here. Keep `binaries[].path` in `sandbox-policy.yaml` equal to
the path the new image actually provides; `opencode.json` normally carries over
unchanged, and an incompatible OpenCode release shows up there first — expect to
adjust the config schema, not the policy.

## Troubleshooting

**Every request is denied.** Check the binary path first. The policy matches
egress on the executable, so a different path denies everything while the sandbox
looks healthy:

```text
openshell --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" sandbox exec -n opencode-dev -- sh -c 'command -v opencode'
```

`command` is a shell builtin, so it only works through a shell; a bare
`-- command -v opencode` would fail to exec. Compare the reported path with
`/usr/local/bin/opencode` and with `binaries[].path`. Fix the policy path or the
image; do not add hosts to compensate.

**Inference works, but no traces appear in MLflow experiment 23.** First check
`opencode.log` for `failed to load plugin`: if the plugin was configured by npm
package name it cannot be installed under the deny-by-default policy, and the
failure is only a `WARN`. Then check that `POST /v1/traces` is still allowed on
the collector endpoint. A live run confirmed the plugin posts to `/v1/traces`
with `OPENCODE_OTLP_ENDPOINT` set to the bare collector base URL, so a wrong path
here means the policy was edited, not that the variable shape is wrong. A policy
that omits the path the exporter really uses loses telemetry silently while
inference keeps working, which is the hardest failure to notice.

**The sandbox reports suspended.** Its main process exited. `sleep infinity` is
supposed to outlive the run, and `--restart-policy never` deliberately leaves the
crash visible instead of masking it with a restart loop. Inspect the log, then
delete and re-create.

**Startup aborts naming a Landlock path.** That path is absent from the image.
Delete exactly that one path from `filesystem_policy` and re-create — a
deliberate, reviewable removal. Never change `landlock.compatibility` to
`best_effort`: that converts a visible failure into silent degradation.

**`create-sandbox: error: sandbox 'opencode-dev' already exists`.** Delete it, or
pass `--name`. The wrapper will not adopt or reconfigure a sandbox this run did
not create.

**`create-sandbox: error: AGENTGATEWAY_API_KEY is empty`.** Export the key in the
calling shell (`set -a; . ~/.config/k8s/.env; set +a`). The wrapper cannot read it
from anywhere else, and stops before touching the cluster.


### Quickstart

> After `sandbox-git start-worktree` you must `cd`/`wt` into the new worktree — the current shell stays in the old directory.

```text
# 1. create worktree
sandbox-git start-worktree feat/my-feature
wt feat/my-feature

# 2. sync (auto slot from repo path)
sandbox-sync push opencode-dev

# 3. pull back
sandbox-sync pull opencode-dev
```

## Repository workflow (Stage 3: sandbox-sync)

Host linked worktrees (`~/devel/.worktrees/<rel-repo-path>/<branch-slug>` via `sandbox-git start-worktree`) remain the isolation and publication layer. `sandbox-sync` syncs committed branches as standalone repos under `/sandbox/work/<slot>` via `git bundle` over `openshell sandbox upload/download/exec`.

```
# host: feature worktree -> sandbox
sandbox-git start-worktree --branch feat/my-feature
sandbox-sync push opencode-dev                      # default slot derived from repo path
sandbox-sync push opencode-dev --dest custom-slot   # explicit slot
sandbox-sync push opencode-dev --path ~/devel/repo-a --dest repo-a

# enter sandbox (multi-repo ergonomics via zos)
zos --work                             # /sandbox/work (all repos)
zos --repo repo-a                      # /sandbox/work/repo-a
zos opencode-dev --repo project/dep-a               # /sandbox/work/project/dep-a (nested)
zos --here                             # resolve from current host worktree via sandbox-sync list --json

# inside sandbox: offline plain git only (no sandbox-git/sandbox-glab, no forge creds)
# origin/<base> is a local offline baseline ref for `git diff origin/<base>...HEAD`
git -C /sandbox/work/repo-a commit -m "feat: ..."

# host: pull back, review, publish
sandbox-sync pull opencode-dev --dest repo-a
sandbox-sync pull opencode-dev --all
sandbox-sync pull --sign                            # host-side commit signing (see below)
sandbox-git publish  # after pull, publish to remote
sandbox-sync status opencode-dev                    # df/du, ahead/behind, dirty
sandbox-sync status --json
sandbox-sync list opencode-dev --json
sandbox-sync rm opencode-dev --dest repo-a
```

Multi-repo single-sandbox: `/sandbox/work/repo-a`, `/sandbox/work/repo-b`, `/sandbox/work/project/dep-a` coexist. Host-only metadata lives in `~/.local/state/opencode/openshell/sandboxes/<sandbox>.json` (never inside `/sandbox`).

### Host-side SSH commit signing

Inside `/sandbox` the git config sets `commit.gpgsign = false` and `tag.gpgsign = false`; zero signing keys ever enter the sandbox. By default `sandbox-sync pull` is `--ff-only` and preserves the unsigned sandbox commits. If the host has `commit.gpgsign=true`, `pull` prints a note reminding the operator. Use `pull --sign` to sign the newly pulled commits on the host via `git rebase --gpg-sign --force-rebase` while tracking `last_pulled_sandbox_oid` separately from `last_pulled_oid`. After `sandbox-sync pull --sign` rewrites host commits with SSH signatures, run `sandbox-sync push --update` (which detects 0 unpulled sandbox commits and updates cleanly without `--force-reset`) before making or pulling additional sandbox commits.

`pull --sign` only signs commits that originated in the sandbox and were pulled on this host. If you committed directly in the host worktree (not in `/sandbox`), there are no sandbox commits to sign and `pull --sign` correctly reports "already up to date" — sign local commits with `git rebase --gpg-sign --force-rebase <base>` (or `git rebase --exec 'git commit --amend --no-edit -S'`) instead. After `pull --sign`, run `push --update` to sync the rewritten signed host HEAD back to the sandbox.

If additional sandbox commits were created after `pull --sign` but before `push --update` (host: `A → B'`, sandbox: `A → B → C`), `pull` no longer blocks with “non-fast-forward after --sign”. It incrementally pulls the remaining sandbox commits by fetching `last_pulled_sandbox_oid..HEAD` as a bundle and replaying them onto the signed host via `git rebase --onto HEAD <last_pulled_sandbox_oid> <incoming>` (then audit + ff-merge), preserving `C` instead of dropping it. `push --update` remains the clean-sync path when no unpulled commits exist.

Verifying SSH signatures (`git log --show-signature`) requires `gpg.ssh.allowedSignersFile`: `git config gpg.ssh.allowedSignersFile ~/.config/git/allowed_signers` containing `<email> <ssh-pubkey>`. Without it `gpg.ssh.allowedSignersFile needs to be configured` is expected — signing still succeeded, only verification needs the file.

### Host-side outbound verification boundary (7 stages)

Every outbound `pull` bundle is verified on the host before any fast-forward:

1. Regular-file header and size cap (`SANDBOX_SYNC_MAX_BUNDLE_MB`, default 256 MiB).
2. `git bundle list-heads` single-ref check (exactly one `refs/heads/<branch>`).
3. `git bundle verify`.
4. `git fetch` with `fsckObjects=true` and `core.hooksPath=/dev/null` into `refs/sandbox-sync/incoming/<slot>`.
5. Ancestry check (`merge-base --is-ancestor HEAD`).
6. Symlink-escape and `.gitmodules`/gitlink (`160000`) audit of the incoming tree.
7. Strict `merge --ff-only` into the non-protected host feature branch only (never protected branches like `main`/`master`/`release/*`, never `$HOME`/`~/.dotfiles`).

### PVC sizing guidance

`~/.config/k8s/openshell/values.yaml` keeps `workspaceDefaultStorageSize: 2Gi` on `local-path` (no volume expansion). `push` pre-flights free space (`df -Pk`), `status` reports `df`/`du`, and `rm` reclaims slot storage. `openshell 0.1.8 sandbox create` has no storage-size flag. To grow capacity, raise `workspaceDefaultStorageSize` and re-render/redeploy for future sandboxes.

## Not included

This stage deliberately excludes, and its config contains none of:

- no mounted host repositories or shared `.git` directories (Stage 3 syncs via decoupled `git bundle` into `/sandbox/work/<slot>`); no host `$HOME` workspace mount;
- GitHub or GitLab credentials, deploy keys, or SSH agent;
- a real workspace — `/sandbox` is disposable and carries only OpenCode state;
- additional context servers beyond the Stage 4 set above;
- Dex/OIDC and provider-profile credential hiding;
- Caddy SSH / interactive `connect` transport.

Live validation of the acceptance checks is a separate operator step; this
directory ships configuration and procedure only.

## Future repository stage contract (worktree compatibility)

See `~/.config/dotfiles/docs/adr/0001-git-worktrees-and-openshell-boundary.md`.
A host linked worktree (`~/devel/.worktrees/...`) is the 1:1 host counterpart for
a future per-task sandbox, and is **never** uploaded directly because its `.git`
pointer file references a host path outside Linux/Landlock and must never share a
writable `.git` common directory across the sandbox boundary. The future
repo-in-sandbox stage will materialize a self-contained Git checkout (via
`git bundle`/offline clone) into `/sandbox`, run offline local Git
(`sandbox-git start-branch --no-fetch` / `sandbox-git start-worktree --no-fetch`) under deny-by-default egress, and transfer commits back
into the matching host worktree for host-side verification + `sandbox-git publish`. The sandbox uses plain offline `git` in `/sandbox` (no `sandbox-git` shipped into the sandbox); the host performs the `git bundle` verification.

## Agents, skills, and offline Git

Sandbox-native agents (`config/agents/*.md`) allow local shell and offline local `git` freely inside `/sandbox` (`shell "*" -> allow` + 5 network-`git` `deny` rules for `push`/`fetch`/`pull`/`clone`/`ls-remote`); OpenShell Landlock + deny-by-default egress is the security boundary instead of host-style shell globs. Host parity (mode/model/steps) and permission ordering are enforced by `pytest .config/dotfiles/tests/test_openshell_opencode_sandbox.py`. The `code-quality` skill is a regular-file copy under `config/skills/code-quality/SKILL.md` (not a symlink, because `sandbox upload` preserves symlinks verbatim). `@mohak34/opencode-notifier` and unbaked `superpowers` skills are omitted: the deny-by-default policy blocks `registry.npmjs.org` and offline `git` install.

## MCP servers (Stage 4: AgentGateway-mediated)

`:4001` is separate from `:4000` because OpenShell 0.1.8 forbids mixing `protocol: mcp` and `protocol: rest` on the same `host:port`.

Per-server routes `/mcp/context7`, `/mcp/notebooklm`, `/mcp/workspace` with `oauth: false` and `Authorization: Bearer {env:AGENTGATEWAY_API_KEY}`; zero upstream MCP credentials in `/sandbox`.

Two-layer permission model: OpenShell `protocol: mcp` enforces proxy protocol/path/binary boundaries (`allow_all_known_mcp_methods: true`), while `config/agents/*.md` controls per-agent allow/deny of MCP tool namespaces (`reviewer`/`worker` deny all MCP namespaces; `orchestrator`/`architect`/`planner`/`zweistein` allow `context7_*` only without per-call prompting, while `notebooklm_*` and `workspace_*` follow default OpenCode prompting).

Port `4001` on `Service/agentgateway` (`type: NodePort`) has no pinned `nodePort`; k3s allocates an unadvertised ephemeral NodePort in `17900-17999` on loopback, still protected by strict `AGENTGATEWAY_API_KEY` auth, while sandboxes connect over ClusterIP at `agentgateway.ai-dev.svc.cluster.local:4001`. Sandbox-only ClusterIP scope for Stage 4 (host `~/.config/opencode/opencode.jsonc` untouched; consolidation deferred). `requestHeaderModifier.remove: [authorization]` on `notebooklm`/`workspace` is verified statically by manifest test (not via upstream header echo).

## Workload image

The sandbox runs `ghcr.io/kpiwko/opencode-sandbox`, built in a separate
repository: https://github.com/kpiwko/opencode-sandbox. That repo owns the
`Containerfile`, the multi-arch build, the CI publish step, and the path contract.
It exists because the published `ghcr.io/anomalyco/opencode` image ships OpenCode
1.x, which discards V2 configuration (`providers`) with a compatibility warning
and then fails to resolve any model — verified in a live sandbox.

| Property | Value |
| --- | --- |
| Image | `ghcr.io/kpiwko/opencode-sandbox@sha256:166d4087b334cacb61af18301da9c69be059e79400ca321e0af11d3dd427cb68` |
| Base | Red Hat UBI9 (`registry.access.redhat.com/ubi9/ubi`), pinned by digest |
| OpenCode | `2.5.1`, installed at `/usr/local/bin/opencode` |
| OTEL plugin | `2.1.0`, baked in at `/usr/local/share/opencode/plugins/opencode-plugin-otel` |
| Workdir | `/sandbox`; the image declares `USER sandbox` (uid 998) for native runs |
| Platforms | `linux/amd64`, `linux/arm64` |
| Extras | `pytest` (9.2.0), `zsh` (5.8), `git` (2.52.1), `gh` (2.107.0), `glab` (1.138.0), `tig` (2.5.12, distro package, version approximate), `delta` (0.23.0), `jira` (1.7.0) (gh/glab carry zero credentials and zero egress under Stage 2 `sandbox-policy.yaml`) |

One surprise worth knowing when debugging: OpenShell does **not** run the image as
its declared user. In a live sandbox `id -u` is `10001`, not `998`, and OpenCode
still writes under `/sandbox`, so the runtime provides that home rather than the
image's ownership. Do not build a fix on the image's uid.

This stage consumes the image by digest and must not build it: publishing needs
`packages: write`, which the image repo's CI `GITHUB_TOKEN` has and a developer
`gh` login does not. When that repo publishes a new manifest, copy the digest
from its run summary into `create-sandbox.sh` (`IMAGE`); a floating tag would
change the workload under a policy that pins the binary path.

Three of its paths are a contract with this stage — changing them there is a
breaking change here:

- `/usr/local/bin/opencode` must equal `binaries[].path` in `sandbox-policy.yaml`.
- `/usr/local/share/opencode/plugins/opencode-plugin-otel` must equal the
  `plugins[].package` directory in `opencode.json`, and must stay under `/usr`,
  which the filesystem policy allows as read-only.
- The image must clear the base image's bash `ENTRYPOINT`, or the wrapper's
  `-- sleep infinity` is read as a script path.

## Jira CLI (Stage 4: OpenShell provider profile)

One-time gateway setup:

```bash
openshell profile lint providers/jira-cloud.yaml
openshell profile import -f providers/jira-cloud.yaml --global
openshell -g devcluster-k8s --gateway-endpoint "${OPENSHELL_GATEWAY_ENDPOINT:-https://127.0.0.1:17910}" provider create --name jira-cloud --type jira-cloud --from-existing
```

`JIRA_CONFIG_FILE` / `--jira-config` / `config/jira-config.example.yml` / `--jira-provider` / `--no-jira` default-on wrapper behavior and secret-absence precheck.

Binary pinning to `/usr/local/bin/jira` + Basic-auth placeholder rewrite (zero raw `JIRA_API_TOKEN` in `/sandbox`), referencing ADR `0004`.

Verified Stage 4 live (2026-12-15): `jira-cloud` provider profile (`--from-existing`), `/usr/local/bin/jira` Basic-auth placeholder rewrite, and end-to-end `jira me`/`jira issue list` verified (see Verified section above).
