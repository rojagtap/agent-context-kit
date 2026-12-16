# agent-context-kit: start every coding-agent session with less context

Reduce the context used at startup by Claude Code and Codex. Your session can use tens of thousands of tokens before you type anything. Most of that is MCP tool definitions, skill lists and instructions you rarely need. agent-context-kit keeps them out until you ask for them, from one profile you can preview and undo. Claude Code and Codex get every feature. GitHub Copilot CLI gets only the shared instructions file for now, and OpenCode is only detected; see [which agent gets what](#which-agent-gets-what).

![Claude Code's /context on one machine: a plain start, a start through the kit's launcher with no MCP servers and only chosen skills, and a start with one named server. Real numbers from a setup with a single MCP server; the more servers and skills you have, the bigger the gap.](docs/media/context-kit.gif)

## Why this matters

With a 1M-token model, my sessions started at about 10% context, roughly 100k tokens, before any work. That costs money even with prompt caching:

- The first message of a session pays for the whole starting context.
- Caches expire. Leave a session for a coffee and come back, and the next message pays for everything again: 100k of setup plus whatever the session has built up.
- Most of it is there "just in case". Every MCP server you connected adds its instructions and its tools to every session: the full descriptions, or at least the names where the agent defers them. Every skill adds its name and description. Every line of `CLAUDE.md` or `AGENTS.md` is loaded whether the task needs it or not.

You can clean this up by hand, but each tool does it differently and in a different place. Claude Code can turn an MCP server off per project, or block it everywhere with `deniedMcpServers`. A blocked server cannot then be turned on for one session, so there is no "off by default, on when you need it" setting. Codex has only a global MCP list. Six months later a new project starts with everything back on, and you've forgotten the ritual. The kit turns that cleanup into a profile it applies, checks and keeps correct.

## What it does

Turn on only the features you want. Each one works for Claude Code and Codex unless noted. Copilot CLI and OpenCode support is listed [below](#which-agent-gets-what).

| Feature | What it saves or does |
|---|---|
| `mcp-default-off` | Sessions start with **no** MCP servers. Start one with only the servers it needs: `claude-context --mcp docs`. Your server list stays intact. |
| `skill-visibility` | Only the skills you choose are listed to the model. In Claude Code the others stay callable by name (`/skill`) but cost no context. New skills can be hidden automatically. |
| `tool-nudge` | Instead of keeping a tool's instructions in `CLAUDE.md` forever, a hook watches what the agent runs. When a rule matches (for example `grep` for a symbol inside a certain repo), it adds a short hint to use the right tool, only then. |
| `context-checkpoint` | Near a token threshold you set, or before compaction, hooks ask the agent to write a handoff file. You can start a fresh, cheap session and continue from it. |
| `instruction-files` | Keep one short instructions file for Claude Code, Codex and Copilot, with an optional addition per tool. |
| `retired-files` | Move old rules and instruction files out of the way, with a backup you can restore. |
| `output-style` | Ask for plain, short answers in both tools. |
| `orchestrate` | An opt-in `/orchestrate` skill that plans a task, routes each piece to the vendor, model and effort you chose, and briefs workers through [Fleet](https://github.com/rojagtap/fleet). |
| `fleet` | Detects an optional Fleet install. |

### Which agent gets what

| | Claude Code | Codex | Copilot CLI | OpenCode |
|---|---|---|---|---|
| `mcp-default-off` and launchers | yes | yes | no | no |
| `skill-visibility` | yes | yes, with fewer states: a hidden skill may be turned off | no | no |
| `tool-nudge` and `context-checkpoint` hooks | yes | yes | no | no |
| `instruction-files` | yes, user and project | yes, user and project | yes, user file only (`~/.copilot/copilot-instructions.md`) | no |
| `output-style` | yes, named styles and per project | yes | no | no |
| `orchestrate` skill | yes | yes | no | no |
| `report` reads its session logs | yes | yes | no | no |
| `doctor` shows if it is installed (when listed in the profile) | yes | yes | yes | yes |

The `orchestrate` skill runs in Claude Code or Codex, but its workers can be any agent [Fleet](https://github.com/rojagtap/fleet) can start, Copilot CLI and OpenCode included. Each agent is one adapter in `kit/adapters/`, so more support can be added per agent.

And for every feature:

- `plan` shows the exact diff before any file changes. `apply` writes only what's needed; run it again and it does nothing.
- `verify` checks that each change is still in place and working. If you edit a managed setting by hand, it reports drift.
- `remove` puts back the original files and values, even if the profile is gone.
- `report` reads your local session logs and shows how big sessions are at start, how much goes to cache writes after idle breaks, and how much a handoff threshold could save.

## Install

Use Python 3.11 or newer. The checkout includes its one dependency (tomlkit).

```sh
git clone https://github.com/rojagtap/agent-context-kit
cd agent-context-kit
./install.sh
export PATH="$HOME/.local/bin:$PATH"
```

The installer links the CLI and copies a starter profile to `~/.config/agent-context-kit/profile.toml`. It never applies anything and never overwrites an existing profile. Keep the checkout in place.

## First, measure

See what your sessions cost today. This needs no profile and writes nothing:

```sh
agent-context-kit report --since 2026-01-01
```

Look at **Cold-start median (first response context)**. That is what every session pays before you start. Add `--prices prices.json` for dollar amounts.

## Set it up with your agent

The profile is plain TOML, so the easiest way is to let your agent write it. Open Claude Code or Codex in the checkout and say:

> Read `profiles/example.toml` and `docs/configuration.md`. My MCP servers are listed in `~/.claude.json` and `codex mcp list`. Write my profile at `~/.config/agent-context-kit/profile.toml`: MCP servers off by default, keep only the skills I use every day visible, and a handoff checkpoint at 300k tokens. Then run `agent-context-kit plan` and show me the diff.

Or write it yourself. A small profile:

```toml
[providers.claude.mcp-default-off]
launcher = "claude-context"

[providers.codex.mcp-default-off]
launcher = "codex-context"

[features.mcp-default-off]
enabled = true

[features.skill-visibility]
enabled = true
new_skills = "hidden"
keep = ["design-sync"]

[features.context-checkpoint]
enabled = true
threshold_tokens = 300000
```

Preview, apply and check:

```sh
agent-context-kit doctor
agent-context-kit plan
agent-context-kit apply
agent-context-kit verify
```

## Daily use

Start sessions with the launchers. They add only the MCP servers you name:

```sh
claude-context                      # no MCP servers
claude-context --mcp github,docs    # just these two
codex-context --mcp docs
claude-context --skills pdf         # also show one hidden skill for this session
```

Plain `claude` and `codex` still work as before. To make the launchers your default, set `rc_file` and `aliases = ["claude"]` in the profile; the kit adds a marked alias block to your shell file.

When a session crosses your checkpoint threshold, it writes `progress/<session-id>.md` (Goal, Findings/Decisions, Open questions, Next step) at the end of its turn. Keep going, or start a new session and say "continue from progress/<id>.md".

[Fleet](https://github.com/rojagtap/fleet) subagents follow the same idea: `fleet spawn codex "..." --mcp docs` starts a worker with only the `docs` server.

## Undo

```sh
agent-context-kit remove mcp-default-off --dry-run
agent-context-kit remove --all
./install.sh --uninstall
```

The kit backs up each file on its first write. For files it owns outright, it restores the exact original bytes and permissions, or deletes a file it created. The uninstaller removes only its own link.

## Good to know

- **Restore covers only what the kit manages.** It is not a whole-home rollback. Keep state, backups and plan output private: they can contain credentials.
- **`instruction-files` owns the whole target file.** It replaces `CLAUDE.md` or `AGENTS.md` with what you write in your source file. Review that file before turning it on.
- **Provider support differs.** Claude Code and Codex get every feature. Copilot CLI gets only user instructions. OpenCode is detection-only. Codex has fewer skill states than Claude Code, so a hidden skill may be turned off there instead of staying callable by name. See [which agent gets what](#which-agent-gets-what). Run `agent-context-kit doctor` to see what applies to you, and `agent-context-kit inventory` to list your skills.
- **The kit doesn't install agent CLIs.** Missing ones show as `pending`. Hooks and launchers need `python3` (3.9+) on PATH. Review Codex hooks in `/hooks` if Codex asks.
- **Hooks fail open.** A hook that crashes or times out says nothing and never blocks your session. Set `ACK_DISABLE=all` to turn them off for a session.

## Docs and development

- [Configuration, launchers and restoration](docs/configuration.md) · [Annotated example profile](profiles/example.toml)
- [Session report and behavior gate](docs/checks.md) · [Design](docs/DESIGN.md) · [Development setup](docs/development.md)
- [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

## More tools for working with coding agents

- [Local Agent Fleet](https://github.com/rojagtap/fleet): one command for every coding agent you use. Sessions message each other and start each other as subagents across vendors.
- [designmap](https://github.com/rojagtap/designmap): keep track of the low-level design while your agent writes the code.
- [wstool](https://github.com/rojagtap/wstool): one folder per feature, with worktrees across repos and a briefing your agent reads at start.
