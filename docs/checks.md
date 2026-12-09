# Session reports and behavior gate

[Back to setup](../README.md) · [Configuration reference](configuration.md)

## Session report

`report` needs no profile and writes no files. It reads Claude project transcripts
(including nested subagents) and Codex session rollouts at fixed byte snapshots.

```sh
bin/agent-context-kit report
bin/agent-context-kit report --since 2026-01-01 --project /projects/example --format json
bin/agent-context-kit report --prices /path/to/prices.json --peak 400000 --handoff-tokens 5000
```

`--since YYYY-MM-DD` selects whole sessions active since midnight UTC, not just
their recent responses. `--project` matches a literal session cwd prefix; relative
paths and `~` are expanded. The report groups sessions, API responses and disjoint
uncached-input/cache-read/cache-write/output tokens by vendor and model. It also
shows the first-response context median, spend share for sessions with peak
context **at or above** `--peak`, and cache-write share on the first response after
an activity gap strictly longer than five minutes. Copies and response duplicates
are excluded; malformed-line counts appear under data quality.

Prices map model ids to `input_per_mtok`, `cache_read_per_mtok`,
`cache_write_per_mtok` and `output_per_mtok` (USD per million tokens). Missing
rates make affected costs/shares unavailable, never zero. Recorded one-hour
cache writes use twice the ordinary write rate. Without `--prices`, there are no
money fields; spend comparisons use total token volume instead.

The handoff check compares mean spend per session below/at-or-above the threshold.
Its cohort estimate uses `max(2, ceil(session_peak / threshold))` chunks for each
large session, each at the observed under-threshold mean, plus an uncached
cold-start median + handoff read per restart. Priced restart reads use the first
threshold-crossing model's input rate. This assumes peak approximates total
context growth, comparable work per chunk and no other overhead, not a measured
causal saving; negative savings are shown.
No under-threshold cohort or missing required rates means no saving estimate.

## Behavior gate

The gate needs no profile or provider CLI. Freeze behavior before
implementation, then check a distinct committed candidate in detached temporary
worktrees. It never checks out or changes the source repo's files or branches;
fixture commands run in disposable worktrees, which are removed even on failure.

Fixtures are JSON: `{"commands": [{"id": "result", "run": "cat result.txt", "cwd": ".", "timeout": 120}]}`.
`cwd` is optional and relative to the worktree; timeout defaults to 120 seconds.
Expected changes are JSON: `{"changes": [{"id": "result", "reason": "Approved output", "stdout_contains": "new result", "exit": 0}]}`;
use an empty list for unchanged behavior. Each approval must assert
`stdout_contains`, `exit` or both, and covers only the fields it asserts: a
changed stderr, or a changed exit under a stdout-only approval, is unexpected.

```sh
agent-context-kit gate freeze --repo . --baseline <before-rev> --fixtures fixtures.json --expected expected.json --out gate-results
agent-context-kit gate check --repo . --candidate <after-rev> --out gate-results
agent-context-kit gate approve --out gate-results --id result --reason 'Approved output' --stdout-contains 'new result' --exit 0
```

`freeze` creates read-only `baseline.json` (revision, fixture manifest/hash,
observed stdout/stderr/exit, initial expected changes) and `baseline.sha256`;
`check` refuses a baseline whose bytes changed. Commands run from the fixture
file, whose hash must still match. `approve` appends to `expected-approved.json`,
never the baseline. `check` writes `check-<candidate-short-sha>.json` with
revisions, fixtures, per-command status, approved changes, observed differences,
incomplete executions and unified unexpected stdout/stderr/exit diffs, and prints
a summary and those diffs. Exit 0 means complete with no unexpected change; 1
means unexpected or incomplete execution (including an incomplete freeze); 2 means
invalid or refused input, including an existing baseline, a candidate with the
same commit or the same content as the baseline, or a changed fixture or
baseline file. Research-only tasks use evidence checks instead of the gate.
