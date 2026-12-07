from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

from conftest import ROOT


def _load_yaml():
    return yaml.safe_load((ROOT / ".config/lima/devcluster.yaml").read_text())


def _all_scripts(data):
    return [p.get("script", "") for p in data.get("provision", [])]


def test_lima_config_preserves_vm_and_disables_lima_containerd():
    data = _load_yaml()
    assert data["minimumLimaVersion"] == "2.0.0"
    assert data["vmType"] == "vz"
    assert data["arch"] == "aarch64"
    assert data["containerd"] == {"system": False, "user": False}
    assert data["mountTypesUnsupported"] == ["9p"]
    assert data["firmware"] == {"legacyBIOS": True}


def test_lima_config_mounts_only_devel_writable():
    data = _load_yaml()
    assert data["mounts"] == [{"location": "~/devel", "writable": True}]
    for m in data["mounts"]:
        loc = m["location"]
        assert loc != "~"
        assert loc != "/"
        assert not loc.startswith("/Users/")


def test_lima_config_port_forwards_socket_and_preserves_k3s_isolation():
    data = _load_yaml()
    pfs = data["portForwards"]
    assert {"guestSocket": "/run/user/{{.UID}}/podman/podman.sock", "hostSocket": "{{.Dir}}/sock/podman.sock"} in pfs
    assert {"guestPort": 6443, "hostIP": "127.0.0.1", "hostPort": 17964, "proto": "tcp"} in pfs
    assert {"guestPortRange": [17900, 17999], "hostIP": "127.0.0.1", "hostPortRange": [17900, 17999], "proto": "tcp"} in pfs
    assert {"guestIP": "0.0.0.0", "proto": "any", "ignore": True} in pfs
    # wildcard after TCP rules
    idx_ignore = pfs.index({"guestIP": "0.0.0.0", "proto": "any", "ignore": True})
    idx_tcp = max(
        pfs.index({"guestPort": 6443, "hostIP": "127.0.0.1", "hostPort": 17964, "proto": "tcp"}),
        pfs.index({"guestPortRange": [17900, 17999], "hostIP": "127.0.0.1", "hostPortRange": [17900, 17999], "proto": "tcp"}),
    )
    assert idx_ignore > idx_tcp
    # no TCP podman port forwarding
    for pf in pfs:
        for k in ("guestPort", "hostPort"):
            assert pf.get(k) not in (2375, 2376, 8080)


def test_lima_system_provision_is_idempotent_dynamic_and_template_free():
    data = _load_yaml()
    raw = (ROOT / ".config/lima/devcluster.yaml").read_text()
    system_scripts = [p["script"] for p in data["provision"] if p.get("mode") == "system"]
    assert system_scripts
    s = system_scripts[0]
    assert "rpm -q" in s
    for pkg in ["podman", "passt", "shadow-utils", "firewalld", "container-selinux", "iptables-nft", "k3s-selinux"]:
        assert pkg in s
    assert 'pasta_options = ["-4"]' in s
    assert "[network]" in s
    assert "label = false" not in s
    assert "default_host_ips" not in s
    assert "setenforce 0" not in s
    for script in _all_scripts(data):
        assert "LIMA_CIDATA" not in script
        assert "{{" not in script
    assert "kpiwko" not in raw
    assert "/Users/" not in raw
    assert "firewall-cmd --permanent --query-port" in s
    assert "--query-source" in s
    assert "firewall-cmd --reload" in s
    assert "systemctl is-enabled --quiet k3s" in s
    assert "systemctl is-active --quiet k3s" in s


def test_lima_user_provision_and_dual_readiness_probes():
    data = _load_yaml()
    user_scripts = [p["script"] for p in data["provision"] if p.get("mode") == "user"]
    assert user_scripts
    us = user_scripts[0]
    assert "XDG_RUNTIME_DIR" in us
    assert "DBUS_SESSION_BUS_ADDRESS" in us
    assert "LIMA_CIDATA" not in us
    assert "{{" not in us
    assert "id -un" in us
    assert "id -u" in us
    assert "/etc/subuid" in us
    assert "/etc/subgid" in us
    assert "100000" in us
    assert "65536" in us
    assert "loginctl enable-linger" in us
    assert "podman system migrate" in us
    assert "systemctl --user enable --now podman.socket" in us
    probes = [p for p in data.get("probes", []) if p.get("mode") == "readiness"]
    descs = [p["description"] for p in probes]
    assert "k3s API service is active" in descs
    assert "rootless podman API socket is active" in descs
    assert len([d for d in descs if d in ("k3s API service is active", "rootless podman API socket is active")]) == 2
    podman_probe = next(p for p in probes if p["description"] == "rootless podman API socket is active")
    ps = podman_probe["script"]
    assert "command -v podman" in ps
    assert "systemctl --user is-active --quiet podman.socket" in ps
    assert 'test -S "${XDG_RUNTIME_DIR}/podman/podman.sock"' in ps
    assert "podman info" not in ps
    k3s_probe = next(p for p in probes if p["description"] == "k3s API service is active")
    assert "sudo systemctl is-active --quiet k3s" in k3s_probe["script"]


def test_lima_config_passes_limactl_validate(clean_env, tmp_path):
    if shutil.which("limactl") is None:
        pytest.skip("limactl not installed")
    short_home = Path(tempfile.mkdtemp(prefix="lima-v-", dir="/tmp"))
    try:
        result = subprocess.run(
            ["limactl", "validate", str(ROOT / ".config/lima/devcluster.yaml")],
            capture_output=True, text=True,
            env={**clean_env, "LIMA_HOME": str(short_home)},
        )
        assert result.returncode == 0, result.stderr
        assert "WARN" not in result.stdout + result.stderr
    finally:
        shutil.rmtree(str(short_home), ignore_errors=True)


def test_zsh_envconfig_does_not_export_container_or_docker_host():
    text = (ROOT / ".config/zsh/05-envconfig.zsh").read_text()
    assert "CONTAINER_HOST" not in text
    assert "DOCKER_HOST" not in text
    assert "PODMAN_COMPOSE_WARNING_LOGS=false" in text


def test_operator_docs_cover_rootless_podman_in_devcluster():
    k8s_readme = (ROOT / ".config/k8s/README.md").read_text()
    assert "## Rootless Podman in devcluster" in k8s_readme
    assert "lima-devcluster" in k8s_readme
    assert "127.0.0.1:" in k8s_readme
    assert "~/devel" in k8s_readme
    assert ":Z" in k8s_readme
    assert "--userns=keep-id" in k8s_readme
    assert "auth.json" in k8s_readme
    assert "override.yaml" in k8s_readme
    assert "Podman Desktop" in k8s_readme
    assert "devcluster sync-config" in k8s_readme
    assert "devcluster import-image" in k8s_readme
    assert "imagePullPolicy: Never" in k8s_readme
    assert "podman machine stop" in k8s_readme
    assert "podman-machine-default-root" in k8s_readme
    assert "OTEL_SPAN_TYPE_SCRATCH" in k8s_readme
    dot_readme = (ROOT / ".config/dotfiles/README.md").read_text()
    assert "rootless Podman" in dot_readme
    assert "devcluster sync-config" in dot_readme
    assert "podman" in dot_readme.lower()
    assert "pinned `v1.0.10`" in dot_readme
    assert "Agent Sandbox" in dot_readme
