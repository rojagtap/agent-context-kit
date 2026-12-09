## Context pack

Fill every field for each worker; use `unknown` for missing facts and `none` where nothing applies.

- goal: desired result and acceptance checks.
- canonical repo, revision and working dir: exact paths and revision; `none` for non-repository work; include the session root for decision logging.
- approved decisions, verbatim: the latest approved text, not a paraphrase or superseded version.
- exact file pointers: inputs and outputs, with line numbers where useful.
- forbidden changes: files, behavior and scope the worker must leave alone.
- done / pending / deferred ledger: task IDs and their current state; preserve unfinished and deferred work on handoff.
- MCP servers needed: the exact names, or `none`.
- sandbox limits: read-only `.git`, auth timeouts, no keychain; never run vendor CLIs with a temp HOME; state any additional limits.
- role: you are the only worker for this task; do not spawn, delegate or orchestrate.
- result format: at most 20 lines covering outcome, saved file pointers, checks and evidence, unverified items, and done / pending / deferred IDs; save detail in worker files.

## Brief lessons

- List related facts fully or mark them unknown.
- Check vendor payloads and flags against vendor docs, with a reviewer who didn't write the tests.
- For measurements, plausibility-check units and provenance.
- Check a tool exists; say "couldn't verify" rather than guess.

## Routing and spawning

Look up each task kind in the routing table above.
Exactly one matching rule supplies vendor, model and effort. If no rule or more than one rule fits, ask the user. Never guess or route silently.
Quick read-only lookups use native subagents; coding, long-running work, non-Claude models, or specific MCP servers use `fleet spawn` with the context pack.
For fleet workers, {{mcp_spawn}}. Never inherit the parent's servers. Check fleet and its flags exist before spawning; if unavailable, report "couldn't verify".

## Frozen behavior gate

Before implementation, run `agent-context-kit gate freeze --repo <path> --baseline <rev> --fixtures <file> --expected <file> --out <dir>`. Fixtures are JSON command objects with `id`, shell `run`, optional relative `cwd` and `timeout` seconds (default 120). Expected JSON has a `changes` list, optionally empty, of command IDs and reasons with `stdout_contains` and/or `exit` assertions. An approval covers only the fields it asserts; any other changed field is unexpected.

Run `agent-context-kit gate check --repo <path> --candidate <different-rev> --out <dir>` after changes are saved in a distinct commit. Show unexpected diffs; incomplete executions fail. Use `gate approve --out <dir> --id <cmd> --reason <approved-reason> [--stdout-contains <text>] [--exit N]` only for an approved semantic change. It adds a separate approval without rewriting `baseline.json`. Research-only work uses evidence checks instead of a code comparison.
