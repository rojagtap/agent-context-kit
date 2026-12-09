# Contributing

- Read the relevant code and callers first. State assumptions and keep changes
  small, simple, and focused on the requested behavior.
- Keep examples and assets generic: no company names, private hosts, usernames,
  personal paths, credentials, or real model names. Keep private profiles outside
  the repository.
- Add provider adapters in `kit/adapters/` and features in `kit/features/`, using
  `@register`. Use the shared `base.py` contracts; do not add runner dispatch.
  Adapters return changes; the planner owns writes, backups, and restoration.
- Test behavior with temporary HOME directories and fake provider binaries.
  Never invoke real provider CLIs or apply to your live configuration in tests.
  Cover repeat-apply idempotence, removal/restoration, and drift where relevant.
- Run `python3 -m unittest discover -s tests` before submitting a change.
  An optional `ACK_DENYLIST` can point to a file of forbidden strings outside
  the repo. Describe the change and checks in your pull request.

Contributions are licensed under the project's MIT license.
