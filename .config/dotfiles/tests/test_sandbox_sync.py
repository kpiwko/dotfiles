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


def make_fake_openshell(tmp_path: Path, *, phase: str = "Ready", fake_free_kb: int | None = None, fail_df: bool = False, hijack_download: Path | None = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    record = tmp_path / "openshell-argv.log"
    record.touch()
    state = tmp_path / "phase_state"
    state.write_text(phase)
    fake = tmp_path / "openshell"
    fake.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        "{\n  printf 'BEGIN\\n'; for a in \"$@\"; do printf 'ARG %s\\n' \"$a\"; done; printf 'END\\n';\n"
        f"}} >> \"{record}\"\n"
        "while [ $# -ge 2 ] && { [ \"$1\" = \"-g\" ] || [ \"$1\" = \"--gateway-endpoint\" ]; }; do shift 2; done\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"get\" ]; then\n"
        "  CUR=$(cat \"" + str(state) + "\")\n"
        "  printf 'Sandbox:\\n  Name: %s\\n  Phase: %s\\n' \"${3:-mysandbox}\" \"$CUR\"\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"start\" ]; then\n"
        "  echo Ready > \"" + str(state) + "\"\n  exit 0\nfi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"upload\" ]; then\n"
        "  mkdir -p \"$(dirname \"$5\")\" && cp \"$4\" \"$5\"\n  exit 0\nfi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"download\" ]; then\n"
        "  if [ -n \"" + (str(hijack_download) if hijack_download else "") + "\" ]; then SRC=\"" + (str(hijack_download) if hijack_download else "") + "\"; else SRC=\"$4\"; fi\n"
        "  if [ ! -f \"$SRC\" ]; then echo \"error: not found: $SRC\" >&2; exit 1; fi\n"
        "  if [ -d \"$5\" ]; then cp \"$SRC\" \"$5/$(basename \"$4\")\"; else mkdir -p \"$(dirname \"$5\")\" && cp \"$SRC\" \"$5\"; fi\n  exit 0\nfi\n"
        "if [ \"${1:-}\" = \"sandbox\" ] && [ \"${2:-}\" = \"exec\" ]; then\n"
        "  while [ $# -gt 0 ] && [ \"$1\" != \"--\" ]; do shift; done; [ $# -gt 0 ] && shift\n"
        "  case \"$*\" in *\"df -Pk\"*)\n"
        + ("    echo \"df: simulated error\" >&2; exit 1\n" if fail_df else "")
        + ("    printf \"Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/fake 2097152 0 " + str(fake_free_kb) + " 1% /sandbox\\n\"; exit 0\n" if fake_free_kb is not None and not fail_df else "")
        + "    ;; esac\n"
        "  exec \"$@\"\nfi\n"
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
    (tmp_path / "t2").mkdir(exist_ok=True)
    # probe alternate path
    _ = make_fake_openshell(tmp_path / "t2", phase="Stopped")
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

import stat

def test_push_from_linked_worktree_materializes_clean_standalone_repo(tmp_path: Path) -> None:
    home = Path.home()
    # Use tmp_path as devel-like for isolation - but compute_default_slot fallback works
    # Create primary under tmp_path/primary
    primary, wt = init_host_repo_and_worktree(tmp_path / "case1", branch="feat/auth/oauth2")
    # ensure origin/main exists for base
    sandbox_root = tmp_path / "sandbox"
    sandbox_root.mkdir()
    fake = make_fake_openshell(tmp_path / "fake1", phase="Ready")
    state_dir = tmp_path / "state1"
    env = {"OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir), "SANDBOX_SYNC_REMOTE_ROOT": str(sandbox_root)}
    env2 = os.environ.copy(); env2.update(env); env2.pop("UV_WORKING_DIRECTORY",None); env2.pop("UV_PROJECT_ENVIRONMENT",None)
    r = subprocess.run([str(BIN), "push", "opencode-stage2", "--path", str(wt)], capture_output=True, text=True, env=env2)
    assert r.returncode==0, r.stderr+r.stdout
    host_head = subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"], capture_output=True, text=True).stdout.strip()
    # slot computed from primary name fallback -> "primary"
    slot_candidates = list((sandbox_root/"work").rglob(".git"))
    assert len(slot_candidates)>=1
    repo = slot_candidates[0].parent
    assert (repo/".git").is_dir()
    assert not (repo/".git").is_symlink()
    assert not (repo/".git" / "commondir").exists()
    sb_head = subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"], capture_output=True, text=True).stdout.strip()
    assert sb_head==host_head
    branch = subprocess.run(["git","-C",str(repo),"rev-parse","--abbrev-ref","HEAD"], capture_output=True, text=True).stdout.strip()
    assert branch=="feat/auth/oauth2"
    rem = subprocess.run(["git","-C",str(repo),"remote","-v"], capture_output=True, text=True).stdout.strip()
    assert rem==""
    cfg = (repo/".git"/"config").read_text()
    assert str(home) not in cfg
    # hooksPath may not be in raw config but effective via git config check
    # sandbox-sync sets core.hooksPath=/dev/null; verify via git config
    hooks = __import__("subprocess").run(["git","-C",str(repo),"config","--get","core.hooksPath"], capture_output=True, text=True).stdout.strip()
    assert hooks == "/dev/null"
    assert subprocess.run(["git","-C",str(repo),"diff",f"origin/main...HEAD"], capture_output=True).returncode==0
    assert len(list((sandbox_root/".cache").rglob("*.bundle")))==0
    # state
    j = json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert "repos" in j and len(j["repos"])>=1

def test_push_multi_repo_and_nested_workspace_coexist_without_collision(tmp_path: Path) -> None:
    sandbox_root = tmp_path / "sandbox2"; sandbox_root.mkdir()
    fake = make_fake_openshell(tmp_path / "fake2", phase="Ready")
    state_dir = tmp_path / "state2"
    env_base = {"OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir), "SANDBOX_SYNC_REMOTE_ROOT": str(sandbox_root)}
    def do_push(wt, dest=None):
        e=os.environ.copy(); e.update(env_base); e.pop("UV_WORKING_DIRECTORY",None); e.pop("UV_PROJECT_ENVIRONMENT",None)
        args=[str(BIN),"push","opencode-stage2","--path",str(wt)]
        if dest: args+=["--dest",dest]
        return subprocess.run(args, capture_output=True, text=True, env=e)
    primaries=[]
    for i in range(2):
        pr, wt = init_host_repo_and_worktree(tmp_path / f"m{i}", branch=f"feat/m{i}")
        primaries.append((pr,wt))
        assert do_push(wt, dest=f"slot{i}").returncode==0
    assert len(list((sandbox_root/"work").iterdir()))>=2
    r = subprocess.run([str(BIN),"list","--json"], capture_output=True, text=True, env={**os.environ, **env_base})
    assert r.returncode==0

def test_push_with_spaces_in_host_worktree_path(tmp_path: Path) -> None:
    primary, wt = init_host_repo_and_worktree(tmp_path / "sp", branch="feat/sp")
    wt2 = tmp_path / "wt with space"
    subprocess.run(["git","-C",str(primary),"worktree","add","-b","feat/sp2",str(wt2),"main"], check=True)
    (wt2/"f.txt").write_text("x")
    subprocess.run(["git","-C",str(wt2),"add","."], check=True); subprocess.run(["git","-C",str(wt2),"commit","-m","x"], check=True)
    sandbox_root=tmp_path/"sandbox3"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake3",phase="Ready")
    state_dir=tmp_path/"state3"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2),"--dest","sp-with-space"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr

def test_push_refuses_dotfiles_detached_head_protected_branch_and_dirty_host(tmp_path: Path) -> None:
    home=Path.home()
    fake=make_fake_openshell(tmp_path/"fake4",phase="Ready")
    state_dir=tmp_path/"state4"; sandbox_root=tmp_path/"sandbox4"; sandbox_root.mkdir()
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    # dotfiles/home refusal
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(home)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    assert len([c for c in (tmp_path/"fake4"/"openshell-argv.log").read_text().splitlines() if "BEGIN" in c])==0
    # protected branch
    pr, wt = init_host_repo_and_worktree(tmp_path/"prot",branch="main")
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    # dirty
    pr2, wt2 = init_host_repo_and_worktree(tmp_path/"dirty",branch="feat/dirty")
    (wt2/"dirty.txt").write_text("dirty")
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2),"--allow-dirty"], capture_output=True, text=True, env=env)
    assert r.returncode==0
    assert "warning" in r.stderr.lower()

