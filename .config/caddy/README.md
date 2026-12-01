# Caddy reverse proxy

Scope: the Caddy reverse proxy installed by the `dev`, `cluster`, and
`ai-server` roles, including local TLS, Cloudflare DNS-01, site layout, and the
opt-in OpenShell gateway front.

Source of truth: `.config/caddy/` (Caddyfile, `sites/`, `snippets/`,
`env/cloudflare.env.example`, the `caddy-start` wrapper, and the
`local.caddy.plist` template), plus `.local/bin/dotfiles-caddy-install`.

See also: [OpenShell gateway](../k8s/openshell/README.md) for the cluster-side
gateway, and the [top-level README](../dotfiles/README.md) for host roles.

The `dev`, `cluster`, and `ai-server` roles support [Caddy](https://caddyserver.com)
as a reverse proxy for local services and development, built with `xcaddy` to
include the [Cloudflare DNS](https://github.com/caddy-dns/cloudflare) module for
DNS-01 ACME challenges.

## Architecture

- Source of truth lives in this repo under `.config/caddy/` (`Caddyfile`,
  `sites/`, `snippets/`, the machine-local `env/*.env` files with their
  `env/cloudflare.env.example` template, the `caddy-start` wrapper, and the
  `local.caddy.plist` LaunchDaemon template).
- `dotfiles-caddy-install` deploys **copies** of these into system paths
  (`/usr/local/etc/caddy`, `/usr/local/libexec`, `/Library/LaunchDaemons`) —
  deliberately not symlinks, since those paths are read/executed by a
  `root` LaunchDaemon. A symlink back into your user-writable checkout would
  let your regular user account rewrite what root runs, without `sudo`.
- The root `Caddyfile` only holds global options and `import`s — actual
  site definitions live one-per-file under `sites/`.
- Reusable snippets are provided in `snippets/`:
  - `snippets/local-tls.caddy` (`(local_tls)`): Internal TLS using Caddy's built-in root CA for local development (`tls internal`).
  - `snippets/cloudflare-tls.caddy` (`(cloudflare_tls)`): Cloudflare DNS-01 ACME challenge for public/internal domain resolution.
- Host-specific local site configs matching `*.local.caddy` (such as `sites/my-app.local.caddy`) are ignored in Git, allowing per-host site configuration without dirtying repository state.
- Fronting `devcluster` services: Caddy can reverse proxy local cluster services exposed via NodePort / HostPort, such as MLflow (`127.0.0.1:17902`), Workspace MCP (`127.0.0.1:17981`), NotebookLM MCP (`127.0.0.1:17980`), NotebookLM noVNC (`127.0.0.1:17982`), and the opt-in OpenShell gateway API (`127.0.0.1:17910`, mTLS on both sides). See `sites/mlflow.caddy.example`, `sites/mcp.caddy.example`, `sites/openshell.caddy.example`, and `sites/app.local.caddy`.
- **Placeholder values**: `dotfiles-caddy-install` merges every regular
  `~/.config/caddy/env/*.env` file (sorted by name) on each run and writes the
  result to `/usr/local/etc/caddy/env/cloudflare.env`. Only `CF_API_TOKEN` and
  `ACME_EMAIL` are supported; any other variable name — including `PATH`,
  `IFS`, `BASH_ENV`, loader variables, `HOME`, or `CADDY_*` — is rejected
  before any change because the runtime copy is sourced by root. Extending
  this set requires an explicitly reviewed allowlist change in the installer.
  A supported variable may be defined only once across all files; duplicate,
  malformed, non-UTF-8, or placeholder definitions are rejected before any
  config, env, or credential change. The runtime file is a canonical
  serialization of the sources: stale values, `export`-style leftovers, and
  unrelated keys are never preserved. Values are parsed as literals and
  serialized quoted, so substitution text stays inert.
- The Cloudflare API token is never in the plist. `caddy-start` sources the
  protected root-owned copy at `/usr/local/etc/caddy/env/cloudflare.env` into
  its own process environment right before `exec`ing `caddy run`. That runtime
  copy is derived state and keeps its historical name; the daemon never reads
  your `~/.config/caddy/env/` directory.

## Installation

Create the machine-local credential file first; every install mode reads this
directory:

```zsh
cp ~/.config/caddy/env/cloudflare.env.example ~/.config/caddy/env/cloudflare.env
chmod 600 ~/.config/caddy/env/cloudflare.env
$EDITOR ~/.config/caddy/env/cloudflare.env   # set CF_API_TOKEN and ACME_EMAIL
dotfiles-role enable dev        # or: dotfiles-role enable cluster / dotfiles-role enable ai-server
dotfiles-caddy-install
```

`CF_API_TOKEN` must be a Cloudflare API token scoped to `Zone:DNS:Edit` for the
zone(s) your sites use; `ACME_EMAIL` receives Let's Encrypt notifications. You
may split those two variables across several `*.env` files in the directory;
any other variable name is rejected before any change. Real `*.env` files are
gitignored; only `cloudflare.env.example` is committed.

Every invocation of `dotfiles-caddy-install`, `--enable-openshell`, and
`--refresh-openshell` re-reads that directory, fails closed on a missing,
duplicate, or invalid `CF_API_TOKEN`/`ACME_EMAIL` before touching system state,
and then rewrites the protected root-owned runtime copy
`/usr/local/etc/caddy/env/cloudflare.env` when the merged values changed. It is
idempotent — rerunning it is the normal way to pick up config changes (see
Upgrades below) — and it requires any of the `dev`, `cluster`, or `ai-server`
roles to be enabled.

## Bootstrap

On a brand-new machine: clone this repo per the top-level install instructions,
run `brew bundle --file=~/.config/Brewfile`, then follow Installation above.

## Upgrades

Edit `.config/caddy/Caddyfile`, `sites/*.caddy`, or `snippets/*.caddy` in
this repo, commit as usual, then rerun `dotfiles-caddy-install`. It
validates the new config with `caddy validate` before reloading the running
daemon, so a bad edit won't take down the running service.

Credential or placeholder rotation: edit the relevant
`~/.config/caddy/env/*.env` file, then rerun `dotfiles-caddy-install` (or
`--refresh-openshell` on a machine using the OpenShell gateway). One command
reapplies the merged values and validates them before the daemon is reloaded.

To change the pinned Caddy version or add another `xcaddy` module, edit the
`CADDY_VERSION` default (and the `--with` flags) at the top of
`.local/bin/dotfiles-caddy-install`, then rerun it.

## Logs

`/var/log/caddy/caddy.log` (stdout) and `/var/log/caddy/caddy-error.log`
(stderr). Tail it with `tail -f /var/log/caddy/caddy.log`.

## Troubleshooting

- `caddy validate --config /usr/local/etc/caddy/Caddyfile --adapter caddyfile`
  — check the deployed config directly.
- `sudo launchctl print system/local.caddy` — confirm the daemon is loaded and
  see its last exit status.
- `sudo launchctl bootout system/local.caddy && sudo launchctl bootstrap system /Library/LaunchDaemons/local.caddy.plist`
  — force a clean restart (reloads plist if changed).

## Certificates

Certificates can be obtained via ACME DNS-01 challenges against Cloudflare
(using `import cloudflare_tls`) or via internal TLS for local domains (using
`import local_tls`). Caddy's certificate/state storage lives under
`/var/lib/caddy` (the `XDG_DATA_HOME` set in the plist) —
`dotfiles-caddy-uninstall` never touches this directory, so disabling and
re-enabling the role doesn't force reissuance.

## Local secrets

Two flavors of "never commit this" exist in this repo:

- `~/.gitconfig.local` and `~/.config/dotfiles/roles` — untracked files under
  `$HOME`, protected by a `.gitignore` in their directory as a safety net
  against accidental `git add`.
- `~/.config/caddy/env/*.env` — machine-local credential/placeholder files,
  ignored by `.config/caddy/.gitignore`; only `cloudflare.env.example` is
  committed. They are parsed as data, never sourced or executed.
  `dotfiles-caddy-install` copies the merged result to
  `/usr/local/etc/caddy/env/cloudflare.env`, which lives outside `$HOME` and is
  root-owned with mode `0600`; the daemon reads only that derived copy.

## Adding another Caddy site

1. Add a new file under `.config/caddy/sites/`, e.g. `sites/notes.caddy` or
   `sites/app.local.caddy`. See `sites/app.local.caddy` for a working example or
   rename one of the `.example` templates.
2. Templates ending in `.example` are not imported by the `import sites/*.caddy`
   directive — rename them to remove the `.example` suffix to enable.
3. Commit tracked site definitions as usual.
4. Rerun `dotfiles-caddy-install` — it syncs `sites/` and `snippets/` (removing
   stale managed files but preserving an activated `sites/openshell.caddy`),
   validates, and restarts the daemon.

## OpenShell gateway via Caddy (opt-in)

The devcluster OpenShell gateway is exposed on host `127.0.0.1:17910` by a
stage-owned NodePort Service. It is **not** activated by a normal Caddy install:
`sites/openshell.caddy.example` is skipped like every other `.example` file.
The gateway API is mTLS-only, and Caddy terminates a second, independent mTLS
hop in front of it.

Bootstrap order:

1. `devcluster up` (or an existing cluster) and the Caddy base install.
2. `~/.config/k8s/openshell/deploy.sh` — deploys the gateway and its API-only
   NodePort Service (chart Service stays ClusterIP; metrics stay internal).
3. Explicit Caddy activation naming the host. Cloudflare DNS-01 issuance needs
   only the API token and the ability to create the `_acme-challenge` TXT
   record; A/AAAA resolution is not needed to issue the certificate, only for
   clients to reach this Mac:

   ```text
   dotfiles-caddy-install --enable-openshell --hostname openshell.example.com
   ```

Activation reads `openshell-server-tls` and `openshell-client-tls` through
`devcluster-kubectl` **as the invoking user, before any privilege escalation**,
verifies the public chain, client key match, and the
`openshell.openshell.svc.cluster.local` server SAN, then stages the bundle in a
protected sibling directory under `/usr/local/etc/caddy/credentials/`
(directory `0700`, files `0600`). The candidate Caddyfile is validated against
those staged paths before any live file moves. Activation backs up the existing
credentials and site, swaps the full credential directory and site into place,
and reloads. The directory swap is two renames, not a single atomic
transaction; a failed install or reload restores both the site and credential
bytes from the protected backups, and Caddy keeps its previously running
configuration. A missing Secret, unreadable Secret, or failed validation
leaves the active config, credentials, and running Caddy untouched.
`--clean` and `--reinstall` preserve an activated site and installed
credentials without cluster access.

- `caller-ca.crt` verifies incoming callers; `gateway-ca.crt` verifies the
  upstream; `proxy-client.crt`/`.key` are the proxy's client identity. The
  chart's built-in PKI uses one shared CA for server and client certificates, so
  the installer refuses to stage a bundle whose Secrets disagree.
- Normal reinstalls reuse installed credentials without any cluster access and
  never rotate implicitly. After a real PKI rotation, run
  `dotfiles-caddy-install --refresh-openshell` to fetch the current bundle,
  revalidate it, restage it, and reload.
- `dotfiles-caddy-uninstall` preserves credentials and the activated site; it
  never deletes cluster Secrets.
- Trust changes: the caller CLI must trust the **public Caddy certificate** it
  connects to, not the in-cluster CA. Do not overwrite a working gateway
  registration (for example the existing `devcluster-k8s` entry on
  `https://127.0.0.1:17671`) as part of Caddy activation; that registration is
  a separate, direct mTLS path.
- No authentication is added or bypassed: every Caddy route requires a verified
  client certificate, and the gateway keeps its own mTLS and
  `allowUnauthenticatedUsers=false`.
