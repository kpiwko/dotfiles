"""Offline tests for the opt-in Caddy -> OpenShell mTLS integration.

These tests never touch the real Caddy installation, the cluster, or the host
service manager. Every external command is a stub or a locally generated test
certificate, and the assertions include "no secret material in output".
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import BIN, ROOT, run_script

INSTALL = BIN / "dotfiles-caddy-install"
UNINSTALL = BIN / "dotfiles-caddy-uninstall"
EXAMPLE_SITE = ROOT / ".config" / "caddy" / "sites" / "openshell.caddy.example"

pytestmark = pytest.mark.binary("dotfiles-caddy-install")

CADDYFILE = """{
\temail {$ACME_EMAIL}
}

import snippets/*.caddy
import sites/*.caddy
"""
SNIPPET = """(cloudflare_tls) {
\ttls {
\t\tdns cloudflare {$CF_API_TOKEN}
\t}
}
"""


def make_executable(path: Path, body: str) -> None:
    path.write_text(body if body.startswith("#!") else "#!/bin/sh\n" + body)
    path.chmod(0o755)


def load_installer():
    """Import dotfiles-caddy-install for function-level (non-CLI) tests.

    The script has no .py suffix, so it needs an explicit source loader.
    """
    loader = importlib.machinery.SourceFileLoader("dotfiles_caddy_install", str(INSTALL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    # dataclass() resolves Config's module through sys.modules during exec.
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def openssl_available() -> bool:
    return shutil.which("openssl") is not None


def _openssl(*args: str, cwd: Path) -> None:
    result = subprocess.run(
        ["openssl", *args], cwd=cwd, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def make_pki(directory: Path, *, san: bool = True) -> dict[str, bytes]:
    """Mint a throwaway CA plus server and client certificates."""
    directory.mkdir(parents=True, exist_ok=True)
    _openssl(
        "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
        "-subj", "/CN=test-openshell-ca",
        "-keyout", "ca.key", "-out", "ca.crt", cwd=directory,
    )
    for role in ("server", "client"):
        _openssl(
            "req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-subj", f"/CN=test-{role}",
            "-keyout", f"{role}.key", "-out", f"{role}.csr", cwd=directory,
        )
    server_ext = "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n"
    if san:
        server_ext += "subjectAltName=DNS:openshell.openshell.svc.cluster.local,DNS:openshell.openshell.svc\n"
    (directory / "server.ext").write_text(server_ext + "extendedKeyUsage=serverAuth\n")
    (directory / "client.ext").write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=clientAuth\n"
    )
    for role in ("server", "client"):
        _openssl(
            "x509", "-req", "-in", f"{role}.csr",
            "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
            "-days", "2", "-extfile", f"{role}.ext", "-out", f"{role}.crt",
            cwd=directory,
        )
    return {
        "server_ca": (directory / "ca.crt").read_bytes(),
        "server_cert": (directory / "server.crt").read_bytes(),
        "client_ca": (directory / "ca.crt").read_bytes(),
        "client_cert": (directory / "client.crt").read_bytes(),
        "client_key": (directory / "client.key").read_bytes(),
    }


def pki_env(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """Write a fake kubectl that serves base64 Secret data from a fixture."""
    pki = tmp_path / "pki"
    calls = tmp_path / "kubectl-calls.log"
    calls.write_text("")
    binary = tmp_path / "fake-devcluster-kubectl"
    make_executable(
        binary,
        """#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
with open(os.environ["OPENSHELL_FAKE_CALLS"], "a") as handle:
    handle.write(" ".join(args) + "\\n")
if os.environ.get("OPENSHELL_FAKE_KUBECTL_FAIL") == "1":
    sys.stderr.write("Error from server (Forbidden): secrets is forbidden\\n")
    raise SystemExit(1)
secret = args[2]
template = args[args.index("-o") + 1]
key = template.split('"')[1]
mapping = {
    "openshell-server-tls": {"ca.crt": "server_ca", "tls.crt": "server_cert"},
    "openshell-client-tls": {"ca.crt": "client_ca", "tls.crt": "client_cert", "tls.key": "client_key"},
}
name = mapping[secret][key]
sys.stdout.write((__import__("pathlib").Path(os.environ["OPENSHELL_FAKE_PKI"]) / (name + ".b64")).read_text())
""",
    )
    return binary, calls, {"OPENSHELL_FAKE_PKI": str(pki), "OPENSHELL_FAKE_CALLS": str(calls)}


def write_pki_fixture(pki: Path, bundle: dict[str, bytes]) -> None:
    pki.mkdir(parents=True, exist_ok=True)
    for name, data in bundle.items():
        (pki / f"{name}.b64").write_text(base64.b64encode(data).decode())


@pytest.fixture
def layout(tmp_path: Path, clean_env: dict[str, str]) -> dict[str, object]:
    src = tmp_path / "src"
    (src / "sites").mkdir(parents=True)
    (src / "snippets").mkdir()
    (src / "env").mkdir()
    (src / "Caddyfile").write_text(CADDYFILE)
    (src / "sites" / "llm.caddy").write_text("llm.example.internal {\n\treverse_proxy 127.0.0.1:9\n}\n")
    (src / "sites" / "openshell.caddy.example").write_text(EXAMPLE_SITE.read_text())
    (src / "snippets" / "cloudflare-tls.caddy").write_text(SNIPPET)
    (src / "env" / "cloudflare.env.example").write_text("CF_API_TOKEN=changeme\nACME_EMAIL=you@example.com\n")
    (src / "env" / "cloudflare.env").write_text("CF_API_TOKEN=real-token\nACME_EMAIL=test@example.net\n")
    (src / "env" / "cloudflare.env").chmod(0o600)
    (src / "caddy-start").write_text("#!/bin/sh\n")
    (src / "local.caddy.plist").write_text("plist\n")

    etc = tmp_path / "etc"
    (etc / "sites").mkdir(parents=True)
    (etc / "snippets").mkdir()
    (etc / "env").mkdir()
    (etc / "Caddyfile").write_text(CADDYFILE)
    (etc / "sites" / "llm.caddy").write_text("llm.example.internal {\n\treverse_proxy 127.0.0.1:9\n}\n")
    (etc / "snippets" / "cloudflare-tls.caddy").write_text(SNIPPET)
    (etc / "env" / "cloudflare.env").write_text("CF_API_TOKEN=real-token\nACME_EMAIL=test@example.net\n")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    role = fake_bin / "dotfiles-role"
    make_executable(role, '[ "$1" = has ] && [ "$2" = dev ] && exit 0\nexit 1\n')
    caddy_calls = tmp_path / "caddy-calls.log"
    caddy_calls.write_text("")
    reload_env = tmp_path / "caddy-reload-env.log"
    reload_env.write_text("")
    caddy = fake_bin / "caddy"
    make_executable(
        caddy,
        f'echo "$*" >> "{caddy_calls}"\n'
        '[ "$1" = version ] && echo v2.9.1\n'
        'if [ "$1" = reload ]; then\n'
        '  for arg in "$@"; do\n'
        '    if [ "$arg" = --envfile ]; then\n'
        '      echo "Error: unknown flag: --envfile" >&2\n'
        '      exit 1\n'
        '    fi\n'
        '  done\n'
        '  if [ -n "${CF_API_TOKEN:-}" ] && [ -n "${ACME_EMAIL:-}" ]; then\n'
        f'    echo present >> "{reload_env}"\n'
        '  else\n'
        f'    echo missing >> "{reload_env}"\n'
        '    echo "Error: adapting config using caddyfile: parsing caddyfile tokens for email" >&2\n'
        '    exit 1\n'
        '  fi\n'
        'fi\n'
        '[ "$1" = validate ] && [ "$CADDY_FAKE_FAIL_VALIDATE" = 1 ] && exit 1\n'
        '[ "$1" = reload ] && [ "$CADDY_FAKE_FAIL_RELOAD" = 1 ] && exit 1\n'
        'exit 0\n',
    )
    launchctl = fake_bin / "launchctl"
    make_executable(
        launchctl,
        f'echo "$*" >> "{tmp_path / "launchctl.log"}"\n'
        '[ "$1" = print ] && exit 1\n'
        '[ "$1" = bootout ] && exit 3\n'
        'exit 0\n',
    )

    fake_kubectl, kubectl_calls, kubectl_env = pki_env(tmp_path)
    pki_dir = Path(kubectl_env["OPENSHELL_FAKE_PKI"])
    write_pki_fixture(pki_dir, make_pki(tmp_path / "primary-pki"))

    env = clean_env.copy()
    env.update(
        {
            "SUDO": "",
            "INSTALL_OWNER_FLAGS": "",
            "DOTFILES_CADDY_SRC": str(src),
            "CADDY_ETC_DIR": str(etc),
            "CADDY_LOG_DIR": str(tmp_path / "log"),
            "CADDY_VAR_DIR": str(tmp_path / "var"),
            "CADDY_BIN": str(caddy),
            "CADDY_LIBEXEC_DIR": str(tmp_path / "libexec"),
            "LAUNCHD_DIR": str(tmp_path / "launchd"),
            "DOTFILES_ROLE_BIN": str(role),
            "LAUNCHCTL_BIN": str(launchctl),
            "OPENSHELL_KUBECTL": str(fake_kubectl),
            "OPENSSL_BIN": shutil.which("openssl") or "openssl",
            "CADDY_CALLS": str(caddy_calls),
        }
    )
    env.update(kubectl_env)
    return {
        "env": env,
        "tmp": tmp_path,
        "etc": etc,
        "src": src,
        "caddy_calls": caddy_calls,
        "caddy_reload_env": reload_env,
        "kubectl_calls": kubectl_calls,
        "pki": pki_dir,
        "caddy": caddy,
        "launchctl": launchctl,
        "role": role,
    }


def enable(layout: dict[str, object], *extra: str) -> subprocess.CompletedProcess[str]:
    return run_script(
        INSTALL,
        "--enable-openshell",
        "--hostname",
        "openshell.example.test",
        *extra,
        env=layout["env"],
    )


def snapshot(layout: dict[str, object]) -> tuple[bytes | None, dict[str, bytes]]:
    etc = layout["etc"]
    site = etc / "sites" / "openshell.caddy"
    credentials = etc / "credentials" / "openshell"
    site_bytes = site.read_bytes() if site.exists() else None
    creds = (
        {path.name: path.read_bytes() for path in credentials.iterdir()}
        if credentials.exists()
        else {}
    )
    return site_bytes, creds


def assert_no_private_artifacts(layout: dict[str, object]) -> None:
    etc = layout["etc"]
    credentials = etc / "credentials"
    if credentials.exists():
        assert sorted(path.name for path in credentials.iterdir()) == ["openshell"]
    sites = etc / "sites"
    if sites.exists():
        assert not [path.name for path in sites.iterdir() if path.name.startswith(".openshell.")]


def test_reload_sources_the_env_file_without_an_envfile_flag(
    layout: dict[str, object],
) -> None:
    """`caddy reload` (v2.9.1) has no --envfile; the env must still reach it.

    The reload command adapts the Caddyfile itself, so the site's
    {$CF_API_TOKEN}/{$ACME_EMAIL} substitutions only resolve when the env file is
    loaded into that process. The fake caddy fails on --envfile and records
    whether both values were visible, which is what the real CLI requires.
    """
    result = enable(layout)
    assert result.returncode == 0, result.stderr

    calls = layout["caddy_calls"].read_text().splitlines()
    reloads = [call for call in calls if call.startswith("reload ")]
    assert reloads
    assert all("--envfile" not in call for call in reloads)
    assert layout["caddy_reload_env"].read_text().splitlines() == ["present"]

    # The token stays in the root-only env file: never in argv, never in output.
    combined = result.stdout + result.stderr + layout["caddy_calls"].read_text()
    assert "real-token" not in combined


def test_deleted_system_env_is_recreated_from_source_directory(
    layout: dict[str, object],
) -> None:
    """The runtime copy is derived state; enable/refresh rebuild it before use."""
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    system_env = layout["etc"] / "env" / "cloudflare.env"
    system_env.unlink()
    layout["caddy_calls"].write_text("")

    result = run_script(INSTALL, "--refresh-openshell", env=layout["env"])
    assert result.returncode == 0, result.stderr
    text = system_env.read_text()
    assert "CF_API_TOKEN=real-token" in text
    assert "ACME_EMAIL=test@example.net" in text
    assert "reload " in layout["caddy_calls"].read_text()
    assert snapshot(layout) == before
    assert "real-token" not in result.stdout + result.stderr + layout["caddy_calls"].read_text()


def test_invalid_source_env_fails_before_reload_and_keeps_state(
    layout: dict[str, object],
) -> None:
    """A placeholder in the source directory aborts refresh before any mutation."""
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    system_env = layout["etc"] / "env" / "cloudflare.env"
    env_before = system_env.read_bytes()
    (layout["src"] / "env" / "cloudflare.env").write_text(
        "CF_API_TOKEN=changeme\nACME_EMAIL=test@example.net\n"
    )
    layout["caddy_calls"].write_text("")

    result = run_script(INSTALL, "--refresh-openshell", env=layout["env"])
    assert result.returncode == 1
    assert "placeholder" in result.stderr
    assert "reload " not in layout["caddy_calls"].read_text()
    assert snapshot(layout) == before
    assert system_env.read_bytes() == env_before
    assert "real-token" not in result.stdout + result.stderr


def test_refresh_applies_source_env_update_before_reload(layout: dict[str, object]) -> None:
    """Editing a source *.env file updates the runtime copy in one refresh."""
    assert enable(layout).returncode == 0
    (layout["src"] / "env" / "cloudflare.env").write_text(
        "CF_API_TOKEN=rotated-token\nACME_EMAIL=ops@eval.test\n"
    )
    layout["caddy_calls"].write_text("")

    result = run_script(INSTALL, "--refresh-openshell", env=layout["env"])
    assert result.returncode == 0, result.stderr
    text = (layout["etc"] / "env" / "cloudflare.env").read_text()
    assert "CF_API_TOKEN=rotated-token" in text
    assert "ACME_EMAIL=ops@eval.test" in text
    assert "real-token" not in text
    assert "reload " in layout["caddy_calls"].read_text()
    combined = result.stdout + result.stderr + layout["caddy_calls"].read_text()
    assert "rotated-token" not in combined


def test_refresh_reload_failure_keeps_env_update_and_rolls_back_credentials(
    layout: dict[str, object],
) -> None:
    """Env mirrors the operator's source files; activation state rolls back.

    The runtime env copy is not activation state, so a failed reload leaves the
    already-applied update in place while site/credential bytes are restored.
    """
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    (layout["src"] / "env" / "cloudflare.env").write_text(
        "CF_API_TOKEN=rotated-token\nACME_EMAIL=ops@eval.test\n"
    )
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_RELOAD"] = "1"

    result = run_script(INSTALL, "--refresh-openshell", env=env)
    assert result.returncode == 1
    assert "credentials were rolled back" in result.stderr
    assert snapshot(layout) == before
    text = (layout["etc"] / "env" / "cloudflare.env").read_text()
    assert "CF_API_TOKEN=rotated-token" in text
    assert "rotated-token" not in result.stdout + result.stderr


def test_enable_applies_source_env_update_before_activation(
    layout: dict[str, object],
) -> None:
    """--enable-openshell uses the same merged source directory as plain install."""
    (layout["src"] / "env" / "cloudflare.env").write_text(
        "CF_API_TOKEN=enable-token\nACME_EMAIL=ops@eval.test\n"
    )
    result = enable(layout)
    assert result.returncode == 0, result.stderr
    text = (layout["etc"] / "env" / "cloudflare.env").read_text()
    assert "CF_API_TOKEN=enable-token" in text
    assert "ACME_EMAIL=ops@eval.test" in text
    assert "reload " in layout["caddy_calls"].read_text()
    assert "enable-token" not in result.stdout + result.stderr


def test_enable_invalid_source_env_fails_before_any_credential_read(
    layout: dict[str, object],
) -> None:
    """A bad source env aborts enable before kubectl, reload, or site changes."""
    (layout["src"] / "env" / "cloudflare.env").write_text(
        "CF_API_TOKEN=changeme\nACME_EMAIL=test@example.net\n"
    )
    result = enable(layout)
    assert result.returncode == 1
    assert "placeholder" in result.stderr
    assert layout["kubectl_calls"].read_text() == ""
    assert "reload " not in layout["caddy_calls"].read_text()
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert not (layout["etc"] / "credentials").exists()


def test_reload_refuses_to_run_when_env_file_cannot_be_sourced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken env file must abort the reload, not fall back to ambient values.

    sh continues past a failed `.`, so the wrapper must fail explicitly. Without
    that guard an ambient CF_API_TOKEN/ACME_EMAIL would silently substitute for
    the root-only file and the reload would appear to work.
    """
    etc = tmp_path / "etc"
    (etc / "env").mkdir(parents=True)
    (etc / "Caddyfile").write_text(CADDYFILE)
    (etc / "env" / "cloudflare.env").write_text(
        'CF_API_TOKEN="unterminated\nACME_EMAIL=probe@example.net\n'
    )

    caddy_log = tmp_path / "caddy.log"
    caddy = tmp_path / "caddy"
    make_executable(caddy, f'echo "$*" >> "{caddy_log}"\nexit 0\n')

    monkeypatch.setenv("SUDO", "")
    monkeypatch.setenv("CADDY_ETC_DIR", str(etc))
    monkeypatch.setenv("CADDY_BIN", str(caddy))
    # Ambient credentials must not paper over the broken managed file.
    monkeypatch.setenv("CF_API_TOKEN", "ambient-token")
    monkeypatch.setenv("ACME_EMAIL", "ambient@example.net")

    installer = load_installer()
    with pytest.raises(RuntimeError) as excinfo:
        installer.reload_caddy(installer.Config.from_env())

    assert "refused the reload" in str(excinfo.value)
    assert not caddy_log.exists()
    assert "ambient-token" not in str(excinfo.value)


def test_example_site_is_opt_in_mtls_with_verified_upstream() -> None:
    text = EXAMPLE_SITE.read_text()
    assert "openshell.example.internal {" in text
    assert "client_auth {" in text
    assert "mode require_and_verify" in text
    assert "trust_pool file /usr/local/etc/caddy/credentials/openshell/caller-ca.crt" in text
    assert "reverse_proxy https://127.0.0.1:17910" in text
    assert "tls_trust_pool file /usr/local/etc/caddy/credentials/openshell/gateway-ca.crt" in text
    assert "tls_client_auth /usr/local/etc/caddy/credentials/openshell/proxy-client.crt" in text
    assert "tls_server_name openshell.openshell.svc.cluster.local" in text
    assert "flush_interval -1" in text
    for forbidden in (
        "tls_insecure_skip_verify",
        "h2c://",
        "reverse_proxy http://",
        "forward_auth",
        "# skip verify",
    ):
        assert forbidden not in text


def test_fresh_install_leaves_openshell_inactive_and_needs_no_cluster(
    layout: dict[str, object],
) -> None:
    env = dict(layout["env"])
    env["CF_API_TOKEN"] = "real-token"
    result = run_script(INSTALL, env=env)
    assert result.returncode == 0, result.stderr
    etc = layout["etc"]
    assert not (etc / "sites" / "openshell.caddy").exists()
    assert not (etc / "credentials").exists()
    assert layout["kubectl_calls"].read_text() == ""


def test_enable_requires_explicit_hostname(layout: dict[str, object]) -> None:
    result = run_script(INSTALL, "--enable-openshell", env=layout["env"])
    assert result.returncode == 1
    assert "--hostname" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert layout["kubectl_calls"].read_text() == ""


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_stages_restricted_credentials_and_activates_site(
    layout: dict[str, object],
) -> None:
    result = enable(layout)
    assert result.returncode == 0, result.stderr

    etc = layout["etc"]
    site = etc / "sites" / "openshell.caddy"
    text = site.read_text()
    assert "openshell.example.test {" in text
    assert "openshell.example.internal" not in text
    assert "require_and_verify" in text
    assert "reverse_proxy https://127.0.0.1:17910" in text

    credentials = etc / "credentials" / "openshell"
    assert sorted(path.name for path in credentials.iterdir()) == [
        "caller-ca.crt",
        "gateway-ca.crt",
        "proxy-client.crt",
        "proxy-client.key",
    ]
    assert oct(credentials.parent.stat().st_mode)[-3:] == "700"
    assert oct(credentials.stat().st_mode)[-3:] == "700"
    for path in credentials.iterdir():
        assert oct(path.stat().st_mode)[-3:] == "600", path
        assert "BEGIN" in path.read_text()

    # Five reads: server ca+crt, client ca+crt+key. No writes, no port-forward.
    calls = layout["kubectl_calls"].read_text().splitlines()
    assert len(calls) == 5
    assert all(" get secret " in f" {call} " for call in calls)

    caddy_calls = layout["caddy_calls"].read_text().splitlines()
    validate_at = next(index for index, call in enumerate(caddy_calls) if call.startswith("validate "))
    reload_at = next(index for index, call in enumerate(caddy_calls) if call.startswith("reload "))
    assert validate_at < reload_at
    assert str(etc / "Caddyfile") not in caddy_calls[validate_at]

    combined = result.stdout + result.stderr
    assert "PRIVATE KEY" not in combined
    assert (layout["pki"] / "client_key.b64").read_text() not in combined


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_missing_secret_fails_without_activating(layout: dict[str, object]) -> None:
    env = dict(layout["env"])
    env["OPENSHELL_FAKE_KUBECTL_FAIL"] = "1"
    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "openshell.example.test", env=env
    )
    assert result.returncode == 1
    assert "cannot read Secret openshell/openshell-server-tls" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert not (layout["etc"] / "credentials").exists()
    assert "PRIVATE KEY" not in result.stdout + result.stderr


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_rejects_key_mismatch_without_activating(layout: dict[str, object]) -> None:
    primary = make_pki(Path(layout["tmp"]) / "primary-pki")
    other = make_pki(Path(layout["tmp"]) / "other-pki")
    primary["client_key"] = other["client_key"]
    write_pki_fixture(Path(layout["pki"]), primary)

    result = enable(layout)
    assert result.returncode == 1
    assert "do not match" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert not (layout["etc"] / "credentials").exists()


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_rejects_certificate_outside_the_ca(layout: dict[str, object]) -> None:
    primary = make_pki(Path(layout["tmp"]) / "primary-pki")
    other = make_pki(Path(layout["tmp"]) / "other-pki")
    primary["client_key"] = other["client_key"]
    primary["client_cert"] = other["client_cert"]
    write_pki_fixture(Path(layout["pki"]), primary)

    result = enable(layout)
    assert result.returncode == 1
    assert "client certificate does not chain" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_rejects_missing_backend_san(layout: dict[str, object]) -> None:
    bundle = make_pki(Path(layout["tmp"]) / "no-san-pki", san=False)
    write_pki_fixture(Path(layout["pki"]), bundle)

    result = enable(layout)
    assert result.returncode == 1
    assert "missing the required SAN openshell.openshell.svc.cluster.local" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert not (layout["etc"] / "credentials").exists()


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_does_not_activate_when_caddy_rejects_the_candidate(
    layout: dict[str, object],
) -> None:
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_VALIDATE"] = "1"
    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "openshell.example.test", env=env
    )
    assert result.returncode == 1
    assert "failed Caddy validation" in result.stderr
    assert not (layout["etc"] / "sites" / "openshell.caddy").exists()
    assert "reload " not in layout["caddy_calls"].read_text()


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_second_install_reuses_installed_credentials_without_cluster(
    layout: dict[str, object],
) -> None:
    assert enable(layout).returncode == 0
    etc = layout["etc"]
    site_before = (etc / "sites" / "openshell.caddy").read_bytes()
    credentials_before = {
        path.name: path.read_bytes() for path in (etc / "credentials" / "openshell").iterdir()
    }
    layout["kubectl_calls"].write_text("")

    env = dict(layout["env"])
    env["CF_API_TOKEN"] = "real-token"
    result = run_script(INSTALL, env=env)
    assert result.returncode == 0, result.stderr
    assert (etc / "sites" / "openshell.caddy").read_bytes() == site_before
    assert {
        path.name: path.read_bytes() for path in (etc / "credentials" / "openshell").iterdir()
    } == credentials_before
    assert layout["kubectl_calls"].read_text() == ""


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_refresh_refetches_the_bundle_and_reloads(layout: dict[str, object]) -> None:
    assert enable(layout).returncode == 0
    etc = layout["etc"]
    site_before = (etc / "sites" / "openshell.caddy").read_bytes()
    credentials_before = (etc / "credentials" / "openshell" / "proxy-client.crt").read_bytes()
    rotated = make_pki(Path(layout["tmp"]) / "rotated-pki")
    assert rotated["client_cert"] != credentials_before
    write_pki_fixture(Path(layout["pki"]), rotated)
    layout["kubectl_calls"].write_text("")
    layout["caddy_calls"].write_text("")
    layout["caddy_reload_env"].write_text("")

    result = run_script(INSTALL, "--refresh-openshell", env=layout["env"])
    assert result.returncode == 0, result.stderr
    assert (etc / "sites" / "openshell.caddy").read_bytes() == site_before
    assert (etc / "credentials" / "openshell" / "proxy-client.crt").read_bytes() == rotated["client_cert"]
    assert len(layout["kubectl_calls"].read_text().splitlines()) == 5
    reloads = [
        call
        for call in layout["caddy_calls"].read_text().splitlines()
        if call.startswith("reload ")
    ]
    assert reloads
    assert all("--envfile" not in call for call in reloads)
    assert layout["caddy_reload_env"].read_text().splitlines() == ["present"]


def test_refresh_without_an_active_site_fails_before_reading_secrets(
    layout: dict[str, object],
) -> None:
    result = run_script(INSTALL, "--refresh-openshell", env=layout["env"])
    assert result.returncode == 1
    assert "run --enable-openshell first" in result.stderr
    assert layout["kubectl_calls"].read_text() == ""


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
@pytest.mark.parametrize("flag", ["--reinstall", "--clean"])
def test_clean_and_reinstall_preserve_activation_without_cluster(
    layout: dict[str, object], flag: str
) -> None:
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    layout["kubectl_calls"].write_text("")

    env = dict(layout["env"])
    env["CF_API_TOKEN"] = "real-token"
    result = run_script(INSTALL, flag, env=env)
    assert result.returncode == 0, result.stderr
    assert snapshot(layout) == before
    assert layout["kubectl_calls"].read_text() == ""


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_failed_config_validation_preserves_existing_state(
    layout: dict[str, object],
) -> None:
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    rotated = make_pki(Path(layout["tmp"]) / "rotated-validation-pki")
    write_pki_fixture(Path(layout["pki"]), rotated)
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_VALIDATE"] = "1"

    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "other.example.test", env=env
    )
    assert result.returncode == 1
    assert "failed Caddy validation" in result.stderr
    assert snapshot(layout) == before
    assert_no_private_artifacts(layout)


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_enable_reload_failure_rolls_back_site_and_credentials(
    layout: dict[str, object],
) -> None:
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    rotated = make_pki(Path(layout["tmp"]) / "rotated-enable-pki")
    write_pki_fixture(Path(layout["pki"]), rotated)
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_RELOAD"] = "1"

    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "other.example.test", env=env
    )
    assert result.returncode == 1
    assert "rolled back" in result.stderr
    assert snapshot(layout) == before
    assert_no_private_artifacts(layout)


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_refresh_reload_failure_rolls_back_credentials_and_keeps_site(
    layout: dict[str, object],
) -> None:
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    rotated = make_pki(Path(layout["tmp"]) / "rotated-refresh-pki")
    write_pki_fixture(Path(layout["pki"]), rotated)
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_RELOAD"] = "1"

    result = run_script(INSTALL, "--refresh-openshell", env=env)
    assert result.returncode == 1
    assert "credentials were rolled back" in result.stderr
    assert snapshot(layout) == before
    assert_no_private_artifacts(layout)


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_staging_install_failure_leaves_live_state_untouched(
    layout: dict[str, object],
) -> None:
    assert enable(layout).returncode == 0
    before = snapshot(layout)
    rotated = make_pki(Path(layout["tmp"]) / "rotated-staging-pki")
    write_pki_fixture(Path(layout["pki"]), rotated)

    fake_bin = Path(layout["tmp"]) / "failing-install-bin"
    fake_bin.mkdir()
    make_executable(
        fake_bin / "install",
        'case "$*" in *".openshell.staging-"*) exit 1;; esac\nexec /usr/bin/install "$@"\n',
    )
    env = dict(layout["env"])
    env["PATH"] = f"{fake_bin}:{env['PATH']}"

    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "other.example.test", env=env
    )
    assert result.returncode == 1
    assert snapshot(layout) == before
    assert_no_private_artifacts(layout)
    credentials = layout["etc"] / "credentials" / "openshell"
    assert oct((layout["etc"] / "credentials").stat().st_mode)[-3:] == "700"
    assert oct(credentials.stat().st_mode)[-3:] == "700"
    for path in credentials.iterdir():
        assert oct(path.stat().st_mode)[-3:] == "600", path


@pytest.mark.skipif(not openssl_available(), reason="openssl is required to mint test certificates")
def test_first_install_reload_failure_leaves_no_activation(
    layout: dict[str, object],
) -> None:
    env = dict(layout["env"])
    env["CADDY_FAKE_FAIL_RELOAD"] = "1"
    result = run_script(
        INSTALL, "--enable-openshell", "--hostname", "openshell.example.test", env=env
    )
    assert result.returncode == 1
    assert "rolled back" in result.stderr
    etc = layout["etc"]
    assert not (etc / "sites" / "openshell.caddy").exists()
    assert not (etc / "credentials" / "openshell").exists()
    credentials = etc / "credentials"
    if credentials.exists():
        assert list(credentials.iterdir()) == []
    assert not [p.name for p in (etc / "sites").iterdir() if p.name.startswith(".openshell.")]


@pytest.mark.binary("dotfiles-caddy-uninstall")
def test_uninstall_preserves_credentials_and_activation(layout: dict[str, object]) -> None:
    etc = layout["etc"]
    credentials = etc / "credentials" / "openshell"
    credentials.mkdir(parents=True)
    (credentials / "proxy-client.key").write_text("key\n")
    site = etc / "sites" / "openshell.caddy"
    site.write_text("site\n")

    result = run_script(UNINSTALL, env=layout["env"])
    assert result.returncode == 0, result.stderr
    assert site.exists()
    assert (credentials / "proxy-client.key").read_text() == "key\n"
