from __future__ import annotations
import os, subprocess
from pathlib import Path
import pytest
from conftest import BIN, run_script
pytestmark = pytest.mark.binary("sandbox-glab")
SCRIPT = BIN / "sandbox-glab"

def make_glab_stub(stubs: Path, log: Path):
    stubs.mkdir(parents=True, exist_ok=True)
    jq_log=str(log.parent/"jq.log"); jq_env_log=str(log.parent/"jq_env.log")
    p=stubs/"glab"
    p.write_text('#!/bin/sh\nset -eu\n: > "$GLAB_LOG"\nenv > "$GLAB_ENV_LOG"\nprintf "%s\\n" "$*" >>"$GLAB_LOG"\nif [ -n "${GLAB_EXIT_CODE:-}" ]; then printf "%s" "${GLAB_BODY-}"; exit "$GLAB_EXIT_CODE"; fi\nif [ -z "${GLAB_BODY+x}" ]; then printf "{}\\n"; else printf "%s" "$GLAB_BODY"; fi\n')
    p.chmod(0o755)
    jq=stubs/"jq"
    jq.write_text(f'#!/bin/sh\nenv > "{jq_env_log}"\nprintf "%s\\n" "$*" >>"{jq_log}"\ncat\n')
    jq.chmod(0o755)

@pytest.fixture
def env(tmp_path, clean_env):
    stubs=tmp_path/"stubs"; log=tmp_path/"glab.log"; jq_log=tmp_path/"jq.log"
    glab_env_log=tmp_path/"glab_env.log"; jq_env_log=tmp_path/"jq_env.log"
    for f in (log, jq_log, glab_env_log, jq_env_log):
        f.write_text("")
    make_glab_stub(stubs, log)
    env=clean_env|{"PATH":f"{stubs}:{clean_env['PATH']}","GLAB_LOG":str(log),"JQ_LOG":str(jq_log),"GLAB_ENV_LOG":str(glab_env_log),"JQ_ENV_LOG":str(jq_env_log),"GLAB_EXIT_CODE":"","GLAB_BODY":'{"ok":1}',"GITLAB_TOKEN":"secret-tok","GITLAB_HOST":"evil","GITLAB_URI":"x","GITLAB_URL":"x","GL_HOST":"x","GLAB_DEBUG_HTTP":"1","GLAB_DEBUG":"1","DEBUG":"1","GLAB_CONFIG_DIR":"/tmp"}
    return env, log, jq_log, glab_env_log, jq_env_log

def test_help(env): e,_,_,_,_=env; r=run_script(SCRIPT,"--help",env=e); assert r.returncode==0; assert "sandbox-glab api" in r.stdout
def test_api_help(env): e,_,_,_,_=env; r=run_script(SCRIPT,"api","--help",env=e); assert r.returncode==0
def test_mutate_help(env): e,_,_,_,_=env; r=run_script(SCRIPT,"mutate","--help",env=e); assert r.returncode==0
def test_api_basic(env):
    e,log,_,_,_=env; r=run_script(SCRIPT,"api","projects/1",env=e); assert r.returncode==0; assert "--method GET" in log.read_text() and "projects/1" in log.read_text()
def test_api_query_allowed(env):
    e,log,_,_,_=env; r=run_script(SCRIPT,"api","projects?per_page=100&search=graphql",env=e); assert r.returncode==0
def test_api_placeholder(env):
    e,log,_,_,_=env; r=run_script(SCRIPT,"api","--placeholder","target=feature/login","projects/:id",env=e); assert r.returncode==0
def test_api_jq_filters(env):
    e,_,jq_log,_,_=env; e=e.copy(); e["GLAB_BODY"]='{"a":1}'
    r=run_script(SCRIPT,"api","--jq",".a","projects/1",env=e); assert r.returncode==0; assert ".a" in jq_log.read_text()
def test_jq_scrubbed(env):
    e,_,_,_,jq_env_log=env; e=e.copy(); e["GLAB_BODY"]='{}'
    run_script(SCRIPT,"api","--jq",".","projects/1",env=e); txt=Path(jq_env_log).read_text(); assert "secret-tok" not in txt; assert "LC_ALL=C.UTF-8" in txt or "LC_ALL" in txt
def test_glab_failure_no_jq(env):
    e,log,jq_log,_,_=env; e=e.copy(); e["GLAB_EXIT_CODE"]="1"; e["GLAB_BODY"]="err"
    # reset jq log
    Path(jq_log).write_text("")
    r=run_script(SCRIPT,"api","--jq",".","projects/1",env=e); assert r.returncode==1; assert Path(jq_log).read_text()=="" or "jq" not in Path(jq_log).read_text()
def test_api_rejects_mutating(env):
    e,log,_,_,_=env; r=run_script(SCRIPT,"api","-X","POST","projects/1",env=e); assert r.returncode!=0; assert "mutate" in r.stderr; assert not log.exists() or log.read_text().strip()=="" or "POST" not in log.read_text()
def test_api_rejects_bundled(env):
    e,log,_,_,_=env
    for f in ["-iX","-ir","-iF","-sf"]:
        Path(log).write_text("")
        r=run_script(SCRIPT,"api",f,"projects/1",env=e); assert r.returncode!=0
def test_api_rejects_graphql(env):
    e,log,_,_,_=env
    for ep in ["graphql","/graphql","api/graphql","%67raphql","projects/../graphql"]:
        Path(log).write_text("")
        r=run_script(SCRIPT,"api",ep,env=e); assert r.returncode!=0, ep
def test_api_rejects_url(env):
    e,_,_,_,_=env; r=run_script(SCRIPT,"api","https://evil.example/api",env=e); assert r.returncode!=0
def test_executable():
    assert os.stat(SCRIPT).st_mode & 0o755 == 0o755
def test_mutate_valid(env):
    e,log,_,_,_=env; r=run_script(SCRIPT,"mutate","--method","POST","--field","k=v","projects/1",env=e); assert r.returncode==0; assert "POST" in log.read_text()
def test_mutate_rejects_get(env):
    e,_,_,_,_=env; r=run_script(SCRIPT,"mutate","--method","GET","projects/1",env=e); assert r.returncode!=0
def test_env_scrubbed(env):
    e,_,_,glab_env_log,_=env; run_script(SCRIPT,"api","projects/1",env=e); txt=Path(glab_env_log).read_text(); assert "GITLAB_HOST" not in txt
