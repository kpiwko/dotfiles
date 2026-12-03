from __future__ import annotations
import os, subprocess, stat
from pathlib import Path
import pytest
from conftest import ROOT

pytestmark = pytest.mark.binary("wt-resolve")

WT_ZSH = ROOT / ".config" / "zsh" / "20-aliases.zsh"

def run_wt(home: Path, cwd: Path, args: list[str], env_extra: dict[str,str]|None=None, shim_path: Path|None=None):
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{ROOT / '.local' / 'bin'}{os.pathsep}{env.get('PATH','')}"
    if shim_path:
        env["PATH"] = f"{shim_path}{os.pathsep}{env['PATH']}"
    if env_extra:
        env.update(env_extra)
    cmd = f'source "{WT_ZSH}"\n'
    import shlex
    qargs = " ".join(shlex.quote(a) for a in args)
    cmd += f'wt {qargs}\n'
    cmd += 'ec=$?\n'
    cmd += 'printf "__PWD__%s\\n" "$PWD"\n'
    cmd += 'printf "__EC__%d\\n" "$ec"\n'
    result = subprocess.run(["zsh","-fc", cmd], cwd=cwd, capture_output=True, text=True, env=env)
    pwd = None
    ec = None
    out_lines = []
    for line in result.stdout.splitlines():
        if line.startswith("__PWD__"):
            pwd = line[len("__PWD__"):]
        elif line.startswith("__EC__"):
            ec = int(line[len("__EC__"):])
        else:
            out_lines.append(line)
    result_stdout = "\n".join(out_lines)
    return result, result_stdout, result.stderr, pwd, ec

