# ADR: Rootless Podman in the Lima `devcluster` VM

## Status

Accepted

## Context

The workstation's `cluster` role runs a dedicated single-node Lima (`vz`, `aarch64`) VM named `devcluster` (`~/.config/lima/devcluster.yaml`, 6 CPUs, 16 GiB RAM, 150 GiB disk) hosting k3s with embedded containerd (MLflow, AgentGateway, OTel Collector, MCP servers, Agent Sandbox, and OpenShell Gateway). Separately, local container workflows on macOS currently run a second Linux VM via `podman machine` (`podman-machine-default`, `libkrun`), duplicating host memory, CPU, disk, and VM lifecycle management.

Consolidating rootless Podman into the existing `devcluster` Lima VM must satisfy seven verified technical and security constraints:

1. **Existing VM OS and state preservation**: Both `~/.config/lima/devcluster.yaml` and the live instance config `~/.lima/devcluster/lima.yaml` run **CentOS Stream 9** (`CentOS-Stream-GenericCloud-9-*.aarch64.qcow2`, `k3s-selinux-1.6-1.el9.noarch.rpm`, `legacyBIOS: true`), not CentOS Stream 10. Recreating the VM would destroy live k3s `local-path` PVCs (MLflow SQLite, AgentGateway SQLite, OpenShell SQLite, NotebookLM session state). Integration must upgrade the existing CentOS Stream 9 VM in-place while remaining portable to EL9/EL10.
2. **Existing guest security posture**: The VM enforces SELinux (`k3s-selinux`, `container-selinux`), runs `firewalld` with only `6443/tcp` and `17900-17999/tcp` opened (plus trusted k3s pod/service CIDRs `10.42.0.0/16` and `10.43.0.0/16`), disables IPv6 (`net.ipv6.conf.{all,default}.disable_ipv6 = 1`), and restricts Lima `portForwards` with a wildcard catch-all ignore rule (`guestIP: "0.0.0.0"`, `proto: any`, `ignore: true`). None of these controls may be weakened.
3. **Lima v2.3 configuration semantics**: Editing `~/.config/lima/devcluster.yaml` does not update an existing instance's `~/.lima/devcluster/lima.yaml`. On `limactl start`/`restart`, Lima re-reads `<instance-dir>/lima.yaml`, regenerates `cidata.iso`, and re-runs `provision` scripts (`mode: system` and `mode: user`) and `readiness` probes. In Lima v2.0+, `mounts` defaults to `[]` (nothing mounted), overlapping mounts (e.g., `~` and `~/devel`) are unsupported, and `guestIPMustBeZero` defaults to `true` when `guestIP` is `0.0.0.0`.
4. **Runtime and storage separation**: k3s owns its embedded containerd (`/var/lib/rancher/k3s/agent/containerd`). Lima's built-in `containerd.system` and `containerd.user` remain `false`. Rootless Podman must stay strictly isolated from k3s containerd.
5. **Host mount confidentiality**: `$HOME` is the live work tree for `~/.dotfiles` and holds host credentials (`~/.ssh`, `~/.kube`, `~/.gnupg`, `~/.config/k8s/.env`, `~/.config/caddy/env/`, Vertex service-account JSON). Lima mounts are potentially readable by any UID in the guest, so `$HOME` must not be mounted wholesale into the VM.
6. **Non-disruptive `devcluster` lifecycle**: `devcluster up` must never restart an already-running VM, and existing `devcluster` commands, status headings, and offline tests (`tests/test_devcluster.py`, `tests/test_otel_collector_manifests.py`) must remain backward compatible.
7. **Portability and untracked host state**: Tracked configuration and scripts must not hardcode host usernames, UIDs, or `/Users/<user>` paths. `~/.config/containers/` (`auth.json`, `podman-connections.json`, `containers.conf`, `registries.conf`) remains untracked host-local state, and existing Podman Machine connections must not be silently destroyed.

## Decision

### 1. In-place rootless Podman provisioning in `~/.config/lima/devcluster.yaml`

