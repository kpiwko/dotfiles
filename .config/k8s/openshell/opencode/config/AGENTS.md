# Sandbox OpenCode

Environment identity: HOME=/sandbox inside Linux OpenShell pod. Landlock hard_requirement with writable paths /sandbox and /tmp only. Network deny-by-default egress: only agentgateway and otel-collector via REST.

Absences: no host $HOME, no ~/.dotfiles, no forge credentials, no cluster access, no external internet, no MCP in Stage 2.

Local offline git discipline: plain offline local `git` inside /sandbox (status/diff/log/add/commit/branch/switch) allowed; destructive operations require ask; network git (push/fetch/pull/clone/ls-remote) denied.

Plan path: /sandbox/.local/state/opencode/plans/YYYY-MM-DD-<name>.md (also .local/state/opencode/plans/**).

Agents: orchestrator (primary, agentgateway-gemini/architect), worker (agentgateway/worker), reviewer (agentgateway/reviewer), planner (agentgateway-gemini/architect), architect (agentgateway-gemini/architect), zweistein (agentgateway-gemini/omnipower). Skill: code-quality (offline copy).

Verification and secret honesty: run pytest, never leak credentials, report failures honestly.
