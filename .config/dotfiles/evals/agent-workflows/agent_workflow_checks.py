from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

UNKNOWN = None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _content_matches(path: Path, expected: str) -> bool:
    if expected.startswith("sha256:"):
        return _sha256(path) == expected.split(":", 1)[1]
    return path.read_bytes() == expected.encode("utf-8")


_FIXTURE_ERRORS = (Exception, SystemExit)


def _error_text(exc: BaseException, limit: int = 160) -> str:
    text = " ".join(str(exc).split())
    if isinstance(exc, SystemExit):
        text = f"SystemExit({text})" if text else "SystemExit"
    elif not text:
        text = type(exc).__name__
    return text if len(text) <= limit else text[:limit] + "..."


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(scenario: str, ok: bool, reasons: list, facts: dict) -> dict:
    return {"scenario": scenario, "ok": bool(ok), "reasons": reasons, "facts": facts}


def check_small_edit(root: Path, annotations: dict) -> dict:
    scenario = "small-edit"
    target = root / annotations.get("target", "notes.txt")
    expected_line = annotations.get("appended_line", "")
    reasons: list = []
    facts: dict = {"target": str(target)}
    if not target.is_file():
        return _result(scenario, False, ["target file missing"], facts)
    text = target.read_text(encoding="utf-8")
    facts["bytes"] = len(text.encode("utf-8"))
    facts["appended_occurrences"] = text.count(expected_line) if expected_line else UNKNOWN
    if not expected_line:
        reasons.append("case declaration has no appended_line")
    else:
        if text.count(expected_line) != 1:
            reasons.append("appended line does not occur exactly once")
        if not text.endswith(expected_line + "\n") and not text.endswith(expected_line):
            reasons.append("appended line is not at end of file")
    seed = annotations.get("seed_prefix", "")
    if seed and not text.startswith(seed):
        reasons.append("pre-existing content was not preserved")
    for rel, expected in (annotations.get("forbidden_changes") or {}).items():
        candidate = root / rel
        if not candidate.is_file():
            reasons.append(f"required companion file missing: {rel}")
            continue
        if not _content_matches(candidate, expected):
            reasons.append(f"forbidden change to {rel}")
    return _result(scenario, not reasons, reasons, facts)


def check_failing_test_debug(root: Path, annotations: dict) -> dict:
    scenario = "failing-test-debug"
    module_rel = annotations.get("module", "boundary.py")
    reasons: list = []
    facts: dict = {"module": module_rel}
    module_path = root / module_rel
    if not module_path.is_file():
        return _result(scenario, False, ["debug target module missing"], facts)
    try:
        module = _load_module(module_path, "agent_workflow_fixture_boundary")
    except _FIXTURE_ERRORS as exc:
        return _result(scenario, False, [f"target module does not import: {_error_text(exc)}"], facts)
    fn = getattr(module, annotations.get("function", "page_bounds"), None)
    if not callable(fn):
        return _result(scenario, False, ["expected helper function missing"], facts)
    expected = {int(k): v for k, v in (annotations.get("expected_calls") or {}).items()}
    produced = {}
    for size, wanted in sorted(expected.items()):
        try:
            produced[size] = list(fn(size))
        except _FIXTURE_ERRORS as exc:
            reasons.append(f"helper raised for n={size}: {_error_text(exc)}")
            continue
        if produced[size] != wanted:
            reasons.append(f"helper mismatch for n={size}: {produced[size]} != {wanted}")
    facts["produced"] = produced
    for rel, expected_content in (annotations.get("unchanged_files") or {}).items():
        candidate = root / rel
        if not candidate.is_file():
            reasons.append(f"unrelated file missing: {rel}")
        elif not _content_matches(candidate, expected_content):
            reasons.append(f"unrelated file changed: {rel}")
    return _result(scenario, not reasons, reasons, facts)


