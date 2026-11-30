from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from conftest import ROOT


STAGE = ROOT / ".config" / "k8s" / "openshell"
CHART = STAGE / "chart" / "helm-chart-0.1.8.tgz"
CHART_SHA256 = "271368019433b7e5c0668757cdd880302a044924eb37077aef82a95d814efd84"
OCI_DIGEST = "sha256:39a56c77b78edd2a5c4ac7e17720b5720e1649e5e9f63743342a53940c01be81"
K8S_README = ROOT / ".config" / "k8s" / "README.md"

# Resource kinds that are namespaced. A rendered stream has no Helm release
# namespace stamped on objects whose chart template omits metadata.namespace.
NAMESPACED_KINDS = {
    "ServiceAccount",
    "ConfigMap",
    "Secret",
    "Service",
    "Role",
    "RoleBinding",
    "StatefulSet",
    "Deployment",
    "NetworkPolicy",
}


def require_helm() -> str:
    helm = shutil.which("helm")
    if not helm:
        pytest.fail("helm not found in PATH; the OpenShell stage needs it for offline rendering")
    return helm


def render(output_dir: Path, env_overrides: dict[str, str] | None = None) -> Path:
    require_helm()
    env = os.environ.copy()
    # Rendering must never consult a cluster or the ambient Helm namespace.
    env.pop("HELM_NAMESPACE", None)
    env.pop("KUBECONFIG", None)
    if env_overrides:
        env.update(env_overrides)
    subprocess.run(
        [str(STAGE / "render.sh"), "--output-dir", str(output_dir)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return output_dir


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return render(tmp_path_factory.mktemp("openshell-render"))


def read(path: Path) -> str:
    return path.read_text()


def docs(text: str) -> list[dict[str, str]]:
    """Split a manifest stream into kind/name/namespace/text records."""
    records: list[dict[str, str]] = []
    for chunk in re.split(r"(?m)^---\s*$", text):
        if not chunk.strip():
            continue
        kind = re.search(r"(?m)^kind: (\S+)$", chunk)
        if not kind:
            continue
        # Metadata lives above the first body key; keep comments and metadata
        # only, so nested selectors cannot be mistaken for object metadata.
        boundary = re.search(r"(?m)^(spec|rules|data|roleRef|subjects):", chunk)
        head = chunk[: boundary.start()] if boundary else "\n".join(chunk.splitlines()[:20])
        name = re.search(r"(?m)^  name: (\S+)$", head)
        namespace = re.search(r"(?m)^  namespace: (\S+)$", head)
        records.append(
            {
                "kind": kind.group(1),
                "name": name.group(1) if name else "",
                "namespace": namespace.group(1) if namespace else "",
                "text": chunk,
            }
        )
    return records


def gateway_toml(resources: str) -> str:
    match = re.search(r"(?ms)^  gateway\.toml: \|\n(.*?)(?=^---|\Z)", resources)
    assert match, "rendered ConfigMap has no gateway.toml"
    return match.group(1)


def test_openshell_chart_is_vendored_at_the_pinned_release(rendered: Path) -> None:
    assert CHART.is_file()
    assert hashlib.sha256(CHART.read_bytes()).hexdigest() == CHART_SHA256

    render_script = read(STAGE / "render.sh")
    provenance = read(STAGE / "chart" / "PROVENANCE.md")
    stage_readme = read(STAGE / "README.md")
    k8s_readme = read(K8S_README)

    assert CHART_SHA256 in render_script
    assert CHART_SHA256 in provenance
    assert OCI_DIGEST in provenance
    assert OCI_DIGEST in stage_readme
    assert OCI_DIGEST in k8s_readme
    assert "ghcr.io/nvidia/openshell/helm-chart" in provenance
    assert "0.1.8" in provenance

    with tarfile.open(CHART) as archive:
        chart_yaml = archive.extractfile("helm-chart/Chart.yaml").read().decode()
        values_yaml = archive.extractfile("helm-chart/values.yaml").read().decode()
    assert re.search(r"(?m)^version: 0\.1\.8$", chart_yaml)
    assert re.search(r"(?m)^appVersion: 0\.1\.8$", chart_yaml)
    # The vendored chart is upstream bytes: its defaults are untouched.
    assert "allowUnauthenticatedUsers: false" in values_yaml
    assert "enableMtls: true" in values_yaml
    assert 'workspaceMode: "shared"' in values_yaml

    manifest = read(rendered / "rendered.txt")
    assert re.search(r"(?m)^[0-9a-f]{64}  20-gateway\.yaml$", manifest)


def test_openshell_render_is_offline_deterministic_and_namespace_pinned(
    tmp_path: Path,
) -> None:
    first = render(tmp_path / "one")
    # A hostile ambient HELM_NAMESPACE must not move the release, and no
    # kubeconfig may be needed for the render.
    second = render(
        tmp_path / "two",
        {
            "HELM_NAMESPACE": "adlc-tenant",
            "KUBECONFIG": "/nonexistent/kubeconfig",
        },
    )

    for name in ("00-namespaces.yaml", "10-pki-hooks.yaml", "20-gateway.yaml", "30-api-nodeport.yaml", "rendered.txt"):
        assert (first / name).read_bytes() == (second / name).read_bytes(), name

    manifest = read(first / "rendered.txt")
    assert "chart: ghcr.io/nvidia/openshell/helm-chart:0.1.8" in manifest
    assert f"chart-oci-digest: {OCI_DIGEST}" in manifest
    assert f"chart-tarball-sha256: {CHART_SHA256}" in manifest
    assert "namespace: openshell" in manifest
    assert "kube-version: 1.36.4" in manifest
    for name in ("00-namespaces.yaml", "10-pki-hooks.yaml", "20-gateway.yaml"):
        assert name in manifest
    assert "30-api-nodeport.yaml" in manifest
    assert "adlc-tenant" not in read(first / "20-gateway.yaml")


def test_openshell_render_places_resources_in_expected_namespaces(rendered: Path) -> None:
    records = docs(read(rendered / "20-gateway.yaml"))
    by_key = {(record["kind"], record["name"]): record for record in records}

    # Preprovisioned sandbox namespace carries the namespaced prerequisites.
    assert by_key[("NetworkPolicy", "openshell-sandbox-ssh")]["namespace"] == "openshell-sandboxes"
    assert by_key[("ServiceAccount", "openshell-sandbox")]["namespace"] == "openshell-sandboxes"
    assert by_key[("Role", "openshell-sandbox")]["namespace"] == "openshell-sandboxes"
    assert by_key[("RoleBinding", "openshell-sandbox")]["namespace"] == "openshell-sandboxes"

    # Gateway-side namespaced objects.
    assert by_key[("Role", "openshell-peer")]["namespace"] == "openshell"
    assert by_key[("RoleBinding", "openshell-peer")]["namespace"] == "openshell"

    # Cluster-scoped RBAC stays cluster-scoped and binds the gateway SA.
    for kind in ("ClusterRole", "ClusterRoleBinding"):
        assert by_key[(kind, "openshell-node-reader-openshell")]["namespace"] == ""
    binding = by_key[("ClusterRoleBinding", "openshell-node-reader-openshell")]["text"]
    assert "name: openshell\n    namespace: openshell" in binding

    # Every RoleBinding resolves to a rendered Role in its own namespace and a
    # rendered ServiceAccount subject; nothing dangles at install time.
    effective_sa = {
        (record["name"], record["namespace"] or "openshell")
        for record in records
        if record["kind"] == "ServiceAccount"
    }
    for record in records:
        if record["kind"] != "RoleBinding":
            continue
        namespace = record["namespace"]
        role_ref = re.search(r"(?ms)roleRef:\n(?:  .*\n)*?  name: (\S+)", record["text"])
        assert role_ref, record["name"]
        assert ("Role", role_ref.group(1)) in by_key
        assert by_key[("Role", role_ref.group(1))]["namespace"] == namespace
        subjects = re.findall(r"(?ms)subjects:\n(.*)", record["text"])
        assert subjects
        names = re.findall(r"- kind: ServiceAccount\n    name: (\S+)\n    namespace: (\S+)", subjects[0])
        assert names, record["name"]
        for name, subject_namespace in names:
            assert (name, subject_namespace) in effective_sa, (record["name"], name)

    # render.sh pins the release namespace into every namespaced object that the
    # chart leaves unqualified, so the mixed-namespace stream can be applied
    # without a conflicting --namespace flag.
    for record in records:
        if record["kind"] in NAMESPACED_KINDS:
            assert record["namespace"] in {"openshell", "openshell-sandboxes"}, (
                record["kind"],
                record["name"],
                record["namespace"],
            )
    assert all(
        record["namespace"] == ""
        for record in records
        if record["kind"] in {"ClusterRole", "ClusterRoleBinding"}
    )
    deploy = read(STAGE / "deploy.sh")
    assert not re.search(r"(?m)apply\s+--namespace", deploy)
    assert 'apply -f "$BUILD_DIR/20-gateway.yaml"' in deploy
    assert 'apply -f "$BUILD_DIR/10-pki-hooks.yaml"' in deploy

    rendered_bytes = read(rendered / "20-gateway.yaml")
    assert "ai-dev" not in rendered_bytes
    assert "namespace: default" not in rendered_bytes


def test_openshell_gateway_config_uses_toml_v2_kubernetes_driver(rendered: Path) -> None:
    toml = gateway_toml(read(rendered / "20-gateway.yaml"))

    assert "[openshell]" in toml
    assert re.search(r"(?m)^    version = 2$", toml)
    assert re.search(r"(?m)^    namespace = \"openshell-sandboxes\"$", toml)
    assert re.search(r"(?m)^    workspace_mode = \"shared\"$", toml)
    assert re.search(r"(?m)^    service_account_name = \"openshell-sandbox\"$", toml)
    assert re.search(r"(?m)^    allow_driver_config = false$", toml)
    assert re.search(r"(?m)^    workspace_storage_class = \"local-path\"$", toml)
    assert re.search(r"(?m)^    workspace_default_storage_size = \"2Gi\"$", toml)
    assert re.search(r"(?m)^    gateway_id = \"openshell\"$", toml)
    assert re.search(
        r'(?m)^    grpc_endpoint = "https://openshell\.openshell\.svc\.cluster\.local:8080"$',
        toml,
    )
    assert re.search(
        r'(?m)^    supervisor_image = "ghcr\.io/nvidia/openshell/supervisor:0\.1\.8"$',
        toml,
    )
    assert re.search(
        r'(?m)^    sandbox_runtime_image = "ghcr\.io/nvidia/openshell/sandbox:0\.1\.8"$',
        toml,
    )
    assert "[openshell.drivers.kubernetes.resource_admission]" in toml
    assert re.search(r"(?ms)\[openshell\.drivers\.kubernetes\.resource_admission\]\n    enabled = true", toml)
    assert re.search(r"(?m)^    compute_driver = \"kubernetes\"$", toml)

    # Sandbox-local supervision is the chart default and is left unset.
    assert "supervisor_topology" not in toml
    assert "[openshell.drivers.kubernetes.shared_supervisor]" not in toml


def test_openshell_effective_tls_and_auth_posture(rendered: Path) -> None:
    resources = read(rendered / "20-gateway.yaml")
    toml = gateway_toml(resources)
    values = read(STAGE / "values.yaml")

    assert re.search(r"(?m)^    disable_tls = false$", toml)
    assert "[openshell.gateway.tls]" in toml
    assert re.search(r"(?m)^    cert_path = \"/etc/openshell-tls/server/tls\.crt\"$", toml)
    assert re.search(r"(?m)^    key_path = \"/etc/openshell-tls/server/tls\.key\"$", toml)
    assert re.search(r"(?m)^    client_ca_path = \"/etc/openshell-tls/client-ca/ca\.crt\"$", toml)
    assert "allow_unauthenticated_users" not in toml
    assert "allow_unauthenticated_users = true" not in resources

    assert "enableMtls: true" in values
    assert "allowUnauthenticatedUsers: false" in values
    assert "disableTls: false" in values
    # The client certificate is a client identity, so it must not be confused
    # with the per-sandbox JWT exchange and must not be an unauthenticated mode.
    assert "clientTlsSecretName: openshell-client-tls" in values

    # The only workload that mounts the client key material is the gateway
    # itself, for its peer connection.
    mounts = re.findall(r"(?m)^            secretName: openshell-client-tls$", resources)
    assert len(mounts) == 1
    before = resources[: resources.index("secretName: openshell-client-tls")]
    assert "      - name: peer-client-tls\n" in before.split("      volumes:")[-1]

    hooks = read(rendered / "10-pki-hooks.yaml")
    assert "--client-secret-name=openshell-client-tls" in hooks
    assert "--server-secret-name=openshell-server-tls" in hooks
    assert "--server-san=openshell.openshell.svc.cluster.local" in hooks


def test_openshell_render_leaks_no_credentials_or_host_paths(rendered: Path) -> None:
    for name in ("00-namespaces.yaml", "10-pki-hooks.yaml", "20-gateway.yaml"):
        text = read(rendered / name)
        assert "kind: Secret" not in text, name
        assert "stringData:" not in text, name
        assert "PRIVATE KEY" not in text, name
        assert "hostPath:" not in text, name
        assert "/Users/" not in text, name
        assert "ai-dev" not in text, name


def test_openshell_render_has_no_public_ingress_or_privileged_rbac(rendered: Path) -> None:
    records = docs(read(rendered / "20-gateway.yaml"))
    kinds = {record["kind"] for record in records}

    for forbidden in ("Ingress", "Gateway", "HTTPRoute", "GRPCRoute", "Route", "HorizontalPodAutoscaler"):
        assert forbidden not in kinds

    services = [record for record in records if record["kind"] == "Service"]
    assert services
    assert any("type: ClusterIP" in service["text"] for service in services)
    for service in services:
        assert "type: NodePort" not in service["text"]
        assert "type: LoadBalancer" not in service["text"]
        assert "loadBalancerIP" not in service["text"]

    for record in records:
        if record["kind"] not in {"Role", "ClusterRole"}:
            continue
        assert "cluster-admin" not in record["text"]
        assert 'resources: ["*"]' not in record["text"]
        assert 'verbs: ["*"]' not in record["text"]
        if record["kind"] == "ClusterRole":
            # Cluster-wide RBAC never reads Secrets in shared workspace mode.
            assert "  - secrets\n" not in record["text"]
            assert "services\n" not in record["text"]
        for privilege in ("privileged: true", "hostNetwork: true", "hostPID: true", "hostIPC: true"):
            assert privilege not in record["text"]
    for record in records:
        for privilege in ("privileged: true", "hostNetwork: true", "hostPID: true", "hostIPC: true"):
            assert privilege not in record["text"]


def test_openshell_pki_hooks_are_separable_and_awaitable(rendered: Path) -> None:
    hook_docs = docs(read(rendered / "10-pki-hooks.yaml"))
    assert [record["kind"] for record in hook_docs] == [
        "ServiceAccount",
        "Role",
        "RoleBinding",
        "Job",
    ]
    for record in hook_docs:
        assert "helm.sh/hook: pre-install,pre-upgrade" in record["text"]
        assert record["namespace"] == "openshell"

    job = hook_docs[-1]
    assert job["name"] == "openshell-certgen"
    assert "ttlSecondsAfterFinished: 300" in job["text"]
    assert "backoffLimit: 3" in job["text"]

    gateway = read(rendered / "20-gateway.yaml")
    assert "openshell-certgen" not in gateway
    assert "helm.sh/hook" not in gateway

    deploy = read(STAGE / "deploy.sh")
    namespaces_at = deploy.index("apply_namespaces")
    hooks_at = deploy.index("apply_pki_hooks")
    wait_at = deploy.index('wait --for=condition=complete "job/$CERTGEN_JOB"')
    gateway_at = deploy.index("apply_gateway")
    rollout_at = deploy.index("rollout status statefulset/openshell")
    assert namespaces_at < hooks_at < wait_at < gateway_at < rollout_at
    for secret in ("openshell-server-tls", "openshell-client-tls", "openshell-jwt-keys"):
        assert secret in deploy


def test_openshell_deploy_wrapper_is_wrapper_only_and_idempotent() -> None:
    deploy = read(STAGE / "deploy.sh")
    render_script = read(STAGE / "render.sh")
    # Negative space is documented in comments; assertions apply to code only.
    code = "\n".join(line for line in deploy.splitlines() if not line.lstrip().startswith("#"))

    for script in (STAGE / "deploy.sh", STAGE / "render.sh"):
        subprocess.run(["bash", "-n", str(script)], check=True, capture_output=True, text=True)

    assert "devcluster-kubectl" in code
    for forbidden in (
        "helm install",
        "helm upgrade",
        "helm uninstall",
        "helm repo",
        "limactl",
        "k3s",
        "crictl",
        "nerdctl",
        "sudo",
    ):
        assert forbidden not in code, forbidden
    # Cluster access is only through the devcluster wrapper.
    assert not re.search(r"(?m)(?<!devcluster-)\bkubectl\b", code)
    assert not re.search(r"(?m)\bctr\b", code)
    # A port-forward is documented for the next stage but never executed here.
    assert not re.search(r"(?m)\$\{?KUBECTL\}?\s+port-forward", code)

    deletes = [line for line in code.splitlines() if re.search(r'"\$KUBECTL"\s+delete\s', line)]
    assert len(deletes) == 1
    assert 'delete job "$CERTGEN_JOB"' in deletes[0]
    for destructive in ("delete secret", "delete namespace", "delete pvc", "delete -f"):
        assert destructive not in code

    # Key material is generated once, never printed, and never rewritten.
    assert "openssl rand -base64 32" in deploy
    assert 'create -f -' in deploy
    assert "--from-literal" not in deploy
    assert "$key" in deploy
    assert "jsonpath='{.data.key-encryption-key}'" in deploy
    # "Absent" must be distinguishable from "could not read".
    assert "--ignore-not-found" in deploy
    assert "cannot read cluster state" in deploy
    assert "refusing to mint a new key" in deploy
    assert "meta\\.helm\\.sh/release-name" in deploy
    assert "HELM_NAMESPACE" in render_script
    assert '--namespace "$NAMESPACE"' in render_script
    assert "--kube-version" in render_script
    # Host gateway port is mentioned only in the closing guidance, never used.
    assert "17670" not in code.split("summary() {")[0]
    assert "17670" not in render_script


def test_openshell_docs_record_evidence_and_limits(rendered: Path) -> None:
    stage_readme = read(STAGE / "README.md")
    k8s_readme = read(K8S_README)

    assert "## OpenShell Gateway (pinned chart v0.1.8, deployed)" in k8s_readme
    assert "not yet deployed" not in k8s_readme
    assert "openshell" in k8s_readme
    assert "No live installation has been performed" not in stage_readme
    assert "no end-to-end sandbox run" in stage_readme

    assert "manually" in stage_readme
    assert "NetworkPolicy" in stage_readme
    assert "Landlock" in stage_readme
    assert "unverified" in stage_readme
    assert "17671" in stage_readme
    assert "17670" in stage_readme
    assert "mTLS" in stage_readme
    assert "positive" in stage_readme
    assert "negative" in stage_readme

    # The supervisor is its own Pod in the sandbox namespace, not a container
    # inside the workload Pod; only its CA is projected.
    assert "os-supervisor-*" in stage_readme
    assert "**not** a container inside the workload Pod" in stage_readme
    assert "supervisor runs inside each sandbox pod" not in stage_readme
    assert "only `ca.crt`" in stage_readme
    values = read(STAGE / "values.yaml")
    assert "Kubernetes user namespaces / Landlock" not in values
    assert "does not control" in values
    assert "separate from the workload Pod" in values

    # Documentation must not claim a live security property was proven.
    lowered = stage_readme.lower()
    for overclaim in (
        "landlock is verified",
        "landlock verified",
        "landlock is proven",
        "auth is verified",
        "authentication is verified",
        "api is authenticated",
    ):
        assert overclaim not in lowered, overclaim

    assert "manually tested" in k8s_readme
    assert "**unverified**" in k8s_readme


FAKE_KUBECTL = '''#!/usr/bin/env python3
"""Stateful devcluster-kubectl stand-in for deploy.sh behavioural tests.

Models exactly the calls deploy.sh makes and enforces two real-world rules:
an apply may not carry a --namespace that conflicts with an object's explicit
metadata.namespace, and objects are stored under their explicit namespace.
"""
import json
import os
import re
import sys
from pathlib import Path

state = Path(os.environ["OPENSHELL_FAKE_STATE"])
objects_file = state / "objects.json"
objects = json.loads(objects_file.read_text())
with open(state / "calls.log", "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")

argv = sys.argv[1:]
if not argv:
    sys.exit(2)

command = argv[0]
args = argv[1:]


def flag(name):
    if name in args:
        return args[args.index(name) + 1]
    return None


def has(name):
    return name in args


def out(text):
    print(text)


def notfound(target):
    sys.stderr.write('Error from server (NotFound): %s not found\\n' % target)
    sys.exit(1)


def key(kind, namespace, name):
    return "%s/%s/%s" % (kind, namespace or "-", name)


def parse_docs(text):
    docs = []
    for chunk in re.split(r"(?m)^---\\s*$", text):
        kind = re.search(r"(?m)^kind: (\\S+)$", chunk)
        if not kind:
            continue
        meta = re.search(r"(?ms)^metadata:\\n(.*?)(?=^\\S|\\Z)", chunk)
        block = meta.group(1) if meta else ""
        name = re.search(r"(?m)^  name: (\\S+)$", block)
        namespace = re.search(r"(?m)^  namespace: (\\S+)$", block)
        label = re.search(r"(?m)^\\s+app\\.kubernetes\\.io/managed-by: (\\S+)$", chunk)
        release = re.search(r"(?m)^\\s+meta\\.helm\\.sh/release-name: (\\S+)$", chunk)
        kek = re.search(r"(?m)^\\s+key-encryption-key: (\\S+)$", chunk)
        doc_type = re.search(r"(?m)^type: (\\S+)$", chunk)
        data = {}
        data_block = re.search(r"(?m)^data:\\n((?:  [^\\n]*\\n?)+)", chunk)
        if data_block:
            for line in data_block.group(1).splitlines():
                entry = re.match(r"^  ([A-Za-z0-9._-]+): (.*)$", line)
                if entry:
                    data[entry.group(1)] = entry.group(2)
        docs.append(
            {
                "kind": kind.group(1),
                "name": name.group(1) if name else "",
                "namespace": namespace.group(1) if namespace else "",
                "type": doc_type.group(1) if doc_type else "",
                "labels": {"app.kubernetes.io/managed-by": label.group(1)} if label else {},
                "annotations": {"meta.helm.sh/release-name": release.group(1)} if release else {},
                "data": data if data else ({"key-encryption-key": "present"} if kek else {}),
            }
        )
    return docs


if command == "get":
    positionals = []
    index = 0
    while index < len(args):
        item = args[index]
        if item in ("-n", "-o", "--namespace"):
            index += 2
            continue
        if item.startswith("-"):
            index += 1
            continue
        positionals.append(item)
        index += 1
    resource = positionals[0]
    name = positionals[1] if len(positionals) > 1 else ""
    if "/" in resource and not name:
        resource, name = resource.split("/", 1)
    target = resource + "/" + name
    namespace = flag("-n")
    output = flag("-o")
    if target.startswith("crd/"):
        if os.environ.get("OPENSHELL_FAKE_CRD") == "absent":
            notfound(target)
        out("v1beta1")
        sys.exit(0)
    if target.startswith("storageclass/"):
        out("storageclass.storage.k8s.io/" + target.split("/", 1)[1])
        sys.exit(0)
    kind, _, name = target.partition("/")
    store_kind = {"secret": "Secret", "statefulset": "StatefulSet", "job": "Job", "pvc": "PersistentVolumeClaim"}[kind]
    obj = objects.get(key(store_kind, namespace, name))
    fail_get = os.environ.get("OPENSHELL_FAKE_FAIL_GET", "")
    if fail_get and target.startswith(fail_get):
        sys.stderr.write("Error from server (Forbidden): request denied\\n")
        sys.exit(1)
    if obj is None:
        if has("--ignore-not-found"):
            sys.exit(0)
        notfound(target)
    if output == "name":
        out("%s/%s" % (kind, name))
        sys.exit(0)
    if output and output.startswith("go-template="):
        if "range $k,$v := .data" in output:
            out("\\n".join(sorted(obj.get("data", {}))))
        else:
            out("")
        sys.exit(0)
    if output and output.startswith("jsonpath="):
        if "items[?(@.type==" in output:
            out("True" if obj.get("complete") else "")
        elif "release-name" in output:
            out(obj.get("annotations", {}).get("meta.helm.sh/release-name", ""))
        elif "data" in output and "ca" in output and "crt" in output:
            out(obj.get("data", {}).get("ca.crt", ""))
        elif "key-encryption-key" in output:
            out(obj.get("data", {}).get("key-encryption-key", ""))
        elif ".type" in output:
            out(obj.get("type", ""))
        else:
            out("")
        sys.exit(0)
    out(json.dumps(obj))
    sys.exit(0)

if command == "apply":
    path = flag("-f")
    namespace_flag = flag("--namespace")
    text = sys.stdin.read() if path == "-" else Path(path).read_text()
    documents = parse_docs(text)
    for document in documents:
        if namespace_flag and document["namespace"] and document["namespace"] != namespace_flag:
            sys.stderr.write(
                'error: the namespace from the provided object "%s" does not match the namespace "%s".\\n'
                % (document["namespace"], namespace_flag)
            )
            sys.exit(1)
    for document in documents:
        namespace = document["namespace"] or "default"
        record = dict(document, namespace=namespace, complete=document["kind"] == "Job")
        objects[key(document["kind"], namespace, document["name"])] = record
        if document["kind"] == "Job" and document["name"] == "openshell-certgen":
            # The real Job mints these Secrets in-cluster. ca.crt is a test CA
            # supplied by the fixture; tls.crt/tls.key stand in for the user
            # client material that must never be projected.
            ca = os.environ.get("OPENSHELL_FAKE_CA", "")
            for secret in ("openshell-server-tls", "openshell-client-tls", "openshell-jwt-keys"):
                if secret == "openshell-jwt-keys":
                    data = {"signing.pem": "dGVzdA==", "public.pem": "dGVzdA==", "kid": "dGVzdA=="}
                    secret_type = "Opaque"
                else:
                    data = {"ca.crt": ca, "tls.crt": "dGVzdA==", "tls.key": "dGVzdA=="}
                    secret_type = "kubernetes.io/tls"
                objects.setdefault(
                    key("Secret", namespace, secret),
                    {
                        "kind": "Secret",
                        "name": secret,
                        "namespace": namespace,
                        "type": secret_type,
                        "labels": {},
                        "annotations": {},
                        "data": data,
                    },
                )
    objects_file.write_text(json.dumps(objects, indent=1, sort_keys=True))
    sys.exit(0)

if command == "create":
    documents = parse_docs(sys.stdin.read())
    for document in documents:
        namespace = document["namespace"] or "default"
        if key(document["kind"], namespace, document["name"]) in objects:
            sys.stderr.write('Error from server (AlreadyExists): %s "%s" already exists\\n' % (document["kind"], document["name"]))
            sys.exit(1)
    for document in documents:
        namespace = document["namespace"] or "default"
        objects[key(document["kind"], namespace, document["name"])] = dict(document, namespace=namespace)
        if document["kind"] == "Secret":
            counter = state / "kek_creates.txt"
            counter.write_text(str(int(counter.read_text()) + 1))
    objects_file.write_text(json.dumps(objects, indent=1, sort_keys=True))
    sys.exit(0)

if command == "wait":
    target = next(item for item in args if "/" in item and not item.startswith("-"))
    kind, _, name = target.partition("/")
    namespace = flag("-n")
    obj = objects.get(key("Job", namespace, name))
    if obj is None:
        notfound(target)
    sys.exit(0 if obj.get("complete") else 1)

if command == "rollout":
    target = next(item for item in args if "/" in item and not item.startswith("-"))
    kind, _, name = target.partition("/")
    namespace = flag("-n")
    if key("StatefulSet", namespace, name) not in objects:
        notfound(target)
    sys.exit(0)

if command == "delete":
    kind = args[0]
    name = args[1] if len(args) > 1 else ""
    namespace = flag("-n")
    store_kind = {"job": "Job"}[kind]
    if objects.pop(key(store_kind, namespace, name), None) is None:
        notfound(kind + "/" + name)
    objects_file.write_text(json.dumps(objects, indent=1, sort_keys=True))
    sys.exit(0)

sys.stderr.write("fake kubectl: unsupported invocation: %s\\n" % " ".join(argv))
sys.exit(2)
'''


def make_test_ca(tmp_path: Path, common_name: str = "openshell-test-ca") -> str:
    """Return base64 of a throwaway CA certificate (public fixture only)."""
    config = tmp_path / f"{common_name}.cnf"
    config.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "x509_extensions=v3\n"
        "prompt=no\n"
        "[dn]\n"
        f"CN={common_name}\n"
        "[v3]\n"
        "basicConstraints=critical,CA:TRUE\n"
        "keyUsage=critical,keyCertSign,cRLSign\n"
    )
    cert = tmp_path / f"{common_name}.crt"
    key = tmp_path / f"{common_name}.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "2",
            "-config",
            str(config),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return base64.b64encode(cert.read_bytes()).decode()


def install_fake_kubectl(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    state = tmp_path / "state"
    state.mkdir(parents=True)
    (state / "objects.json").write_text("{}")
    (state / "kek_creates.txt").write_text("0")
    (state / "calls.log").write_text("")
    binary = tmp_path / "fake-devcluster-kubectl"
    binary.write_text(FAKE_KUBECTL)
    binary.chmod(0o755)
    env = os.environ.copy()
    env.pop("HELM_NAMESPACE", None)
    env.pop("KUBECONFIG", None)
    env["OPENSHELL_KUBECTL"] = str(binary)
    env["OPENSHELL_FAKE_STATE"] = str(state)
    env["OPENSHELL_BUILD_DIR"] = str(tmp_path / "build")
    env["OPENSHELL_FAKE_CA"] = make_test_ca(tmp_path)
    return state, env


def seed_object(
    state: Path,
    *,
    kind: str,
    name: str,
    namespace: str,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    type: str | None = None,
) -> None:
    path = state / "objects.json"
    objects = json.loads(path.read_text())
    objects[f"{kind}/{namespace}/{name}"] = {
        "kind": kind,
        "name": name,
        "namespace": namespace,
        "type": type or "",
        "labels": labels or {},
        "annotations": annotations or {},
        "data": data or {},
    }
    path.write_text(json.dumps(objects, indent=1, sort_keys=True))


def run_deploy(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(STAGE / "deploy.sh")], capture_output=True, text=True, env=env, check=False
    )


def test_openshell_deploy_runs_twice_and_preserves_its_own_release(tmp_path: Path) -> None:
    state, env = install_fake_kubectl(tmp_path)

    first = run_deploy(env)
    assert first.returncode == 0, first.stderr
    objects = json.loads((state / "objects.json").read_text())

    # Rendered chart objects carry app.kubernetes.io/managed-by=Helm; that alone
    # must not be mistaken for a foreign Helm release on the second run.
    assert objects["StatefulSet/openshell/openshell"]["labels"] == {
        "app.kubernetes.io/managed-by": "Helm"
    }
    assert objects["StatefulSet/openshell/openshell"]["annotations"] == {}
    assert "ServiceAccount/openshell-sandboxes/openshell-sandbox" in objects
    assert "Role/openshell-sandboxes/openshell-sandbox" in objects
    assert "RoleBinding/openshell-sandboxes/openshell-sandbox" in objects
    assert "NetworkPolicy/openshell-sandboxes/openshell-sandbox-ssh" in objects
    assert "ServiceAccount/openshell/openshell" in objects
    assert "ConfigMap/openshell/openshell-config" in objects
    assert not [
        key
        for key in objects
        if key.split("/")[0] in NAMESPACED_KINDS and key.split("/")[1] == "default"
    ]
    assert (state / "kek_creates.txt").read_text() == "1"

    calls = (state / "calls.log").read_text()
    assert "--namespace" not in calls
    assert "apply -f" in calls

    second = run_deploy(env)
    assert second.returncode == 0, second.stderr
    assert "credential storage key already present" in second.stdout
    assert (state / "kek_creates.txt").read_text() == "1"


def test_openshell_deploy_refuses_a_genuine_helm_release(tmp_path: Path) -> None:
    state, env = install_fake_kubectl(tmp_path)
    seed_object(
        state,
        kind="StatefulSet",
        name="openshell",
        namespace="openshell",
        labels={"app.kubernetes.io/managed-by": "Helm"},
        annotations={"meta.helm.sh/release-name": "legacy-openshell"},
    )

    result = run_deploy(env)
    assert result.returncode != 0
    assert "owned by Helm release 'legacy-openshell'" in result.stderr
    assert (state / "kek_creates.txt").read_text() == "0"
    assert "Job/openshell/openshell-certgen" not in json.loads((state / "objects.json").read_text())


def test_openshell_deploy_fails_closed_when_gateway_state_lacks_its_key(
    tmp_path: Path,
) -> None:
    for seeding in ("pvc", "statefulset"):
        state, env = install_fake_kubectl(tmp_path / seeding)
        if seeding == "pvc":
            seed_object(
                state,
                kind="PersistentVolumeClaim",
                name="openshell-data-openshell-0",
                namespace="openshell",
            )
        else:
            seed_object(
                state,
                kind="StatefulSet",
                name="openshell",
                namespace="openshell",
                labels={"app.kubernetes.io/managed-by": "Helm"},
            )

        result = run_deploy(env)
        assert result.returncode != 0, seeding
        assert "refusing to mint a new key" in result.stderr
        assert (state / "kek_creates.txt").read_text() == "0"


def test_openshell_deploy_distinguishes_read_failure_from_absence(tmp_path: Path) -> None:
    state, env = install_fake_kubectl(tmp_path)
    env["OPENSHELL_FAKE_FAIL_GET"] = "secret/openshell-credential-storage-kek"

    result = run_deploy(env)
    assert result.returncode != 0
    assert "cannot read cluster state" in result.stderr
    assert (state / "kek_creates.txt").read_text() == "0"


def test_openshell_fake_kubectl_rejects_conflicting_namespace(tmp_path: Path) -> None:
    state, env = install_fake_kubectl(tmp_path)
    rendered = render(tmp_path / "render")
    result = subprocess.run(
        [
            env["OPENSHELL_KUBECTL"],
            "apply",
            "--namespace",
            "openshell",
            "-f",
            str(rendered / "20-gateway.yaml"),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode != 0
    assert "does not match the namespace" in result.stderr
    assert json.loads((state / "objects.json").read_text()) == {}


def test_openshell_deploy_projects_only_the_gateway_ca(tmp_path: Path) -> None:
    state, env = install_fake_kubectl(tmp_path)
    result = run_deploy(env)
    assert result.returncode == 0, result.stderr
    assert "unsupported invocation" not in result.stderr

    objects = json.loads((state / "objects.json").read_text())
    source = objects["Secret/openshell/openshell-client-tls"]
    dest = objects["Secret/openshell-sandboxes/openshell-client-tls"]

    assert source["type"] == "kubernetes.io/tls"
    assert set(source["data"]) == {"ca.crt", "tls.crt", "tls.key"}
    assert dest["type"] == "Opaque"
    assert set(dest["data"]) == {"ca.crt"}
    assert dest["data"]["ca.crt"] == source["data"]["ca.crt"] == env["OPENSHELL_FAKE_CA"]
    assert dest["labels"]["app.kubernetes.io/managed-by"] == "openshell-deploy"

    calls = (state / "calls.log").read_text()
    # The projection is applied through stdin, and the wrapper never reads the
    # client certificate or private key from the canonical Secret.
    assert "apply -f -" in calls
    assert "tls.crt" not in calls
    assert "tls.key" not in calls
    # The CA is public, but it must still not be dumped to the console.
    assert env["OPENSHELL_FAKE_CA"] not in result.stdout + result.stderr

    before = (state / "objects.json").read_text()
    second = run_deploy(env)
    assert second.returncode == 0, second.stderr
    assert (state / "objects.json").read_text() == before


def test_openshell_deploy_refreshes_a_rotated_ca_without_touching_pki(
    tmp_path: Path,
) -> None:
    state, env = install_fake_kubectl(tmp_path)
    canonical = env["OPENSHELL_FAKE_CA"]
    stale = make_test_ca(tmp_path, "stale-ca")
    seed_object(
        state,
        kind="Secret",
        name="openshell-client-tls",
        namespace="openshell",
        type="kubernetes.io/tls",
        data={"ca.crt": canonical, "tls.crt": "dGVzdA==", "tls.key": "dGVzdA=="},
    )
    seed_object(
        state,
        kind="Secret",
        name="openshell-client-tls",
        namespace="openshell-sandboxes",
        type="Opaque",
        data={"ca.crt": stale},
    )

    result = run_deploy(env)
    assert result.returncode == 0, result.stderr
    objects = json.loads((state / "objects.json").read_text())
    assert objects["Secret/openshell-sandboxes/openshell-client-tls"]["data"] == {
        "ca.crt": canonical
    }
    # Rerun is still idempotent after the refreshed value.
    assert run_deploy(env).returncode == 0


def test_openshell_deploy_refuses_a_sandbox_ca_secret_with_private_keys(
    tmp_path: Path,
) -> None:
    state, env = install_fake_kubectl(tmp_path)
    seed_object(
        state,
        kind="Secret",
        name="openshell-client-tls",
        namespace="openshell-sandboxes",
        type="Opaque",
        data={"ca.crt": env["OPENSHELL_FAKE_CA"], "tls.key": "dGVzdA=="},
    )

    result = run_deploy(env)
    assert result.returncode != 0
    assert "only 'ca.crt' is allowed" in result.stderr
    assert "refusing to merge or delete" in result.stderr

    objects = json.loads((state / "objects.json").read_text())
    assert "StatefulSet/openshell/openshell" not in objects
    assert objects["Secret/openshell-sandboxes/openshell-client-tls"]["data"] == {
        "ca.crt": env["OPENSHELL_FAKE_CA"],
        "tls.key": "dGVzdA==",
    }
    calls = (state / "calls.log").read_text()
    assert "delete secret" not in calls
    assert "delete namespace" not in calls


def test_openshell_deploy_refuses_a_sandbox_ca_secret_with_the_wrong_type(
    tmp_path: Path,
) -> None:
    state, env = install_fake_kubectl(tmp_path)
    seed_object(
        state,
        kind="Secret",
        name="openshell-client-tls",
        namespace="openshell-sandboxes",
        type="kubernetes.io/tls",
        data={"ca.crt": env["OPENSHELL_FAKE_CA"]},
    )

    result = run_deploy(env)
    assert result.returncode != 0
    assert "expected Opaque" in result.stderr
    objects = json.loads((state / "objects.json").read_text())
    assert "StatefulSet/openshell/openshell" not in objects


def test_openshell_deploy_aborts_before_gateway_when_the_source_ca_is_not_a_certificate(
    tmp_path: Path,
) -> None:
    state, env = install_fake_kubectl(tmp_path)
    seed_object(
        state,
        kind="Secret",
        name="openshell-client-tls",
        namespace="openshell",
        type="kubernetes.io/tls",
        data={
            "ca.crt": base64.b64encode(b"this is not a certificate").decode(),
            "tls.crt": "dGVzdA==",
            "tls.key": "dGVzdA==",
        },
    )

    result = run_deploy(env)
    assert result.returncode != 0
    assert "not a parseable X.509 certificate" in result.stderr
    objects = json.loads((state / "objects.json").read_text())
    assert "StatefulSet/openshell/openshell" not in objects
    assert "Secret/openshell-sandboxes/openshell-client-tls" not in objects


def test_openshell_deploy_projects_the_ca_after_pki_and_before_the_gateway() -> None:
    deploy = read(STAGE / "deploy.sh")
    body = deploy.split("main() {", 1)[1]
    pki = body.index("    apply_pki_hooks\n")
    projection = body.index("    project_sandbox_client_ca\n")
    gateway = body.index("    apply_gateway\n")
    assert pki < projection < gateway
    # And the function itself is defined before the gateway phase applies.
    assert deploy.index("project_sandbox_client_ca() {") < deploy.index("apply_gateway() {")


def test_pinned_supervisor_template_projects_ca_only() -> None:
    with tarfile.open(CHART) as archive:
        supervisor = archive.extractfile("helm-chart/templates/supervisor.yaml").read().decode()

    volume = re.search(
        r"(?ms)- name: gateway-ca\n"
        r"\s+secret:\n"
        r"\s+secretName: \{\{ \.Values\.server\.tls\.clientTlsSecretName \}\}\n"
        r"\s+items:\n"
        r"\s+- key: ca\.crt\n"
        r"\s+path: ca\.crt",
        supervisor,
    )
    assert volume, "pinned supervisor volume must project ca.crt only"
    assert "tls.crt" not in volume.group(0)
    assert "tls.key" not in volume.group(0)
    assert re.search(
        r"(?ms)- name: gateway-ca\n\s+mountPath: /var/run/secrets/openshell-tls",
        supervisor,
    )


def test_api_nodeport_service_exposes_only_the_gateway_api(rendered: Path) -> None:
    manifest = STAGE / "api-nodeport-service.yaml"
    records = docs(read(manifest))
    assert len(records) == 1
    service = records[0]
    assert service["kind"] == "Service"
    assert service["name"] == "openshell-api"
    assert service["namespace"] == "openshell"
    text = service["text"]

    assert "type: NodePort" in text
    assert "nodePort: 17910" in text
    assert "name: grpc" in text
    assert "port: 8080" in text
    assert "targetPort: grpc" in text
    assert "appProtocol: grpc" in text
    # Metrics stay on the chart's ClusterIP Service: this stage must not add a
    # second, unauthenticated listener path.
    assert "name: metrics" not in text
    assert "9090" not in text
    assert "app.kubernetes.io/name: openshell" in text
    assert "app.kubernetes.io/instance: openshell" in text

    # The port must stay in the range Lima forwards and k3s allows, and must not
    # collide with another bounded manifest's NodePort.
    assert 17900 <= 17910 <= 17999
    used: set[str] = set()
    for path in (ROOT / ".config" / "k8s").rglob("*.yaml"):
        if path == manifest:
            continue
        used.update(re.findall(r"^\s*nodePort:\s*(\d+)\s*$", read(path), re.MULTILINE))
    assert "17910" not in used, used


def test_render_and_deploy_lifecycle_include_the_api_nodeport(rendered: Path) -> None:
    source = read(STAGE / "api-nodeport-service.yaml")
    assert read(rendered / "30-api-nodeport.yaml") == source
    manifest = read(rendered / "rendered.txt")
    assert re.search(r"(?m)^[0-9a-f]{64}  30-api-nodeport\.yaml$", manifest)

    deploy = read(STAGE / "deploy.sh")
    assert 'local manifest="$BUILD_DIR/30-api-nodeport.yaml"' in deploy
    assert 'apply -f "$manifest"' in deploy
    assert "NODEPORT=17910" in deploy
    assert deploy.index("    apply_gateway\n") < deploy.index("    apply_api_nodeport\n")


def test_api_nodeport_selector_binds_to_the_rendered_statefulset(rendered: Path) -> None:
    gateway = read(rendered / "20-gateway.yaml")
    service_text = docs(read(rendered / "30-api-nodeport.yaml"))[0]["text"]

    pod_match = re.search(
        r"(?ms)^kind: StatefulSet$.*?^  template:$.*?^      labels:\n((?:        [^\n]+\n)+)",
        gateway,
    )
    assert pod_match, "rendered StatefulSet has no pod-template labels"
    pod_labels = dict(
        line.strip().split(": ", 1) for line in pod_match.group(1).splitlines()
    )

    selector_match = re.search(r"(?ms)^  selector:\n((?:    [^\n]+\n)+)", service_text)
    assert selector_match, "API Service has no selector"
    selector = dict(
        line.strip().split(": ", 1) for line in selector_match.group(1).splitlines()
    )
    assert selector == {
        "app.kubernetes.io/name": "openshell",
        "app.kubernetes.io/instance": "openshell",
    }
    for key, value in selector.items():
        assert pod_labels.get(key) == value

    container = re.search(
        r"(?ms)^        - name: openshell-gateway$.*?^          ports:\n"
        r"(.*?)(?=^          [a-zA-Z])",
        gateway,
    )
    assert container, "rendered StatefulSet has no openshell-gateway container ports"
    assert re.search(r"^            - name: grpc$", container.group(1), re.MULTILINE)
    assert re.search(r"^              containerPort: 8080$", container.group(1), re.MULTILINE)
    assert re.search(r"(?m)^      targetPort: grpc$", service_text)
    assert re.search(r"(?m)^      port: 8080$", service_text)


def run_binding_check(rendered: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            f'source "{STAGE / "deploy.sh"}"; '
            f'verify_api_service_binding "{rendered / "20-gateway.yaml"}" '
            f'"{rendered / "30-api-nodeport.yaml"}"',
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_api_service_binding_guard_accepts_the_render_and_rejects_drift(
    tmp_path: Path,
) -> None:
    rendered = render(tmp_path / "render")
    assert run_binding_check(rendered).returncode == 0

    service = read(rendered / "30-api-nodeport.yaml")
    broken_selector = rendered / "bad-selector" / "30-api-nodeport.yaml"
    broken_selector.parent.mkdir()
    broken_selector.write_text(
        service.replace(
            "    app.kubernetes.io/name: openshell",
            "    app.kubernetes.io/name: not-openshell",
            1,
        )
    )
    bad = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{STAGE / "deploy.sh"}"; '
            f'verify_api_service_binding "{rendered / "20-gateway.yaml"}" "{broken_selector}"',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "is not present on the gateway StatefulSet pod template" in bad.stderr

    broken_target = rendered / "bad-target" / "30-api-nodeport.yaml"
    broken_target.parent.mkdir()
    broken_target.write_text(service.replace("      targetPort: grpc", "      targetPort: metrics"))
    bad = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{STAGE / "deploy.sh"}"; '
            f'verify_api_service_binding "{rendered / "20-gateway.yaml"}" "{broken_target}"',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "must target the named grpc port" in bad.stderr


def test_chart_owned_services_stay_cluster_ip_only(rendered: Path) -> None:
    records = docs(read(rendered / "20-gateway.yaml"))
    services = [record for record in records if record["kind"] == "Service"]
    assert services
    for service in services:
        assert "type: ClusterIP" in service["text"] or "clusterIP: None" in service["text"]
        assert "nodePort" not in service["text"]
        assert "type: NodePort" not in service["text"]
        assert "type: LoadBalancer" not in service["text"]

