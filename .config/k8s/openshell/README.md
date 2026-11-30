# OpenShell gateway (pinned chart 0.1.8)

An in-cluster [OpenShell](https://docs.nvidia.com/openshell/latest/) gateway for
the devcluster, deployed from a reproducible pinned chart render rather than a
Helm release. It is cluster infrastructure, not an `ai-dev` workload: it gets a
dedicated release namespace and its own sandbox namespace, and it is
deliberately **not** wired into `devcluster up` yet.

This stage owns the reproducible configuration/rendering and the wrapper
deployment procedure. The gateway is deployed in the devcluster (StatefulSet
`openshell` ready, API exposed on NodePort `17910`); no end-to-end sandbox run
has been performed. No host OpenShell configuration is touched, and the host
gateway registered as `openshell` on `https://localhost:17670` (mTLS) remains
the active/default gateway.

## Layout

| Path | Purpose |
| --- | --- |
| `chart/helm-chart-0.1.8.tgz` | Vendored, unmodified pinned chart |
| `chart/PROVENANCE.md` | Source, OCI digest, tarball digest |
| `values.yaml` | The single source of truth for every setting |
| `namespaces.yaml` | Preprovisioned `openshell` and `openshell-sandboxes` |
| `api-nodeport-service.yaml` | Stage-owned API-only NodePort Service (metrics stay ClusterIP) |
| `render.sh` | Deterministic offline render into `build/` |
| `deploy.sh` | Phased, idempotent apply through `devcluster-kubectl` |
| `build/` | Generated render output (gitignored) |

## Target state

- **Gateway namespace `openshell`.** One SQLite-backed gateway
  (`StatefulSet` + `openshell-data` PVC on the `local-path` class). Multi-replica
  is not enabled: the default SQLite backend is per-pod.
- **Sandbox namespace `openshell-sandboxes`.** Preprovisioned in
  `namespaces.yaml`. The chart renders the sandbox `ServiceAccount`, `Role`,
  `RoleBinding`, and an ingress `NetworkPolicy` there; the Kubernetes driver is
  configured `workspace_mode = "shared"`, so it creates sandbox pods in that one
  namespace and never creates workspace namespaces or discovers others.
- **Explicit TOML v2 Kubernetes driver config.** The rendered `gateway.toml`
  carries `[openshell] version = 2`, the driver namespace, sandbox ServiceAccount,
  trusted runtime images, `allow_driver_config = false`, and
  `resource_admission.enabled = true`.
- **Per-sandbox supervisor Pods.** `supervisor_topology` is left unset, so no
  shared control-plane supervisor `Deployment` runs in `openshell`. The
  Kubernetes driver creates a separate supervisor Pod (`os-supervisor-*`) per
  sandbox in `openshell-sandboxes` from its Sandbox template; the supervisor is
  **not** a container inside the workload Pod. Sandbox supervisors project only
  the gateway CA (`ca.crt`) from `openshell-client-tls`; the user client
  certificate and private key are never exposed to sandboxes. The sandbox SSH
  `NetworkPolicy` is the workload fence, and no direct-egress shortcut is added
  for workloads.
- **TLS/mTLS from the chart's own PKI.** A pre-install hook Job
  (`openshell-certgen`) mints `openshell-server-tls`, `openshell-client-tls`,
  and `openshell-jwt-keys` in-cluster. `enableMtls=true` and
  `allowUnauthenticatedUsers=false`. The server certificate carries the
  service-DNS callback SAN `openshell.openshell.svc.cluster.local`, matching the
  derived `grpc_endpoint`.
- **No cluster ingress.** The chart's own `Service` stays ClusterIP (with the
  metrics port reachable only there); Gateway API, Route, and autoscaling
  resources are disabled. A separate stage-owned `openshell-api` Service exposes
  only the gRPC API as NodePort `17910`, inside Lima's forwarded `17900-17999`
  range. NodePort reachability is guest-network exposure, not loopback
  isolation; the gateway's TLS/mTLS remains the security boundary. Caddy
  activation on the Mac is explicit and opt-in (see below).
- **Bounded footprint.** Gateway `100m/256Mi` requests, `1 CPU/512Mi` limits;
  `2Gi` data PVC and `2Gi` per-sandbox workspace PVC on `local-path`.
- **Minimal chart RBAC.** The chart's own `ClusterRole` is limited to
  `runtimeclasses`/`priorityclasses` get, `tokenreviews` create,
  `nodes` get/list/watch, and `namespaces` get, with a namespaced sandbox `Role`
  and peer `Role` in the release namespace. No cluster-admin, no runtime socket,
  no host `HOME` mount, and no `ai-dev` Secret reference appears in the render.

## Reproducibility and provenance

`render.sh` accepts only `values.yaml` and the vendored tarball: no `--set`
overrides, no Helm repository, no cluster access. It verifies the tarball
SHA-256 before rendering, passes `--namespace` explicitly (Helm otherwise honors
a global `HELM_NAMESPACE`), and pins `--kube-version 1.36.4` so capability-based
templates do not drift with the local Helm default. Two consecutive renders are
byte-identical, and `build/rendered.txt` records the chart identity plus the
SHA-256 of each phase file.

