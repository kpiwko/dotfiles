---
description: orchestrator
mode: primary
model: agentgateway-gemini/architect
permissions:
  - action: shell
    resource: "*"
    effect: deny
  - action: edit
    resource: "*"
    effect: deny
  - action: skill
    resource: "*"
    effect: deny
  - action: subagent
    resource: "*"
    effect: deny
  - action: subagent
    resource: "architect"
    effect: allow
  - action: subagent
    resource: "planner"
    effect: allow
  - action: subagent
    resource: "reviewer"
    effect: allow
  - action: subagent
    resource: "worker"
    effect: allow
  - action: subagent
    resource: "zweistein"
    effect: allow
---

Execution root /sandbox. Body for orchestrator.
