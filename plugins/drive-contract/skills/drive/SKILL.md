---
name: drive
description: Declare and verify standing contracts, drive a session to completion, or configure proactive contract checks and repair.
argument-hint: "<outcome and constraints>"
---

Outcome requested: $ARGUMENTS

Use this command prefix for the current Claude Code session.

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/contract.py" --project "${CLAUDE_PROJECT_DIR}" --session "${CLAUDE_SESSION_ID}"
```

1. Define a standing guarantee with `declare "<claim>" --name <stable-name> --test <runner> <exact-test-args>`. Check in the test and its declaration under `.contracts/regressions/`. Use `--action sequence` for a root that needs multiple tests, and attach required children with `--parent <id>`. Put all declaration flags before `--test`.
2. Run `arm <root-id>` and use `iterate <id>` to run its checks. Read the actual output and judge the evidence before using `mark <id> --proof "<result and evidence path>"`. Use `--scope-note` only after accounting for an archived layer gate. Inspect the wavefront after a mark and verify the affected claims. Mark the root after its children settle.
3. Use `--requires` and `--uses-evidence-from` for standing dependency and evidence edges. Use `hold <id> --blocked-by <id> --reason "<reason>"`, `--action contract:<id>`, `corroborate <id> <id>`, and `--inhibits <id>` for session relationships. Use `status <id>` to inspect the run. Use `disarm` if a decision or external prerequisite blocks progress.
4. Run `graph` to inspect the standing graph and topic subscriptions. Run `check` for a fresh project check or `check <name>` for one contract and its prerequisites. For deterministic checks, declare `--cache` with complete `--input '<file-or-glob>'` coverage. Inspect `check --affected --plan` before using `check --affected` to reuse passing results.
5. Declare `--on <topic>` for named event subscriptions and `--input '<file-or-glob>'` for file monitoring. Use `event <topic> --id <delivery-id>` or `watch`. These commands work outside a session. Add `--repair` to let the monitor start a workspace-scoped Codex repair for a new failure. Inspect the initial check, repair outcome and recheck in `.contract-runs/events/`.
6. Run `view --open` to inspect the live neuron map and task list. The active session's Stop hook can prompt another check. Remove a standing declaration with `remove <name>` only after the guarantee is retired and its dependents are updated.

## Choose the workflow for background work

- **Reuse existing guarantees.** Use `match "<claim>"` to find candidates. Use `wrap "<claim>" --standing <name> --ref <session-id>` to verify selected standing checks and session evidence. Use `resolve <wrap-id>` to rerun after a failure or unresolved reference clears.
- **Run an isolated repair.** Commit the test and declare `--on <topic>` and repeatable `--repair-path <file-or-glob>`. Run `enqueue <topic> --id <delivery-id>`, then `daemon --once --repair`. Workers edit detached worktrees, and a second worktree verifies the patch before it is saved under `.contract-runs/daemon/`. Inspect it with `daemon-status`. Review, apply, and land patches separately. Direct `event --repair` and `watch --repair` can edit the active checkout.
- **Follow a PR batch.** Use `pr --batch <name> start --repo <owner/repo> --base <branch> --delivery-check <check> --merge-check <check>`, then `pr --batch <name> watch` or `sync`. The monitor records delivery, review, and post-merge evidence. Add `--dispatch` at start to queue transitions for subscribed contracts. Merging is a separate action.
- **Build a milestone.** Declare and commit an acceptance test, topic, allowed repair paths, and any prerequisite guarantees. Run `improve <topic> --id <delivery-id>` from the candidate commit. Review, apply, and commit a verified patch before starting a dependent milestone.
- **Recover a deployed journey.** Configure `.contracts/journeys.json` with the contract, failure topic, probe command, and confirmation count. Run `observe <journey> --id <observation-id>` so confirmed failures on one deployed revision queue a repair. After reviewing and deploying the fix, run `verify-recovery <journey> --revision <full-git-sha> --id <observation-id>`. Inspect the incident with `journey-status <journey>`. Recovery requires a fresh pass on the expected revision.

Report observed results, the ledger or receipt path, and any unresolved checks. For browser parity, see the [Zeemart example](references/browser-workflow.md) and its [original contract declarations](references/original-contracts.jsonl).
