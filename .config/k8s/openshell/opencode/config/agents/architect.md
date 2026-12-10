---
description: architect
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
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "docs/adr/**"
    effect: allow
  - action: edit
    resource: "docs/*/adr/**"
    effect: allow
---

Execution root /sandbox. Body for architect.