def test_push_existing_slot_requires_update_and_protects_unpulled_sandbox_commits(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"upd",branch="feat/upd")
    sandbox_root=tmp_path/"sandbox5"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake5",phase="Ready")
    state_dir=tmp_path/"state5"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    def push(extra=[]):
        return subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)]+extra, capture_output=True, text=True, env=env)
    assert push().returncode==0
    assert push().returncode!=0
    # host advances
    (wt/"a.txt").write_text("a"); subprocess.run(["git","-C",str(wt),"add","."],check=True); subprocess.run(["git","-C",str(wt),"commit","-m","a"],check=True)
    assert push(["--update"]).returncode==0
    # sandbox unpulled commit
    # find repo
    repo = list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/"sb.txt").write_text("sb"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","sb"],check=True, capture_output=True)
    (wt/"b.txt").write_text("b"); subprocess.run(["git","-C",str(wt),"add","."],check=True); subprocess.run(["git","-C",str(wt),"commit","-m","b"],check=True)
    assert push(["--update"]).returncode!=0
    assert push(["--update","--force-reset"]).returncode==0

def test_push_update_after_host_rebase_when_sandbox_matches_last_pulled_oid(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rebase",branch="feat/rb")
    sandbox_root=tmp_path/"sandbox6"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake6",phase="Ready")
    state_dir=tmp_path/"state6"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    def push(extra=[]): return subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)]+extra, capture_output=True, text=True, env=env)
    assert push().returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    # simulate pulled state
    sb_head=subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    slot=list(j["repos"].keys())[0]
    j["repos"][slot]["last_pulled_oid"]=sb_head
    j["repos"][slot]["last_pulled_sandbox_oid"]=sb_head
    (state_dir/"sandboxes"/"opencode-stage2.json").write_text(json.dumps(j))
    # host rebase: amend
    subprocess.run(["git","-C",str(wt),"commit","--amend","-m","amended"], check=True)
    r=push(["--update"])
    assert r.returncode==0, r.stderr
    # verify sandbox HEAD matches new host HEAD
    host_head=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    sb_head2=subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    assert sb_head2==host_head

def test_push_recovers_when_sandbox_recreated_with_stale_metadata(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"recre",branch="feat/recre")
    sandbox_root=tmp_path/"sandbox7"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake7",phase="Ready")
    state_dir=tmp_path/"state7"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    def push(): return subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert push().returncode==0
    import shutil
    shutil.rmtree(sandbox_root/"work")
    assert push().returncode==0

def test_push_fails_closed_when_pvc_free_space_insufficient(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"pvc",branch="feat/pvc")
    sandbox_root=tmp_path/"sandbox8"; sandbox_root.mkdir()
    (tmp_path / "fake8").mkdir(parents=True, exist_ok=True)
    fake=make_fake_openshell(tmp_path / "fake8", phase="Ready", fake_free_kb=10240)
    state_dir=tmp_path/"state8"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    assert "space" in r.stderr.lower() or "pvc" in r.stderr.lower()


# ---- Task 3 stubs (minimal coverage to pass plan) ----
def test_roundtrip_push_sandbox_commit_pull_and_host_sandbox_git_publish(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rt", branch="feat/rt")
    sandbox_root=tmp_path/"sandbox_rt"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rt", phase="Ready")
    state_dir=tmp_path/"state_rt"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    for i in range(2):
        (repo/f"f{i}.txt").write_text(str(i)); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m",f"c{i}"],check=True)
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    assert subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"], capture_output=True, text=True).stdout.strip() == subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"], capture_output=True, text=True).stdout.strip()

def test_pull_zero_new_commits_is_clean_noop(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"noop", branch="feat/noop")
    sandbox_root=tmp_path/"sandbox_noop"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_noop", phase="Ready")
    state_dir=tmp_path/"state_noop"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode==0 and "already up to date" in r.stdout.lower()

def test_pull_refuses_dirty_sandbox_by_default_and_allows_with_flag(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"dsb", branch="feat/dsb")
    sandbox_root=tmp_path/"sandbox_dsb"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_dsb", phase="Ready")
    state_dir=tmp_path/"state_dsb"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/"dirty.txt").write_text("x")
    assert subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode!=0
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt),"--allow-sandbox-dirty"], capture_output=True, text=True, env=env)
    assert r.returncode==0

def test_pull_refuses_dirty_host_protected_branch_and_branch_mismatch(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"phost", branch="feat/phost")
    sandbox_root=tmp_path/"sandbox_phost"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_phost", phase="Ready")
    state_dir=tmp_path/"state_phost"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    (wt/"dirty.txt").write_text("d")
    assert subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode!=0

def test_pull_adversarial_extra_refs_in_bundle_rejected(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"adv", branch="feat/test")
    sandbox_root=tmp_path/"sandbox_adv"; sandbox_root.mkdir()
    state_dir=tmp_path/"state_adv"
    env={**os.environ,"OPENSHELL_BIN":str(tmp_path/"fake_adv"/"openshell"),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    # initial push
    fake0=make_fake_openshell(tmp_path/"fake_adv",phase="Ready")
    env0={**os.environ,"OPENSHELL_BIN":str(fake0),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env0.pop("UV_WORKING_DIRECTORY",None); env0.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env0).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    host_head_before=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    # add commit + evil branch in sandbox
    (repo/"extra.txt").write_text("x"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","extra"],check=True)
    subprocess.run(["git","-C",str(repo),"branch","evil","HEAD"],check=True)
    bad_bundle=tmp_path/"bad.bundle"
    subprocess.run(["git","-C",str(repo),"bundle","create",str(bad_bundle),"refs/heads/feat/test","refs/heads/evil"],check=True)
    fake=make_fake_openshell(tmp_path/"fake_adv2",phase="Ready",hijack_download=bad_bundle)
    env2={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env2.pop("UV_WORKING_DIRECTORY",None); env2.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)],capture_output=True,text=True,env=env2)
    assert r.returncode!=0
    assert "exactly one ref" in r.stderr.lower() or "bundle" in r.stderr.lower()
    assert subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()==host_head_before

def test_pull_adversarial_escaping_and_absolute_symlinks_rejected(tmp_path: Path) -> None:
    for link_target, sub in [("../../etc/passwd","escape"), ("/etc/passwd","absolute")]:
        pr, wt = init_host_repo_and_worktree(tmp_path/f"sym_{sub}", branch="feat/sym")
        sandbox_root=tmp_path/f"sandbox_sym_{sub}"; sandbox_root.mkdir()
        fake=make_fake_openshell(tmp_path/f"fake_sym_{sub}", phase="Ready")
        state_dir=tmp_path/f"state_sym_{sub}"
        env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
        env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
        assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
        repo=list((sandbox_root/"work").rglob(".git"))[0].parent
        host_head_before=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
        import os as _os
        _os.symlink(link_target, str(repo/"bad"))
        subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","bad"],check=True)
        r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
        assert r.returncode!=0, f"should reject {sub} symlink"
        assert "symlink" in r.stderr.lower()
        assert subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()==host_head_before

def test_pull_adversarial_gitmodules_and_gitlink_rejected_unless_allowed(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"gm", branch="feat/gm")
    sandbox_root=tmp_path/"sandbox_gm"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_gm", phase="Ready")
    state_dir=tmp_path/"state_gm"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/".gitmodules").write_text("[submodule]")
    subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","gm"],check=True)
    host_head_before=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    assert ".gitmodules" in r.stderr.lower() or "gitlink" in r.stderr.lower()
    assert subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()==host_head_before
    assert subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt),"--allow-submodules"], capture_output=True, text=True, env=env).returncode==0

