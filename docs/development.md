# Development and contributor configuration

[Back to setup](../README.md)

The only non-standard-library dependency is vendored tomlkit 0.13.3, used to preserve TOML formatting and comments. Its [MIT license](../kit/_vendor/tomlkit/LICENSE) is included.

Providers live in `kit/adapters/<provider>.py`; features live in
`kit/features/<feature>.py`. Each new module uses one `@register` line; package
discovery requires no runner edit. Shared contracts live in each package's `base.py`.
Launcher flags and server-selection specifications come from adapters.

Run tests (each test supplies a temporary HOME):

```sh
python3 -m unittest discover -s tests
ACK_DENYLIST=/path/outside/repo/denylist.txt python3 -m unittest discover -s tests
```

The optional denylist is one forbidden string per line; blank lines are ignored.
The scan checks tracked files. Tests never read or write your live agent configuration.

## Maintaining the agent instructions

The source of truth is `.ai/src/`; edit it and run `agentsync sync` (or
`exuno sync`). The project pins Exuno 0.47.0 in `.ai/exuno.yaml`.
AgentSync was renamed Exuno; the installed `agentsync` compatibility command
works with this configuration. The kit itself does not require Exuno.

Generated Claude/Codex guides, subagents, settings, hooks, and the sync manifest
are committed so a fresh clone or source archive includes them. Run
`agentsync check` and `agentsync doctor` after source changes. Run
`agentsync setup-hooks --pre-commit` once per clone for automatic synchronization
on checkout, merge, and commit. Never put personal profiles or credentials in
`.ai/src/`: generated configuration is public too. Local rollback backups are
ignored. GitHub Actions runs the isolated test suite on Linux and macOS with
Python 3.11 and 3.14.

See [the export and publication review](EXPORT_REVIEW.md) for the migration
checks and remaining compatibility limits.
