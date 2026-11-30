# Command and declaration reference

Run `python3 plugins/drive-contract/scripts/contract.py --help` for command syntax. Global options such as `--project`, `--codex` and `--session` go before the subcommand.

## Standing definitions

The filename under `.contracts/regressions/` is the contract name. Use lowercase letters and numbers, with hyphens or underscores between words.

| Field | Purpose |
| --- | --- |
| `claim` | The guarantee in plain language |
| `test` | An argument array for a specific unit or behavioral test |
| `requires` | Contracts that must pass before this test executes |
| `uses_evidence_from` | Prerequisites whose refreshed evidence also invalidates this test in affected mode |
| `inputs` | Project-relative files or globs for file watching and optional caching |
| `cache` | Set to `true` to reuse passing results for a deterministic check with declared inputs |
| `on` | Named topics that initiate an event check |
| `verifier_inputs` | Project-relative test files, fixtures, and configuration pinned during repair. An empty array declares an inline verifier |
| `repair` | An optional action for `event --repair` or `watch --repair`. Use an argv array to try a command first, `"recall"` to reuse an exact verified repair, or `"review"` to stop for a decision |

Use `declare "<claim>" --name <name>` to add a standing definition to a session. Repeat `--requires`, `--uses-evidence-from`, `--input` or `--on` as needed. For isolated repair, repeat `--verifier-input` for each test, fixture or config path, or use `--inline-verifier` for a test contained entirely in the command. Put declaration flags before `--test <runner> <args>`. Check in the test and its definition together.

Use one of `--repair-command 'python3 generate.py'`, `--recall-repair`, or `--review-only` before `--test` to set the repair policy. The command is split into arguments and launched directly. With no policy, the monitor asks Codex to propose a patch.

`graph [name ...]` lists prerequisites, evidence consumers, event registrations, and repair policies. The runner rejects missing dependencies and cycles. `remove <name>` removes a declaration when the requirement is retired. Update its dependents in the same change.

## Rules

When several contracts share one test template, write a rule instead of copying the definition. Save it as `.contracts/rules/<rule>.json` with the usual fields plus `cases`:

```json
{
  "cases": ["private", "public", "source", "checks"],
  "claim": "Staging release check: {case}",
  "test": ["python3", "-I", ".contracts/verify_staging_release.py", "{case}"],
  "inputs": [".contracts/verify_staging_release.py"],
  "on": ["contract.tick"]
}
```

Each case becomes a contract named `<rule>-<case>`, with `{case}` replaced in every string of the template (claim, test arguments, prerequisites, inputs). A generated name that a definition already uses is an error. To retire one case, remove it from `cases`; `remove` refuses a generated contract. Editing the rule file rechecks all of its cases.

## Fresh and affected checks

Use plain `check` for a full verification, including in CI. `check <name>` runs that contract and its prerequisite closure. The first full check supplies the workspace baseline used by `check --affected`. Add `--plan` to inspect the decision without running tests or altering history.

A cacheable test must declare the source, tests, fixtures, configuration, and other files that affect its result. Include any relevant ignored files explicitly. The planner fingerprint includes the runner and environment. It falls back to a full run when the workspace snapshot is missing or contains changes without a declared owner. Unmatched inputs, unverifiable runners, live-service checks and checks with failed or refreshed evidence are run fresh. If inputs change during an affected run, rerun to collect current evidence.

## Session lifecycle

1. Declare a root with `--action sequence` when an outcome has multiple required tests. Give each child its standing test and add `--parent <id>`. Use a runnable standing test directly for a single outcome.
2. Run `arm <root-id>`, then `iterate <id>`. Read the observed result. Run `mark <id> --proof "<what the check established and where to find it>"` when the evidence establishes the claim.
3. Use `hold <id> --blocked-by <id> --reason "<reason>"` for an unresolved prerequisite. Use `--action contract:<id>` to reuse another session contract, `corroborate <id> <id>` to link two supporting results, and `--inhibits <id>` for a genuine conflict.
4. Inspect the wavefront after a mark. Run fresh checks for affected claims. Iterate, judge and mark the root when its required checks settle. Use `status <id>` to read the session tree or `disarm` when progress needs a decision or external resource.

The session ledger and standing history are project-local under `.contract-runs/`. The Stop hook can remind the current agent to recheck standing contracts and investigate a failure. The [event monitor](monitoring.md) is the entry point for dispatch when no agent session is active.