def init_git_repo(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git","init", str(path)], check=True, capture_output=True)
    subprocess.run(["git","config","user.email","test@test.com"], cwd=path, check=True)
    subprocess.run(["git","config","user.name","Test"], cwd=path, check=True)
    (path/"file.txt").write_text("init\n")
    subprocess.run(["git","add","."], cwd=path, check=True)
    subprocess.run(["git","commit","-m","init"], cwd=path, check=True, capture_output=True)
    return path

def add_worktree(repo: Path, branch: str, path: Path, detached=False, commit=True):
    if detached:
        subprocess.run(["git","worktree","add","--detach", str(path)], cwd=repo, check=True, capture_output=True)
    else:
        subprocess.run(["git","worktree","add","-b", branch, str(path)], cwd=repo, check=True, capture_output=True)

def test_wt_resolve_exists_and_no_old_file():
    assert not (ROOT / ".config" / "zsh" / "40-worktree.zsh").exists()
    p = ROOT / ".local" / "bin" / "wt-resolve"
    assert p.exists()
    assert os.access(p, os.X_OK)

def test_wt_refuses_home_directory_without_scanning(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    _, out, err, pwd, ec = run_wt(home, home, [])
    assert ec == 1
    assert "refusing to scan $HOME" in err
    assert pwd == str(home)

def test_wt_refuses_dotfiles_bare_directory(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    dot = home/".dotfiles"; dot.mkdir()
    _, out, err, pwd, ec = run_wt(home, dot, [])
    assert ec == 1
    assert ".dotfiles" in err

def test_wt_inside_repo_jumps_by_branch_slug_and_returns_to_root(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    repo = tmp_path/"devel"/"app"
    init_git_repo(repo)
    wt_alpha = tmp_path/"wt-alpha"
    wt_beta = tmp_path/"wt-beta"
    wt_space = tmp_path/"wt with space"
    wt_detached = tmp_path/"wt-detached"
    add_worktree(repo, "feat/alpha", wt_alpha)
    add_worktree(repo, "fix/beta", wt_beta)
    subprocess.run(["git","worktree","add","-b","wt-with-space", str(wt_space)], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git","worktree","add","--detach", str(wt_detached)], cwd=repo, check=True, capture_output=True)
    for query, expected in [("feat/alpha", str(wt_alpha)), ("fix-beta", str(wt_beta)), ("wt with space", str(wt_space))]:
        _, out, err, pwd, ec = run_wt(home, repo, [query])
        assert ec == 0, err
        assert pwd == expected
    _, out, err, pwd, ec = run_wt(home, wt_alpha, ["-"])
    assert ec == 0
    assert pwd == str(repo)
    _, out, err, pwd, ec = run_wt(home, wt_alpha, ["root"])
    assert ec == 0
    assert pwd == str(repo)

def test_wt_inside_repo_non_interactive_bare_lists_and_ambiguous_query_fails(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    repo = tmp_path/"repo2"
    init_git_repo(repo)
    wt1 = tmp_path/"wt-one"
    wt2 = tmp_path/"wt-two"
    wt_det = tmp_path/"wt-det2"
    add_worktree(repo, "feat/one", wt1)
    add_worktree(repo, "feat/two", wt2)
    subprocess.run(["git","worktree","add","--detach", str(wt_det)], cwd=repo, check=True, capture_output=True)
    _, out, err, pwd, ec = run_wt(home, repo, [])
    assert ec == 0
    assert pwd == str(repo)
    lines = [l for l in out.strip().splitlines() if l]
    assert len(lines) == 4, out
    assert not any(l.startswith("j=") for l in lines), out
    assert "feat/one" in out
    assert "(detached)" in out
    _, out, err, pwd, ec = run_wt(home, repo, ["feat"])
    assert ec == 1
    assert "feat/one" in err or "feat" in err
    assert pwd == str(repo)

def test_wt_uses_fzf_shim_when_available(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    repo = tmp_path/"repo3"
    init_git_repo(repo)
    wt1 = tmp_path/"wt-fzf1"
    wt2 = tmp_path/"wt-fzf2"
    add_worktree(repo, "feat/a", wt1)
    add_worktree(repo, "feat/b", wt2)
    shim = tmp_path/"shim"; shim.mkdir()
    fzf = shim/"fzf"
    fzf.write_text("#!/bin/sh\nsed -n '2p'\n")
    fzf.chmod(0o755)
    _, out, err, pwd, ec = run_wt(home, repo, [], env_extra={"WT_FORCE_FZF":"1"}, shim_path=shim)
    assert ec == 0
    assert pwd == str(wt1), f"expected {wt1} got {pwd}"

def test_wt_workspace_dir_targets_depth_one_nested_repos_only(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    workspace = tmp_path/"devel"/"project"; workspace.mkdir(parents=True)
    dep_a = workspace/"dependency-a"
    dep_b = workspace/"dependency-b"
    init_git_repo(dep_a)
    init_git_repo(dep_b)
    wt_feat = tmp_path/"wt-dep-a-feat"
    add_worktree(dep_a, "feat-x", wt_feat)
    nested = workspace/"nested"/"deep-repo"
    init_git_repo(nested)
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-b"])
    assert ec == 0
    assert pwd == str(dep_b)
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-a","feat-x"])
    assert ec == 0
    assert pwd == str(wt_feat)
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-a","root"])
    assert ec == 0
    assert pwd == str(dep_a)
    _, out, err, pwd, ec = run_wt(home, workspace, [])
    assert ec == 0
    assert "dependency-a" in out
    assert "dependency-b" in out
    assert "deep-repo" not in out
    ws_lines = [l for l in out.strip().splitlines() if l]
    assert len(ws_lines) == 3, f"expected 3 worktree lines got {ws_lines}"
    assert not any(l.startswith("j=") for l in ws_lines), out

def test_wt_workspace_skips_dangling_git_file(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    workspace = tmp_path/"ws2"; workspace.mkdir(parents=True)
    good = workspace/"good-repo"
    init_git_repo(good)
    wt_good = tmp_path/"wt-good-feat"
    add_worktree(good, "feat/good", wt_good)
    broken = workspace/"broken-repo"
    broken.mkdir()
    (broken/".git").write_text("gitdir: /nonexistent/path\n")
    _, out, err, pwd, ec = run_wt(home, workspace, [])
    assert ec == 0
    assert "good-repo" in out
    lines = [l for l in out.strip().splitlines() if l]
    assert len(lines) == 2, f"got {lines}"
    assert not any("broken-repo" in l for l in lines)
    assert not any(l.strip() == "" for l in lines)
    assert not any(l.startswith("j=") for l in lines)

def test_wt_stale_globals_not_used_for_broken_repo(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    workspace = tmp_path/"ws3"; workspace.mkdir(parents=True)
    healthy = workspace/"healthy"
    init_git_repo(healthy)
    broken = workspace/"broken"
    broken.mkdir()
    (broken/".git").write_text("gitdir: /nonexistent/path\n")
    _, out, err, pwd, ec = run_wt(home, workspace, ["healthy"])
    assert ec == 0
    assert pwd == str(healthy)
    start_pwd = str(workspace)
    for args in (["broken", "root"], ["broken"]):
        _, out, err, pwd, ec = run_wt(home, workspace, args)
        assert ec == 1, f"{args} should fail: {out} {err}"
        assert pwd == start_pwd, f"pwd changed on broken {args}: {pwd}"

def test_wt_resolve_interactive_numbered_selection_on_pty(tmp_path: Path):
    import pty, os as _os, shutil, pathlib
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    repo = tmp_path/"repo-pty"
    init_git_repo(repo)
    wt1 = tmp_path/"wt-pty1"
    wt2 = tmp_path/"wt-pty2"
    add_worktree(repo, "feat/pty1", wt1)
    add_worktree(repo, "feat/pty2", wt2)
    # PATH without fzf: directory with only git and python3
    bin_dir = tmp_path/"bin-nofzf"; bin_dir.mkdir()
    for name in ("git","python3"):
        p=shutil.which(name)
        if p:
            _os.symlink(p, bin_dir/name)
    master, slave = pty.openpty()
    try:
        env=_os.environ.copy()
        env["HOME"]=str(home)
        env["PATH"]=str(bin_dir)
        proc=subprocess.Popen([str(ROOT/".local/bin/wt-resolve")], cwd=repo, stdin=slave, stdout=subprocess.PIPE, stderr=slave, text=True, env=env)
        # Give process time to print prompt, then send selection
        import time; time.sleep(0.3)
        _os.write(master, b"1\n")
        try:
            out,_=proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out,_=proc.communicate()
        assert proc.returncode==0, f"rc={proc.returncode} out={out}"
        assert out.strip()==f"CD\t{repo}", f"got {out!r} expected CD\\t{repo}"
    finally:
        _os.close(master); _os.close(slave)

def test_wt_empty_non_git_dir_fails_cleanly(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    empty = tmp_path/"empty"; empty.mkdir()
    _, out, err, pwd, ec = run_wt(home, empty, [])
    assert ec == 1
    assert err.strip() != ""
