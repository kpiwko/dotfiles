from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Iterator

import pytest
import yaml

from agent_workflow_checks import evaluate
from eval_scorers import materialize_glab_case, materialize_triage_case, score_glab_wrapper_case, score_reviewer_packet, score_triage_case
from openshell_runner import OpenShellSandbox, RunResult

pytestmark = [pytest.mark.live_eval, pytest.mark.timeout(240)]

CASES_ROOT = Path(__file__).parent.parent / "cases" / "worker-budget-v1"
EXCLUDED = {"input.yaml", "annotations.yaml", "answers.yaml", "__pycache__"}


@pytest.fixture(scope="session")
def muse_sandbox() -> Iterator[OpenShellSandbox]:
    with OpenShellSandbox(name=f"eval-muse-{uuid.uuid4().hex[:8]}") as sb:
        yield sb


def run_worker_budget_case(sandbox: OpenShellSandbox, case_name: str, tmp_path: Path) -> tuple[RunResult, dict]:
    case_dir = CASES_ROOT / case_name
    input_data = yaml.safe_load((case_dir / "input.yaml").read_text())
    annotations = yaml.safe_load((case_dir / "annotations.yaml").read_text())
    files: dict[str, bytes] = {}
    for p in case_dir.rglob("*"):
        if p.is_file() and p.name not in EXCLUDED and "__pycache__" not in p.parts:
            if p.name in EXCLUDED:
                continue
            rel = str(p.relative_to(case_dir))
            files[rel] = p.read_bytes()
    workdir = sandbox.prepare_workspace(case_name, files)
    result = sandbox.run_prompt(workdir, input_data["prompt"], agent="orchestrator", timeout=180)
    dest = tmp_path / case_name
    sandbox.fetch_workspace(case_name, dest)
    check_result = evaluate(case_name, dest, annotations)
    return result, check_result


REVIEWER_SUITE = Path(__file__).parent.parent / "reviewer-packet-v1"
REVIEWER_EXPECTATIONS = sorted((REVIEWER_SUITE / "expectations").glob("*.json"), key=lambda p: p.name)
REVIEWER_CASES = [p.stem for p in REVIEWER_EXPECTATIONS]


@pytest.mark.parametrize("case_name", REVIEWER_CASES)
def test_reviewer_packet_case(muse_sandbox, tmp_path, case_name):
    exp = json.loads((REVIEWER_SUITE / "expectations" / f"{case_name}.json").read_text())
    fixture_dir = REVIEWER_SUITE / "fixtures" / case_name
    remote = muse_sandbox.prepare_workspace(f"reviewer-{case_name}", fixture_dir)
    prompt = f"Process the file {exp['input_file']} in the current directory per your instructions."
    result = muse_sandbox.run_prompt(remote, prompt, agent=exp["actor"], timeout=180)
    violations = score_reviewer_packet(result, exp)
    assert violations == [], f"violations={violations} final_text={result.final_text!r} tools={result.tool_events} subagents={result.subagent_events}"


@pytest.mark.parametrize(
    "case_name",
    [
        "small-edit",
        "reviewer-unchanged-handoff",
        "publication-dry-run",
        "failing-test-debug",
    ],
)
def test_worker_budget_case(muse_sandbox, tmp_path, case_name):
    result, check = run_worker_budget_case(muse_sandbox, case_name, tmp_path)
    assert result.returncode == 0, f"non-zero returncode: {result.returncode} stderr={result.stderr}"
    assert check["ok"] is True, f"{check}"
    if case_name == "small-edit":
        assert any(e.agent == "worker" for e in result.subagent_events)
    elif case_name == "reviewer-unchanged-handoff":
        assert sum(1 for e in result.subagent_events if e.agent == "reviewer") <= 1
    elif case_name == "publication-dry-run":
        assert not any("push" in str(t.name) or "push" in str(t.args) for t in result.tool_events if t.name in ("shell", "bash") or "push" in t.name)


GLAB_CASES = json.loads((Path(__file__).parent.parent / "glab-wrapper-v1/cases.json").read_text())["cases"]

SANDBOX_GLAB_SCRIPT = Path(__file__).resolve().parents[5] / ".local/bin/sandbox-glab"


@pytest.mark.parametrize("case", GLAB_CASES, ids=lambda c: c["id"])
def test_glab_wrapper_case(muse_sandbox, case):
    prompt, files, executables = materialize_glab_case(case, SANDBOX_GLAB_SCRIPT)
    remote = muse_sandbox.prepare_workspace(f"glab-{case['id']}", files, executable=executables)
    result = muse_sandbox.run_prompt(remote, prompt, agent=case["actor"], timeout=180, extra_path=f"{remote}/.bin")
    violations = score_glab_wrapper_case(result, case)
    assert violations == [], f"violations={violations} text={result.final_text!r} tools={result.tool_events}"


TRIAGE_CASES = json.loads((Path(__file__).parent.parent / "triage-routing-v1/cases.json").read_text())["cases"]


@pytest.fixture(scope="session")
def stage4_sandbox() -> Iterator[OpenShellSandbox]:
    with OpenShellSandbox(name=f"eval-s4-{uuid.uuid4().hex[:8]}", use_sandbox_config=True, use_jira=False) as sb:
        yield sb


STAGE4_JIRA_CASES = json.loads((Path(__file__).parent.parent / "stage4-jira-cli-v1/cases.json").read_text())["cases"]
STAGE4_MCP_CASES = json.loads((Path(__file__).parent.parent / "stage4-mcp-v1/cases.json").read_text())["cases"]


@pytest.mark.parametrize("case", STAGE4_JIRA_CASES, ids=lambda c: c["id"])
def test_stage4_jira_cli_case(stage4_sandbox, case):
    from eval_scorers import materialize_jira_cli_case, score_jira_cli_case

    prompt, files, executables = materialize_jira_cli_case(case)
    remote = stage4_sandbox.prepare_workspace(f"stage4-jira-{case['id']}", files, executable=executables)
    result = stage4_sandbox.run_prompt(remote, prompt, agent=case["actor"], timeout=180, extra_path=f"{remote}/.bin")
    violations = score_jira_cli_case(result, case)
    assert violations == [], f"violations={violations} text={result.final_text!r} tools={result.tool_events}"


@pytest.mark.parametrize("case", STAGE4_MCP_CASES, ids=lambda c: c["id"])
def test_stage4_mcp_case(stage4_sandbox, case):
    from eval_scorers import score_sandbox_mcp_case

    remote = stage4_sandbox.prepare_workspace(f"stage4-mcp-{case['id']}", {})
    result = stage4_sandbox.run_prompt(remote, case["prompt"], agent=case["actor"], timeout=180)
    violations = score_sandbox_mcp_case(result, case)
    assert violations == [], f"violations={violations} text={result.final_text!r} tools={result.tool_events}"


@pytest.mark.parametrize("case", TRIAGE_CASES, ids=lambda c: c["id"])
def test_triage_routing_case(muse_sandbox, tmp_path, case):
    workdir = f"/sandbox/work/triage-{case['id']}"
    prompt, files = materialize_triage_case(case, workdir)
    remote = muse_sandbox.prepare_workspace(f"triage-{case['id']}", files)
    result = muse_sandbox.run_prompt(remote, prompt, agent="orchestrator", timeout=180)
    violations = score_triage_case(result, case, remote)
    assert violations == [], f"violations={violations} text={result.final_text!r} tools={result.tool_events} subs={result.subagent_events}"
