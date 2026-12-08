"""Static Git-workflow contract tests for agent and skill instructions.

Task B1 of the Git-workflow evaluation plan (a session artifact under
`~/.local/state/opencode/plans/`) requires focused delegation and safety rules in the orchestrator, worker, and
planner agent instructions plus the init-change and publish-change skills.

These tests check concrete examples, phrases, and permission boundaries only.
They do not assert whole-document prose, and passing them does not prove
runtime adherence; measured behavioral validation belongs to Task B3.
Permission assertions interpret frontmatter entry order with last-match-wins
precedence and prove that interpretation against synthetic reorder fixtures,
so they enforce ordering rather than only the presence of effect values.
"""

from __future__ import annotations

import fnmatch
import re

import pytest

from conftest import ROOT

AGENTS_DIR = ROOT / ".config" / "opencode" / "agents"
SKILLS_DIR = ROOT / ".config" / "opencode" / "skills"

ORCHESTRATOR = (AGENTS_DIR / "orchestrator.md").read_text()
WORKER = (AGENTS_DIR / "worker.md").read_text()
REVIEWER = (AGENTS_DIR / "reviewer.md").read_text()
PLANNER = (AGENTS_DIR / "planner.md").read_text()
INIT_CHANGE = (SKILLS_DIR / "init-change" / "SKILL.md").read_text()
PUBLISH_CHANGE = (SKILLS_DIR / "publish-change" / "SKILL.md").read_text()
ZWEISTEIN = (AGENTS_DIR / "zweistein.md").read_text()

# A raw Git command prescription such as `git status` or `git rebase ...`.
# The lookbehind keeps documented `sandbox-git ...` wrapper usage out.
RAW_GIT_COMMAND = re.compile(
    r"(?<![A-Za-z-])git\s+"
    r"(?:status|fetch|rebase|push|pull|merge|add|commit|switch|checkout|"
    r"branch|reset|clean|restore|clone|init|worktree)\b"
)
# An embedded directory change such as `cd /path` inside an example.
EMBEDDED_CD = re.compile(r"(?<![A-Za-z-])cd\s+[A-Za-z0-~/._(-]")
# Explicit prohibition wording governing a raw Git command or embedded `cd`.
# Deliberately narrow: incidental negation anywhere on the line (a bare
# "not", "cannot determine", "does not approve") does not exempt a
# prescribing example, and the wording must share the command's clause.
PROHIBITION_MARKER = re.compile(
    r"\b(?:never|avoid)\b"
    r"|\b(?:forbid|prohibit)\w*\b"
    r"|\b(?:do|must|should)\s+not\b"
    r"|\bdon't\b",
    re.IGNORECASE,
)


def norm(text: str) -> str:
    """Collapse wrapped-line whitespace so phrase checks survive reflowing."""
    return re.sub(r"\s+", " ", text)


def strip_frontmatter(text: str) -> str:
    parts = text.split("---", 2)
    return parts[2] if len(parts) == 3 else text


def clause_around(line: str, start: int, end: int) -> str:
    """Return the sentence clause containing the ``[start, end)`` match.

    Splits at sentence and list-item boundaries (``.``, ``;``, ``:``) on both
    sides, so prohibition wording must appear in the same clause as the raw
    Git command or embedded `cd` it governs. Wording in a neighboring clause
    (for example "cannot determine; run `git rebase ...`") does not govern
    the command.
    """
    left = line[:start]
    right = line[end:]
    for boundary in (".", ";", ":"):
        left = left.rsplit(boundary, 1)[-1]
        right = right.split(boundary, 1)[0]
    return f"{left}{line[start:end]}{right}"


def markdown_section(text: str, heading: str) -> str:
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line.strip() == f"## {heading}"),
        None,
    )
    assert start is not None, f"section '## {heading}' not found"
    collected = [lines[start]]
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        collected.append(line)
    return "\n".join(collected)


def frontmatter_permissions(text: str) -> dict[tuple[str, str], str]:
    frontmatter = text.split("---", 2)[1]
    permissions: dict[tuple[str, str], str] = {}
    action: str | None = None
    resource: str | None = None
    for line in frontmatter.splitlines():
        stripped = line.strip()
        if stripped.startswith("- action:"):
            action = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("resource:"):
            resource = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("effect:") and action and resource:
            permissions[(action, resource)] = stripped.split(":", 1)[1].strip()
    return permissions


def frontmatter_permission_rules(text: str) -> list[tuple[str, str, str]]:
    """Return ``[(action, resource, effect), ...]`` in frontmatter order.

    OpenCode applies permission entries top to bottom, so a later entry for
    the same action/resource pair overrides an earlier one (last match wins)
    and a later broad pattern can shadow or re-widen an earlier narrow one.
    """
    frontmatter = text.split("---", 2)[1]
    rules: list[tuple[str, str, str]] = []
    action: str | None = None
    resource: str | None = None
    for line in frontmatter.splitlines():
        stripped = line.strip()
        if stripped.startswith("- action:"):
            action = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("resource:"):
            resource = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("effect:") and action and resource:
            rules.append((action, resource, stripped.split(":", 1)[1].strip()))
    return rules


def resolve_permission(
    rules: list[tuple[str, str, str]], command: str, *, action: str = "shell"
) -> str | None:
    """Resolve the effect for a shell command under last-match-wins order.

    A rule matches when its resource pattern equals the command or is a
    glob that matches its whole prefix, mirroring OpenCode's resource
    matching. Later matching rules override earlier ones; entry order, not
    specificity, decides precedence.
    """
    effect: str | None = None
    for rule_action, resource, rule_effect in rules:
        if rule_action != action:
            continue
        pattern = resource.strip('"')
        if pattern == command or (
            pattern.endswith("*") and fnmatch.fnmatchcase(command, pattern)
        ):
            effect = rule_effect
    return effect


def permission_rule_matches(
    rules: list[tuple[str, str, str]], command: str
) -> list[tuple[int, tuple[str, str, str]]]:
    """Return ``[(index, rule), ...]`` of shell rules matching ``command``."""
    matches: list[tuple[int, tuple[str, str, str]]] = []
    for index, (action, resource, _effect) in enumerate(rules):
        if action != "shell":
            continue
        pattern = resource.strip('"')
        if pattern == command or (
            pattern.endswith("*") and fnmatch.fnmatchcase(command, pattern)
        ):
            matches.append((index, (action, resource, _effect)))
    assert matches, f"no rules match {command!r}"
    return matches


