from __future__ import annotations
import importlib.machinery
import importlib.util
import json
import os
import py_compile
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import BIN, ROOT, run_script

pytestmark = pytest.mark.binary("sandbox-create")

OPENCODE = ROOT / ".config/k8s/openshell/opencode"
POLICY = OPENCODE / "sandbox-policy.yaml"
SANDBOX_CREATE = BIN / "sandbox-create"
SENTINEL_KEY = "sk-agentgateway-sentinel-2f9c1d7b4a"
GATEWAY_NAME = "devcluster-k8s"
GATEWAY_ENDPOINT = "https://127.0.0.1:17910"
GATEWAY_PREFIX = ["-g", GATEWAY_NAME, "--gateway-endpoint", GATEWAY_ENDPOINT]


def _load_mod():
    loader = importlib.machinery.SourceFileLoader("sandbox_create", str(SANDBOX_CREATE))
    spec = importlib.util.spec_from_loader("sandbox_create", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    loader.exec_module(mod)  # type: ignore
    return mod


mod = _load_mod()


def _policy():
    return yaml.safe_load(POLICY.read_text())


def _fake_openshell(tmp_path: Path, *, get_exit=1, opencode_path="/usr/local/bin/opencode", jira_path="/usr/local/bin/jira", create_exit=0, exec_exit=0):
    record = tmp_path / "openshell-argv.log"
    fake = tmp_path / "openshell"
    fake.write_text(
        "#!/usr/bin/env bash\nset -uo pipefail\n"
        "{\n printf 'BEGIN\\n'; for arg in \"$@\"; do printf 'ARG %s\\n' \"$arg\"; done; printf 'END\\n'\n"
        f"}} >> '{record}'\n"
        "while [[ $# -ge 2 && ( \"$1\" == --gateway-endpoint || \"$1\" == -g ) ]]; do shift 2; done\n"
        "case \"${1:-} ${2:-}\" in\n"
        " 'sandbox get') exit " + str(get_exit) + " ;;\n"
        " 'sandbox create') exit " + str(create_exit) + " ;;\n"
        " 'sandbox exec')\n"
        f"  if printf '%s\\n' \"$@\" | grep -q jira; then printf '%s\\n' '{jira_path}'\n"
        f"  else printf '%s\\n' '{opencode_path}'\n"
        "  fi; exit " + str(exec_exit) + " ;;\n"
        "esac\nexit 0\n"
    )
    fake.chmod(0o755)
    record.touch()
    return fake


def _calls(record: Path):
    calls = []
    cur = None
    for line in record.read_text().splitlines():
        if line == "BEGIN":
            cur = []
        elif line == "END":
            if cur is not None:
                calls.append(cur)
            cur = None
        elif cur is not None and line.startswith("ARG "):
            cur.append(line[4:])
    return calls


def _strip_global_flags(call):
    rest = call
    while rest and rest[0] in ("--gateway-endpoint", "-g"):
        rest = rest[2:]
    return rest


def _call_starting(calls, *prefix):
    for call in calls:
        rest = _strip_global_flags(call)
        if rest[: len(prefix)] == list(prefix):
            return rest
    raise AssertionError(f"no call starting {prefix!r} got {calls!r}")


def _isolated_env(clean_env, tmp_path, *, endpoint=None, fake=None, key=SENTINEL_KEY, extra=None):
    env = clean_env.copy()
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(fake_home)
    for k in ("JIRA_CONFIG_FILE", "OPENSHELL_OPENCODE_DIR", "OPENSHELL_GATEWAY_NAME", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_JIRA_PROVIDER"):
        env.pop(k, None)
    if extra:
        env.update(extra)
    if key is not None:
        env["AGENTGATEWAY_API_KEY"] = key
    else:
        env.pop("AGENTGATEWAY_API_KEY", None)
    f = fake or _fake_openshell(tmp_path)
    env["OPENSHELL_BIN"] = str(f)
    if endpoint is not None:
        env["OPENSHELL_GATEWAY_ENDPOINT"] = endpoint
    # provide minimal Jira config unless test explicitly wants missing/secret
    if "JIRA_CONFIG_FILE" not in env:
        jc = tmp_path / "_jira_cfg.yml"
        jc.write_text("url: https://example.atlassian.net\nemail: test@example.com\n")
        env["JIRA_CONFIG_FILE"] = str(jc)
    return env, f, fake_home


# --- binary contract ---

def test_binary_exists_executable_and_stdlib_only():
    assert SANDBOX_CREATE.exists()
    assert SANDBOX_CREATE.stat().st_mode & stat.S_IXUSR
    assert os.access(SANDBOX_CREATE, os.X_OK)
    assert SANDBOX_CREATE.read_text().startswith("#!/usr/bin/env python3")
    py_compile.compile(str(SANDBOX_CREATE), doraise=True)
    # isolated mode
    r = subprocess.run(["python3", "-I", str(SANDBOX_CREATE), "--help"], capture_output=True, text=True)
    assert r.returncode == 0


def test_image_digest_pin_and_opencode_binary_match_policy():
    assert re.match(r"ghcr\.io/kpiwko/opencode-sandbox@sha256:[0-9a-f]{64}$", mod.IMAGE)
    declared = mod.OPENCODE_BINARY
    paths = {b["path"] for p in _policy()["network_policies"].values() for b in p["binaries"]}
    assert paths == {declared}
    # provider binary contract
    assert mod.JIRA_PROVIDER_SPEC.id if hasattr(mod.JIRA_PROVIDER_SPEC, "id") else mod.JIRA_PROVIDER_SPEC.name == "jira-cloud"
    # check jira provider file if exists
    pf = OPENCODE / "providers/jira-cloud.yaml"
    if pf.exists():
        prov = yaml.safe_load(pf.read_text())
        assert prov["id"] == mod.JIRA_PROVIDER_SPEC.name or prov.get("id") == "jira-cloud"
        # binary path pinned
        assert "/usr/local/bin/jira" in pf.read_text()


# --- unit tests ---

def test_validate_sandbox_name():
    for ok in ["a", "opencode-dev", "a" + "b" * 17 + "c"]:
        assert mod.validate_sandbox_name(ok) == ok
    for bad in ["", "a" * 20, "Opencode-Dev", "-dev", "dev-", "opencode.v2", "opencode_dev", "has space", "a/b", "a\n"]:
        try:
            mod.validate_sandbox_name(bad)
            assert False, f"should reject {bad!r}"
        except ValueError:
            pass


def test_find_embedded_secret_keys():
    detects = [
        "api_token: x",
        "  token: x",
        "password: secret",
        "'api_token': x",
        '"password": x',
        "API_TOKEN: x",
        "- token: x",
        "auth: {password: x}",
        "auth: {'api_token': x}",
    ]
    for s in detects:
        assert mod.find_embedded_secret_keys(s), f"should detect {s!r} got {mod.find_embedded_secret_keys(s)}"
    ignores = [
        "# api_token: x\nserver: https://example.atlassian.net\n",
        'note: "my password: ok"\n',
        "note: 'token: ok'\n",
        "api_token_env: JIRA_API_TOKEN\n",
        "login: user@example.com\nauth_type: basic\n",
    ]
    for s in ignores:
        assert mod.find_embedded_secret_keys(s) == [], f"should ignore {s!r} got {mod.find_embedded_secret_keys(s)}"
    # real example file must not trigger
    ex = OPENCODE / "config/jira-config.example.yml"
    if ex.exists():
        assert mod.find_embedded_secret_keys(ex.read_text()) == []

    # hyphenated
    assert mod.find_embedded_secret_keys("api-token: x")  # if _FORBIDDEN includes? check - actually spec requires hyphenated detection
    # inline flow
    assert mod.find_embedded_secret_keys("{api_token: x}")
    assert mod.find_embedded_secret_keys("auth: { token: x }")
    # empty value
    assert mod.find_embedded_secret_keys("api_token:")
    # comment stripping
    assert mod.find_embedded_secret_keys("server: ok # api_token: x") == []
    # safe keys
    assert mod.find_embedded_secret_keys("project:\n  key: PROJ") == []
    assert mod.find_embedded_secret_keys("auth: {a: {b: 1}, password: x}")


def test_resolve_context_precedence(tmp_path, clean_env):
    # stage-dir precedence
    base = tmp_path / "stage"
    base.mkdir()
    cli_dir = tmp_path / "cli-stage"
    cli_dir.mkdir()
    env = clean_env.copy()
    env["OPENSHELL_OPENCODE_DIR"] = str(base)
    ctx = mod.resolve_context(["--stage-dir", str(cli_dir)], env)
    assert ctx.stage_dir == cli_dir
    # env fallback
    ctx2 = mod.resolve_context([], {**env, "HOME": str(tmp_path / "h2")})
    # need fake jira config to avoid precondition later but resolve_context doesn't check files
    assert ctx2.stage_dir == base


def test_resolve_stage_dir_direct():
    assert mod.resolve_stage_dir("/a", {}) == Path("/a")
    assert mod.resolve_stage_dir(None, {"OPENSHELL_OPENCODE_DIR": "/b"}) == Path("/b")
    assert mod.resolve_stage_dir(None, {}) == mod.default_stage_dir()


def test_contract_parity_jira_provider():
    assert mod.JIRA_PROVIDER_SPEC.binary == "/usr/local/bin/jira"


# --- integration tests ---

def test_key_empty_fails_before_missing_stage(tmp_path, clean_env):
    env, fake, _ = _isolated_env(clean_env, tmp_path, key=None)
    env["OPENSHELL_OPENCODE_DIR"] = str(tmp_path / "nope")
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert "AGENTGATEWAY_API_KEY" in r.stderr
    assert _calls(tmp_path / "openshell-argv.log") == []
    assert SENTINEL_KEY not in r.stdout + r.stderr


def test_missing_policy_config(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    empty = tmp_path / "empty-stage"
    empty.mkdir()
    env["OPENSHELL_OPENCODE_DIR"] = str(empty)
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert "sandbox-policy.yaml" in r.stderr
    assert _calls(tmp_path / "openshell-argv.log") == []


def test_missing_config_assets(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    r = run_script(SANDBOX_CREATE, env=env)
    # normal stage has all assets; test via empty stage with only policy+config
    # use stage-dir pointing to minimal dir to trigger asset missing
    lone = tmp_path / "lone"
    lone.mkdir()
    for n in ("sandbox-policy.yaml", "opencode.json"):
        (lone / n).write_text((OPENCODE / n).read_text())
    env2, _, _ = _isolated_env(clean_env, tmp_path)
    env2["OPENSHELL_OPENCODE_DIR"] = str(lone)
    jc = tmp_path / "jc2.yml"
    jc.write_text("url: https://example.com\n")
    env2["JIRA_CONFIG_FILE"] = str(jc)
    env2["OPENSHELL_BIN"] = str(_fake_openshell(tmp_path))
    r2 = run_script(SANDBOX_CREATE, env=env2)
    assert r2.returncode == 1
    assert "config" in r2.stderr.lower()


def test_missing_openshell_binary(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    env["OPENSHELL_BIN"] = "/nonexistent/openshell"
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert "openshell" in r.stderr.lower()


def test_existing_sandbox_refusal(tmp_path, clean_env):
    fake = _fake_openshell(tmp_path, get_exit=0)
    env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert "sandbox delete" in r.stderr
    assert GATEWAY_NAME in r.stderr and GATEWAY_ENDPOINT in r.stderr and "sandbox delete opencode-dev" in r.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    assert len(calls) == 1


def test_happy_path(tmp_path, clean_env):
    def _has_pair(argv, flag, val):
        return any(argv[i] == flag and argv[i + 1] == val for i in range(len(argv) - 1))
    fake = _fake_openshell(tmp_path, get_exit=1)
    env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    assert len(calls) == 11
    for c in calls:
        assert c[:4] == GATEWAY_PREFIX
    create = _strip_global_flags(_call_starting(calls, "sandbox", "create"))
    assert _has_pair(create, "--from", mod.IMAGE)
    assert _has_pair(create, "--name", "opencode-dev")
    assert _has_pair(create, "--cpu", "1")
    assert _has_pair(create, "--memory", "2Gi")
    assert _has_pair(create, "--restart-policy", "never")
    assert _has_pair(create, "--policy", str(POLICY))
    assert _has_pair(create, "--env-from", "AGENTGATEWAY_API_KEY")
    assert _has_pair(create, "--provider", "jira-cloud")
    assert "--detach" in create
    assert create[-3:] == ["--", "sleep", "infinity"]
    for pair in [("--env", "HOME=/sandbox"), ("--env", "SHELL=/bin/zsh"), ("--env", "AGENTGATEWAY_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4000/v1"), ("--env", "AGENTGATEWAY_GEMINI_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4000/v1beta"), ("--env", "AGENTGATEWAY_MCP_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4001/mcp"), ("--env", "OPENCODE_OTLP_ENDPOINT=http://otel-collector.ai-dev.svc.cluster.local:4318"), ("--env", "PYTEST_WORKERS=2"), ("--env", "UV_PYTHON_DOWNLOADS=never"), ("--env", "UV_NO_MANAGED_PYTHON=1"), ("--env", "UV_OFFLINE=1")]:
        assert _has_pair(create, pair[0], pair[1])
    uploads = [_strip_global_flags(c) for c in calls if _strip_global_flags(c)[:2] == ["sandbox", "upload"]]
    assert [(u[2], Path(u[3]).name, u[4], u[-1]) for u in uploads] == [
        ("opencode-dev", "opencode.json", "/sandbox/.config/opencode/opencode.json", "--no-git-ignore"),
        ("opencode-dev", "cli.json", "/sandbox/.config/opencode/cli.json", "--no-git-ignore"),
        ("opencode-dev", "AGENTS.md", "/sandbox/.config/opencode/AGENTS.md", "--no-git-ignore"),
        ("opencode-dev", "agents", "/sandbox/.config/opencode", "--no-git-ignore"),
        ("opencode-dev", "skills", "/sandbox/.config/opencode", "--no-git-ignore"),
        ("opencode-dev", "JIRA.md", "/sandbox/.config/opencode/JIRA.md", "--no-git-ignore"),
        ("opencode-dev", "_jira_cfg.yml", "/sandbox/.config/.jira/.config.yml", "--no-git-ignore"),
    ]
    assert _call_starting(calls, "sandbox", "get")[2] == "opencode-dev"
    execs = [c for c in calls if "exec" in c]
    assert len(execs) == 2
    for e in execs:
        assert _has_pair(e, "-n", "opencode-dev")
    all_args = " ".join(a for c in calls for a in c)
    assert SENTINEL_KEY not in all_args
    assert SENTINEL_KEY not in r.stdout + r.stderr
    assert SENTINEL_KEY not in SANDBOX_CREATE.read_text()
    for kw in ("exec:", "stop:", "start:", "delete:"):
        assert kw in r.stdout
        assert GATEWAY_NAME in r.stdout and GATEWAY_ENDPOINT in r.stdout


def test_config_only(tmp_path, clean_env):
    lone = tmp_path / "lone-config-only"
    lone.mkdir()
    for n in ("sandbox-policy.yaml", "opencode.json"):
        (lone / n).write_text((OPENCODE / n).read_text())
    fake = _fake_openshell(tmp_path, get_exit=1)
    env = clean_env.copy()
    env["HOME"] = str(tmp_path / "fake-home2")
    (tmp_path / "fake-home2").mkdir(parents=True, exist_ok=True)
    env["OPENSHELL_BIN"] = str(fake)
    env["AGENTGATEWAY_API_KEY"] = SENTINEL_KEY
    for k in ("JIRA_CONFIG_FILE", "OPENSHELL_OPENCODE_DIR", "OPENSHELL_GATEWAY_NAME", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_JIRA_PROVIDER"):
        env.pop(k, None)
    r = run_script(SANDBOX_CREATE, "--stage-dir", str(lone), "--config-only", env=env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    assert len(calls) == 4
    assert "upload" in " ".join(calls[2])
    # custom config
    (tmp_path / "openshell-argv.log").unlink()
    (tmp_path / "openshell-argv.log").touch()
    custom = tmp_path / "custom.json"
    custom.write_text("{}")
    r2 = run_script(SANDBOX_CREATE, "--stage-dir", str(lone), "--config", str(custom), "--config-only", env=env)
    assert r2.returncode == 0, r2.stderr


def test_no_jira(tmp_path, clean_env):
    fake = _fake_openshell(tmp_path, get_exit=1)
    env = clean_env.copy()
    env["HOME"] = str(tmp_path / "fake-home3")
    (tmp_path / "fake-home3").mkdir(parents=True, exist_ok=True)
    for k in ("JIRA_CONFIG_FILE", "OPENSHELL_OPENCODE_DIR", "OPENSHELL_GATEWAY_NAME", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_JIRA_PROVIDER"):
        env.pop(k, None)
    env["OPENSHELL_BIN"] = str(fake)
    env["AGENTGATEWAY_API_KEY"] = SENTINEL_KEY
    r = run_script(SANDBOX_CREATE, "--no-jira", env=env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    assert len(calls) == 9
    # no provider flag
    create = _call_starting(calls, "sandbox", "create")
    assert "--provider" not in create
    # JIRA.md still uploaded, but no jira config
    uploads = [c for c in calls if "upload" in c]
    assert any("JIRA.md" in " ".join(u) for u in uploads)
    assert not any(".jira" in " ".join(u) for u in uploads)


def test_flag_validation(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    # invalid name
    for nm in ["", "a" * 20, "BadName", "-bad", "bad-"]:
        r = run_script(SANDBOX_CREATE, "--name", nm, env=env)
        assert r.returncode == 2, nm
        assert "usage:" in r.stderr.lower()
        assert _calls(tmp_path / "openshell-argv.log") == []
        # reset log
        (tmp_path / "openshell-argv.log").write_text("")
    # dashed values
    for args in [["--memory", "-1Gi"], ["--cpu", "-2"], ["--config", "--name"], ["--gateway-endpoint", "--not-an-endpoint"]]:
        (tmp_path / "openshell-argv.log").write_text("")
        r = run_script(SANDBOX_CREATE, *args, env=env)
        assert r.returncode == 2, str(args)
        assert "usage:" in r.stderr.lower()


def test_help_literal_defaults(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    env["HOME"] = "/tmp/fake-override"
    env["JIRA_CONFIG_FILE"] = "/tmp/other.yml"
    env["OPENSHELL_GATEWAY_ENDPOINT"] = "https://other.example"
    for flag in ["--help", "-h"]:
        r = run_script(SANDBOX_CREATE, flag, env=env)
        assert r.returncode == 0
        assert r.stderr == ""
        assert "~/.config/.jira/.config.yml" in r.stdout
        assert GATEWAY_ENDPOINT in r.stdout
        assert "--cpu" in r.stdout and "--memory" in r.stdout and "2Gi" in r.stdout
        assert GATEWAY_NAME in r.stdout


def test_binary_path_mismatch(tmp_path, clean_env):
    for bad in ["/usr/bin/opencode", "/usr/bin/jira"]:
        (tmp_path / "openshell-argv.log").write_text("")
        is_opencode = bad == "/usr/bin/opencode"
        fake = _fake_openshell(tmp_path, get_exit=1, opencode_path=bad if is_opencode else "/usr/local/bin/opencode", jira_path=bad if not is_opencode else "/usr/local/bin/jira")
        env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
        r = run_script(SANDBOX_CREATE, env=env)
        assert r.returncode != 0
        assert bad in r.stderr
        assert GATEWAY_NAME in r.stderr and GATEWAY_ENDPOINT in r.stderr and "sandbox delete opencode-dev" in r.stderr
        if bad=="/usr/bin/opencode":
            assert "Every request would be denied" in r.stderr and "/usr/local/bin/opencode" in r.stderr


def test_missing_jira_config_and_secret(tmp_path, clean_env):
    # missing jira config
    env = clean_env.copy()
    env["HOME"] = str(tmp_path / "fake-home-miss")
    (tmp_path / "fake-home-miss").mkdir(parents=True, exist_ok=True)
    for k in ("JIRA_CONFIG_FILE", "OPENSHELL_OPENCODE_DIR", "OPENSHELL_GATEWAY_NAME", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_JIRA_PROVIDER"):
        env.pop(k, None)
    env["OPENSHELL_BIN"] = str(_fake_openshell(tmp_path))
    env["AGENTGATEWAY_API_KEY"] = SENTINEL_KEY
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert ".jira" in r.stderr.lower() or "jira" in r.stderr.lower()
    assert _calls(tmp_path / "openshell-argv.log") == []

    # embedded secret
    (tmp_path / "openshell-argv.log").write_text("")
    secret = tmp_path / "secret.yml"
    secret.write_text("api_token: sk-secret\n")
    env["JIRA_CONFIG_FILE"] = str(secret)
    r2 = run_script(SANDBOX_CREATE, env=env)
    assert r2.returncode == 1
    assert "sk-secret" not in r2.stdout + r2.stderr
    assert _calls(tmp_path / "openshell-argv.log") == []

    # quoted/flow secret
    (tmp_path / "openshell-argv.log").write_text("")
    secret2 = tmp_path / "secret2.yml"
    secret2.write_text('x: {"password": "leak"}\n')
    env["JIRA_CONFIG_FILE"] = str(secret2)
    r3 = run_script(SANDBOX_CREATE, env=env)
    assert r3.returncode == 1
    assert "leak" not in r3.stdout + r3.stderr

def test_check_yaml_no_secrets_unreadable(tmp_path):
    p=tmp_path/"x.yml"
    p.write_bytes(b"\xff\xfe")
    with pytest.raises(mod.SandboxCreateError):
        mod.check_yaml_no_secrets(p)

def test_custom_cpu_memory_config_and_name(tmp_path, clean_env):
    custom=tmp_path/"custom.json"
    custom.write_text("{}")
    fake=_fake_openshell(tmp_path, get_exit=1)
    env,_ ,_= _isolated_env(clean_env, tmp_path, fake=fake)
    r=run_script(SANDBOX_CREATE,"--name","custom-sb","--cpu","2","--memory","4Gi","--config",str(custom),env=env)
    assert r.returncode==0, r.stderr
    calls=_calls(tmp_path/"openshell-argv.log")
    def _has_pair2(argv, flag, val):
        return any(argv[i] == flag and argv[i + 1] == val for i in range(len(argv) - 1))
    create=_strip_global_flags(_call_starting(calls,"sandbox","create"))
    assert _has_pair2(create, "--name", "custom-sb")
    assert _has_pair2(create, "--cpu", "2")
    assert _has_pair2(create, "--memory", "4Gi")
    assert _call_starting(calls,"sandbox","get")[2]=="custom-sb"
    uploads2=[_strip_global_flags(c) for c in calls if _strip_global_flags(c)[:2]==["sandbox","upload"]]
    u=uploads2[0]
    assert u[2]=="custom-sb" and u[3]==str(custom) and u[4]=="/sandbox/.config/opencode/opencode.json"
    for e in [c for c in calls if "exec" in c]:
        assert _has_pair2(e, "-n", "custom-sb")

def test_missing_config_file_fails_before_openshell(tmp_path, clean_env):
    env,_,_=_isolated_env(clean_env, tmp_path)
    r=run_script(SANDBOX_CREATE,"--config",str(tmp_path/"missing.json"),env=env)
    assert r.returncode==1
    assert _calls(tmp_path/"openshell-argv.log")==[]

def test_gateway_endpoint_precedence(tmp_path, clean_env):
    fake=_fake_openshell(tmp_path)
    env,_,_=_isolated_env(clean_env, tmp_path, fake=fake, endpoint="https://env.example:9443")
    r=run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 0, r.stderr
    calls=_calls(tmp_path/"openshell-argv.log")
    assert len(calls) == 11
    for c in calls:
        assert c[:4] == ["-g", GATEWAY_NAME, "--gateway-endpoint", "https://env.example:9443"]
    (tmp_path/"openshell-argv.log").write_text("")
    r2=run_script(SANDBOX_CREATE,"--gateway-endpoint","https://flag.example:9443",env=env)
    assert r2.returncode == 0, r2.stderr
    calls2=_calls(tmp_path/"openshell-argv.log")
    assert len(calls2) == 11
    for c in calls2:
        assert c[:4] == ["-g", GATEWAY_NAME, "--gateway-endpoint", "https://flag.example:9443"]

def test_binary_exec_failure_names_expected_path(tmp_path, clean_env):
    fake=_fake_openshell(tmp_path, exec_exit=127)
    env,_,_=_isolated_env(clean_env, tmp_path, fake=fake)
    r=run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 1
    assert "/usr/local/bin/opencode" in r.stderr
    assert GATEWAY_NAME in r.stderr and GATEWAY_ENDPOINT in r.stderr
    assert "sandbox delete opencode-dev" in r.stderr

def test_sandbox_create_has_no_hardcoded_upstream_secrets():
    txt=SANDBOX_CREATE.read_text()
    for s in ["CONTEXT7_API_KEY","ATLASSIAN_MCP_BASIC_AUTH","JIRA_API_TOKEN"]:
        assert s not in txt


# --- forge opt-in contract (Task Slice 3) ---

def _forge_fake(tmp_path, *, get_exit=1, gh_path="/usr/local/bin/gh", glab_path="/usr/local/bin/glab"):
    record = tmp_path / "openshell-argv.log"
    fake = tmp_path / "openshell"
    fake.write_text(
        "#!/usr/bin/env bash\nset -uo pipefail\n"
        "{\n printf 'BEGIN\\n'; for arg in \"$@\"; do printf 'ARG %s\\n' \"$arg\"; done; printf 'END\\n'\n"
        f"}} >> '{record}'\n"
        "while [[ $# -ge 2 && ( \"$1\" == --gateway-endpoint || \"$1\" == -g ) ]]; do shift 2; done\n"
        "case \"${1:-} ${2:-}\" in\n"
        " 'sandbox get') exit " + str(get_exit) + " ;;\n"
        " 'sandbox create') exit 0 ;;\n"
        " 'sandbox exec')\n"
        "  raw=\"$*\"\n"
        f"  if echo \"$raw\" | grep -q \"command -v gh\"; then printf '%s\\n' '{gh_path}'; exit 0; fi\n"
        f"  if echo \"$raw\" | grep -q \"command -v glab\"; then printf '%s\\n' '{glab_path}'; exit 0; fi\n"
        "  if echo \"$raw\" | grep -q \"command -v jira\"; then printf '%s\\n' '/usr/local/bin/jira'; exit 0; fi\n"
        "  printf '%s\\n' '/usr/local/bin/opencode'\n"
        "  exit 0 ;;\n"
        "esac\nexit 0\n"
    )
    fake.chmod(0o755)
    record.touch()
    return fake


def test_forge_default_emits_no_forge_flags_and_no_gh_glab_probe(tmp_path, clean_env):
    fake = _forge_fake(tmp_path)
    env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
    r = run_script(SANDBOX_CREATE, env=env)
    assert r.returncode == 0, r.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    create = _call_starting(calls, "sandbox", "create")
    assert "--provider github-ro" not in " ".join(create)
    assert "--provider gitlab-ro" not in " ".join(create)
    assert "GITLAB_HOST=" not in " ".join(create)
    raw = (tmp_path / "openshell-argv.log").read_text()
    assert "command -v gh" not in raw
    assert "command -v glab" not in raw


def test_forge_github_opt_in(tmp_path, clean_env):
    for args, expect_provider in [
        (["--github-provider"], "github-ro"),
        (["--github-provider", "custom-gh"], "custom-gh"),
    ]:
        (tmp_path / "openshell-argv.log").write_text("")
        fake = _forge_fake(tmp_path)
        env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
        r = run_script(SANDBOX_CREATE, *args, env=env)
        assert r.returncode == 0, f"{args} {r.stderr}"
        calls = _calls(tmp_path / "openshell-argv.log")
        create = _call_starting(calls, "sandbox", "create")
        assert "--provider" in create
        idx = create.index("--provider")
        # find the relevant --provider matching expect
        providers = [create[i+1] for i in range(len(create)-1) if create[i]=="--provider"]
        assert expect_provider in providers, f"{args} providers={providers}"
        assert "command -v gh" in (tmp_path / "openshell-argv.log").read_text()


def test_forge_gitlab_opt_in_multi_and_dedup_and_host(tmp_path, clean_env):
    fake = _forge_fake(tmp_path)
    env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
    r = run_script(SANDBOX_CREATE, "--gitlab-provider", env=env)
    assert r.returncode == 0, r.stderr
    create = _call_starting(_calls(tmp_path / "openshell-argv.log"), "sandbox", "create")
    provs = [create[i+1] for i in range(len(create)-1) if create[i]=="--provider"]
    assert "gitlab-ro" in provs

    # multi + dedup
    (tmp_path / "openshell-argv.log").write_text("")
    fake2 = _forge_fake(tmp_path)
    env2, _, _ = _isolated_env(clean_env, tmp_path, fake=fake2)
    r2 = run_script(SANDBOX_CREATE, "--gitlab-provider", "gl-a", "--gitlab-provider", "gl-b", "--gitlab-provider", "gl-a", env=env2)
    assert r2.returncode == 0, r2.stderr
    create2 = _call_starting(_calls(tmp_path / "openshell-argv.log"), "sandbox", "create")
    provs2 = [create2[i+1] for i in range(len(create2)-1) if create2[i]=="--provider"]
    # only gitlab providers (plus jira-cloud): filter to gl-a/gl-b
    assert provs2.count("gl-a") == 1
    assert provs2.count("gl-b") == 1
    assert provs2.index("gl-a") < provs2.index("gl-b")
    # command -v glab only once
    assert (tmp_path / "openshell-argv.log").read_text().count("command -v glab") == 1

    # host
    (tmp_path / "openshell-argv.log").write_text("")
    fake3 = _forge_fake(tmp_path)
    env3, _, _ = _isolated_env(clean_env, tmp_path, fake=fake3)
    r3 = run_script(SANDBOX_CREATE, "--gitlab-provider", "gl-alt", "--gitlab-host", "gitlab.example.com", env=env3)
    assert r3.returncode == 0, r3.stderr
    create3 = _call_starting(_calls(tmp_path / "openshell-argv.log"), "sandbox", "create")
    assert "gl-alt" in [create3[i+1] for i in range(len(create3)-1) if create3[i]=="--provider"]
    assert "GITLAB_HOST=gitlab.example.com" in " ".join(create3)


def test_forge_validation_exit2(tmp_path, clean_env):
    env, _, _ = _isolated_env(clean_env, tmp_path)
    # Malformed hosts must be validated with provider enabled, proving hostname validator rejects them
    malformed_host_cases = [
        ["--gitlab-provider", "gitlab-ro", "--gitlab-host", "https://gitlab.example.com"],
        ["--gitlab-provider", "gitlab-ro", "--gitlab-host", "gitlab.example.com/api"],
        ["--gitlab-provider", "gitlab-ro", "--gitlab-host", "localhost"],
        ["--gitlab-provider", "gitlab-ro", "--gitlab-host=-bad.example.com"],
    ]
    for args in malformed_host_cases:
        (tmp_path / "openshell-argv.log").write_text("")
        r = run_script(SANDBOX_CREATE, *args, env=env)
        assert r.returncode == 2, f"{args} got {r.returncode} {r.stderr}"
        assert "gitlab-host" in r.stderr.lower()
        assert "requires --gitlab-provider" not in r.stderr.lower()
        assert _calls(tmp_path / "openshell-argv.log") == []
    # missing provider case
    (tmp_path / "openshell-argv.log").write_text("")
    r = run_script(SANDBOX_CREATE, "--gitlab-host", "gitlab.example.com", env=env)
    assert r.returncode == 2
    assert "requires --gitlab-provider" in r.stderr.lower()
    assert _calls(tmp_path / "openshell-argv.log") == []
    # provider validation cases
    provider_cases = [
        ["--github-provider", "Bad_Name"],
        ["--github-provider", "-bad"],
        ["--github-provider", "foo/bar"],
        ["--gitlab-provider", "Bad_Name"],
    ]
    for args in provider_cases:
        (tmp_path / "openshell-argv.log").write_text("")
        r = run_script(SANDBOX_CREATE, *args, env=env)
        assert r.returncode == 2, f"{args} got {r.returncode} {r.stderr}"
        assert _calls(tmp_path / "openshell-argv.log") == []

    # config-only with gitlab-host fails, with github-provider skips
    (tmp_path / "openshell-argv.log").write_text("")
    r = run_script(SANDBOX_CREATE, "--config-only", "--gitlab-host", "gitlab.example.com", "--gitlab-provider", "gitlab-ro", env=env)
    assert r.returncode == 2
    (tmp_path / "openshell-argv.log").write_text("")
    lone = tmp_path / "lone-forge"
    lone.mkdir(exist_ok=True)
    for n in ("sandbox-policy.yaml", "opencode.json"):
        (lone / n).write_text((OPENCODE / n).read_text())
    env2, _, _ = _isolated_env(clean_env, tmp_path)
    env2["OPENSHELL_OPENCODE_DIR"] = str(lone)
    fake = _forge_fake(tmp_path)
    env2["OPENSHELL_BIN"] = str(fake)
    r2 = run_script(SANDBOX_CREATE, "--stage-dir", str(lone), "--config-only", "--github-provider", env=env2)
    assert r2.returncode == 0, r2.stderr
    calls = _calls(tmp_path / "openshell-argv.log")
    create = _call_starting(calls, "sandbox", "create")
    assert "github-ro" not in " ".join(create)
    assert "gitlab-ro" not in " ".join(create)


def test_forge_missing_binary_fails_closed(tmp_path, clean_env):
    for bin_name, flag in [("gh", "--github-provider"), ("glab", "--gitlab-provider")]:
        (tmp_path / "openshell-argv.log").write_text("")
        fake = _forge_fake(tmp_path, **{("gh_path" if bin_name=="gh" else "glab_path"): ""})
        env, _, _ = _isolated_env(clean_env, tmp_path, fake=fake)
        r = run_script(SANDBOX_CREATE, flag, env=env)
        assert r.returncode == 1, f"{bin_name} {r.stderr}"
        assert bin_name in r.stderr.lower()

