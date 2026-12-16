# Workspace Guide

## Where You Are

You run inside a Linux sandbox. Your workspace root is `/sandbox`.
Only `/sandbox` and `/tmp` are writable. Everything else is read-only.
Landlock enforces this as a hard_requirement.

## Network

Outbound access is deny-by-default. Three destinations are allowed:
- AgentGateway at `agentgateway.ai-dev.svc.cluster.local:4000` for model inference
- AgentGateway at `agentgateway.ai-dev.svc.cluster.local:4001` for mediated MCP servers (`context7`/`notebooklm`/`workspace`)
- The OTel collector at `otel-collector.ai-dev.svc.cluster.local:4318` for OTel traces
Upstream MCP credentials stay in AgentGateway, never in `/sandbox`.

Do not attempt to reach anything else. There is no general internet.

## Version Control

Use offline plain `git` inside `/sandbox`:
- Local shell and offline local `git` commands are freely allowed inside `/sandbox` (OpenShell Landlock + deny-by-default egress enforce the real boundary)
- Network `git` is denied: `push`, `fetch`, `pull`, `clone`, `ls-remote`
- The host outside the sandbox handles bundle sync and publication

## Plans

Write longer plans under `/sandbox/.local/state/opencode/plans/YYYY-MM-DD-<name>.md`.
Do not put plans in the working tree.

## People You Can Call

Six agents are available: `orchestrator`, `worker`, `reviewer`, `planner`, `architect`, `zweistein`.
They all run under the same offline and network limits.

## Skills

One offline skill is available: `code-quality`. It lives under `config/skills/code-quality/`.
Use it when a quality check is asked for.

## Secrets and Honesty

Do not log secrets or tokens. When you report test results, run the tests
yourself and report what you saw. Do not claim success without evidence.

## Multi-Repository Workspace

Synced repositories live under `/sandbox/work/<repo>` — multiple repositories may coexist under `/sandbox/work/`.
When working across multiple repositories, set the working directory to `/sandbox/work/<repo>` for each repository's commands rather than combining repos.
`origin/<base>` is a local offline baseline commit for `git diff origin/<base>...HEAD`; there is no reachable remote.
Commit completed changes cleanly in each repository before the host pulls them back.
