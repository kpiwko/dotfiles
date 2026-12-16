from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from conftest import BIN, ROOT, run_script

pytestmark = pytest.mark.binary("devcluster")
SCRIPT = BIN / "devcluster"


def build_no_podman_path(tmp_path: Path, stubs: Path, name: str = "no_podman_bin") -> str:
    isolated = tmp_path / name
    isolated.mkdir(exist_ok=True)
    for entry in stubs.iterdir():
        if entry.name == "podman":
            continue
        dest = isolated / entry.name
        if not dest.exists():
            dest.symlink_to(entry)
    for tool in ("sh", "awk", "cat", "chmod", "cmp", "cp", "cut", "dirname", "env", "grep", "mkdir", "mktemp", "mv", "printf", "rm", "sed", "tr", "python3"):
        if (isolated / tool).exists():
            continue
        target = shutil.which(tool)
        if target:
            (isolated / tool).symlink_to(target)
    return str(isolated)


def make_executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


@pytest.fixture
def devcluster_env(tmp_path: Path, clean_env: dict[str, str]) -> tuple[dict[str, str], Path]:
    k8s = tmp_path / "k8s"
    k8s.mkdir()
    (k8s / "agent-sandbox").mkdir()
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    roles = tmp_path / "roles"
    kubeconfig = tmp_path / "kubeconfig"
    home = tmp_path / "home"
    credentials = home / ".config/opencode/vertex-credentials.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text('{"type":"service_account"}\n')
    kubectl_log = tmp_path / "kubectl.log"
    podman_log = tmp_path / "podman.log"
    limactl_shell_args = tmp_path / "limactl_shell_args.log"
    instance_dir = tmp_path / "lima" / "devcluster"
    instance_dir.mkdir(parents=True)

    # helper script used by limactl start to create real AF_UNIX socket without quoting issues
    helper = stubs / "_make_unix_socket.py"
    helper.write_text(
        "import contextlib, pathlib, socket, sys\n"
        "p = pathlib.Path(sys.argv[1])\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        "p.unlink(missing_ok=True)\n"
        "with contextlib.chdir(p.parent):\n"
        "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "    try:\n"
        "        s.bind(p.name)\n"
        "    finally:\n"
        "        s.close()\n"
    )

    make_executable(
        stubs / "dotfiles-role",
        f'[ "$1" = has ] && [ "$2" = cluster ] && grep -qx cluster "{roles}" 2>/dev/null\n',
    )
    make_executable(
        stubs / "limactl",
        r"""if [ -n "${KUBECTL_LOG:-}" ]; then printf "limactl %s\n" "$*" >> "$KUBECTL_LOG"; fi
if [ "$1" = validate ]; then
  if [ "${LIMACTL_FAIL_VALIDATE:-}" = "1" ]; then echo "limactl: invalid config" >&2; exit 1; fi
  exit 0
fi
if [ "$1" = list ]; then
  if [ "${LIMACTL_VM_STATUS:-}" = "missing" ]; then exit 1; fi
  case "$*" in
    *"--format {{.Dir}}"*) printf "%s\n" "$LIMA_INSTANCE_DIR"; exit 0;;
    *"--format {{.Status}}"*) printf "%s\n" "${LIMACTL_VM_STATUS:-Running}"; exit 0;;
    *) printf "NAME    STATUS    ARCH    CPUS    MEMORY    DISK    DIR\n"; printf "devcluster    %s    aarch64    4    8GiB    100GiB    %s\n" "${LIMACTL_VM_STATUS:-Running}" "$LIMA_INSTANCE_DIR"; exit 0;;
  esac
fi
if [ "$1" = start ]; then
  if [ -n "${LIMACTL_FAIL_START:-}" ]; then echo "limactl: start failed" >&2; exit 1; fi
  if [ "${LIMACTL_CREATE_SOCKET:-}" = "1" ] && [ -n "${LIMA_INSTANCE_DIR:-}" ]; then
    python3 "_STUBS_/_make_unix_socket.py" "$LIMA_INSTANCE_DIR/sock/podman.sock"
  fi
  echo "limactl $*"
  exit 0
fi
if [ "$1" = stop ] || [ "$1" = delete ]; then echo "limactl $*"; exit 0; fi
if [ "$1" = shell ]; then
  if [ -n "${LIMACTL_SHELL_ARGS:-}" ]; then for arg in "$@"; do printf "%s\n" "$arg" >> "$LIMACTL_SHELL_ARGS"; done; fi
  if [ "${LIMACTL_SHELL_FAIL_IMAGE_EXISTS:-}" = "1" ]; then case "$*" in *"podman image exists"*) echo "devcluster: error: image not found in rootless Podman: $3" >&2; exit 1;; esac; fi
  if [ "${K3S_YAML_SERVER:-}" = "0.0.0.0" ]; then
    printf "apiVersion: v1\nclusters:\n- cluster:\n    server: https://0.0.0.0:6443\n  name: default\ncurrent-context: default\ncontexts:\n- name: default\n"
  else
    printf "apiVersion: v1\ncurrent-context: default\ncontexts:\n- name: default\n"
  fi
  exit 0
fi
echo "limactl $*"
""".replace("_STUBS_", str(stubs)),
    )
    make_executable(
        stubs / "podman",
        r"""if [ -n "${PODMAN_LOG:-}" ]; then printf "podman %s\n" "$*" >> "$PODMAN_LOG"; fi
if [ -n "${KUBECTL_LOG:-}" ]; then printf "podman %s\n" "$*" >> "$KUBECTL_LOG"; fi
case "$*" in
  *"system connection list"*) printf "%s" "${PODMAN_CONNECTIONS:-}"; exit 0;;
  *"--connection "*version*) if [ "${PODMAN_FAIL_VERSION:-}" = "1" ]; then exit 125; fi; printf "%s\n" "${PODMAN_SERVER_VERSION:-5.4.0}"; exit 0;;
  *) exit 0;;
esac
""",
    )
    make_executable(
        stubs / "devcluster-kubectl",
        'printf "%s\\n" "$*" >> "$KUBECTL_LOG"\n'
        'if [ -n "${KUBECTL_FAIL_WAIT_JOB:-}" ]; then case " $* " in *" $KUBECTL_FAIL_WAIT_JOB "*) exit 1;; esac; fi\n'
        'if [ "$1" = get ] && [ "$2" = job ]; then\n'
        '  [ "${KUBECTL_EXISTING_JOB:-}" = "$3" ] || exit 1\n'
        '  case "$*" in *.status.active*) [ "${KUBECTL_JOB_STATUS:-}" = active ] && printf 1;; *.status.succeeded*) [ "${KUBECTL_JOB_STATUS:-}" = succeeded ] && printf 1;; *.status.failed*) [ "${KUBECTL_JOB_STATUS:-}" = failed ] && printf 1;; esac\n'
        '  exit 0\n'
        'fi\n'
        'if [ "$1" = get ] && [ "$2" = pods ]; then case " $* " in *" -l "*) :;; *) printf "%s-pod 1/1 Running\\n" "$4";; esac; fi\n'
        'if [ "$1" = logs ]; then printf "%s\\n" "${KUBECTL_JOB_LOG:-}"; fi\n'
        'if [ "$1" = create ]; then echo "kind: Secret"; fi\n'
        'if [ "$1" = apply ] && [ "$2" = -f ]; then cat; fi\n',
    )
    env = clean_env.copy()
    for k in ("CONTAINER_HOST", "DOCKER_HOST", "PODMAN_CONNECTIONS_CONF"):
        env.pop(k, None)
    env.update(
        {
            "HOME": str(home),
            "K8S_DIR": str(k8s),
            "DOTFILES_ROLES_FILE": str(roles),
            "DEVCLUSTER_KUBECONFIG": str(kubeconfig),
            "LIMA_CONFIG": str(tmp_path / "devcluster.yaml"),
            "GOOGLE_APPLICATION_CREDENTIALS": str(credentials),
            "KUBECTL_LOG": str(kubectl_log),
            "PODMAN_LOG": str(podman_log),
            "LIMACTL_SHELL_ARGS": str(limactl_shell_args),
            "LIMA_INSTANCE_DIR": str(instance_dir),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "PATH": f"{stubs}:{clean_env['PATH']}",
        }
    )
    env["LIMA_INSTANCE_DIR"] = str(instance_dir)
    kubeconfig.write_text("apiVersion: v1\n")
    return env, tmp_path


