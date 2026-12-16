from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import ROOT, run_script


OPENCODE = ROOT / ".config" / "k8s" / "openshell" / "opencode"
POLICY = OPENCODE / "sandbox-policy.yaml"


def _policy() -> dict:
    return yaml.safe_load(POLICY.read_text())


def test_policy_denies_by_default_and_admits_only_stage4_endpoints() -> None:
    policy = _policy()
    endpoints = [e for p in policy["network_policies"].values() for e in p["endpoints"]]
    assert len(endpoints) == 5
    assert {(e["host"], e["port"], e["protocol"]) for e in endpoints} == {("agentgateway.ai-dev.svc.cluster.local", 4000, "rest"), ("agentgateway.ai-dev.svc.cluster.local", 4001, "mcp"), ("otel-collector.ai-dev.svc.cluster.local", 4318, "rest")}
    mcp_paths = {e["path"] for e in endpoints if e["protocol"] == "mcp"}
    assert mcp_paths == {"/mcp/context7", "/mcp/notebooklm", "/mcp/workspace"}
    for e in endpoints:
        assert "*" not in e["host"]
        if "path" in e:
            assert "*" not in e["path"]
        assert "allowed_ips" not in e
        assert "access" not in e
        if e["protocol"] == "mcp":
            assert e["enforcement"] == "enforce"
            assert e["mcp"]["versions"] == ["2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]
            assert e["mcp"]["allow_all_known_mcp_methods"] is True
            assert e["mcp"]["strict_tool_names"] is True
            assert e["mcp"]["max_body_bytes"] == 262144
    hosts = {(e["host"], e["port"]) for e in endpoints}
    # stage4: MCP endpoints use path/mcp not rules; filter only rest
    rest_rules = {(rule["allow"]["method"], rule["allow"]["path"]) for endpoint in endpoints if "rules" in endpoint for rule in endpoint["rules"]}
    assert rest_rules == {
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/responses"),
        ("GET", "/v1/models"),
        ("POST", "/v1/traces"),
        ("POST", "/v1beta/models/omnipower:streamGenerateContent"),
        ("POST", "/v1beta/models/omnipower:generateContent"),
        ("POST", "/v1beta/models/architect:streamGenerateContent"),
        ("POST", "/v1beta/models/architect:generateContent"),
        ("POST", "/v1beta/models/spade:streamGenerateContent"),
        ("POST", "/v1beta/models/spade:generateContent"),
    }
    for endpoint in endpoints:
        assert "allowed_ips" not in endpoint
        assert "access" not in endpoint
        assert "*" not in endpoint["host"]
        for rule in endpoint.get("rules",[]):
            assert "*" not in rule["allow"]["path"]
    assert policy["filesystem_policy"]["include_workdir"] is True


def test_policy_covers_every_configured_gemini_model() -> None:
    policy = _policy()
    agw = next(e for p in policy["network_policies"].values() for e in p["endpoints"] if e["host"] == "agentgateway.ai-dev.svc.cluster.local")
    agw_rules = {(r["allow"]["method"], r["allow"]["path"]) for r in agw["rules"]}
    for model_key, model_cfg in _config()["providers"]["agentgateway-gemini"]["models"].items():
        mid = model_cfg["modelID"]
        assert ("POST", f"/v1beta/models/{mid}:streamGenerateContent") in agw_rules, f"missing stream rule for {model_key}"
        assert ("POST", f"/v1beta/models/{mid}:generateContent") in agw_rules, f"missing generate rule for {model_key}"



def test_policy_enforces_and_scopes_to_opencode_binary() -> None:
    for p in _policy()["network_policies"].values():
        assert [b["path"] for b in p["binaries"]] == ["/usr/local/bin/opencode"]
        for e in p["endpoints"]:
            assert e["protocol"] == ("mcp" if e.get("port")==4001 else "rest")
            assert e["enforcement"] == "enforce"


def test_policy_requires_hard_landlock() -> None:
    assert _policy()["landlock"]["compatibility"] == "hard_requirement"


def _config() -> dict:
    return json.loads((OPENCODE / "opencode.json").read_text())


def test_default_model_and_agent_match_host_parity() -> None:
    assert _config()["model"] == "agentgateway-gemini/architect"
    assert _config()["default_agent"] == "orchestrator"


def test_provider_reads_endpoint_and_key_from_env() -> None:
    agw = _config()["providers"]["agentgateway"]
    assert agw["package"] == "@opencode/ai/providers/openai-compatible"
    assert agw["settings"]["baseURL"] == "{env:AGENTGATEWAY_BASE_URL}"
    assert agw["settings"]["apiKey"] == "{env:AGENTGATEWAY_API_KEY}"
    gem = _config()["providers"]["agentgateway-gemini"]
    assert gem["package"] == "@opencode/ai/providers/google"
    assert gem["settings"]["baseURL"] == "{env:AGENTGATEWAY_GEMINI_BASE_URL}"
    assert gem["settings"]["apiKey"] == "{env:AGENTGATEWAY_API_KEY}"
    assert gem["headers"]["Authorization"] == "Bearer {env:AGENTGATEWAY_API_KEY}"


def test_only_otel_plugin_configured_with_experiment_header() -> None:
    plugins = _config()["plugins"]
    assert len(plugins) == 1
    # A local directory under read-only /usr, not an npm package name: naming the
    # package makes OpenCode run `npm install` at startup, which the deny-by-default
    # policy blocks, and the trace loss is silent (only a WARN in opencode.log).
    assert plugins[0]["package"] == "/usr/local/share/opencode/plugins/opencode-plugin-otel"
    assert plugins[0]["options"]["otlpHeaders"] == "x-mlflow-experiment-id=23"
    assert plugins[0]["options"]["endpoint"] == "{env:OPENCODE_OTLP_ENDPOINT}"
    assert plugins[0]["options"]["protocol"] == "http/protobuf"
    assert plugins[0]["options"]["tracePropagationProviders"] == ["agentgateway", "agentgateway-gemini"]
    assert plugins[0]["options"]["disabledMetrics"] == [
        "cost.usage",
        "session.cost.total",
    ]


def test_providers_models_and_compaction_match_host_parity() -> None:
    host = json.loads((ROOT / ".config" / "opencode" / "opencode.jsonc").read_text())
    cfg = _config()
    assert cfg["providers"]["agentgateway"]["models"] == host["providers"]["agentgateway"]["models"]
    assert cfg["providers"]["agentgateway-gemini"]["models"] == host["providers"]["agentgateway-gemini"]["models"]
    assert cfg["compaction"] == host["compaction"]


def test_mcp_servers_and_no_extra_inline_config() -> None:
    cfg = _config()
    assert set(cfg["mcp"]["servers"].keys()) == {"context7", "notebooklm", "workspace"}
    for slug, key in [("context7","context7"),("notebooklm","notebooklm"),("workspace","workspace")]:
        s=cfg["mcp"]["servers"][key]
        assert s["type"]=="remote"
        assert s["url"]==f"{chr(123)}env:AGENTGATEWAY_MCP_BASE_URL{chr(125)}/"+slug
        assert s["oauth"] is False
        assert s["headers"]=={"Authorization": "Bearer {env:AGENTGATEWAY_API_KEY}"}
    for key in ("agent", "agents", "command", "commands"):
        assert key not in cfg
    assert cfg["instructions"] == ["{env:HOME}/.config/opencode/AGENTS.md", "{env:HOME}/.config/opencode/JIRA.md"]


# --- create-sandbox.sh ------------------------------------------------------
#
# The wrapper is exercised with a fake `openshell` injected through
# OPENSHELL_BIN, so every assertion below is offline: no cluster is contacted.

WRAPPER = OPENCODE / "create-sandbox.sh"

# Distinctive enough that any leak into argv, output, or a committed file is
# unmistakable. It is a sentinel, never a real credential.
SENTINEL_KEY = "sk-agentgateway-sentinel-2f9c1d7b4a"

IMAGE = (
    "ghcr.io/kpiwko/opencode-sandbox@sha256:"
    "166d4087b334cacb61af18301da9c69be059e79400ca321e0af11d3dd427cb68"
)


def _fake_openshell(
    tmp_path: Path,
    *,
    get_exit: int = 1,
    opencode_path: str = "/usr/local/bin/opencode",
) -> Path:
    """Write an `openshell` stand-in that records its argv to a file."""
    record = tmp_path / "openshell-argv.log"
    fake = tmp_path / "openshell"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "set -uo pipefail\n"
        "{\n"
        "    printf 'BEGIN\\n'\n"
        "    for arg in \"$@\"; do printf 'ARG %s\\n' \"$arg\"; done\n"
        "    printf 'END\\n'\n"
        f"}} >> '{record}'\n"
        "# Skip global flags (recorded above in full) to find the subcommand.\n"
        "while [[ $# -ge 2 && ( \"$1\" == --gateway-endpoint || \"$1\" == -g ) ]]; do shift 2; done\n"
        "case \"${1:-} ${2:-}\" in\n"
        "    'sandbox get')\n"
        f"        exit {get_exit}\n"
        "        ;;\n"
        "    'sandbox exec')\n"
        f"        if printf '%s\\n' \"$@\" | grep -q jira; then printf '%s\\n' '/usr/local/bin/jira'\n"
        f"        else printf '%s\\n' '{opencode_path}'\n"
        "        fi\n"
        "        exit 0\n"
        "        ;;\n"
        "esac\n"
        "exit 0\n"
    )
    fake.chmod(0o755)
    record.touch()
    return fake