The render also pins the release namespace into every namespaced object whose
chart template omits `metadata.namespace` (gateway ServiceAccount, ConfigMap,
Services, StatefulSet). Cluster-scoped kinds and `Namespace` objects are left
untouched, and sandbox objects keep their explicit `openshell-sandboxes`
namespace. Because the result is a mixed-namespace stream, nothing is applied
with a `--namespace` flag that could conflict with the sandbox namespace.

```text
~/.config/k8s/openshell/render.sh
```

The pinned chart is `ghcr.io/nvidia/openshell/helm-chart:0.1.8`
(`sha256:39a56c77b78edd2a5c4ac7e17720b5720e1649e5e9f63743342a53940c01be81`).
The vendored bytes are unmodified; see `chart/PROVENANCE.md`.

No secret material is rendered. TLS, client, and JWT Secrets come from the
in-cluster certgen hook at deployment time, and the credential-storage
key-encryption key is generated locally by `deploy.sh` only when absent. The
chart's `lookup`-based key generation must not be used here: under `helm
template` it cannot see the cluster and would emit a fresh key on every render,
silently invalidating stored provider credentials.

The client Secret is namespace-scoped, but the Kubernetes driver runs supervisor
Pods in `openshell-sandboxes`. After PKI completes, `deploy.sh` therefore copies
**only `ca.crt`** from `openshell/openshell-client-tls` into an `Opaque` Secret
of the same name in `openshell-sandboxes`; `tls.crt` and `tls.key` are never
copied, rendered, or logged. This matches the pinned supervisor template, which
projects `items: [{key: ca.crt}]`, so CA-only trust is sufficient. The projection
is idempotent and refreshed from the canonical Secret on every deploy, including
after a CA rotation. If a same-named Secret already exists in the sandbox
namespace with any other type or key set, the run fails closed instead of
merging or deleting keys: `apply` would otherwise retain an unmanaged
`tls.key`.

## Deployment procedure

```text
~/.config/k8s/openshell/deploy.sh
```

`deploy.sh` is a wrapper around `devcluster-kubectl`; every cluster operation
goes through that binary, and no `helm install/upgrade`, raw `kubectl`,
`limactl`, `k3s`, `crictl`, `ctr`, `nerdctl`, or `sudo` call is made. Phases:

1. **Live preflight.** Tool availability, `sandboxes.agents.x-k8s.io` serving
   `v1beta1` (the installed Agent Sandbox core 1.0.10), the `local-path`
   StorageClass, and refusal to adopt a StatefulSet owned by a Helm release. A
   genuine Helm release is identified by its `meta.helm.sh/release-name`
   annotation, not by the `app.kubernetes.io/managed-by: Helm` chart label that
   the rendered objects also carry.
2. **Namespaces.** `namespaces.yaml` applied first.
3. **Credential key.** `openshell-credential-storage-kek` created from 32 random
   bytes via stdin only when missing; an existing Secret is never rewritten. If
   the Secret is missing while a gateway StatefulSet or
   `openshell-data-openshell-0` PVC already exists, the run fails closed and asks
   for a restore or an explicit reset instead of minting a replacement key.
   Read failures are reported as failures, never treated as "absent".
4. **PKI hooks.** `10-pki-hooks.yaml` applied, then the certgen Job is awaited
   and the three generated Secrets are verified. This replaces Helm hook
   execution: a plain `kubectl apply` of rendered manifests does not run
   `pre-install` hooks, so PKI must be completed before the gateway starts.
5. **Sandbox CA projection.** After the certgen Secrets exist, read only
   `ca.crt` from `openshell/openshell-client-tls`, verify it parses as a CA
   certificate, and apply an `Opaque` Secret of the same name in
   `openshell-sandboxes` containing that one key. Supervisor Pods require this
   trust anchor in their own namespace; they never receive `tls.crt`/`tls.key`.
   A pre-existing destination with another type or extra keys stops the run
   before the gateway phase, without deleting anything.
6. **Gateway.** `20-gateway.yaml` applied, then
   `rollout status statefulset/openshell`.
7. **API NodePort.** `30-api-nodeport.yaml` applied after the rollout. It pins
   `nodePort: 17910` (allocated after checking the bounded manifests and live
   Services: 17902, 17903, 17904, 17937, 17965, 17980, 17981, and 17982 are
   taken) and exposes only `grpc`/8080. A cluster-side port conflict is rejected
   by the API server; the script also refuses a manifest whose port drifted out
   of range or that names the metrics port.

Reruns are safe. The certgen generator is idempotent and leaves existing Secrets
untouched, so registered clients keep their certificates, and the sandbox CA
projection is refreshed from the canonical Secret on every run. The only
deletion is an incomplete `job/openshell-certgen`, matching the chart's
`before-hook-creation` policy; TLS/JWT Secrets, PVCs, and namespaces are never
deleted by this stage.

### Access and Caddy integration (explicit, not performed here)

The API is reachable at host `127.0.0.1:17910` through Lima's existing
`17900-17999` forward; no background `port-forward` daemon or extra LaunchAgent
is needed, and the existing host gateway on `17670` is untouched.

Caddy fronts it only after an explicit opt-in, in this order:

```text
1. dotfiles-caddy-install                      # ordinary Caddy base install
2. ~/.config/k8s/openshell/deploy.sh           # gateway + API NodePort
3. dotfiles-caddy-install --enable-openshell --hostname openshell.example.com
4. # after a real PKI rotation:
   dotfiles-caddy-install --refresh-openshell
