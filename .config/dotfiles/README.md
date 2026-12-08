# Dotfiles configuration

This repository is a bare Git work tree rooted at `$HOME`. It tracks the shared
shell, terminal, editor, AI, and local-infrastructure configuration. See
[The best way to store your dotfiles](https://www.ackama.com/articles/the-best-way-to-store-your-dotfiles-a-bare-git-repository-explained/)
for the bare-repository model.

Every machine gets the same base configuration. Optional host **roles** add
machine-specific software and services on top.

## Documentation map

Start with the narrowest document that covers the task:

| Area | Canonical document |
| --- | --- |
| OpenCode, agents, providers, models | `.config/opencode/README.md` |
| OpenCode policy modules | `.config/opencode/policies/README.md` |
| Kubernetes AI stack (Lima/k3s) | `.config/k8s/README.md` |
| OpenShell gateway | `.config/k8s/openshell/README.md` |
| OpenShell sandbox for OpenCode | `.config/k8s/openshell/opencode/README.md` |
| Caddy reverse proxy and TLS | `.config/caddy/README.md` |
| Architecture decision records (ADRs) | `.config/dotfiles/docs/adr/` |

Agent instructions live in `.config/opencode/AGENTS.md`.

## Initialize the repository

```zsh
git init --bare "$HOME/.dotfiles"
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" remote add origin git@github.com:kpiwko/dotfiles.git
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" fetch origin
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" branch --set-upstream-to=origin/main main
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" config --local status.showUntrackedFiles no
```

Install the repository on a different machine:

```zsh
cd $HOME
echo ".dotfiles" >> .gitignore
git clone --bare git@github.com:kpiwko/dotfiles.git "$HOME/.dotfiles"
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" config --local status.showUntrackedFiles no
git --git-dir="$HOME/.dotfiles" --work-tree="$HOME" checkout
```

After checkout, `sandbox-git` is the normal Git entry point for agents. It
targets the bare `$HOME` dotfiles repository (`~/.dotfiles`, work tree `$HOME`)
when invoked from `$HOME` or a non-repository subdirectory of `$HOME`, and
targets normal Git (including linked worktrees) when invoked from project
repositories.

## Machine-specific git config

Machine-specific settings (for example a CodeRabbit machine ID) go in
`~/.gitconfig.local`, which is included via
`[include] path = ~/.gitconfig.local` but is not tracked.

```zsh
cat > ~/.gitconfig.local << 'EOF'
[coderabbit]
	machineId = cli/<your-machine-id>
EOF
```

## Brew

Capture the current Brew dependencies:

```zsh
brew bundle dump --force --file=~/.config/Brewfile
```

Restore them on another machine:

```zsh
brew bundle --file=~/.config/Brewfile
```

## Host roles

A machine opts into additional, non-exclusive roles:

- `dev`: local development workstation (Caddy reverse proxy, local TLS,
  developer tools).
- `ai-server`: dedicated AI server (Caddy with Cloudflare DNS-01 TLS, local
  LLM and tracing backends).
- `cluster`: local Kubernetes development environment (Lima/k3s with rootless Podman, MLflow
  telemetry, AgentGateway, and MCP servers).

Manage roles with the `dotfiles-role` helper:

```zsh
dotfiles-role enable dev          # enable local dev workstation role
dotfiles-role enable cluster      # enable Kubernetes cluster role
dotfiles-role enable ai-server    # enable AI server role
dotfiles-role disable ai-server   # turn a role off
dotfiles-role list                # show roles enabled on this machine
dotfiles-role has dev             # exit 0/1, check if a role is enabled
```

Role state lives in `~/.config/dotfiles/roles`, an untracked, per-machine file.

## OpenCode and AI agents

OpenCode configuration is under `~/.config/opencode/`:

- configuration: `~/.config/opencode/opencode.jsonc`
- agents: `~/.config/opencode/agents/`
- skills: `~/.config/opencode/skills/`
- sandbox commands: `sandbox-find`, `sandbox-git`, and `sandbox-glab`

See `.config/opencode/README.md` for the provider boundary, agents, skills,
ADRs, model routing, and verification steps.

## Kubernetes cluster role

The `cluster` role creates a single-node Lima/k3s environment managed by the
`devcluster` CLI. It hosts both k3s and rootless Podman in the same Lima VM
(requires `lima` and `podman` on the host; run `devcluster sync-config` after
upgrading the tracked Lima config). It deploys MLflow, AgentGateway, MCP servers, and the
Agent Sandbox core add-on pinned `v1.0.10`.

```zsh
dotfiles-role enable cluster
devcluster create
devcluster up
devcluster status
```

See `.config/k8s/README.md` for manifests, ports, OAuth, telemetry,
troubleshooting, and the full service inventory.

## Caddy reverse proxy

The `dev`, `cluster`, and `ai-server` roles can install Caddy as a local reverse
proxy with internal TLS or Cloudflare DNS-01 certificates.

```zsh
cp ~/.config/caddy/env/cloudflare.env.example ~/.config/caddy/env/cloudflare.env
chmod 600 ~/.config/caddy/env/cloudflare.env
$EDITOR ~/.config/caddy/env/cloudflare.env   # set CF_API_TOKEN and ACME_EMAIL
dotfiles-caddy-install
```

See `.config/caddy/README.md` for architecture, site layout, credential
handling, upgrades, and the opt-in OpenShell front.

## Local secrets

Never commit machine-local credentials:

- `~/.gitconfig.local` and `~/.config/dotfiles/roles` are untracked under
  `$HOME`, protected by a directory `.gitignore` as a safety net.
- `~/.config/caddy/env/*.env` is ignored by `.config/caddy/.gitignore`; only
  `cloudflare.env.example` is committed.
- Kubernetes secrets are provisioned by `devcluster up`; see
  `.config/k8s/README.md`.
