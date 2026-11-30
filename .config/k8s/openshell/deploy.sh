#!/usr/bin/env bash
# Deploy the pinned OpenShell gateway into the devcluster.
#
# This is a wrapper, not a Helm release: it renders offline with render.sh and
# applies the phases with devcluster-kubectl, so no cluster mutation happens
# through helm, kubectl, limactl, k3s, crictl, ctr, nerdctl, or sudo.
#
# Ordering:
#   1. live preflight (Agent Sandbox API, local-path storage, tooling)
#   2. Namespaces
#   3. credential-storage key-encryption key, generated once when absent
#   4. PKI hook objects, then wait for the certgen Job to complete
#   5. CA-only trust projection into the sandbox namespace
#   6. gateway resources, then wait for StatefulSet rollout
#
# Reruns are safe: namespaces and rendered resources are applied idempotently,
# the key-encryption key is only created when missing, the projected CA is
# refreshed from the canonical Secret on every run, and the certgen hook leaves
# existing TLS and JWT Secrets untouched. Only an incomplete certgen Job is
# recreated, mirroring the chart's before-hook-creation policy; no data resource
# is ever deleted.
#
# It deliberately does not create a port-forward, register a host gateway, or
# touch any host OpenShell configuration.
set -euo pipefail

STAGE_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
KUBECTL="${OPENSHELL_KUBECTL:-devcluster-kubectl}"
NAMESPACE="openshell"
SANDBOX_NAMESPACE="openshell-sandboxes"
KEK_SECRET="openshell-credential-storage-kek"
CERTGEN_JOB="openshell-certgen"
# The chart names this Secret in `client_tls_secret_name`. Sandbox supervisors
# project only its ca.crt, so a sandbox-namespace copy needs that key alone.
CLIENT_TLS_SECRET="openshell-client-tls"
NODEPORT=17910
NODEPORT_MIN=17900
NODEPORT_MAX=17999
BUILD_DIR="${OPENSHELL_BUILD_DIR:-$STAGE_DIR/build}"

log() {
    printf 'openshell: %s\n' "$*"
}

fail() {
    printf 'openshell: error: %s\n' "$*" >&2
    exit 1
}

# Presence probe that never confuses "absent" with "could not read".
# `--ignore-not-found` exits 0 with empty output for NotFound and nonzero for a
# real API/permission failure. Returns 0 present, 1 absent, 2 read error.
has_object() {
    local output status
    output=$("$KUBECTL" "$@" --ignore-not-found -o name 2>&1) && status=0 || status=$?
    if (( status != 0 )); then
        OBJECT_ERROR="$output"
        return 2
    fi
    [[ -n "$output" ]]
}

# Same probe, but a read error aborts the run. Safe in `if` position because the
# failure is raised in this shell, not inside a command substitution.
require_object() {
    local status
    has_object "$@" && status=0 || status=$?
    case "$status" in
        0) return 0 ;;
        1) return 1 ;;
        *) fail "cannot read cluster state ($*): $OBJECT_ERROR" ;;
    esac
}

require_tool() {
    command -v "$1" >/dev/null 2>&1 || fail "$1 not found in PATH"
}

preflight() {
    require_tool helm
    require_tool openssl
    command -v "$KUBECTL" >/dev/null 2>&1 || fail "$KUBECTL not found in PATH"

    log "checking Agent Sandbox CRD is served (v1beta1)"
    local served
    served=$("$KUBECTL" get crd sandboxes.agents.x-k8s.io \
        -o jsonpath='{range .spec.versions[?(@.served==true)]}{.name}{"\n"}{end}' 2>/dev/null) \
        || fail "Agent Sandbox CRD sandboxes.agents.x-k8s.io is not installed"
    printf '%s\n' "$served" | grep -qx 'v1beta1' \
        || fail "Agent Sandbox CRD does not serve v1beta1 (served: $(printf '%s' "$served" | tr '\n' ' '))"

    log "checking local-path StorageClass exists"
    "$KUBECTL" get storageclass local-path -o name >/dev/null 2>&1 \
        || fail "StorageClass local-path is required for the gateway and workspace PVCs"

    log "checking for an existing gateway StatefulSet owned by a Helm release"
    if require_object get statefulset "$NAMESPACE" -n "$NAMESPACE"; then
        # Rendered chart resources carry app.kubernetes.io/managed-by=Helm as a
        # generic chart label, so that label alone cannot identify a Helm-owned
        # object. Real Helm ownership is recorded in the release annotations.
        local helm_release
        helm_release=$("$KUBECTL" get statefulset "$NAMESPACE" -n "$NAMESPACE" \
            -o jsonpath='{.metadata.annotations.meta\.helm\.sh/release-name}' 2>/dev/null || true)
        if [[ -n "$helm_release" ]]; then
            fail "StatefulSet $NAMESPACE/$NAMESPACE is owned by Helm release '$helm_release' (meta.helm.sh/release-name); this wrapper will not adopt it"
        fi
    fi
}