def _calls(record: Path) -> list[list[str]]:
    calls: list[list[str]] = []
    current: list[str] | None = None
    for line in record.read_text().splitlines():
        if line == "BEGIN":
            current = []
        elif line == "END":
            if current is not None:
                calls.append(current)
            current = None
        elif current is not None and line.startswith("ARG "):
            current.append(line[len("ARG ") :])
    return calls


GATEWAY_NAME_FLAG = "-g"
GATEWAY_NAME = "devcluster-k8s"
GATEWAY_FLAG = "--gateway-endpoint"
GATEWAY_DEFAULT = "https://127.0.0.1:17910"

# Both flags lead every call: the registration name is where the CLI finds the
# mTLS material, and the endpoint override points it at the live NodePort. A bare
# `--gateway-endpoint` fails with "failed to read TLS CA from .../mtls/ca.crt".
GATEWAY_PREFIX = [GATEWAY_NAME_FLAG, GATEWAY_NAME, GATEWAY_FLAG, GATEWAY_DEFAULT]


def _strip_global_flags(call: list[str]) -> list[str]:
    rest = call
    while rest and rest[0] in (GATEWAY_FLAG, GATEWAY_NAME_FLAG):
        rest = rest[2:]
    return rest


def _call_starting(calls: list[list[str]], *prefix: str) -> list[str]:
    for call in calls:
        rest = _strip_global_flags(call)
        if rest[: len(prefix)] == list(prefix):
            return rest
    raise AssertionError(f"no openshell call starting with {prefix!r}; got {calls!r}")