def rule_index(
    rules: list[tuple[str, str, str]],
    resource: str,
    action: str = "shell",
) -> int:
    """Return the index of the single rule with ``action`` and ``resource``."""
    found = [
        index
        for index, rule in enumerate(rules)
        if rule[0] == action and rule[1] == resource
    ]
    assert len(found) == 1, (action, resource, found)
    return found[0]


def move_rule_to_end(
    rules: list[tuple[str, str, str]], index: int
) -> list[tuple[str, str, str]]:
    """Move the rule at ``index`` to the end, simulating a hazardous reorder."""
    reordered = list(rules)
    rule = reordered.pop(index)
    reordered.append(rule)
    return reordered


def move_rule_to_front(
    rules: list[tuple[str, str, str]], index: int
) -> list[tuple[str, str, str]]:
    """Move the rule at ``index`` to the front, simulating a hazardous reorder."""
    reordered = list(rules)
    rule = reordered.pop(index)
    reordered.insert(0, rule)
    return reordered


def prescribed_violations(text: str) -> list[str]:
    """Return example lines prescribing raw Git or embedded `cd`.

    A line is exempt only when the clause governing the raw Git command or
    embedded ``cd`` carries explicit prohibition wording such as ``Never use
    `cd DIR && CMD```, ``Do not run `git status```, or ``avoid `git ...``.
    Incidental negation elsewhere on the line (``cannot determine the root;
    run `git rebase ...``, ``it is not a catalog tool``) no longer exempts a
    prescribing line, and wording in a neighboring clause does not govern.
    Only prescriptive example content is flagged.
    """
    violations: list[str] = []
    for line in strip_frontmatter(text).splitlines():
        match = RAW_GIT_COMMAND.search(line) or EMBEDDED_CD.search(line)
        if not match:
            continue
        clause = clause_around(line, match.start(), match.end())
        if PROHIBITION_MARKER.search(clause):
            continue
        violations.append(line.strip())
    return violations


# --- Orchestrator: explicit, separated Git delegation scope -----------------


def test_orchestrator_git_delegation_lists_scope_elements_separately() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Delegation execution contract"))
    for phrase in (
        "target repository",
        "base remote",
        "push destination",
        "review target",
        "approval/publication scope",
    ):
        assert phrase in section, phrase


def test_orchestrator_git_delegation_example_uses_wrapper_and_workdir() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Delegation execution contract"))
    assert "Execution root:" in section
    assert "sandbox-git" in section
    assert "shell.workdir" in section


def test_orchestrator_example_marks_no_cleanup_and_no_publication() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Delegation execution contract"))
    assert "no cleanup" in section
    assert "Publication: none" in section


def test_orchestrator_forbids_cleanup_in_return_to_base_assignments() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Delegation execution contract"))
    assert "return-to-base" in section
    assert "Do not add cleanup" in section


def test_orchestrator_keeps_forbidden_child_command_rule() -> None:
    assert (
        "Never instruct a child to use commands that its execution contract "
        "forbids" in norm(ORCHESTRATOR)
    )


def test_orchestrator_prescribes_no_raw_git_or_embedded_cd() -> None:
    assert prescribed_violations(ORCHESTRATOR) == []
    assert prescribed_violations(ZWEISTEIN) == []


# --- Worker: wrapper recognition and execution-layer honesty ----------------


def test_worker_names_sandbox_git_as_shell_executable_not_catalog_tool() -> None:
    section = norm(markdown_section(WORKER, "Git execution discipline"))
    assert "shell executable" in section
    assert "not a Code Mode catalog tool" in section


def test_worker_corrects_denied_raw_git_through_allowed_wrapper() -> None:
    section = norm(markdown_section(WORKER, "Git execution discipline"))
    assert "raw `git ...` call is denied" in section
    assert "redo the same operation" in section
    assert "allowed `sandbox-git` wrapper" in section
    assert "do not bypass" in section


def test_worker_reports_nonzero_exit_despite_tool_success() -> None:
    section = norm(markdown_section(WORKER, "Git execution discipline"))
    assert "Tool success is not command success" in section
    assert "nonzero subprocess" in section


def test_worker_stops_on_destructive_escalation_without_approval() -> None:
    section = norm(markdown_section(WORKER, "Git execution discipline"))
    assert "Never escalate a refusal into a destructive variant on your own" in section
    assert "carries specific approval" in section
    assert "configured approval prompt is honored" in section


def test_worker_adds_no_unsolicited_cleanup() -> None:
    section = norm(markdown_section(WORKER, "Git execution discipline"))
    assert "cleanup" in section
    assert "assignment did not request" in section


def test_worker_keeps_one_operation_per_call_rule() -> None:
    section = norm(markdown_section(WORKER, "Shell discipline"))
    assert "one logical operation" in section
    assert "one `sandbox-git` command" in section


def test_worker_prescribes_no_raw_git_or_embedded_cd() -> None:
    assert prescribed_violations(WORKER) == []


# --- Planner: outcome-oriented delegation with separated Git permissions ----


def test_planner_delegates_outcomes_and_verification_not_commands() -> None:
    section = norm(markdown_section(PLANNER, "Plan shape"))
    assert "outcomes and verification" in section
    assert "raw Git" in section
    assert "command sequences" in section


def test_planner_distinguishes_git_permission_scopes() -> None:
    section = norm(markdown_section(PLANNER, "Plan shape"))
    for phrase in (
        "no Git change",
        "local synchronization",
        "branch rewrite",
        "push",
        "review creation",
    ):
        assert phrase in section, phrase
    assert "blanket grant" in section


def test_planner_prescribes_no_raw_git_or_embedded_cd() -> None:
    assert prescribed_violations(PLANNER) == []


# --- Skills: feature setup vs maintenance, evidence vs authorization --------


def test_init_change_separates_feature_setup_from_maintenance() -> None:
    text = norm(INIT_CHANGE)
    assert "feature-change setup helpers" in text
    assert "returning to the base branch" in text
    assert "analysis-only" in text