render() {
    log "rendering pinned chart offline"
    "$STAGE_DIR/render.sh" --output-dir "$BUILD_DIR"
}

apply_namespaces() {
    log "applying namespaces $NAMESPACE and $SANDBOX_NAMESPACE"
    "$KUBECTL" apply -f "$BUILD_DIR/00-namespaces.yaml"
}

ensure_credential_storage_key() {
    # The chart can mint this key with `lookup`, which cannot run offline and
    # would otherwise rotate the key on every render. It is created here once
    # and never rendered, committed, or printed.
    if require_object get "secret/$KEK_SECRET" -n "$NAMESPACE"; then
        log "credential storage key already present; leaving it untouched"
        local key_value
        if ! key_value=$("$KUBECTL" get "secret/$KEK_SECRET" -n "$NAMESPACE" \
            -o jsonpath='{.data.key-encryption-key}' 2>&1); then
            fail "cannot read Secret $NAMESPACE/$KEK_SECRET: $key_value"
        fi
        [[ -n "$key_value" ]] \
            || fail "Secret $NAMESPACE/$KEK_SECRET is missing the key-encryption-key entry"
        return
    fi

    # Fail closed when gateway state already exists without its key. Stored
    # provider credentials are encrypted with this key; minting a replacement
    # would make them permanently unreadable while appearing to succeed.
    local gateway_state=""
    if require_object get statefulset "$NAMESPACE" -n "$NAMESPACE"; then
        gateway_state="StatefulSet $NAMESPACE/$NAMESPACE"
    elif require_object get pvc "openshell-data-openshell-0" -n "$NAMESPACE"; then
        gateway_state="PVC $NAMESPACE/openshell-data-openshell-0"
    fi
    if [[ -n "$gateway_state" ]]; then
        fail "credential storage key Secret $NAMESPACE/$KEK_SECRET is missing while $gateway_state exists; refusing to mint a new key. Restore the Secret from backup, or explicitly reset the gateway state first (not implemented by this script)."
    fi

    log "creating credential storage key (generated locally, never printed)"
    local key
    key=$(openssl rand -base64 32)
    printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  namespace: %s\ntype: Opaque\nstringData:\n  key-encryption-key: %s\n' \
        "$KEK_SECRET" "$NAMESPACE" "$key" \
        | "$KUBECTL" create -f - >/dev/null
    unset key
}

apply_pki_hooks() {
    log "applying PKI hook objects"
    if require_object get "job/$CERTGEN_JOB" -n "$NAMESPACE"; then
        local completed
        completed=$("$KUBECTL" get job "$CERTGEN_JOB" -n "$NAMESPACE" \
            -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)
        if [[ "$completed" != "True" ]]; then
            # Chart hook policy is before-hook-creation. Only the certgen Job is
            # recreated; TLS and JWT Secrets are never deleted.
            log "recreating incomplete certgen Job $CERTGEN_JOB"
            "$KUBECTL" delete job "$CERTGEN_JOB" -n "$NAMESPACE" --wait=true
        fi
    fi

    # Every object in this stream names its namespace explicitly, so no
    # --namespace flag is passed (it would conflict with none here, but the
    # gateway stream carries multiple namespaces).
    "$KUBECTL" apply -f "$BUILD_DIR/10-pki-hooks.yaml"

    log "waiting for certgen Job to complete"
    "$KUBECTL" wait --for=condition=complete "job/$CERTGEN_JOB" -n "$NAMESPACE" --timeout=240s \
        || fail "certgen Job did not complete; TLS and JWT Secrets were not created"
    for secret in openshell-server-tls "$CLIENT_TLS_SECRET" openshell-jwt-keys; do
        require_object get "secret/$secret" -n "$NAMESPACE" \
            || fail "certgen completed but Secret $NAMESPACE/$secret is missing"
    done
}

