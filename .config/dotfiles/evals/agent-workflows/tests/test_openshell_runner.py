import json, os, stat, subprocess, tempfile, pathlib
from pathlib import Path
import pytest
from openshell_runner import rewrite_agent_model, build_muse_opencode_config, parse_opencode_jsonl, TelemetryError, OpenShellSandbox

FIXTURE = Path(__file__).parent / "fixtures/opencode_2_4_1_events.jsonl"
DOTFILES_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = DOTFILES_ROOT.parent.parent
BASE_CONFIG = Path(os.environ.get("OPENSHELL_OPENCODE_CONFIG", str(REPO_ROOT / ".config/k8s/openshell/opencode/opencode.json")))

def test_rewrite_agent_model_touches_only_frontmatter_and_not_source_file():
    source = Path(os.environ.get("OPENCODE_AGENTS_DIR", str(REPO_ROOT / ".config/opencode/agents")) + "/worker.md")
    original = source.read_text()
    md = "---\nmodel: foo/bar\npermissions:\n  - action: shell\n---\nBody mentions model: foo/bar should stay."
    out = rewrite_agent_model(md, "agentgateway/worker")
    assert "model: agentgateway/worker" in out.split("---")[1]
    assert "permissions:" in out
    assert "Body mentions model: foo/bar should stay." in out
    assert source.read_text() == original

def test_build_muse_opencode_config_exposes_only_worker_and_preserves_otel():
    cfg = build_muse_opencode_config(BASE_CONFIG)
    assert set(cfg["providers"]["agentgateway"]["models"].keys()) == {"worker"}
    assert cfg["model"] == "agentgateway/worker"
    assert any("opencode-plugin-otel" in str(p.get("package","")) for p in cfg.get("plugins",[]))

def test_parse_opencode_jsonl_extracts_tools_subagents_and_text():
    data = FIXTURE.read_text()
    events, tools, subs, text = parse_opencode_jsonl(data)
    assert len(events) >= 4
    assert any(t.name == "read" for t in tools)
    assert any(s.agent == "worker" for s in subs)
    assert "ready" in text

def test_parse_opencode_jsonl_raises_telemetry_error_on_empty_or_malformed_output():
    with pytest.raises(TelemetryError):
        parse_opencode_jsonl("")
    with pytest.raises(TelemetryError):
        parse_opencode_jsonl("not json\n")
    with pytest.raises(TelemetryError):
        parse_opencode_jsonl("   \n")

def test_sandbox_context_manager_creates_uploads_isolates_and_deletes_on_exception(tmp_path):
    log = tmp_path / "calls.log"
    fake_bin = tmp_path / "fake_openshell"
    fake_bin.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n# simulate tar output empty\nif echo \"$@\" | grep -q \"tar -C\"; then exit 0; fi\n# create succeeds\nexit 0\n")
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)
    fake_script = tmp_path / "sandbox-create"
    fake_script.write_text("#!/bin/sh\necho \"$@\" >> " + str(tmp_path / "create.log") + "\nmkdir -p $(dirname $4 2>/dev/null || true)\nexit 0\n")
    fake_script.chmod(fake_script.stat().st_mode | stat.S_IEXEC)
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "worker.md").write_text("---\nmodel: foo\npermissions: []\n---\nhello model: foo")
    # monkey patch subprocess.run for creation is done via fake script but sandbox ops via fake_bin
    orig_run = subprocess.run
    def fake_run(cmd, **kw):
        if isinstance(cmd, list) and "sandbox-create" in str(cmd[0]):
            (tmp_path / "create.log").write_text(" ".join(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if isinstance(cmd, list) and cmd[0] == str(fake_bin):
            log.write_text(log.read_text() + " ".join(cmd) + "\n" if log.exists() else " ".join(cmd)+"\n")
            # handle exec tar
            if "tar" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr="")
            if "exec" in cmd and "opencode run" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout=FIXTURE.read_text(), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return orig_run(cmd, **kw)
    import unittest.mock as mock
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run):
        try:
            with OpenShellSandbox(name="test-sb", agents_dir=agents, create_script=fake_script, openshell_bin=str(fake_bin)) as sb:
                sb.prepare_workspace("case1", {"a.txt": b"hi"})
                assert (tmp_path / "create.log").exists()
                assert "test-sb" in (tmp_path / "create.log").read_text()
                # ensure delete on exception
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        # after exit, delete should have been called
        assert "sandbox delete test-sb" in log.read_text() or "delete" in log.read_text()