def ai_factory_inputs() -> dict[str, str]:
    return {
        "ENMAAS_KEY": "enmaas-secret",
        "ENMAAS_URL": "https://enmaas.example/v1",
        "OPENAI_API_KEY": "openai-secret",
        "VERTEX_PROJECT": "project",
        "VERTEX_LOCATION": "global",
        "AGENTGATEWAY_API_KEY": "agentgateway-secret",
        "MLFLOW_EXPERIMENT_ID": "42",
    }


def kubectl_commands(env: dict[str, str]) -> list[str]:
    return Path(env["KUBECTL_LOG"]).read_text().splitlines()


def command_index(commands: list[str], needle: str) -> int:
    return next(index for index, command in enumerate(commands) if needle in command)


def exact_command_index(commands: list[str], command: str) -> int:
    return commands.index(command)


def test_usage_without_command(devcluster_env: tuple[dict[str, str], Path]) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "Commands:" in result.stderr


def test_create_requires_cluster_role(devcluster_env: tuple[dict[str, str], Path]) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "create", env=env)
    assert result.returncode == 1
    assert "cluster role not enabled" in result.stderr


def test_create_uses_lima_config(devcluster_env: tuple[dict[str, str], Path]) -> None:
    env, _ = devcluster_env
    Path(env["DOTFILES_ROLES_FILE"]).write_text("cluster\n")
    config = Path(env["LIMA_CONFIG"])
    config.write_text("vmType: vz\n")
    result = run_script(SCRIPT, "create", env=env)
    assert result.returncode == 0, result.stderr
    assert f"start --name devcluster {config}" in result.stdout