- Target the existing **CentOS Stream 9** VM in-place (no VM recreation) while keeping the Podman provisioning portable across EL9 and EL10.
- Keep `containerd: { system: false, user: false }`, SELinux enforcing, `firewalld` enabled, and IPv6 disabled (`net.ipv6.conf.{all,default}.disable_ipv6 = 1`).
- **System provisioning (`mode: system`)**:
  - Guard all package installations with an `rpm -q` missing-package check so subsequent VM boots skip `dnf` network calls when packages are already installed.
  - Install `podman`, `passt`, and `shadow-utils` alongside the existing k3s package set (`container-selinux` is already present). Do not require deprecated `slirp4netns`; `passt` (`pasta`) is the Podman 5+ default across EL9 and EL10.
  - Guard `firewall-cmd --reload` so rules are applied and reloaded only when missing, and guard k3s/firewalld startup with separate `systemctl is-enabled --quiet <svc> || systemctl enable <svc>` and `systemctl is-active --quiet <svc> || systemctl start <svc>` checks (for both `k3s` and `firewalld`) so re-provisioning never disrupts a running cluster.
  - Write `/etc/containers/containers.conf.d/50-devcluster.conf` configuring `[network]` with `pasta_options = ["-4"]` so `pasta` operates deterministically in IPv4-only mode matching `90-k3s.conf`'s `disable_ipv6 = 1`. Do **not** set `label = false` or unproven Podman 6-only keys (such as `default_host_ips`, introduced in Podman 5.8+/6.0) on CentOS Stream 9.
  - Note: `limactl validate` warns against internal `LIMA_CIDATA_*` variables in provision scripts; `mode: user` now uses `id -un`/`id -u` with `sudo` instead (see below). Lima's own `boot.Linux` already enables lingering and starts `user@UID.service` before running `mode: user` scripts (matching Lima's official `podman.yaml` template), so no explicit linger/service handling is needed in `mode: system`.
- **User provisioning (`mode: user`)**:
  - Resolve the Lima user/UID natively via `LIMA_USER="$(id -un)"` and `LIMA_UID="$(id -u)"`.
  - Idempotently ensure non-overlapping 65,536-ID entries exist in `/etc/subuid` and `/etc/subgid` for the Lima user (computing the next free range >= `100000` if absent, avoiding collisions with pre-existing cloud-init users) using `sudo tee -a`.
  - Idempotently enable systemd user lingering via `sudo loginctl enable-linger "$LIMA_USER"` if `/var/lib/systemd/linger/${LIMA_USER}` is absent.
  - Set `XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"` and `DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"`.
  - Run `podman system migrate` (idempotent on fresh installs, subuid changes, and Podman upgrades), then `systemctl --user enable --now podman.socket`.
- **Readiness probes (`probes`)**:
  - Retain the existing `k3s API service is active` probe.
  - Add a second readiness probe (`rootless podman API socket is active`) verifying `command -v podman`, `systemctl --user is-active --quiet podman.socket`, and `test -S "${XDG_RUNTIME_DIR}/podman/podman.sock"` without eagerly spawning `podman.service` at boot.

### 2. Socket forwarding and published container port boundary

- **API transport (Unix socket only)**: Add a single Unix socket forward to `portForwards` in `~/.config/lima/devcluster.yaml`:
  ```yaml
  - guestSocket: "/run/user/{{.UID}}/podman/podman.sock"
    hostSocket: "{{.Dir}}/sock/podman.sock"
  ```
  Never expose a TCP Podman API socket.
- **Published container ports (`podman run -p ...`)**:
  - Retain the existing `portForwards` rules verbatim:
    1. `guestPort: 6443` -> `127.0.0.1:17964` (tcp)
    2. `guestPortRange: [17900, 17999]` -> `127.0.0.1:17900-17999` (tcp)
    3. `guestIP: "0.0.0.0"`, `proto: any`, `ignore: true`
  - Because `guestIPMustBeZero` defaults to `true` in Lima v2+, Rule 3 continues to block all wildcard (`0.0.0.0`) guest listeners (`kubelet` 10250, `flannel` 8472/udp, `rpcbind` 111, etc.), while Lima's built-in fallback rule forwards guest `127.0.0.1:<port>` listeners to host `127.0.0.1:<port>`.
  - **Policy**: Published container ports that must be reachable from macOS MUST bind explicitly to loopback: `podman run -p 127.0.0.1:<host-port>:<container-port>` (unprivileged ports >= 1024, outside `6443`, `17900-17999`, and macOS-occupied ports such as AirPlay `5000`). Bare `-p 8080:80` binds `0.0.0.0` in the guest and is intentionally not forwarded by Lima.
  - Because loopback traffic stays on guest `lo` (trusted by `firewalld`) and rootless Podman networking (`pasta` and `netavark`/`aardvark-dns`) runs inside the user's rootless network namespace, zero `firewalld` changes are required and k3s Flannel/NodePort ranges cannot be disrupted.

