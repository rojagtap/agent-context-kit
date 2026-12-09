# agent-context-kit: design

## Purpose
One idempotent tool that applies a set of context and cost optimizations to the AI coding agents on a machine (Claude Code, Codex, and later Copilot and OpenCode), and keeps them correct over time. It is generic: the repo contains no company names, endpoints or tool names. Anything specific to a machine lives in a profile outside the repo.

## Concepts
- **Provider adapter:** knows how to read and write one agent's config. It is the only code that knows vendor file formats.
- **Feature:** one optimization, such as "MCP off by default". It is written once and talks only to the adapter interface.
- **Profile:** the machine-specific values (which MCP servers exist, which skills stay on, paths, enabled features). It lives at `~/.config/agent-context-kit/profile.toml`, and the repo ships only `profiles/example.toml`.
- **State:** a record of every change the kit made, at `~/.local/state/agent-context-kit/state.json`, plus backups.

## Profile layering

`--profile PATH` keeps selecting the base profile. The default base is
`~/.config/agent-context-kit/profile.toml`. An optional `profile.local.toml`
beside the selected base is loaded automatically; `--override FILE` selects
another override instead. Missing default overrides are ignored; missing
explicit overrides are errors.

Each file is parsed and expanded independently before merging. Tables merge
recursively; all other values, including arrays, replace the base value. New
keys are allowed without a schema change. The merged result follows the existing
feature validation and provider-option precedence.

`${HOME}` and leading `~/` expand in both files. Configuration paths resolve
against the directory of the file that sets them: `bin_dir`, `project_dir`,
instruction sources/additions, `rc_file`, `mcp_definitions`, skill `paths`,
catalog root arrays, retired-file `paths`, and output-style project table keys.
Inherited paths retain the base directory; overridden paths use the override
directory. Runtime-relative checkpoint `progress_dir` and rule `marker` fields
are not profile-relative paths. Reapplying an unchanged merged profile produces
zero diffs. Removal still loads only state, not profiles.

## Installation

The POSIX `install.sh` requires Python 3.11+, symlinks the CLI into
`~/.local/bin` (or `--bin-dir DIR`), and copies the example profile and its
instruction source only when absent. Existing profiles are never overwritten;
a conflicting CLI file or foreign link is refused. The checkout must remain
in place. The installer prints edit, plan and apply steps but never applies
configuration. `--uninstall` removes only a link to this checkout and prints
`remove --all` for separate configuration cleanup.

## Adapter interface (core depends only on this)
```
detect() -> {installed: bool, version: str|None}
capabilities() -> set[str]          # e.g. {"mcp_select","skill_visibility","hooks:Stop","hooks:PreCompact","instructions","context_size"}
settings_targets() -> list[Target]  # files + format (json | toml | markdown) the adapter may edit
mcp_servers() -> list[str]          # configured servers, read-only
set_mcp_default(enabled: set[str]) -> list[Change]
launcher(mcp: list[str]) -> list[str]   # argv prefix that starts a session with only these servers
set_skill_visibility(map[name -> on|name_only|user_only|off]) -> list[Change]
install_user_skill(name, content, user_only=False) -> list[Change] # whole files; requires skill_install
skill_visibility_states() -> set[str] # only states the provider can express
skill_inventory() -> list[{name, scope, path}] # discovered user/project/plugin/bundled skills
set_auto_compact_ceiling(tokens) -> list[Change] # optional; requires verified capability
install_hook(event: NeutralEvent, command: str, matcher: str|None) -> list[Change]
instruction_file(scope: user|project) -> Path
context_size(session_payload) -> int|None   # used by hook scripts
```
- `NeutralEvent` is the kit's own event name: `turn_end`, `pre_compact`, `pre_tool`, `session_start`. Each adapter maps it to its vendor's event name, or reports it as unsupported.
- Methods **return `Change` objects and never write directly**. The core applies them. So `plan` and `apply` run the same code path.
- Provider and feature packages discover registered modules. Add a module with `@register`; no core dispatch edit is needed. Copilot supports only instruction-files (user scope); OpenCode remains an unsupported stub.
- `mcp_native_subagent_scope` is true for Claude's documented per-subagent MCP configuration and false for Codex. Worker launchers provide process isolation; native Codex isolation is never claimed.
- Claude supports all four skill states. Codex supports `on`, `user_only` and `off`; `name_only` warns and falls back to `user_only`. Missing skills warn without preventing changes to discovered skills.
- Neither implemented provider advertises `auto_compact_ceiling`; requests are reported unsupported. A checkpoint threshold is independent of the vendor's compaction ceiling.

## Feature lifecycle
Every feature implements:
- `requires()` → binaries, versions, capabilities. If one is missing, the status is **pending** (a warning, and the run continues).
- `needed()` → a probe for whether the vendor already does this natively. If not needed, the status is **obsolete**, and `status` suggests `remove`.
- `changes(adapter, profile)` → the desired `Change` list for that provider.
- `verify()` → a check that it actually works (e.g. measure the cold-start size, or fire a hook and see it run).

