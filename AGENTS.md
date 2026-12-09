# agent-context-kit

A small Python CLI (3.11+, stdlib plus vendored tomlkit) that configures coding-agent CLIs (Claude Code, Codex; Copilot supports only user-scope instruction files; OpenCode is a detection-only stub) from one external TOML profile. It owns the config values it writes, records originals, and can restore them exactly.

## Layout

- `bin/agent-context-kit`: entry point. Commands: `doctor`, `inventory`, `plan`, `apply`, `status`, `verify`, `remove <feature>`, `gate`, `report`.
- `kit/runner.py`, `kit/core.py`: planning, apply, ownership/state, write journaling and recovery.
- `kit/adapters/<provider>.py`: one module per provider. Contract in `kit/adapters/base.py` (`detect`, `capabilities`, `mcp_servers`, `install_hook`, `skill_inventory`, ...).
- `kit/features/<feature>.py`: one module per feature. Contract in `kit/features/base.py` (`requires`, `needed`, `changes`, `pending`, `warnings`, `verify`); hook features extend `HookFeature`.
- `kit/hooks.py`, `kit/hook_wrapper.py`: standalone hook scripts copied to the user's machine. They must not import `kit`.
- `kit/_vendor/tomlkit`: vendored, MIT. Do not edit.
- `profiles/`: generic example profile only. Real profiles live outside the repo.
- `docs/DESIGN.md`, `docs/DEVIATIONS.md`: design and decisions.

## Extending

- New provider or feature: add one module with a `@register` class. Never edit the runner or a registry list to add one.
- Report what a provider cannot do as an unsupported capability. Never claim support that has not been verified.
- Every feature needs a `needed()` probe, so a feature the provider already handles natively is not installed.

## Rules

- **Generic:** no company, team, host, or personal names in code, tests, docs, or examples. Tests can check this with `ACK_DENYLIST`.
- **Idempotent:** a second `apply` produces an empty diff and no new backups.
- **Clean removal:** `remove` restores the first original value and touches only owned values. Hand edits are drift and are kept unless `--force`.
- **Fail open:** a missing dependency or optional integration warns and continues. Hooks exit 0 silently on timeout, crash, or `ACK_DISABLE`.
- **Never touch the live machine in development:** every test uses a temporary HOME and fake provider binaries. Do not run `apply` against a real HOME.
- Vendor hook payload shapes must come from the provider's docs or a captured real payload, not from memory. Tests assert the documented shapes.

## Commands

- Test: `python3 -m unittest discover -s tests`
- Test with denylist: `ACK_DENYLIST=/path/outside/repo/denylist.txt python3 -m unittest discover -s tests`
- Dry run against a temp HOME: `HOME=$(mktemp -d) bin/agent-context-kit plan --profile profiles/example.toml`


## Rules

The following rule files define project constraints. Read them before making changes:


Find all rules in `.ai/src/rules/`.