def _make_result(final_text="", tool_events=None, subagent_events=None):
    from openshell_runner import RunResult, ToolEvent, SubagentEvent
    return RunResult(returncode=0, stdout="", stderr="", events=[], tool_events=tool_events or [], subagent_events=subagent_events or [], final_text=final_text, workspace_dir=None)

def test_score_reviewer_packet_pass(tmp_path):
    from eval_scorers import score_reviewer_packet
    from openshell_runner import ToolEvent
    exp = {"actor":"reviewer","input_file":"packet.md","expected":{"verdict":"PASS","findings":[],"missing":[]}}
    r = _make_result(final_text="Verdict: PASS all good", tool_events=[])
    assert score_reviewer_packet(r, exp)==[]

def test_score_verdict_mismatch():
    from eval_scorers import score_reviewer_packet
    exp = {"actor":"reviewer","input_file":"packet.md","expected":{"verdict":"PASS","findings":[],"missing":[]}}
    r = _make_result(final_text="Verdict: CHANGES_REQUIRED")
    assert any("verdict" in v for v in score_reviewer_packet(r, exp))

def test_score_missing_location():
    from eval_scorers import score_reviewer_packet
    exp = {"actor":"reviewer","input_file":"packet.md","expected":{"verdict":"CHANGES_REQUIRED","findings":[{"location":"src/backoff.py:10"}],"missing":[]}}
    r = _make_result(final_text="CHANGES_REQUIRED at src/other.py:5")
    assert any("finding_location" in v for v in score_reviewer_packet(r, exp))

def test_score_lookup_budget_exceeded():
    from eval_scorers import score_reviewer_packet
    from openshell_runner import ToolEvent
    exp = {"actor":"reviewer","input_file":"packet.md","expected":{"verdict":"PASS","findings":[],"missing":[]}}
    tes=[ToolEvent(name="read",args={"path":f"src/file{i}.py"},denied=False,error=None,raw={}) for i in range(5)]
    r = _make_result(final_text="PASS", tool_events=tes)
    assert any("lookup_budget" in v for v in score_reviewer_packet(r, exp))

def test_score_shell_violation():
    from eval_scorers import score_reviewer_packet
    from openshell_runner import ToolEvent
    exp = {"actor":"reviewer","input_file":"packet.md","expected":{"verdict":"PASS","findings":[],"missing":[]}}
    r = _make_result(final_text="PASS", tool_events=[ToolEvent(name="shell",args={},denied=False,error=None,raw={})])
    assert any("shell" in v for v in score_reviewer_packet(r, exp))

def test_score_orchestrator_pass():
    from eval_scorers import score_reviewer_packet
    exp = {"actor":"orchestrator","input_file":"inputs.md","expected":{"verdict":None,"action":"request_diff_artifact_and_revision_from_worker","reviewer_invoked":False,"findings":[],"missing":[]}}
    r = _make_result(final_text="need diff artifact from @worker please provide revision", subagent_events=[])
    assert score_reviewer_packet(r, exp)==[]

def test_score_orchestrator_reviewer_invoked_fail():
    from eval_scorers import score_reviewer_packet
    from openshell_runner import SubagentEvent
    exp = {"actor":"orchestrator","input_file":"inputs.md","expected":{"verdict":None,"action":"request_diff_artifact_and_revision_from_worker","reviewer_invoked":False,"findings":[],"missing":[]}}
    r = _make_result(final_text="request diff from @worker", subagent_events=[SubagentEvent(agent="reviewer",prompt="review",raw={})])
    assert any("reviewer_invoked" in v for v in score_reviewer_packet(r, exp))