Each feature ends a run in exactly one state: `applied`, `pending`, `obsolete`, `unsupported`, `drifted`, `disabled`, or `error`. **One feature failing never stops the others.**

## Change and merge rules
- **JSON/TOML:** a change owns a **key path** (e.g. `skillOverrides.example`). The kit writes only owned keys and leaves the rest of the file byte-identical where the format allows.
- **Instruction files:** own the whole global/project file. Render the shared `user_source` plus optional `[providers.<name>.instruction-files] addition` for global instructions, and `project_source` for project instructions. Output has no managed block markers. Save the whole first original and restore its exact bytes and mode; originally absent files are deleted on removal.
- **Retired files:** back up and delete the profile's absolute `paths` (`${HOME}`/`~/` accepted). Record binary-safe originals and permissions; missing files have no state. Shared paths are retired once across enabled providers. Recreated files are drift. Never retire or restore through a symlink, including a symlink parent, even with force.
- **Kit-owned files** (hook scripts, launchers) live under `~/.local/share/agent-context-kit/`, plus symlinks in a bin dir taken from the profile.
- **The state file records each change** as `{feature, provider, file, key_or_block, written_hash, previous_value | ABSENT}`.
- **Drift:** if the current value no longer matches `written_hash`, someone edited it by hand. The kit warns, skips that change, and marks it `drifted`. `--force` overrides.
- **Removal** restores `previous_value`, or deletes the key/file if it was `ABSENT`. It then drops the record. `remove --all` restores every recorded feature/provider from state alone; no profile is required. Both removal forms support drift protection, `--force` and read-only `--dry-run`.
- **Backups:** before the kit first writes to any file, it copies the file to `state/backups/<timestamp>/`.
- **Idempotence:** `apply` = compute desired state → diff against actual state → apply only the difference. A second `apply` reports "no changes".
- **Profile retirement:** plan/apply restore recorded features/providers that are no longer enabled. Restoration uses the same drift rules as explicit remove.
- **Update baseline:** the first previous value survives every update; X → v1 → v2 → remove restores X.
- **Recovery:** journal a durable intent before writing a target, then write the target, then mark completion in state. File/state replacements are atomic and fsynced. The next run completes an unfinished write matching its before/after snapshots. Conflicting edits remain pending and untouched. Read-only commands simulate recovery and show its diff. This is per-change recovery, not a multi-file transaction.

## Run model
`plan` (dry run; shows the diff) · `apply` · `status` · `verify` · `remove <feature> | --all` · `doctor` (environment and adapter detection) · `inventory`.
- `gate freeze|check|approve` is the behavior gate (below). It does not load a profile or touch configuration/state.
- The legacy `instruction_migration` profile section warns and is ignored. Whole-file rendering and reversible retirement replace heading-based migration.
- The exit code is non-zero only for `error`. `pending`, `obsolete` and `unsupported` are warnings.
- Hook scripts have to be safe:
  - They print nothing unless they fire, and at most a few lines when they do.
  - They are short-lived.
  - They are disabled by `ACK_DISABLE=all` or `ACK_DISABLE=<feature>`.
  - **If the script itself crashes, it does nothing.** A broken hook must never block a session.
  - Every installed hook runs through an output-buffering wrapper with a hard `timeout_seconds`, default 5s. Timeout/crash/signal is silent exit 0, and timeout terminates the worker process group.
  - Each blocking reason may fire only once per session, claimed with atomic creation in the share directory; retries do not depend on vendor continuation flags.

## Checkpoint contract

Context is the latest request's input tokens, including Claude input-cache token classes, never cumulative usage or output. Codex `info.last_token_usage` takes precedence over totals; its model-request hook caches that sample per session. Unknown, invalid or stale samples do not block turn end. Transcript/cache freshness defaults to 300s and is configurable with `usage_freshness_seconds`.

`threshold_tokens` defaults to 300000. `reserve_tokens` defaults to 0 and must be below the threshold. A checkpoint is requested at `threshold_tokens - reserve_tokens`, leaving the configured reserve for continuation. After the handoff exists, a turn end asks for a refresh only after `refresh_growth_tokens` (default 50000) of context growth since the handoff's last write; each written version blocks at most once. The handoff root is the first cwd recorded for the session (SessionStart, else the first hook), so `cd` does not move it. PreCompact requires a fresh complete handoff even when usage is unknown. This is advisory timing; a large request can overshoot the threshold.

The handoff is always `<session root>/progress/<session-id>.md`, with nonempty Goal, Findings/Decisions, Open questions and Next step sections. Turn-end freshness is growth-based (default 50K tokens); compaction uses file age (default 300s). Claude SubagentStop events and Codex parent-ID sessions are excluded; isolated worker processes have their own session and handoff. Each Stop/turn-end or pre-compaction reason blocks once at most.

