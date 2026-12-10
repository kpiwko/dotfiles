---
description: zweistein
mode: subagent
model: agentgateway-gemini/omnipower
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
    resource: "git add*"
    effect: allow
  - action: shell
    resource: "git commit -m*"
    effect: allow
  - action: shell
    resource: "git branch feat*"
    effect: allow
  - action: shell
    resource: "git switch -c*"
    effect: allow
  - action: shell
    resource: "git checkout feat*"
    effect: allow
  - action: shell
    resource: "git branch*"
    effect: allow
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
    resource: "git branch -d*"
    effect: ask
  - action: shell
    resource: "git branch -D*"
    effect: ask
  - action: shell
    resource: "git branch -f*"
    effect: ask
  - action: shell
    resource: "git branch -M*"
    effect: ask
  - action: shell
    resource: "git checkout -f*"
    effect: ask
  - action: shell
    resource: "git checkout --*"
    effect: ask
  - action: shell
    resource: "git switch -f*"
    effect: ask
  - action: shell
    resource: "git switch --discard-changes*"
    effect: ask
  - action: shell
    resource: "git commit --amend*"
    effect: ask
  - action: shell
    resource: "git commit -a*"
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
    resource: "cat*>*"
    effect: ask
  - action: shell
    resource: "jq*"
    effect: allow
  - action: shell
    resource: "jq*>*"
    effect: ask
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
  - action: subagent
    resource: "architect"
    effect: allow
  - action: subagent
    resource: "reviewer"
    effect: allow
---

Execution root /sandbox. Body for zweistein.