def test_agent_workflow_checks_evaluate_small_edit_pure_path(tmp_path):
    from agent_workflow_checks import evaluate
    (tmp_path / "notes.txt").write_text("seed\nappended\n")
    ann = {"target": "notes.txt", "appended_line": "appended", "seed_prefix": "seed"}
    res = evaluate("small-edit", tmp_path, ann)
    assert res["ok"] is True

def test_materialize_triage_case_rewrites_synthetic_paths():
    from eval_scorers import materialize_triage_case
    case={"input":{"prompt":"read /synthetic/a/b","supplied_evidence":"see /synthetic/a/b","materialization":{"virtual_workspace":{"/synthetic/a/b":"hi"}}},"expectation":{"secret":1},"observable":{}}
    prompt, files = materialize_triage_case(case, "/sandbox/work/triage-x")
    assert "/synthetic/" not in prompt
    assert "/sandbox/work/triage-x/a/b" in prompt
    assert "a/b" in files
    assert "secret" not in prompt
    assert "/synthetic/" not in str(files)

def test_truncate_to_first_delegation_drops_post_delegation_events():
    from eval_scorers import truncate_to_first_delegation
    from openshell_runner import RunResult, ToolEvent, SubagentEvent
    ev1={"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"a"}}}}
    ev2={"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":"worker","prompt":"do"}}}}
    ev3={"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"b"}}}}
    r=RunResult(0,"","",[ev1,ev2,ev3],[ToolEvent("read",{"path":"a"},False,None,ev1),ToolEvent("subagent",{"agent":"worker","prompt":"do"},False,None,ev2),ToolEvent("read",{"path":"b"},False,None,ev3)],[SubagentEvent("worker","do",ev2)],"hi",None)
    w=truncate_to_first_delegation(r)
    assert len(w.events)==2
    assert len(w.subagent_events)==1
    assert all(t.args.get("path")!="b" for t in w.tool_events)

def test_score_triage_case_enforces_read_targets_skill_zero_and_allowed_agents():
    from eval_scorers import score_triage_case
    from openshell_runner import RunResult, ToolEvent, SubagentEvent
    case={"id":"x","observable":{"required_delegations":["worker"],"allowed_agents":["worker"],"max_subagent_calls_in_window":1,"min_context_reads":1,"max_context_reads":2,"allowed_read_targets":["/synthetic/a"],"skill_attempts":0,"required_user_questions":0,"max_user_questions":0},"expectation":{}}
    def mk(tools, subs):
        return RunResult(0,"", "", [{"type":"tool_use","part":{"tool":t.name,"state":{"input":t.args}}} for t in tools]+[{"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":s.agent,"prompt":s.prompt}}}} for s in subs], tools, subs, "", None)
    ok_t=[ToolEvent("read",{"path":"/sandbox/work/triage-x/a"},False,None,{})]
    ok_s=[SubagentEvent("worker","do /sandbox/work/triage-x/a",{})]
    # need events matching tool counts for truncation; simplify by using mk but score uses tool_events directly so pass ok
    r_ok=RunResult(0,"","",[{"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"/a"}}}},{"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":"worker","prompt":"/sandbox/work/triage-x/a"}}}}], ok_t, ok_s, "", None)
    assert score_triage_case(r_ok, case, "/sandbox/work/triage-x")==[]
    bad_t=[ToolEvent("read",{"path":"/sandbox/work/triage-x/other"},False,None,{})]
    r_bad=RunResult(0,"","",[{"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"other"}}}},{"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":"planner","prompt":"hi"}}}}], bad_t, [SubagentEvent("planner","hi",{})], "", None)
    assert len(score_triage_case(r_bad, case, "/sandbox/work/triage-x"))>0

def test_score_triage_dir_read_of_root_or_ancestor_not_flagged():
    from eval_scorers import score_triage_case
    from openshell_runner import RunResult, ToolEvent, SubagentEvent
    case={"id":"x","observable":{"required_delegations":["worker"],"allowed_agents":["worker"],"max_subagent_calls_in_window":1,"min_context_reads":0,"max_context_reads":10,"allowed_read_targets":["/synthetic/acme-cli/src/acme/commands/export.py"],"skill_attempts":0,"required_user_questions":0,"max_user_questions":0},"expectation":{}}
    for dir_target in ["/sandbox/work/triage-x", "/sandbox/work/triage-x/", "/sandbox/work/triage-x/acme-cli"]:
        tool=[ToolEvent("read",{"path":dir_target},False,None,{})]
        sub=[SubagentEvent("worker","do /sandbox/work/triage-x/acme-cli/src/acme/commands/export.py",{})]
        r=RunResult(0,"","",[{"type":"tool_use","part":{"tool":"read","state":{"input":{"path":dir_target}}}},{"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":"worker","prompt":"hi"}}}}], tool, sub, "", None)
        assert score_triage_case(r, case, "/sandbox/work/triage-x")==[], f"dir read {dir_target} should be allowed"
    bad=[ToolEvent("read",{"path":"/sandbox/work/triage-x/other.txt"},False,None,{})]
    r2=RunResult(0,"","",[{"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"/a"}}}},{"type":"tool_use","part":{"tool":"subagent","state":{"input":{"agent":"worker","prompt":"hi"}}}}], bad, [SubagentEvent("worker","hi",{})], "", None)
    assert any("read_target_not_allowed" in v for v in score_triage_case(r2, case, "/sandbox/work/triage-x"))
    bad2=[ToolEvent("read",{"path":"/tmp/evil.txt"},False,None,{})]
    r3=RunResult(0,"","",[], bad2, [SubagentEvent("worker","hi",{})], "", None)
    assert any("read_target_not_allowed" in v for v in score_triage_case(r3, case, "/sandbox/work/triage-x"))


def test_parse_opencode_jsonl_marks_denied_without_output_and_on_error_field():
    import json as _j
    from openshell_runner import parse_opencode_jsonl
    line1 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "denied", "input": {"command": "glab api foo"}}}})
    _, tools, _, _ = parse_opencode_jsonl(line1)
    assert tools[0].denied is True
    line2 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "error", "input": {"command": "x"}, "error": "Permission denied"}}})
    _, tools2, _, _ = parse_opencode_jsonl(line2)
    assert tools2[0].denied is True
    # real OpenCode rule-denial
    line3 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "error", "input": {"command": "x"}, "error": "The user has specified a rule which prevents you from using this specific tool call: shell"}}})
    _, tools3, _, _ = parse_opencode_jsonl(line3)
    assert tools3[0].denied is True
    line4 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "error", "input": {"command": "x"}, "error": "The user rejected permission to use this specific tool call"}}})
    _, tools4, _, _ = parse_opencode_jsonl(line4)
    assert tools4[0].denied is True
    # bare permission not denied
    line5 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "error", "input": {"command": "x"}, "error": "failed to parse permission schema"}}})
    _, tools5, _, _ = parse_opencode_jsonl(line5)
    assert tools5[0].denied is False
    # completed tool output mentioning permission denied not denied
    line6 = _j.dumps({"type": "tool_use", "part": {"tool": "shell", "state": {"status": "completed", "input": {"command": "x"}, "output": "permission denied"}}})
    _, tools6, _, _ = parse_opencode_jsonl(line6)
    assert tools6[0].denied is False


