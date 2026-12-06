---
name: contract-drive
description: Declare and verify standing contracts, drive a session to completion, or configure proactive contract checks and repair.
---

Resolve the bundled `../../scripts/contract.py` to an absolute path. Run from the project root with the following prefix.

```sh
python3 /absolute/plugin/path/scripts/contract.py --codex --project "/absolute/project"
```

The CLI uses `CODEX_THREAD_ID` for session work. Standing checks, graph viewing, and event commands also run outside an agent session. Reports and evidence live under the project's `.contract-runs/`.

## Find the contracts that apply

Read the standing contracts surfaced on prompt submission before editing. If needed, use `match` to find the guarantees that apply. The Stop hook asks for the checks of contracts you armed or whose files you wrote; the monitor checks the rest.

## Choose the work

- **Ship an interface.** When building a new product or workflow, use `$drive-contract:build-workflow` to deliver a usable interface and a checked user journey.
- **Import or revise a guarantee.** Use `match "<claim>" [--scope <scope>]` to find related active contracts. It uses local Memory Index with `MEMORY_INDEX_API_KEY`, or a configured `--model <revision> --embed <adapter argv>`. Review matches against their scope and executable tests. Add source references to equivalent guarantees. For an explicitly changed guarantee, record `--supersedes <old-name>` and update affected dependencies and assertions in the same change. Keep the historical definition.
- **Drive an outcome.** Declare a real test with `declare "<claim>" --name <stable-name> --test <runner> <exact-test-args>`. The declaration lives in `.contracts/regressions/`. Commit it with the test. For a multi-test outcome, declare a root with `--action sequence` and attach required children with `--parent <id>` before `--test`. Arm the root. Run `iterate <id>`, inspect the actual result, and mark only when the evidence establishes the claim. Use `mark <id> --proof "<observed evidence and path>"`. If an archived layer gate applies, run its local equivalent before recording a `--scope-note`. Mark the root after its children and report its status.
- **Shape the graph.** Use repeatable `--requires` for prerequisites and `--uses-evidence-from` for a prerequisite whose refreshed evidence should invalidate the dependent. In the session graph, `hold <id> --blocked-by <id> --reason "<reason>"` expresses an unmet prerequisite, `--action contract:<id>` references a contract, `corroborate <id> <id>` links supporting claims, and `--inhibits <id>` expresses a conflict. Inspect the wavefront after each mark. Use `status <id>` and `disarm` when the session needs a decision or external resource.
- **Check evidence.** Use `graph` to inspect prerequisites, evidence edges and named triggers. Use `check` to run all standing tests fresh and `check <name>` to run one with its prerequisites. Use `check --affected --plan` to explain the cache decision and `check --affected` to run it. Enable caching only for deterministic checks with `--cache` and repeatable `--input '<file-or-glob>'`. List the source, tests, fixtures and config that affect the result. Put declaration flags before `--test`.
- **Monitor a guarantee.** Add repeatable `--on <topic>` for named events or `--input '<file-or-glob>'` for file changes. Use `event <topic> --id <delivery-id>` or run `watch`. Use `--repair` to propose a patch. Declare `--repair-command 'python3 generate.py'` for a trusted deterministic routine, `--recall-repair` to reuse and recheck a patch on the same failing snapshot, or `--review-only` for a guarantee that needs an explicit decision on failure. Pin test files and fixtures with `--verifier-input`, or use `--inline-verifier` for a complete inline test. The runner verifies the candidate in a second checkout. Redeliver the same topic and ID to resume. Read `.contract-runs/events/` for the verdict and patch path. Applying the patch is a separate action. A standing test is accepted only once seen to fail (pre-work, `--control`, an empty-world run over its `--input` files, or `--unqualified "<reason>"`), and `mark` must quote a whole line of its run log in `--proof`. The monitor retries a failure once before counting it, labels it environmental or deterministic, never repairs an environmental one, and reports three or more failures with one cause as a single systemic finding. Declare a standing contract in the repository it guards, with `--input` for the files it reads or `--on contract.tick` for outside state such as CI, so the monitor can reach it. Run `service install` once per repository to keep the watcher and the `contract.tick` timer running under launchd, and `service status` to read what it finds failing.
- **Try the Unbrowse SDK repair demo.** Run the bundled `../../scripts/demo-unbrowse.py` with Python and `--source ~/work/unbrowse-core`. It runs the real generator on a scratch copy, verifies a zero-model repair, and exercises review and event deduplication. Add `--with-codex` when asked to try repair recall. Read the printed receipts before reporting the outcome.
- **Inspect the live graph.** Invoke `$drive-contract:contract-graph` or run `view --open` for the neuron map and task list. Use `codex -p contracts` when the native footer profile is installed. The Stop hook holds a session only for contracts it armed or whose files it wrote. The event monitor checks everything else and reports failures at session start.
- **Retire a guarantee.** Use `remove <name>` only when the guarantee is retired. Update its dependents in the same change.

Record a clean baseline and a reproduction when they matter. Verify the repair through the actual test and report what passed, what is blocked, and where the evidence lives. For browser or numeric parity, see the [Zeemart example](../../skills/drive/references/browser-workflow.md).
