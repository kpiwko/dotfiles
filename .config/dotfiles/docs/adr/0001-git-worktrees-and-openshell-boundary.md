# ADR: Git Worktrees and OpenShell Sandbox Boundary

## Status

Accepted

## Context

Work across repositories under `~/devel/` increasingly benefits from parallel isolated checkouts (concurrent feature branches, code review alongside active edits, and staging tasks for future OpenShell sandbox execution) without disturbing the primary checkout or duplicating full clones.

The workstation setup imposes four structural constraints that an ad-hoc Git worktree workflow would violate:

1. **Bare `$HOME` dotfiles repository (`~/.dotfiles`)**: `$HOME` is the live work tree for `~/.dotfiles` (`--git-dir=$HOME/.dotfiles --work-tree=$HOME`) and holds active runtime configuration (OpenCode, `sandbox-git`, Zellij, Caddy, Kubernetes scripts). Linked worktrees against `~/.dotfiles` create live-config split-brain, bare-`HEAD` conflicts, and `.git` pointer hazards under `$HOME`.
2. **Guarded Git wrapper (`sandbox-git`) and agent permissions**: All agent Git operations route through `~/.local/bin/sandbox-git`, enforced by agent frontmatter permissions (`worker.md`, `zweistein.md`, `orchestrator.md`). Previously `sandbox-git` forwarded `worktree` subcommands unguarded, `worker.md` contained a blanket `allow` on `sandbox-git worktree *` with no `ask` carve-outs for destructive forms (`remove --force`, `prune`, `add -B`), and `git_base()` failed when `cwd == HOME` and `~/.dotfiles` does not exist (as in OpenShell, where `HOME=/sandbox`).
3. **Competing worktree managers**: OpenCode v2 exposes built-in `tools.opencode.worktree_*` and `tools.opencode.session.move`, and the Superpowers plugin includes `using-git-worktrees`. Both bypass `sandbox-git`, ignore `~/.dotfiles` and protected-branch guards, and break the Zellij/OpenCode `cwd` alignment documented in `~/.config/opencode/README.md` and `cli.json` (`tabs.scope: "cwd"`).
4. **OpenShell Kubernetes sandbox boundary (`~/.config/k8s/openshell/opencode/`)**: Sandboxes run in Linux Kubernetes pods with `HOME=/sandbox`, `landlock.compatibility: hard_requirement` (writes restricted to `/sandbox`, `/tmp`, `/dev/null`), deny-by-default egress (only AgentGateway and OTEL collector from `/usr/local/bin/opencode`), and no host `$HOME` mount or forge credentials. A linked worktree's `.git` pointer file (`gitdir:` referencing a host parent `.git/worktrees/<name>` and `commondir`) cannot function across this boundary and must never share a writable `.git` common directory with a sandbox.

## Decision

### 1. Repository scope and `$HOME` dotfiles exclusion

- Linked Git worktrees are supported for normal, non-bare project repositories (primarily under `~/devel/`).
- The `$HOME` dotfiles repository (`~/.dotfiles`) remains strictly single-worktree in `$HOME`, using branch-based workflows (`sandbox-git start-branch`).
- `sandbox-git` refuses all mutating worktree operations (`start-worktree`, `worktree add`, `worktree remove`, `worktree prune`, `worktree move`, `worktree lock`, `worktree unlock`, `worktree repair`) when targeting `~/.dotfiles`.
- Isolated, parallel, or OpenShell-sandboxed work on dotfiles must use a standalone normal clone under `~/devel/`, never a linked worktree of `~/.dotfiles`.

### 2. Canonical worktree lifecycle owner (`sandbox-git`)

- `sandbox-git` is the single canonical lifecycle and policy boundary for host Git worktrees.
- Add a guarded subcommand `sandbox-git start-worktree` as the canonical host worktree creator. It refuses `~/.dotfiles`, enforces protected-branch checks matching `start-branch`, rejects force/overwrite flags, resolves the destination inside the canonical worktree root with path confinement, fetches `<remote> <base>` by default (unless `--no-fetch` is supplied), and creates a non-tracking feature branch via `git worktree add --no-track -b <branch> <dest> <remote>/<base>`.
- Worktree lifecycle is explicit—sessions never auto-create worktrees.
- Agents and workflows must **not** invoke OpenCode's native `tools.opencode.worktree_create`, `tools.opencode.worktree_remove`, or `tools.opencode.session.move`, nor Superpowers' `using-git-worktrees` skill.

### 3. Canonical host worktree directory layout

