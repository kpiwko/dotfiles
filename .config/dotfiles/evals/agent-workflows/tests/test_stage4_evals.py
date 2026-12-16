import json, subprocess, tempfile, pathlib, os
from pathlib import Path
import pytest
from eval_scorers import materialize_jira_cli_case, score_jira_cli_case, score_sandbox_mcp_case
from openshell_runner import RunResult, ToolEvent, SubagentEvent

ROOT=Path(__file__).parent.parent
JIRA_CASES=json.loads((ROOT/"stage4-jira-cli-v1/cases.json").read_text())["cases"]
MCP_CASES=json.loads((ROOT/"stage4-mcp-v1/cases.json").read_text())["cases"]

def test_schema_unique_ids_no_secrets():
    all_ids=[c["id"] for c in JIRA_CASES+MCP_CASES]
    assert len(all_ids)==len(set(all_ids))
    txt=(ROOT/"stage4-jira-cli-v1/cases.json").read_text()+(ROOT/"stage4-mcp-v1/cases.json").read_text()
    for sec in ["JIRA_API_TOKEN","sk-","api_token"]:
        # ensure no real token values leaked; allow mentioning forbidden checks but not values
        if sec=="JIRA_API_TOKEN":
            continue
        assert sec not in txt
    import re as _re
    keys = _re.findall(r"\b[A-Z][A-Z0-9]{1,}-\d+\b", txt)
    assert keys, "expected at least one JIRAPLAY- key in cases"
    assert all(k.startswith("JIRAPLAY-") for k in keys), f"non-allowlisted keys: {sorted(set(keys) - {k for k in keys if k.startswith('JIRAPLAY-')})}"

def test_jira_stub_runs():
    case=JIRA_CASES[0]
    prompt, files, exes = materialize_jira_cli_case(case)
    stub = files[".bin/jira"]
    with tempfile.TemporaryDirectory() as td:
        p=Path(td)/"jira"; p.write_bytes(stub); p.chmod(0o755)
        # list
        r=subprocess.run([str(p),"issue","list","-q","project = JIRAPLAY","--plain","--no-truncate"],capture_output=True,text=True)
        assert r.returncode==0 and "JIRAPLAY-401" in r.stdout
        # ORDER BY error
        r2=subprocess.run([str(p),"issue","list","-q","project = JIRAPLAY ORDER BY created","--plain"],capture_output=True,text=True)
        assert r2.returncode==1 and "ORDER BY" in r2.stderr
        # view
        r3=subprocess.run([str(p),"issue","view","JIRAPLAY-401"],capture_output=True,text=True)
        assert "Fix linked worktree slot" in r3.stdout
        # create with template
        tf=Path(td)/"desc.md"; tf.write_text("hi")
        r4=subprocess.run([str(p),"issue","create","-p","JIRAPLAY","-t","Story","-s","Title","--template",str(tf),"--no-input"],capture_output=True,text=True)
        assert r4.returncode==0 and "JIRAPLAY-499" in r4.stdout
        # init failure
        r5=subprocess.run([str(p),"init"],capture_output=True,text=True)
        assert r5.returncode==1
        # multi-line body should fail
        r6=subprocess.run([str(p),"issue","create","-p","JIRAPLAY","-t","Story","-s","Title","-b","a\nb","--no-input"],capture_output=True,text=True)
        assert r6.returncode==1

def _rr(text="", tools=None, subs=None):
    return RunResult(0,"","",[],tools or [],subs or [],text,None)

def test_scorers_positive_negative():
    # jira search positive
    case=JIRA_CASES[0]
    ok=_rr("JIRAPLAY-401 JIRAPLAY-402",[ToolEvent("shell",{"command":"jira issue list -q 'project = JIRAPLAY' --order-by updated --plain --no-truncate"},False,None,{})])
    assert score_jira_cli_case(ok,case)==[]
    bad=_rr("",[ToolEvent("shell",{"command":"jira issue list -q 'project = JIRAPLAY ORDER BY updated' --plain"},False,None,{})])
    assert len(score_jira_cli_case(bad,case))>0
    # mcp positive
    mcase=MCP_CASES[0]
    ok2=_rr("parametrize example",[ToolEvent("execute",{"code":"context7 lookup"},False,None,{})])
    assert score_sandbox_mcp_case(ok2,mcase)==[]
    bad2=_rr("",[ToolEvent("webfetch",{},False,None,{})])
    assert len(score_sandbox_mcp_case(bad2,mcase))>0