def test_up_starts_stopped_vm_before_dependent_operations(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"LIMACTL_VM_STATUS": "Stopped"})
    assert result.returncode == 0, result.stderr
    assert "Starting stopped Lima instance: devcluster" in result.stdout
    commands = kubectl_commands(env)
    vm_start = command_index(commands, "limactl start devcluster")
    namespace = command_index(commands, "create namespace ai-dev")
    assert vm_start < namespace


def test_up_with_running_vm_does_not_restart_it(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    assert "Starting stopped Lima instance" not in result.stdout
    commands = kubectl_commands(env)
    assert not any(command.startswith("limactl start") for command in commands)


def test_up_without_instance_directs_to_create(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"LIMACTL_VM_STATUS": "missing"})
    assert result.returncode != 0
    assert "Lima instance devcluster not found" in result.stderr
    assert "Run: devcluster create" in result.stderr
    commands = kubectl_commands(env)
    assert all(command.startswith("limactl ") for command in commands)


def test_up_start_failure_blocks_dependent_operations(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(
        SCRIPT,
        "up",
        env=env | ai_factory_inputs() | {"LIMACTL_VM_STATUS": "Stopped", "LIMACTL_FAIL_START": "1"},
    )
    assert result.returncode != 0
    assert "failed to start Lima instance devcluster" in result.stderr
    commands = kubectl_commands(env)
    assert all(command.startswith("limactl ") for command in commands)


def test_up_sequences_safe_lifecycle_and_secrets_after_runtime(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    commands = kubectl_commands(env)
    namespace = command_index(commands, "create namespace ai-dev")
    workspace_secret = command_index(commands, "create secret generic workspace-mcp-secrets")
    safe_base = exact_command_index(commands, f"apply -k {env['K8S_DIR']}")
    writer_check = command_index(commands, "wait --for=delete pod -n ai-dev -l app=mlflow")
    migration_apply = command_index(commands, f"apply -k {env['K8S_DIR']}/migration")
    migration_complete = command_index(commands, "wait --for=condition=complete job/mlflow-db-migrate")
    migration_delete = command_index(commands, "wait --for=delete job/mlflow-db-migrate")
    runtime_apply = command_index(commands, f"apply -k {env['K8S_DIR']}/runtime")
    mlflow_ready = command_index(commands, "rollout status deployment/mlflow")
    otel_ready = command_index(commands, "rollout status deployment/otel-collector")
    agentgateway_secret = command_index(commands, "create secret generic agentgateway-secrets")
    agentgateway_ready = command_index(commands, "rollout status deployment/agentgateway")
    assert namespace < workspace_secret < safe_base < writer_check < migration_apply
    assert migration_apply < migration_complete < migration_delete < runtime_apply
    assert migration_apply < migration_complete < migration_delete < agentgateway_secret < runtime_apply
    assert runtime_apply < mlflow_ready < otel_ready < agentgateway_ready
    assert "--from-file=vertex-credentials.json=" in commands[agentgateway_secret]
    assert "AGENTGATEWAY_API_KEY=agentgateway-secret" in commands[agentgateway_secret]
    assert "MLFLOW_EXPERIMENT_ID=42" in commands[agentgateway_secret]
    assert "enmaas-secret" not in result.stdout + result.stderr
    assert str(Path(env["GOOGLE_APPLICATION_CREDENTIALS"])) not in result.stdout + result.stderr


def test_up_applies_pinned_agent_sandbox_before_the_application_stages(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    commands = kubectl_commands(env)
    add_on_apply = exact_command_index(commands, f"apply -k {env['K8S_DIR']}/agent-sandbox")
    crd_established = command_index(commands, "crd/sandboxes.agents.x-k8s.io")
    controller_ready = exact_command_index(
        commands,
        "rollout status deployment/agent-sandbox-controller -n agent-sandbox-system --timeout=180s",
    )
    safe_base = exact_command_index(commands, f"apply -k {env['K8S_DIR']}")
    migration_apply = command_index(commands, f"apply -k {env['K8S_DIR']}/migration")
    assert add_on_apply < crd_established < controller_ready
    assert controller_ready < safe_base < migration_apply
    assert not any("delete -k" in command for command in commands)


def test_agent_sandbox_readiness_failure_blocks_the_application_stages(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(
        SCRIPT,
        "up",
        env=env | ai_factory_inputs() | {"KUBECTL_FAIL_WAIT_JOB": "crd/sandboxes.agents.x-k8s.io"},
    )
    assert result.returncode != 0
    assert "Sandbox CRD did not become Established" in result.stderr
    commands = kubectl_commands(env)
    assert not any(command == f"apply -k {env['K8S_DIR']}" for command in commands)
    assert not any(f"apply -k {env['K8S_DIR']}/migration" in command for command in commands)
    assert not any(f"apply -k {env['K8S_DIR']}/runtime" in command for command in commands)


def test_migration_failure_stops_runtime_and_gateway(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    env = env | ai_factory_inputs() | {"KUBECTL_FAIL_WAIT_JOB": "job/mlflow-db-migrate"}
    result = run_script(SCRIPT, "up", env=env)
    assert result.returncode != 0
    commands = kubectl_commands(env)
    assert any("describe job mlflow-db-migrate" in command for command in commands)
    assert not any(f"apply -k {env['K8S_DIR']}/runtime" in command for command in commands)
    assert not any("agentgateway-secrets" in command for command in commands)


def test_terminal_migration_job_is_removed_before_a_fresh_retry(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(
        SCRIPT,
        "up",
        env=env | ai_factory_inputs() | {"KUBECTL_EXISTING_JOB": "mlflow-db-migrate", "KUBECTL_JOB_STATUS": "succeeded"},
    )
    assert result.returncode == 0, result.stderr
    commands = kubectl_commands(env)
    delete = command_index(commands, "delete job mlflow-db-migrate")
    fresh_apply = command_index(commands, f"apply -k {env['K8S_DIR']}/migration")
    assert delete < fresh_apply


def test_active_job_is_not_replaced(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(
        SCRIPT,
        "up",
        env=env | ai_factory_inputs() | {"KUBECTL_EXISTING_JOB": "mlflow-db-migrate", "KUBECTL_JOB_STATUS": "active"},
    )
    assert result.returncode != 0
    assert "is active; refusing to replace it" in result.stderr
    commands = kubectl_commands(env)
    assert not any("delete job mlflow-db-migrate" in command for command in commands)
    assert not any(f"apply -k {env['K8S_DIR']}/migration" in command for command in commands)


def test_failed_job_diagnostics_redact_shell_yaml_and_vertex_json(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    sensitive_log = "\n".join(
        [
            "export ENMAAS_KEY=enmaas-secret",
            '"api_key": "openai-secret"',
            "AGENTGATEWAY_API_KEY: 'gateway-token'",
            '{"type":"service_account","private_key":"vertex-private","private_key_id":"vertex-id","client_email":"svc@example.test"}',
        ]
    )
    result = run_script(
        SCRIPT,
        "up",
        env=env | ai_factory_inputs() | {"KUBECTL_EXISTING_JOB": "mlflow-db-migrate", "KUBECTL_JOB_STATUS": "failed", "KUBECTL_JOB_LOG": sensitive_log},
    )
    assert result.returncode == 0, result.stderr
    for value in ("enmaas-secret", "openai-secret", "gateway-token", "vertex-private", "vertex-id", "svc@example.test"):
        assert value not in result.stderr
    assert result.stderr.count("[REDACTED]") >= 6


def test_missing_provider_input_blocks_only_gateway_phase(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    inputs = ai_factory_inputs()
    inputs.pop("OPENAI_API_KEY")
    result = run_script(SCRIPT, "up", env=env | inputs)
    assert result.returncode != 0
    commands = kubectl_commands(env)
    assert any("job/mlflow-db-migrate" in command for command in commands)
    assert not any(f"apply -k {env['K8S_DIR']}/runtime" in command for command in commands)
    assert not any("create secret generic agentgateway-secrets" in command for command in commands)


def test_vertex_source_accepts_any_readable_filename(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp_path = devcluster_env
    renamed = tmp_path / "home" / ".config/opencode" / "renamed-vertex.json"
    renamed.write_text('{"type":"service_account"}\n')
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"GOOGLE_APPLICATION_CREDENTIALS": str(renamed)})
    assert result.returncode == 0, result.stderr
    secret = next(command for command in kubectl_commands(env) if "agentgateway-secrets" in command)
    assert f"--from-file=vertex-credentials.json={renamed}" in secret


def test_vertex_source_must_be_an_absolute_readable_file(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp_path = devcluster_env
    relative = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"GOOGLE_APPLICATION_CREDENTIALS": "relative.json"})
    assert relative.returncode != 0
    assert "GOOGLE_APPLICATION_CREDENTIALS must be an absolute path" in relative.stderr
    assert not any("agentgateway-secrets" in command for command in kubectl_commands(env))
    missing = tmp_path / "home" / ".config/opencode" / "missing.json"
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"GOOGLE_APPLICATION_CREDENTIALS": str(missing)})
    assert result.returncode != 0
    assert "configured Vertex credentials source is not a readable file" in result.stderr
    assert str(missing) not in result.stderr
    assert not any("agentgateway-secrets" in command for command in kubectl_commands(env))


def test_vertex_source_must_be_set(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    env = {key: value for key, value in env.items() if key != "GOOGLE_APPLICATION_CREDENTIALS"}
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode != 0
    assert "GOOGLE_APPLICATION_CREDENTIALS is not set" in result.stderr
    assert not any("agentgateway-secrets" in command for command in kubectl_commands(env))


def test_dotenv_is_fallback_and_shell_value_wins(devcluster_env: tuple[dict[str, str], Path]) -> None:
    env, _ = devcluster_env
    (Path(env["K8S_DIR"]) / ".env").write_text(
        "ENMAAS_KEY=from-file\nENMAAS_URL=https://file.example\nOPENAI_API_KEY=file-openai\nAGENTGATEWAY_API_KEY=file-gateway\nVERTEX_PROJECT=file-project\nVERTEX_LOCATION=file-location\nAI_DEV_GOOGLE_OAUTH_CLIENT_ID=from-file\n"
    )
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"ENMAAS_KEY": "from-shell"})
    assert result.returncode == 0, result.stderr
    commands = kubectl_commands(env)
    workspace = next(command for command in commands if "workspace-mcp-secrets" in command)
    secret = next(command for command in commands if "agentgateway-secrets" in command)
    assert "GOOGLE_OAUTH_CLIENT_ID=from-file" in workspace
    assert "ENMAAS_KEY=from-shell" in secret


def test_agentgateway_key_is_created_from_the_required_input(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"AGENTGATEWAY_API_KEY": "token"})
    assert result.returncode == 0, result.stderr
    secret = next(command for command in kubectl_commands(env) if "agentgateway-secrets" in command)
    assert "AGENTGATEWAY_API_KEY=token" in secret


def test_status_reports_ai_dev_and_agent_sandbox_pods(
    devcluster_env: tuple[dict[str, str], Path],
) -> None:
    env, _ = devcluster_env
    result = run_script(SCRIPT, "status", env=env)
    assert result.returncode == 0, result.stderr
    commands = kubectl_commands(env)
    ai_dev = exact_command_index(commands, "get pods -n ai-dev")
    sandbox_system = exact_command_index(commands, "get pods -n agent-sandbox-system")
    assert ai_dev < sandbox_system
    ai_dev_heading = "=== Pods (ai-dev namespace) ==="
    sandbox_heading = "=== Pods (agent-sandbox-system namespace) ==="
    assert ai_dev_heading in result.stdout
    assert sandbox_heading in result.stdout
    before_sandbox, after_sandbox = result.stdout.split(sandbox_heading)
    assert "ai-dev-pod" in before_sandbox.split(ai_dev_heading)[1]
    assert "agent-sandbox-system-pod" in after_sandbox


def test_up_uses_only_cluster_native_lifecycle_operations() -> None:
    script = SCRIPT.read_text()
    assert "devcluster-kubectl" in script
    assert " kubectl" not in script
    assert " scale " not in script
    assert "mlflow-gateway-sync" not in script
    assert "mlflow db" not in script
    assert "uv " not in script


def test_create_ensures_devel_dir_and_registers_default_podman_connection(devcluster_env):
    env, tmp_path = devcluster_env
    Path(env["DOTFILES_ROLES_FILE"]).write_text("cluster\n")
    Path(env["LIMA_CONFIG"]).write_text("vmType: vz\n")
    result = run_script(SCRIPT, "create", env=env | {"LIMACTL_CREATE_SOCKET": "1"})
    assert result.returncode == 0, result.stderr
    assert Path(env["HOME"], "devel").is_dir()
    log = Path(env["PODMAN_LOG"]).read_text()
    assert "podman system connection add --default lima-devcluster" in log
    assert f"unix://{env['LIMA_INSTANCE_DIR']}/sock/podman.sock" in log


def test_up_syncs_podman_connection_when_absent_and_socket_present(devcluster_env):
    env, tmp_path = devcluster_env
    # create socket via helper
    helper = Path(env["PATH"].split(":")[0]) / "_make_unix_socket.py"
    import subprocess as _sp
    sock = Path(env["LIMA_INSTANCE_DIR"]) / "sock" / "podman.sock"
    _sp.run(["python3", str(helper), str(sock)], check=True)
    result = run_script(SCRIPT, "up", env=env | {"PODMAN_CONNECTIONS": ""} | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    assert "podman system connection add --default lima-devcluster" in Path(env["PODMAN_LOG"]).read_text()


def test_up_preserves_existing_user_default_when_connection_matches_or_stale_non_default(devcluster_env):
    env, _ = devcluster_env
    helper = Path(env["PATH"].split(":")[0]) / "_make_unix_socket.py"
    import subprocess as _sp
    sock = Path(env["LIMA_INSTANCE_DIR"]) / "sock" / "podman.sock"
    _sp.run(["python3", str(helper), str(sock)], check=True)
    uri = f"unix://{sock}"

    # matching with Default=false -> no changes
    env2 = env | {"PODMAN_CONNECTIONS": f"lima-devcluster\t{uri}\tfalse\npodman-machine-default-root\tunix:///tmp/other.sock\ttrue"} | ai_factory_inputs()
    result = run_script(SCRIPT, "up", env=env2)
    assert result.returncode == 0
    log = Path(env["PODMAN_LOG"]).read_text()
    assert "podman system connection add" not in log
    assert "podman system connection remove" not in log
    Path(env["PODMAN_LOG"]).write_text("")

    # stale non-default -> remove + add without --default
    stale = "unix:///tmp/stale.sock"
    env3 = env | {"PODMAN_CONNECTIONS": f"lima-devcluster\t{stale}\tfalse"} | ai_factory_inputs()
    result = run_script(SCRIPT, "up", env=env3)
    assert result.returncode == 0
    log = Path(env["PODMAN_LOG"]).read_text()
    assert "podman system connection remove lima-devcluster" in log
    # ensure add without --default
    for line in log.splitlines():
        if "podman system connection add" in line:
            assert "--default" not in line
    Path(env["PODMAN_LOG"]).write_text("")

    # stale default=true -> remove + add with --default
    env4 = env | {"PODMAN_CONNECTIONS": f"lima-devcluster\t{stale}\ttrue"} | ai_factory_inputs()
    result = run_script(SCRIPT, "up", env=env4)
    assert result.returncode == 0
    log = Path(env["PODMAN_LOG"]).read_text()
    assert "podman system connection add --default lima-devcluster" in log


def test_up_warns_non_fatally_when_podman_socket_missing_or_podman_absent(devcluster_env):
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    assert "devcluster sync-config" in result.stderr
    assert f"apply -k {env['K8S_DIR']}/runtime" in Path(env["KUBECTL_LOG"]).read_text()
    podman_log = Path(env["PODMAN_LOG"])
    assert not podman_log.exists() or podman_log.read_text() == ""
    assert "podman" not in Path(env["KUBECTL_LOG"]).read_text()
    stubs = Path(env["PATH"].split(":")[0])
    no_podman_env = env | {"PATH": build_no_podman_path(Path(env["LIMA_INSTANCE_DIR"]).parent, stubs)} | ai_factory_inputs()
    assert shutil.which("podman", path=no_podman_env["PATH"]) is None
    Path(env["PODMAN_LOG"]).write_text("")
    Path(env["KUBECTL_LOG"]).write_text("")
    result = run_script(SCRIPT, "up", env=no_podman_env)
    assert result.returncode == 0, result.stderr
    assert Path(env["PODMAN_LOG"]).read_text() == ""
    assert "podman" not in Path(env["KUBECTL_LOG"]).read_text()
    assert f"apply -k {env['K8S_DIR']}/runtime" in Path(env["KUBECTL_LOG"]).read_text()


def test_sync_config_validation_failure_aborts_before_touching_live_config(devcluster_env):
    env, _ = devcluster_env
    Path(env["LIMA_CONFIG"]).write_text("vmType: vz\n")
    (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").write_text("old-content")
    result = run_script(SCRIPT, "sync-config", "--restart", env=env | {"LIMACTL_FAIL_VALIDATE": "1"})
    assert result.returncode != 0
    assert (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").read_text() == "old-content"
    assert not (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml.bak").exists()
    assert "limactl stop" not in Path(env["KUBECTL_LOG"]).read_text()
    assert "limactl start" not in Path(env["KUBECTL_LOG"]).read_text()


def test_sync_config_backs_up_and_writes_without_restarting_running_vm(devcluster_env):
    env, _ = devcluster_env
    Path(env["LIMA_CONFIG"]).write_text("new: 1\n")
    (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").write_text("original-config")
    result = run_script(SCRIPT, "sync-config", env=env | {"LIMACTL_VM_STATUS": "Running"})
    assert result.returncode == 0, result.stderr
    assert Path(env["HOME"], "devel").is_dir()
    assert (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml.bak").read_text() == "original-config"
    assert (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").read_text() == "new: 1\n"
    assert oct((Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").stat().st_mode)[-4:] == "0644"
    assert "--restart" in result.stdout or "devcluster down" in result.stdout
    assert "limactl stop" not in Path(env["KUBECTL_LOG"]).read_text()
    assert "limactl start" not in Path(env["KUBECTL_LOG"]).read_text()
    # second run must preserve original backup
    Path(env["LIMA_CONFIG"]).write_text("new2: 1\n")
    result = run_script(SCRIPT, "sync-config", env=env | {"LIMACTL_VM_STATUS": "Running"})
    assert result.returncode == 0
    assert (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml.bak").read_text() == "original-config"
    assert (Path(env["LIMA_INSTANCE_DIR"]) / "lima.yaml").read_text() == "new2: 1\n"


def test_sync_config_with_restart_restarts_syncs_kubeconfig_and_sets_default_connection(devcluster_env):
    env, _ = devcluster_env
    Path(env["LIMA_CONFIG"]).write_text("new: 1\n")
    Path(env["LIMA_INSTANCE_DIR"]).mkdir(parents=True, exist_ok=True)
    result = run_script(SCRIPT, "sync-config", "--restart", env=env | {"LIMACTL_CREATE_SOCKET": "1"})
    assert result.returncode == 0, result.stderr
    log = Path(env["KUBECTL_LOG"]).read_text()
    assert log.index("limactl validate") < log.index("limactl stop devcluster") < log.index("limactl start devcluster")
    # kubeconfig sync happens after start (shell cat)
    assert "limactl shell devcluster" in log
    assert run_script(SCRIPT, "sync-config", "--bogus", env=env).returncode != 0


def test_sync_kubeconfig_rewrites_zero_bind_address_to_host_forwarded_port(devcluster_env):
    env, _ = devcluster_env
    Path(env["LIMA_CONFIG"]).write_text("new: 1\n")
    result = run_script(SCRIPT, "sync-config", "--restart", env=env | {"K3S_YAML_SERVER": "0.0.0.0"})
    assert result.returncode == 0, result.stderr
    kc = Path(env["DEVCLUSTER_KUBECONFIG"]).read_text()
    assert "server: https://127.0.0.1:17964" in kc
    assert "0.0.0.0:6443" not in kc


def test_status_preserves_existing_headings_and_appends_podman_section(devcluster_env):
    env, _ = devcluster_env
    helper = Path(env["PATH"].split(":")[0]) / "_make_unix_socket.py"
    import subprocess as _sp
    sock = Path(env["LIMA_INSTANCE_DIR"]) / "sock" / "podman.sock"
    _sp.run(["python3", str(helper), str(sock)], check=True)
    uri = f"unix://{sock}"
    env2 = env | {"PODMAN_CONNECTIONS": f"lima-devcluster\t{uri}\ttrue"}
    result = run_script(SCRIPT, "status", env=env2)
    assert result.returncode == 0
    assert "=== Lima Instance ===" in result.stdout
    assert "=== Pods (ai-dev namespace) ===" in result.stdout
    assert "=== Pods (agent-sandbox-system namespace) ===" in result.stdout
    assert "=== Podman (rootless in devcluster) ===" in result.stdout
    # order
    assert result.stdout.index("=== Lima Instance ===") < result.stdout.index("=== Pods (ai-dev namespace) ===") < result.stdout.index("=== Pods (agent-sandbox-system namespace) ===") < result.stdout.index("=== Podman (rootless in devcluster) ===")
    assert "5.4.0" in result.stdout
    # degraded: socket missing
    sock.unlink()
    result = run_script(SCRIPT, "status", env=env | {"PODMAN_CONNECTIONS": ""})
    assert result.returncode == 0
    assert "=== Podman (rootless in devcluster) ===" in result.stdout
    # version failure
    _sp.run(["python3", str(helper), str(sock)], check=True)
    result = run_script(SCRIPT, "status", env=env2 | {"PODMAN_FAIL_VERSION": "1"})
    assert result.returncode == 0
    assert "unavailable" in result.stdout


def test_delete_removes_only_lima_devcluster_connection(devcluster_env):
    env, _ = devcluster_env
    uri = "unix:///tmp/podman.sock"
    env2 = env | {"PODMAN_CONNECTIONS": f"podman-machine-default\t{uri}\ttrue\npodman-machine-default-root\t{uri}\ttrue\nlima-devcluster\t{uri}\ttrue"}
    result = run_script(SCRIPT, "delete", env=env2)
    assert result.returncode == 0
    log = Path(env["PODMAN_LOG"]).read_text()
    assert "podman system connection remove lima-devcluster" in log
    assert "--all" not in log
    # ensure no removal of podman-machine-default
    assert log.count("podman system connection remove") == 1
    assert not Path(env["DEVCLUSTER_KUBECONFIG"]).exists()
    # absent case
    Path(env["PODMAN_LOG"]).write_text("")
    Path(env["DEVCLUSTER_KUBECONFIG"]).write_text("x")
    result = run_script(SCRIPT, "delete", env=env | {"PODMAN_CONNECTIONS": f"podman-machine-default\t{uri}\ttrue"})
    assert result.returncode == 0
    assert "podman system connection remove" not in Path(env["PODMAN_LOG"]).read_text()


def test_import_image_passes_ref_as_positional_arg_and_fails_on_missing_image(devcluster_env):
    env, _ = devcluster_env
    assert run_script(SCRIPT, "import-image", env=env).returncode != 0
    assert "Usage" in run_script(SCRIPT, "import-image", env=env).stderr
    for flag in ("--help", "-x"):
        r = run_script(SCRIPT, "import-image", flag, env=env)
        assert r.returncode == 1
        assert "invalid image reference" in r.stderr
    # ensure zero limactl shell calls for invalid refs
    klog = Path(env["KUBECTL_LOG"])
    assert not klog.exists() or "limactl shell" not in klog.read_text()
    # reset for next section
    if klog.exists():
        klog.write_text("")
    else:
        klog.parent.mkdir(parents=True, exist_ok=True)
        klog.write_text("")
    # empty arg
    assert run_script(SCRIPT, "import-image", "", env=env).returncode != 0
    # stopped VM
    result = run_script(SCRIPT, "import-image", "myimg:tag", env=env | {"LIMACTL_VM_STATUS": "Stopped"})
    assert result.returncode != 0
    assert "limactl shell" not in Path(env["KUBECTL_LOG"]).read_text()
    # metachars as positional arg
    Path(env["KUBECTL_LOG"]).write_text("")
    Path(env["LIMACTL_SHELL_ARGS"]).write_text("")
    ref = "localhost/app:v1; echo pwned"
    result = run_script(SCRIPT, "import-image", ref, env=env | {"LIMACTL_VM_STATUS": "Running"})
    assert result.returncode == 0, result.stderr
    args = Path(env["LIMACTL_SHELL_ARGS"]).read_text().splitlines()
    # last positional arg should be the ref
    assert args[-1] == ref
    # -c script should not contain ref
    # find the -c argument (after 'sh' and before 'sh' sentinel)
    raw = Path(env["LIMACTL_SHELL_ARGS"]).read_text()
    assert 'bash' in raw and '--noprofile' in raw and '--norc' in raw and 'set -euo pipefail' in raw
    assert 'podman image exists -- "$image_ref"' in raw
    assert 'podman save -- "$image_ref"' in raw
    assert 'sudo /usr/local/bin/k3s ctr images import -' in raw
    # ref must be positional arg, not interpolated in -c script body
    # ensure the guest script uses -- "$image_ref" not the literal ref
    assert ref not in raw.split('podman image exists')[0]
    # the literal ref should only appear as final line, not inside podman lines
    podman_lines = [l for l in raw.splitlines() if "podman image exists" in l or "podman save" in l]
    for pl in podman_lines:
        assert ref not in pl
    # missing image
    result = run_script(SCRIPT, "import-image", "myimg:tag", env=env | {"LIMACTL_VM_STATUS": "Running", "LIMACTL_SHELL_FAIL_IMAGE_EXISTS": "1"})
    assert result.returncode != 0
    assert "image not found" in result.stderr


def test_makefile_exposes_cluster_sync_config_and_import_image_targets():
    t = (ROOT / ".config/dotfiles/Makefile").read_text()
    assert "cluster-sync-config" in t
    assert "cluster-import-image" in t
    assert ".PHONY" in t
    # ensure both in .PHONY line
    for line in t.splitlines():
        if ".PHONY" in line:
            assert "cluster-sync-config" in line
            assert "cluster-import-image" in line
    assert "cluster-sync-config" in t and "RESTART" in t
    assert "cluster-import-image" in t and "IMAGE" in t


def test_devcluster_mcp_context7_set(devcluster_env):
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"CONTEXT7_API_KEY": "ctx-secret"})
    assert result.returncode == 0, result.stderr
    secret = next(c for c in kubectl_commands(env) if "create secret generic agentgateway-secrets" in c)
    assert "--from-literal=CONTEXT7_API_KEY=ctx-secret" in secret
    assert "ATLASSIAN_MCP_BASIC_AUTH" not in secret
    assert "ctx-secret" not in result.stdout and "ctx-secret" not in result.stderr

def test_devcluster_mcp_context7_unset_no_leakage(devcluster_env):
    env, _ = devcluster_env
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs())
    assert result.returncode == 0, result.stderr
    secret = next(c for c in kubectl_commands(env) if "create secret generic agentgateway-secrets" in c)
    assert "--from-literal=CONTEXT7_API_KEY=" in secret
    assert "ATLASSIAN_MCP_BASIC_AUTH" not in secret

def test_devcluster_does_not_provision_atlassian_auth(devcluster_env):
    env, _ = devcluster_env
    # Even if legacy Jira env vars are set, they must not leak into secret
    result = run_script(SCRIPT, "up", env=env | ai_factory_inputs() | {"JIRA_EMAIL": "a@example.com", "JIRA_API_TOKEN": "tok123", "ATLASSIAN_MCP_BASIC_AUTH": "should-not-appear"})
    assert result.returncode == 0, result.stderr
    secret = next(c for c in kubectl_commands(env) if "create secret generic agentgateway-secrets" in c)
    assert "ATLASSIAN_MCP_BASIC_AUTH" not in secret
    assert "tok123" not in result.stdout and "tok123" not in result.stderr
    assert "should-not-appear" not in result.stdout and "should-not-appear" not in result.stderr