- Default worktree base root: `$HOME/devel/.worktrees`, overridable via `SANDBOX_GIT_WORKTREE_ROOT` (no hardcoded macOS user paths).
- Default development root for relative-path preservation: `$HOME/devel`.
- Destination path rules (derived from the repository's canonical primary root via `--git-common-dir`):
  - For repositories inside `~/devel`: `<worktree-root>/<rel-repo-path>/<branch-slug>` (preserving relative paths to prevent collisions across nested multi-repo workspaces such as `project/dependency-a`).
  - For repositories outside `~/devel`: `<worktree-root>/<repo-name>/<branch-slug>`.
- `<branch-slug>` deterministically normalizes branch names into a safe single path segment (no traversal, control characters, or path escapes), verified to remain strictly under `<worktree-root>` after path canonicalization.

### 4. Workspace, Zellij, and `wt` shell helper model

- Preserve the established workspace boundary: same worktree + different AI conversation = OpenCode session/tab (`Ctrl+n`); different worktree = Zellij tab with its own OpenCode pane and bottom shell/`debug` pane anchored to that worktree.
- Provide a repo/workspace-scoped zsh helper `wt` (no `wt-open` multiplexer wrapper):
  - Inside a Git repository (primary checkout or linked worktree), `wt` scopes to that repository via `--git-common-dir`.
  - Inside a non-Git workspace directory (e.g., `~/devel/project`), `wt <subdir>` targets that nested repository, and bare `wt` lists worktrees across depth-1 nested repositories (`*/.git`) only.
  - `wt` explicitly refuses to scan `$HOME` or `~/.dotfiles`.

### 5. OpenShell sandbox compatibility boundary

- The current OpenShell stage (`~/.config/k8s/openshell/opencode/` — `sandbox-policy.yaml`, `create-sandbox.sh`, `opencode.json`) remains unchanged.
- A host linked worktree serves as the 1:1 host-side isolation, staging, and publication counterpart to a future per-task OpenShell sandbox.
- Raw linked worktrees and host `.git` common directories must **never** be uploaded as pointer checkouts or mounted across the OpenShell Landlock boundary.
- Future sandbox repository transfer will use a decoupled, self-contained materialization:
  - **Inbound (Host -> Sandbox)**: create a `git bundle` from the host worktree (base + feature branch), upload via `openshell sandbox upload`, and `git clone` offline into a standalone normal repository under `/sandbox` (zero host paths, zero host hooks, zero credentials, zero network egress).
  - **In-sandbox**: execute offline local Git operations only.
  - **Outbound (Sandbox -> Host)**: export commits as a `git bundle` (or patches), download to the host, verify, and fetch/fast-forward into the matching host worktree's feature branch—never directly into a protected branch. Host-side `sandbox-git` + `gh`/`glab` retain sole ownership of remote publication and forge credentials.
- Immediate `sandbox-git` portability changes in scope now:
  - Fix `git_base()` so local `.git` detection precedes the `$HOME`/`~/.dotfiles` fallback and handles environments without `~/.dotfiles` (such as `HOME=/sandbox`).
  - Add `--no-fetch` offline mode to `sandbox-git` branch/worktree helpers so they operate without network egress against local refs.
  - Defer the `git bundle` sandbox sync script to the next OpenShell stage.

### 6. Security hardening

- Close the blanket `sandbox-git worktree *` allow rule in `~/.config/opencode/agents/worker.md` under last-match-wins precedence:
  - Allow read-only `sandbox-git worktree list*` and guarded `sandbox-git start-worktree*`.
  - Require explicit human approval (`effect: ask`) for raw mutating/destructive `sandbox-git worktree` subcommands (`add*`, `remove*`, `prune*`, `move*`, `unlock*`).
  - Align `~/.config/opencode/agents/zweistein.md` with the same worktree permission boundary.
- Enforce `~/.dotfiles` refusal, protected-branch protection, and path confinement inside `sandbox-git` itself as defense in depth rather than relying solely on agent permission globs.

## Rationale

- **Single policy choke point**: Routing worktree creation through `sandbox-git` preserves uniform protected-branch, `~/.dotfiles`, and approval enforcement that OpenCode's native `worktree_*` tools and Superpowers' `using-git-worktrees` would bypass.
- **External canonical root with relative-path namespacing**: Placing worktrees outside primary checkouts eliminates recursive scanning by `rg`/`grep`/`glob`, test runners, compilers, and `.gitignore` leaks, while preserving `<rel-repo-path>` avoids collisions in nested multi-repo workspaces.
- **Strict sandbox isolation**: Sharing a `.git` common directory with a sandbox would allow a compromised sandbox process to plant `.git/hooks/*` or modify `.git/config` (`core.hooksPath`, `core.fsmonitor`, `core.sshCommand`) for host code execution, and cannot satisfy OpenShell's Landlock `hard_requirement` anyway. Decoupled `git bundle` materialization keeps sandboxes offline, self-contained, and credential-free while giving each sandbox a clean 1:1 host worktree for review and publication.
- **Preserved terminal/session ergonomics**: Explicit worktree lifecycle plus a scoped `wt` helper keeps OpenCode's `tabs.scope: "cwd"` synchronized with Zellij panes and avoids worktree/build-cache sprawl on read-only sessions.

## Consequences

### Positive

- Parallel task isolation in `~/devel/*` without polluting primary repositories or duplicating full clones.
- Elimination of an existing unapproved destructive Git permission gap (`worker.md`'s `sandbox-git worktree *`).
- Clean forward compatibility with OpenShell sandboxes: the same `sandbox-git`, skills, and agent contracts work inside both host linked worktrees and standalone `/sandbox` clones.
- Safe multi-repo workspace ergonomics via `wt` without `$HOME` traversal or macOS TCC prompts.

### Negative / Trade-offs

- Agents cannot automatically spin up ad-hoc worktrees via OpenCode's built-in `worktree_create` / `session.move` UI tools; worktree creation is an explicit step.
- Worktree removal and cleanup remain human-approved operations rather than automatic post-merge teardown.
- Sandbox transfer (in the next OpenShell stage) requires explicit bundle sync steps rather than live filesystem sharing, trading instant file visibility for strict Landlock and host-security isolation.

## Constraints

- Never weaken OpenShell `landlock.compatibility: hard_requirement`, widen egress in `sandbox-policy.yaml`, or mount host `$HOME` or shared `.git` directories into sandboxes.
- Never allow mutating `worktree` operations against `~/.dotfiles`.
- Never hardcode host-specific absolute paths (such as `/Users/<user>`) in `sandbox-git`, `wt`, or skills; derive paths from `$HOME` and environment overrides.
- All scripts and skills must treat `.git` as an opaque entry (directory or pointer file) and resolve paths via `sandbox-git rev-parse --show-toplevel`, `--git-dir`, and `--git-common-dir`.
- Maintain strict last-match-wins permission ordering in agent frontmatter, verified by `tests/test_git_workflow_contracts.py`.
- Leave the pre-existing `worker.md` 14-vs-3 skill test mismatch out of scope for this change.

## Alternatives Considered

1. **Adopt OpenCode v2 native `worktree_create` / `session.move` tools**: Rejected because they run raw Git outside `sandbox-git` (bypassing `~/.dotfiles` and protected-branch guards), ignore shell approval boundaries, and shift OpenCode's `cwd` independently of sibling Zellij panes.
2. **Repo-local `.worktrees/` inside each repository (Superpowers default)**: Rejected because nested checkouts risk accidental inclusion by search tools, test runners, compilers, linters, and `.gitignore` oversights, and complicate path confinement.
3. **Mount or upload linked worktrees into OpenShell (including with `worktree.useRelativePaths = true`)**: Rejected because linked worktrees still reference an external `.git` common directory outside `/sandbox`, violating Landlock `hard_requirement` and exposing host `.git/hooks` and `.git/config` to sandbox tampering.
4. **Allow linked worktrees of `~/.dotfiles`**: Rejected due to live `$HOME` runtime split-brain, bare-`HEAD` conflicts, and `sandbox-git` discovery/`$HOME`-guard interference.

## Implementation Guidance

1. **Persist this ADR** at `~/.config/dotfiles/docs/adr/0001-git-worktrees-and-openshell-boundary.md`.
2. **`~/.local/bin/sandbox-git`**: Fix `git_base()` for `HOME` without `~/.dotfiles`; guard mutating `worktree` subcommands; implement `start-worktree` and `--no-fetch` offline mode; cover with offline tests in `tests/test_sandbox_git.py`.
3. **Agent permissions and instructions**: Harden `worker.md` and `zweistein.md` worktree permissions; update `AGENTS.md`, `README.md`, `orchestrator.md`, `planner.md`, `init-change`, and `publish-change`; verify with `tests/test_git_workflow_contracts.py`.
4. **Shell helper (`wt`)**: Provide `~/.local/bin/wt-resolve` + thin `wt()` in `~/.config/zsh/20-aliases.zsh` with `--git-common-dir` repo scoping, depth-1 `*/.git` workspace listing, and `$HOME` refusal; test with `tests/test_wt_zsh.py`.
5. **OpenShell stage**: Keep `create-sandbox.sh`, `sandbox-policy.yaml`, and `opencode.json` unchanged in this wave; document the forward contract in `~/.config/k8s/openshell/opencode/README.md`.
