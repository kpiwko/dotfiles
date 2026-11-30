from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from conftest import BIN, run_script

pytestmark = pytest.mark.binary("dotfiles-caddy-install")
SCRIPT = BIN / "dotfiles-caddy-install"

TOKEN = "local-cf-token"
EMAIL = "ops@eval.test"


def make_executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def write_env_file(src: Path, name: str, text: str, mode: int = 0o600) -> Path:
    directory = src / "env"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text)
    path.chmod(mode)
    return path


@pytest.fixture
def caddy_env(tmp_path: Path, clean_env: dict[str, str]) -> tuple[dict[str, str], Path]:
    src = tmp_path / "src"
    (src / "sites").mkdir(parents=True)
    (src / "snippets").mkdir()
    (src / "env").mkdir()
    (src / "Caddyfile").write_text("test-caddyfile\n")
    (src / "sites/llm.caddy").write_text("test-site\n")
    (src / "sites/example.caddy.example").write_text("skip\n")
    (src / "snippets/cloudflare-tls.caddy").write_text("test-snippet\n")
    (src / "env/cloudflare.env.example").write_text(
        "CF_API_TOKEN=changeme\nACME_EMAIL=you@example.com\n"
    )
    (src / "caddy-start").write_text("#!/bin/sh\n")
    (src / "local.caddy.plist").write_text("plist\n")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    role = fake_bin / "dotfiles-role"
    make_executable(role, '[ "$1" = has ] && [ "$2" = ai-server ] && exit 0\nexit 1\n')
    launchctl = fake_bin / "launchctl"
    # Nothing is loaded in a fresh environment, so `list` and `bootout` both fail
    # the way launchd reports an unknown label ("No such process"). Install has to
    # tolerate that and go on to bootstrap.
    make_executable(
        launchctl,
        f'echo "$*" >> "{tmp_path / "launchctl.log"}"\n'
        '[ "$1" = list ] && exit 1\n'
        '[ "$1" = bootout ] && exit 3\n'
        '[ "$1" = bootstrap ] && [ "$BOOTSTRAP_ALREADY_LOADED" = 1 ] && exit 5\n'
        'exit 0\n',
    )
    caddy_log = tmp_path / "caddy.log"
    xcaddy = fake_bin / "xcaddy"
    make_executable(
        xcaddy,
        'while [ "$#" -gt 0 ]; do if [ "$1" = --output ]; then shift; out="$1"; fi; shift; done\n'
        'cat > "$out" <<EOF\n#!/bin/sh\n'
        f'echo "\\$*" >> "{caddy_log}"\n'
        'if [ "$1" = version ]; then echo v2.9.1; fi\nexit 0\nEOF\nchmod +x "$out"\n',
    )

    env = clean_env.copy()
    env.update({
        "SUDO": "",
        "INSTALL_OWNER_FLAGS": "",
        "DOTFILES_CADDY_SRC": str(src),
        "CADDY_ETC_DIR": str(tmp_path / "etc"),
        "CADDY_LOG_DIR": str(tmp_path / "log"),
        "CADDY_VAR_DIR": str(tmp_path / "var"),
        "CADDY_BIN": str(fake_bin / "caddy"),
        "CADDY_LIBEXEC_DIR": str(tmp_path / "libexec"),
        "LAUNCHD_DIR": str(tmp_path / "launchd"),
        "DOTFILES_ROLE_BIN": str(role),
        "LAUNCHCTL_BIN": str(launchctl),
        "XCADDY_BIN": str(xcaddy),
    })
    return env, tmp_path


def test_refuses_without_supported_role(caddy_env: tuple[dict[str, str], Path]) -> None:
    env, tmp = caddy_env
    make_executable(Path(env["DOTFILES_ROLE_BIN"]), "exit 1\n")
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert not (tmp / "etc").exists()