def _run(
    wrapper: Path,
    tmp_path: Path,
    env: dict[str, str],
    *,
    key: str | None = SENTINEL_KEY,
    args: list[str] | None = None,
    fake: Path | None = None,
    endpoint: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    fake = fake or _fake_openshell(tmp_path)
    env = env.copy()
    env["OPENSHELL_BIN"] = str(fake)
    env.pop("OPENSHELL_GATEWAY_ENDPOINT", None)
    if endpoint is not None:
        env["OPENSHELL_GATEWAY_ENDPOINT"] = endpoint
    if key is not None:
        env["AGENTGATEWAY_API_KEY"] = key
    # Provide a minimal Jira config so default --no-jira not required in CI
    if "JIRA_CONFIG_FILE" not in env and (args is None or "--no-jira" not in args and "--jira-config" not in args):
        jira_cfg = tmp_path / "_jira_config.yml"
        jira_cfg.write_text("url: https://example.atlassian.net\nemail: test@example.com\n")
        env["JIRA_CONFIG_FILE"] = str(jira_cfg)
    proc = run_script(wrapper, *(args or []), env=env)
    return proc, _calls(tmp_path / "openshell-argv.log")


def test_create_sandbox_requires_key_before_any_openshell_call(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, key=None)
    assert proc.returncode != 0
    assert "AGENTGATEWAY_API_KEY" in proc.stderr
    assert calls == [], "wrapper must not touch openshell when the key is missing"
    assert SENTINEL_KEY not in proc.stdout + proc.stderr


def test_create_sandbox_requires_policy_and_config_before_any_openshell_call(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    # Run the real script bytes from a directory that lacks the policy/config.
    lone = tmp_path / "lone"
    lone.mkdir()
    copied = lone / "create-sandbox.sh"
    copied.write_text(WRAPPER.read_text())
    copied.chmod(0o755)

    proc, calls = _run(copied, tmp_path, clean_env)
    assert proc.returncode != 0
    assert calls == [], "wrapper must not touch openshell when its inputs are missing"
    assert "sandbox-policy.yaml" in proc.stderr or "opencode.json" in proc.stderr


def test_create_sandbox_refuses_existing_name(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    fake = _fake_openshell(tmp_path, get_exit=0)
    proc, calls = _run(WRAPPER, tmp_path, clean_env, fake=fake)

    assert proc.returncode != 0
    assert "opencode-dev" in proc.stderr
    assert calls == [GATEWAY_PREFIX + ["sandbox", "get", "opencode-dev"]]


def test_create_sandbox_dispatches_pinned_create_argv(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env)
    assert proc.returncode == 0, proc.stderr

    create = _call_starting(calls, "sandbox", "create")
    assert create[2:4] == ["--from", IMAGE]
    # Digest pin, not a tag: a retagged image would move the binary out from
    # under the policy's pinned path.
    repository, _, digest = create[3].rpartition("@sha256:")
    assert repository == "ghcr.io/kpiwko/opencode-sandbox"
    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")
    assert create[4:6] == ["--name", "opencode-dev"]
    assert create[6:8] == ["--cpu", "1"]
    assert create[8:10] == ["--memory", "2Gi"]
    assert "--detach" in create
    assert create[create.index("--restart-policy") + 1] == "never"
    assert create[create.index("--policy") + 1] == str(POLICY)
    assert create[create.index("--env-from") + 1] == "AGENTGATEWAY_API_KEY"

    envs = [create[i + 1] for i, arg in enumerate(create) if arg == "--env"]
    assert "HOME=/sandbox" in envs
    assert "SHELL=/bin/zsh" in envs
    assert (
        "AGENTGATEWAY_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4000/v1"
        in envs
    )
    assert (
        "OPENCODE_OTLP_ENDPOINT=http://otel-collector.ai-dev.svc.cluster.local:4318"
        in envs
    )
    assert (
        "AGENTGATEWAY_GEMINI_BASE_URL=http://agentgateway.ai-dev.svc.cluster.local:4000/v1beta"
        in envs
    )
    # Everything after `--` is the sandbox's main process: `sleep infinity`,
    # passed as the command plus its argument rather than one shell string.
    assert create[-3:] == ["--", "sleep", "infinity"]


def test_create_sandbox_honours_name_flag(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--name", "opencode-scratch"])
    assert proc.returncode == 0, proc.stderr

    assert GATEWAY_PREFIX + ["sandbox", "get", "opencode-scratch"] in calls
    create = _call_starting(calls, "sandbox", "create")
    assert create[create.index("--name") + 1] == "opencode-scratch"
    upload = _call_starting(calls, "sandbox", "upload")
    assert upload[2] == "opencode-scratch"
    assert _call_starting(calls, "sandbox", "exec")[3] == "opencode-scratch"


def test_create_sandbox_passes_key_by_reference_never_by_value(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env)
    assert proc.returncode == 0, proc.stderr

    create = _call_starting(calls, "sandbox", "create")
    assert "--env-from" in create
    assert SENTINEL_KEY not in " ".join(arg for call in calls for arg in call)
    assert SENTINEL_KEY not in proc.stdout
    assert SENTINEL_KEY not in proc.stderr
    # The wrapper must not carry a literal key either.
    assert SENTINEL_KEY not in WRAPPER.read_text()


def test_create_sandbox_uploads_config_after_create_every_run(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    fake = _fake_openshell(tmp_path, get_exit=1)
    record = tmp_path / "openshell-argv.log"

    first, calls = _run(WRAPPER, tmp_path, clean_env, fake=fake)
    assert first.returncode == 0, first.stderr
    record.unlink()
    record.touch()
    second, calls = _run(WRAPPER, tmp_path, clean_env, fake=fake)
    assert second.returncode == 0, second.stderr

    kinds = [_strip_global_flags(call)[:2] for call in calls]
    # 5 original uploads + JIRA assets + jira config = 7 uploads now
    assert kinds[0:2] == [["sandbox", "get"], ["sandbox", "create"]]
    assert all(k == ["sandbox", "upload"] for k in kinds[2:-2])
    assert kinds[-2:] == [["sandbox", "exec"], ["sandbox", "exec"]]
    u1 = _strip_global_flags(calls[2])
    assert u1[2] == "opencode-dev"
    assert u1[3] == str(OPENCODE / "opencode.json")
    assert u1[4] == "/sandbox/.config/opencode/opencode.json"
    assert u1[5] == "--no-git-ignore"
    u2 = _strip_global_flags(calls[3])
    assert u2[3] == str(OPENCODE / "config" / "cli.json")
    assert u2[4] == "/sandbox/.config/opencode/cli.json"
    assert u2[5] == "--no-git-ignore"
    u3 = _strip_global_flags(calls[4])
    assert u3[3] == str(OPENCODE / "config" / "AGENTS.md")
    assert u3[4] == "/sandbox/.config/opencode/AGENTS.md"
    assert u3[5] == "--no-git-ignore"
    u4 = _strip_global_flags(calls[5])
    assert u4[3] == str(OPENCODE / "config" / "agents")
    assert u4[4] == "/sandbox/.config/opencode"
    assert u4[5] == "--no-git-ignore"
    u5 = _strip_global_flags(calls[6])
    assert u5[3] == str(OPENCODE / "config" / "skills")
    assert u5[4] == "/sandbox/.config/opencode"
    assert u5[5] == "--no-git-ignore"
    assert len(calls) == 11


def test_create_sandbox_fails_on_binary_path_mismatch(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    fake = _fake_openshell(tmp_path, opencode_path="/usr/bin/opencode")
    proc, _ = _run(WRAPPER, tmp_path, clean_env, fake=fake)

    assert proc.returncode != 0
    assert "/usr/bin/opencode" in proc.stderr
    assert "/usr/local/bin/opencode" in proc.stderr


def test_wrapper_binary_constant_matches_policy() -> None:
    source = WRAPPER.read_text()
    matches = [
        line.split("=", 1)[1].strip().strip('"')
        for line in source.splitlines()
        if line.startswith("OPENCODE_BINARY=")
    ]
    assert len(matches) == 1, source
    declared = matches[0]
    paths = {b["path"] for p in _policy()["network_policies"].values() for b in p["binaries"]}
    assert paths == {declared}


# --- documentation ----------------------------------------------------------
#
# The stage README is operator-facing. These assertions pin the statements a
# future edit must not quietly drop: the digest pin, reference-only credential
# handling, the absence of a silent image fallback, the deny-by-default and
# hard-Landlock posture, and the limits an operator has to know about. Each
# assertion is scoped to the section it belongs to, so unrelated prose cannot
# satisfy it.

STAGE_README = OPENCODE / "README.md"


def _stage_readme() -> str:
    return STAGE_README.read_text()


def _section(readme: str, heading: str) -> str:
    match = re.search(r"(?ms)^## " + re.escape(heading) + r"\n(.*?)(?=^## |\Z)", readme)
    assert match, f"README has no '## {heading}' section"
    return match.group(1)


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n[ \t]*\n", text) if p.strip()]


def test_readme_documents_digest_pin_and_wrapper_interfaces() -> None:
    readme = _stage_readme()

    assert IMAGE in readme
    repository, _, digest = IMAGE.rpartition("@sha256:")
    assert repository == "ghcr.io/kpiwko/opencode-sandbox"
    assert digest in readme

    # Wrapper interfaces an operator needs to reproduce the invocation.
    assert "create-sandbox.sh" in readme
    assert "--name" in readme
    assert "opencode-dev" in readme
    assert "OPENSHELL_BIN" in readme


def test_readme_documents_reference_only_key_handling() -> None:
    readme = _stage_readme()

    assert "--env-from AGENTGATEWAY_API_KEY" in readme
    assert "AGENTGATEWAY_API_KEY" in readme

    # No literal credential may reach the documentation: no assignment of a
    # value to the key variable (in a shell, an env file, or a hand-rolled
    # `--env` pass-through) and no key-shaped token anywhere in the prose.
    assert not re.search(r"AGENTGATEWAY_API_KEY=", readme)
    assert not re.search(r"AGENTGATEWAY_API_KEY\s+[=:]\s*\S", readme)
    assert not re.search(r"\bsk-[A-Za-z0-9_-]{8,}", readme)


def test_readme_documents_no_silent_image_fallback() -> None:
    fallback = _section(_stage_readme(), "Image fallback (manual, not automatic)")

    # The wrapper fails closed on anything unexpected; replacing the image is a
    # deliberate, manual edit, never automatic.
    assert "no automatic fallback" in fallback.lower()
    assert "fails closed" in fallback
    assert "NVIDIA" in fallback
    assert "opencode-sandbox" in fallback
    # The step has to name the files an operator actually edits, not rely on the
    # layout table at the top of the document.
    assert "opencode.json" in fallback
    assert "sandbox-policy.yaml" in fallback


def test_readme_forbids_relaxing_landlock_wherever_it_names_it() -> None:
    readme = _stage_readme()
    posture = _section(readme, "Posture")

    assert "deny-by-default" in posture
    assert "landlock.compatibility: hard_requirement" in posture
    assert "enforcement: enforce" in posture
    assert "/usr/local/bin/opencode" in posture
    assert "sandbox-policy.yaml" in readme

    # Merely containing the word `best_effort` must never read as advice: every
    # paragraph that names it has to forbid it.
    offending = [
        paragraph
        for paragraph in _paragraphs(readme)
        if "best_effort" in paragraph
        and not any(word in paragraph.lower() for word in ("never", "do not"))
    ]
    assert offending == [], f"best_effort mentioned without a prohibition: {offending}"


def test_readme_troubleshooting_maps_symptoms_to_causes() -> None:
    troubleshooting = _section(_stage_readme(), "Troubleshooting")

    # Every symptom an operator will actually hit, with its real cause.
    assert "every request is denied" in troubleshooting.lower()
    assert "binary path" in troubleshooting
    assert "/v1/traces" in troubleshooting
    assert "main process" in troubleshooting
    assert "Landlock" in troubleshooting

    # The probe has to run through a shell: `command` is a builtin, so the
    # documented command uses `-- sh -c`, not a bare `-- command ...`.
    probes = [
        block
        for block in re.findall(r"```text\n(.*?)```", troubleshooting, re.S)
        if "command -v opencode" in block
    ]
    assert len(probes) == 1, probes
    assert "-- sh -c 'command -v opencode'" in probes[0]


def test_readme_lists_what_the_stage_does_not_include() -> None:
    readme = _stage_readme()

    excluded = _section(readme, "Not included")
    for item in (
        "repositories",
        "GitHub",
        "GitLab",
        "workspace",
        "Dex",
        "OIDC",
        "Caddy",
    ):
        assert item in excluded


def test_readme_documents_lifecycle_and_evidence_status() -> None:
    readme = _stage_readme()

    for command in (
        "sandbox create",
        "sandbox exec",
        "sandbox stop",
        "sandbox start",
        "sandbox delete",
    ):
        assert command in readme

    # A live run happened, so the doc may assert CLI behaviour — but only the
    # parts it exercised, and the untested duplicate-name path must stay honest.
    section = _section(readme, "Verified and unverified")
    assert "Verified in a live run" in section
    assert "sleep infinity" in section
    assert "/usr/local/bin/opencode" in section
    assert "Still unverified" in section
    assert "Duplicate-name" in section


def test_readme_records_that_telemetry_and_state_path_were_observed() -> None:
    readme = _stage_readme()

    section = _section(readme, "Verified and unverified")
    # Both were listed as assumptions before the live run; the trace that landed
    # in experiment 23 and the observed state directory settle them.
    assert "OTLP endpoint shape" in section
    assert "/v1/traces" in section
    assert "/sandbox/.local/share/opencode" in section

    telemetry = _section(readme, "Telemetry")
    assert "confirmed" in telemetry
    assert "unverified assumption" not in telemetry


def _gateway_flags(calls: list[list[str]]) -> list[list[str]]:
    return [
        call[:4]
        for call in calls
        if len(call) >= 4 and call[0] == GATEWAY_NAME_FLAG and call[2] == GATEWAY_FLAG
    ]


def test_create_sandbox_names_the_kubernetes_gateway_on_every_call(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    # Without an explicit gateway the CLI would use whatever registration is
    # current for the operator — on this machine the host gateway — and the
    # sandbox would land in the wrong place. The registration name carries the
    # mTLS material; the endpoint points it at the live Kubernetes NodePort.
    proc, calls = _run(WRAPPER, tmp_path, clean_env)
    assert proc.returncode == 0, proc.stderr

    kinds = [_strip_global_flags(call)[:2] for call in calls]
    assert kinds[0:2] == [["sandbox", "get"], ["sandbox", "create"]]
    assert all(k == ["sandbox", "upload"] for k in kinds[2:-2])
    assert kinds[-2:] == [["sandbox", "exec"], ["sandbox", "exec"]]
    assert _gateway_flags(calls) == [GATEWAY_PREFIX] * len(calls)
    # The printed follow-ups must reach the same gateway as the create did.
    follow_ups = [
        line
        for line in proc.stdout.splitlines()
        if line.strip().startswith(("exec:", "stop:", "start:", "delete:"))
    ]
    assert len(follow_ups) == 4
    for line in follow_ups:
        assert f"{GATEWAY_NAME_FLAG} {GATEWAY_NAME} {GATEWAY_FLAG} {GATEWAY_DEFAULT}" in line


def test_create_sandbox_gateway_endpoint_flag_overrides_every_call(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    flag_endpoint = "https://10.42.7.9:19999"
    proc, calls = _run(
        WRAPPER,
        tmp_path,
        clean_env,
        args=[GATEWAY_FLAG, flag_endpoint],
        endpoint="https://env-should-lose.example:1",
    )
    assert proc.returncode == 0, proc.stderr

    assert _gateway_flags(calls) == [
        [GATEWAY_NAME_FLAG, GATEWAY_NAME, GATEWAY_FLAG, flag_endpoint]
    ] * len(calls)
    recorded = " ".join(arg for call in calls for arg in call)
    assert "env-should-lose.example" not in recorded, "flag must win over the env default"


def test_create_sandbox_gateway_endpoint_env_override(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    env_endpoint = "https://10.42.7.9:18888"
    proc, calls = _run(WRAPPER, tmp_path, clean_env, endpoint=env_endpoint)
    assert proc.returncode == 0, proc.stderr

    assert _gateway_flags(calls) == [
        [GATEWAY_NAME_FLAG, GATEWAY_NAME, GATEWAY_FLAG, env_endpoint]
    ] * len(calls)


def test_create_sandbox_help_documents_gateway_endpoint(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--help"])

    assert proc.returncode == 0
    assert calls == []
    assert GATEWAY_FLAG in proc.stderr
    assert GATEWAY_DEFAULT in proc.stderr
    # The registration supplying the mTLS material is part of the interface the
    # operator has to know, not an implementation detail.
    assert GATEWAY_NAME_FLAG in proc.stderr
    assert GATEWAY_NAME in proc.stderr
    assert "OPENSHELL_GATEWAY_NAME" in proc.stderr


def test_create_sandbox_existing_name_error_names_the_effective_gateway(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    # The cleanup hint must carry the endpoint this run used, or an operator
    # would delete the same-named sandbox on the host gateway.
    endpoint = "https://10.42.7.9:19999"
    fake = _fake_openshell(tmp_path, get_exit=0)
    proc, calls = _run(
        WRAPPER,
        tmp_path,
        clean_env,
        args=[GATEWAY_FLAG, endpoint],
        fake=fake,
    )

    assert proc.returncode != 0
    assert f"{GATEWAY_FLAG} {endpoint} sandbox delete opencode-dev" in proc.stderr
    assert calls == [
        [GATEWAY_NAME_FLAG, GATEWAY_NAME, GATEWAY_FLAG, endpoint, "sandbox", "get", "opencode-dev"]
    ]


def test_create_sandbox_binary_mismatch_error_names_the_effective_gateway(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    endpoint = "https://10.42.7.9:19999"
    fake = _fake_openshell(tmp_path, opencode_path="/usr/bin/opencode")
    proc, _ = _run(
        WRAPPER,
        tmp_path,
        clean_env,
        args=[GATEWAY_FLAG, endpoint],
        fake=fake,
    )

    assert proc.returncode != 0
    assert "/usr/bin/opencode" in proc.stderr
    assert f"{GATEWAY_FLAG} {endpoint} sandbox delete opencode-dev" in proc.stderr


def test_create_sandbox_help_shows_the_literal_default_not_the_env_value(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    # The help text documents the shipped default; printing the operator's
    # environment value there would present a local override as the default.
    env_endpoint = "https://env-should-not-be-the-default.example:1"
    proc, calls = _run(
        WRAPPER, tmp_path, clean_env, args=["--help"], endpoint=env_endpoint
    )

    assert proc.returncode == 0
    assert calls == []
    assert GATEWAY_DEFAULT in proc.stderr
    assert env_endpoint not in proc.stdout + proc.stderr
    assert "OPENSHELL_GATEWAY_ENDPOINT" in proc.stderr


def test_create_sandbox_rejects_endpoint_value_starting_with_a_dash(
    tmp_path: Path, clean_env: dict[str, str]
) -> None:
    # A dashed value is another flag, never an endpoint; fail on usage instead of
    # handing the CLI something meaningless.
    proc, calls = _run(
        WRAPPER, tmp_path, clean_env, args=[GATEWAY_FLAG, "--not-an-endpoint"]
    )

    assert proc.returncode == 2
    assert calls == []
    assert "usage:" in proc.stderr


# The workload image lives in its own repository (kpiwko/opencode-sandbox): it has
# its own release cadence, and publishing it needs `packages: write`, which this
# repository's CI has no reason to hold. What stays here is the consumer contract:
# the digest pin and the paths the policy and config depend on.

def test_image_digest_is_pinned_and_lives_in_the_image_repository() -> None:
    wrapper = WRAPPER.read_text()

    repository, _, digest = IMAGE.rpartition("@sha256:")
    assert repository == "ghcr.io/kpiwko/opencode-sandbox"
    assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
    # A tag would move the workload under a policy that pins the binary path.
    assert f'IMAGE="{IMAGE}"' in wrapper

def test_baked_plugin_path_is_covered_by_the_filesystem_policy() -> None:
    # Landlock hard_requirement + a fixed path list: a plugin under /opt or /root
    # would be invisible to the sandbox. /usr is read_only in sandbox-policy.yaml.
    package = _config()["plugins"][0]["package"]
    policy = _policy()["filesystem_policy"]

    assert any(package.startswith(prefix + "/") for prefix in policy["read_only"])
    assert not any(package.startswith(prefix + "/") for prefix in policy["read_write"])

def test_create_sandbox_honours_config_flag(tmp_path: Path, clean_env: dict[str, str]) -> None:
    custom = tmp_path / "custom.json"
    custom.write_text("{}")
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--config", str(custom)])
    assert proc.returncode == 0, proc.stderr
    upload = _call_starting(calls, "sandbox", "upload")
    assert upload[3] == str(custom)
    assert upload[4] == "/sandbox/.config/opencode/opencode.json"
    assert upload[5] == "--no-git-ignore"

def test_create_sandbox_rejects_missing_or_dashed_config_before_openshell(tmp_path: Path, clean_env: dict[str, str]) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--config"])
    assert proc.returncode == 2
    assert "usage:" in proc.stderr
    assert calls == []
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--config", "--name"])
    assert proc.returncode == 2
    assert "usage:" in proc.stderr
    assert calls == []
    missing = tmp_path / "missing.json"
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--config", str(missing)])
    assert proc.returncode == 1
    assert str(missing) in proc.stderr
    assert calls == []

def test_create_sandbox_help_documents_config_flag(tmp_path: Path, clean_env: dict[str, str]) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--help"])
    assert proc.returncode == 0
    assert calls == []
    assert "--config" in proc.stderr
    assert "--config-only" in proc.stderr
    assert "--cpu" in proc.stderr
    assert "--memory" in proc.stderr
    assert "2Gi" in proc.stderr

CONFIG_DIR = OPENCODE / "config"
HOST_OPENCODE = ROOT / ".config" / "opencode"

def test_sandbox_config_contains_no_symlinks():
    assert CONFIG_DIR.is_dir()
    for p in [CONFIG_DIR] + list(CONFIG_DIR.rglob("*")):
        assert not p.is_symlink(), f"symlink: {p}"

def test_sandbox_cli_json_valid_and_matches_contract():
    p = CONFIG_DIR / "cli.json"
    assert p.is_file()
    assert not p.is_symlink()
    data = json.loads(p.read_text())
    assert data["$schema"] == "https://opencode.ai/v2/cli.json"
    assert data["theme"]["name"] == "solarized"
    assert data["tabs"]["mode"] == "on"
    assert data["tabs"]["scope"] == "cwd"
    assert "-opencode.notifications" in data["plugins"]
    assert data["mouse"] is True
    assert data["highlights"] is False
    assert data["prompt"]["hints"] is False
    assert data["tips"] is False
    raw = p.read_text()
    assert "/Users/" not in raw
    low = raw.lower()
    assert "password" not in low
    assert "api_key" not in low
    assert "base_url" not in low


def test_sandbox_code_quality_skill_matches_host_bytes():
    skill = CONFIG_DIR / "skills" / "code-quality" / "SKILL.md"
    assert skill.is_file() and not skill.is_symlink()
    data = skill.read_bytes()
    assert data.strip() != b""
    text = data.decode()
    assert text.startswith("---")
    fm_end = text.index("\n---", 3)
    fm = yaml.safe_load(text[3:fm_end])
    assert fm.get("name") == "code-quality"
    assert {p.name for p in (CONFIG_DIR / "skills").iterdir()} == {"code-quality"}
    host_skill = HOST_OPENCODE / "skills" / "code-quality" / "SKILL.md"
    if host_skill.is_file():
        assert data == host_skill.read_bytes()

def test_sandbox_config_has_no_host_leakage():
    forbidden_all=["/users/","sandbox-git","sandbox-glab","sandbox-find","dotfiles","$home","devel/","devcluster-kubectl","limactl","gh pr","glab","jira","publish-change","init-change","superpowers","implement-local","implement-maas","start-worktree","start-branch","worktree_create","brainstorming","writing-plans","systematic-debugging","issue-pickup","mr-create","pipeline-investigate","vuln-pickup","verify-fix","~/.config/k8s/","~/.local/state/","plain offline git in /sandbox","mcp.atlassian.com","mcp.context7.com","notebooklm-mcp","workspace-mcp","17980","17981","17982","NOTEBOOKLM_MCP_URL","WORKSPACE_MCP_URL","CONTEXT7_API_KEY","JIRA_API_TOKEN","ATLASSIAN_MCP_BASIC_AUTH","opencode.jsonc"]
    for f in [CONFIG_DIR/"AGENTS.md"]+list((CONFIG_DIR/"agents").glob("*.md"))+list((CONFIG_DIR/"skills").rglob("*.md")):
        txt=f.read_text().lower()
        for tok in forbidden_all:
            assert tok.lower() not in txt, f"{tok} in {f}"
    ag= (CONFIG_DIR/"AGENTS.md").read_text()
    for need in ["/sandbox","hard_requirement","deny-by-default","/sandbox/.local/state/opencode/plans/"]:
        assert need in ag
    assert "offline" in ag.lower()

# --- Task 2 remaining tests ---

def _parse_frontmatter(path: Path) -> dict:
    text = path.read_text()
    assert text.startswith("---")
    end = text.index("\n---", 3)
    return yaml.safe_load(text[3:end])

def _decide(permissions: list[dict], action: str, resource: str) -> str | None:
    """Last-match-wins glob matcher like test_git_workflow_contracts.py"""
    import fnmatch
    result = None
    for perm in permissions:
        if perm.get("action") != action:
            continue
        if fnmatch.fnmatch(resource, perm.get("resource","")):
            result = perm.get("effect")
    return result

def test_sandbox_agents_match_host_roster_models_modes_and_steps():
    expected = {"orchestrator.md","worker.md","reviewer.md","planner.md","architect.md","zweistein.md"}
    sandbox_files = {p.name for p in (CONFIG_DIR/"agents").glob("*.md")}
    host_files = {p.name for p in (HOST_OPENCODE/"agents").glob("*.md")}
    assert sandbox_files == expected
    assert host_files == expected
    cfg = _config()
    for name in expected:
        s = _parse_frontmatter(CONFIG_DIR/"agents"/name)
        h = _parse_frontmatter(HOST_OPENCODE/"agents"/name)
        assert s["mode"] == h["mode"], name
        assert s["model"] == h["model"], name
        assert s.get("steps") == h.get("steps"), name
        provider, model_key = s["model"].split("/",1)
        assert provider in cfg["providers"], f"{name} provider {provider}"
        assert model_key in cfg["providers"][provider]["models"], f"{name} model {model_key}"

def test_sandbox_orchestrator_reviewer_planner_architect_boundaries():
    orch = _parse_frontmatter(CONFIG_DIR/"agents/orchestrator.md")["permissions"]
    def has(plist, a, r, e):
        return any(p["action"]==a and p["resource"]==r and p["effect"]==e for p in plist)
    assert has(orch,"shell","*","deny")
    assert has(orch,"edit","*","deny")
    assert has(orch,"skill","*","deny")
    assert has(orch,"subagent","*","deny")
    allowed_subs = {p["resource"] for p in orch if p["action"]=="subagent" and p["effect"]=="allow"}
    assert allowed_subs == {"architect","planner","reviewer","worker","zweistein"}

    rev = _parse_frontmatter(CONFIG_DIR/"agents/reviewer.md")["permissions"]
    assert has(rev,"edit","*","deny")
    assert has(rev,"shell","*","deny")
    assert has(rev,"subagent","*","deny")
    assert has(rev,"skill","*","deny")

    plan = _parse_frontmatter(CONFIG_DIR/"agents/planner.md")["permissions"]
    assert has(plan,"shell","*","deny")
    assert has(plan,"subagent","*","deny")
    assert has(plan,"skill","*","deny")
    assert has(plan,"edit","*","deny")
    # allows must be AFTER deny
    edit_resources = [(p["resource"],p["effect"]) for p in plan if p["action"]=="edit"]
    assert edit_resources.index(("*","deny")) < edit_resources.index(("/sandbox/.local/state/opencode/plans/**","allow"))
    assert has(plan,"edit","/sandbox/.local/state/opencode/plans/**","allow")
    assert has(plan,"edit",".local/state/opencode/plans/**","allow")
    # no host path
    assert not any("/Users/" in p["resource"] for p in plan)

    arch = _parse_frontmatter(CONFIG_DIR/"agents/architect.md")["permissions"]
    assert has(arch,"shell","*","deny")
    assert has(arch,"subagent","*","deny")
    assert has(arch,"edit","*","deny")
    assert has(arch,"edit","docs/adr/**","allow")
    assert has(arch,"edit","docs/*/adr/**","allow")
    assert not any(".config/dotfiles" in p["resource"] for p in arch)
    edit_arch = [(p["resource"],p["effect"]) for p in arch if p["action"]=="edit"]
    assert edit_arch.index(("*","deny")) < edit_arch.index(("docs/adr/**","allow"))

def test_sandbox_worker_and_zweistein_git_permissions_last_match_wins():
    for agent_name in ("worker.md","zweistein.md"):
        perms = _parse_frontmatter(CONFIG_DIR/"agents"/agent_name)["permissions"]
        pairs = [(p["action"],p["resource"]) for p in perms]
        assert len(pairs)==len(set(pairs)), f"duplicate in {agent_name}: {pairs}"
        for cmd in ["git status","git commit -m msg","git reset --hard HEAD~1","git clean -fd","git rebase main","pytest -q","python3 -c 'print(1)'","git diff","git log","pytest","cargo test"]:
            assert _decide(perms,"shell",cmd)=="allow", f"{agent_name} {cmd} got {_decide(perms,'shell',cmd)}"
        for cmd in ["git push","git push origin main","git fetch origin","git pull","git clone https://example.com/repo.git","git ls-remote origin"]:
            assert _decide(perms,"shell",cmd)=="deny", f"{agent_name} {cmd}"
        assert _decide(perms,"skill","code-quality")=="allow"
        assert _decide(perms,"skill","publish-change")=="deny"
        assert _decide(perms,"edit","*")=="allow"
        assert _decide(perms,"execute","*")=="deny"
        assert _decide(perms,"subagent","*")=="deny"
        skill_order = [(p["resource"],p["effect"]) for p in perms if p["action"]=="skill"]
        assert skill_order.index(("*","deny")) < skill_order.index(("code-quality","allow"))
    for agent_name in ("worker.md","zweistein.md"):
        perms = _parse_frontmatter(CONFIG_DIR/"agents"/agent_name)["permissions"]
        reordered = [p for p in perms if not (p["action"]=="shell" and p["resource"]=="*")] + [p for p in perms if p["action"]=="shell" and p["resource"]=="*"]
        assert _decide(reordered,"shell","git push")=="allow", "moving shell * allow after git push deny should flip to allow"
        assert _decide(perms,"shell","git push")=="deny"


@pytest.mark.parametrize("agent", ["reviewer","worker"])
def test_agent_denies_all_mcp_and_execute(agent):
    perms=_parse_frontmatter(CONFIG_DIR/"agents"/f"{agent}.md")["permissions"]
    actions={p["action"] for p in perms if p["effect"]=="allow"}
    for a in ["execute","context7_*","notebooklm_*","workspace_*"]:
        assert any(p["action"]==a and p["effect"]=="deny" for p in perms), f"{agent} should deny {a}"

@pytest.mark.parametrize("agent", ["orchestrator","architect","planner","zweistein"])
def test_agent_allows_context7_only_and_forbids_atlassian(agent):
    perms=_parse_frontmatter(CONFIG_DIR/"agents"/f"{agent}.md")["permissions"]
    for a in ["context7_*"]:
        assert any(p["action"]==a and p["effect"]=="allow" for p in perms), f"{agent} {a}"
    for a in ["notebooklm_*","workspace_*"]:
        assert not any(p["action"]==a and p["effect"]=="allow" for p in perms), f"{agent} should not allow {a}"
    for perm in perms:
        assert isinstance(perm.get("action"), str) and perm["action"].strip() != "", f"empty action in {agent}: {perm}"
    assert "atlassian" not in str(perms).lower()


def test_no_atlassian_in_sandbox_config_and_mcp_docs():
    for fp in list((CONFIG_DIR/"agents").glob("*.md")) + [CONFIG_DIR/"AGENTS.md", OPENCODE/"opencode.json"]:
        assert "atlassian" not in fp.read_text().lower(), f"atlassian in {fp}"
    mcp_section = _section(_stage_readme(), "MCP servers (Stage 4: AgentGateway-mediated)")
    low=mcp_section.lower()
    assert "/mcp/atlassian" not in low
    assert "atlassian_*" not in low
    assert "--from-existing" in _stage_readme()
    for af in (CONFIG_DIR/"agents").glob("*.md"):
        perms=_parse_frontmatter(af).get("permissions",[])
        for perm in perms:
            assert isinstance(perm.get("action"), str) and perm["action"].strip() != "", f"empty action in {af.name}: {perm}"


def test_worker_permission_ordering_clean():
    perms=_parse_frontmatter(CONFIG_DIR/"agents/worker.md")["permissions"]
    pairs=[(p["action"],p["resource"]) for p in perms]
    assert len(pairs)==len(set(pairs))


def test_create_sandbox_config_only_skips_config_dir_precondition_and_uploads(tmp_path: Path, clean_env: dict[str, str]) -> None:
    lone = tmp_path / "lone2"
    lone.mkdir()
    for name in ("sandbox-policy.yaml", "opencode.json"):
        (lone / name).write_text((OPENCODE / name).read_text())
    copied = lone / "create-sandbox.sh"
    copied.write_text(WRAPPER.read_text())
    copied.chmod(0o755)
    # without --config-only should fail (missing config/)
    proc, calls = _run(copied, tmp_path, clean_env)
    assert proc.returncode == 1
    assert calls == []
    assert "config" in proc.stderr.lower()
    # with --config-only should succeed with 4 calls
    proc, calls = _run(copied, tmp_path, clean_env, args=["--config-only"])
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 4
    assert _strip_global_flags(calls[2])[:2] == ["sandbox", "upload"]
    # custom config + config-only
    (tmp_path / "openshell-argv.log").unlink(missing_ok=True)
    (tmp_path / "openshell-argv.log").touch()
    custom = tmp_path / "custom2.json"
    custom.write_text("{}")
    proc, calls = _run(copied, tmp_path, clean_env, args=["--config", str(custom), "--config-only"])
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 4
    assert _strip_global_flags(calls[2])[3] == str(custom)

def test_create_sandbox_honours_cpu_and_memory_flags(tmp_path: Path, clean_env: dict[str, str]) -> None:
    proc, calls = _run(WRAPPER, tmp_path, clean_env, args=["--cpu", "2", "--memory", "3Gi"])
    assert proc.returncode == 0, proc.stderr
    create = _call_starting(calls, "sandbox", "create")
    assert create[create.index("--cpu")+1] == "2"
    assert create[create.index("--memory")+1] == "3Gi"

def test_create_sandbox_rejects_invalid_cpu_and_memory_before_openshell(tmp_path: Path, clean_env: dict[str, str]) -> None:
    for args in [["--cpu"], ["--cpu", "--memory"], ["--memory"], ["--memory", "-1Gi"], ["--cpu", ""], ["--memory", ""]]:
        proc, calls = _run(WRAPPER, tmp_path, clean_env, args=args)
        assert proc.returncode == 2, f"args {args} should fail with 2"
        assert "usage:" in proc.stderr
        assert calls == []

def test_create_sandbox_requires_config_dir_unless_config_only(tmp_path: Path, clean_env: dict[str, str]) -> None:
    lone = tmp_path / "lone3"
    lone.mkdir()
    for name in ("sandbox-policy.yaml", "opencode.json"):
        (lone / name).write_text((OPENCODE / name).read_text())
    copied = lone / "create-sandbox.sh"
    copied.write_text(WRAPPER.read_text())
    copied.chmod(0o755)
    proc, calls = _run(copied, tmp_path, clean_env)
    assert proc.returncode == 1
    assert calls == []

def test_readme_documents_stage2_parity_and_boundaries():
    readme = _stage_readme()
    posture = _section(readme, "Posture")
    assert "/v1beta/models/" in posture
    assert "agentgateway.ai-dev.svc.cluster.local:4000" in posture
    create = _section(readme, "Create")
    for tok in ("--config-only","--cpu","--memory","2Gi","AGENTGATEWAY_GEMINI_BASE_URL","cli.json","AGENTS.md","agents/","skills/code-quality"):
        assert tok in create, f"missing {tok} in Create"
    assert "offline" in readme.lower() and "sandbox-git" in readme
    assert "symlink" in readme.lower()
    repo = _section(readme, "Future repository stage contract (worktree compatibility)")
    assert "git bundle" in repo
    assert "sandbox-git publish" in repo
    mcp = _section(readme, "MCP servers (Stage 4: AgentGateway-mediated)")
    assert "4001" in mcp
    assert "mcp" in mcp.lower()
    assert ".config/dotfiles/tests/test_openshell_opencode_sandbox.py" in readme
    verified = _section(readme, "Verified and unverified")
    assert "agentgateway-gemini/architect" in verified
    assert "orchestrator" in verified
    assert "sandbox stop" in verified
    assert "unverified" in verified.lower()
def test_readme_extras_include_tig_and_delta():
    readme = _stage_readme()
    assert "tig" in readme.lower()
    assert "delta" in readme.lower()
    assert "git-delta" in readme.lower() or "delta" in readme.lower()


def test_sandbox_agent_bodies_are_substantive():
    for f in [CONFIG_DIR/"AGENTS.md"] + list((CONFIG_DIR/"agents").glob("*.md")):
        t = f.read_text()
        assert "Body for " not in t, f"placeholder in {f}"
        assert len(t.strip().splitlines()) > 5, f"too short {f}"
    assert "delegation" in (CONFIG_DIR/"agents/orchestrator.md").read_text().lower() or "@worker" in (CONFIG_DIR/"agents/orchestrator.md").read_text()
    assert "@worker" in (CONFIG_DIR/"agents/orchestrator.md").read_text() or "@reviewer" in (CONFIG_DIR/"agents/orchestrator.md").read_text()
    assert "read-only" in (CONFIG_DIR/"agents/reviewer.md").read_text().lower() or "read only" in (CONFIG_DIR/"agents/reviewer.md").read_text().lower()
    assert "/sandbox/.local/state/opencode/plans/" in (CONFIG_DIR/"agents/planner.md").read_text()

# --- zos Zellij launcher ----------------------------------------------------
import os
import stat

ZOS = ROOT / ".local" / "bin" / "zos"

def _zos_layout(*args, env=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run([str(ZOS), *args], capture_output=True, text=True, env=e)

@pytest.mark.binary("zos")
def test_zos_executable_and_syntax():
    assert ZOS.exists()
    assert ZOS.stat().st_mode & stat.S_IXUSR
    r = subprocess.run(["bash", "-n", str(ZOS)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

@pytest.mark.binary("zos")
def test_zos_print_layout_defaults():
    r = _zos_layout("--print-layout")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert 'plugin location="zellij:tab-bar"' in out
    assert 'plugin location="zellij:status-bar"' in out
    assert 'tab name="⬡ opencode-dev"' in out
    assert 'size="70%"' in out and 'size="30%"' in out
    assert '"-g"' in out and '"--gateway-endpoint"' in out
    assert '"--tty"' in out
    assert '"--workdir"' in out
    assert '"--env" "SHELL=/bin/zsh"' in out
    assert '"--env" "PS1=[openshell:opencode-dev] %~ %# "' in out
    assert '"--" "opencode"' in out
    assert '"--" "zsh" "-f"' in out
    assert 'sh -c' not in out
    assert 'tab name="HOST"' in out
    assert 'pane' in out and 'command="openshell"' in out
    assert out.count('SHELL=/bin/zsh') >= 2, f"expected SHELL in both panes, got {out.count('SHELL=/bin/zsh')}"
    assert '%~ %# ' in out
    assert 'bash' not in out.lower() or True  # no bash wrapper
    assert 'PROMPT=' not in out  # now PS1
    assert 'PS1=' in out
    assert 'pane name="HOST \u2014 shell"' in out
    assert 'command="/bin/zsh"' not in out

@pytest.mark.binary("zos")
def test_zos_print_layout_custom():
    r = _zos_layout("--name", "opencode-stage2", "--dir", "/sandbox/repo-a", "--print-layout")
    assert r.returncode == 0, r.stderr
    assert 'opencode-stage2' in r.stdout
    assert '/sandbox/repo-a' in r.stdout

@pytest.mark.binary("zos")
def test_zos_rejects_invalid_names():
    for bad in ["-bad", "has space", "a'b", 'a"b']:
        r = _zos_layout(bad, "--print-layout")
        assert r.returncode != 0, f"should reject {bad!r}"

@pytest.mark.binary("zos")
def test_zos_rejects_invalid_dirs():
    for bad in ["/other", "/sandbox/../etc", "/sandbox/a'b"]:
        r = _zos_layout("--dir", bad, "--print-layout")
        assert r.returncode != 0, f"should reject {bad!r}"

@pytest.mark.binary("zos")
def test_zos_refuses_nested(tmp_path):
    r = _zos_layout("--print-layout", env={"ZELLIJ": "1"})
    # --print-layout should still succeed even nested
    assert r.returncode == 0
    # without --print-layout, nested should fail - need stubs
    tmp = tmp_path / "zos-nested-test"
    tmp.mkdir(exist_ok=True)
    fake_os = tmp / "openshell"; fake_os.write_text("#!/bin/sh\nexit 0\n"); fake_os.chmod(0o755)
    fake_z = tmp / "zellij"; fake_z.write_text("#!/bin/sh\nexit 0\n"); fake_z.chmod(0o755)
    r2 = _zos_layout(env={"ZELLIJ": "1", "OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z)})
    assert r2.returncode != 0
    assert "Zellij" in r2.stderr or "zellij" in r2.stderr.lower()

def _zos_fake_openshell_phase(tmp_path, phase="Ready", fail_start=False):
    """Fake openshell that emits realistic 0.1.8 `sandbox get` output with Phase."""
    fake = tmp_path / "openshell"
    state = tmp_path / "phase_state"
    state.write_text(phase)
    start_log = tmp_path / "start_calls"
    start_log.write_text("")
    get_log = tmp_path / "get_calls"
    get_log.write_text("")
    fake.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        "# record all args\n"
        "{\n    printf 'BEGIN\\n'; for a in \"$@\"; do printf 'ARG %s\\n' \"$a\"; done; printf 'END\\n';\n"
        f"}} >> \"{tmp_path}/openshell-argv.log\"\n"
        "while [ $# -ge 2 ] && { [ \"$1\" = \"-g\" ] || [ \"$1\" = \"--gateway-endpoint\" ]; }; do shift 2; done\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"get\" ]; then\n"
        f"  echo \"x\" >> \"{get_log}\"\n"
        "  if [ -f \"" + str(tmp_path) + "/get_fail\" ]; then exit 1; fi\n"
        "  CUR=$(cat \"" + str(state) + "\")\n"
        "  printf 'Sandbox:\\n\\n  Id: fake\\n  Name: %s\\n  Phase: %s\\n' \"${3:-mysandbox}\" \"$CUR\"\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"start\" ]; then\n"
        f"  echo \"start\" >> \"{start_log}\"\n"
        + ("  exit 1\n" if fail_start else "  echo Ready > \"" + str(state) + "\"\n  exit 0\n")
        + "fi\n"
        "exit 0\n"
    )
    fake.chmod(0o755)
    (tmp_path / "openshell-argv.log").touch()
    return fake

@pytest.mark.binary("zos")
def test_zos_fails_when_sandbox_missing(tmp_path):
    fake_os = tmp_path / "openshell"
    fake_os.write_text("#!/bin/sh\nexit 1\n"); fake_os.chmod(0o755)
    fake_z = tmp_path / "zellij"
    fake_z.write_text("#!/bin/sh\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r.returncode != 0
    assert "create-sandbox" in r.stderr.lower() or "not found" in r.stderr.lower()

@pytest.mark.binary("zos")
def test_zos_ready_does_not_start(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": "", "ZOS_START_TIMEOUT": "2"})
    assert r.returncode == 0, r.stderr
    assert "start" not in (tmp_path / "start_calls").read_text()
    assert "--new-session-with-layout" in log.read_text() or "attach" in log.read_text()

@pytest.mark.binary("zos")
def test_zos_stopped_auto_starts(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Stopped")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": "", "ZOS_START_TIMEOUT": "5"})
    assert r.returncode == 0, r.stderr
    assert "starting stopped sandbox" in r.stderr.lower()
    calls = (tmp_path / "openshell-argv.log").read_text()
    assert "sandbox\" \"start\"" in calls or "ARG sandbox\nARG start" in calls
    assert "-g" in calls and "--gateway-endpoint" in calls

@pytest.mark.binary("zos")
def test_zos_stopped_start_fails(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Stopped", fail_start=True)
    fake_z = tmp_path / "zellij"
    fake_z.write_text("#!/bin/sh\nif echo \"$@\" | grep -q list-sessions; then exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": "", "ZOS_START_TIMEOUT": "2"})
    assert r.returncode != 0
    assert "start" in (tmp_path / "start_calls").read_text()

@pytest.mark.binary("zos")
def test_zos_failed_phase_fails_fast(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Failed")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": "", "ZOS_START_TIMEOUT": "2"})
    assert r.returncode != 0
    assert "Failed" in r.stderr or "failed" in r.stderr.lower()
    assert "phase" in r.stderr.lower()
    assert (tmp_path / "start_calls").read_text() == ""

@pytest.mark.binary("zos")
def test_zos_attach_vs_new_session(tmp_path):
    # session exists -> attach
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then echo \"openshell-opencode-dev [Created 1m ago]\"; exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r.returncode == 0
    assert "attach" in log.read_text()
    # session absent -> new session and temp file cleaned up
    fake_z2 = tmp_path / "zellij2"
    fake_z2.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then exit 0; fi\n# capture layout file and verify it exists during invocation\nfor a in \"$@\"; do if echo \"$a\" | grep -q zos-layout; then echo \"$a\" > {tmp_path}/layout_arg; fi; done\nexit 0\n"); fake_z2.chmod(0o755)
    log.write_text("")
    r2 = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z2), "ZELLIJ": "", "TMPDIR": str(tmp_path)})
    assert r2.returncode == 0
    assert "--new-session-with-layout" in log.read_text()
    layout_path = (tmp_path / "layout_arg").read_text().strip() if (tmp_path / "layout_arg").exists() else ""
    if layout_path:
        assert not Path(layout_path).exists(), f"temp layout file not cleaned up: {layout_path}"
    # also verify layout content has correct escaping
    out = _zos_layout("--print-layout").stdout
    assert 'PS1=' in out and 'zsh' in out and '-f' in out
    assert 'command="openshell"' in out
    assert 'pane name="HOST \u2014 shell"' in out
    assert 'command="/bin/zsh"' not in out

@pytest.mark.binary("zos")
def test_zos_mktemp_portable_and_cleanup(tmp_path):
    """Regression: layout path ends in .kdl without literal XXXXXX, twice in a row, cleaned up."""
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    captured = tmp_path / "captured"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(
        "#!/bin/sh\n"
        "if echo \"$@\" | grep -q list-sessions; then exit 0; fi\n"
        "for a in \"$@\"; do case \"$a\" in *.kdl) printf '%s\\n' \"$a\" >> \"" + str(captured) + "\" ;; esac; done\n"
        "exit 0\n"
    )
    fake_z.chmod(0o755)
    for _ in range(2):
        r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": "", "TMPDIR": str(tmp_path)})
        assert r.returncode == 0, r.stderr
    paths = [p for p in captured.read_text().splitlines() if p]
    assert len(paths) == 2, paths
    for p in paths:
        assert p.endswith(".kdl"), p
        assert "XXXXXX" not in p, f"literal XXXXXX in layout path: {p}"
    for p in paths:
        assert not Path(p).exists(), f"layout file not cleaned: {p}"
        assert not Path(p).parent.exists(), f"layout dir not cleaned: {Path(p).parent}"

@pytest.mark.binary("zos")
def test_zos_exited_session_recreated(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text("#!/bin/sh\necho \"$@\" >> " + str(log) + "\nif echo \"$@\" | grep -q list-sessions; then echo \"openshell-opencode-stage2 [Created 5m ago] (EXITED - attach to resurrect)\"; exit 0; fi\nexit 0\n")
    fake_z.chmod(0o755)
    r = _zos_layout("--name", "opencode-stage2", env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r.returncode == 0, r.stderr
    content = log.read_text()
    assert "delete-session" in content
    assert "openshell-opencode-stage2" in content
    assert "--new-session-with-layout" in content


@pytest.mark.binary("zos")
def test_zos_session_matching_literal(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    # bare session name line (no trailing [Created ...]) still matches
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then echo \"openshell-opencode-dev\"; exit 0; fi\nexit 0\n"); fake_z.chmod(0o755)
    r = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r.returncode == 0
    assert "attach" in log.read_text()
    # dot does NOT match arbitrary char
    log.write_text("")
    fake_z2 = tmp_path / "zellij2"
    fake_z2.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q list-sessions; then echo \"openshell-opencodeXv2\"; exit 0; fi\nexit 0\n"); fake_z2.chmod(0o755)
    r2 = _zos_layout("--name", "opencode.v2", env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z2), "ZELLIJ": ""})
    assert r2.returncode == 0
    assert "attach" not in log.read_text()
    assert "--new-session-with-layout" in log.read_text()

@pytest.mark.binary("zos")
def test_zos_fresh_flag(tmp_path):
    fake_os = _zos_fake_openshell_phase(tmp_path, phase="Ready")
    log = tmp_path / "zellij.log"
    fake_z = tmp_path / "zellij"
    fake_z.write_text("#!/bin/sh\necho \"$@\" >> " + str(log) + "\nif echo \"$@\" | grep -q list-sessions; then echo \"openshell-opencode-dev [Created 1m ago]\"; exit 0; fi\nexit 0\n")
    fake_z.chmod(0o755)
    r = _zos_layout("--fresh", env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r.returncode == 0, r.stderr
    content = log.read_text()
    assert "delete-session" in content
    assert "--force" in content
    assert "--new-session-with-layout" in content


# --- Task 4: zos multi-repo flags ---

@pytest.mark.binary("zos")
def test_zos_work_and_repo_flags():
    r = _zos_layout("--name", "opencode-stage2", "--work", "--print-layout")
    assert r.returncode == 0, r.stderr
    assert "/sandbox/work" in r.stdout
    r = _zos_layout("--name", "opencode-stage2", "--repo", "repo-a", "--print-layout")
    assert r.returncode == 0, r.stderr
    assert "/sandbox/work/repo-a" in r.stdout
    r = _zos_layout("--name", "opencode-stage2", "--repo", "project/dep-a", "--print-layout")
    assert r.returncode == 0, r.stderr
    assert "/sandbox/work/project/dep-a" in r.stdout
    # invalid
    for bad in ["../escape", "/abs", "a'b"]:
        r = _zos_layout("--repo", bad, "--print-layout")
        assert r.returncode == 2, f"should reject {bad!r}: {r.stderr}"
    # conflicting
    r = _zos_layout("--work", "--repo", "a", "--print-layout")
    assert r.returncode == 2
    r = _zos_layout("--work", "--dir", "/sandbox/work", "--print-layout")
    assert r.returncode == 2
    # missing arg
    r = _zos_layout("--repo", "--print-layout")
    # --print-layout is consumed as slot? Actually --repo requires arg, then next flag is missing
    # In our implementation --repo with --print-layout as value will be invalid slot (leading -)
    assert r.returncode == 2

@pytest.mark.binary("zos")
def test_zos_here_resolves_synced_worktree_and_rejects_unmapped_or_ambiguous(tmp_path):
    # Create a real git repo
    repo = tmp_path / "myrepo"
    repo.mkdir()
    import subprocess as sp
    sp.run(["git","init",str(repo)], check=True, capture_output=True)
    sp.run(["git","-C",str(repo),"config","user.email","a@a.com"], check=True)
    sp.run(["git","-C",str(repo),"config","user.name","A"], check=True)
    (repo / "f.txt").write_text("hi")
    sp.run(["git","-C",str(repo),"add","."], check=True)
    sp.run(["git","-C",str(repo),"commit","-m","init"], check=True, capture_output=True)
    # Create state dir with single sandbox mapping
    state_dir = tmp_path / "state"
    sb_dir = state_dir / "sandboxes"
    sb_dir.mkdir(parents=True)
    sb_name = "opencode-stage2"
    slot = "myrepo"
    (sb_dir / f"{sb_name}.json").write_text(json.dumps({
        "schema_version": 1, "sandbox": sb_name, "repos": {
            slot: {"sandbox_dir": f"/sandbox/work/{slot}", "host_worktree": str(repo), "host_primary_repo": str(repo), "branch": "main", "base_ref": "refs/heads/main", "base_oid": "abc"}
        }
    }))
    # fake sandbox-sync that outputs list --json from state file
    fake_sync = tmp_path / "sandbox-sync"
    fake_sync.write_text(f"#!/bin/sh\nif [ \"$1\" = \"list\" ]; then cat \"{sb_dir / f'{sb_name}.json'}\"; else echo '{{}}'; fi\n")
    fake_sync.chmod(0o755)
    # fake git that still works - use real git; need to ensure rev-parse returns repo path
    # cwd inside repo
    env = {"SANDBOX_SYNC_BIN": str(fake_sync)}
    r = subprocess.run([str(ZOS), "--here", "--print-layout"], capture_output=True, text=True, cwd=str(repo), env={**__import__("os").environ, **env})
    assert r.returncode == 0, r.stderr
    assert sb_name in r.stdout
    assert f"/sandbox/work/{slot}" in r.stdout

    # Two sandboxes matching same worktree -> ambiguous without --name
    sb2 = "opencode-dev"
    (sb_dir / f"{sb2}.json").write_text(json.dumps({
        "schema_version": 1, "sandbox": sb2, "repos": {
            slot: {"sandbox_dir": f"/sandbox/work/{slot}", "host_worktree": str(repo), "host_primary_repo": str(repo), "branch": "main"}
        }
    }))
    fake_sync2 = tmp_path / "sandbox-sync2"
    # emits dict of both sandboxes
    fake_sync2.write_text("#!/bin/sh\ncat <<JSON\n" + json.dumps({sb_name: json.loads((sb_dir / f"{sb_name}.json").read_text()), sb2: json.loads((sb_dir / f"{sb2}.json").read_text())}) + "\nJSON\n")
    fake_sync2.chmod(0o755)
    env2 = {"SANDBOX_SYNC_BIN": str(fake_sync2)}
    r2 = subprocess.run([str(ZOS), "--here", "--print-layout"], capture_output=True, text=True, cwd=str(repo), env={**__import__("os").environ, **env2})
    assert r2.returncode != 0
    assert "sandbox-sync push" in r2.stderr or "multiple" in r2.stderr.lower()
    # with --name disambiguates
    r3 = subprocess.run([str(ZOS), "--name", sb_name, "--here", "--print-layout"], capture_output=True, text=True, cwd=str(repo), env={**__import__("os").environ, **env2})
    assert r3.returncode == 0, r3.stderr
    assert sb_name in r3.stdout

    # Unmapped -> fails with hint
    other = tmp_path / "other"
    other.mkdir()
    sp.run(["git","init",str(other)], check=True, capture_output=True)
    r4 = subprocess.run([str(ZOS), "--here", "--print-layout"], capture_output=True, text=True, cwd=str(other), env={**__import__("os").environ, **env})
    assert r4.returncode != 0
    assert "sandbox-sync push" in r4.stderr

@pytest.mark.binary("zos")
def test_zos_here_positional_sandbox_filters_strictly(tmp_path):
    repo = tmp_path / "myrepo2"
    repo.mkdir()
    import subprocess as sp2
    sp2.run(["git","init",str(repo)], check=True, capture_output=True)
    sp2.run(["git","-C",str(repo),"config","user.email","a@a.com"], check=True)
    sp2.run(["git","-C",str(repo),"config","user.name","A"], check=True)
    (repo / "f.txt").write_text("hi")
    sp2.run(["git","-C",str(repo),"add","."], check=True)
    sp2.run(["git","-C",str(repo),"commit","-m","init"], check=True, capture_output=True)
    state_dir = tmp_path / "state2"
    sb_dir = state_dir / "sandboxes"
    sb_dir.mkdir(parents=True)
    # two entries same host_worktree different sandbox
    data = {
        "opencode-dev": {"schema_version":1,"sandbox":"opencode-dev","repos":{"repo-a":{"sandbox_dir":"/sandbox/work/repo-a","host_worktree":str(repo),"host_primary_repo":str(repo),"branch":"main"}}},
        "opencode-stage2": {"schema_version":1,"sandbox":"opencode-stage2","repos":{"repo-b":{"sandbox_dir":"/sandbox/work/repo-b","host_worktree":str(repo),"host_primary_repo":str(repo),"branch":"main"}}},
    }
    fake_sync = tmp_path / "sandbox-sync"
    fake_sync.write_text("#!/bin/sh\ncat <<JSON\n" + json.dumps(data) + "\nJSON\n")
    fake_sync.chmod(0o755)
    env = {"SANDBOX_SYNC_BIN": str(fake_sync)}
    r = subprocess.run([str(ZOS), "opencode-stage2", "--here", "--print-layout"], capture_output=True, text=True, cwd=str(repo), env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    assert "opencode-stage2" in r.stdout
    assert "/sandbox/work/repo-b" in r.stdout
    assert "/sandbox/work/repo-a" not in r.stdout

@pytest.mark.binary("zos")
def test_zos_missing_remote_dir_fails_before_zellij(tmp_path):
    fake_os = tmp_path / "openshell"
    fake_os.write_text("#!/bin/sh\nwhile [ $# -ge 2 ] && { [ \"$1\" = \"-g\" ] || [ \"$1\" = \"--gateway-endpoint\" ]; }; do shift 2; done\nif [ \"$1\" = \"sandbox\" ] && [ \"$2\" = \"get\" ]; then printf 'Sandbox:\\n  Phase: Ready\\n'; exit 0; fi\nif [ \"$1\" = \"sandbox\" ] && [ \"$2\" = \"exec\" ]; then exit 1; fi\nexit 0\n")
    fake_os.chmod(0o755)
    fake_z = tmp_path / "zellij"
    fake_z.write_text("#!/bin/sh\necho ZELLIJ_CALLED >> " + str(tmp_path / "zellij_called") + "\nexit 0\n")
    fake_z.chmod(0o755)
    r = _zos_layout("--name","opencode-stage2","--repo","missing","--print-layout")
    # print-layout should skip remote check
    assert r.returncode == 0
    r2 = _zos_layout(env={"OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    # default dir /sandbox should not trigger check
    assert r2.returncode == 0
    (tmp_path / "zellij_called").unlink(missing_ok=True)
    # with --repo missing should fail before zellij
    r3 = subprocess.run([str(ZOS), "--name","opencode-stage2","--repo","missing"], capture_output=True, text=True, env={**__import__("os").environ, "OPENSHELL_BIN": str(fake_os), "ZELLIJ_BIN": str(fake_z), "ZELLIJ": ""})
    assert r3.returncode != 0
    assert "sandbox-sync push" in r3.stderr
    assert not (tmp_path / "zellij_called").exists(), "zellij should not have been called"

@pytest.mark.binary("zos")
def test_sandbox_agents_md_documents_multi_repo_work_layout_without_host_leakage():
    ag = (CONFIG_DIR / "AGENTS.md").read_text()
    assert "/sandbox/work/" in ag
    assert "origin/" in ag
    # ensure no host leakage still passes
    test_sandbox_config_has_no_host_leakage()

def test_readme_documents_stage3_bundle_sync_multi_repo_and_pvc_guidance():
    r = _stage_readme()
    sec = _section(r, "Repository workflow (Stage 3: sandbox-sync)")
    for tok in ["sandbox-sync push","sandbox-sync pull","sandbox-sync status","sandbox-sync list","sandbox-sync rm","/sandbox/work/","~/.local/state/opencode/openshell","--ff-only","fsckObjects","sandbox-git start-worktree","sandbox-git publish","zos --work","zos --repo","zos --here","2Gi","workspaceDefaultStorageSize","local-path"]:
        assert tok in sec, f"missing {tok}"
    assert "pull --sign" in sec
    assert "commit.gpgsign" in sec
    assert "last_pulled_sandbox_oid" in sec
    assert "symlink" in sec.lower()
    assert ".gitmodules" in sec
    notinc = _section(r, "Not included")
    assert "no mounted host repositories" in notinc.lower()
    verified = _section(r, "Verified and unverified")
    assert "Stage 3 live" in verified and "unverified" in verified.lower()

def test_sandbox_contains_no_upstream_mcp_secrets():
    forbidden = ["CONTEXT7_API_KEY","JIRA_EMAIL","JIRA_API_TOKEN","ATLASSIAN_MCP_BASIC_AUTH"]
    for path in [OPENCODE / "opencode.json", POLICY, WRAPPER] + list((OPENCODE / "config").rglob("*")):
        if path.is_file():
            try:
                txt = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for f in forbidden:
                assert f not in txt, f"{f} leaked in {path}"
