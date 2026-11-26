---
name: contract-drive
description: Declare and verify standing contracts, drive a session to completion, or configure proactive contract checks and repair.
---

Resolve the bundled `../../scripts/contract.py` to an absolute path. Run from the project root with the following prefix.

```sh
python3 /absolute/plugin/path/scripts/contract.py --codex --project "/absolute/project"
```

The CLI uses `CODEX_THREAD_ID` for session work. Standing checks, graph viewing, and event commands also run outside an agent session. Reports and evidence live under the project's `.contract-runs/`.

## Choose the work

- **Drive an outcome.** Declare a real test with `declare "<claim>" --name <stable-name> --test <runner> <exact-test-args>`. The declaration lives in `.contracts/regressions/`. Commit it with the test. For a multi-test outcome, declare a root with `--action sequence` and attach required children with `--parent <id>` before `--test`. Arm the root. Run `iterate <id>`, inspect the actual result, and mark only when the evidence establishes the claim. Use `mark <id> --proof "<observed evidence and path>"`. If an archived layer gate applies, run its local equivalent before recording a `--scope-note`. Mark the root after its children and report its status.
- **Shape the graph.** Use repeatable `--requires` for prerequisites and `--uses-evidence-from` for a prerequisite whose refreshed evidence should invalidate the dependent. In the session graph, `hold <id> --blocked-by <id> --reason "<reason>"` expresses an unmet prerequisite, `--action contract:<id>` references a contract, `corroborate <id> <id>` links supporting claims, and `--inhibits <id>` expresses a conflict. Inspect the wavefront after each mark. Use `status <id>` and `disarm` when the session needs a decision or external resource.
- **Check evidence.** Use `graph` to inspect prerequisites, evidence edges and named triggers. Use `check` to run all standing tests fresh and `check <name>` to run one with its prerequisites. Use `check --affected --plan` to explain the cache decision and `check --affected` to run it. Enable caching only for deterministic checks with `--cache` and repeatable `--input '<file-or-glob>'`. List the source, tests, fixtures and config that affect the result. Put declaration flags before `--test`.
- **Monitor a guarantee.** Add repeatable `--on <topic>` for named events or `--input '<file-or-glob>'` for file changes. Use `event <topic> --id <delivery-id>` or run `watch` to monitor declared inputs. An event checks the matching contracts, their downstream dependents, and the prerequisites needed for that selection. A failing prerequisite blocks its dependents. `--repair` opts into a workspace-scoped Codex repair attempt for each new failure. The runner rechecks after a repair and records the evidence in `.contract-runs/events/`.
- **Sponsor a PR batch.** For a promise to handle a set of PRs, use `pr --batch <name> start --repo <owner/repo> --base <branch> --delivery-check <check> --merge-check <check>`. Repeat `--number` for explicit PRs or omit it to freeze all currently open PRs into the base. Use the repository's actual named checks. Each PR gets delivery, independent review, finding, and post-merge evidence. Use `pr --batch <name> watch` to follow it to settlement or `sync` for a fresh pass. `--dispatch` routes transitions into `daemon` for project contracts subscribed to PR events. Treat readiness as advisory and follow the repository's merge rules. The PR monitor reads GitHub and records local evidence. Posting comments and merging require their own authorized actions.
- **Inspect the live graph.** Invoke `$drive-contract:contract-graph` or run `view --open` for the neuron map and task list. Use `codex -p contracts` when the native footer profile is installed. The Stop hook keeps standing checks in the active session. The event monitor handles changes outside the session.
- **Retire a guarantee.** Use `remove <name>` only when the guarantee is retired. Update its dependents in the same change.

Record a clean baseline and a reproduction when they matter. Verify the repair through the actual test and report what passed, what is blocked, and where the evidence lives. For browser or numeric parity, see the [Zeemart example](../../skills/drive/references/browser-workflow.md).