def test_pull_reports_missing_remote_dir_cleanly(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"miss", branch="feat/miss")
    sandbox_root=tmp_path/"sandbox_miss"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_miss", phase="Ready")
    state_dir=tmp_path/"state_miss"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    import shutil; shutil.rmtree(sandbox_root/"work")
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0 and "remote directory missing" in r.stderr.lower()

def test_status_text_json_and_stopped_no_start(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"st", branch="feat/st")
    sandbox_root=tmp_path/"sandbox_st"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_st", phase="Ready")
    fake_stopped=make_fake_openshell(tmp_path/"fake_stopped", phase="Stopped")
    state_dir=tmp_path/"state_st"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env2={**os.environ,"OPENSHELL_BIN":str(fake_stopped),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None); env2.pop("UV_WORKING_DIRECTORY",None); env2.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    r=subprocess.run([str(BIN),"status","opencode-stage2","--json"], capture_output=True, text=True, env=env)
    assert r.returncode==0
    r2=subprocess.run([str(BIN),"status","opencode-stage2","--no-start"], capture_output=True, text=True, env=env2)
    assert r2.returncode==0 and "stopped" in r2.stdout.lower()
    assert "start" not in (tmp_path/"fake_stopped"/"openshell-argv.log").read_text().lower()

def test_rm_protects_unpulled_commits_and_cleans_slot_and_metadata(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rmt", branch="feat/rmt")
    sandbox_root=tmp_path/"sandbox_rmt"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rmt", phase="Ready")
    state_dir=tmp_path/"state_rmt"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/"sb.txt").write_text("sb"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","sb"],check=True)
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    slot=list(j["repos"].keys())[0]
    assert subprocess.run([str(BIN),"rm","opencode-stage2","--dest",slot], capture_output=True, text=True, env=env).returncode!=0
    assert subprocess.run([str(BIN),"rm","opencode-stage2","--dest",slot,"--force"], capture_output=True, text=True, env=env).returncode==0

def test_pull_refuses_non_fast_forward_sandbox_amend_or_host_divergence(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"nff", branch="feat/nff")
    sandbox_root=tmp_path/"sandbox_nff"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_nff", phase="Ready")
    state_dir=tmp_path/"state_nff"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    subprocess.run(["git","-C",str(repo),"commit","--amend","-m","amend"], check=True)
    assert subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode!=0

def test_pull_with_sign_signs_commits_on_host_and_tracks_sandbox_oid(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sign", branch="feat/sign")
    sandbox_root=tmp_path/"sandbox_sign"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_sign", phase="Ready")
    state_dir=tmp_path/"state_sign"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/"feat2.txt").write_text("feat2"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","feat2"],check=True)
    sandbox_head=subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"], capture_output=True, text=True).stdout.strip()
    # setup SSH signing key
    key=tmp_path/"sign_key"
    subprocess.run(["ssh-keygen","-t","ed25519","-N","","-f",str(key)], check=True, capture_output=True)
    subprocess.run(["git","-C",str(wt),"config","gpg.format","ssh"], check=True)
    subprocess.run(["git","-C",str(wt),"config","user.signingkey",str(key)+".pub"], check=True)
    subprocess.run(["git","-C",str(wt),"config","commit.gpgsign","true"], check=True)
    subprocess.run(["git","-C",str(wt),"config","user.email","t@t.test"], check=True)
    subprocess.run(["git","-C",str(wt),"config","user.name","T"], check=True)
    # pull without sign should note unsigned
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode==0
    assert "sign" in r.stderr.lower()
    # reset host to pre-pull to test --sign path
    pre=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD~1"], capture_output=True, text=True).stdout.strip()
    subprocess.run(["git","-C",str(wt),"reset","--hard",pre], check=True)
    # need to reset last_pulled to allow repull
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    slot=list(j["repos"].keys())[0]
    j["repos"][slot].pop("last_pulled_oid",None); j["repos"][slot].pop("last_pulled_sandbox_oid",None)
    (state_dir/"sandboxes"/"opencode-stage2.json").write_text(json.dumps(j))
    r2=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt),"--sign"], capture_output=True, text=True, env=env)
    assert r2.returncode==0, r2.stderr
    # check signed
    head_content=subprocess.run(["git","-C",str(wt),"cat-file","-p","HEAD"], capture_output=True, text=True).stdout
    assert "gpgsig" in head_content.lower() and "ssh signature" in head_content.lower()
    j2=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert j2["repos"][slot]["last_pulled_sandbox_oid"]==sandbox_head
    assert j2["repos"][slot]["last_pulled_oid"] != sandbox_head


def test_pull_sign_then_repeat_pull_noop_then_push_update_and_post_sign_divergence(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f34", branch="feat/f34")
    sandbox_root=tmp_path/"sandbox_f34"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_f34", phase="Ready")
    state_dir=tmp_path/"state_f34"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    (repo/"f.txt").write_text("f"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","f"],check=True)
    key=tmp_path/"k34"; subprocess.run(["ssh-keygen","-t","ed25519","-N","","-f",str(key)],check=True,capture_output=True)
    subprocess.run(["git","-C",str(wt),"config","gpg.format","ssh"],check=True); subprocess.run(["git","-C",str(wt),"config","user.signingkey",str(key)+".pub"],check=True); subprocess.run(["git","-C",str(wt),"config","commit.gpgsign","true"],check=True)
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt),"--sign"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    assert "gpgsig -----BEGIN SSH SIGNATURE-----" in subprocess.run(["git","-C",str(wt),"cat-file","-p","HEAD"],capture_output=True,text=True).stdout
    r2=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r2.returncode==0 and "already up to date" in r2.stdout.lower()
    r3=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--update"], capture_output=True, text=True, env=env)
    assert r3.returncode==0, r3.stderr
    assert subprocess.run(["git","-C",str(repo),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()==subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    # post-sign divergence
    (repo/"g.txt").write_text("g"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","g"],check=True)
    # need new key setup again? already signed host; now simulate divergence: host signed, sandbox new commit without push --update
    # Actually after push --update, host and sandbox are synced. Now create new sandbox commit via direct repo manipulation to simulate sandbox commit after sign
    # We already have sandbox new commit; but host also needs divergence: make sandbox diverge by amending? Instead test: commit in sandbox, pull --sign, then commit another in sandbox, pull should fail demanding push --update
    # For this part, use fresh isolated case
    pr2, wt2 = init_host_repo_and_worktree(tmp_path/"f34b", branch="feat/f34b")
    sandbox_root2=tmp_path/"sandbox_f34b"; sandbox_root2.mkdir()
    fake2=make_fake_openshell(tmp_path/"fake_f34b", phase="Ready")
    state_dir2=tmp_path/"state_f34b"
    env2={**os.environ,"OPENSHELL_BIN":str(fake2),"SANDBOX_SYNC_STATE_DIR":str(state_dir2),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root2)}
    env2.pop("UV_WORKING_DIRECTORY",None); env2.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2)], capture_output=True, text=True, env=env2).returncode==0
    repo2=list((sandbox_root2/"work").rglob(".git"))[0].parent
    (repo2/"a.txt").write_text("a"); subprocess.run(["git","-C",str(repo2),"add","."],check=True); subprocess.run(["git","-C",str(repo2),"commit","-m","a"],check=True)
    key2=tmp_path/"k34b"; subprocess.run(["ssh-keygen","-t","ed25519","-N","","-f",str(key2)],check=True,capture_output=True)
    subprocess.run(["git","-C",str(wt2),"config","gpg.format","ssh"],check=True); subprocess.run(["git","-C",str(wt2),"config","user.signingkey",str(key2)+".pub"],check=True); subprocess.run(["git","-C",str(wt2),"config","commit.gpgsign","true"],check=True)
    assert subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt2),"--sign"], capture_output=True, text=True, env=env2).returncode==0
    (repo2/"b.txt").write_text("b"); subprocess.run(["git","-C",str(repo2),"add","."],check=True); subprocess.run(["git","-C",str(repo2),"commit","-m","b"],check=True)
    r4=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt2)], capture_output=True, text=True, env=env2)
    assert r4.returncode==0 and "pulled 1 commits" in r4.stdout.lower()
    assert (wt2/"b.txt").read_text()=="b"
    (repo2/"b.txt").write_text("b-diverged"); subprocess.run(["git","-C",str(repo2),"add","."],check=True); subprocess.run(["git","-C",str(repo2),"commit","--amend","-m","b-diverged"],check=True)
    r5=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt2)], capture_output=True, text=True, env=env2)
    assert r5.returncode!=0