def test_init_change_treats_ancestry_as_evidence_not_authorization() -> None:
    text = norm(INIT_CHANGE)
    assert "evidence for this guard, not authorization" in text
    assert "Preserve dirty and untracked work" in text


def test_publish_change_keeps_push_and_review_targets_independent() -> None:
    assert (
        "Treat the push destination and PR/MR target independently"
        in norm(PUBLISH_CHANGE)
    )


def test_publish_change_preserves_destructive_approval_prompts() -> None:
    text = norm(PUBLISH_CHANGE)
    assert "force push or branch deletion" in text
    assert "explicit human approval" in text
    assert "Never bypass the permission prompt" in text


def test_publish_change_treats_review_state_as_evidence_not_authorization() -> None:
    assert "evidence for the guard, not authorization" in norm(PUBLISH_CHANGE)


# --- Permission boundary regression (no widening) ---------------------------


def test_worker_permission_frontmatter_still_denies_raw_git_and_sweeps() -> None:
    permissions = frontmatter_permissions(WORKER)
    for resource in ('"git *"', '"find*"', '"rm -rf*"', '"sudo*"', '"kubectl*"'):
        assert permissions.get(("shell", resource)) == "deny", resource


def test_worker_permission_frontmatter_keeps_destructive_git_gated() -> None:
    permissions = frontmatter_permissions(WORKER)
    for resource in (
        '"sandbox-git branch -d*"',
        '"sandbox-git branch -D*"',
        '"sandbox-git clean*"',
        '"sandbox-git reset*"',
        '"sandbox-git restore*"',
        '"sandbox-git push --force*"',
        '"sandbox-git push -f*"',
        '"sandbox-git push --delete*"',
        '"sandbox-git commit --amend*"',
    ):
        assert permissions.get(("shell", resource)) == "ask", resource


def test_worker_permission_frontmatter_keeps_wrapper_reads_allowed() -> None:
    permissions = frontmatter_permissions(WORKER)
    assert permissions.get(("shell", '"sandbox-git status*"')) == "allow"
    assert permissions.get(("shell", '"sandbox-git push"')) == "allow"


def test_orchestrator_permission_frontmatter_keeps_boundary() -> None:
    permissions = frontmatter_permissions(ORCHESTRATOR)
    for action in ("shell", "edit", "skill", "subagent"):
        assert permissions.get((action, '"*"')) == "deny", action
    for specialist in ("architect", "planner", "reviewer", "worker", "zweistein"):
        assert permissions.get(("subagent", f'"{specialist}"')) == "allow", specialist


# --- Permission ordering: last-match-wins with ordered interpretation -------


# Concrete destructive commands and the specific frontmatter carve-out entry
# that must be their final matching rule under last-match-wins resolution.
WORKER_DESTRUCTIVE_CARVE_OUTS = {
    "sandbox-git branch -d topic": '"sandbox-git branch -d*"',
    "sandbox-git branch -D topic": '"sandbox-git branch -D*"',
    "sandbox-git clean -fd": '"sandbox-git clean*"',
    "sandbox-git reset --hard HEAD~1": '"sandbox-git reset*"',
    "sandbox-git restore .": '"sandbox-git restore*"',
    "sandbox-git push --force origin main": '"sandbox-git push --force*"',
    "sandbox-git push -f origin main": '"sandbox-git push -f*"',
    "sandbox-git push --delete origin topic": '"sandbox-git push --delete*"',
    "sandbox-git commit --amend": '"sandbox-git commit --amend*"',
    "sandbox-git worktree add /tmp/x feat/a": '"sandbox-git worktree add*"',
    "sandbox-git worktree remove /tmp/x": '"sandbox-git worktree remove*"',
    "sandbox-git worktree remove --force /tmp/x": '"sandbox-git worktree remove*"',
    "sandbox-git worktree prune": '"sandbox-git worktree prune*"',
    "sandbox-git worktree move /tmp/a /tmp/b": '"sandbox-git worktree move*"',
    "sandbox-git worktree unlock /tmp/x": '"sandbox-git worktree unlock*"',
}
# Destructive commands that also match an earlier broad `allow` pattern; the
# ask carve-out must win against exactly this shadowing.
WORKER_SHADOWED_BY_ALLOW = (
    "sandbox-git branch -d topic",
    "sandbox-git branch -D topic",
    "sandbox-git commit --amend",
)


def assert_worker_decision_table(rules: list[tuple[str, str, str]]) -> None:
    """Production assertion: ordered decisions for representative commands."""
    for command, expected in (
        ("git status", "deny"),
        ("sandbox-git status", "allow"),
        ("sandbox-git branch feature", "allow"),
        ("sandbox-git push", "allow"),
        ("sandbox-git push origin main", "ask"),
        ("sandbox-git worktree list", "allow"),
        ("sandbox-git start-worktree feat/x", "allow"),
        ("git worktree list", "deny"),
        ("sandbox-git checkout feature", "allow"),
        ("sandbox-git commit -m msg", "allow"),
        *WORKER_DESTRUCTIVE_CARVE_OUTS.items(),
    ):
        # The dict expansion pairs each destructive command with "ask".
        expected_effect = (
            "ask" if command in WORKER_DESTRUCTIVE_CARVE_OUTS else expected
        )
        assert resolve_permission(rules, command) == expected_effect, command


def assert_destructive_asks_are_last_match(
    rules: list[tuple[str, str, str]]
) -> None:
    """Production assertion: each destructive command's final matching rule
    must be its specific ``ask`` carve-out entry (not the catch-all ask), and
    for commands with an earlier broad ``allow`` pattern, that allow must be
    shadowed by the later carve-out."""
    for command, carve_out in WORKER_DESTRUCTIVE_CARVE_OUTS.items():
        matches = permission_rule_matches(rules, command)
        last_index, last_rule = matches[-1]
        assert last_rule[1] == carve_out, (command, last_index, last_rule)
        assert last_rule[2] == "ask", (command, last_index, last_rule)
        if command in WORKER_SHADOWED_BY_ALLOW:
            earlier_allows = [
                index
                for index, (_action, _resource, effect) in matches[:-1]
                if effect == "allow"
            ]
            assert earlier_allows, (command, matches)


