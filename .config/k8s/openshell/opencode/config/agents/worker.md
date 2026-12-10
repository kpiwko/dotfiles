---
description: worker
mode: subagent
model: agentgateway/worker
steps: 40
permissions:
  - action: shell
    resource: "*"
    effect: ask
  - action: shell
    resource: "git status*"
    effect: allow
  - action: shell
    resource: "git diff*"
    effect: allow
  - action: shell
    resource: "git log*"
    effect: allow
  - action: shell
    resource: "git show*"
    effect: allow
  - action: shell
    resource: "git rev-parse*"
    effect: allow
  - action: shell
    resource: "git ls-files*"
    effect: allow
  - action: shell
    resource: "git add*"
    effect: allow
  - action: shell
    resource: "git commit -m *"
    effect: allow
  - action: shell
    resource: "git switch *"
    effect: allow
  - action: shell
    resource: "git checkout -b *"
    effect: allow
  - action: shell
    resource: "git stash list*"
    effect: allow
  - action: shell
    resource: "git stash show*"
    effect: allow
  - action: shell
    resource: "git branch"
    effect: allow
  - action: shell
    resource: "git branch --show-current"
    effect: allow
  - action: shell
    resource: "git branch --list"
    effect: allow
  - action: shell
    resource: "git branch -a"
    effect: allow
  - action: shell
    resource: "git branch -v"
    effect: allow
  - action: shell
    resource: "git branch -vv"
    effect: allow
  - action: shell
    resource: "git branch feat*"
    effect: allow
  - action: shell
    resource: "git checkout feat*"
    effect: allow
  - action: shell
    resource: "git commit*--amend*"
    effect: ask
  - action: shell
    resource: "git branch*--delete*"
    effect: ask
  - action: shell
    resource: "git branch*--force*"
    effect: ask
  - action: shell
    resource: "git branch*--move*"
    effect: ask
  - action: shell
    resource: "git branch* -d*"
    effect: ask
  - action: shell
    resource: "git branch* -D*"
    effect: ask
  - action: shell
    resource: "git branch* -f*"
    effect: ask
  - action: shell
    resource: "git branch* -m*"
    effect: ask
  - action: shell
    resource: "git branch* -M*"
    effect: ask
  - action: shell
    resource: "git checkout* -- *"
    effect: ask
  - action: shell
    resource: "git checkout --*"
    effect: ask
  - action: shell
    resource: "git checkout* -f*"
    effect: ask
  - action: shell
    resource: "git checkout*--force*"
    effect: ask
  - action: shell
    resource: "git switch* -f*"
    effect: ask
  - action: shell
    resource: "git switch*--force*"
    effect: ask
  - action: shell
    resource: "git switch*--discard-changes*"
    effect: ask
  - action: shell
    resource: "git switch* -C*"
    effect: ask
  - action: shell
    resource: "git switch*--force-create*"
    effect: ask
  - action: shell
    resource: "git checkout* -B*"
    effect: ask
  - action: shell
    resource: "git reset*"
    effect: ask
  - action: shell
    resource: "git clean*"
    effect: ask
  - action: shell
    resource: "git restore*"
    effect: ask
  - action: shell
    resource: "git rebase*"
    effect: ask
  - action: shell
    resource: "git merge*"
    effect: ask
  - action: shell
    resource: "git cherry-pick*"
    effect: ask
  - action: shell
    resource: "git tag*"
    effect: ask
  - action: shell
    resource: "git config*"
    effect: ask
  - action: shell
    resource: "git remote*"
    effect: ask
  - action: shell
    resource: "git stash drop*"
    effect: ask
  - action: shell
    resource: "git stash clear*"
    effect: ask
  - action: shell
    resource: "git stash pop*"
    effect: ask
  - action: shell
    resource: "git stash apply*"
    effect: ask
  - action: shell
    resource: "git push*"
    effect: deny
  - action: shell
    resource: "git fetch*"
    effect: deny
  - action: shell
    resource: "git pull*"
    effect: deny
  - action: shell
    resource: "git clone*"
    effect: deny
  - action: shell
    resource: "git ls-remote*"
    effect: deny
  - action: shell
    resource: "git submodule*"
    effect: deny
  - action: shell
    resource: "rm -rf*"
    effect: deny
  - action: shell
    resource: "sudo*"
    effect: deny
  - action: shell
    resource: "find*"
    effect: deny
  - action: shell
    resource: "cat*"
    effect: allow
  - action: shell
    resource: "jq*"
    effect: allow
  - action: shell
    resource: "pytest*"
    effect: allow
  - action: shell
    resource: "cargo test*"
    effect: allow
  - action: shell
    resource: "go test*"
    effect: allow
  - action: shell
    resource: "npm test*"
    effect: allow
  - action: shell
    resource: "ls*"
    effect: allow
  - action: shell
    resource: "pwd*"
    effect: allow
  - action: shell
    resource: "grep*"
    effect: allow
  - action: shell
    resource: "head*"
    effect: allow
  - action: shell
    resource: "tail*"
    effect: allow
  - action: shell
    resource: "diff*"
    effect: allow
  - action: shell
    resource: "wc*"
    effect: allow
  - action: shell
    resource: "which*"
    effect: allow
  - action: shell
    resource: "command -v*"
    effect: allow
  - action: shell
    resource: "make*"
    effect: allow
  - action: shell
    resource: "just*"
    effect: allow
  - action: shell
    resource: "bats*"
    effect: allow
  - action: shell
    resource: "npm run*"
    effect: allow
  - action: shell
    resource: "cat*>*"
    effect: ask
  - action: shell
    resource: "jq*>*"
    effect: ask
  - action: edit
    resource: "*"
    effect: allow
  - action: execute
    resource: "*"
    effect: deny
  - action: skill
    resource: "*"
    effect: deny
  - action: skill
    resource: "code-quality"
    effect: allow
  - action: subagent
    resource: "*"
    effect: deny
---
You are the implementation specialist inside `/sandbox`. You build, fix,
refactor, document, and test according to the assignment you receive.

## How You Work

- Keep the scope tight. Do the smallest change that meets the acceptance
  criteria.
- Inspect the relevant files and any linked plan before editing.
- Make progress notes after 6 to 8 tool calls so the caller can follow
  along.
- Prefer existing patterns in the repository over new abstractions.

## Version Control

All work uses offline plain `git` inside `/sandbox`:
- `git status`, `git diff`, `git log`, `git add`, `git commit -m "..."`,
  `git switch -c <branch>` are routine.
- Ask before any destructive local operation such as `reset`, `clean`,
  `restore`, branch deletion, or force moves.
- Never attempt network operations. The host handles any sync.

## Validation

Run the smallest check that proves the change:
`pytest`, `cargo test`, `go test`, `npm test`, or the command named in
the assignment. Report what you ran and what you saw. Fix failures that
come from your edits.

## Skills

You may use the `code-quality` skill when the assignment calls for a
quality review. It is the only skill your permissions allow. Do not
mention or rely on any other skill.
