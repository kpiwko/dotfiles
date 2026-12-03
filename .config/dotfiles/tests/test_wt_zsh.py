from __future__ import annotations
import os, subprocess, stat
from pathlib import Path
import pytest
from conftest import ROOT

WT_ZSH = ROOT / ".config" / "zsh" / "40-worktree.zsh"

def run_wt(home: Path, cwd: Path, args: list[str], env_extra: dict[str,str]|None=None, shim_path: Path|None=None):
    env = os.environ.copy()
    env["HOME"] = str(home)
    if shim_path:
        env["PATH"] = f"{shim_path}{os.pathsep}{env.get('PATH','')}"
    if env_extra:
        env.update(env_extra)
    # Use zsh -fc to source and run wt, capturing pwd and exit
    # We need to handle args with spaces: pass via shell escaping
    cmd = f'source "{WT_ZSH}"\n'
    # quote args
    import shlex
    qargs = " ".join(shlex.quote(a) for a in args)
    cmd += f'wt {qargs}\n'
    cmd += 'ec=$?\n'
    cmd += 'printf "__PWD__%s\\n" "$PWD"\n'
    cmd += 'printf "__EC__%d\\n" "$ec"\n'
    result = subprocess.run(["zsh","-fc", cmd], cwd=cwd, capture_output=True, text=True, env=env)
    # parse stdout for PWD and EC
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
    # result.stderr contains errors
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

def test_wt_refuses_home_directory_without_scanning(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    wt_zsh = WT_ZSH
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
    # create worktrees
    wt_alpha = tmp_path/"wt-alpha"
    wt_beta = tmp_path/"wt-beta"
    wt_space = tmp_path/"wt with space"
    wt_detached = tmp_path/"wt-detached"
    add_worktree(repo, "feat/alpha", wt_alpha)
    add_worktree(repo, "fix/beta", wt_beta)
    # branch name cannot contain spaces; path basename can
    subprocess.run(["git","worktree","add","-b","wt-with-space", str(wt_space)], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git","worktree","add","--detach", str(wt_detached)], cwd=repo, check=True, capture_output=True)
    # Actually detach: we already created branch detached, need detached head
    # Instead create detached correctly: remove and re-add detached
    # Simplify: we already have detached head wt_detached via --detach above? But we passed branch arg incorrectly
    # For our test, just check slug etc.
    # Now test queries from inside repo
    for query, expected in [("feat/alpha", str(wt_alpha)), ("fix-beta", str(wt_beta)), ("wt with space", str(wt_space))]:
        _, out, err, pwd, ec = run_wt(home, repo, [query])
        assert ec == 0, err
        assert pwd == expected
    # test wt - and wt root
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
    # bare - exact stdout lines, no leaked j= lines
    _, out, err, pwd, ec = run_wt(home, repo, [])
    assert ec == 0
    assert pwd == str(repo)
    lines = [l for l in out.strip().splitlines() if l]
    assert len(lines) == 4, out
    assert not any(l.startswith("j=") for l in lines), out
    assert "feat/one" in out
    assert "(detached)" in out
    # ambiguous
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
    # create fake fzf that echoes line 2
    shim = tmp_path/"shim"; shim.mkdir()
    fzf = shim/"fzf"
    fzf.write_text("#!/bin/sh\nsed -n '2p'\n")
    fzf.chmod(0o755)
    _, out, err, pwd, ec = run_wt(home, repo, [], env_extra={"WT_FORCE_FZF":"1"}, shim_path=shim)
    # fake fzf picks 2nd line -> must equal exact 2nd worktree path (ordered by porcelain)
    assert ec == 0
    # determine expected 2nd path from porcelain order: repo primary first, then wts in creation order
    # fzf shim prints 2nd line, which corresponds to wt1 (first worktree after primary)
    assert pwd == str(wt1), f"expected {wt1} got {pwd}"

def test_wt_workspace_dir_targets_depth_one_nested_repos_only(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    workspace = tmp_path/"devel"/"project"; workspace.mkdir(parents=True)
    dep_a = workspace/"dependency-a"
    dep_b = workspace/"dependency-b"
    init_git_repo(dep_a)
    init_git_repo(dep_b)
    # dep_a second worktree
    wt_feat = tmp_path/"wt-dep-a-feat"
    add_worktree(dep_a, "feat-x", wt_feat)
    # depth-2 nested should be ignored
    nested = workspace/"nested"/"deep-repo"
    init_git_repo(nested)
    # wt dependency-b -> single worktree -> cd to repo
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-b"])
    assert ec == 0
    assert pwd == str(dep_b)
    # wt dependency-a feat-x
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-a","feat-x"])
    assert ec == 0
    assert pwd == str(wt_feat)
    # wt dependency-a root
    _, out, err, pwd, ec = run_wt(home, workspace, ["dependency-a","root"])
    assert ec == 0
    assert pwd == str(dep_a)
    # bare wt lists dep-a and dep-b, excludes deep-repo - exact lines no j= leak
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
    # should be 2 lines (primary + worktree of good), not duplicated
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
    # populate globals via healthy
    _, out, err, pwd, ec = run_wt(home, workspace, ["healthy"])
    assert ec == 0
    assert pwd == str(healthy)
    # now broken should fail, not jump to stale primary
    start_pwd = str(workspace)
    for args in (["broken", "root"], ["broken"]):
        _, out, err, pwd, ec = run_wt(home, workspace, args)
        assert ec == 1, f"{args} should fail: {out} {err}"
        assert pwd == start_pwd, f"pwd changed on broken {args}: {pwd}"

def test_wt_empty_non_git_dir_fails_cleanly(tmp_path: Path):
    home = tmp_path/"home"; home.mkdir()
    (home/".dotfiles").mkdir()
    empty = tmp_path/"empty"; empty.mkdir()
    _, out, err, pwd, ec = run_wt(home, empty, [])
    assert ec == 1
    assert err.strip() != ""
