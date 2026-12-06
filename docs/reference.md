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
| `scope` | Optional stable boundary for the guarantee, such as `checkout/digital` |
| `sources` | Prompt, issue, or decision references |
| `supersedes` | Standing definitions explicitly replaced by this contract |

Use `declare "<claim>" --name <name>` to add a standing definition to a session. Repeat `--requires`, `--uses-evidence-from`, `--input` or `--on` as needed. For isolated repair, repeat `--verifier-input` for each test, fixture or config path, or use `--inline-verifier` for a test contained entirely in the command. Put declaration flags before `--test <runner> <args>`. Check in the test and its definition together.

Use one of `--repair-command 'python3 generate.py'`, `--recall-repair`, or `--review-only` before `--test` to set the repair policy. The command is split into arguments and launched directly. With no policy, the monitor asks Codex to propose a patch.

`graph [name ...]` lists prerequisites, evidence consumers, event registrations, and repair policies. The runner rejects missing dependencies and cycles. `remove <name>` removes a declaration when the requirement is retired. Update its dependents in the same change.

## Match a prompt to existing contracts

```sh
python3 plugins/drive-contract/scripts/contract.py match \
  "Visitors can complete a purchase as a guest" --scope checkout/digital
```

`match` returns ranked JSON with the candidate claim, scope, sources and cosine similarity. Omit `--scope` to search all active contracts. The bundled adapter uses the loopback Memory Index daemon at `127.0.0.1:8082` with `MEMORY_INDEX_API_KEY` or the private local key file described in [setup](integrations.md). A custom adapter can be supplied with `--model <model-and-revision> --embed <program> <args...>` as the last flags. It reads a JSON array of claim strings from stdin and returns a JSON array of vectors in the same order. Use a new model revision when the model or encoding changes.

Identical model, adapter and claim inputs reuse embeddings in the project-local `.contract-runs/semantic-embeddings.sqlite3`. The lookup does not edit contracts or affect `check`. Review candidates for equal behavior, differing scope, or contradiction. Similarity alone cannot distinguish agreement from contradiction.

For the same guarantee, add the new source reference to the existing definition and preserve any new test case. For a changed guarantee, add a new definition with `--scope`, `--source` and `--supersedes <old-name>` before `--test`. Keep the old definition for history. Replacements must use the same scope, and active contracts must point to active prerequisites. When the old contract has dependents, edit the replacement and its dependents together before running the gate. Update conflicting assertions in any separately run suites in the same change.

`check`, `event`, and `watch` run the active definitions. The viewer shows superseded definitions and who replaced them. Multiple replacements of one contract and supersession cycles are rejected. `remove` rejects definitions in a supersession chain so retiring one cannot silently reactivate another.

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