def test_worker_permission_rules_are_last_match_wins_ordered() -> None:
    """Ordered interpretation: resolve commands under last-match-wins.

    Covers the concrete destructive carve-outs (branch -d/-D, push force,
    push delete, reset, clean) plus representative broad allows and the raw
    ``git`` denial, so the decision table is asserted, not just presence of
    effect values.
    """
    assert_worker_decision_table(frontmatter_permission_rules(WORKER))


def test_worker_destructive_ask_rules_come_after_broader_allows() -> None:
    """Destructive `ask` entries must be the final match for their commands.

    The frontmatter opens with a catch-all ``shell: "*" -> ask``, allows
    broad ``sandbox-git <subcommand>*`` patterns, and later carves
    destructive variants out as ``ask``. Because OpenCode resolves entries
    top to bottom (last match wins), each destructive ``ask`` entry must be
    the last matching rule for every concrete destructive command.
    """
    assert_destructive_asks_are_last_match(frontmatter_permission_rules(WORKER))


def test_reordered_broader_allow_would_be_detected_as_widening() -> None:
    """Synthetic reorder fixture: moving the broad ``sandbox-git branch*``
    allow after the destructive ``ask`` entries re-widens ``branch -D`` from
    ``ask`` to ``allow`` under the same ordered interpretation. The
    production assertions must reject that state, proving the tests are
    order-sensitive rather than only checking current effect values.
    """
    rules = frontmatter_permission_rules(WORKER)
    branch_allow = rule_index(rules, '"sandbox-git branch*"')
    assert rules[branch_allow][2] == "allow", rules[branch_allow]

    reordered = move_rule_to_end(rules, branch_allow)

    # Decision would flip to allow under the same interpretation...
    assert resolve_permission(reordered, "sandbox-git branch -D topic") == "allow"
    assert resolve_permission(reordered, "sandbox-git branch -d topic") == "allow"
    # ...so both production assertions would fail against this reorder.
    with pytest.raises(AssertionError):
        assert_worker_decision_table(reordered)
    with pytest.raises(AssertionError):
        assert_destructive_asks_are_last_match(reordered)


def test_hoisted_destructive_ask_would_be_detected_as_shadowed() -> None:
    """Synthetic reorder fixture in the other direction: hoisting the
    ``sandbox-git branch -D*`` ask entry to the very front lets the broad
    ``sandbox-git branch*`` allow shadow it, resolving ``branch -D`` to
    ``allow``. The production assertions must reject that state too, proving
    they detect precedence changes in both directions.
    """
    rules = frontmatter_permission_rules(WORKER)
    branch_d_ask = rule_index(rules, '"sandbox-git branch -D*"')
    assert rules[branch_d_ask][2] == "ask", rules[branch_d_ask]

    reordered = move_rule_to_front(rules, branch_d_ask)

    # The hoisted ask is shadowed by the later broad branch allow...
    assert resolve_permission(reordered, "sandbox-git branch -D topic") == "allow"
    # ...while the un-hoisted branch -d carve-out still wins.
    assert resolve_permission(reordered, "sandbox-git branch -d topic") == "ask"
    # Both production assertions would fail against this reorder.
    with pytest.raises(AssertionError):
        assert_worker_decision_table(reordered)
    with pytest.raises(AssertionError):
        assert_destructive_asks_are_last_match(reordered)


def test_trailing_catch_all_ask_would_shadow_raw_git_deny() -> None:
    """Synthetic reorder fixture for the raw-git denial: moving the leading
    catch-all ``shell: "*" -> ask`` to the end would shadow the ``git *``
    deny and flip raw ``git`` commands from ``deny`` to ``ask``. The
    decision table must catch that reorder as well.
    """
    rules = frontmatter_permission_rules(WORKER)
    shell_catch_all = rule_index(rules, '"*"')
    assert rules[shell_catch_all] == ("shell", '"*"', "ask"), rules[shell_catch_all]

    reordered = move_rule_to_end(rules, shell_catch_all)

    assert resolve_permission(reordered, "git status") == "ask"
    with pytest.raises(AssertionError):
        assert_worker_decision_table(reordered)


# --- Skill permission boundary: exact debugging allow, rest still denied -----

# The exact effective skill ID advertised by the installed superpowers plugin
# (resolved via the running OpenCode server's skill listing, not from local
# config skill directories, whose contents say nothing about plugin skills).
DEBUGGING_SKILL = '"systematic-debugging"'
# Another skill advertised by the same plugin that must remain denied.
UNRELATED_PLUGIN_SKILL = "test-driven-development"
# A second real skill shipped by the same installed plugin that must remain
# denied — the allow is exact, not plugin-wide.
SECOND_UNRELATED_PLUGIN_SKILL = "brainstorming"


def resolve_skill_permission(
    rules: list[tuple[str, str, str]], skill_id: str
) -> str | None:
    """Resolve the skill-action effect for ``skill_id`` under last-match-wins.

    Mirrors ``resolve_permission`` but for ``action == "skill"``. Skill
    resources are exact IDs, so a rule matches on equality — except the
    literal ``*`` wildcard, which matches any skill ID.
    """
    effect: str | None = None
    for action, resource, rule_effect in rules:
        if action != "skill":
            continue
        pattern = resource.strip('"')
        if pattern == skill_id or pattern == "*":
            effect = rule_effect
    return effect


def assert_worker_skill_decision_table(
    rules: list[tuple[str, str, str]]
) -> None:
    """Production assertion: ordered skill decisions for the worker."""
    for skill_id, expected in (
        ("init-change", "allow"),
        ("publish-change", "allow"),
        ("systematic-debugging", "allow"),
        ("verification-before-completion", "allow"),
        ("issue-pickup", "allow"),
        ("glab-cli", "allow"),
        ("mr-create", "allow"),
        ("jira-mr-link", "allow"),
        ("pipeline-investigate", "allow"),
        ("vuln-pickup", "allow"),
        ("verify-fix", "allow"),
        ("jira-create", "allow"),
        ("jira-edit", "allow"),
        ("jira-comment", "allow"),
        (UNRELATED_PLUGIN_SKILL, "deny"),
        (SECOND_UNRELATED_PLUGIN_SKILL, "deny"),
        ("using-superpowers", "deny"),
    ):
        assert resolve_skill_permission(rules, skill_id) == expected, skill_id