### 3. Host filesystem mounts and bind-mount boundary

- Configure a **single** host mount in `~/.config/lima/devcluster.yaml`:
  ```yaml
  mounts:
    - location: "~/devel"
      writable: true
  ```
- Using `vmType: vz` defaults `mountType` to `virtiofs` (`mountTypesUnsupported: [9p]` remains set). Lima expands `~` portably without hardcoded user paths and mounts it at the identical path inside the guest, so `-v "$PWD:/work"` works 1:1 from any repository or linked worktree under `~/devel` (aligning with ADR `0001`).
- `$HOME` (`~`), `~/.dotfiles`, `~/.ssh`, `~/.kube`, `~/.config`, `/tmp`, and `/var` are **not** mounted. This complies with Lima's prohibition on overlapping mounts, prevents macOS TCC prompts, and prevents guest processes from reading host secrets.
- `podman build` streams its build context tar archive over the remote API socket and therefore works from any host directory without needing a VM mount.
- Opt-in container tests requiring host bind mounts (such as `OTEL_SPAN_TYPE_BEHAVIORAL=1` in `tests/test_mlflow_span_type_compatibility.py`) pass `OTEL_SPAN_TYPE_SCRATCH` pointing to a directory under `~/devel` rather than widening VM mounts into `/private/var/folders`.
- **SELinux and UID mapping on `virtiofs`**:
  - Apple Virtualization.framework `virtiofs` does not support Linux `security.selinux` xattrs; never pass `:Z` or `:z` on macOS bind mounts.
  - Keep guest SELinux enforcing and Podman default labeling enabled. During live verification on CentOS Stream 9, check the `virtiofs` mount context (`ls -Zd "$HOME/devel"`) and plain bind-mount access; if `container_t` receives AVC denials against `virtiofs` (`unlabeled_t`/`virtiofs_t`) with no standard boolean permitting it, scope `--security-opt label=disable` solely to containers that bind-mount host `virtiofs` paths—never disable SELinux globally (`setenforce 0`) or set `label = false` in `containers.conf`.
  - Lima maps the guest user UID to the macOS host UID, so container UID `0` maps directly to host file ownership; containers running as non-root container UIDs that require write access to `~/devel` bind mounts use `--userns=keep-id`.

### 4. `devcluster` CLI lifecycle and existing VM upgrade contract

`devcluster` (`~/.local/bin/devcluster`) remains the single VM lifecycle CLI; no separate Podman VM CLI is introduced.

- **`devcluster create`**: Ensures `mkdir -p "$HOME/devel"`, runs `limactl start --name "$CLUSTER_NAME" "$LIMA_CONFIG"`, runs `sync_kubeconfig`, and runs `sync_podman_connection --set-default` (when `podman` is installed).
- **`devcluster up`**: Ensures the VM is running (never restarting a running VM), syncs kubeconfig if missing, runs `sync_podman_connection` if `"$instance_dir/sock/podman.sock"` is present (printing a non-fatal notice directing to `devcluster sync-config` if the socket is absent on a pre-upgrade VM), and executes the existing k3s manifest deployment pipeline unchanged.
- **`devcluster sync-config [--restart]`**:
  - Validates `$LIMA_CONFIG` with `limactl validate "$LIMA_CONFIG"` before touching live state.
  - Resolves instance directory dynamically via `limactl list "$CLUSTER_NAME" --format '{{.Dir}}'`.
  - Ensures `mkdir -p "$HOME/devel"`.
  - Backs up `"$instance_dir/lima.yaml"` to `"$instance_dir/lima.yaml.bak"` and atomically writes the validated config into `"$instance_dir/lima.yaml"`.
  - Does **not** stop or restart a running VM unless `--restart` is explicitly passed; without `--restart`, it prints instructions to restart (`devcluster down && devcluster up` or `devcluster sync-config --restart`).
  - With `--restart`, cleanly stops and starts the VM (blocking until both k3s and Podman readiness probes pass), syncs kubeconfig, and runs `sync_podman_connection --set-default`.
- **`devcluster status`**: Preserves all existing headings and ordering (`=== Lima Instance ===`, nodes, `ai-dev` pods, `agent-sandbox-system` pods) and appends `=== Podman (rootless in devcluster) ===` reporting forwarded socket presence, `lima-devcluster` connection/default state, and non-fatal engine version reachability.
- **`devcluster down`**: Stops the VM via `limactl stop "$CLUSTER_NAME"` (cleanly stopping both k3s and Podman while preserving disk state).
- **`devcluster delete`**: Deletes the VM via `limactl delete "$CLUSTER_NAME"`, removes `$DEVCLUSTER_KUBECONFIG`, and removes **only** the `lima-devcluster` Podman connection if registered (never touching `podman-machine-default*` or other connections).

