# Sandbox OpenCode — AGENTS.md

## Environment

- Workspace is `/sandbox` (Linux OpenShell pod). Landlock `hard_requirement` — writable paths `/sandbox` and `/tmp` only.
- Network is deny-by-default: only AgentGateway (`agentgateway.ai-dev.svc.cluster.local:4000`) and OTel collector via REST. No external internet.

Absences: no host `$HOME`, no host dotfiles dir, no forge credentials, no cluster access, no MCP in Stage 2.

## Offline Git

Plain offline `git` inside `/sandbox` only (`status`/`diff`/`log`/`add`/`commit`/`branch`/`switch`). Destructive operations require approval; network git (`push`/`fetch`/`pull`/`clone`/`ls-remote`) is denied. Host handles bundle sync and publication.

## Plans and Specs

Write plans under `/sandbox/.local/state/opencode/plans/YYYY-MM-DD-<name>.md` (also `.local/state/opencode/plans/**`). Do not create `docs/plans/` in the working tree.

## Agents and Skills

Available agents: orchestrator (triage, delegation to @worker/@planner/@reviewer/@architect/@zweistein), worker, reviewer, planner, architect, zweistein. Skill: `code-quality` (offline copy under `config/skills/code-quality/`).

## Documentation Map

Read the narrowest document before changing an area. Keep stage docs current; prefer `~/.config/k8s/openshell/opencode/README.md` and `sandbox-policy.yaml`.

## Secret Hygiene

Never log or commit secrets. `AGENTGATEWAY_API_KEY` is passed by reference (`--env-from`), never by value. Zero host/forge/MCP access from the sandbox.

## Verification

Run `pytest` before claiming success. Report failures honestly.
