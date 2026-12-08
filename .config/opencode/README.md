# OpenCode setup

This directory contains the global OpenCode configuration, agents, skills, and
plugin configuration used by the dotfiles setup.

## Required environment

Set provider credentials in your shell rather than committing them here:

```zsh
export OPENAI_API_KEY="sk-..."
export OMLX_BASE_URL="https://<omlx-host>/v1"
export OMLX_API_KEY="..."
export LITEMAAS_BASE_URL="https://<litemaas-host>/v1"
export LITEMAAS_API_KEY="..."
```

`LITEMAAS_BASE_URL` already includes `/v1`. The configured MaaS implementation
model is `Qwen3.8-27B-NT`.

The full environment contract, including AgentGateway, EnMaaS, Vertex, MLflow,
and MCP variables, is in `~/.config/opencode/env.example`.

## Implementation agents

- `worker` uses the AgentGateway `worker` alias.
- `planner` uses the AgentGateway `architect` alias.
- `reviewer` uses the AgentGateway `reviewer` alias.

The primary orchestrator and default root model use
`agentgateway-gemini/architect`.

## Agents, skills, and ADRs

- `orchestrator.md` — user-facing primary agent and task router.
- `worker.md` — default AgentGateway implementation specialist.
- `planner.md` — planning specialist for complex sequencing and
  multi-component tasks.
- `architect.md` — architecture specialist that persists durable decisions as
  ADRs under `docs/`.
- `reviewer.md` — read-only reviewer.
- `zweistein.md` — explicitly selected premium autonomous engineering path.

Skills live in `~/.config/opencode/skills/`, including `init-change` and
`publish-change`, which publish through `sandbox-git`. ADR template:
`~/.config/opencode/ADR-TEMPLATE.md`.

## AgentGateway inference boundary

OpenCode uses two providers that target the same AgentGateway deployment and
authenticate with `AGENTGATEWAY_API_KEY`:

- `agentgateway` uses `AGENTGATEWAY_BASE_URL` (`/v1`, OpenAI-compatible) for
  `supercoder`, `worker`, `reviewer`, and `illusionist`.
- `agentgateway-gemini` uses `AGENTGATEWAY_GEMINI_BASE_URL` (`/v1beta`) and the
  native Gemini API for `omnipower`, `architect`, and `spade`. This avoids
  OpenAI-format translation during chained Gemini function calls while
  preserving AgentGateway routing and telemetry.

AgentGateway keeps its SQLite request database on its own PVC. MLflow remains
the telemetry backend through the existing OpenTelemetry collector and is not
used for inference. The OpenCode OTel plugin propagates W3C trace context to
both providers and records session/tool workflow spans; AgentGateway records
the resolved upstream model and realized cost. The plugin's alias-based cost
metrics are disabled.

Configuration changes require a new OpenCode session or service restart. An
existing session retains its stored model selection.

## Deferred OTel plugin root-output fix

The OTel plugin is pinned to `@devtheops/opencode-plugin-otel@2.1.0` (root-output omission originally verified on v2.0.1 on 2026-10-29; v2.1.0 adds `combineReasoningTokens` without changing root-span output). Previously verified on
2026-10-29; upstream `main` is also affected and no option or fixed release
was found). It ends the root `opencode.session` span without `output.value`,
so MLflow shows a blank response preview on an otherwise SUCCESS trace. The
final `opencode.llm` child span does emit `output` and MLflow translates it
correctly; only the root span is affected.

TODO (deferred 2026-10-29): a fixed upstream release or maintained fork must
emit the session's final assistant output before ending the root span. The
fix owner is the upstream plugin, not this setup — do not patch the npm cache
or add Collector I/O mapping. Track and re-evaluate upstream releases
periodically. Keep remediation notes under `~/.local/state/opencode/`, not in
the repository.

Session-level correlation is provided via AgentGateway `frontendPolicies.tracing.attributes` mapping session headers to `mlflow.trace.session`; single-`trace_id` joining is blocked upstream (`anomalyco/opencode#49038`) due to Effect HttpClient overwriting `traceparent`.