# Sandbox supervisors authenticate the gateway with the chart CA only: the
# pinned supervisor template projects `items: [{key: ca.crt}]` from
# `client_tls_secret_name`, and NVIDIA's 0.1.8 documentation states that
# supervisors receive the gateway CA, never the user client certificate or its
# private key. The Kubernetes driver creates supervisor Pods in the sandbox
# namespace, so the same Secret name must exist there. Project exactly ca.crt
# and nothing else: the canonical Secret in the release namespace stays the
# only place tls.crt/tls.key live.
project_sandbox_client_ca() {
    log "projecting gateway CA into $SANDBOX_NAMESPACE/$CLIENT_TLS_SECRET"

    local ca_data ca_pem ca_text dest_type dest_keys
    # Read only the public CA. Never fetch or print tls.crt/tls.key.
    ca_data=$("$KUBECTL" get "secret/$CLIENT_TLS_SECRET" -n "$NAMESPACE" \
        -o jsonpath='{.data.ca\.crt}' 2>&1) \
        || fail "cannot read ca.crt from Secret $NAMESPACE/$CLIENT_TLS_SECRET: $ca_data"
    [[ -n "$ca_data" ]] \
        || fail "Secret $NAMESPACE/$CLIENT_TLS_SECRET has no ca.crt entry"

    # A wrong or truncated trust anchor fails sandbox activation later with a
    # TLS error, so reject it here where the cause is unambiguous.
    ca_pem=$(printf '%s' "$ca_data" | openssl base64 -d -A 2>/dev/null) \
        || fail "Secret $NAMESPACE/$CLIENT_TLS_SECRET ca.crt is not valid base64"
    printf '%s\n' "$ca_pem" | openssl x509 -noout >/dev/null 2>&1 \
        || fail "Secret $NAMESPACE/$CLIENT_TLS_SECRET ca.crt is not a parseable X.509 certificate"
    ca_text=$(printf '%s\n' "$ca_pem" | openssl x509 -noout -text 2>/dev/null) \
        || fail "cannot inspect Secret $NAMESPACE/$CLIENT_TLS_SECRET ca.crt"
    case "$ca_text" in
        *"CA:TRUE"*) ;;
        *) fail "Secret $NAMESPACE/$CLIENT_TLS_SECRET ca.crt is not a CA certificate" ;;
    esac
    unset ca_pem ca_text

    # `apply` cannot remove an unmanaged data key, and a projected client key
    # must never survive in the sandbox namespace. Refuse any pre-existing
    # object that is not already the exact shape this script owns; deleting it
    # would be a destructive action outside this script's mandate.
    if require_object get "secret/$CLIENT_TLS_SECRET" -n "$SANDBOX_NAMESPACE"; then
        dest_type=$("$KUBECTL" get "secret/$CLIENT_TLS_SECRET" -n "$SANDBOX_NAMESPACE" \
            -o jsonpath='{.type}' 2>&1) \
            || fail "cannot read type of Secret $SANDBOX_NAMESPACE/$CLIENT_TLS_SECRET: $dest_type"
        [[ "$dest_type" == "Opaque" ]] \
            || fail "Secret $SANDBOX_NAMESPACE/$CLIENT_TLS_SECRET has type '$dest_type', expected Opaque; refusing to modify it"

        dest_keys=$("$KUBECTL" get "secret/$CLIENT_TLS_SECRET" -n "$SANDBOX_NAMESPACE" \
            -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}' 2>&1) \
            || fail "cannot list data keys of Secret $SANDBOX_NAMESPACE/$CLIENT_TLS_SECRET: $dest_keys"
        dest_keys=$(printf '%s\n' "$dest_keys" | sed '/^$/d' | sort | tr '\n' ' ')
        if [[ "$dest_keys" != "ca.crt " ]]; then
            fail "Secret $SANDBOX_NAMESPACE/$CLIENT_TLS_SECRET has data keys '${dest_keys% }' but only 'ca.crt' is allowed; refusing to merge or delete. Remove that Secret explicitly after confirming it is not the canonical $NAMESPACE/$CLIENT_TLS_SECRET, then rerun."
        fi
    fi

    # create-or-update in one call. Because the destination keyset was checked
    # above, apply cannot retain a stale or unmanaged key; a rotated source CA
    # replaces the projected value on the next deploy without touching PKI.
    printf '%s\n' \
        'apiVersion: v1' \
        'kind: Secret' \
        'metadata:' \
        "  name: $CLIENT_TLS_SECRET" \
        "  namespace: $SANDBOX_NAMESPACE" \
        '  labels:' \
        '    app.kubernetes.io/name: openshell' \
        '    app.kubernetes.io/component: sandbox-client-ca' \
        '    app.kubernetes.io/managed-by: openshell-deploy' \
        'type: Opaque' \
        'data:' \
        "  ca.crt: $ca_data" \
        | "$KUBECTL" apply -f - >/dev/null
    unset ca_data
    log "gateway CA projected with key ca.crt only"
}

apply_gateway() {
    log "applying gateway resources"
    # render.sh pins the release namespace into every namespaced object, so this
    # mixed-namespace stream (openshell + openshell-sandboxes) is applied as-is.
    # Passing --namespace would conflict with the explicit sandbox namespace.
    "$KUBECTL" apply -f "$BUILD_DIR/20-gateway.yaml"

    log "waiting for StatefulSet rollout"
    "$KUBECTL" rollout status statefulset/openshell -n "$NAMESPACE" --timeout=240s \
        || fail "gateway StatefulSet did not become ready"
}

