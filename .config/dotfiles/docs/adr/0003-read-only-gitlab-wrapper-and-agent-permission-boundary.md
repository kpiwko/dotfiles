# ADR 0003: Read-Only GitLab Wrapper and Agent Permission Boundary

## Status
Accepted

## Context
4-day MLflow trace audit 2026-12-03 to 2026-12-07: 355 traces / 417 shell calls. glab api was #1 shell command (89 calls, 96.6% GET, 3.4% mutations), 52/89 piped into python3 -c because glab 1.133.0 lacks --jq and jq wasn't allowed. glab ci * over-grant in worker.md. Lessons from sandbox-git: hard deny beats ask.

## Decision
- Unified wrapper ~/.local/bin/sandbox-glab (Python stdlib fail-closed) with api (GET only, allow) and mutate (--method POST|PUT|PATCH|DELETE, ask). Scrubbed env, --hostname blocked, built-in --jq.
- Raw glab api* -> deny in worker.md and zweistein.md with recovery guidance.
- Narrow glab ci * to get/list/status/trace*, glab mr note* to ask, allow jq*, tr*, cut*, limactl list*, keep python3/sh/sed/curl/sort/uniq/cp/pip/sleep/for/raw jira at ask and find* at deny. zweistein.md to read-only parity.
- Threat model: host permissions are cooperating-agent guardrail not OS sandbox (make*/uv run */pytest*/edit "*" allowed), durable alongside OpenShell (ADR 0001 §5).

## Rationale / Consequences / Constraints / Alternatives
See full spec in task description. Alternatives: naive globs, keep at ask, wait for OpenShell - all rejected.

## Implementation Guidance
Implement sandbox-glab, harden agents, add tests.