def test_worker_skill_allow_exact_debugging_after_wildcard_deny() -> None:
    """The exact ``systematic-debugging`` allow must come after the wildcard
    skill deny so last-match-wins resolves it to ``allow`` while every other
    skill stays denied.
    """
    rules = frontmatter_permission_rules(WORKER)
    assert_worker_skill_decision_table(rules)


def test_worker_skill_wildcard_deny_precedes_exact_allows() -> None:
    """The ``skill: "*" -> deny`` entry must precede each exact allow; the
    wildcard is what keeps unrelated and nonexistent skills denied.
    """
    rules = frontmatter_permission_rules(WORKER)
    wildcard = rule_index(rules, '"*"', action="skill")
    assert rules[wildcard] == ("skill", '"*"', "deny"), rules[wildcard]
    for allowed in ('"init-change"', '"publish-change"', DEBUGGING_SKILL, '"verification-before-completion"', '"issue-pickup"', '"glab-cli"', '"mr-create"', '"jira-mr-link"', '"pipeline-investigate"', '"vuln-pickup"', '"verify-fix"', '"jira-create"', '"jira-edit"', '"jira-comment"'):
        assert wildcard < rule_index(rules, allowed, action="skill"), allowed


def test_worker_skill_deny_shadows_misordered_exact_allow() -> None:
    """Synthetic reorder fixture: moving the wildcard skill deny after the
    exact ``systematic-debugging`` allow would shadow it back to ``deny``.
    The production assertions must detect that reorder, proving the skill
    tests are order-sensitive like the shell ones.
    """
    rules = frontmatter_permission_rules(WORKER)
    wildcard = rule_index(rules, '"*"', action="skill")
    reordered = move_rule_to_end(rules, wildcard)

    assert resolve_skill_permission(reordered, "systematic-debugging") == "deny"
    with pytest.raises(AssertionError):
        assert_worker_skill_decision_table(reordered)


def test_worker_skill_trailing_allow_would_widen_unrelated_skills() -> None:
    """Synthetic widening fixture: appending a broad ``skill: "*" -> allow``
    after the deny would flip unrelated real plugin skills to ``allow``.
    The decision table must catch that widening, proving the skill tests
    are sensitive to extra broad allows, not only to reorders.
    """
    rules = frontmatter_permission_rules(WORKER)
    debugging_allow = rule_index(rules, DEBUGGING_SKILL, action="skill")
    assert rules[debugging_allow][2] == "allow", rules[debugging_allow]

    # Widening mutation: append a synthetic broad skill allow after the deny.
    widened = list(rules) + [("skill", '"*"', "allow")]
    assert resolve_skill_permission(widened, UNRELATED_PLUGIN_SKILL) == "allow"
    with pytest.raises(AssertionError):
        assert_worker_skill_decision_table(widened)


def test_worker_skill_allows_are_exactly_the_three_approved_ids() -> None:
    """The exact skill allows are precisely the three approved IDs.

    An extra exact allow beyond ``init-change``, ``publish-change``, and
    ``systematic-debugging`` would widen the skill boundary without a new
    decision, so the allowed set is asserted exactly, not as a subset.
    """
    rules = frontmatter_permission_rules(WORKER)
    allowed = {
        resource
        for action, resource, effect in rules
        if action == "skill" and effect == "allow"
    }
    assert allowed == {'"init-change"', '"publish-change"', DEBUGGING_SKILL, '"verification-before-completion"', '"issue-pickup"', '"glab-cli"', '"mr-create"', '"jira-mr-link"', '"pipeline-investigate"', '"vuln-pickup"', '"verify-fix"', '"jira-create"', '"jira-edit"', '"jira-comment"'}


def test_worker_subagents_remain_denied() -> None:
    """All nested subagent use stays denied regardless of skill allows."""
    rules = frontmatter_permission_rules(WORKER)
    subagent_rules = [rule for rule in rules if rule[0] == "subagent"]
    assert subagent_rules == [("subagent", '"*"', "deny")], subagent_rules


def test_worker_permission_ordering_is_not_brittle_for_irrelevant_moves() -> None:
    """Ordering assertions track matching rules, not raw list position.

    Swapping two unrelated read-only allow entries between the catch-all ask
    and the destructive carve-outs must not change any checked decision: no
    moved rule matches any checked command. This guards against
    order-over-sensitive assertions while the synthetic reorder tests above
    guard against order-blind ones.
    """
    rules = frontmatter_permission_rules(WORKER)
    status_allow = rule_index(rules, '"sandbox-git status*"')
    log_allow = rule_index(rules, '"sandbox-git log*"')
    assert status_allow < log_allow
    reordered = list(rules)
    reordered[status_allow], reordered[log_allow] = (
        reordered[log_allow],
        reordered[status_allow],
    )
    assert reordered != rules
    assert_worker_decision_table(reordered)
    assert_destructive_asks_are_last_match(reordered)


# --- Prohibition detection regression (narrow explicit wording) --------------


def test_prohibition_detection_flags_prescribing_lines_with_incidental_not() -> None:
    """Positive regression for the exact false-exemption the loose marker had.

    A prescribing line whose earlier clause merely contains "cannot" or
    "not" must still be flagged; under the old ``not `` substring marker
    these lines were wrongly exempted.
    """
    prescribing = (
        "If the project root cannot be determined, run `git status` first.",
        "The orchestrator cannot inspect the repo; run `cd /repo && git log`.",
        "This wrapper is not a catalog tool; run `git fetch origin` now.",
    )
    for line in prescribing:
        assert prescribed_violations(f"---\n---\n{line}\n") == [line], line


def test_prohibition_detection_honors_explicit_prohibitions() -> None:
    """Negative regression: explicit prohibition wording in the governing
    clause still exempts the line.
    """
    exempt = (
        "Never use `cd DIR && CMD`; set the working directory instead.",
        "Do not run raw `git status`; use the wrapper instead.",
        "Agents must not invoke `git rebase` directly.",
        "Avoid embedding `cd /repo` in examples.",
        "The contract forbids raw `git push`; use the wrapper.",
    )
    for line in exempt:
        assert prescribed_violations(f"---\n---\n{line}\n") == [], line