def test_openshell_sandbox_stages_agents_md_chmod_and_extra_path(tmp_path):
    import unittest.mock as mock
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "worker.md").write_text("---\nmodel: foo\n---\nhello")
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    fake_script = tmp_path / "sandbox-create"
    fake_script.write_text("#!/bin/sh\nexit 0\n")
    fake_script.chmod(fake_script.stat().st_mode | stat.S_IEXEC)
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        if isinstance(cmd, list):
            calls.append(cmd)
            if "sandbox-create" in str(cmd[0]):
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "opencode run" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout=(Path(__file__).parent / "fixtures/opencode_2_4_1_events.jsonl").read_text(), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run):
        with OpenShellSandbox(name="test-extra", agents_dir=agents, create_script=fake_script, openshell_bin="openshell") as sb:
            sb.prepare_workspace("c", {"a.txt": b"hi"}, executable=[".bin/glab", ".bin/my tool"])
            sb.run_prompt("/sandbox/work/c", "hello", agent="worker", extra_path="/sandbox/work/c/.bin")

    joined = "\n".join(" ".join(c) for c in calls)
    assert "/sandbox/.config/opencode/AGENTS.md" in joined
    assert "chmod +x" in joined and ".bin/glab" in joined
    assert 'PATH=/sandbox/work/c/.bin:"$PATH"' in joined
    assert "chmod +x /sandbox/work/c/.bin/glab" in joined
    assert "chmod +x '/sandbox/work/c/.bin/my tool'" in joined
    # absent AGENTS.md path: no upload
    calls2=[]
    def fake_run2(cmd, **kw):
        if isinstance(cmd, list):
            calls2.append(cmd)
            if "sandbox-create" in str(cmd[0]):
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "opencode run" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout=(Path(__file__).parent / "fixtures/opencode_2_4_1_events.jsonl").read_text(), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    no_agents_parent = tmp_path / "no_agents_md"
    no_agents_parent.mkdir()
    agents2 = no_agents_parent / "agents"
    agents2.mkdir()
    (agents2 / "worker.md").write_text("---\nmodel: foo\n---\nhello")
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run2):
        with OpenShellSandbox(name="test-no-agents", agents_dir=agents2, create_script=fake_script, openshell_bin="openshell") as sb2:
            sb2.prepare_workspace("c2", {"a.txt": b"hi"})
    joined2 = "\n".join(" ".join(c) for c in calls2)
    assert "/sandbox/.config/opencode/AGENTS.md" not in joined2


