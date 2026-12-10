# Workspace Guide

## Where You Are

You run inside a Linux sandbox. Your workspace root is `/sandbox`.
Only `/sandbox` and `/tmp` are writable. Everything else is read-only.
Landlock enforces this as a hard_requirement.

## Network

Outbound access is deny-by-default. Two destinations are allowed:
- AgentGateway at `agentgateway.ai-dev.svc.cluster.local:4000` for model calls
- The OTel collector for traces

Do not attempt to reach anything else. There is no general internet.

## Version Control

Use offline plain `git` inside `/sandbox`:
- Safe to run freely: `status`, `diff`, `log`, `show`, `rev-parse`, `ls-files`, `add`, `commit`, `switch`, `branch`
- Ask before destructive local operations: `reset`, `clean`, `restore`, `rebase`, `merge`, branch delete or force moves
- Network operations are denied: `push`, `fetch`, `pull`, `clone`, `ls-remote`, `submodule`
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
