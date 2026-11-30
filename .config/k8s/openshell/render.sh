#!/usr/bin/env bash
# Deterministic, offline render of the pinned OpenShell gateway stage.
#
# Inputs are exactly two files: values.yaml and the vendored chart tarball in
# chart/. No cluster access, no Helm repository, and no `--set` overrides are
# used, so the output bytes depend only on this repository.
#
# Phase layout (deploy.sh applies them in this order):
#   00-namespaces.yaml  preprovisioned Namespaces, applied first
#   10-pki-hooks.yaml   Helm pre-install/pre-upgrade PKI hook objects
#   20-gateway.yaml     chart resources with hooks removed
#   30-api-nodeport.yaml API-only NodePort Service (static, not chart-rendered)
#
# Usage: render.sh [--output-dir DIR]
set -euo pipefail

STAGE_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
CHART="$STAGE_DIR/chart/helm-chart-0.1.8.tgz"
CHART_SHA256="271368019433b7e5c0668757cdd880302a044924eb37077aef82a95d814efd84"
RELEASE="openshell"
NAMESPACE="openshell"
KUBE_VERSION="1.36.4"

OUT_DIR="$STAGE_DIR/build"

usage() {
    echo "usage: render.sh [--output-dir DIR]" >&2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --output-dir)
            [[ $# -ge 2 ]] || { usage; exit 2; }
            OUT_DIR="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage
            exit 2
            ;;
    esac
done

if ! command -v helm >/dev/null 2>&1; then
    echo "render: error: helm not found in PATH" >&2
    exit 1
fi

if [[ ! -f "$CHART" ]]; then
    echo "render: error: vendored chart not found at $CHART" >&2
    exit 1
fi

digest_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        echo "render: error: neither sha256sum nor shasum found" >&2
        return 1
    fi
}

actual_sha256=$(digest_of "$CHART")
if [[ "$actual_sha256" != "$CHART_SHA256" ]]; then
    echo "render: error: vendored chart digest mismatch" >&2
    echo "  expected: $CHART_SHA256" >&2
    echo "  actual:   $actual_sha256" >&2
    exit 1
fi

mkdir -p "$OUT_DIR"

# The chart relies on Helm's release context for objects whose templates omit
# metadata.namespace. A rendered stream has no release context, so pin the
# release namespace here instead of relying on `kubectl apply --namespace` (which
# conflicts with the sandbox namespace already present on other objects in the
# same stream). Cluster-scoped kinds and Namespace objects are not touched, and
# objects that already declare a namespace (the sandbox prerequisites) keep it.
pin_release_namespace() {
    awk -v ns="$NAMESPACE" '
        BEGIN {
            split("ConfigMap Deployment Job NetworkPolicy PodDisruptionBudget Role RoleBinding Secret Service ServiceAccount StatefulSet", kinds, " ")
            for (i in kinds) namespaced[kinds[i]] = 1
            n = 0
        }
        function emit(   i, inserted) {
            if (n == 0) return
            inserted = 0
            if ((kind in namespaced) && !has_namespace) {
                for (i = 1; i <= n; i++) {
                    print lines[i]
                    if (!inserted && lines[i] == "metadata:") {
                        print "  namespace: " ns
                        inserted = 1
                    }
                }
                if (!inserted) {
                    print "render: error: no metadata block for kind " kind > "/dev/stderr"
                    exit 3
                }
            } else {
                for (i = 1; i <= n; i++) print lines[i]
            }
            n = 0; kind = ""; has_namespace = 0
        }
        /^---[[:space:]]*$/ { emit(); print; next }
        {
            lines[++n] = $0
            if ($0 ~ /^kind: /) kind = substr($0, 7)
            if ($0 ~ /^  namespace: /) has_namespace = 1
        }
        END { emit() }
    '
}

# Helm reads HELM_NAMESPACE as its default namespace. Always pass --namespace
# explicitly so an unrelated global environment value cannot move the release.
helm template "$RELEASE" "$CHART" \
    --namespace "$NAMESPACE" \
    --kube-version "$KUBE_VERSION" \
    --values "$STAGE_DIR/values.yaml" \
    --no-hooks \
    | pin_release_namespace \
    > "$OUT_DIR/20-gateway.yaml"

# Helm hooks are ordinary annotated manifests here: deploy.sh applies this phase
# and waits for the certgen Job before applying 20-gateway.yaml.
helm template "$RELEASE" "$CHART" \
    --namespace "$NAMESPACE" \
    --kube-version "$KUBE_VERSION" \
    --values "$STAGE_DIR/values.yaml" \
    --show-only templates/certgen.yaml \
    | pin_release_namespace \
    > "$OUT_DIR/10-pki-hooks.yaml"

cp "$STAGE_DIR/namespaces.yaml" "$OUT_DIR/00-namespaces.yaml"
# The API NodePort is a deliberate stage-owned object, not a chart value: the
# chart's own Service must stay ClusterIP and must not expose metrics.
cp "$STAGE_DIR/api-nodeport-service.yaml" "$OUT_DIR/30-api-nodeport.yaml"

# Record an immutable identity for the rendered artifact set. Deployments and
# reviews can compare this instead of re-deriving it from Helm.
{
    echo "chart: ghcr.io/nvidia/openshell/helm-chart:0.1.8"
    echo "chart-oci-digest: sha256:39a56c77b78edd2a5c4ac7e17720b5720e1649e5e9f63743342a53940c01be81"
    echo "chart-tarball-sha256: $CHART_SHA256"
    echo "release: $RELEASE"
    echo "namespace: $NAMESPACE"
    echo "kube-version: $KUBE_VERSION"
    for file in 00-namespaces.yaml 10-pki-hooks.yaml 20-gateway.yaml 30-api-nodeport.yaml; do
        printf '%s  %s\n' "$(digest_of "$OUT_DIR/$file")" "$file"
    done
} > "$OUT_DIR/rendered.txt"

echo "Rendered OpenShell gateway stage into $OUT_DIR"
