# Command and declaration reference

Run `python3 plugins/drive-contract/scripts/contract.py --help` for command syntax. Global options such as `--project`, `--codex` and `--session` go before the subcommand.

## Background commands

| Command | Result |
| --- | --- |
| `enqueue <topic> --id <delivery-id>` | Persist a delivery pinned to the current Git revision. |
| `daemon [--once] [--repair]` | Run queued checks and optionally produce verified repair patches. |
| `daemon-status` | Read delivery receipts and patch locations. |
| `pr --batch <name> <command>` | Track a GitHub PR batch. Use `start --dispatch` to queue lifecycle transitions for the daemon. |
| `improve <topic> --id <delivery-id>` | Process an app milestone at the current commit and verify its patch if it changes files. |
| `observe <journey> --id <observation-id>` | Run a configured deployed probe and queue work after confirmed failures. |
| `verify-recovery <journey> --revision <full-git-sha> --id <observation-id>` | Close an open incident after a fresh pass on the expected deployment. |
| `journey-status <journey>` | Inspect incident and recovery history. |

See [daemon and PR setup](monitoring.md) and [app milestone and deployed probe setup](feedback.md).

## Standing definitions

The filename under `.contracts/regressions/` is the contract name. Use lowercase letters and numbers, with hyphens or underscores between words.

| Field | Purpose |
| --- | --- |
| `claim` | The guarantee in plain language |
| `test` | An argument array for a specific unit or behavioral test |
| `requires` | Contracts that must pass before this test executes |
| `uses_evidence_from` | Prerequisites whose bounded output is available to this test and whose refreshed evidence invalidates it in affected mode |
| `inputs` | Project-relative files or globs for file watching and optional caching |
| `cache` | Set to `true` to reuse passing results for a deterministic check with declared inputs |
| `on` | Named topics that initiate an event check |
| `repair_paths` | Project-relative files or globs an isolated repair can change |
| `scope` | Optional stable boundary for the guarantee, such as `checkout/digital` |
| `sources` | Prompt, issue, or decision references |
| `match_phrases` | Alternate descriptions of the same guarantee for prompt matching |
| `supersedes` | Standing definitions explicitly replaced by this contract |

Use `declare "<claim>" --name <name>` to add a standing definition to a session. Repeat `--requires`, `--uses-evidence-from`, `--input` or `--on` as needed. Put them and optional `--cache` before `--test <runner> <args>`. Check in the test and its definition together.

`graph [name ...]` lists prerequisites, evidence consumers, and event registrations. The runner rejects missing dependencies and cycles. `remove <name>` removes a declaration when the requirement is retired. Update its dependents in the same change.

## Match a prompt to existing contracts

```sh
python3 plugins/drive-contract/scripts/contract.py match \
  "Visitors can complete a purchase as a guest" --scope checkout/digital
```

`match` returns ranked JSON with the candidate claim, scope, sources and cosine similarity. Add repeatable `--match-phrase` flags before `--test` to record alternate wording. The highest-scoring wording ranks the contract, and `matched_phrase` identifies an alternate when it wins. The claim and its test still define the guarantee. Omit `--scope` to search all active contracts. The bundled adapter uses the loopback Memory Index daemon at `127.0.0.1:8082` with `MEMORY_INDEX_API_KEY` or the private local key file described in [setup](integrations.md). A custom adapter can be supplied with `--model <model-and-revision> --embed <program> <args...>` as the last flags. It reads a JSON array of claim strings from stdin and returns a JSON array of vectors in the same order. Use a new model revision when the model or encoding changes. Repositories that use `match_phrases` require Drive Contract 1.6.0 or later.

Identical model, adapter and claim inputs reuse embeddings in the project-local `.contract-runs/semantic-embeddings.sqlite3`. The lookup does not edit contracts or affect `check`. Review candidates for equal behavior, differing scope, or contradiction. Similarity alone cannot distinguish agreement from contradiction.

For the same guarantee, add the new source reference to the existing definition and preserve any new test case. For a changed guarantee, add a new definition with `--scope`, `--source` and `--supersedes <old-name>` before `--test`. Keep the old definition for history. Replacements must use the same scope, and active contracts must point to active prerequisites. When the old contract has dependents, edit the replacement and its dependents together before running the gate. Update conflicting assertions in any separately run suites in the same change.

`check`, `event`, and `watch` run the active definitions. The viewer shows superseded definitions and who replaced them. Multiple replacements of one contract and supersession cycles are rejected. `remove` rejects definitions in a supersession chain so retiring one cannot silently reactivate another.

## Fresh and affected checks

Use plain `check` for a full verification, including in CI. `check <name>` runs that contract and its prerequisite closure. The first full check supplies the workspace baseline used by `check --affected`. Add `--plan` to inspect the decision without running tests or altering history.

A cacheable test must declare the source, tests, fixtures, configuration, and other files that affect its result. Include any relevant ignored files explicitly. The planner fingerprint includes the runner and environment. It falls back to a full run when the workspace snapshot is missing or contains changes without a declared owner. Unmatched inputs, unverifiable runners, live-service checks and checks with failed or refreshed evidence are run fresh. If inputs change during an affected run, rerun to collect current evidence.

Checks that declare `uses_evidence_from` read prerequisite verdicts, exit codes, and up to 2,400 bytes of output per prerequisite through `CONTRACT_EVIDENCE_JSON`. This works in direct checks, wraps, events, and daemon workers. An affected check reruns an upstream check if reusable output is missing.

## Wrap selected checks

```sh
contract.py wrap "Verify checkout" --standing checkout --ref 1a2b3c4d
contract.py resolve 5e6f7a8b
```

Use the same global options as for `declare`. Repeat `--standing` to select several checks, or use `--all-standing` to select every active standing contract at creation. The selected tests and their prerequisites run fresh in one graph check. Repeat `--ref` to require existing evidence from the same session. A reference requires a satisfied source.

`wrap` creates a sequence, prints its ID, runs its witnesses, and closes the sequence when they all pass. A failed witness leaves the wrapper open. After a repair or a source contract is satisfied, run `resolve <wrap-id>` in the same session to rerun the witnesses and close the wrapper. Use `status <wrap-id>` to inspect it. Select required checks explicitly.

## Session lifecycle

1. Declare a root with `--action sequence` when an outcome has multiple required tests. Give each child its standing test and add `--parent <id>`. Use a runnable standing test directly for a single outcome.
2. Run `arm <root-id>`, then `iterate <id>`. Read the observed result. Run `mark <id> --proof "<what the check established and where to find it>"` when the evidence establishes the claim.
3. Use `hold <id> --blocked-by <id> --reason "<reason>"` for an unresolved prerequisite. Use `--action contract:<id>` to reuse another session contract, `corroborate <id> <id>` to link two supporting results, and `--inhibits <id>` for a genuine conflict.
4. Inspect the wavefront after a mark. Run fresh checks for affected claims. Iterate, judge and mark the root when its required checks settle. Use `status <id>` to read the session tree or `disarm` when progress needs a decision or external resource.

The session ledger and standing history are project-local under `.contract-runs/`. The Stop hook can remind the current agent to recheck standing contracts and investigate a failure. The [event monitor](monitoring.md) is the entry point for dispatch when no agent session is active.