```

The site template is `~/.config/caddy/sites/openshell.caddy.example`. It is
never installed by a normal run. Activation reads the PKI Secrets through
`devcluster-kubectl` as the invoking user, validates chain/key/SAN, stages
restricted credentials in a protected sibling directory under
`/usr/local/etc/caddy/credentials/`, validates the candidate config against
those staged paths, then swaps the full credential directory and site into
place and reloads. The swap is two renames, not a single atomic transaction;
failed install or reload restores both site and credential bytes from protected
backups, while Caddy keeps its previous running config. Missing or unreadable
Secrets and failed validation leave the working config, credentials, and
running Caddy untouched. Normal reinstalls (including `--clean`/`--reinstall`)
reuse installed credentials with no cluster access and no implicit rotation;
`--refresh-openshell` is the explicit rotation path and rolls back credential
bytes on a failed reload.

The chart uses one shared CA for server and client certificates. The installer
asserts that the two Secrets agree and stages that CA as both the caller trust
and the upstream trust; it does not invent a separate issuer. Both hops stay
mTLS: Caddy requires a verified client certificate from the caller and presents
its proxy client certificate to the gateway. Do not weaken this (no h2c, no
skip-verify, no ignored client auth) to make a check pass.

DNS/hostname: Cloudflare DNS-01 issuance needs only the Cloudflare API token and
the ability to create the `_acme-challenge` TXT record; the host's A/AAAA record
is not required to obtain a public certificate. A/AAAA (or split-horizon)
resolution is needed only so clients can reach the Mac running Caddy. Clients
trust the **public Caddy certificate**, not the internal chart CA. Activation
does not rewrite existing gateway registrations: in particular the working
`devcluster-k8s` registration on `https://127.0.0.1:17671` is a separate direct
mTLS path and must not be overwritten. Earlier host gateway registration
(`openshell` on `https://localhost:17670`) also stays as-is. The internal CA
trust rules stay in effect for in-cluster callers; the shared proxy identity is
an implementation detail, not a license to relax sandbox policies.

The chart defaults are the intended posture, but vendor documentation is
ambiguous about whether the gateway's user-facing API is mTLS-only or expects a
separate user-auth provider. The gateway is deployed, but the user-facing API
path is not recorded as verified: require a positive check (request with the
generated client certificate succeeds) and a negative check (request without it
is rejected) before any client is configured. Do not set
`allowUnauthenticatedUsers=true` or `enableMtls=false` to make a check pass.

## Verified and unverified assumptions

- **Networking is user-tested.** The cluster NetworkPolicy behaviour needed for
  the gateway↔sandbox paths was tested manually and is accepted as working. This
  stage does not repeat network probes and does not gate on them.
- **Landlock ABI is unverified.** No separate Landlock/kernel probe was run and
  none is planned. Sandbox isolation depends on Landlock support at actual
  sandbox startup; that is only proven when a real sandbox starts. Keep
  `enableUserNamespaces=false` and never weaken sandbox isolation or fall back to
  a fail-open path to work around a missing ABI.
- **Kernel and platform baseline.** The devcluster node is ARM64 CentOS 9
  (`kernel 5.14.0-761.el9.aarch64`), Kubernetes `1.36.4+k3s1`, containerd
  `2.3.4`, 4 vCPU / ~7.4 GiB, Flannel VXLAN with k3s embedded kube-router,
  `local-path` default StorageClass without volume expansion. The `0.1.8`
  gateway/sandbox/supervisor images are published for linux/arm64.

## Out of scope

- End-to-end sandbox run. The gateway is deployed; no sandbox has started.
- Activating the documented Caddy site, host gateway registration, and
  user-auth provider selection.
- Migration of any workspace or OpenCode credentials into the cluster gateway.
- Integration into `devcluster up` or the root `ai-dev` namespace transformer.
- Cert-manager, Gateway API, cluster public ingress, and multi-replica/HA
  (external database) operation. The Caddy front is a host-level opt-in, not a
  cluster ingress resource.

## OpenCode sandbox stage

[`opencode/`](opencode/) is the first workload stage on this gateway: a
disposable OpenCode sandbox with deny-by-default egress to AgentGateway and the
OTEL collector, a digest-pinned image, and an offline-tested create wrapper
(`opencode/create-sandbox.sh`). Operator procedure, policy editing,
troubleshooting, and the stage's unverified assumptions are documented in
[`opencode/README.md`](opencode/README.md).

Nothing there is applied by `deploy.sh`. Creating or deleting a sandbox is a
separate, explicit operator action.