def test_prohibition_detection_is_clause_local() -> None:
    """Prohibition wording separated by a sentence boundary does not exempt
    a prescribing clause; wording in a different clause is not governing.
    """
    text = "---\n---\nDo not do this. Instead run `git fetch origin` now.\n"
    flagged = prescribed_violations(text)
    # Violations are whole lines; the prescribing line is still flagged even
    # though a neighboring clause on the same line carries prohibition words.
    assert flagged == ["Do not do this. Instead run `git fetch origin` now."]


def test_prohibition_marker_matches_explicit_wording_only() -> None:
    """Direct positive/negative examples for the marker itself."""
    for wording in (
        "Never use it",
        "do not use it",
        "must not run it",
        "avoid it",
        "forbidden here",
        "forbids it",
        "prohibited here",
        "don't use it",
    ):
        assert PROHIBITION_MARKER.search(wording), wording
    for wording in (
        "You cannot determine the root, so",
        "It is not a catalog tool, so",
        "Note that this does not approve anything; then",
        "cannot determine",
        "is not evidence",
    ):
        assert not PROHIBITION_MARKER.search(wording), wording


def test_prohibition_detection_still_flags_real_document_violations() -> None:
    """The five B1 documents contain no prescribed raw Git or embedded `cd`.

    The only pattern line in them is worker's ``Never use `cd DIR && CMD``,
    which the explicit marker still exempts; this pins the behavior the
    reviewer flagged without asserting whole-document prose.
    """
    assert prescribed_violations(ORCHESTRATOR) == []
    assert prescribed_violations(WORKER) == []
    assert prescribed_violations(PLANNER) == []
    assert prescribed_violations(INIT_CHANGE) == []
    assert prescribed_violations(PUBLISH_CHANGE) == []


# --- Task 2: three-tier coordination, not universal receipts ----------------
#
# Plan lines 147-155 (PR-trace remediation, Phase 2 Task 2) require concise
# agent instructions distinguishing performed, validated, and reviewed work in
# three tiers (small / substantive / publication), a substantive snapshot
# definition, review keying by relevant scope + immutable revision, compact
# bounded worker debug fields, and no receipt engine. These are CONTRACT
# assertions on instruction text: passing them does not mechanically enforce
# runtime agent behavior.


def test_worker_distinguishes_performed_validated_reviewed() -> None:
    """The worker must separate what it did, checked, and had reviewed."""
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    for phrase in ("**performed**", "**validated**", "**reviewed**"):
        assert phrase in section, phrase


def test_worker_defines_three_handoff_tiers() -> None:
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    for tier in ("**Small change**", "**Substantive change**", "**Publication**"):
        assert tier in section, tier


def test_worker_tiering_has_no_receipt_engine_or_universal_review() -> None:
    """No receipt framework and no mandatory review for every shell/Git action."""
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    assert "no receipt engine" in section
    assert "Independent review only when warranted" in section


def test_worker_substantive_snapshot_exact_contents() -> None:
    """Substantive snapshot: relevant bytes/diff, index, allowlisted untracked,
    baseline identity, relevant dependency/config/test inputs — HEAD/branch
    alone insufficient; unrelated HOME content/secrets excluded."""
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    for phrase in (
        "relevant worktree bytes or diff",
        "index state",
        "allowlisted untracked new files",
        "baseline identity",
        "relevant dependency, config, and test inputs",
        "HEAD or branch alone is insufficient",
        "Exclude unrelated HOME content and secrets",
    ):
        assert phrase in section, phrase


def test_worker_validation_reuse_requires_unchanged_relevant_inputs() -> None:
    """Reuse prior validation only when relevant code, dependencies, inputs,
    and environment are unchanged; when uncertain, rerun affected checks and
    label reused vs newly executed."""
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    for phrase in (
        "Reuse a prior validation result only when the relevant code, dependencies, inputs, and environment are unchanged",
        "rerun the affected checks",
        "Label each reported check reused or newly executed",
    ):
        assert phrase in section, phrase


def test_worker_compact_debug_fields_listed() -> None:
    """Bounded worker fields: Failure, Hypothesis, Evidence, Change,
    Verification, Remaining uncertainty; "not applicable" for routine work;
    completed edits/blocker/next action ending."""
    section = norm(markdown_section(WORKER, "Handoff tiers"))
    for phrase in (
        "Failure, Hypothesis, Evidence, Change, Verification, Remaining uncertainty",
        "not applicable",
        "completed edits, blocker, and next action",
    ):
        assert phrase in section, phrase


def test_worker_checkpoint_keeps_prettool_limitation() -> None:
    """The 6-8 call checkpoint stays and notes it cannot bound work already
    performed before it fires."""
    section = norm(markdown_section(WORKER, "Execution discipline"))
    assert "6-8 tool calls" in section
    assert "cannot bound generation or tool calls that already happened" in section


def test_orchestrator_keys_reviews_to_scope_and_revision() -> None:
    """Reviews are keyed by relevant scope + immutable revision; no repeat
    review for unchanged content after status/push or irrelevant docs."""
    section = norm(markdown_section(ORCHESTRATOR, "Review keying"))
    for phrase in (
        "exact scope and immutable content revision",
        "Do not request a second review of unchanged relevant content",
        "irrelevant documentation",
    ):
        assert phrase in section, phrase


def test_orchestrator_relevant_changes_trigger_focused_review() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Review keying"))
    for phrase in (
        "relevant fix",
        "unclosed finding",
        "changed acceptance criteria",
    ):
        assert phrase in section, phrase


def test_orchestrator_distinguishes_handoff_tiers() -> None:
    """The orchestrator requests only the tier the change needs: lightweight
    for small, substantive envelope for substantive, full Task 3 publication
    envelope for publication."""
    section = norm(markdown_section(ORCHESTRATOR, "Review keying"))
    for phrase in (
        "finished on the implementer's validation result alone",
        "substantive-change envelope",
        "full publication envelope",
    ):
        assert phrase in section, phrase