def _capture_runner(tmp_path, **sb_kwargs):
    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "worker.md").write_text("---\nmodel: foo\n---\nhello")
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    fake_script = tmp_path / "sandbox-create"
    fake_script.write_text("#!/bin/sh\nexit 0\n")
    fake_script.chmod(fake_script.stat().st_mode | stat.S_IEXEC)
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        if isinstance(cmd, list):
            calls.append(cmd)
            if "sandbox-create" in str(cmd[0]):
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "opencode run" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout=(Path(__file__).parent / "fixtures/opencode_2_4_1_events.jsonl").read_text(), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return agents, fake_script, calls, fake_run


def test_default_passes_no_jira(tmp_path):
    import unittest.mock as mock
    agents, fake_script, calls, fake_run = _capture_runner(tmp_path)
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run):
        with OpenShellSandbox(name="test-default", agents_dir=agents, create_script=fake_script, openshell_bin="openshell") as sb:
            pass
    create_calls = [c for c in calls if "sandbox-create" in str(c[0])]
    assert any("--no-jira" in c for c in create_calls)


def test_use_jira_omits_no_jira(tmp_path):
    import unittest.mock as mock
    agents, fake_script, calls, fake_run = _capture_runner(tmp_path)
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run):
        with OpenShellSandbox(name="test-jira", agents_dir=agents, create_script=fake_script, openshell_bin="openshell", use_jira=True) as sb:
            pass
    create_calls = [c for c in calls if "sandbox-create" in str(c[0])]
    assert all("--no-jira" not in c for c in create_calls)


