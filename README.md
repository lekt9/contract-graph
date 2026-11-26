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

| Command | What it does |
| --- | --- |
| `check` | Run the full graph with fresh tests |
| `check schema-compatible` | Run one contract and its prerequisites |
| `check --affected --plan` | Explain which deterministic checks would run or reuse a pass |
| `check --affected` | Reuse matching evidence where contracts opt in to caching |
| `watch` | Watch declared input files and check the affected contracts when they change |
| `event schema.published --id delivery-42` | Deliver a named event and deduplicate retries with the same ID |
| `match "guest checkout"` | Find related contracts before adding or revising a guarantee |
| `wrap "Verify release" --all-standing` | Verify the active contracts and close the parent when they pass |
| `enqueue schema.published --id delivery-42` | Pin the current commit and queue a durable delivery |
| `daemon --repair` | Run scoped Codex repair workers and verify their patches in fresh worktrees |
| `daemon-status` | Read persisted evidence, repair paths, and patch locations for each delivery |
| `pr --batch release watch` | Follow a batch of sponsored PRs through review, handoff, or verified merge |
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