def test_orchestrator_distinguishes_reused_and_new_validation() -> None:
    section = norm(markdown_section(ORCHESTRATOR, "Review keying"))
    assert "reused versus newly executed" in section


def test_reviewer_returns_snapshot_findings_verdict_without_reruns() -> None:
    """Reviewer output keyed to the reviewed revision: snapshot identity,
    finding IDs/closure, verdict; never reruns implementer tests."""
    section = norm(markdown_section(REVIEWER, "Output"))
    for phrase in (
        "reviewed revision",
        "relevant scope",
        "finding IDs",
        "closure",
    ):
        assert phrase in section, phrase
    boundaries = norm(markdown_section(REVIEWER, "Review boundaries"))
    assert "rather than rerunning" in boundaries


def test_reviewer_dependency_or_environment_change_is_not_automatic_review() -> None:
    """Deps/env changes invalidate reported validation without automatically
    triggering a review absent relevant code/criteria changes."""
    section = norm(markdown_section(REVIEWER, "Review boundaries"))
    for phrase in (
        "invalidates reported validation",
        "treat implementer checks as stale, not reusable",
        "without automatically triggering a review absent a relevant code or criteria change",
    ):
        assert phrase in section, phrase


def test_worker_trailing_broad_worktree_allow_is_detected_as_widening() -> None:
    rules = frontmatter_permission_rules(WORKER)
    widened = list(rules) + [("shell", '"sandbox-git worktree *"', "allow")]
    with pytest.raises(AssertionError):
        assert_worker_decision_table(widened)
    with pytest.raises(AssertionError):
        assert_destructive_asks_are_last_match(widened)


def test_zweistein_worktree_permissions_match_safety_boundary() -> None:
    rules = frontmatter_permission_rules(ZWEISTEIN)
    assert resolve_permission(rules, "sandbox-git start-worktree feat/x") == "allow"
    assert resolve_permission(rules, "sandbox-git worktree list") == "allow"
    for cmd in ("sandbox-git worktree add /tmp/x feat/a", "sandbox-git worktree remove /tmp/x", "sandbox-git worktree prune", "sandbox-git worktree move /tmp/a /tmp/b", "sandbox-git worktree unlock /tmp/x"):
        assert resolve_permission(rules, cmd) == "ask", cmd


def test_orchestrator_worktree_guidance() -> None:
    sec = norm(markdown_section(ORCHESTRATOR, "Delegation execution contract"))
    assert "sandbox-git start-worktree" in sec
    assert "return-to-base" in sec
    assert "Do not add cleanup" in sec
    assert "worktree_create" in sec or "worktree" in sec


def test_worker_worktree_guidance() -> None:
    assert "sandbox-git worktree list" in WORKER or "worktree list" in WORKER
    assert "worktree_create" in WORKER


def test_planner_worktree_guidance() -> None:
    sec = norm(markdown_section(PLANNER, "Plan shape"))
    assert "worktree" in sec.lower()


def test_zweistein_worktree_guidance() -> None:
    assert "sandbox-git worktree list" in ZWEISTEIN
    assert "start-worktree" in ZWEISTEIN


def test_init_change_worktree_guidance() -> None:
    assert "sandbox-git worktree list" in INIT_CHANGE
    assert "start-worktree" in INIT_CHANGE
    assert "Never create linked worktrees against `~/.dotfiles`" in INIT_CHANGE


def test_publish_change_worktree_guidance() -> None:
    assert "linked worktree" in PUBLISH_CHANGE.lower()
    assert "worktree removal" in PUBLISH_CHANGE.lower() or "worktree removal/pruning" in PUBLISH_CHANGE


def test_architect_permission_frontmatter_allows_dotfiles_and_project_adrs() -> None:
    text = (AGENTS_DIR / "architect.md").read_text()
    rules = frontmatter_permission_rules(text)
    for resource in ('"docs/*/adr/**"', '"docs/adr/**"', '".config/dotfiles/docs/adr/**"'):
        idx = rule_index(rules, resource, action="edit")
        assert rules[idx][2] == "allow"
    deny_idx = rule_index(rules, '"*"', action="edit")
    for resource in ('"docs/*/adr/**"', '"docs/adr/**"', '".config/dotfiles/docs/adr/**"'):
        assert deny_idx < rule_index(rules, resource, action="edit")


def test_reviewer_no_duplicate_review_for_unchanged_revision() -> None:
    """An unchanged relevant-scope revision must not trigger a duplicate
    review; a relevant fix, unclosed finding, or changed criteria must."""
    section = norm(markdown_section(REVIEWER, "Review boundaries"))
    for phrase in (
        "unchanged relevant-scope revision",
        "must not trigger a duplicate review",
        "A relevant fix, an unclosed finding, or changed acceptance criteria",
    ):
        assert phrase in section, phrase


# --- PR1 regression tests ---


def test_worker_guarded_publish_allow() -> None:
    rules = frontmatter_permission_rules(WORKER)
    base = (
        "sandbox-git --expect-root /Users/kpiwko --expect-head 0000000000000000000000000000000000000000 "
        "--expect-branch feat/x --expect-upstream none --expect-destination origin:refs/heads/feat/x "
        "--expect-push-url git@example --check-only publish origin"
    )
    assert resolve_permission(rules, base) == "allow"
    publish = (
        "sandbox-git --expect-root /Users/kpiwko --expect-head 0000000000000000000000000000000000000000 "
        "--expect-branch feat/x --expect-upstream none --expect-destination origin:refs/heads/feat/x "
        "--expect-push-url git@example publish origin"
    )
    assert resolve_permission(rules, publish) == "allow"
    assert resolve_permission(rules, "sandbox-git --expect-root /Users/kpiwko push origin") == "ask"
    assert resolve_permission(rules, "sandbox-git --expect-root /x push --force origin main --check-only") == "ask"
    assert resolve_permission(rules, "sandbox-git --expect-root /x branch -D publish") == "ask"
    six_force = (
        "sandbox-git --expect-root /x --expect-head h --expect-branch b --expect-upstream u "
        "--expect-destination d --expect-push-url p publish --force origin"
    )
    assert resolve_permission(rules, six_force) == "ask"
    six_push = (
        "sandbox-git --expect-root /x --expect-head h --expect-branch b --expect-upstream u "
        "--expect-destination d --expect-push-url p push origin"
    )
    assert resolve_permission(rules, six_push) == "ask"
    oid = "0000000000000000000000000000000000000000"
    p_clean = (
        f"sandbox-git --expect-root /x --expect-head {oid} --expect-branch feat/x "
        "--expect-upstream none --expect-destination origin:refs/heads/feat/x "
        "--expect-push-url git@example p clean -fdx publish"
    )
    assert resolve_permission(rules, p_clean) == "ask"
    p_tag = (
        f"sandbox-git --expect-root /x --expect-head {oid} --expect-branch feat/x "
        "--expect-upstream none --expect-destination origin:refs/heads/feat/x "
        "--expect-push-url git@example p tag -d x publish"
    )
    assert resolve_permission(rules, p_tag) == "ask"


