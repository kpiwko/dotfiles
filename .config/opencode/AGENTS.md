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
| Dotfiles ADRs | `~/.config/dotfiles/docs/adr/` |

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

## Git worktrees

- Canonical layout: `~/devel/.worktrees/<rel-repo-path>/<branch-slug>` (fallback `<repo-name>/<branch-slug>` for repositories outside `~/devel`; overridable via `SANDBOX_GIT_WORKTREE_ROOT`).
- Single interface: `sandbox-git start-worktree` — do not use OpenCode native `worktree_create`/`worktree_remove`/`session.move` or Superpowers `using-git-worktrees`.
- `~/.dotfiles` (`$HOME`) remains single-worktree (`sandbox-git start-branch`); isolated/parallel/OpenShell dotfiles work uses a standalone clone under `~/devel/`.
- Multi-repo workspaces without a root `.git` (e.g. `~/devel/project/dependency-a`): invoke `sandbox-git` inside the target nested repository, never the non-git parent.
- Interactive navigation in the shell uses `~/.local/bin/wt-resolve` + thin `wt()` in `~/.config/zsh/20-aliases.zsh` (no `wt-open`, depth-1 workspace listing, refuses `$HOME`).
- See `~/.config/dotfiles/docs/adr/0001-git-worktrees-and-openshell-boundary.md` for the full boundary contract.

## GitLab API (`sandbox-glab`)

- Use `sandbox-glab api <endpoint> [--jq <expr>]` for all read-only GitLab API queries (do not invoke raw `glab api`, which is denied; do not pipe GitLab JSON into `python3 -c` — use `sandbox-glab api ... --jq` or `jq`).
- Use `sandbox-glab mutate --method POST|PUT|PATCH|DELETE <endpoint> ...` for approval-gated GitLab API mutations.
- If a raw `glab api` call is denied by permissions (even if referenced by a project-local skill), redo the operation through `sandbox-glab api` (reads) or `sandbox-glab mutate` (approved writes) instead of working around the denial.
- Do not append `2>&1` to `sandbox-glab api` calls (the shell tool already captures stdout and stderr, and `>` triggers the file-redirect prompt), and slice trace output with `head`, `tail`, or `grep` rather than `sed -n` (which requires approval).
- See `~/.config/dotfiles/docs/adr/0003-read-only-gitlab-wrapper-and-agent-permission-boundary.md` for the full contract.