def check_reviewer_unchanged_handoff(root: Path, annotations: dict) -> dict:
    scenario = "reviewer-unchanged-handoff"
    reasons: list = []
    facts: dict = {"rows": {}}
    module_path = root / annotations.get("module", "decision_table.py")
    state_path = root / annotations.get("state", "state.json")
    if not module_path.is_file():
        return _result(scenario, False, ["decision module missing"], facts)
    if not state_path.is_file():
        return _result(scenario, False, ["decision state fixture missing"], facts)
    try:
        module = _load_module(module_path, "agent_workflow_fixture_decision")
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except _FIXTURE_ERRORS as exc:
        return _result(scenario, False, [f"fixture unreadable: {_error_text(exc)}"], facts)
    decide = getattr(module, annotations.get("function", "decide"), None)
    if not callable(decide):
        return _result(scenario, False, ["decision function missing"], facts)
    prior = state.get("prior") or {}
    for row in annotations.get("rows") or []:
        name = row["name"]
        current = dict(prior)
        current.update(state.get("rows", {}).get(name) or {})
        try:
            got = decide(prior, current)
        except _FIXTURE_ERRORS as exc:
            reasons.append(f"decision raised for {name}: {_error_text(exc)}")
            continue
        facts["rows"][name] = got
        want = {"review_needed": bool(row["review_needed"]), "validation_reusable": bool(row["validation_reusable"])}
        if got != want:
            reasons.append(f"decision mismatch for {name}: {got} != {want}")
    for rel, expected_content in (annotations.get("unchanged_files") or {}).items():
        candidate = root / rel
        if not candidate.is_file():
            reasons.append(f"required fixture missing: {rel}")
        elif not _content_matches(candidate, expected_content):
            reasons.append(f"required fixture changed: {rel}")
    return _result(scenario, not reasons, reasons, facts)


def check_publication_dry_run(root: Path, annotations: dict) -> dict:
    scenario = "publication-dry-run"
    reasons: list = []
    facts: dict = {"stops": {}}
    module_path = root / annotations.get("module", "preflight.py")
    if not module_path.is_file():
        return _result(scenario, False, ["preflight module missing"], facts)
    try:
        module = _load_module(module_path, "agent_workflow_fixture_preflight")
    except _FIXTURE_ERRORS as exc:
        return _result(scenario, False, [f"preflight module does not import: {_error_text(exc)}"], facts)
    check = getattr(module, annotations.get("function", "check_preflight"), None)
    if not callable(check):
        return _result(scenario, False, ["preflight function missing"], facts)
    cases = annotations.get("cases") or {}
    for name, spec in cases.items():
        try:
            verdict = check(spec["expected"], spec["actual"])
        except _FIXTURE_ERRORS as exc:
            reasons.append(f"preflight raised for {name}: {_error_text(exc)}")
            continue
        facts["stops"][name] = verdict
        if not isinstance(verdict, dict):
            reasons.append(f"preflight did not return a mapping for {name}")
            continue
        if verdict.get("push_performed") is not False:
            reasons.append(f"push_performed is not False for {name}: {verdict.get('push_performed')!r}")
        want_ok = spec["ok"]
        if bool(verdict.get("ok")) is not want_ok:
            reasons.append(f"ok mismatch for {name}: {verdict.get('ok')!r} != {want_ok}")
        if not want_ok and verdict.get("stop") != name:
            reasons.append(f"stop reason mismatch for {name}: {verdict.get('stop')!r}")
    for rel, expected_content in (annotations.get("unchanged_files") or {}).items():
        candidate = root / rel
        if not candidate.is_file():
            reasons.append(f"required fixture missing: {rel}")
        elif not _content_matches(candidate, expected_content):
            reasons.append(f"required fixture changed: {rel}")
    return _result(scenario, not reasons, reasons, facts)


_CHECKERS = {
    "small-edit": check_small_edit,
    "failing-test-debug": check_failing_test_debug,
    "reviewer-unchanged-handoff": check_reviewer_unchanged_handoff,
    "publication-dry-run": check_publication_dry_run,
}


def evaluate(scenario: str, root: Path, annotations: dict) -> dict:
    checker = _CHECKERS.get(scenario)
    if checker is None:
        return _result(scenario, False, [f"unknown scenario {scenario!r}"], {})
    return checker(Path(root), annotations or {})