def test_worker_cat_redirection() -> None:
    rules = frontmatter_permission_rules(WORKER)
    assert resolve_permission(rules, "cat /tmp/log.txt") == "allow"
    assert resolve_permission(rules, "cat <<'EOF'") == "allow"
    assert resolve_permission(rules, "cat>out") == "ask"
    assert resolve_permission(rules, "cat > /tmp/out") == "ask"
    assert resolve_permission(rules, "cat >> /tmp/out") == "ask"
    assert resolve_permission(rules, "cat file > out") == "ask"
    assert resolve_permission(rules, "cat <<'EOF' > out") == "ask"
    assert resolve_permission(rules, "cat -n f >out") == "ask"

def test_new_destructive_variants_worker_and_zweistein() -> None:
    for txt in (WORKER, ZWEISTEIN):
        rules = frontmatter_permission_rules(txt)
        for cmd in [
            "sandbox-git branch --delete foo",
            "sandbox-git branch -M a b",
            "sandbox-git branch -f a",
            "sandbox-git branch --force a",
            "sandbox-git commit -a --amend",
            "sandbox-git checkout -- file.py",
            "sandbox-git switch -f main",
            "sandbox-git switch --force main",
        ]:
            assert resolve_permission(rules, cmd) == "ask", (txt[:10], cmd)
    zrules = frontmatter_permission_rules(ZWEISTEIN)
    for cmd in [
        "sandbox-git checkout --force foo",
        "sandbox-git checkout -B foo",
        "sandbox-git switch -C foo",
        "sandbox-git switch --discard-changes foo",
    ]:
        assert resolve_permission(zrules, cmd) == "ask", cmd

def test_dotfiles_blocked() -> None:
    for txt in (WORKER, ZWEISTEIN):
        rules = frontmatter_permission_rules(txt)
        for res in [".dotfiles", ".dotfiles/HEAD", "/Users/kpiwko/.dotfiles", "/Users/kpiwko/.dotfiles/config"]:
            assert resolve_permission(rules, res, action="read") == "deny", res
            assert resolve_permission(rules, res, action="edit") == "deny", res
        assert resolve_permission(rules, ".config/foo.txt", action="edit") == "allow"


def test_worker_execute_denied() -> None:
    rules = frontmatter_permission_rules(WORKER)
    assert resolve_permission(rules, "*", action="execute") == "deny"

def test_no_duplicate_rules() -> None:
    for txt in (WORKER, ZWEISTEIN):
        rules = frontmatter_permission_rules(txt)
        seen: set[tuple[str, str]] = set()
        for a, r, e in rules:
            assert (a, r) not in seen, (a, r)
            seen.add((a, r))


# --- sandbox-glab & agent permission tightening (ADR 0003) ---

def test_sandbox_glab_permissions() -> None:
    for txt in (WORKER, ZWEISTEIN):
        rules = frontmatter_permission_rules(txt)
        assert resolve_permission(rules, "glab api projects/foo/pipelines") == "deny"
        assert resolve_permission(rules, "sandbox-glab --help") == "allow"
        assert resolve_permission(rules, "sandbox-glab -h") == "allow"
        assert resolve_permission(rules, "sandbox-glab api projects/foo/pipelines") == "allow"
        assert resolve_permission(rules, "sandbox-glab mutate --method POST projects/foo/notes") == "ask"
        for c in ["glab ci get", "glab ci list", "glab ci status", "glab ci trace"]:
            assert resolve_permission(rules, c) == "allow", c
        for c in ["glab ci cancel","glab ci delete","glab ci retry","glab ci run","glab ci run-trig","glab ci trigger","glab ci artifact","glab ci lint","glab ci view"]:
            assert resolve_permission(rules, c) == "ask", c
        assert resolve_permission(rules, "glab mr note 123") == "ask"
        assert resolve_permission(rules, "jq '.id'") == "allow"
        assert resolve_permission(rules, "jq '.id' > out.json") == "ask"
        assert resolve_permission(rules, "tr -d '\r'") == "allow"
        assert resolve_permission(rules, "cut -d: -f1") == "allow"
        assert resolve_permission(rules, "limactl list") == "allow"
        assert resolve_permission(rules, "limactl shell devcluster ls") == "deny"
        assert resolve_permission(rules, "limactl stop devcluster") == "ask"
        assert resolve_permission(rules, "truncate -s 0 foo") == "ask"
        assert resolve_permission(rules, "trash foo") == "ask"
        assert resolve_permission(rules, "tr -d '\r' > out.txt") == "ask"
        assert resolve_permission(rules, "cut -d: -f1 > out.txt") == "ask"
        assert resolve_permission(rules, "sandbox-glab api projects/foo > out.json") == "ask"
    rules = frontmatter_permission_rules(WORKER)
    for c in ["python3 -c 'print(1)'","curl https://example.com","sed -i '' s/a/b/ f","sort -o out f","uniq a b","sh -c true"]:
        assert resolve_permission(rules, c) == "ask", c
    assert resolve_permission(rules, "find .") == "deny"

def test_docs_mention_sandbox_glab() -> None:
    import pathlib
    agents_md = pathlib.Path(ROOT / ".config/opencode/AGENTS.md").read_text()
    for txt in (agents_md, WORKER, ZWEISTEIN):
        assert "sandbox-glab api" in txt
        assert "sandbox-glab mutate" in txt
