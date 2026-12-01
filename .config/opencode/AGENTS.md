# Workspace Instructions

## `$HOME` and dotfiles

The workspace is `$HOME` (`/Users/kpiwko`). Its version control is the bare
Git repository `~/.dotfiles`, with `$HOME` as the work tree. Use `sandbox-git`
for every Git operation in `$HOME`; do not use raw `git` or inspect the bare
repository directly.

Do not search all of `$HOME` for repositories or `.git` directories. Avoid
broad `glob` or recursive `grep` searches rooted at `$HOME`; inspect only named,
bounded paths required by the task.

## Documentation map

Read the narrowest document before changing an area:

| Area | Canonical document |
| --- | --- |
| OpenCode, agents, providers, models | `~/.config/opencode/README.md` |
| OpenCode policy modules | `~/.config/opencode/policies/README.md` |
| Kubernetes AI stack | `~/.config/k8s/README.md` |
| OpenShell gateway | `~/.config/k8s/openshell/README.md` |
| OpenShell sandbox for OpenCode | `~/.config/k8s/openshell/opencode/README.md` |
| Caddy reverse proxy and TLS | `~/.config/caddy/README.md` |
| Top-level setup and roles | `~/.config/dotfiles/README.md` |

These documents are repository state. Keep them current instead of relying on
session history.

## Plans and Specs Location

Planning and execution-tracking artifacts never live in a working tree. Write them
under `~/.local/state/opencode/`, which is ignored by the dotfiles repository:

| Artifact | Path |
| --- | --- |
| Implementation plan | `~/.local/state/opencode/plans/YYYY-MM-DD-<name>.md` |
| Superpowers spec | `~/.local/state/opencode/specs/YYYY-MM-DD-<name>-design.md` |
| Execution ledger / task reports | `~/.local/state/opencode/sdd/<plan-name>/` |

This applies in every repository, including `$HOME` and `devel/*`: do not create
`docs/plans/` or `docs/superpowers/` in a project, and do not treat a plan as
repository history. Plans that must be durable as project knowledge belong in a
design document or ADR the team chose to keep, not in a session artifact.
