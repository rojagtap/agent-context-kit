# agent-context-kit — One TOML profile for Claude Code and Codex

Manage Claude Code and Codex settings from one TOML profile.

Want plainer replies in both? Set `plain` once. The preview shows changes to Claude Code's `outputStyle` and Codex's `personality`.

- `plan` shows the diff before either app's settings change.
- `apply` writes only what's needed. Run it again with no changes and it does nothing.
- `remove` puts back the settings the kit changed.

<!-- Demo GIF: docs/media/rollback.gif — one profile, preview, apply, no-op repeat, exact restore. -->

## Install and preview

Use Python 3.11 or newer. The checkout includes tomlkit, its only third-party dependency.

```sh
git clone https://github.com/rojagtap/agent-context-kit
cd agent-context-kit
./install.sh
export PATH="$HOME/.local/bin:$PATH"
```

The installer links the CLI and copies a starter profile and example instructions on a fresh setup. It leaves existing files alone and doesn't apply settings. Keep the checkout in place.

If a source archive lost its executable bits, run `chmod +x bin/agent-context-kit` and use `sh install.sh` instead.

### Try one setting in both tools

Replace only the fresh starter at `~/.config/agent-context-kit/profile.toml`, not an existing personal profile. Check `profile.local.toml` too if it's there: it takes precedence.

```toml
[providers.claude]
enabled = true

[providers.codex]
enabled = true

[features.output-style]
enabled = true
default = "plain"
```

Run the preview:

```sh
agent-context-kit doctor
agent-context-kit plan
```

If the diff looks right, apply it and check what the kit manages:

```sh
agent-context-kit apply
agent-context-kit verify
```

Run `agent-context-kit apply` again to see `no changes`. The first preview can also say that if both tools already use these settings.

## Restore the original settings

Preview the restore for this example. Then run it without `--dry-run`:

```sh
agent-context-kit remove output-style --dry-run
agent-context-kit remove output-style
```

The kit backs up each file on its first write and remembers the original values. For files it owns outright, it restores the original bytes and permissions or deletes the file it created.

To undo every managed change, preview `agent-context-kit remove --all --dry-run`, then run `agent-context-kit remove --all`. It works even if the profile is gone. Run `./install.sh --uninstall` from the checkout to remove the CLI link. The uninstaller removes only its own link and keeps profiles, backups, and other config.

## Share instructions, choose skills, and select MCP servers

Turn on just the features you need. Start with the [annotated profile](profiles/example.toml) and check the [provider settings](docs/configuration.md).

| Feature | What it does |
|---|---|
| `instruction-files` | Share instructions and add provider-specific text. |
| `mcp-default-off` | Create launchers for sessions with no MCP servers or only the ones you name. |
| `skill-visibility` | Choose which user and project skills are visible. |
| `output-style` | Set plain output or a supported provider style. |
| `retired-files` | Back up and retire selected files so you can restore them later. |
| `context-checkpoint` | Ask for a handoff near the context limit or before compaction. |
| `tool-nudge` | Add a short suggestion when a profile rule matches. |
| `fleet` | Detect an optional Fleet install. |
| `orchestrate` | Install a planning and routing skill you invoke explicitly. |

Run `agent-context-kit doctor` for provider support and `agent-context-kit inventory` for discoverable skills.

Use `--profile PATH` for a different base or `--override FILE` for a specific local override. Keep personal profiles outside the repo.

### Start a session with just the MCP servers you need

With `mcp-default-off` enabled and the example launchers applied, add the profile's `bin_dir` to PATH. Use `claude-context --mcp docs` or `codex-context --mcp docs`. Replace `docs` with a server you've configured. Leave off `--mcp` or use `--mcp none` to start without servers.

The installer's `--bin-dir` sets the CLI link location, not the launcher location. For example, use `./install.sh --bin-dir /path/to/bin`; pass the same `--bin-dir` when uninstalling.

## Good to know

- **Restore covers only what the kit manages.** If you edit an owned setting by hand, the kit reports drift and leaves it alone unless you force the change. Restoration isn't a whole-home rollback or a transaction across files. Keep state, backups, and plan output private: they can contain credentials.
- **Instruction files are replaced, not extended.** `instruction-files` owns the whole target `CLAUDE.md` or `AGENTS.md`. Review the source text before turning it on.
- **Support depends on the provider.** Claude Code and Codex have the most coverage. Copilot only gets user instructions (`~/.copilot/copilot-instructions.md`); OpenCode is detection-only. Some skill visibility settings aren't available everywhere. The kit detects Fleet but doesn't install it.
- **The kit doesn't install provider CLIs.** Some features need them on PATH. Missing dependencies are `pending`; unavailable capabilities are `unsupported`. Hooks and launchers need `python3` (3.9+) on PATH. `verify` checks managed state, not hook trust; review Codex hooks in `/hooks` if required.
- **Launchers don't change native subagents.** Plain `claude` and `codex` still behave as before unless you set up the optional aliases. Checkpoint hooks do not change your provider's compaction limit.

## Docs and development

- [Configuration, launchers, and restoration](docs/configuration.md)
- [Local session reports and behavior gate](docs/checks.md): inspect session usage or compare fixture commands with a saved baseline.
- [Development setup](docs/development.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
- Related: [Local Agent Fleet](https://github.com/rojagtap/local-agent-fleet-cli) sends messages between agent CLIs and starts subagents. It's optional and installs separately.
- Related: [multi-repo-worktree-cli](https://github.com/rojagtap/multi-repo-worktree-cli) puts a feature's Git worktrees and Claude Code handoff in one folder. It installs separately.
