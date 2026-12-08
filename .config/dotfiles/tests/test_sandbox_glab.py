from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import BIN, run_script

SCRIPT = BIN / "sandbox-glab"

SCRUBBED_ENV_KEYS = ("GITLAB_HOST", "GITLAB_URI", "GITLAB_URL", "GL_HOST", "GLAB_DEBUG_HTTP", "GLAB_DEBUG", "DEBUG", "GLAB_CONFIG_DIR")


def parse_env_dump(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        result[k] = v
    return result


def make_stubs(stubs: Path, tmp_path: Path) -> None:
    glab_log = tmp_path / "glab.log"
    glab_env_log = tmp_path / "glab_env.log"
    glab_stdin_log = tmp_path / "glab_stdin.log"
    jq_log = tmp_path / "jq.log"
    jq_env_log = tmp_path / "jq_env.log"

    glab_stub = stubs / "glab"
    glab_stub.write_text(
        '#!/bin/sh\n'
        f'env > "{glab_env_log}"\n'
        f'printf \'%s\\n\' "$*" >> "{glab_log}"\n'
        'if [ "${GLAB_CAPTURE_STDIN:-}" = "1" ]; then\n'
        f'  cat > "{glab_stdin_log}"\n'
        'fi\n'
        'if [ -n "${GLAB_EXIT_CODE:-}" ]; then\n'
        '  printf \'%s\' "${GLAB_BODY-}"\n'
        '  exit "$GLAB_EXIT_CODE"\n'
        'fi\n'
        'if [ -z "${GLAB_BODY+x}" ]; then printf \'%s\' \'{"ok":1}\'; else printf \'%s\' "$GLAB_BODY"; fi\n'
    )
    glab_stub.chmod(0o755)

    jq_stub = stubs / "jq"
    jq_stub.write_text(
        '#!/bin/sh\n'
        f'env > "{jq_env_log}"\n'
        f'printf \'CALLED:%s\\n\' "$*" >> "{jq_log}"\n'
        'cat\n'
    )
    jq_stub.chmod(0o755)


@pytest.fixture
def glab_env(tmp_path: Path, clean_env: dict[str, str]) -> dict[str, str]:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # pre-create empty logs
    for name in ("glab.log", "jq.log", "glab_env.log", "jq_env.log", "glab_stdin.log"):
        (tmp_path / name).write_text("")
    make_stubs(stubs, tmp_path)

    env = clean_env.copy()
    env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH', '')}"
    for k in SCRUBBED_ENV_KEYS:
        env[k] = "scrub-me"
    env["GITLAB_TOKEN"] = "secret-tok"
    return env


# ---- tests ----

@pytest.mark.binary("sandbox-glab")
def test_executable():
    assert os.access(SCRIPT, os.X_OK)
    assert os.stat(SCRIPT).st_mode & 0o100 == 0o100


@pytest.mark.binary("sandbox-glab")
def test_help_variants(glab_env):
    for args in (["--help"], ["api", "--help"], ["mutate", "--help"]):
        result = run_script(SCRIPT, *args, env=glab_env)
        assert result.returncode == 0


@pytest.mark.binary("sandbox-glab")
def test_api_basic_forces_get_and_double_dash(tmp_path, glab_env):
    result = run_script(SCRIPT, "api", "projects/1", env=glab_env)
    assert result.returncode == 0
    glab_log = (tmp_path / "glab.log").read_text()
    assert "api --method GET -- projects/1" in glab_log


@pytest.mark.binary("sandbox-glab")
def test_api_query_search_graphql_forwarded_verbatim(tmp_path, glab_env):
    result = run_script(SCRIPT, "api", "projects/x/issues?per_page=100&search=graphql", env=glab_env)
    assert result.returncode == 0
    glab_log = (tmp_path / "glab.log").read_text()
    assert "api --method GET -- projects/x/issues?per_page=100&search=graphql" in glab_log


@pytest.mark.binary("sandbox-glab")
def test_api_valid_flags_and_placeholder(tmp_path, glab_env):
    result = run_script(
        SCRIPT, "api", "--paginate", "--output", "ndjson",
        "--placeholder", "target=feature/login",
        "projects/:id/repository/branches/:target",
        env=glab_env,
    )
    assert result.returncode == 0
    glab_log = (tmp_path / "glab.log").read_text()
    assert "--paginate" in glab_log
    assert "--output ndjson" in glab_log
    assert "--placeholder target=feature/login" in glab_log
    assert "--method GET" in glab_log


@pytest.mark.binary("sandbox-glab")
def test_api_jq_passes_double_dash_and_scrubs_env(tmp_path, glab_env):
    result = run_script(SCRIPT, "api", "--jq", ".a", "-r", "projects/1", env=glab_env)
    assert result.returncode == 0
    jq_log = (tmp_path / "jq.log").read_text()
    assert "CALLED:-r -- .a" in jq_log
    jq_env = parse_env_dump((tmp_path / "jq_env.log").read_text())
    assert "GITLAB_TOKEN" not in jq_env
    assert jq_env["LC_ALL"] == "C.UTF-8"
    for k in SCRUBBED_ENV_KEYS:
        assert k not in jq_env, k


@pytest.mark.binary("sandbox-glab")
def test_glab_failure_skips_jq_strictly(tmp_path, glab_env):
    glab_env["GLAB_EXIT_CODE"] = "42"
    result = run_script(SCRIPT, "api", "--jq", ".a", "projects/1", env=glab_env)
    assert result.returncode == 42
    assert (tmp_path / "jq.log").read_text() == ""


@pytest.mark.binary("sandbox-glab")
def test_env_scrubbed_all_eight_and_token_preserved_api_and_mutate(tmp_path, glab_env):
    run_script(SCRIPT, "api", "projects/1", env=glab_env)
    glab_env_log = parse_env_dump((tmp_path / "glab_env.log").read_text())
    for k in SCRUBBED_ENV_KEYS:
        assert k not in glab_env_log, k
    assert glab_env_log["GITLAB_TOKEN"] == "secret-tok"

    (tmp_path / "glab_env.log").write_text("")
    run_script(SCRIPT, "mutate", "--method", "POST", "--field", "k=v", "projects/1", env=glab_env)
    glab_env_log = parse_env_dump((tmp_path / "glab_env.log").read_text())
    for k in SCRUBBED_ENV_KEYS:
        assert k not in glab_env_log, k
    assert glab_env_log["GITLAB_TOKEN"] == "secret-tok"


@pytest.mark.parametrize("flag", [
    "-X POST", "--method DELETE", "--method=GET",
    "-f k=v", "-F k=@/etc/passwd", "--form f=@x",
    "--input body.json",
    '-H "X-HTTP-Method-Override: DELETE"',
    "--hostname evil.example", "--silent", "--unknown", "--outputfoo json",
])
@pytest.mark.binary("sandbox-glab")
def test_api_rejects_mutating_and_hints_mutate(tmp_path, glab_env, flag):
    parts = flag.split(" ", 1) if " " in flag else [flag]
    # Handle quoted value for -H
    args = []
    for p in parts:
        args.append(p)
    # For "-X POST" style, split into two args; for others single
    # Re-parse: if flag contains space and first token is a flag, split
    result = run_script(SCRIPT, "api", *args, "projects/1", env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""
    # mutating flags should mention mutate
    mutating = ("-X", "--method", "-f", "-F", "--form", "--input", "-H", "--header")
    if any(flag.startswith(m) for m in mutating):
        assert "mutate" in result.stderr.lower()


@pytest.mark.parametrize("args", [
    ("", "projects/1"),
    ("--", "projects/1"),
    ("-p", "projects/1"),
])
@pytest.mark.binary("sandbox-glab")
def test_api_rejects_f1_paginate_edge_cases_reject(tmp_path, glab_env, args):
    result = run_script(SCRIPT, "api", *args, env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""


@pytest.mark.binary("sandbox-glab")
def test_api_accepts_single_letter_endpoint_without_paginate(tmp_path, glab_env):
    result = run_script(SCRIPT, "api", "p", env=glab_env)
    assert result.returncode == 0
    log = (tmp_path / "glab.log").read_text()
    assert "--paginate" not in log
    assert "-- p" in log


@pytest.mark.parametrize("flag", ["-iXPOST", "-iX", "-ir", "-iF", "-sf"])
@pytest.mark.binary("sandbox-glab")
def test_api_rejects_bundled_short_flags(tmp_path, glab_env, flag):
    result = run_script(SCRIPT, "api", flag, "projects/1", env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""


@pytest.mark.parametrize("endpoint", [
    "graphql", "/graphql", "GraphQL", "API/GraphQL", "api/graphql",
    "%67raphql", "%2567raphql",
    "projects/../graphql", "projects/%2e%2e/admin", "projects/%252e%252e/admin",
    "https://evil.example/api", "http://localhost/x", "//evil.example/x",
])
@pytest.mark.binary("sandbox-glab")
def test_api_rejects_graphql_and_traversal_and_urls(tmp_path, glab_env, endpoint):
    result = run_script(SCRIPT, "api", endpoint, env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""


@pytest.mark.binary("sandbox-glab")
def test_api_rejects_missing_and_multiple_endpoints(tmp_path, glab_env):
    for args in ([], ["projects/1", "projects/2"]):
        (tmp_path / "glab.log").write_text("")
        result = run_script(SCRIPT, "api", *args, env=glab_env)
        assert result.returncode != 0
        assert (tmp_path / "glab.log").read_text() == ""


@pytest.mark.parametrize("args", [
    ("--placeholder", "p=graphql", ":p"),
    ("--placeholder", "p=https://evil.example/x", ":p"),
    ("--placeholder", "p=%2e%2e/admin", ":p"),
    ("--placeholder", "p=ok", "--placeholder", "pa=graphql", ":pa"),
    ("--placeholder", "p=a", "--placeholder", "p=b", "projects/:p"),
    ("--placeholder", "id=123", "projects/:id"),
])
@pytest.mark.binary("sandbox-glab")
def test_api_rejects_placeholder_smuggling_and_duplicates(tmp_path, glab_env, args):
    result = run_script(SCRIPT, "api", *args, env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""


@pytest.mark.binary("sandbox-glab")
def test_mutate_validation_and_stdin_forwarding(tmp_path, glab_env):
    # Missing --method
    result = run_script(SCRIPT, "mutate", "projects/1", env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""

    # --method GET should fail and hint api
    (tmp_path / "glab.log").write_text("")
    result = run_script(SCRIPT, "mutate", "--method", "GET", "projects/1", env=glab_env)
    assert result.returncode != 0
    assert "sandbox-glab api" in result.stderr
    assert (tmp_path / "glab.log").read_text() == ""

    # --hostname not allowed
    (tmp_path / "glab.log").write_text("")
    result = run_script(SCRIPT, "mutate", "--method", "POST", "--hostname", "evil.example", "projects/1", env=glab_env)
    assert result.returncode != 0
    assert (tmp_path / "glab.log").read_text() == ""

    # Valid POST with --input - and stdin forwarding
    glab_env["GLAB_CAPTURE_STDIN"] = "1"
    env2 = glab_env.copy()
    result = subprocess.run(
        [str(SCRIPT), "mutate", "--method", "POST", "--input", "-", "projects/1"],
        input='{"title":"hi"}',
        text=True,
        capture_output=True,
        env=env2,
    )
    assert result.returncode == 0
    assert (tmp_path / "glab_stdin.log").read_text() == '{"title":"hi"}'
