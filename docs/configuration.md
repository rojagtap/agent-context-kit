# Configuration reference

[Back to setup](../README.md) · [Reports and behavior gate](checks.md)

## Base and local profiles

`--profile PATH` selects a base (default: `~/.config/agent-context-kit/profile.toml`).
If `profile.local.toml` exists beside that base, it is automatically merged over
it. Use `--override FILE` to select a different override instead:

```sh
agent-context-kit plan --profile profiles/example.toml --override ~/.config/agent-context-kit/profile.local.toml
```

For example, a local override can change one setting without repeating the base:

```toml
[features.context-checkpoint]
threshold_tokens = 200000
```

Tables merge recursively; every other value, including an array, replaces the
base value. New keys are allowed. `${HOME}` and `~/` expand in both files.
Configuration paths resolve relative to the file that sets them, so a base's
instruction source keeps its base directory even when an override changes another
setting. This applies to source files, bin/project directories, shell rc files,
skill paths/catalog roots, retired files, and output-style project keys.
Session-relative `progress_dir` and repository-relative rule markers keep their
runtime meaning. A missing default override is fine; a missing explicit
`--override` is an error. Removal uses state alone and does not load either file.
Keep private profiles outside the checkout.

## Example files

Start with [`profiles/example.toml`](../profiles/example.toml) and
[`profiles/instructions.example.md`](../profiles/instructions.example.md), then
customize the profile outside this repo.

## Skill visibility

Profile paths accept `${HOME}` or `~/` and resolve relative to their source file.
Optional `project_dir` selects project-scoped instructions and
skills. Skills use `on`, `name_only`, `user_only`, or `off`. Codex skill paths
are discovered under `~/.agents/skills/` and the legacy `~/.codex/skills/` for user scope, and
`<project>/.agents/skills/<name>` for project scope; override them in
`[features.skill-visibility.paths]`.

With `new_skills = "hidden"`, the launchers also hide unlisted skills in discoverable user and project
skill roots at each generated launcher start, so skills added later
(for example by a `git pull`) are hidden without another `apply`. Project skills
are found in the session folder and its parents. This session-only sweep itself writes no policy to disk:
Claude gets `--settings` with `user-invocable-only` (hidden from the model,
still callable as `/name`); Codex gets `-c skills.config` turning them off,
since it has no per-session user-only state. List skills that stay visible in
`keep`, or keep some for one session with `<launcher> --skills a,b`. Skills the
kit installs and plugin skills are not affected, and a caller's own
`--settings` turns the Claude sweep off for that session. New account-synced Claude skills
under an already-known sync root are included; re-apply to register a new sync root.

## Configuration commands

```sh
bin/agent-context-kit doctor
bin/agent-context-kit inventory
bin/agent-context-kit plan
bin/agent-context-kit apply
bin/agent-context-kit status
bin/agent-context-kit verify
bin/agent-context-kit remove context-checkpoint --dry-run
bin/agent-context-kit remove context-checkpoint
bin/agent-context-kit remove --all --dry-run
bin/agent-context-kit remove --all
```

The configuration CLI parses `--profile PATH`, `--override FILE`, `--dry-run`, and `--force`. `plan`, `status`, `verify`, `doctor`, and `inventory` do not write configuration
or ownership state. A missing binary or unmet `min_version` is pending for features that require it; a missing capability is unsupported; only errors cause a
nonzero exit. Copilot supports only instruction-files; OpenCode is a detection-only stub. A provider entry
may specify `binary` and `min_version`. Enable features explicitly; fleet is
disabled by default. An enabled but missing optional integration warns and
continues; the kit never installs it. A fleet `install_command` is not supported.
`doctor` reports provider capabilities and supported skill states. Claude supports
all four states; Codex supports `on`, `user_only` (explicit invocation remains
available), and `off` (`skills.config`). Codex `name_only` warns and falls back to
`user_only`. Inventory covers user, project, plugin and bundled skills where their
files are discoverable. Missing configured skills warn, and present skills still apply.
Extra provider `plugin_skill_roots` and `bundled_skill_roots` arrays may point to
locally discoverable catalogs.
Skill-folder symlinks to user-owned directories are discovered, and Codex writes
their policy files into the resolved target. Links into either provider's plugin
cache or configured vendor catalogs, broken links, and nested policy links are
skipped with warnings. Ownership records use the real policy path; removal
restores it only while the original skill link still points to the same target.
A removed or repointed link is drift, even with `--force`.

