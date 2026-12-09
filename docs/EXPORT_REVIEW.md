# Export and publication review

Reviewed 2026-11-21. The source archive is a complete checkout export, not a
Git history or a backup of a configured machine. Machine profiles, provider
credentials, ownership state, and installed runtime files are intentionally
external to the repository.

## Repairs made during restoration

- Migrated the project from AgentSync 0.26.1 to the installed Exuno 0.47.0,
  renamed the configuration to `.ai/exuno.yaml`, and ran the supported format
  migration to revision 3. The `agentsync` compatibility command still works.
- Regenerated omitted settings, hooks, MCP defaults, agent guides and subagents.
  Committed-output mode now agrees with `.gitignore`; a clone or Git archive
  includes every file listed by the sync manifest.
- Restored optional empty source directories with placeholders and connected
  the Claude generated-file guard to its project settings.
- Corrected the agent guide's obsolete CLI command reference.
- Excluded local profiles, environment files, handoffs, rollback snapshots,
  behavior-gate output, and export archives from version control.
- Added isolated Linux/macOS test jobs for Python 3.11 and 3.14.

## Operational limits and follow-up checks

- **Codex hook trust is separate from installation.** New or changed hook
  definitions need review in `/hooks`. `verify` checks installed values and exercises scripts;
  it does not independently prove runtime trust or every provider lifecycle.
  Recheck `/hooks` after changing hook definitions. See the
  [official hook documentation](https://learn.chatgpt.com/docs/hooks).
- **Automatic compaction ceilings remain unsupported by these adapters.**
  A checkpoint threshold requests a handoff; it does not set a provider's
  compaction threshold. The pre-compaction hook is a separate safeguard.
- **Fleet's `obsolete` status means its executable already exists.** In this
  feature it means installation is unnecessary, not that fleet is broken.
- **Provider support is deliberately uneven.** Claude and Codex have full
  implemented adapters; Copilot only installs user instruction files and
  OpenCode is detection-only. Installing additional binaries does not expand
  those contracts.
- **Launchers depend on the local provider installation.** Re-run `apply` after
  moving a provider binary or changing version-manager paths. Installed CLI
  and launcher links require keeping their source checkout/assets in place.
- **Profiles execute trusted configuration.** Hooks and behavior-gate fixture
  commands run local code. Review profiles and fixtures from other people.
  Config/state/backups and plan diffs can contain MCP credentials; do not paste
  raw personal diffs or publish runtime state. Session reports read local chat
  transcripts and can disclose project paths and usage information.
- **Publication review is a source scan, not a guarantee.** No old-device paths,
  obvious credentials, or personal instruction files were found in the export.
  MIT licensing and the vendored tomlkit license are included. Review the staged
  diff and Git author identity before the first public commit, and configure
  GitHub secret scanning and private vulnerability reporting on the repository.

## Repeat the checks

```sh
agentsync check
agentsync doctor
python3 -m unittest discover -s tests
agent-context-kit doctor
agent-context-kit verify
agent-context-kit plan
```

The final plan should say `no changes`. Use `agent-context-kit remove --all
--dry-run` to preview restoration. Removal uses local ownership state; keep that
state private and available until removal is complete. The installer unlinks
only its own CLI link and does not remove configuration automatically.