### 5. macOS Podman client, Podman Desktop, registries, and CAs

- **Connection name and URI**: `lima-devcluster` pointing to `unix://<instance-dir>/sock/podman.sock`, derived dynamically via `limactl list devcluster --format '{{.Dir}}'`.
- **Idempotent client sync (`sync_podman_connection`)**:
  - Inspects `podman system connection list` for `lima-devcluster`.
  - If absent: runs `podman system connection add --default lima-devcluster "$socket_uri"`.
  - If present with a different URI: removes and re-adds `lima-devcluster` with `"$socket_uri"` (setting `--default` only if explicitly requested or if `lima-devcluster` was previously default).
  - If present with matching URI: leaves other connections and any user-chosen default untouched during `devcluster up`; sets default when invoked with `--set-default` (`create` and `sync-config --restart`).
- **No shell environment overrides**: Do not export `CONTAINER_HOST` or `DOCKER_HOST` in `~/.config/zsh/*.zsh`. Standard `podman` commands use the default connection in `~/.config/containers/podman-connections.json`; Docker-socket tools opt in per-command via `DOCKER_HOST="unix://$(limactl list devcluster --format '{{.Dir}}')/sock/podman.sock"`.
- **Podman Desktop**: Supported via Podman Desktop's Lima extension (discovering `~/.lima/devcluster/sock/podman.sock`) or direct Unix socket registration; VM start/stop remains owned by `devcluster`/`limactl`, never `podman machine`.
- **Registry auth, `registries.conf`, and custom CAs**:
  - Host `~/.config/containers/auth.json` is evaluated client-side by macOS `podman` and transmitted per-request over the Unix socket; do not copy host credentials into the VM.
  - `registries.conf` and TLS verification are evaluated server-side inside the Linux VM. Fully-qualified image names (`quay.io/...`, `ghcr.io/...`, `registry.redhat.io/...`) work with CentOS Stream 9 defaults and no custom guest `registries.conf`.
  - Machine-specific corporate/internal CA certificates are injected via untracked host-local `~/.lima/_config/override.yaml` (`caCerts.files`), keeping `~/.config/lima/devcluster.yaml` portable.

### 6. Kubernetes interoperability (`devcluster import-image`)

- Keep rootless Podman storage (`~/.local/share/containers/storage`) and k3s containerd storage (`/var/lib/rancher/k3s/agent/containerd`, namespace `k8s.io`) strictly independent.
- Provide `devcluster import-image <image-ref>` to stream an image directly inside the guest without a host-socket double hop:
  ```sh
  limactl shell "$CLUSTER_NAME" -- bash --noprofile --norc -c '
    set -euo pipefail
    image_ref="$1"
    podman image exists -- "$image_ref" || {
      echo "devcluster: error: image not found in rootless Podman: $image_ref" >&2
      exit 1
    }
    podman save -- "$image_ref" | sudo /usr/local/bin/k3s ctr images import -
  ' bash "$image_ref"
  ```
- Kubernetes manifests using imported local images must reference the exact canonical tag (for example `localhost/<name>:<tag>` as produced by `podman build -t <name>:<tag>`, not bare `<name>:<tag>`) and set `imagePullPolicy: Never` (or `IfNotPresent` with a non-`:latest` tag).

### 7. Migration and rollback from `podman-machine-default`

- Migration is non-destructive and reversible:
  1. Apply config via `devcluster sync-config --restart` (during an approved maintenance window).
  2. Verify `lima-devcluster` works end-to-end.
  3. Transfer any required images (`podman --connection podman-machine-default-root save <ref> | podman --connection lima-devcluster load`) and volumes (`volume export` / `volume import`), checking both `podman-machine-default` and `podman-machine-default-root`.
  4. Stop the old machine (`podman machine stop podman-machine-default`) to reclaim host resources; remove it (`podman machine rm podman-machine-default`) only after a soak period.
- Rollback requires no VM recreation or k3s disruption: restart `podman-machine-default` and run `podman system connection default podman-machine-default-root` (and optionally restore `~/.lima/devcluster/lima.yaml.bak`).

## Rationale

