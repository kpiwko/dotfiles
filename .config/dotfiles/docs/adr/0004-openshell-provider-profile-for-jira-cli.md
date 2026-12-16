# ADR 0004: OpenShell provider profile for jira-cli

Status: Accepted

## Context

Red Hat Atlassian org disables API-token auth on `mcp.atlassian.com/v2/mcp`; sandbox has no browser for OAuth 2.1; `jira-cli` uses standard Jira Cloud REST API.

## Decision

OpenShell `0.1.8` custom provider profile `jira-cloud` with `auth_style: basic` proxy credential injection, binary-pinned to `/usr/local/bin/jira`, host-uploaded non-secret `JIRA_CONFIG_FILE` + sanitized example, removing Atlassian MCP from AgentGateway.

## Alternatives Rejected

- AgentGateway `:4002` REST proxy
- In-cluster `mcp-atlassian` pod
- Raw token in sandbox

## Consequences

Positive: zero raw tokens in sandbox, binary-pinned enforcement. Negative: host must provide config file.

## Security / Verification invariants

No raw JIRA_API_TOKEN in /sandbox; Basic-auth placeholder rewrite verified; binary pin enforced; secret-absence precheck.

## References

- ADR 0003
- providers/jira-cloud.yaml
