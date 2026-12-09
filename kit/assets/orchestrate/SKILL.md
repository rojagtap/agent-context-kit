---
name: orchestrate
description: Run an explicitly requested task with approved scope, routed workers and short results.
---

Route with the table below and brief every worker with the context pack below; if no rule or more than one rule fits, ask the user.

1. Scope: restate the goal and list tasks in plain words, each with its change and expected result; obtain scope approval.
2. Graph: show dependencies, vendor/model/effort, parallel tasks and MCP needs; obtain graph approval, combined with step 1 for small tasks.
3. Run: route each task using the routing table; brief workers with the context pack; quick read-only lookups use native subagents; coding, long-running work, non-Claude models or specific MCP use `fleet spawn`; {{mcp_spawn}}.
4. Check: confirm each worker started, finished and saved its result; resume preserved work before re-running it.
5. Gate: for code/data changes run `agent-context-kit gate check` against a frozen baseline; show unexpected diffs to the user; research uses evidence checks.
6. Report: return short results with file pointers, keeping detail in worker files and honoring the context pack's length limit.
7. Reopen approval: pause for a new decision on any design, scope or irreversible-action change.

## Routing

{{routing}}

{{context_pack}}