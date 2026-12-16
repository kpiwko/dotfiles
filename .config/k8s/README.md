# Kubernetes AI Development Stack

This directory contains Kubernetes manifests for the AI development infrastructure managed by devcluster.
MLflow is pinned to `ghcr.io/mlflow/mlflow:v3.17.0`.

## MLflow Migration-safe Manifests

The root Kustomization is intentionally a maintenance state: `kubectl apply -k
~/.config/k8s` leaves the MLflow and OpenTelemetry Collector writers scaled to
zero. Do not use the root Kustomization to start the stack directly.

The existing `ai-dev/mlflow-pvc` is a 10Gi `ReadWriteOnce` claim with the
immutable `local-path` storage class. Every manifest or Kustomize render that
declares `mlflow-pvc` must retain `storageClassName: local-path`; never change
it to `standard` or delete and recreate the claim to resolve an immutable-field
error. The migration manifest only references the claim, so it does not
declare a storage class.

`devcluster up` is the supported v3.17.0 lifecycle. It starts the Lima
instance if it is stopped (blocking until the instance's k3s service is
active), then applies the pinned `agent-sandbox` add-on stage (see
[Agent Sandbox (pinned v1.0.10)](#agent-sandbox-pinned-v1010)), then the safe
base, confirms that both writers have terminated, runs
the exclusive `mlflow-db-migrate` Job, waits for it to complete and be cleaned
up, applies `~/.config/k8s/runtime`, and waits for MLflow and OTel readiness.
If the instance does not exist or fails to start, `devcluster up` stops before
any cluster operation. This creates an expected maintenance window. The
migration Job mounts the RWO SQLite PVC by
itself and runs the idempotent command:

```text
mlflow db upgrade sqlite:////mlflow/mlflow.db
```

After the migration, `devcluster up` creates `agentgateway-secrets`, applies
the runtime overlay, and waits for MLflow, OTel, and AgentGateway readiness.
Do not apply the runtime overlay manually unless the preceding migration has
completed successfully.

### Failure containment and upgrade posture

MLflow and OTel are both stopped before migration because they are writers to
the same SQLite database on the `mlflow-pvc` ReadWriteOnce volume. A failed
migration leaves those writers stopped for diagnosis; later runtime and
AgentGateway phases are not applied. Inspect the bounded Job diagnostics with
`devcluster logs <pod>` or `devcluster-kubectl describe job mlflow-db-migrate
-n ai-dev`.

This initial setup explicitly accepts data loss. It provides **no** backup,
restore workflow, automatic schema downgrade, or recovery guarantee. After a
successful v3.17.0 migration, do not automatically roll the schema or image
back to an older MLflow version. Any destructive/manual recovery decision must
be separately approved.

### AgentGateway credentials

AgentGateway is a standalone Deployment with a single SQLite-backed replica.
Its ConfigMap is read-only repository state; provider credentials are loaded
only from `agentgateway-secrets`. The Vertex service-account JSON named by
`GOOGLE_APPLICATION_CREDENTIALS` must be an absolute readable file; its contents
are materialized only as the `vertex-credentials.json` Secret key, mounted
read-only in the AgentGateway Pod, and never committed, printed, or passed as a
host path to the Pod.

Model aliases and their provider/failover targets are defined in
`base/agentgateway.yaml`. The OpenCode client bindings are documented in
`~/.config/opencode/README.md`.

### AgentGateway Vertex Gemini trailing-model-turn workaround

The three `vertex-gemini-4-*` models define a `finalTransformation` on `contents` that appends a `{"role": "user", "parts": [{"text": "Continue."}]}` turn when the conversation ends on a `model` turn without a `functionCall`. This works around OpenCode v2.4.3's `steps:` cap prefill (`anomalyco/opencode#56250`), which can leave a trailing assistant prefill that Vertex rejects. The expression is guarded by `coalesce(..., llmRequest.contents)` (falls back to the original contents on evaluation failure) and a `functionCall` check (avoids breaking tool-call turns). Remove this workaround once upstream OpenCode fixes the trailing-model-turn handling.

### AgentGateway telemetry and cost attribution

AgentGateway exports resolved provider, upstream model, token usage, and
realized cost through OTLP/gRPC to the in-cluster OpenTelemetry Collector. The
Collector forwards both AgentGateway and OpenCode workflow spans to the fixed
MLflow experiment selected by `MLFLOW_EXPERIMENT_ID`. OpenCode contributes
session, agent, and tool context; AgentGateway is the cost authority because it
knows the actual failover target.

The agreed fixed experiment is **23** for every emitter. OpenCode's telemetry
plugin is configured to send `x-mlflow-experiment-id: 23` itself through the
`otlpHeaders` option in `~/.config/opencode/opencode.jsonc` (effective after
service restart), and the `headers_setter` extension forwards that metadata
unchanged, so OpenCode spans do not depend on this variable. AgentGateway expands the header from the
`MLFLOW_EXPERIMENT_ID` key of the `agentgateway-secrets` Secret, which
`devcluster up` provisions from your shell environment or
`~/.config/k8s/.env`. Neither manifest hardcodes the value. Before running
`devcluster up`, set `MLFLOW_EXPERIMENT_ID=23` in `~/.config/k8s/.env` (or
export it in the shell, which takes precedence) so AgentGateway spans land in
experiment 23 as well; a stale value such as `21` will route only AgentGateway
traffic to the wrong experiment.

AgentGateway maps OpenCode's outbound session headers (`x-session-affinity`, `x-opencode-session`, `x-opencode-session-id`, `x-opencode-parent-session-id`) to OTel span attributes (`session.id`, `opencode.session.id`, `opencode.parent.session.id`), which MLflow v3.17.0 maps into `mlflow.trace.session` to correlate OpenCode workflow traces and AgentGateway cost-attributed traces (including subagents) within the same MLflow Session.

Single-`trace_id` joining between `@devtheops/opencode-plugin-otel` and AgentGateway is currently blocked upstream in OpenCode v2 (`anomalyco/opencode#49038`; unmerged fix PR `#61386`) because Effect's `HttpClient` unconditionally overwrites plugin-injected `traceparent` (and appends `b3`) with Effect's internal unexported trace context.

The OTel Collector `debug` exporter is intentionally disabled so prompt/response payloads are not logged to pod logs.

The catalog tracks Vertex routes at public Vertex rates. EnMaaS Gemini backups
mirror the corresponding Vertex rate because EnMaaS serves those Vertex models;
the EnMaaS-only Muse and DeepSeek routes are free. Add or change an EnMaaS
override only after its billing rate and emitted provider/model-label pair are
verified.

## Agent Sandbox (pinned v1.0.10)

`~/.config/k8s/agent-sandbox/` is a separate Kustomize stage that installs the
upstream [agent-sandbox](https://agent-sandbox.sigs.k8s.io) **core** release,
pinned to `v1.0.10`. It is cluster infrastructure rather than an `ai-dev`
workload: the release ships the `Sandbox` CRD (`sandboxes.agents.x-k8s.io`), a
controller `Deployment`, and cluster-scoped RBAC in its own
`agent-sandbox-system` namespace. That is why it is neither part of `base/`
(the maintenance-safe `ai-dev` application state) nor `runtime/`, and why its
Kustomization deliberately sets no `namespace:` transformer — the vendored
manifest already names `agent-sandbox-system`, and the CRD, ClusterRole, and
ClusterRoleBinding must stay cluster-scoped.

`devcluster up` applies this stage after `ai-dev` namespace and MCP secret
provisioning and before the migration-safe base. An apply failure, a `Sandbox`
CRD that never reaches `Established`, or a controller that never rolls out
aborts `devcluster up` before any MLflow writer is stopped, so the add-on
cannot open the migration window on its own.

Provenance and reproducibility:

- Vendored file `~/.config/k8s/agent-sandbox/sandbox.yaml` is byte-identical to
  `https://github.com/kubernetes-sigs/agent-sandbox/releases/download/v1.0.10/sandbox.yaml`
  (sha256 `ea8de87e7d71cf3df40bb71a71f3c4d095e7ae88dc43fe5f4050a717abd46066`,
  recorded in the stage Kustomization and asserted by the test suite).
- Controller image: `registry.k8s.io/agent-sandbox/agent-sandbox-controller:v1.0.10`.
- Only the core release is installed. The optional
  `sandbox-with-extensions.yaml` bundle (`SandboxTemplate`, `SandboxClaim`,
  `SandboxWarmPool`) is intentionally not part of this stage; adding it is a
  separate decision with its own pin.
- Upstream requires Kubernetes 1.25 or later with CRD CEL validation rules
  enabled, and recommends 1.29 or later; the devcluster k3s node satisfies this.

The stage is equivalent to applying the pinned release manifest directly:

```bash
devcluster-kubectl apply -f https://github.com/kubernetes-sigs/agent-sandbox/releases/download/v1.0.10/sandbox.yaml
```

Verify the installation:

```bash
devcluster-kubectl get crd sandboxes.agents.x-k8s.io
devcluster-kubectl get deploy agent-sandbox-controller -n agent-sandbox-system
```

Do not delete `crd/sandboxes.agents.x-k8s.io` to "reset" the add-on: deleting a
CRD cascade-deletes every `Sandbox` object in every namespace.

## OpenShell Gateway (pinned chart v0.1.8, deployed)

`~/.config/k8s/openshell/` owns the in-cluster [OpenShell](https://docs.nvidia.com/openshell/latest/)
gateway as a reproducible pinned chart render, not a Helm release. The vendored
chart is `ghcr.io/nvidia/openshell/helm-chart:0.1.8`
(`sha256:39a56c77b78edd2a5c4ac7e17720b5720e1649e5e9f63743342a53940c01be81`);
`render.sh` verifies the tarball digest and renders entirely offline, while
`deploy.sh` applies the phases through `devcluster-kubectl` and is the only
supported install path. It is not part of `devcluster up` and not part of
`base/` or `runtime/`.

The gateway is deployed in the devcluster (`StatefulSet/openshell` ready, API
NodePort `17910`); no end-to-end sandbox run has been performed.

Deployed state: gateway in namespace `openshell` with a `local-path` SQLite PVC,
sandbox pods in the preprovisioned `openshell-sandboxes` namespace with
Kubernetes driver `workspace_mode = "shared"` and no automatic workspace
namespaces, no public ingress, chart-generated mTLS PKI, and minimal chart RBAC.
Caller driver config is disabled and resource admission is enabled.

Full detail, including the phased hook ordering and the access-verification
gate, is in `~/.config/k8s/openshell/README.md`. Two facts matter before any
sandbox run:

- Networking was manually tested and is accepted as working; this stage does not
  re-run network probes.
- Landlock ABI support is **unverified** until a real sandbox starts. Never
  weaken sandbox isolation or enable a fail-open path to compensate.

## NotebookLM MCP Authentication Guide

NotebookLM uses session-based authentication rather than standard OAuth tokens. To authenticate:

1. Open the noVNC interface in your browser:
   `http://localhost:17982/vnc.html` (click **Connect**)
2. In your host terminal, run:
   ```bash
   KUBECONFIG=~/.kube/opencode-devcluster kubectl exec -it deployment/notebooklm-mcp -n ai-dev -- nlm login
   ```
3. In the Chromium window inside the noVNC browser tab, complete the Google login with your account (`kpiwko@redhat.com`).
4. Once logged in, session tokens are saved to the container volume and the MCP endpoint at `http://localhost:17980/mcp` is live.

## AgentGateway MCP (Stage 4)

AgentGateway exposes a dedicated MCP listener on port `4001` (`Service/agentgateway` `type: NodePort` with no pinned `nodePort` — k3s allocates an unadvertised ephemeral NodePort in `17900-17999` on loopback, still protected by strict `AGENTGATEWAY_API_KEY` auth; sandboxes connect over ClusterIP at `agentgateway.ai-dev.svc.cluster.local:4001`) serving `/mcp/context7`, `/mcp/notebooklm`, `/mcp/workspace`. Client auth is strict `AGENTGATEWAY_API_KEY` (`apiKey mode: strict`). Upstream credentials are injected server-side: `CONTEXT7_API_KEY` (Bearer) via `devcluster` into `agentgateway-secrets`; `notebooklm`/`workspace` strip `authorization`. Jira uses `jira-cli` via an OpenShell provider profile instead of Atlassian MCP.

## Stack Overview

The stack includes:
- **MLflow** - GenAI tracking and artifact server for OpenCode traces
- **AgentGateway** - the sole inference endpoint, exposing OpenAI-compatible
  and native Gemini APIs
- **MCP Servers** - Model Context Protocol servers (NotebookLM, Workspace)
- **OpenTelemetry Collector** - vendor-neutral telemetry gateway for OpenCode

## Sizing Rationale

### MLflow
- Requests: 200m CPU, 512Mi memory
- Limits: 1000m CPU, 1Gi memory
- PVC: 10Gi (SQLite backend and file artifacts)
- NodePort: 17902 (`https://mlflow.example.internal` through Caddy)
- Reasoning: Single-replica local tracking server; the persistent volume retains experiments and artifacts.

Access MLflow directly at `http://127.0.0.1:17902`. Do not use host port
5000: macOS AirPlay may reserve it. If a Kubernetes port-forward is required
for debugging, use `kubectl port-forward svc/mlflow 15000:5000 -n ai-dev` and
connect to `http://127.0.0.1:15000`.

### AgentGateway
- Image: `cr.agentgateway.dev/agentgateway:v1.6.0`
- NodePort: 17904 (`https://agentgateway.fous.ai/v1` through Caddy)
- PVC: 2Gi SQLite request-log and analytics database
- The external API requires `AGENTGATEWAY_API_KEY`; the UI is deliberately not
  exposed through Caddy.

### MCP Servers
- Requests: 100m CPU, 256Mi memory each
- Limits: 500m CPU, 512Mi memory each
- NodePorts: 17980 (NotebookLM MCP), 17981 (Workspace MCP), 17982 (NotebookLM noVNC)
- Reasoning: Lightweight API servers; minimal resource requirements

### OpenTelemetry Collector
- Requests: 50m CPU, 64Mi memory
- Limits: 500m CPU, 512Mi memory
- NodePort: 17903 (`https://otel.example.internal` through Caddy)
- Reasoning: Stateless telemetry gateway buffering and batching traces; memory limiter prevents pod memory thrashing.

Access the Collector directly at `http://127.0.0.1:17903`.

#### MLflow 3.17.0 span-type compatibility mapping

The Collector's `transform` processor copies `openinference.span.kind` into the
canonical `mlflow.spanType` attribute before ingestion. This is a local workaround
for a measured MLflow 3.17.0 indexing bug: the SQL `spans.type` column is written
only from the inbound canonical `mlflow.spanType`, while `openinference.span.kind`
is translated into stored display attributes only, so OpenInference-only spans get
a NULL SQL type and silently drop out of grouped `span_type` trace metrics even
though the MLflow UI displays their kind. The mapping is copied verbatim from the
upstream MLflow 3.17.0 `OpenInferenceTranslator.SPAN_KIND_TO_MLFLOW_TYPE` allowlist
(TOOL, CHAIN, LLM, RETRIEVER, EMBEDDING, AGENT, RERANKER, UNKNOWN, GUARDRAIL,
EVALUATOR — each mapping to the same-named `SpanType`), fires only when
`mlflow.spanType` is absent, and never overwrites an existing canonical value
(including empty or non-string ones). Missing, unknown or non-string kinds stay
unmapped; no `UNKNOWN` is synthesized. It is gated to removal once an upstream
MLflow release derives the SQL span type from translated attributes. The
opt-in behavioral test in
`.config/dotfiles/tests/test_mlflow_span_type_compatibility.py`
(`OTEL_SPAN_TYPE_BEHAVIORAL=1`) verifies Collector-side behavior only: that the
pinned Collector 0.123.0 exports the expected `mlflow.spanType` attributes
after the manifest transform runs. It does not itself exercise MLflow SQL
ingestion. That ingestion behavior was measured separately in a local MLflow
3.17.0 A/B comparison: spans carrying only `openinference.span.kind` were
stored with a NULL SQL `spans.type` (absent from grouped `span_type` metrics),
while spans that also carried the canonical `mlflow.spanType=TOOL` were stored
with the indexed TOOL type. The default offline suite runs only the module's
static consistency checks.

## Port Mapping

| Container Port | Host Port | Service | Description |
|----------------|-----------|---------|-------------|
| 80 | 17988 | Ingress HTTP | HTTP ingress traffic |
| 443 | 17943 | Ingress HTTPS | HTTPS ingress traffic |
| 5000 | 17902 | MLflow | GenAI tracking, artifacts, and API |
| 4000 | 17904 | AgentGateway | OpenAI-compatible model API |
| 17200 | 17980 | MCP NotebookLM | NotebookLM MCP server |
| 6080 | 17982 | MCP NotebookLM noVNC | NotebookLM noVNC web interface (`/vnc.html`) |
| 8000 | 17981 | MCP Workspace | Google Workspace MCP server |
| 6443 | 17964 | Kubernetes API | API server (127.0.0.1:17964) |
| 8080 | 17910 | OpenShell API | Gateway gRPC API (TLS/mTLS, opt-in Caddy front) |
| 4317 | internal only | OTel Collector | AgentGateway OTLP/gRPC receiver |
| 4001 | ephemeral NodePort (17900-17999) + ClusterIP | AgentGateway MCP | Mediated MCP Streamable HTTP routes (sandboxes use ClusterIP `agentgateway.ai-dev.svc.cluster.local:4001`) |
| 4318 | 17903 | OTel Collector | OTLP HTTP receiver |

## Architecture

```text
OpenCode -- OpenAI-compatible or native Gemini model request --> AgentGateway
   |                                                               |
   | OTLP/HTTP: session, agent, tool, client spans                | OTLP/gRPC: resolved
   |                                                               | provider/model/usage/cost
   +-----------------------------+---------------------------------+
                                 v
                    OTel Collector (fixed MLflow experiment header)
                                 |
                                 v
                              MLflow (k3s)
```

Future telemetry backends (metrics, logs, or alternative trace backends) should
be attached to the Collector rather than directly to OpenCode.

## OpenCode telemetry

Telemetry is configured centrally, not per project. OpenCode's plugin sends
`x-mlflow-experiment-id: 23` from `~/.config/opencode/opencode.jsonc`, and
`agentgateway-secrets` supplies `MLFLOW_EXPERIMENT_ID` to AgentGateway. No
per-project `.envrc` exports are required, and `OPENCODE_OTLP_HEADERS` cannot
override the plugin header while the `otlpHeaders` option is set.

To change the experiment, update the shared plugin configuration and the
secret, then restart OpenCode and reload AgentGateway. See
`~/.config/opencode/README.md` for the client contract and the AgentGateway
telemetry section above for the cost-attribution boundary.

## Rootless Podman in devcluster

The `devcluster` Lima VM hosts both k3s (via embedded containerd) and rootless Podman side-by-side on CentOS Stream 9.

### 1. Architecture & socket forwarding

Rootless Podman runs as the unprivileged Lima user inside the `devcluster` VM. The API is exposed only as a Unix socket forwarded to `~/.lima/devcluster/sock/podman.sock` (`guestSocket: /run/user/{{.UID}}/podman/podman.sock`, `hostSocket: {{.Dir}}/sock/podman.sock`). The host connection is named `lima-devcluster` (`podman system connection add --default lima-devcluster unix://~/.lima/devcluster/sock/podman.sock`). k3s containerd and Podman storage are fully separate — Podman images do not automatically appear in k3s. Never export a global `CONTAINER_HOST` or `DOCKER_HOST`; opt in per-command instead: `podman --connection lima-devcluster ps` for Podman CLI, or `DOCKER_HOST="unix://$(limactl list devcluster --format '{{.Dir}}')/sock/podman.sock" docker ps` for Docker-API tools.

### 2. Networking & port publishing

Always publish Podman ports with an explicit loopback bind: `-p 127.0.0.1:<host-port>:<container-port>` (e.g. `-p 127.0.0.1:18080:80`). A bare `-p <port>:<port>` binds `0.0.0.0` inside the guest, which Lima intentionally ignores (`guestIP: "0.0.0.0", proto: any, ignore: true`) to protect k3s listeners. Avoid ports `6443`, `17900-17999`, and AirPlay `5000`. Caddy can front Podman containers via `reverse_proxy 127.0.0.1:<port>`. IPv6 is disabled in the guest and `pasta_options = ["-4"]` forces IPv4-only networking.

### 3. Filesystem mounts & builds

The only writable host mount is `~/devel` (virtiofs, `writable: true`). `$HOME` itself and host secrets are intentionally unmounted. `podman build` streams the build context as a tarball from the host, so builds work from any host directory — not only `~/devel`. Never use `:Z`/`:z` relabel flags on Apple `virtiofs` mounts. If SELinux AVC denials occur on `virtiofs`, use a scoped `--security-opt label=disable` per container — never `setenforce 0` or a global `label = false` in `containers.conf`. For non-root container UIDs writing to `~/devel`, use `--userns=keep-id`. When running the opt-in behavioral span-type check (`OTEL_SPAN_TYPE_BEHAVIORAL=1`), place the scratch directory under `~/devel` (e.g. `OTEL_SPAN_TYPE_SCRATCH=~/devel/.tmp-otel-check`) so it is visible inside the VM.

### 4. Registry auth, registries.conf, CAs, and multi-arch

`~/.config/containers/auth.json` on the host is evaluated host-side for `podman push`/`pull` via the forwarded socket. Guest-side registry mirrors and TLS verification are configured in the VM's `registries.conf`. Machine-local CAs can be added via an untracked `~/.lima/_config/override.yaml` with `caCerts.files` (never committed). On Apple Silicon, Podman runs ARM64 natively; use `--platform linux/amd64` for x86 emulation (via QEMU/Rosetta) when needed.

### 5. Podman Desktop compatibility

Podman Desktop can connect to `devcluster` either via its Lima extension or by registering the Unix socket directly (`unix://~/.lima/devcluster/sock/podman.sock`). VM lifecycle is still owned by `devcluster`/`limactl` — do not let Podman Desktop create or manage the `devcluster` VM.

### 6. Kubernetes interoperability

Stream a Podman image into k3s containerd with `devcluster import-image <image-ref>` (e.g. `devcluster import-image localhost/myapp:v1`). Podman and k3s containerd have separate storage; importing is required. Use `localhost/<name>:<tag>` for locally-built images vs `docker.io/library/` canonical tags for upstream images. Pods consuming imported images should set `imagePullPolicy: Never` (or `IfNotPresent` with a non-`:latest` tag) to avoid redundant pulls.

### 7. Non-destructive migration & rollback from Podman Machine

1. Sync the new config: `devcluster sync-config --restart` (validate, backup `~/.lima/devcluster/lima.yaml.bak`, restart, set `lima-devcluster` as default connection).
2. Export images from both old machines: `podman --connection podman-machine-default save ... | podman --connection lima-devcluster load` and repeat for `podman-machine-default-root`. Export volumes similarly: `podman --connection <old> volume export <vol> | podman --connection lima-devcluster volume import <vol> -`.
3. Stop the old machine: `podman machine stop podman-machine-default`.
4. Soak on `lima-devcluster` before removing the old machine (`podman machine rm`).
5. Instant rollback: `podman machine start podman-machine-default && podman system connection default podman-machine-default-root`, and optionally restore `~/.lima/devcluster/lima.yaml.bak` to `~/.lima/devcluster/lima.yaml`.

### 8. Differences compared with Podman Machine

| Aspect | Podman Machine | devcluster (Lima + k3s) |
|---|---|---|
| VM | Dedicated Fedora CoreOS VM | Single shared CentOS Stream 9 VM with k3s |
| Port publishing | Wildcard `0.0.0.0` by default | Explicit loopback `-p 127.0.0.1:` only |
| Host mounts | Configured host directories | `~/devel` only (virtiofs) |
| Privilege | Rootful option available | Rootless-only by default |
| Lifecycle | `podman machine` | `devcluster` / `limactl` |
| k8s | Separate (kind/minikube) | Integrated k3s in same VM |

## Commands Reference

### Cluster Management

```bash
# Create cluster
devcluster create
# or
make cluster-create

# Deploy manifests
devcluster up
# or
make cluster-up

# Sync Lima config (no restart)
devcluster sync-config
# Sync and restart devcluster
devcluster sync-config --restart
# or
make cluster-sync-config              # no restart
make cluster-sync-config RESTART=1    # with restart

# Import image into k3s containerd
devcluster import-image <image-ref>
# or
make cluster-import-image IMAGE=<image-ref>

# Check status
devcluster status
# or
make cluster-status

# View logs
devcluster logs <pod-name> [container]
# or
make cluster-logs

# Stop cluster (preserve state)
devcluster down
# or
make cluster-down

# Delete cluster
devcluster delete
# or
make cluster-delete
```

### Kubectl Commands

```bash
# Apply manifests
kubectl apply -k ~/.config/k8s/

# View resources
kubectl get all -n ai-dev
kubectl get pods -n ai-dev
kubectl get services -n ai-dev

# Port-forward MLflow for debugging
kubectl port-forward svc/mlflow 15000:5000 -n ai-dev

# View MLflow logs
kubectl logs -n ai-dev -l app=mlflow --follow
```

### OpenTelemetry Collector Diagnostics

```bash
devcluster status
devcluster logs <otel-collector-pod>
devcluster-kubectl get pods -n ai-dev -l app=otel-collector
```

For temporary troubleshooting, uncomment the `debug` exporter in
`.config/k8s/base/otel-collector.yaml` (with `verbosity: detailed`) and include
it in `traces.exporters`. Do not leave detailed telemetry logging enabled:
traces may contain prompts or other sensitive information.

### Secret Management & Auto-Provisioning

The Workspace MCP OAuth secret is auto-provisioned by `devcluster up` from the
active shell environment or an optional `~/.config/k8s/.env` fallback.

Manual creation (if needed):
```bash
# Provision workspace-mcp-secrets
kubectl create secret generic workspace-mcp-secrets \
  --namespace ai-dev \
  --from-literal=GOOGLE_OAUTH_CLIENT_ID="${AI_DEV_GOOGLE_OAUTH_CLIENT_ID:-${DEVCLUSTER_GOOGLE_OAUTH_CLIENT_ID:-${GOOGLE_OAUTH_CLIENT_ID:-}}}" \
  --from-literal=GOOGLE_OAUTH_CLIENT_SECRET="${AI_DEV_GOOGLE_OAUTH_CLIENT_SECRET:-${DEVCLUSTER_GOOGLE_OAUTH_CLIENT_SECRET:-${GOOGLE_OAUTH_CLIENT_SECRET:-}}}" \
  --dry-run=client -o yaml | kubectl apply -f -
```

## Secrets Reference

### `workspace-mcp-secrets` (Google Workspace MCP)

| Secret Key | Env Variable Hierarchy | Purpose | Default Dev Value |
|------------|------------------------|---------|-------------------|
| `GOOGLE_OAUTH_CLIENT_ID` | `AI_DEV_GOOGLE_OAUTH_CLIENT_ID` / `DEVCLUSTER_GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_ID` | Google OAuth Client ID | `""` (empty until configured) |
| `GOOGLE_OAUTH_CLIENT_SECRET` | `AI_DEV_GOOGLE_OAUTH_CLIENT_SECRET` / `DEVCLUSTER_GOOGLE_OAUTH_CLIENT_SECRET` / `GOOGLE_OAUTH_CLIENT_SECRET` | Google OAuth Client Secret | `""` (empty until configured) |

---

## Google Workspace OAuth Setup Guide

The `workspace-mcp` service connects AI tools to Google Workspace (Gmail, Calendar, Drive, Docs, Sheets, Slides, Forms, Apps Script). Follow this guide to set up credentials in the Google Cloud Console.

### 1. Create a Google Cloud Project & Enable APIs

1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project (e.g., `ai-dev-workspace-mcp`) or select an existing project.
3. Navigate to **APIs & Services** > **Library**.
4. Search for and **Enable** each of the following APIs:
   - **Gmail API**
   - **Google Calendar API**
   - **Google Drive API**
   - **Google Docs API**
   - **Google Sheets API**
   - **Google Slides API**
   - **Google Forms API**
   - **Google Apps Script API**

### 2. Configure OAuth Consent Screen & Data Access Scopes

1. Navigate to **APIs & Services** > **OAuth consent screen**.
2. Select User Type:
   - Choose **Internal** if using a Google Workspace organization account.
   - Choose **External** if using a personal `@gmail.com` account (set Publishing status to **Testing** and add your email under **Test users**).
3. Fill in the required application details (App name, User support email, Developer contact email) and click **Save and Continue**.
4. On the **Scopes** (or **Data Access**) screen:
   - Click **Add or Remove Scopes**.
   - Select the required scopes for Gmail, Calendar, Drive, Docs, Sheets, Slides, Forms, and Apps Script.
   - Click **Update** and **Save and Continue**.

### 3. Create OAuth 2.0 Credentials

1. Navigate to **APIs & Services** > **Credentials**.
2. Click **Create Credentials** > **OAuth client ID**.
3. Set Application type to **Web application**.
4. Set Name to `workspace-mcp-client` (or any descriptive name).
5. Under **Authorized redirect URIs**, add:
   ```
   http://localhost:17981/oauth2callback
   ```
6. Click **Create**.
7. Copy the generated **Client ID** and **Client Secret**.

### 4. Configure Shell Environment

Export your credentials in your shell startup file (e.g. `~/.config/zsh/10-env.zsh` or `~/.config/zsh/secrets.zsh`):

```zsh
export AI_DEV_GOOGLE_OAUTH_CLIENT_ID="your-client-id.apps.googleusercontent.com"
export AI_DEV_GOOGLE_OAUTH_CLIENT_SECRET="GOCSPX-your-client-secret"
```

### 5. Deploy & Authenticate

1. Apply manifests and secrets:
   ```bash
   devcluster up
   ```
2. `devcluster up` automatically provisions `workspace-mcp-secrets` into the `ai-dev` namespace from your shell environment.
3. Access the Workspace MCP OAuth flow at `http://localhost:17981` to authorize access.

## Troubleshooting

### Pod CrashLoopBackOff
```bash
kubectl logs <pod-name> -n ai-dev
kubectl describe pod <pod-name> -n ai-dev
```

### Service Not Accessible
```bash
kubectl get svc -n ai-dev
kubectl describe service <service-name> -n ai-dev
```

### Connection Refused
```bash
# Check if service is running
kubectl get endpoints <service-name> -n ai-dev

# Test internal connectivity
kubectl run -it --rm debug --image=busybox -n ai-dev -- sh
nslookup <service-name>
```

## Maintenance

### Updates
```bash
# Update image versions in manifests
# Reapply
kubectl apply -k ~/.config/k8s/
```