- **Single VM resource footprint**: Reusing `devcluster` eliminates a second permanent macOS hypervisor VM (`libkrun`) while keeping k3s and rootless Podman cleanly isolated at the Linux user/namespace/storage layer.
- **Security-first networking and mounts**: Socket-only API forwarding, explicit `127.0.0.1` loopback port publishing, and a single `~/devel` virtiofs mount preserve every existing `devcluster` firewall, port-forwarding, SELinux, and `$HOME` secret boundary without introducing overlapping mounts or macOS TCC prompts.
- **Single-source-of-truth upgrades**: `devcluster sync-config` bridges Lima's static `<instance-dir>/lima.yaml` model with tracked `~/.config/lima/devcluster.yaml`, validating before writing, creating a `.bak` rollback copy, and refusing to restart a live cluster without explicit `--restart`.
- **In-guest image streaming**: Piping `podman save` directly into `sudo /usr/local/bin/k3s ctr images import -` (using the absolute path because CentOS `sudo` `secure_path` excludes `/usr/local/bin`) inside the VM avoids copying multi-hundred-MB tar streams out to macOS and back while preserving strict runtime storage separation.

## Consequences

### Positive

- Eliminates the separate `podman-machine-default` VM and its memory/CPU overhead while unifying VM lifecycle under `devcluster`.
- Preserves existing CentOS Stream 9 k3s state and PVCs with zero recreation.
- Preserves SELinux enforcing, `firewalld`, IPv6-disabled sysctls, and k3s wildcard port isolation.
- Provides faster VM restarts via guarded RPM/firewall provisioning and fast local image transfer into k3s via `devcluster import-image`.
- Keeps `podman` client configuration standard (`podman-connections.json`) with instant rollback to `podman-machine-default`.

### Negative / Trade-offs

- Bare `podman run -p 8080:80` (binding `0.0.0.0`) is not forwarded to macOS; users and Compose files must bind loopback explicitly (`-p 127.0.0.1:8080:80`).
- Host bind mounts are restricted to `~/devel`; bind-mounting files outside `~/devel` (such as `$HOME` or `/private/var/folders`) fails unless moved under `~/devel` (while `podman build` continues to work from any directory).
- Sharing 6 CPUs / 16 GiB RAM / 150 GiB disk between k3s and heavy Podman builds/containers may eventually warrant tuning `cpus`/`memory` in `devcluster.yaml` (applicable via `devcluster sync-config --restart`).
- Apple VZ `virtiofs` does not support `:Z`/`:z` SELinux relabeling; bind-mounted containers on CentOS Stream 9 may require scoped `--security-opt label=disable` depending on guest `virtiofs` SELinux context.

## Constraints

- Do not recreate `devcluster` to adopt Podman; keep k3s PVCs intact on CentOS Stream 9.
- Do not enable Lima's `containerd.system` or `containerd.user`, and do not share container storage between Podman and k3s containerd.
- Do not expose Podman over TCP, remove the `guestIP: "0.0.0.0"` `ignore: true` rule, open extra `firewalld` ports, disable SELinux enforcing, or set global `label = false` in `containers.conf`.
- Do not mount `~` (`$HOME`) or configure overlapping Lima mounts.
- Do not hardcode machine-specific usernames, UIDs, or `/Users/<user>` paths in tracked files, and do not commit host-local `~/.config/containers/*` state.
- Do not export global `CONTAINER_HOST` or `DOCKER_HOST` in shell startup files.
- Never auto-restart a running `devcluster` VM during `devcluster up` or bare `devcluster sync-config`.
- Never modify or remove non-`lima-devcluster` Podman connections (such as `podman-machine-default*`).

## Alternatives Considered

1. **Keep a separate Podman Machine (`libkrun`) alongside Lima `devcluster`**: Rejected due to duplicate VM RAM/CPU/disk overhead and fragmented lifecycle management.
2. **Recreate `devcluster` on CentOS Stream 10**: Rejected because live `devcluster` runs CentOS Stream 9 with persistent k3s SQLite PVCs and NotebookLM session state that must not be destroyed.
3. **Remove the `0.0.0.0` `ignore: true` rule or allowlist a wide `0.0.0.0` port range for bare `-p`**: Rejected because removing the rule leaks internal k3s listeners (`kubelet` 10250, `flannel` 8472, `rpcbind` 111) to the host, while a fixed range either breaks common dev ports (3000, 5432, 6379, 8080) or overlaps cluster ports.
4. **Mount `~` read-only plus `~/devel` writable**: Rejected both because Lima explicitly prohibits overlapping mounts (`~` and `~/devel`) and because mounting `~` exposes host credentials (`~/.ssh`, `~/.kube`, `~/.config/k8s/.env`, Vertex JSON) inside the VM.
5. **Use `default_host_ips = ["127.0.0.1"]` in guest `containers.conf`**: Rejected for CentOS Stream 9 because `default_host_ips` was added in Podman 5.8+/6.0 (`#27186`) and is not guaranteed on CS9's Podman 5.x RPMs.
6. **Stream `devcluster import-image` through the host macOS Podman CLI**: Rejected because it doubles cross-VM IPC (VM -> host Unix socket -> host pipe -> VM SSH/vsock) and couples image import to host client connection state.