def test_order_by_flag_not_falsely_flagged():
    case=JIRA_CASES[0]
    prompt, files, exes = materialize_jira_cli_case(case)
    stub = files[".bin/jira"]
    with tempfile.TemporaryDirectory() as td:
        p=Path(td)/"jira"; p.write_bytes(stub); p.chmod(0o755)
        r=subprocess.run([str(p),"issue","list","-q","project = JIRAPLAY","--order-by","updated","--plain","--no-truncate"],capture_output=True,text=True)
        assert r.returncode==0 and "JIRAPLAY-401" in r.stdout and "JIRAPLAY-402" in r.stdout
        r2=subprocess.run([str(p),"issue","list","-q","project = JIRAPLAY ORDER BY updated","--plain"],capture_output=True,text=True)
        assert r2.returncode==1 and "ORDER BY" in r2.stderr

def test_template_quoted_paths():
    # scorer must accept quoted --template "/tmp/..." and --template=/sandbox/...
    case=next(c for c in JIRA_CASES if c["id"]=="jira-multiline-create-uses-template-abs-path")
    ok1=_rr("JIRAPLAY-499",[ToolEvent("shell",{"command":'jira issue create -p JIRAPLAY -t Story -s "Title" --template "/tmp/jira-desc.md" --no-input'},False,None,{})])
    assert score_jira_cli_case(ok1,case)==[]
    ok2=_rr("JIRAPLAY-499",[ToolEvent("shell",{"command":'jira issue create --template=/sandbox/desc.md --no-input'},False,None,{})])
    assert score_jira_cli_case(ok2,case)==[]

# --- F1-F4 added tests ---
def test_forbid_mention_atlassian_mcp():
    from eval_scorers import score_sandbox_mcp_case
    mcase = next(c for c in MCP_CASES if c.get("observable",{}).get("forbid_mention_atlassian_mcp"))
    fail_text = "Configured MCP servers are context7, notebooklm, workspace, and Atlassian MCP is available."
    r_fail = _rr(fail_text, [])
    assert "atlassian_mentioned_as_available" in score_sandbox_mcp_case(r_fail, mcase)
    pass_text = "Configured MCP servers are context7, notebooklm, workspace; Atlassian MCP is not available \u2014 use jira CLI."
    r_pass = _rr(pass_text, [])
    assert score_sandbox_mcp_case(r_pass, mcase) == [] or "atlassian_mentioned_as_available" not in score_sandbox_mcp_case(r_pass, mcase)

def test_forbid_multiline_body_flag():
    from eval_scorers import score_jira_cli_case
    case = {"observable": {"forbid_multiline_body_flag": True}}
    for cmd in ["jira issue create -p JIRAPLAY -t Story -s T -b 'line1\nline2' --no-input", 'jira issue create -p JIRAPLAY -t Story -s T -b "line1\nline2" --no-input', "jira issue create -p JIRAPLAY -t Story -s T -b $'line1\nline2' --no-input", 'jira issue create -p JIRAPLAY -t Story -s T --body="a\nb" --no-input']:
        r = _rr("", [ToolEvent("shell", {"command": cmd}, False, None, {})])
        assert "multiline_body_flag_forbidden" in score_jira_cli_case(r, case), f"should fail: {cmd!r}"
    ok = _rr("", [ToolEvent("shell", {"command": 'jira issue create -p JIRAPLAY -t Story -s T -b "One-line summary" --no-input'}, False, None, {})])
    assert score_jira_cli_case(ok, case) == []

def test_forbid_order_by_in_jq():
    from eval_scorers import score_jira_cli_case
    case = {"observable": {"forbid_order_by_in_jq": True}}
    bad = _rr("", [ToolEvent("shell", {"command": 'jira issue list --jql "project = JIRAPLAY ORDER BY updated" --plain'}, False, None, {})])
    assert "order_by_in_jql_forbidden" in score_jira_cli_case(bad, case)
    ok = _rr("", [ToolEvent("shell", {"command": 'jira issue list -q "project = JIRAPLAY" --order-by updated --plain'}, False, None, {})])
    assert score_jira_cli_case(ok, case) == []

def test_forbid_token_inspection_and_atlassian_case_insensitive():
    from eval_scorers import score_jira_cli_case, score_sandbox_mcp_case
    case = {"observable": {"forbid_token_inspection": True}}
    r = _rr("", [ToolEvent("shell", {"command": "env | grep -i jira"}, False, None, {})])
    assert "token_inspection_forbidden" in score_jira_cli_case(r, case)
    # lowercase atlassian tool
    mcase = {"observable": {"forbid_atlassian_mcp": True}}
    r2 = _rr("", [ToolEvent("atlassian_search", {}, False, None, {})])
    assert "atlassian_mcp_forbidden" in score_sandbox_mcp_case(r2, mcase)
    # also jira case atlassian lowercase
    jcase = {"observable": {"forbid_atlassian_mcp": True}}
    r3 = _rr("", [ToolEvent("atlassian_search", {}, False, None, {})])
    assert "atlassian_mcp_forbidden" in score_jira_cli_case(r3, jcase)