This note lives here rather than in `opencode.jsonc` because the dotfiles
manifest tests parse that file with strict `json.loads`, so it is kept
comment-free.

## Git safety

Agents use only `sandbox-git` for Git operations. `git_base()` selects
`git --git-dir="$HOME/.dotfiles" --work-tree="$HOME"` only for exactly `$HOME`,
`~/.dotfiles`, and non-repo `$HOME` subdirectories; otherwise it uses ordinary
Git when a project `.git` directory or linked-worktree `.git` file is present,
including OpenShell where `HOME` lacks `~/.dotfiles`. `sandbox-git start-worktree`
is the single worktree creator (with `--no-fetch` offline mode); linked worktrees
against `~/.dotfiles` are refused, destinations are confined under
`SANDBOX_GIT_WORKTREE_ROOT` (default `~/devel/.worktrees`), and mutating/destructive
`worktree` operations are approval-gated. Raw `git`, `dotfiles-git`, and the former
`sandbox-git-push` path are not part of the implementation workflow.

## GitLab API safety

Agents use `~/.local/bin/sandbox-glab`:

- `sandbox-glab api <endpoint> [--jq <expr>]` for strictly read-only `GET` requests (allowed in `worker.md` and `zweistein.md`).
- `sandbox-glab mutate --method POST|PUT|PATCH|DELETE <endpoint> ...` for approval-gated writes (`ask`).

Raw `glab api*` is denied in `worker.md` and `zweistein.md`.

`sandbox-glab` scrubs host, debug, and config override environment variables (`GITLAB_HOST`, `GITLAB_URI`, `GITLAB_URL`, `GL_HOST`, `GLAB_DEBUG_HTTP`, `GLAB_DEBUG`, `DEBUG`, `GLAB_CONFIG_DIR`) before invoking `glab` (passing auth tokens intentionally to `glab`), and runs built-in `--jq` with a minimal environment (`PATH` and `LC_ALL=C.UTF-8` only) so tokens/secrets are never exposed to `jq`.

See `~/.config/dotfiles/docs/adr/0003-read-only-gitlab-wrapper-and-agent-permission-boundary.md`.

## Local context and oMLX

The local implementation model advertises a 90k context with an 8k compaction
reserve. This intentionally gives `implement-local` more working room than the
previous 60k/16k setup while keeping automatic compaction and pruning enabled.
Keep the oMLX memory guard enabled. If the server still rejects large prefills,
reduce the advertised OpenCode context before weakening the server-side guard.

## Terminal, workspace, and session model

Ghostty is the terminal, Zellij is the workspace/project layer, and OpenCode
holds AI conversations within a project:

```text
Zellij session
│
├── tab: dotfiles
│   ├── pane: OpenCode
│   │   ├── OpenCode session: investigation
│   │   ├── OpenCode session: implementation
│   │   └── OpenCode session: review
│   └── pane: shell/tests
│
├── tab: another project
│   └── ...
```

The main rule is: same checkout and a different AI conversation or task means
an OpenCode session/tab (`Ctrl+n` / `session.new`, switched with `Ctrl+Tab` or
`Ctrl+Shift+Tab`). A different checkout, worktree, or environment means a
Zellij tab/session (`Alt+1/2/3`, `Alt+d`, or `Alt+r`). A Zellij tab per worktree
is created via `sandbox-git start-worktree`; interactive switching uses `~/.local/bin/wt-resolve` via `wt()` in `~/.config/zsh/20-aliases.zsh` — both for dedicated worktree tabs and for multi-session repo tabs
with a bottom `debug` pane. OpenCode native `worktree_create`/`session.move` are
deliberately not used because they bypass `sandbox-git` guards and desync Zellij
`cwd` scope.

Use normal `opencode` by default; it connects to the OpenCode v2 shared
background service. Do not use `--standalone` by default—reserve it for cases
that specifically need process isolation. Zellij keeps `mouse_mode false`, so
Ghostty and OpenCode can handle mouse capture, tab clicks, transcript scrolling,
and text selection. Zellij owns `Alt-*`; applications such as OpenCode own
`Ctrl-*`.
