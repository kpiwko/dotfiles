# agent-workflows — OpenShell/Muse live evaluations

26 behavioral cases across 4 suites: `cases/worker-budget-v1/` (4), `reviewer-packet-v1/` (7), `triage-routing-v1/` (12), `glab-wrapper-v1/` (3).

## Layout

- `openshell_runner.py` — session-scoped OpenShell sandbox lifecycle, Muse-only `opencode.json` staging, agent `model:` rewriting, JSONL parsing.
- `eval_scorers.py` — `score_reviewer_packet`, `materialize_triage_case`, `truncate_to_first_delegation`, `score_triage_case`.
- `agent_workflow_checks.py` — pure workspace end-state checks for `worker-budget-v1`.
- `reviewer_packet_contract.py` — verdict/citation/lookup contracts for `reviewer-packet-v1`.
- `cases/worker-budget-v1/` — 4 worker-budget cases.
- `reviewer-packet-v1/` — 7 reviewer-packet cases (fixtures + expectations).
- `triage-routing-v1/` — 12 orchestrator routing cases (`cases.json`).
- `glab-wrapper-v1/` — 3 sandbox-glab wrapper cases (`cases.json`) with local stub isolation (zero GitLab credentials or egress).
- `tests/test_openshell_runner.py` — runner, scorer, and parsing unit tests.
- `tests/test_glab_wrapper_eval.py` — offline unit tests for glab-wrapper cases.
- `tests/test_reviewer_packet_contract.py` — definition-contract and fixture-integrity tests.
- `tests/test_live_evals.py` — live Muse evaluations (skipped offline, selected with `-m live_eval`).
- `tests/fixtures/opencode_2_4_1_events.jsonl` — recorded OpenCode 2.4.1 JSONL fixture.

## Offline tests (default, fast, no cluster)

```text
uv run --project ~/.config/dotfiles pytest ~/.config/dotfiles/evals/agent-workflows/tests -c ~/.config/dotfiles/pyproject.toml --rootdir ~/.config/dotfiles -v
```

Runs contract + runner/scorer unit tests. `conftest.py` skips `live_eval` by default.

## Live Muse evaluations on devcluster

**Prerequisites:** `devcluster-k8s` OpenShell gateway reachable at `https://127.0.0.1:17910` and `AGENTGATEWAY_API_KEY` exported:

```text
set -a; . ~/.config/k8s/.env; set +a
```

The key is passed by reference via `--env-from` and never logged.

**Full 23-case run:**

```text
uv run --project ~/.config/dotfiles pytest ~/.config/dotfiles/evals/agent-workflows/tests/test_live_evals.py -c ~/.config/dotfiles/pyproject.toml --rootdir ~/.config/dotfiles -m live_eval --json-report --json-report-file=~/.local/state/opencode/evals/muse-run.json -v
```

Single-case filtering with `-k <case>` (e.g., `-k small-edit`, `-k reviewer_packet`, `-k triage_routing`).

### Isolation

One disposable session-scoped OpenShell sandbox created via `create-sandbox.sh --config` with a Muse-only `opencode.json`. Live `~/.config/opencode/agents/*.md` are staged with only frontmatter `model:` rewritten to `agentgateway/worker` — host files are untouched. Each case runs in a clean per-case `/sandbox/work/<case>` directory. Strict OpenCode 2.4.1 JSONL parsing: an empty or malformed stream raises `TelemetryError`. `sandbox delete` teardown is guaranteed via the session fixture.

### Clarification

Non-interactive `question`-tool cancellation falls back to text clarification (not a tool event).

### Notes

- Scorecards and JSON reports live outside Git under `~/.local/state/opencode/evals/`.
- Traces land in MLflow experiment 23.