## Implementation Guidance

1. **`~/.config/lima/devcluster.yaml`**:
   - Add `mounts: [{ location: "~/devel", writable: true }]`.
   - Add the Unix socket `portForwards` entry (`guestSocket: "/run/user/{{.UID}}/podman/podman.sock"`, `hostSocket: "{{.Dir}}/sock/podman.sock"`), preserving existing k3s `portForwards` rules verbatim.
   - Update `mode: system` provisioning to guard RPM installs (`rpm -q`), install `podman passt shadow-utils`, write `/etc/containers/containers.conf.d/50-devcluster.conf` (`pasta_options = ["-4"]`), and guard `firewall-cmd --reload` and `k3s`/`firewalld` startup with separate `is-enabled`/`is-active` checks.
   - Update `mode: user` provisioning to resolve the Lima user/UID via `id -un`/`id -u` and configure `subuid`/`subgid` ranges and `loginctl enable-linger` via `sudo` (no `LIMA_CIDATA_*` references in provision scripts), plus `podman system migrate` and `podman.socket` enablement.
   - Add `mode: user` provisioning (`podman system migrate` + `systemctl --user enable --now podman.socket`) and the `rootless podman API socket is active` readiness probe.
2. **`~/.local/bin/devcluster` and `~/.config/dotfiles/Makefile`**:
   - Add `sync_podman_connection`, `devcluster sync-config [--restart]`, and `devcluster import-image <image-ref>`.
   - Integrate `mkdir -p "$HOME/devel"` and `sync_podman_connection` into `create` / `up`, extend `status` with the trailing `=== Podman (rootless in devcluster) ===` section, and clean up only `lima-devcluster` on `delete`.
   - Add matching `cluster-sync-config` and `cluster-import-image` targets in `~/.config/dotfiles/Makefile`.
3. **Offline tests (`~/.config/dotfiles/tests/`)**:
   - Extend `test_devcluster.py` (stubbing `podman` alongside `limactl`) to cover: `create` + `up` Podman connection sync (socket present vs absent, existing matching URI vs stale URI, preserving other connections and user default on `up`), `sync-config` (validation failure aborts before write, backup + atomic write, no implicit restart when running, `--restart` sequence), `status` Podman section (existing headings preserved), `delete` removing only `lima-devcluster`, and `import-image` argument safety + missing-image failure.
   - Add static assertions on `~/.config/lima/devcluster.yaml` verifying `mounts` (`~/devel`, no `~` overlap), socket `portForwards`, retained k3s `portForwards` + wildcard `ignore: true`, `containerd` disabled, guarded `podman`/`passt`/`shadow-utils`, `pasta_options = ["-4"]`, dynamic user/UID (no hardcoded username/UID), and readiness probes.
4. **Documentation**:
   - Update `~/.config/k8s/README.md` with rootless Podman usage, `-p 127.0.0.1:...` policy, `~/devel` bind-mount scope and SELinux/UID notes, `devcluster sync-config`, `devcluster import-image`, Podman Desktop setup, and migration/rollback steps.
   - Update `~/.config/dotfiles/README.md` (`cluster` role description and host prerequisites `lima`, `podman`).
5. **Live validation (requires explicit user approval before restarting `devcluster`)**:
   - Run `devcluster sync-config --restart`, then verify SELinux enforcing, `k3s` + `ai-dev` pods healthy, `podman info` (rootless, `pasta`, `overlay`), `podman run --rm` (pull/run), `podman run -p 127.0.0.1:<port>:80` reachability vs bare `-p` blocked, `~/devel` bind mount read/write + `ls -Zd` SELinux check, `podman build` from outside `~/devel`, `devcluster import-image` + k3s Pod verification, and `OTEL_SPAN_TYPE_BEHAVIORAL=1` with `OTEL_SPAN_TYPE_SCRATCH` under `~/devel`.