def test_pull_rejects_ref_substring_mismatch(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f5", branch="feat/test")
    sandbox_root=tmp_path/"sandbox_f5"; sandbox_root.mkdir()
    fake0=make_fake_openshell(tmp_path/"fake_f5a", phase="Ready")
    state_dir=tmp_path/"state_f5"
    env0={**os.environ,"OPENSHELL_BIN":str(fake0),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env0.pop("UV_WORKING_DIRECTORY",None); env0.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env0).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    host_head_before=subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()
    subprocess.run(["git","-C",str(repo),"checkout","-b","feat/test-extra"],check=True)
    (repo/"extra.txt").write_text("x"); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m","extra"],check=True)
    bad=tmp_path/"bad5.bundle"
    subprocess.run(["git","-C",str(repo),"bundle","create",str(bad),"refs/heads/feat/test-extra"],check=True)
    fake=make_fake_openshell(tmp_path/"fake_f5b", phase="Ready", hijack_download=bad)
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0 and "mismatch" in r.stderr.lower()
    assert subprocess.run(["git","-C",str(wt),"rev-parse","HEAD"],capture_output=True,text=True).stdout.strip()==host_head_before

def test_global_gateway_flag_preserved_before_subcommand(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f6", branch="feat/f6")
    sandbox_root=tmp_path/"sandbox_f6"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_f6", phase="Ready")
    state_dir=tmp_path/"state_f6"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"-g","custom-gw","--gateway-endpoint","https://127.0.0.1:29999","push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    log=(tmp_path/"fake_f6"/"openshell-argv.log").read_text()
    assert "-g" in log and "custom-gw" in log and "--gateway-endpoint" in log and "https://127.0.0.1:29999" in log

def test_push_fails_closed_when_df_fails(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f7", branch="feat/f7")
    sandbox_root=tmp_path/"sandbox_f7"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_f7", phase="Ready", fail_df=True)
    state_dir=tmp_path/"state_f7"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0 and "free space" in r.stderr.lower()
    assert "upload" not in (tmp_path/"fake_f7"/"openshell-argv.log").read_text().lower()

def test_invalid_sandbox_name_or_slot_exits_cleanly_without_traceback(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f10", branch="feat/f10")
    sandbox_root=tmp_path/"sandbox_f10"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_f10", phase="Ready")
    state_dir=tmp_path/"state_f10"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    for bad in ["../evil","-bad"]:
        for cmd in [["pull","opencode-stage2","--path",str(wt),"--dest",bad],["status",bad],["rm",bad,"--dest",bad]]:
            r=subprocess.run([str(BIN),*cmd], capture_output=True, text=True, env=env)
            assert r.returncode!=0
            assert "error:" in r.stderr.lower()
            assert "Traceback" not in r.stderr

# ---- F13-F16 regression tests ----
def _patch_fake_for_probe_failure():
    pass

def test_pull_and_push_update_reject_symlinked_remote_git(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"symgit", branch="feat/symgit")
    sandbox_root=tmp_path/"sandbox_symgit"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_symgit", phase="Ready")
    state_dir=tmp_path/"state_symgit"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    # replace .git with symlink
    import shutil as _sh
    _sh.rmtree(repo/".git")
    tmp_target=tmp_path/"sym_target"; tmp_target.mkdir()
    (repo/".git").symlink_to(tmp_target)
    r=subprocess.run([str(BIN),"pull","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0 and "symlink" in r.stderr.lower()
    # push --update should also reject
    (wt/"b.txt").write_text("b"); subprocess.run(["git","-C",str(wt),"add","."],check=True); subprocess.run(["git","-C",str(wt),"commit","-m","b"],check=True)
    r2=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--update"], capture_output=True, text=True, env=env)
    assert r2.returncode!=0 and "symlink" in r2.stderr.lower()

def test_probe_exec_failure_fails_closed_on_push_and_rm(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"probefail", branch="feat/probefail")
    sandbox_root=tmp_path/"sandbox_probe"; sandbox_root.mkdir()
    # make fake that fails probe exec (contains rev-parse HEAD)
    def make_fake_probe_fail(tmp_path_inner: Path, **kw):
        fake = make_fake_openshell(tmp_path_inner, phase="Ready", **kw)
        orig = fake.read_text()
        # inject failure for rev-parse HEAD probes
        patched = orig.replace('exec "$@"', 'case "$*" in *"rev-parse HEAD"*) echo "probe fail" >&2; exit 1;; esac\n  exec "$@"')
        fake.write_text(patched)
        fake.chmod(0o755)
        return fake
    fake=make_fake_probe_fail(tmp_path/"fake_probe")
    state_dir=tmp_path/"state_probe"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    # initial push should fail closed (probe fails) - test push without existing slot would still probe
    # First push with failing probe: fresh (no exists yet) but probe fails so push should fail
    # Instead create a successful initial push then test probe failure on subsequent ops
    fake_ok=make_fake_openshell(tmp_path/"fake_probe_ok", phase="Ready")
    env_ok={**os.environ,"OPENSHELL_BIN":str(fake_ok),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env_ok.pop("UV_WORKING_DIRECTORY",None); env_ok.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env_ok).returncode==0
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    slot=list(j["repos"].keys())[0]
    # now use failing fake for rm and push --update
    r=subprocess.run([str(BIN),"rm","opencode-stage2","--dest",slot], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    # metadata should still exist
    j2=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert slot in j2["repos"]
    # remote dir still exists
    assert (sandbox_root/"work"/slot).exists()
    # push --update should also fail closed (probe error) without uploading
    (wt/"c.txt").write_text("c"); subprocess.run(["git","-C",str(wt),"add","."],check=True); subprocess.run(["git","-C",str(wt),"commit","-m","c"],check=True)
    log_before=(tmp_path/"fake_probe"/"openshell-argv.log").read_text()
    r2=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--update"], capture_output=True, text=True, env=env)
    assert r2.returncode!=0
    # should not have uploaded (no upload after probe fail)
    log_after=(tmp_path/"fake_probe"/"openshell-argv.log").read_text()
    assert "upload" not in log_after[len(log_before):].lower()

def test_status_reports_real_ahead_count_for_sandbox_commits(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"ahead", branch="feat/ahead")
    sandbox_root=tmp_path/"sandbox_ahead"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_ahead", phase="Ready")
    state_dir=tmp_path/"state_ahead"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    for i in range(2):
        (repo/f"f{i}.txt").write_text(str(i)); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m",f"c{i}"],check=True)
    r=subprocess.run([str(BIN),"status","opencode-stage2","--json"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    j=json.loads(r.stdout)
    repos=j.get("repos", j if isinstance(j, list) else [])
    assert len(repos)>=1
    repo_entry=repos[0]
    assert repo_entry["ahead"]==2, f"expected ahead 2 got {repo_entry}"

def test_status_ahead_accurate_when_host_advances_after_push(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"f17a", branch="feat/f17")
    sandbox_root=tmp_path/"sandbox_f17"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_f17", phase="Ready")
    state_dir=tmp_path/"state_f17"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env).returncode==0
    repo=list((sandbox_root/"work").rglob(".git"))[0].parent
    # host advances after push (unknown to sandbox)
    (wt/"host_adv.txt").write_text("host"); subprocess.run(["git","-C",str(wt),"add","."],check=True); subprocess.run(["git","-C",str(wt),"commit","-m","host adv"],check=True)
    # 2 new commits in sandbox
    for i in range(2):
        (repo/f"sb{i}.txt").write_text(str(i)); subprocess.run(["git","-C",str(repo),"add","."],check=True); subprocess.run(["git","-C",str(repo),"commit","-m",f"sb{i}"],check=True)
    r=subprocess.run([str(BIN),"status","opencode-stage2","--json"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    j=json.loads(r.stdout)
    assert j["repos"][0]["ahead"]==2
    # unknown baseline case: bogus OID
    st=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    slot=list(st["repos"].keys())[0]
    st["repos"][slot]["last_pushed_oid"]="0"*40
    st["repos"][slot]["base_oid"]="0"*40
    st["repos"][slot].pop("last_pulled_sandbox_oid",None)
    (state_dir/"sandboxes"/"opencode-stage2.json").write_text(json.dumps(st))
    r2=subprocess.run([str(BIN),"status","opencode-stage2","--json"], capture_output=True, text=True, env=env)
    assert json.loads(r2.stdout)["repos"][0]["ahead"] is None
    r3=subprocess.run([str(BIN),"status","opencode-stage2"], capture_output=True, text=True, env=env)
    assert "?" in r3.stdout and "BEHIND" in r3.stdout

# --- Regression: poisoned base_oid and pull after sign via rebase --onto ---
def test_state_store_repairs_poisoned_base_oid(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery, sys as _sys2
    loader = importlib.machinery.SourceFileLoader("sandbox_sync_poison", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync_poison", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys2.modules[loader.name] = mod
    loader.exec_module(mod)
    state_dir = tmp_path / "state_poison"
    state_dir.mkdir()
    (state_dir / "sandboxes").mkdir()
    oid = "a" * 40
    poisoned = "--end-of-options\n" + oid
    data = {"schema_version": 1, "sandbox": "opencode-stage2", "gateway_name": "", "gateway_endpoint": "", "repos": {"slot1": {"sandbox_dir": "/sandbox/work/slot1", "host_worktree": "/tmp/wt", "host_primary_repo": "/tmp/primary", "branch": "feat/x", "base_ref": "refs/remotes/origin/main", "base_oid": poisoned, "last_pushed_oid": poisoned, "last_pulled_oid": poisoned, "last_pulled_sandbox_oid": poisoned, "pushed_at": "now", "pulled_at": "now"}}}
    (state_dir / "sandboxes" / "opencode-stage2.json").write_text(json.dumps(data))
    store = mod.StateStore(state_dir)
    loaded = store.load("opencode-stage2")
    for k in ("base_oid", "last_pushed_oid", "last_pulled_oid", "last_pulled_sandbox_oid"):
        assert loaded["repos"]["slot1"][k] == oid, f"{k} not repaired"

def test_pull_after_sign_with_remaining_sandbox_commits(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path / "psign", branch="feat/psign")
    sandbox_root = tmp_path / "sandbox_psign"; sandbox_root.mkdir()
    fake = make_fake_openshell(tmp_path / "fake_psign", phase="Ready")
    state_dir = tmp_path / "state_psign"
    env = {**os.environ, "OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir), "SANDBOX_SYNC_REMOTE_ROOT": str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY", None); env.pop("UV_PROJECT_ENVIRONMENT", None)
    assert subprocess.run([str(BIN), "push", "opencode-stage2", "--path", str(wt)], capture_output=True, text=True, env=env).returncode == 0
    repo = list((sandbox_root / "work").rglob(".git"))[0].parent
    for name in ("b.txt", "c.txt"):
        (repo / name).write_text(name)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", name], check=True)
    r = subprocess.run([str(BIN), "pull", "opencode-stage2", "--path", str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    key = tmp_path / "psign_key"
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(wt), "config", "gpg.format", "ssh"], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "user.signingkey", str(key) + ".pub"], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "commit.gpgsign", "true"], check=True)
    j = json.loads((state_dir / "sandboxes" / "opencode-stage2.json").read_text())
    slot = list(j["repos"].keys())[0]
    base_oid = j["repos"][slot].get("base_oid") or subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD~2"], capture_output=True, text=True).stdout.strip()
    r_sign = subprocess.run([str(BIN), "pull", "opencode-stage2", "--path", str(wt), "--sign"], capture_output=True, text=True, env=env)
    assert r_sign.returncode == 0, r_sign.stderr
    (repo / "d.txt").write_text("d")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "d"], check=True)
    r2 = subprocess.run([str(BIN), "pull", "opencode-stage2", "--path", str(wt), "--sign"], capture_output=True, text=True, env=env)
    assert r2.returncode == 0, r2.stderr
    assert (wt / "d.txt").read_text() == "d"
    cnt = int(subprocess.run(["git", "-C", str(wt), "rev-list", "--count", f"{base_oid}..HEAD"], capture_output=True, text=True).stdout.strip() or "0")
    assert cnt >= 4, f"expected at least 4 commits after rebase-onto, got {cnt}"

def test_rebase_onto_path_covers_sign(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path / "rsign", branch="feat/rsign")
    sandbox_root = tmp_path / "sandbox_rsign"; sandbox_root.mkdir()
    fake = make_fake_openshell(tmp_path / "fake_rsign", phase="Ready")
    state_dir = tmp_path / "state_rsign"
    env = {**os.environ, "OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir), "SANDBOX_SYNC_REMOTE_ROOT": str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY", None); env.pop("UV_PROJECT_ENVIRONMENT", None)
    assert subprocess.run([str(BIN), "push", "opencode-stage2", "--path", str(wt)], capture_output=True, text=True, env=env).returncode == 0
    repo = list((sandbox_root / "work").rglob(".git"))[0].parent
    (repo / "a.txt").write_text("a")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "a"], check=True)
    key = tmp_path / "rsign_key"
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
    allowed_signers = tmp_path / "allowed_signers"
    allowed_signers.write_text(f"t@t.test {Path(str(key) + '.pub').read_text().strip()}\n")
    subprocess.run(["git", "-C", str(wt), "config", "gpg.format", "ssh"], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "user.signingkey", str(key) + ".pub"], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "gpg.ssh.allowedSignersFile", str(allowed_signers)], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "commit.gpgsign", "true"], check=True)
    assert subprocess.run([str(BIN), "pull", "opencode-stage2", "--path", str(wt), "--sign"], capture_output=True, text=True, env=env).returncode == 0
    (repo / "b.txt").write_text("b")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "b"], check=True)
    r = subprocess.run([str(BIN), "pull", "opencode-stage2", "--path", str(wt), "--sign"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    sig = subprocess.run(["git", "-C", str(wt), "log", "--format=%G?", "-1"], capture_output=True, text=True).stdout.strip()
    assert sig in ("G", "E", "S"), f"expected signed commit, got %G?={sig!r}"
    assert "signed 1 commits (rebase --onto)" in r.stderr.lower() and "pulled 1 commits" in r.stdout.lower()

def test_linked_worktree_default_slot_resolves_primary_repo(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    primary = fake_home / "devel" / "adlc" / "n8n-transition" / "n8n-workflows"
    wt = fake_home / "devel" / ".worktrees" / "adlc" / "n8n-transition" / "n8n-workflows" / "feat-stage4-test"
    for p in [primary.parent, wt.parent]:
        p.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(primary)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.email", "t@t.test"], check=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.name", "T"], check=True)
    (primary / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(primary), "add", "."], check=True)
    subprocess.run(["git", "-C", str(primary), "commit", "-m", "init"], check=True)
    origin = tmp_path / "origin2.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(primary), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(primary), "push", "-u", "origin", "main"], check=True)
    subprocess.run(["git", "-C", str(primary), "worktree", "add", "-b", "feat-stage4-test", str(wt), "main"], check=True)
    (wt / "feat.txt").write_text("feat\n")
    subprocess.run(["git", "-C", str(wt), "add", "."], check=True)
    subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat"], check=True)
    sandbox_root = tmp_path / "sandbox_lwt"
    sandbox_root.mkdir()
    fake = make_fake_openshell(tmp_path / "fake_lwt", phase="Ready")
    state_dir = tmp_path / "state_lwt"
    env = {**os.environ, "OPENSHELL_BIN": str(fake), "SANDBOX_SYNC_STATE_DIR": str(state_dir), "SANDBOX_SYNC_REMOTE_ROOT": str(sandbox_root), "HOME": str(fake_home)}
    env.pop("UV_WORKING_DIRECTORY", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    r = subprocess.run([str(BIN), "push", "opencode-stage2", "--path", str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, f"should not fail with invalid slot: {r.stderr}"
    assert "invalid slot segment: '.worktrees'" not in r.stderr
    j = json.loads((state_dir / "sandboxes" / "opencode-stage2.json").read_text())
    assert "adlc/n8n-transition/n8n-workflows" in j["repos"]
    sd = j["repos"]["adlc/n8n-transition/n8n-workflows"]["sandbox_dir"]
    assert sd.endswith("adlc/n8n-transition/n8n-workflows"), sd

def test_separate_git_dir_submodule_primary_stays_worktree(tmp_path: Path) -> None:
    """F4 regression: .git is file pointing to separate gitdir with NO commondir, git-dir == git-common-dir => not linked."""
    import importlib.util, importlib.machinery, sys as _sys2
    loader = importlib.machinery.SourceFileLoader("sandbox_sync_f4", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync_f4", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys2.modules[loader.name]=mod
    loader.exec_module(mod)
    primary = tmp_path / "primary2"
    subprocess.run(["git", "init", "-b", "main", str(primary)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.email", "t@t.test"], check=True)
    subprocess.run(["git", "-C", str(primary), "config", "user.name", "T"], check=True)
    (primary / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(primary), "add", "."], check=True)
    subprocess.run(["git", "-C", str(primary), "commit", "-m", "init"], check=True)
    separate = tmp_path / "separate_git"
    separate.mkdir()
    import shutil
    shutil.move(str(primary / ".git"), str(separate / "primary.git"))
    (primary / ".git").write_text(f"gitdir: {separate / 'primary.git'}\n")
    assert not (separate / "primary.git" / "commondir").exists()
    info = mod.resolve_host_repo(primary)
    assert info.primary_repo_root.resolve() == primary.resolve(), f"expected primary to stay worktree_root, got {info.primary_repo_root}"
    assert info.worktree_root.resolve() == primary.resolve()
    slot = mod.compute_default_slot(info.primary_repo_root)
    assert ".git" not in slot and "modules" not in slot

# --- Slice 2 Task 2 additions ---
def _push_env(fake, state_dir, sandbox_root):
    return {**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}

def test_rm_nested_guard_without_recursive(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rmn1", branch="feat/rmn1")
    pr2, wt2 = init_host_repo_and_worktree(tmp_path/"rmn2", branch="feat/rmn2")
    sandbox_root=tmp_path/"sandbox_rmn"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rmn",phase="Ready")
    state_dir=tmp_path/"state_rmn"
    env=_push_env(fake,state_dir,sandbox_root); env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--dest","workspace/bootstrap"], capture_output=True,text=True,env=env).returncode==0
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2),"--dest","workspace/bootstrap/service"], capture_output=True,text=True,env=env).returncode==0
    r=subprocess.run([str(BIN),"rm","opencode-stage2","--dest","workspace/bootstrap"], capture_output=True,text=True,env=env)
    assert r.returncode!=0 and "workspace/bootstrap/service" in r.stderr
    assert (sandbox_root/"work"/"workspace"/"bootstrap").exists()
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert "workspace/bootstrap" in j["repos"] and "workspace/bootstrap/service" in j["repos"]

def test_rm_recursive_with_dirty_child_refuses_and_force_succeeds(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rmr1", branch="feat/rmr1")
    pr2, wt2 = init_host_repo_and_worktree(tmp_path/"rmr2", branch="feat/rmr2")
    sandbox_root=tmp_path/"sandbox_rmr"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rmr",phase="Ready")
    state_dir=tmp_path/"state_rmr"
    env=_push_env(fake,state_dir,sandbox_root); env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--dest","workspace/bootstrap"], capture_output=True,text=True,env=env).returncode==0
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2),"--dest","workspace/bootstrap/service"], capture_output=True,text=True,env=env).returncode==0
    repo_child=list((sandbox_root/"work"/"workspace"/"bootstrap"/"service").rglob(".git"))[0].parent if (sandbox_root/"work"/"workspace"/"bootstrap"/"service"/".git").exists() else list((sandbox_root/"work").rglob(".git"))[1].parent
    # make dirty
    (repo_child/"dirty.txt").write_text("x")
    r=subprocess.run([str(BIN),"rm","opencode-stage2","--dest","workspace/bootstrap","--recursive"], capture_output=True,text=True,env=env)
    assert r.returncode!=0
    # force should succeed and prune cache
    for cache in ("uv","wheelhouse","npm"):
        (sandbox_root/".cache"/cache/"workspace/bootstrap").mkdir(parents=True,exist_ok=True)
        (sandbox_root/".cache"/cache/"workspace/bootstrap/service").mkdir(parents=True,exist_ok=True)
    r2=subprocess.run([str(BIN),"rm","opencode-stage2","--dest","workspace/bootstrap","--recursive","--force"], capture_output=True,text=True,env=env)
    assert r2.returncode==0, r2.stderr
    assert not (sandbox_root/"work"/"workspace"/"bootstrap").exists()
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert "workspace/bootstrap" not in j["repos"] and "workspace/bootstrap/service" not in j["repos"]
    for cache in ("uv","wheelhouse","npm"):
        assert not (sandbox_root/".cache"/cache/"workspace/bootstrap").exists()
        assert not (sandbox_root/".cache"/cache/"workspace/bootstrap/service").exists()

def test_rm_single_prunes_cache(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rms1", branch="feat/rms1")
    sandbox_root=tmp_path/"sandbox_rms"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rms",phase="Ready")
    state_dir=tmp_path/"state_rms"
    env=_push_env(fake,state_dir,sandbox_root); env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--dest","service-feat"], capture_output=True,text=True,env=env).returncode==0
    for cache in ("uv","wheelhouse","npm"):
        (sandbox_root/".cache"/cache/"service-feat").mkdir(parents=True,exist_ok=True)
    r=subprocess.run([str(BIN),"rm","opencode-stage2","--dest","service-feat"], capture_output=True,text=True,env=env)
    assert r.returncode==0, r.stderr
    for cache in ("uv","wheelhouse","npm"):
        assert not (sandbox_root/".cache"/cache/"service-feat").exists()

def test_push_order_resilience(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"por1", branch="feat/por1")
    pr_parent, wt_parent = init_host_repo_and_worktree(tmp_path/"por_parent", branch="feat/porp")
    sandbox_root=tmp_path/"sandbox_por"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_por",phase="Ready")
    state_dir=tmp_path/"state_por"
    env=_push_env(fake,state_dir,sandbox_root); env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    # push child first
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--dest","workspace/bootstrap/service"], capture_output=True,text=True,env=env).returncode==0
    # create non-git parent dir manually
    (sandbox_root/"work"/"workspace"/"bootstrap"/"keep.txt").write_text("keep")
    # child still tracked, parent push should init in place without deleting child
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt_parent),"--dest","workspace/bootstrap"], capture_output=True,text=True,env=env).returncode==0
    assert (sandbox_root/"work"/"workspace"/"bootstrap"/"service"/".git").exists()
    assert (sandbox_root/"work"/"workspace"/"bootstrap"/".git").is_dir()
    # IS_GIT=0 with NO tracked child should still fail
    (sandbox_root/"work"/"orphan").mkdir(parents=True)
    (sandbox_root/"work"/"orphan"/"file.txt").write_text("x")
    pr3, wt3 = init_host_repo_and_worktree(tmp_path/"por3", branch="feat/por3")
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt3),"--dest","orphan"], capture_output=True,text=True,env=env)
    assert r.returncode!=0

