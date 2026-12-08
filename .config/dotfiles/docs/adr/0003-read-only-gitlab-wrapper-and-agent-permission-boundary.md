# ADR 0003: Read-only GitLab wrapper and agent permission boundary

Status: Accepted

## Context

4-day MLflow trace audit (2026-12-03–2026-12-07, Experiment 23, 355 traces / 61 sessions / 417 shell spans): 89 `glab api` calls — 86 GETs / 3 mutations, 52 piped mostly into `python3 -c`, 6 failed `--jq` attempts on `glab 1.133.0`, 28 chained. Mutation triggers in `glab 1.133.0`: `-f`/`-F`/`--form`/`--input`, `@<file>` file reads, `--hostname`/env overrides, `GLAB_DEBUG_HTTP`, GraphQL POST. `glab ci *` over-granted. Lesson from `sandbox-git`: deny on raw command prevents prompt-fatigue fallback.

## Decision

Wrapper contract: `sandbox-glab api` vs `mutate`, allowlist parser, forced `--method GET -- <endpoint>`, post-substitution endpoint validation, GraphQL blocking (note on `group%2Fgraphql` fail-closed tradeoff), 8 scrubbed host/debug/config env vars, `--jq` scrubbed env with `--` before filter, `glab` non-zero exit propagation. AGENTS.md/worker.md/zweistein.md permissions — zweistein.md receives both read-only/forge parity AND standard test-runner parity matching worker.md. Host cooperating-agent guardrail vs OpenShell adversarial sandbox threat model.

## Rationale

Prevent accidental mutations via read-only wrapper while allowing intentional mutations through explicit mutate subcommand.

## Consequences

Positive: safe defaults. Negative: extra flag for mutations. Trade-offs: strict allowlist.

## Constraints

Must work with glab 1.133.0 placeholder support.

## Alternatives Considered

Raw `glab api` frontmatter globs — `*-f*` collides with `balor-fianna` and short-flag bundling bypasses it; keeping raw `glab api` at ask; waiting for OpenShell.

## Implementation Guidance

See sandbox-glab source and tests.
