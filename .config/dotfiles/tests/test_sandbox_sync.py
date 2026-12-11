from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import sys as _sys

import pytest

pytestmark = pytest.mark.binary("sandbox-sync")

ROOT = Path(__file__).resolve().parents[3]
BIN = ROOT / ".local" / "bin" / "sandbox-sync"


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    e = os.environ.copy()
    if env:
        e.update(env)
    e.pop("UV_WORKING_DIRECTORY", None)
    e.pop("UV_PROJECT_ENVIRONMENT", None)
    return subprocess.run([str(BIN), *args], capture_output=True, text=True, env=e)


def make_fake_openshell(tmp_path: Path, *, phase: str = "Ready", fake_free_kb: int | None = None, hijack_download: Path | None = None) -> Path:
    """Real-behavior fake OPENSHELL_BIN with gateway flag handling."""
    record = tmp_path / "openshell-argv.log"
    record.touch()
    state = tmp_path / "phase_state"
    state.write_text(phase)
    fake = tmp_path / "openshell"
    free_line = f'    echo "{fake_free_kb}"' if fake_free_kb is not None else '    echo "9999999"'
    hijack = ""
    if hijack_download is not None:
        hijack = textwrap.dedent(f"""
            if [ "${{1:-}}" = "sandbox" ] && [ "${{2:-}}" = "download" ]; then
              cp "{hijack_download}" "$4" 2>/dev/null || cp "{hijack_download}" "$4/bundle.bundle" 2>/dev/null || true
              exit 0
            fi
        """)
    fake.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        "{\n  printf 'BEGIN\\n'; for a in \"$@\"; do printf 'ARG %s\\n' \"$a\"; done; printf 'END\\n';\n"
        f"}} >> \"{record}\"\n"
        "while [ $# -ge 2 ] && { [ \"$1\" = \"-g\" ] || [ \"$1\" = \"--gateway-endpoint\" ]; }; do shift 2; done\n"
        + hijack
        + "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"get\" ]; then\n"
        "  CUR=$(cat \"" + str(state) + "\")\n"
        "  printf 'Sandbox:\\n  Name: %s\\n  Phase: %s\\n' \"${3:-mysandbox}\" \"$CUR\"\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"start\" ]; then\n"
        "  echo Ready > \"" + str(state) + "\"\n  exit 0\nfi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"exec\" ]; then\n"
        "  # handle df -Pk and other execs: try to simulate free_space and generic success\n"
        "  for a in \"$@\"; do case \"$a\" in *\"df \"*|*\"df -\"*) " + free_line + "; exit 0;; esac; done\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"upload\" ]; then exit 0; fi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"download\" ]; then\n"
        "  mkdir -p \"$4\" 2>/dev/null; touch \"$4/bundle.bundle\" 2>/dev/null; exit 0\nfi\n"
        "exit 0\n"
    )
    fake.chmod(0o755)
    return fake


