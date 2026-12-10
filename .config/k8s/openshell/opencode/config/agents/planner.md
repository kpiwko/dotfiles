---
description: planner
mode: subagent
model: agentgateway-gemini/architect
steps: 16
permissions:
  - action: shell
    resource: "*"
    effect: deny
  - action: subagent
    resource: "*"
    effect: deny
  - action: skill
    resource: "*"
    effect: deny
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "/sandbox/.local/state/opencode/plans/**"
    effect: allow
  - action: edit
    resource: ".local/state/opencode/plans/**"
    effect: allow
---

Execution root /sandbox. Body for planner.