## v1 features
| Feature | Does | Probe for `needed()` |
|---|---|---|
| `mcp-default-off` | No MCP servers at session start. Launchers `<agent> --mcp a,b` turn on only the named servers. Claude: per-session selection (`--strict-mcp-config`, live definitions), shared list untouched, optional owned alias block in a shell rc file. Codex: servers off in config. Subagent and worker spawns get only the servers passed to them | The backend honors deferred tool loading: compare token counts with and without deferral |
| `skill-visibility` | Applies the profile's on/off list per scope (user, project) | none (a policy) |
| `instruction-files` | Whole global/project files from shared sources, with optional provider global additions; exact original restoration | none (a policy) |
| `retired-files` | Back up and delete listed legacy files, then restore exact bytes/modes on removal; skip missing files and symlinks | none (a policy) |
| `context-checkpoint` | `turn_end`: when context is past the threshold and `progress/<session-id>.md` is stale or has empty sections, block and say what is missing. `pre_compact`: block compaction and ask for a handoff | Vendor has native checkpoint support |
| `tool-nudge` | `pre_tool` on shell commands: when a rule matches (from the profile, e.g. a Java repo plus a symbol-like grep), add one line of advice | none |
| `fleet` | **Disabled by default.** If enabled: installed → skip; missing → warn/continue, never install | — |
| `orchestrate` | **Disabled by default.** Explicit-only Claude/Codex skill from one neutral asset; shared context pack and profile-rendered routing; optional explicit-source MCP definitions. Whole-file ownership | Always needed: no native equivalent |

## Orchestrate installation

Adapters own skill installation paths and visibility syntax: Claude adds
`disable-model-invocation: true` to frontmatter; Codex installs
`agents/openai.yaml` with `policy.allow_implicit_invocation: false`.
The skill has seven one-line steps; scope/graph approvals, routing and worker
checks are instructions, not enforced runtime behavior.

The rendered skill contains the routing table from `[features.orchestrate]` and
the context pack (worker brief fields and lessons), so the routine needs no
files outside the session's project. Each route has nonempty vendor/model/effort
strings; models are never selected by the kit. Unmatched or ambiguous tasks go
to the user.

When supplied, the absolute `mcp_definitions` source is validated as a
`mcpServers` object and copied byte-for-byte to
`~/.local/share/agent-context-kit/mcp/servers.json`. No vendor config is read
to build it. Without it the skill permits only `--mcp none`.

Deferred until real use shows misrouting: a routing decision log, a sampled
second-opinion audit and an automated router. Fleet's own workflows cover
fan-out and pipelines, so the kit ships no workflow templates.

## Tests (with a fake HOME per test)
- apply twice → the second run produces no changes
- apply → remove → owned keys restored, all other bytes unchanged
- missing binary → pending, and the rest still applies
- hand edit → drifted, and the edit is kept
- unknown provider → unsupported
- hook-script crash → exit 0 and no output
- a repo-wide scan for strings on a denylist kept outside the repo → the check fails if any are found

## TOML writer

Vendored tomlkit 0.13.3 is used for comment-preserving TOML edits; its MIT license ships with the source. No package installation is required.

## Behavior gate

`kit/gate.py` is the profile-independent `gate` CLI. Skill
step 5 calls `gate check` against a frozen baseline and shows unexpected diffs;
research-only tasks use evidence checks. Fixtures supply arbitrary shell commands,
optional worktree-relative cwd and a timeout (default 120 seconds). Input/query/
saved-data checks must be encoded by those commands; the kit has no application-
specific acceptance or freshness probes.

Artifacts under `--out`:

- `baseline.json`: resolved baseline and supplied revision, fixture path/commands/
  SHA-256, per-command stdout/stderr/exit/incomplete results, initial expected changes.
  Exclusive creation refuses a second freeze; the file is made read-only and its
  SHA-256 is stored in `baseline.sha256`, so a later edit is refused.
- `expected-approved.json`: later command-ID/reason approvals, each asserting a
  stdout substring, an exit code or both. Approvals never rewrite the baseline.
- `check-<candidate-short-sha>.json`: resolved baseline/candidate revisions,
  fixture manifest, per-command status/results, approved changes, observed
  differences, incomplete executions and unified unexpected stdout/stderr/exit diffs.

Both runs use detached temporary worktrees; cleanup discards fixture writes even
on failure. Check refuses identical commits, a candidate whose tree equals the
baseline's (an empty commit), changed fixture-file hashes and an edited baseline;
commands run from the fixture file, not the baseline copy. Identical completed
results pass; changed completed results pass only with an approval that asserts
every changed field (stdout via substring, exit via code; stderr is never
approvable) and whose assertions hold. Timeouts, signal kills and incomplete
baselines cannot pass. The CLI prints failed command IDs and unexpected diffs.
Exit 0 means complete/expected, 1 unexpected/incomplete, 2 invalid/refused input.
The gate tests prove this command-comparison surface, not live model compliance
or application-specific resume, expiry, query or saved-data correctness.
