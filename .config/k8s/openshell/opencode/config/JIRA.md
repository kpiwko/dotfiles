## Jira CLI (`jira`)

`jira` (`ankitpokhrel/jira-cli`) is preinstalled and preconfigured by the sandbox environment.
Do not install it, run `jira init`, look for or export Jira tokens, or call Jira REST APIs directly with `curl`.

### Common Commands

```bash
# Search (JQL) — NEVER put ORDER BY inside -q; use --order-by instead
jira issue list -q "project = PROJ AND status != Closed" --plain --no-truncate
jira issue list -q "project = PROJ AND updated >= -7d" --order-by updated --plain --no-truncate
jira issue list -q "project = PROJ AND assignee = currentUser() AND status != Closed" --plain --no-truncate

# View
jira issue view PROJ-123
jira issue view PROJ-123 --raw   # v3 JSON (clean ADF)

# Create (short single-line description only for -b)
jira issue create -p PROJ -t Task -s "Title" -b "One-line description" --no-input

# Create (long or multi-line description — MUST use --template with an ABSOLUTE path)
jira issue create -p PROJ -t Story -s "Title" \
  --template "/tmp/jira-desc.md" \
  -P PROJ-100 \
  --custom story-points=5 \
  -l "label-a" \
  --no-input

# Edit non-description fields
jira issue edit PROJ-123 --custom story-points=8 --no-input

# Status transitions (use state names, not transition IDs)
jira issue move PROJ-123 "In Progress"
jira issue move PROJ-123 "Closed" --resolution "Done"

# Comments (plain text only — no @mentions, no threaded replies)
jira issue comment add PROJ-123 "Comment text"
jira issue comment add PROJ-123 --template /tmp/comment.md
echo "Comment" | jira issue comment add PROJ-123

# Assignment
jira issue assign PROJ-123 user@example.com
jira issue assign PROJ-123 $(jira me)
jira issue assign PROJ-123 x   # unassign

# Epics
jira epic add PROJ-100 PROJ-123
jira epic remove PROJ-123

# Sprints (pass --board-id to override the configured default board)
jira sprint list --state active
jira sprint list <SPRINT_ID> --plain
jira sprint add <SPRINT_ID> PROJ-123

# Issue links
jira issue link PROJ-1 PROJ-2 Blocks    # FIRST key is blocker, SECOND is blocked
jira issue link PROJ-1 PROJ-2 Related   # exact type name ("Related", not "Relates")
```

### Rules & Gotchas

1. **Always pass `--no-input`** on create/edit commands; without it, `jira` blocks waiting for an interactive editor.
2. **Never pass long or multi-line descriptions via `-b`:** it can hang indefinitely even with `--no-input`. Write to a file under `/tmp` or `/sandbox` and pass `--template` with an **absolute path** (relative paths can fail).
3. **Never use `jira issue edit` on a ticket with existing description content you want to keep:** it replaces the entire description and sends wiki markup through Jira's legacy v2 API, which corrupts existing ADF formatting.
4. **`jira issue comment add` does not support `@mentions` or threaded replies:** `[~accountid:...]` is posted as literal text, and there is no reply/parent flag.
5. **Never put `ORDER BY` inside `-q`:** `jira` appends its own `ORDER BY created DESC`, causing a JQL syntax error. Use `--order-by <field>` and `--reverse`.
6. **`Blocks` link direction:** `jira issue link A B Blocks` means **A blocks B** (first = blocker, second = blocked). Read the issue back (`--raw`) to confirm `issuelinks` if unsure.
7. **Exact link type names:** `jira issue link` takes the link type's exact `name` (e.g. `Related`), not the UI wording (`Relates` / `relates to`).
8. **Unsupported operations:** `jira` cannot search users, list dropdown allowed values, create remote links, remove an issue from a sprint, download attachments, post threaded replies, or surgically edit ADF descriptions. Report the limitation instead of trying to bypass it with `curl`.