## Output style

`[features.output-style]` sets `default = "plain"`: Claude's default output style
and Codex's `personality = "none"`. Claude also accepts exact, case-sensitive
style names such as `Learning`. `[features.output-style.projects]` maps
project paths (including `${HOME}` or `~/`) to styles in each project's
`.claude/settings.local.json`. Claude project skill settings also use this local
file. Codex named styles and project overrides are unsupported and warn while
supported settings continue to apply. Removal restores original settings with
the usual drift protection.

## Optional orchestration

`[features.orchestrate]` is off by default. Enabling it installs the short,
explicit-only skill at `~/.claude/skills/orchestrate/SKILL.md` for Claude and
`~/.agents/skills/orchestrate/SKILL.md` for Codex, with Codex policy in
`agents/openai.yaml`. Invoke it with `/orchestrate` in Claude or `$orchestrate`
in Codex; neither provider auto-lists it to the model. One neutral repo asset
renders both skills; provider settings and instruction files are untouched.

The skill file holds the whole routine: the seven steps, a routing table
rendered from the profile and the worker context pack, so a session reads
nothing outside its project. Set `routing` to a table of task kinds, each with
nonempty `vendor`, `model` and `effort` strings; re-apply to update the skill. There are no
built-in model defaults. When no rule or more than one rule fits, the skill asks
the user. It is an instruction routine, not an executable router.

Optional `mcp_definitions` is an absolute source path (`${HOME}` / `~/` accepted)
to JSON shaped as `{"mcpServers": {...}}`. The kit copies it to
`~/.local/share/agent-context-kit/mcp/servers.json` without reading vendor config.
Fleet workers needing servers pass `--mcp-config <installed path> --mcp a,b`;
otherwise they pass `--mcp none`. Every installed asset is owned as a whole
file. Repeat apply has no diff; `remove orchestrate` restores original
bytes/modes or deletes originally absent files.

## MCP launchers

Add the profile's bin directory to PATH. Use the configured launchers to start
sessions (and worker processes) with only the requested MCP servers:

```sh
claude-context --mcp example-a,example-b
codex-context --mcp example-a
```

Without `--mcp`, or with `--mcp none`, the launchers select no servers. Unknown server names fail
before starting the provider. The Claude launcher leaves the shared server list
untouched: it always starts Claude with `--strict-mcp-config` and an
`--mcp-config` holding only the named servers, read live from that list at each
start. Arguments that already contain `--strict-mcp-config` or `--mcp-config`
pass through unchanged. The Codex launcher asks `codex mcp list --json` for the
current servers at each start and turns off every one not named, so servers
added after apply stay off; if that command fails it uses the list from apply.
For unselected Codex plugin servers with no `config.toml` entry, the launcher
uses a disabled placeholder of the same transport; it is not run. A launcher name already on PATH is refused; names must not
replace provider executables. To make the plain provider command use the
launcher, set `rc_file` and `aliases` per provider; the kit owns a marked block
in that file:

```toml
[providers.claude.mcp-default-off]
launcher = "claude-context"
rc_file = "~/.zshrc"
aliases = ["claude"]
```