verify_api_service_binding() {
    local gateway=$1 service=$2 tmp selector_labels pod_labels target_port
    [[ -f "$gateway" ]] || fail "missing rendered gateway manifest: $gateway"
    [[ -f "$service" ]] || fail "missing API Service manifest: $service"
    tmp=$(mktemp -d)
    # Service selector labels.
    awk '
        /^  selector:$/ { inside = 1; next }
        inside && /^    [A-Za-z0-9.\/_-]+: / { sub(/^    /, ""); print; next }
        inside { exit }
    ' "$service" | sort > "$tmp/selector"
    # Pod-template labels of the gateway StatefulSet.
    awk '
        /^kind: StatefulSet$/ { sts = 1 }
        sts && /^  template:$/ { template = 1; next }
        template && /^      labels:$/ { labels = 1; next }
        labels && /^        [A-Za-z0-9.\/_-]+: / { sub(/^        /, ""); print; next }
        labels { exit }
    ' "$gateway" | sort > "$tmp/pods"

    if [[ ! -s "$tmp/selector" || ! -s "$tmp/pods" ]]; then
        rm -rf "$tmp"
        fail "could not extract the API Service selector or the StatefulSet pod labels"
    fi
    while IFS= read -r label; do
        if ! grep -qxF "$label" "$tmp/pods"; then
            rm -rf "$tmp"
            fail "API Service selector label '$label' is not present on the gateway StatefulSet pod template"
        fi
    done < "$tmp/selector"

    grep -qx '      targetPort: grpc' "$service" \
        || { rm -rf "$tmp"; fail "API Service must target the named grpc port"; }
    target_port=$(awk '
        /^            - name: grpc$/ { port = 1; next }
        port && /^              containerPort: / { print $2; exit }
    ' "$gateway")
    if [[ "$target_port" != "8080" ]]; then
        rm -rf "$tmp"
        fail "gateway container does not expose the grpc port as 8080 (found: ${target_port:-none})"
    fi
    grep -qx '      port: 8080' "$service" \
        || { rm -rf "$tmp"; fail "API Service port must be 8080"; }
    grep -qx '        - name: openshell-gateway' "$gateway" \
        || { rm -rf "$tmp"; fail "rendered StatefulSet has no openshell-gateway container"; }
    rm -rf "$tmp"
}

apply_api_nodeport() {
    local manifest="$BUILD_DIR/30-api-nodeport.yaml"
    [[ -f "$manifest" ]] || fail "rendered API NodePort manifest is missing: $manifest"
    # Offline guard: the pinned port must stay in Lima's forwarded range and must
    # match what Caddy's activated site targets. A cluster-side conflict (another
    # Service holding the port) is still rejected by the API server on apply.
    grep -qx "      nodePort: $NODEPORT" "$manifest" \
        || fail "API NodePort manifest does not pin nodePort $NODEPORT"
    (( NODEPORT >= NODEPORT_MIN && NODEPORT <= NODEPORT_MAX )) \
        || fail "API NodePort $NODEPORT is outside the forwarded range $NODEPORT_MIN-$NODEPORT_MAX"
    if grep -q "name: metrics" "$manifest"; then
        fail "API NodePort manifest must not expose the metrics port"
    fi
    verify_api_service_binding "$BUILD_DIR/20-gateway.yaml" "$manifest"

    log "applying API-only NodePort Service on $NODEPORT"
    "$KUBECTL" apply -f "$manifest"
}

summary() {
    cat <<'EOF'

OpenShell gateway is deployed and ready for access verification.

The gateway API is exposed only through the stage-owned Service
openshell/openshell-api (NodePort 17910). The chart's own Service stays
ClusterIP and its metrics port is not exposed. Lima forwards host
127.0.0.1:17910 to the guest NodePort range, so no background port-forward is
needed, but NodePort reachability is guest-network exposure, not loopback
isolation: the gateway's TLS/mTLS remains the security boundary.

Next steps, in order:
  1. Caddy base install (ordinary sites only; this stage does not touch it).
  2. Deploy this gateway stage (done above).
  3. Explicit opt-in integration on the Mac:
       dotfiles-caddy-install --enable-openshell --hostname <name>
     which reads the PKI Secrets, validates the bundle, stages restricted
     credentials, and only then activates the site.
  4. Prove the API is protected before trusting it:
       - a request WITH a client certificate succeeding, and
       - a request WITHOUT one failing authentication.
     Chart defaults (server.tls.enableMtls=true,
     server.auth.allowUnauthenticatedUsers=false) are the intended posture;
     do not disable authentication to make a check pass.
  5. Confirm sandbox start proves Landlock ABI support. Networking is
     user-tested; Landlock is unverified until a real sandbox runs.
EOF
}

main() {
    preflight
    render
    apply_namespaces
    ensure_credential_storage_key
    apply_pki_hooks
    project_sandbox_client_ca
    apply_gateway
    apply_api_nodeport
    summary
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