def test_no_env_files_fails_with_copy_instructions(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "no *.env files" in result.stderr
    assert "cloudflare.env.example" in result.stderr
    assert "chmod 600" in result.stderr
    # Nothing privileged ran: no etc tree, no caddy build.
    assert not (tmp / "etc").exists()
    assert not Path(env["CADDY_BIN"]).exists()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CF_API_TOKEN=changeme\nACME_EMAIL=ops@eval.test\n", "CF_API_TOKEN"),
        ("CF_API_TOKEN=local-token\nACME_EMAIL=you@example.com\n", "ACME_EMAIL"),
        ("CF_API_TOKEN=local-token\n", "ACME_EMAIL"),
        ("# only comments\n", "CF_API_TOKEN"),
        ("CF_API_TOKEN=\nACME_EMAIL=\n", "CF_API_TOKEN"),
    ],
)
def test_placeholder_or_missing_keys_fail_before_any_change(
    caddy_env: tuple[dict[str, str], Path], text: str, expected: str
) -> None:
    env, tmp = caddy_env
    write_env_file(Path(env["DOTFILES_CADDY_SRC"]), "cloudflare.env", text)
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert expected in result.stderr
    assert not (tmp / "etc").exists()


def test_malformed_or_invalid_variable_name_fails_closed(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        "1INVALID=value\nCF_API_TOKEN=local-token\nACME_EMAIL=ops@eval.test\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "expected KEY=VALUE" in result.stderr
    assert not (tmp / "etc").exists()


def test_duplicate_within_one_file_fails_before_mutation(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nCF_API_TOKEN=second\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "duplicate definition of CF_API_TOKEN" in result.stderr
    assert TOKEN not in result.stderr
    assert "second" not in result.stderr
    assert not (tmp / "etc").exists()


def test_duplicate_across_files_fails_before_mutation(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    src = Path(env["DOTFILES_CADDY_SRC"])
    write_env_file(src, "cloudflare.env", f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n")
    write_env_file(src, "openshell.env", "CF_API_TOKEN=other\n")
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "duplicate definition of CF_API_TOKEN" in result.stderr
    assert "openshell.env" in result.stderr
    assert TOKEN not in result.stderr
    assert "other" not in result.stderr
    assert not (tmp / "etc").exists()


def test_symlinked_env_file_is_rejected(caddy_env: tuple[dict[str, str], Path]) -> None:
    env, tmp = caddy_env
    src = Path(env["DOTFILES_CADDY_SRC"])
    write_env_file(src, "cloudflare.env", f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n")
    os.symlink(src / "cloudflare.env", src / "env/link.env")
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "symlinked env files are not accepted" in result.stderr
    assert not (tmp / "etc").exists()


def test_directory_files_merge_into_canonical_protected_copy(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    src = Path(env["DOTFILES_CADDY_SRC"])
    write_env_file(src, "cloudflare.env", f'CF_API_TOKEN="{TOKEN}"\n')
    write_env_file(src, "mail.env", f"ACME_EMAIL={EMAIL}\n")
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr

    system_env = tmp / "etc/env/cloudflare.env"
    lines = system_env.read_text().splitlines()
    assert lines[1:] == [f"CF_API_TOKEN={TOKEN}", f"ACME_EMAIL={EMAIL}"]
    assert oct(system_env.stat().st_mode)[-3:] == "600"
    assert Path(env["CADDY_BIN"]).exists()
    caddy_calls = (tmp / "caddy.log").read_text()
    assert "validate " in caddy_calls
    assert f"--envfile {system_env}" in caddy_calls


def test_new_env_file_is_picked_up_on_the_next_run(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    src = Path(env["DOTFILES_CADDY_SRC"])
    write_env_file(src, "cloudflare.env", f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n")
    assert run_script(SCRIPT, env=env).returncode == 0
    system_env = tmp / "etc/env/cloudflare.env"

    # Move ACME_EMAIL into a file that did not exist on the previous run.
    write_env_file(src, "cloudflare.env", f"CF_API_TOKEN={TOKEN}\n")
    write_env_file(src, "mail.env", f"ACME_EMAIL={EMAIL}\n")
    assert run_script(SCRIPT, env=env).returncode == 0
    assert system_env.read_text().splitlines()[1:] == [
        f"CF_API_TOKEN={TOKEN}",
        f"ACME_EMAIL={EMAIL}",
    ]


def test_examples_backups_hidden_and_non_env_files_are_ignored(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    src = Path(env["DOTFILES_CADDY_SRC"])
    write_env_file(src, "cloudflare.env", f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n")
    write_env_file(src, "openshell.env.example", "IGNORED_EXAMPLE=1\n")
    write_env_file(src, "cloudflare.env.bak", "not a valid line\n")
    write_env_file(src, ".hidden.env", "IGNORED_HIDDEN=1\n")
    write_env_file(src, "notes.txt", "IGNORED_NON_ENV=1\n")
    (src / "env/nested.env").mkdir()

    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    text = (tmp / "etc/env/cloudflare.env").read_text()
    for ignored in ("IGNORED_EXAMPLE", "IGNORED_HIDDEN", "IGNORED_NON_ENV"):
        assert ignored not in text


@pytest.mark.parametrize(
    "unsupported",
    [
        "PATH",
        "IFS",
        "BASH_ENV",
        "ENV",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "HOME",
        "CADDY_ENV_FILE",
        "CADDY_ETC_DIR",
        "OPENSHELL_HOST",
    ],
)
def test_unsupported_variables_are_rejected_before_any_change(
    caddy_env: tuple[dict[str, str], Path], unsupported: str
) -> None:
    """Only the reviewed allowlist may reach root's sourced environment."""
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n{unsupported}=/tmp/injected-runtime-value\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert f"unsupported variable {unsupported}" in result.stderr
    assert "injected-runtime-value" not in result.stderr
    # Rejected before directories, builds, and any command execution.
    assert not (tmp / "etc").exists()
    assert not (tmp / "caddy.log").exists()
    assert not (tmp / "launchctl.log").exists()


def test_invalid_utf8_env_file_fails_with_filename_only(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    path = Path(env["DOTFILES_CADDY_SRC"]) / "env/cloudflare.env"
    path.write_bytes(b"CF_API_TOKEN=\xff\xfe\nACME_EMAIL=ops@eval.test\n")
    path.chmod(0o600)
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "cloudflare.env" in result.stderr
    assert "not valid UTF-8" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp / "etc").exists()


def test_changed_values_render_canonical_copy_without_stale_lines(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    system_env = tmp / "etc/env/cloudflare.env"
    system_env.parent.mkdir(parents=True)
    system_env.write_text(
        "# operator comment\n"
        "export CF_API_TOKEN=old-token\n"
        "ACME_EMAIL=old@eval.test\n"
        "LEGACY_EXTRA=keep-me\n"
        "CF_API_TOKEN=duplicate-old\n"
    )
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )

    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    text = system_env.read_text()
    lines = text.splitlines()
    assert lines[0].startswith("# Managed by dotfiles-caddy-install")
    assert [line for line in lines if line.startswith("CF_API_TOKEN=")] == [
        f"CF_API_TOKEN={TOKEN}"
    ]
    assert [line for line in lines if line.startswith("ACME_EMAIL=")] == [
        f"ACME_EMAIL={EMAIL}"
    ]
    # The runtime copy is fully derived: stale exports, comments, and
    # unrelated variables cannot survive as a second source of truth.
    assert "export" not in text
    assert "operator comment" not in text
    assert "LEGACY_EXTRA" not in text
    assert "old-token" not in text
    assert "old@eval.test" not in text


def test_unchanged_values_do_not_rewrite_system_copy(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    assert run_script(SCRIPT, env=env).returncode == 0
    system_env = tmp / "etc/env/cloudflare.env"
    before = system_env.stat()
    assert run_script(SCRIPT, env=env).returncode == 0
    after = system_env.stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


def test_command_substitution_is_serialized_not_executed(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    marker = tmp / "pwned"
    payload = f"$(touch {marker})"
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={payload}\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()

    system_env = tmp / "etc/env/cloudflare.env"
    assert f"CF_API_TOKEN={shlex.quote(payload)}" in system_env.read_text()
    # Sourcing the rendered runtime copy must yield the literal value.
    sourced = subprocess.run(
        ["sh", "-c", f'set -a; . "{system_env}" || exit 1; printf %s "$CF_API_TOKEN"'],
        text=True,
        capture_output=True,
        check=False,
    )
    assert sourced.returncode == 0, sourced.stderr
    assert sourced.stdout == payload
    assert not marker.exists()


def test_single_quote_value_fails_closed(caddy_env: tuple[dict[str, str], Path]) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        "CF_API_TOKEN=ab'cd\nACME_EMAIL=ops@eval.test\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 1
    assert "single quote" in result.stderr
    assert "ab'cd" not in result.stderr
    assert not (tmp / "etc").exists()


def test_local_secret_never_in_output_argv_or_launchctl_log(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    secret = "super-secret-local-token"
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={secret}\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    combined = (
        result.stdout
        + result.stderr
        + (tmp / "caddy.log").read_text()
        + (tmp / "launchctl.log").read_text()
    )
    assert secret not in combined
    # Sanity check: the value did reach the protected runtime copy.
    assert f"CF_API_TOKEN={secret}" in (tmp / "etc/env/cloudflare.env").read_text()


def test_builds_validates_and_bootstraps_launchd(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert Path(env["CADDY_BIN"]).exists()
    assert (tmp / "libexec/caddy-start").exists()
    assert (tmp / "launchd/local.caddy.plist").exists()
    assert "bootstrap system" in (tmp / "launchctl.log").read_text()


def test_failed_bootout_still_bootstraps(caddy_env: tuple[dict[str, str], Path]) -> None:
    """A first install has nothing to boot out; that failure must not abort the install."""
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    log = (tmp / "launchctl.log").read_text()
    assert "bootout system/local.caddy" in log
    assert "bootstrap system" in log
    assert "kickstart -k system/local.caddy" in log


def test_already_loaded_service_tolerates_bootstrap_status_5(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    """An asynchronously completed bootout can leave bootstrap reporting EIO."""
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    env["BOOTSTRAP_ALREADY_LOADED"] = "1"
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    log = (tmp / "launchctl.log").read_text()
    assert "bootstrap system" in log
    assert "kickstart -k system/local.caddy" in log


def test_honours_launchctl_bin_override(caddy_env: tuple[dict[str, str], Path]) -> None:
    """Every launchctl call must route through LAUNCHCTL_BIN, never the real binary."""
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    assert run_script(SCRIPT, env=env).returncode == 0
    logged = (tmp / "launchctl.log").read_text().splitlines()
    assert [line.split()[0] for line in logged if line] == ["bootout", "bootstrap", "kickstart"]


def test_clean_is_supported(caddy_env: tuple[dict[str, str], Path]) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    assert run_script(SCRIPT, "--clean", env=env).returncode == 0
    assert (tmp / "etc/sites/llm.caddy").exists()


def test_syncs_config_and_removes_stale_files(
    caddy_env: tuple[dict[str, str], Path],
) -> None:
    env, tmp = caddy_env
    write_env_file(
        Path(env["DOTFILES_CADDY_SRC"]),
        "cloudflare.env",
        f"CF_API_TOKEN={TOKEN}\nACME_EMAIL={EMAIL}\n",
    )
    result = run_script(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert (tmp / "etc/Caddyfile").read_text() == "test-caddyfile\n"
    assert (tmp / "etc/sites/llm.caddy").read_text() == "test-site\n"
    assert not (tmp / "etc/sites/example.caddy.example").exists()
    stale = tmp / "etc/sites/stale.caddy"
    stale.write_text("stale")
    assert run_script(SCRIPT, env=env).returncode == 0
    assert not stale.exists()