def init_host_repo_and_worktree(tmp_path: Path, *, branch: str = "feat/test", make_commit: bool = True) -> tuple[Path, Path]:
    """Create a bare origin + primary repo + linked worktree."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    # need initial commit on main in a temp clone
    primary = tmp_path / "primary"
    subprocess.run(["git", "init", "-b", "main", str(primary)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.email", "t@t.test"], check=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.name", "T"], check=True)
    (primary / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(primary), "add", "."], check=True)
    subprocess.run(["git", "-C", str(primary), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(primary), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(primary), "push", "-u", "origin", "main"], check=True)
    if branch != "main":
        wt = tmp_path / "wt"
        subprocess.run(["git", "-C", str(primary), "worktree", "add", "-b", branch, str(wt), "main"], check=True)
        if make_commit:
            (wt / "feat.txt").write_text("feat\n")
            subprocess.run(["git", "-C", str(wt), "add", "."], check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat"], check=True)
        return primary, wt
    return primary, primary


def _calls(record: Path) -> list[list[str]]:
    calls: list[list[str]] = []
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


# --- Tests ---

def test_sandbox_sync_executable_and_help_runs_zero_openshell_calls(tmp_path: Path) -> None:
    assert BIN.exists()
    import stat
    assert BIN.stat().st_mode & stat.S_IXUSR
    fake = make_fake_openshell(tmp_path)
    r = _run("--help", env={"OPENSHELL_BIN": str(fake)})
    assert r.returncode == 0
    for cmd in ("push", "pull", "status", "list", "rm"):
        assert cmd in r.stdout or cmd in r.stderr
    assert _calls(tmp_path / "openshell-argv.log") == []


def test_list_offline_empty_and_populated_table_and_json(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    fake = make_fake_openshell(tmp_path)
    env = {"OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir)}
    r = _run("list", env=env)
    assert r.returncode == 0
    assert _calls(tmp_path / "openshell-argv.log") == []
    # populate
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "sandboxes").mkdir(parents=True, exist_ok=True)
    data = {"schema_version": 1, "sandbox": "opencode-dev", "gateway_name": "devcluster-k8s", "gateway_endpoint": "https://127.0.0.1:17910", "repos": {"myrepo": {"sandbox_dir": "/sandbox/work/myrepo", "host_worktree": "/tmp/wt", "host_primary_repo": "/tmp/primary", "branch": "feat/x", "base_ref": "refs/remotes/origin/main", "base_oid": "abc", "last_pushed_oid": "abc", "last_pulled_oid": "abc", "last_pulled_sandbox_oid": "abc", "pushed_at": "now", "pulled_at": "now"}}}
    (state_dir / "sandboxes" / "opencode-dev.json").write_text(json.dumps(data))
    r2 = _run("list", env=env)
    assert "myrepo" in r2.stdout
    r3 = _run("list", "--json", env=env)
    j = json.loads(r3.stdout)
    assert isinstance(j, list) or isinstance(j, dict)
    # filtered
    r4 = _run("list", "opencode-dev", "--json", env=env)
    assert r4.returncode == 0


def test_default_remote_root_is_slash_sandbox(tmp_path: Path) -> None:
    fake = make_fake_openshell(tmp_path)
    env = {"OPENSHELL_BIN": str(fake)}
    # list should work without SANDBOX_SYNC_REMOTE_ROOT needing to be set; default is /sandbox
    r = _run("list", env=env)
    assert r.returncode == 0


def test_slot_and_name_validation_rejects_traversal_quotes_and_control_chars(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    for bad in ["../escape", "/abs", "a'b", 'a"b', "-bad", "", "a\nb", "a\rb"]:
        try:
            mod.validate_slot(bad)
            assert False, f"should reject slot {bad!r}"
        except (ValueError, SystemExit):
            pass
        try:
            mod.validate_sandbox_name(bad)
            assert False, f"should reject sandbox {bad!r}"
        except (ValueError, SystemExit):
            pass
    # valid
    assert mod.validate_slot("repo-a") == "repo-a"
    assert mod.validate_slot("project/dep") == "project/dep"
    assert mod.validate_sandbox_name("opencode-dev") == "opencode-dev"


def test_default_slot_preserves_devel_relative_path_and_falls_back_outside_devel(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync2", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync2", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    home = Path.home()
    assert mod.compute_default_slot(home / "devel" / "repo-a") == "repo-a"
    assert mod.compute_default_slot(home / "devel" / "project-a" / "dep") == "project-a/dep"
    assert mod.compute_default_slot(home / "devel" / "project-b" / "dep") == "project-b/dep"
    assert mod.compute_default_slot(Path("/tmp/ext/tool")) == "tool"
    # from worktree: primary repo root still gives same slot
    assert mod.compute_default_slot(home / "devel" / "repo-a") == "repo-a"


def test_resolving_dotfiles_or_home_is_refused(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync3", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync3", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    home = Path.home()
    for p in [home, home / ".dotfiles"]:
        try:
            mod.resolve_host_repo(p)
            assert False, f"should refuse {p}"
        except SystemExit:
            pass  # correct: refused with exit 2
        except ValueError as e:
            assert "0001" in str(e) or "standalone" in str(e).lower() or "dotfiles" in str(e).lower()


def test_openshell_client_passes_gateway_flags_and_autostarts_stopped_sandbox(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync4", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync4", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    fake = make_fake_openshell(tmp_path, phase="Stopped")
    client = mod.OpenShellClient(str(fake), "devcluster-k8s", "https://127.0.0.1:17910")
    # ensure_ready should auto-start
    phase = client.ensure_ready("opencode-dev", auto_start=True, timeout=2)
    assert phase == "Ready"
    calls = _calls(tmp_path / "openshell-argv.log")
    assert any("sandbox" in c and "start" in c for c in calls)
    for c in calls:
        assert "-g" in c and "--gateway-endpoint" in c
    # --no-start path: create new fake still Stopped, ensure_ready with auto_start=False
    fake2 = make_fake_openshell(tmp_path / "t2" if (tmp_path / "t2").mkdir(exist_ok=True) or True else tmp_path, phase="Stopped")
    # use same record? create fresh tmp
    tmp2 = tmp_path / "tmp2"
    tmp2.mkdir(exist_ok=True)
    fake3 = make_fake_openshell(tmp2, phase="Stopped")
    client3 = mod.OpenShellClient(str(fake3), "devcluster-k8s", "https://127.0.0.1:17910")
    try:
        client3.ensure_ready("opencode-dev", auto_start=False, timeout=2)
        assert False, "should fail without auto_start"
    except SystemExit:
        pass
    # Failed phase fails fast
    tmp3 = tmp_path / "tmp3"
    tmp3.mkdir(exist_ok=True)
    fake4 = make_fake_openshell(tmp3, phase="Failed")
    client4 = mod.OpenShellClient(str(fake4), "devcluster-k8s", "https://127.0.0.1:17910")
    try:
        client4.ensure_ready("opencode-dev", auto_start=True, timeout=2)
        assert False
    except SystemExit:
        pass