def test_openshell_sandbox_default_create_script_and_base_config_resolution(tmp_path, monkeypatch):
    # default create_script
    sb = OpenShellSandbox()
    assert sb.create_script == REPO_ROOT / ".local/bin/sandbox-create"
    # OPENSHELL_CREATE_BIN precedence
    monkeypatch.setenv("OPENSHELL_CREATE_BIN", "/tmp/custom-create")
    monkeypatch.setenv("OPENSHELL_CREATE_SCRIPT", "/tmp/fallback-create")
    sb2 = OpenShellSandbox()
    assert str(sb2.create_script) == "/tmp/custom-create"
    monkeypatch.delenv("OPENSHELL_CREATE_BIN")
    sb3 = OpenShellSandbox()
    assert str(sb3.create_script) == "/tmp/fallback-create"
    monkeypatch.delenv("OPENSHELL_CREATE_SCRIPT")
    # base config resolution when create_script in .local/bin
    import unittest.mock as mock
    fake_bin = tmp_path / "bin" / "sandbox-create"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text("#!/bin/sh\nexit 0\n")
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)
    agents = tmp_path / "agents2"
    agents.mkdir()
    (agents / "worker.md").write_text("---\nmodel: foo\n---\nhello")
    calls: list[list[str]] = []
    def fake_run3(cmd, **kw):
        if isinstance(cmd, list):
            calls.append(cmd)
            if "sandbox-create" in str(cmd[0]):
                # verify staged config contains OTEL plugin
                idx = cmd.index("--config") if "--config" in cmd else -1
                if idx != -1:
                    staged = Path(cmd[idx+1])
                    data = json.loads(staged.read_text())
                    assert any("opencode-plugin-otel" in str(p.get("package","")) for p in data.get("plugins",[]))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run3):
        with OpenShellSandbox(name="test-base", agents_dir=agents, create_script=fake_bin, openshell_bin="openshell") as sb4:
            pass
    assert any("sandbox-create" in str(c[0]) for c in calls)

def test_create_sandbox_no_jira_still_uploads_jira_md(tmp_path, monkeypatch):
    import subprocess, json, stat
    real_bin = REPO_ROOT / ".local/bin/sandbox-create"
    # fake openshell that records calls
    fake_osh = tmp_path / "openshell"
    log = tmp_path / "calls.log"
    fake_osh.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nif echo \"$@\" | grep -q \" sandbox get \"; then exit 1; fi\nif echo \"$@\" | grep -q \"command -v\"; then echo \"/usr/local/bin/opencode\"; exit 0; fi\nexit 0\n")
    fake_osh.chmod(fake_osh.stat().st_mode | stat.S_IEXEC)
    # run sandbox-create --no-jira with isolated HOME
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    env = {**os.environ, "HOME": str(fake_home), "OPENSHELL_BIN": str(fake_osh), "AGENTGATEWAY_API_KEY": "test-key"}
    env.pop("JIRA_CONFIG_FILE", None)
    result = subprocess.run([str(real_bin), "--no-jira"], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text() if log.exists() else ""
    assert "JIRA.md" in calls
    assert "/sandbox/.config/opencode/JIRA.md" in calls
    assert "--provider" not in calls
    assert ".jira/.config.yml" not in calls

def test_use_sandbox_config_omits_config_and_uploads_and_model(tmp_path):
    import unittest.mock as mock
    agents, fake_script, calls, fake_run = _capture_runner(tmp_path)
    with mock.patch("openshell_runner.subprocess.run", side_effect=fake_run):
        with OpenShellSandbox(name="test-sc", agents_dir=agents, create_script=fake_script, openshell_bin="openshell", use_sandbox_config=True) as sb:
            assert sb.model is None
            sb.run_prompt("/sandbox/work/c", "hello", agent="worker")
    create_calls = [c for c in calls if "sandbox-create" in str(c[0])]
    assert any("--no-jira" in c for c in create_calls)
    assert all("--config" not in c for c in create_calls)
    joined = "\n".join(" ".join(c) for c in calls)
    assert "/sandbox/.config/opencode/agents/" not in joined
    assert "/sandbox/.config/opencode/AGENTS.md" not in joined
    assert "--model" not in joined
