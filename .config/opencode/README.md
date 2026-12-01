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

## Implementation agents

- `worker` uses the AgentGateway `worker` alias.
- `planner` uses the AgentGateway `architect` alias.
- `reviewer` uses the AgentGateway `reviewer` alias.

The primary orchestrator and default root model use
`agentgateway-gemini/architect`.

## AgentGateway inference boundary

OpenCode uses two providers that target the same AgentGateway deployment and
authenticate with `AGENTGATEWAY_API_KEY`:

- `agentgateway` uses `AGENTGATEWAY_BASE_URL` (`/v1`, OpenAI-compatible) for
  `supercoder`, `worker`, `reviewer`, and `illusionist`.
- `agentgateway-gemini` uses `AGENTGATEWAY_GEMINI_BASE_URL` (`/v1beta`) and the
  native Gemini API for `omnipower`, `architect`, and `spade`. This avoids
  OpenAI-format translation during chained Gemini function calls while
  preserving AgentGateway routing and telemetry.

Vertex is the primary route: `supercoder` targets Claude Opus 5.5, `omnipower`
targets Gemini 4 Carbon, `architect` targets Gemini 4 Neon, `spade` targets
Gemini 4 Hydrogen, and `reviewer` targets Claude Sonnet 5.5, each with the
matching EnMaaS model as a lower-priority backup where one exists. `worker`
uses the free EnMaaS Muse model, and `illusionist` remains on EnMaaS DeepSeek
V4.1 Flash.

AgentGateway keeps its SQLite request database on its own PVC. MLflow remains
the telemetry backend through the existing OpenTelemetry collector and is not
used for inference. The OpenCode OTel plugin propagates W3C trace context to
both providers and records session/tool workflow spans; AgentGateway records
the resolved upstream model and realized cost. The plugin's alias-based cost
metrics are disabled.

Configuration changes require a new OpenCode session or service restart. An
existing session retains its stored model selection.

## Deferred OTel plugin root-output fix

The OTel plugin is `@devtheops/opencode-plugin-otel` v2.0.1 (latest verified
2026-10-29; upstream `main` is also affected and no option or fixed release
was found). It ends the root `opencode.session` span without `output.value`,
so MLflow shows a blank response preview on an otherwise SUCCESS trace. The
final `opencode.llm` child span does emit `output` and MLflow translates it
correctly; only the root span is affected.

TODO (deferred 2026-10-29): a fixed upstream release or maintained fork must
emit the session's final assistant output before ending the root span. The
fix owner is the upstream plugin, not this setup — do not patch the npm cache
or add Collector I/O mapping. Track and re-evaluate upstream releases
periodically; a remediation plan exists in the local working tree only
(`.config/dotfiles/docs/plans/2026-10-26-opencode-mlflow-investigation-remediation.md`,
untracked) and is not part of this repository's committed documentation.

This note lives here rather than in `opencode.jsonc` because the dotfiles
manifest tests parse that file with strict `json.loads`, so it is kept
comment-free.

## Git safety

Agents use only `sandbox-git` for Git operations. It selects
`git --git-dir="$HOME/.dotfiles" --work-tree="$HOME"` when invoked from exactly
`$HOME`, and ordinary Git in other repositories. Raw `git`, `dotfiles-git`, and
the former `sandbox-git-push` path are not part of the implementation workflow.
Destructive `sandbox-git` forms remain approval-gated by agent permissions.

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
Zellij tab/session (`Alt+1/2/3`, `Alt+d`, or `Alt+r`).

Use normal `opencode` by default; it connects to the OpenCode v2 shared
background service. Do not use `--standalone` by default—reserve it for cases
that specifically need process isolation. Zellij keeps `mouse_mode false`, so
Ghostty and OpenCode can handle mouse capture, tab clicks, transcript scrolling,
and text selection. Zellij owns `Alt-*`; applications such as OpenCode own
`Ctrl-*`.
