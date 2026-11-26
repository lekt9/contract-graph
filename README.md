# Contract Graph

Turn a guarantee into a check, connect it to the guarantees that depend on it, and recheck that part of the graph when something changes. The runner can wake Codex when a check fails and verify the repair afterward.

A contract is a JSON declaration next to a real test. An event is a reason to run it. The test result is the evidence.

```mermaid
flowchart LR
    E[File change or named event] --> A[Schema contract]
    A -->|Pass| B[Client contract]
    A -->|Fail| C[Repair agent, if enabled]
    C --> D[Fresh checks]
    D --> A
```

## Choose a workflow

| Outcome | Entry point | Evidence |
| --- | --- | --- |
| Finish work in your current session | Use `$drive-contract:contract-drive` in Codex or `/drive-contract:drive` in Claude Code. Use `match` to find an existing guarantee and `wrap` / `resolve` to verify a group of required outcomes. | Standing check results and the session ledger. [Command reference](docs/reference.md) |
| Recheck a guarantee in the background | Queue an event with `enqueue`, then run `daemon`. Enable `--repair` for contracts with declared repair paths. | A delivery receipt and, when a repair passes in a clean worktree, a patch for review. [Monitoring and repair](docs/monitoring.md#run-the-daemon) |
| Follow PRs through review and merge | Start a batch with `pr --batch <name> start`, then `watch` or `sync`. Add `--dispatch` to send transitions to the daemon. | Delivery and review evidence for the PR head, then checks on the resulting merge commit. [PR batches](docs/monitoring.md#sponsor-a-github-pr-batch) |
| Build an app milestone | Run `improve <topic> --id <delivery-id>` from the committed candidate with a milestone test and declared repair paths. | A receipt and, if changes were needed and verified, a patch to review and apply before starting the next milestone. [App milestones](docs/feedback.md#build-the-next-app-milestone) |
| Confirm production recovery | Schedule `observe` with a deployed journey probe. Process the resulting repair delivery, deploy the reviewed change, then run `verify-recovery` with the expected Git revision. | A fresh passing probe on that exact deployment closes the incident. Inspect it with `journey-status`. [Deployed journeys](docs/feedback.md#observe-the-deployed-customer-journey) |

The session agent works in the project checkout. Direct `event --repair` and `watch --repair` can also edit that checkout. The daemon runs checks and repairs in detached worktrees and saves verified patches under `.contract-runs/daemon/`. Applying a patch, merging a PR, and deploying a release each require a separate action.

## Quick start

Use Python 3.9 or later and Bash on a Unix-like system. Git enables affected-check caching. An installed Codex CLI is required for automatic repair.

```sh
git clone git@github.com:lekt9/contract-graph.git
cd contract-graph
make check
python3 plugins/drive-contract/scripts/contract.py graph
```

In a project, put one JSON file per standing contract in `.contracts/regressions/`. For example, a file named `schema-compatible.json` can contain this declaration.

```json
{
  "claim": "The published schema remains compatible with the client",
  "test": ["python3", "-m", "unittest", "tests.test_schema.SchemaTests.test_compatibility"],
  "inputs": ["api/schema.json", "tests/test_schema.py"],
  "on": ["schema.published"]
}
```

Invoke the runner with `--project /path/to/project` before the command when working from another checkout.

Contract Graph verifies itself with `make check`. Its standing contracts include session completion, evidence references and conflicts, cache invalidation, and event-driven repair.

| Common checks and inspection | What they do |
| --- | --- |
| `check` | Run the full graph with fresh tests |
| `check schema-compatible` | Run one contract and its prerequisites |
| `check --affected --plan` | Explain which deterministic checks would run or reuse a pass |
| `check --affected` | Reuse matching evidence where contracts opt in to caching |
| `watch` | Watch declared input files and check the affected contracts when they change |
| `event schema.published --id delivery-42` | Deliver a named event and deduplicate retries with the same ID |
| `view --open` | Open the live graph and task list in a local browser tab |

Use `--repair` on `watch` or `event` to enable Codex repair dispatch. An event run includes matching contracts, their downstream dependents, and the prerequisites needed to run that selection. A failing prerequisite blocks its dependents. The runner records the initial check and, when a repair is attempted, the fresh recheck.

## Two Hunters

1. **Find the contracts.** The prompt hook surfaces potentially relevant standing contracts before the agent edits. The agent reads the guarantees and decides which apply.
2. **Verify the work.** The Stop hook asks the agent to run the standing checks before finishing. The runner checks active guarantees and records evidence for each result.

See [Codex and Claude Code setup](docs/integrations.md) to enable prompt matching.

The Codex plugin integrates with Codex through skills and session hooks. The optional terminal footer reflects contract progress inside Codex. The Contract Graph runner owns the checks and their evidence. A file watcher or external event producer can trigger checks while Codex is closed. With repair enabled, the runner starts a Codex session for a failed check and verifies the result after that session returns.

An event subscription is the **receptor** in the neuron analogy. It matches a signal such as `schema.published` and selects the contracts to check. Dependency edges determine which checks can run next. A failure can wake an agent. A passing check can finish without a model call.

The daemon owns the queue and starts workers for ready contracts. It can resume from recorded results after a restart and carries upstream evidence into downstream checks. A **contract-native agent** embedded inside a model's session loop is a separate proposed integration. [Design and intuition](docs/design.md#a-contract-native-agent) describes how that could work on a harness such as Pi.

## Documentation

- [Design and intuition](docs/design.md) explains the contract model, the build-cache analogy, and where the neuron analogy helps.
- [App improvements and deployed feedback](docs/feedback.md) explains how to build one verified milestone at a time and keep incidents open through recovery.
- [Monitoring and repair](docs/monitoring.md) covers the watcher, durable deliveries, and scoped daemon repairs.
- [Daemon vs. vanilla Codex](benchmarks/README.md) describes the paired repair benchmark and how to rerun it.
- [Command and declaration reference](docs/reference.md) covers declarations, caching, graph relationships, and session evidence.
- [Codex and Claude Code](docs/integrations.md) covers installation, the two skills, the live viewer, and the native Codex footer.
