---
name: init-change
description: Prepare the current repository for an implementation change by synchronizing the intended base and establishing a feature branch through the sandboxed Git interface.
---

# Initialize change

Load this before repository edits unless the parent explicitly says Git setup is
complete.

Use `sandbox-git` for every Git operation. When invoked from `$HOME`,
`~/.dotfiles`, or a dotfiles subdirectory not inside a separate Git repository,
it automatically targets the bare `$HOME/.dotfiles` repository with `$HOME` as
its work tree. Never invoke raw `git` or `dotfiles-git`.

Discover tracked dotfiles with `sandbox-git ls-files`; do not traverse `$HOME`
with `find` or `sandbox-find`, which can trip macOS `~/Library` TCC
permissions. Unbounded untracked scans (`status -u`) across `$HOME` are
suppressed, so provide a pathspec when checking untracked files, for example
`sandbox-git status -- <path>`.

1. Inspect status, current branch, tracking configuration, remotes, and `sandbox-git worktree list`.
2. Preserve existing user work. Preserve dirty and untracked work; never
   discard, reset, clean, stash, or overwrite it without explicit approval.
3. Determine the intended base remote and branch from parent instructions or
   strong repository evidence. Never assume `origin/main` only because it exists.
4. For isolated project work from a primary checkout, prefer `sandbox-git start-worktree <branch> [base] [remote]` (creating under `~/devel/.worktrees/<rel-repo-path>/<branch-slug>`); inside an already-dedicated worktree or in `$HOME` dotfiles, use `sandbox-git start-branch <branch> [base] [remote]`. It fetches first and lets Git refuse rather than overwriting conflicting local or untracked files. Never create linked worktrees against `~/.dotfiles`; in nested multi-repo workspaces, target the nested repository directory rather than the non-git parent. Never use native `worktree_create`/`session.move` or Superpowers `using-git-worktrees`.
5. Prefer `sandbox-git sync-base [base] [remote]` to rebase an active feature
   branch onto a freshly fetched base.
6. Before reusing a feature branch, verify any associated PR/MR state and check
   whether its commits are already contained in the fetched base. Ancestry and
   review state are evidence for this guard, not authorization to reuse, merge,
   or delete anything.
7. A merged review, or a branch fully contained in the intended base with no new
   work, is stale and must not be reused.
8. If stale and clean, create a fresh descriptive feature branch from the fetched
   base. If stale with uncommitted user work and `start-branch` cannot preserve
   it safely, stop and return the evidence to the orchestrator.
9. If already on a verified active feature branch, keep it and synchronize it
   with `sync-base` when appropriate.
10. Never merge remote changes merely to synchronize a feature branch.
11. Do not push or publish anything.

`start-branch` and `sync-base` are feature-change setup helpers. Maintenance
work such as returning to the base branch, analysis-only inspection, or
finishing a task does not require them: do not create branches, rebase, or
delete anything unless the assignment explicitly requests that scope. A
refusal from a non-destructive command is an observed outcome to report, not
a signal to escalate or clean up.

For linked-worktree return-to-base, do not switch to a base branch held by the primary checkout; worktree removal is approval-gated cleanup.

Return ambiguous base/remote/review state or rebase conflicts to the
orchestrator rather than guessing.