`verify` checks the block and that the launcher name resolves to the kit's
script. A later alias for the same name in the file warns. Older ownership records
that removed servers from the shared list restore those entries;
entries changed since then are left alone and released with a warning.
Workers use these launchers for an independent process and explicit server selection.
Claude reports `mcp_native_subagent_scope=true`: its
[documented subagent configuration](https://code.claude.com/docs/en/sub-agents)
supports per-subagent MCP servers. Codex reports false; this kit provides no
native child isolation there. Neither capability implies interception of native spawns.

## Ownership and restoration

State lives in `~/.local/state/agent-context-kit/state.json`, and first-write
backups in its `backups/<timestamp>/` directory. Scripts and launchers live in
`~/.local/share/agent-context-kit/`. These files may contain server credentials;
generated config and state files use private permissions. Removal restores only
owned values. Hand edits are preserved and reported as drift until you explicitly
use `--force`. Removing a feature or using `remove --all` works from the state
file alone, even if the profile has been deleted. `--all` restores every recorded
feature for every provider; `--dry-run` previews without writing.
Omitting or disabling a feature or provider in the profile makes `plan` propose
restoration and `apply` perform it, with the same drift protection as `remove`.
Updates retain the first original value: X → v1 → v2 → remove restores X.
Each write journals its intent in state, writes the target, then marks completion.
The next command reconciles unfinished writes; read-only commands show recovery
without writing. Conflicting edits remain untouched and are reported for review.
This is per-change recovery, not a transaction across all features or files.

### Instruction files and retiring files

`instruction-files` owns complete global instruction files: `~/.claude/CLAUDE.md`
and `~/.codex/AGENTS.md`. It replaces them with `user_source`, followed by an
optional provider addition separated by a blank line. It adds no managed markers.
`project_source` similarly replaces the provider's project instruction file.
Sources and additions are relative to the profile unless absolute. The first
original file is backed up and recorded; removal restores its exact bytes and
permissions, or deletes a file that was originally absent. Any hand edit is drift.

```toml
[providers.claude.instruction-files]
addition = "claude-addition.md"

[features.retired-files]
enabled = true
paths = ["${HOME}/.claude/rules/old-policy.md", "~/.codex/old-instructions.md"]
```

`retired-files` backs up and deletes the listed absolute paths. Removal restores
their bytes and permissions, including binary and empty files. Missing paths add
no ownership records or backups. Shared paths are retired once across enabled
providers. Recreated files are drift and kept unless `--force`; symlink targets
and paths through symlink directories are skipped, even with force. The legacy
`instruction_migration` profile section warns and is ignored.

## Context checkpoints and hooks

Checkpoint hooks use the latest input context usage, including Claude cached
tokens. Codex's PostModelRequest hook saves usage per session for Stop events
that omit it. The handoff path is `<root>/progress/<session-id>.md`, where `<root>`
is the working directory the session was first seen in (recorded at session start),
so a later `cd` does not move it. Past the threshold, a turn end asks for a refresh
only when context has grown `refresh_growth_tokens` (default 50000) since the
handoff was last written, so an idle session is not asked every turn. Compaction,
which has no size sample, uses the file's age against `freshness_seconds`
(default 300s). `threshold_tokens` defaults to 300000;
`reserve_tokens` defaults to 0 and triggers at threshold minus reserve.
Context means the latest request's input, never cumulative usage or output tokens.
`usage_freshness_seconds` defaults to 300. Unknown or stale usage never blocks
turn end; pre-compaction still requires a handoff. Native child sessions are excluded.
Each required Markdown heading must have content: Goal,
Findings/Decisions, Open questions, Next step. A fresh complete handoff permits
the stop/compaction; compaction always requires a handoff regardless of usage.
Every installed hook uses a wrapper with `timeout_seconds` (default 5s). Timeout,
crash or signal produces exit 0 and no output. `block_limit` defaults to one
block per reason or growth-refresh window; claims are recorded atomically in
the feature's share directory. Auto-compact
ceiling configuration is an optional adapter capability; Claude and Codex both
report it unsupported because no control has been verified. The checkpoint
threshold does not configure that ceiling. Hooks are silent unless triggered. Set
`ACK_DISABLE=all` or `ACK_DISABLE=context-checkpoint` to bypass them.

Native support probes are optional HTTP JSON endpoints; see the example profile
and [design](DESIGN.md) for provider capabilities and mappings.
