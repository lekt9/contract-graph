# Contract Graph

Turn a guarantee into a check, connect it to the guarantees that depend on it, and recheck that part of the graph when something changes. The runner can wake Codex when a check fails and produce a verified patch.

A contract is a JSON declaration next to a real test. An event is a reason to run it. The test result is the evidence.

```mermaid
flowchart LR
    E[File change or named event] --> A[Schema contract]
    A -->|Pass| B[Client contract]
    A -->|Fail| C[Repair in an isolated worktree]
    C --> D[Fresh checks with pinned verifiers]
    D -->|Pass| P[Patch for review]
```

## Quick start

Use Python 3.9 or later and Bash on a Unix-like system. Git enables affected-check caching. Automatic repair requires Git and the Codex CLI.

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
  "verifier_inputs": ["tests/test_schema.py"],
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
| `view --open` | Open the live graph and task list in a local browser tab |

Use `--repair` on `watch` or `event` to propose a patch from a declared command, a previously verified repair, or Codex. A review-only contract can stop dispatch. An event run includes matching contracts, their downstream dependents, and the prerequisites needed for that selection. A failing prerequisite blocks its dependents. The runner pins the selected verifiers and emits a patch for review after a fresh recheck passes. Redeliver the same event ID to resume interrupted work.

Try the [Unbrowse SDK repair demo](docs/monitoring.md#try-the-unbrowse-sdk-repair-demo) on a scratch copy of a real revision.

## Find, then verify

1. **Find the contracts.** The prompt hook surfaces potentially relevant standing contracts before the agent edits. The agent reads the guarantees and decides which apply.
2. **Verify the work.** The Stop hook asks the agent to check the contracts it armed or whose files it wrote, by name. The monitor (`service install`) checks everything else and reports failures when a session starts.

See [Codex and Claude Code setup](docs/integrations.md) to enable prompt matching.

The Codex plugin integrates with Codex through skills and session hooks. The optional terminal footer reflects contract progress inside Codex. The Contract Graph runner owns the checks and their evidence. A file watcher or external event producer can trigger checks while Codex is closed. With repair enabled, the runner starts Codex in a detached repair worktree. The original checkout stays available for your work while the runner prepares a patch for review.

An event subscription is the **receptor** in the neuron analogy. It matches a signal such as `schema.published` and selects the contracts to check. Dependency edges determine which checks can run next. A failure can wake an agent. A passing check can finish without a model call.

A **contract-native agent** is a proposed next step. Its session loop would use the graph to choose the next task, resume from recorded evidence, and finish when the required checks pass. [Design and intuition](docs/design.md#a-contract-native-agent) describes how this could work on a harness such as Pi.

## Documentation

- [Design and intuition](docs/design.md) explains the contract model, the build-cache analogy, and where the neuron analogy helps.
- [Monitoring and repair](docs/monitoring.md) walks through a runnable example and explains delivery IDs, incidents, and operating a watcher.
- [Command and declaration reference](docs/reference.md) covers declarations, caching, graph relationships, and session evidence.
- [Codex and Claude Code](docs/integrations.md) covers installation, the plugin skills, the live viewer, and the native Codex footer.