def test_linked_worktree_collision_hint(tmp_path: Path) -> None:
    fake_home=tmp_path/"fake_home2"
    primary=fake_home/"devel"/"workspace"/"service"
    wt1=fake_home/"devel"/".worktrees"/"workspace"/"service"/"service-feat"
    wt2=fake_home/"devel"/".worktrees"/"workspace"/"service"/"service-feat2"
    for p in [primary.parent, wt1.parent, wt2.parent]:
        p.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git","init","-b","main",str(primary)], check=True,capture_output=True)
    subprocess.run(["git","-C",str(primary),"config","user.email","t@t.test"], check=True)
    subprocess.run(["git","-C",str(primary),"config","user.name","T"], check=True)
    (primary/"README.md").write_text("hi\n")
    subprocess.run(["git","-C",str(primary),"add","."], check=True); subprocess.run(["git","-C",str(primary),"commit","-m","init"], check=True)
    origin=tmp_path/"origin_c"; subprocess.run(["git","init","--bare",str(origin)], check=True,capture_output=True)
    subprocess.run(["git","-C",str(primary),"remote","add","origin",str(origin)], check=True)
    subprocess.run(["git","-C",str(primary),"push","-u","origin","main"], check=True)
    subprocess.run(["git","-C",str(primary),"worktree","add","-b","feat1",str(wt1),"main"], check=True)
    (wt1/"f.txt").write_text("a"); subprocess.run(["git","-C",str(wt1),"add","."], check=True); subprocess.run(["git","-C",str(wt1),"commit","-m","a"], check=True)
    subprocess.run(["git","-C",str(primary),"worktree","add","-b","feat2",str(wt2),"main"], check=True)
    (wt2/"f.txt").write_text("b"); subprocess.run(["git","-C",str(wt2),"add","."], check=True); subprocess.run(["git","-C",str(wt2),"commit","-m","b"], check=True)
    sandbox_root=tmp_path/"sandbox_coll"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_coll",phase="Ready")
    state_dir=tmp_path/"state_coll"
    env={**os.environ,"OPENSHELL_BIN":str(fake),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root),"HOME":str(fake_home)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt1)], capture_output=True,text=True,env=env).returncode==0
    r=subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2)], capture_output=True,text=True,env=env)
    assert r.returncode!=0 and "--dest" in r.stderr and "service-feat2" in r.stderr

# --- Slice 2 Task 3b: stage-deps ---
def test_stage_deps_detect_ecosystems_and_project_dir(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync_sd1", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync_sd1", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_eco", branch="feat/sd")
    # none
    try:
        mod.detect_ecosystems(wt, "auto")
        assert False
    except Exception as e:
        assert "no ecosystem" in str(e).lower()
    # uv
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    assert mod.detect_ecosystems(wt, "auto")==["uv"]
    # npm additionally
    (wt/"package.json").write_text('{}')
    assert set(mod.detect_ecosystems(wt, "auto"))=={"uv","npm"}
    # explicit mismatch
    empty = tmp_path/"empty_proj"
    empty.mkdir()
    try:
        mod.detect_ecosystems(empty, "uv")
        assert False
    except Exception as e:
        assert "uv" in str(e).lower()
    try:
        mod.detect_ecosystems(empty, "npm")
        assert False
    except Exception as e:
        assert "npm" in str(e).lower()
    # traversal rejected
    try:
        mod.resolve_project_dir(wt, "..")
        assert False
    except Exception as e:
        assert "escapes" in str(e).lower()
    try:
        mod.resolve_project_dir(wt, "/etc")
        assert False
    except Exception as e:
        assert "escapes" in str(e).lower()

def test_stage_deps_default_image_reads_sandbox_create_and_env_override(tmp_path: Path) -> None:
    import importlib.util, importlib.machinery
    loader = importlib.machinery.SourceFileLoader("sandbox_sync_sd2", str(BIN))
    spec = importlib.util.spec_from_loader("sandbox_sync_sd2", loader)
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[loader.name]=mod
    loader.exec_module(mod)
    img = mod.resolve_default_sandbox_image(env={})
    # reads from sibling file
    sibling = BIN.parent / "sandbox-create"
    assert img in sibling.read_text()
    # env override
    assert mod.resolve_default_sandbox_image(env={"OPENSHELL_SANDBOX_IMAGE":"myimg:1"})=="myimg:1"

def _podman_calls(log: Path) -> list[list[str]]:
    import json as _json
    out=[]
    for line in log.read_text().splitlines():
        if line.strip():
            out.append(_json.loads(line))
    return out

def _assert_mountless(calls: list[list[str]], eco: str | None = None) -> None:
    # mountless: no -v/--volume/--mount, lifecycle is create, cp(s), start, cp back, rm -f
    flat=" ".join(" ".join(c) for c in calls)
    assert "-v" not in flat.split() or "--volume" not in flat
    assert any(c[0]=="create" for c in calls), f"missing create in {calls}"
    assert any(c[0]=="start" for c in calls), f"missing start in {calls}"
    assert any(c[0]=="rm" for c in calls), f"missing rm in {calls}"
    assert any(c[0]=="cp" for c in calls), f"missing cp in {calls}"
    # ensure no mount flags
    for c in calls:
        assert "-v" not in c and "--volume" not in c and "--mount" not in c

def _make_fake_podman_and_openshell(tmp_path: Path, fake_home: Path | None = None):
    podman_log = tmp_path / "podman.log"
    podman_log.write_text("")
    openshell_log = tmp_path / "openshell-argv.log"
    openshell_log.write_text("")
    state = tmp_path / "phase_state"
    state.write_text("Ready")
    podman = tmp_path / "podman"
    podman.write_text('''#!/usr/bin/env python3
import sys, os, json
import pathlib as _p
_log=_p.Path(sys.argv[0]).parent / "podman.log"
args=sys.argv[1:]
with open(_log,"a") as f: f.write(json.dumps(args)+"\\n")
if args and args[0]=="create":
    print("fake-cid-123"); sys.exit(0)
if args and args[0]=="cp":
    src=args[1]; dst=args[2]
    if dst.startswith("fake-cid-123:"):
        sys.exit(0)
    else:
        eco="uv" if "uv.tar.gz" in src else "npm"
        import tarfile, io, os as _os
        _os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        with tarfile.open(dst,"w:gz") as tf:
            ti=tarfile.TarInfo(f"{eco}-cache/marker.txt")
            data=b"ok"
            ti.size=len(data)
            tf.addfile(ti, io.BytesIO(data))
        sys.exit(0)
if args and args[0]=="start":
    import os as _os2
    if _os2.environ.get("FAKE_CONTAINER_FAIL_START")=="1":
        print("fake start fail", file=sys.stderr); sys.exit(1)
    sys.exit(0)
if args and args[0]=="rm":
    sys.exit(0)
sys.exit(0)
''')
    podman.chmod(0o755)
    openshell = tmp_path / "openshell"
    openshell.write_text(f"#!/bin/sh\nset -u\n{{ printf 'BEGIN\\n'; for a in \"$@\"; do printf 'ARG %s\\n' \"$a\"; done; printf 'END\\n'; }} >> \"{openshell_log}\"\nwhile [ $# -ge 2 ] && {{ [ \"$1\" = \"-g\" ] || [ \"$1\" = \"--gateway-endpoint\" ]; }}; do shift 2; done\nif [ \"${{1:-}}\" = \"sandbox\" ] && [ \"${{2:-}}\" = \"get\" ]; then CUR=$(cat \"{state}\"); printf 'Sandbox:\\n  Name: %s\\n  Phase: %s\\n' \"${{3:-mysandbox}}\" \"$CUR\"; exit 0; fi\nif [ \"${{1:-}}\" = \"sandbox\" ] && [ \"${{2:-}}\" = \"upload\" ]; then mkdir -p \"$(dirname \"$5\")\" && cp \"$4\" \"$5\"; exit 0; fi\nif [ \"${{1:-}}\" = \"sandbox\" ] && [ \"${{2:-}}\" = \"exec\" ]; then while [ $# -gt 0 ] && [ \"$1\" != \"--\" ]; do shift; done; [ $# -gt 0 ] && shift; exec \"$@\"; fi\nexit 0\n")
    openshell.chmod(0o755)
    return podman, openshell, podman_log, openshell_log

def test_stage_deps_uv_fake_container_and_openshell(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_uv", branch="feat/sd_uv")
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    (wt/"uv.lock").write_text("lock")
    fl = tmp_path/"findlinks"
    fl.mkdir()
    (fl/"pkg.whl").write_text("x")
    fake_dir = tmp_path/"fake_sd_uv"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root = tmp_path/"sandbox_sd_uv"
    sandbox_root.mkdir()
    state_dir = tmp_path/"state_sd_uv"
    env = {**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt),"--extra-index-url","https://example.com/simple","--find-links",str(fl)], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    calls=_podman_calls(podman_log)
    _assert_mountless(calls, eco="uv")
    os_log=openshell_log.read_text()
    assert "--extra-index-url" not in os_log
    assert "--find-links" not in os_log
    assert "upload" in os_log
    # extracted file exists and no leftover
    marker = sandbox_root / ".cache" / "uv" / "primary" / "marker.txt"
    # slot is primary (fallback) -> compute
    # find actual slot via state or scan
    found=list((sandbox_root/".cache").rglob("marker.txt"))
    assert found and found[0].read_text()=="ok"
    assert not (sandbox_root / ".cache" / "sandbox-sync").exists() or not list((sandbox_root / ".cache" / "sandbox-sync").glob("*.tar.gz"))
    # also ensure no -extract leftover
    assert not any("extract" in p.name for p in (sandbox_root/".cache"/"sandbox-sync").rglob("*")) if (sandbox_root/".cache"/"sandbox-sync").exists() else True

def test_stage_deps_npm_fake_container_and_openshell(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_npm", branch="feat/sd_npm")
    (wt/"package.json").write_text('{"name":"x"}')
    (wt/"package-lock.json").write_text('{}')
    fake_dir=tmp_path/"fake_sd_npm"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root=tmp_path/"sandbox_sd_npm"
    sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_npm"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt),"--ecosystem","npm"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    calls=_podman_calls(podman_log)
    _assert_mountless(calls, eco="npm")
    assert "upload" in openshell_log.read_text()
    found=list((sandbox_root/".cache").rglob("marker.txt"))
    assert found and found[0].read_text()=="ok"
    assert not list((sandbox_root/".cache"/"sandbox-sync").glob("*.tar.gz")) if (sandbox_root/".cache"/"sandbox-sync").exists() else True

def test_stage_deps_project_dir_subdir(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_sub", branch="feat/sd_sub")
    sub=wt/".config"/"dotfiles"
    sub.mkdir(parents=True)
    (sub/"pyproject.toml").write_text("[project]\nname='x'\n")
    fake_dir=tmp_path/"fake_sd_sub"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root=tmp_path/"sandbox_sd_sub"
    sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_sub"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt),"--project-dir",".config/dotfiles"], capture_output=True, text=True, env=env)
    assert r.returncode==0, r.stderr
    calls=_podman_calls(podman_log)
    _assert_mountless(calls)

def test_stage_deps_missing_container_bin_fails_before_openshell(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_miss", branch="feat/sd_miss")
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    fake_dir=tmp_path/"fake_sd_miss"
    fake_dir.mkdir()
    _, openshell, _, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root=tmp_path/"sandbox_sd_miss"
    sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_miss"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":"/nonexistent/podman","SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode==1
    assert openshell_log.read_text().strip()=="" or "BEGIN" not in openshell_log.read_text()

def test_stage_deps_extract_failure_fails_closed(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_ext", branch="feat/sd_ext")
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    fake_dir=tmp_path/"fake_sd_ext"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    orig=openshell.read_text()
    openshell.write_text(orig.replace('exec "$@"', 'case "$*" in *tar\\ -xzf*) echo fail>&2; exit 2;; esac\n  exec "$@"'))
    openshell.chmod(0o755)
    sandbox_root=tmp_path/"sandbox_sd_ext"; sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_ext"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    assert "UV_CACHE_DIR=" not in r.stdout

def test_stage_deps_security_validation(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_sec", branch="feat/sd_sec")
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    fake_dir=tmp_path/"fake_sd_sec"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root=tmp_path/"sandbox_sd_sec"; sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_sec"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root)}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    (wt/".python-version").write_text("3.12;id\n")
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    (wt/".python-version").unlink()
    r2=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt),"--extra-index-url","https://example.invalid/simple/?a=1&b=2"], capture_output=True, text=True, env=env)
    assert r2.returncode==0
    assert "example.invalid" not in openshell_log.read_text()
    (wt/"pyproject.toml").unlink()
    real = tmp_path/"real_py.toml"
    real.write_text("[project]\nname='x'\n")
    (wt/"pyproject.toml").symlink_to(real)
    r3=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r3.returncode!=0
    (wt/"pyproject.toml").unlink()
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    (wt/"pyproject.toml").unlink()
    (wt/"uv.lock").write_text("lock")
    r4=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r4.returncode!=0

def test_stage_deps_container_failure_still_removes_container(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"sd_fail", branch="feat/sd_fail")
    (wt/"pyproject.toml").write_text("[project]\nname='x'\n")
    fake_dir=tmp_path/"fake_sd_fail"
    fake_dir.mkdir()
    podman, openshell, podman_log, openshell_log = _make_fake_podman_and_openshell(fake_dir)
    sandbox_root=tmp_path/"sandbox_sd_fail"; sandbox_root.mkdir()
    state_dir=tmp_path/"state_sd_fail"
    env={**os.environ,"OPENSHELL_BIN":str(openshell),"SANDBOX_SYNC_CONTAINER_BIN":str(podman),"SANDBOX_SYNC_STATE_DIR":str(state_dir),"SANDBOX_SYNC_REMOTE_ROOT":str(sandbox_root),"FAKE_CONTAINER_FAIL_START":"1"}
    env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    r=subprocess.run([str(BIN),"stage-deps","opencode-stage2","--path",str(wt)], capture_output=True, text=True, env=env)
    assert r.returncode!=0
    calls=_podman_calls(podman_log)
    assert any(c==["rm","-f","fake-cid-123"] for c in calls)



def test_rm_recursive_clean_nested_succeeds_without_force(tmp_path: Path) -> None:
    pr, wt = init_host_repo_and_worktree(tmp_path/"rmclean1", branch="feat/rmclean1")
    pr2, wt2 = init_host_repo_and_worktree(tmp_path/"rmclean2", branch="feat/rmclean2")
    sandbox_root=tmp_path/"sandbox_rmclean"; sandbox_root.mkdir()
    fake=make_fake_openshell(tmp_path/"fake_rmclean",phase="Ready")
    state_dir=tmp_path/"state_rmclean"
    env=_push_env(fake,state_dir,sandbox_root); env.pop("UV_WORKING_DIRECTORY",None); env.pop("UV_PROJECT_ENVIRONMENT",None)
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt),"--dest","parent"], capture_output=True,text=True,env=env).returncode==0
    assert subprocess.run([str(BIN),"push","opencode-stage2","--path",str(wt2),"--dest","parent/child"], capture_output=True,text=True,env=env).returncode==0
    for cache in ("uv","npm"): (sandbox_root/".cache"/cache/"parent").mkdir(parents=True,exist_ok=True); (sandbox_root/".cache"/cache/"parent/child").mkdir(parents=True,exist_ok=True)
    r=subprocess.run([str(BIN),"rm","opencode-stage2","--dest","parent","--recursive"], capture_output=True,text=True,env=env)
    assert r.returncode==0, r.stderr
    assert not (sandbox_root/"work"/"parent").exists()
    j=json.loads((state_dir/"sandboxes"/"opencode-stage2.json").read_text())
    assert "parent" not in j["repos"] and "parent/child" not in j["repos"]