# Contract Graph

**Stop coding agents from saying "done" when they broke something else.**

Contract Graph turns your project's promises ("guest checkout works", "the API schema stays backward compatible", "CI is green") into small JSON files wired to real tests. It tracks which promises depend on which, runs only the checks affected by an edit or event, and can wake Codex or Claude Code in an isolated Git worktree to fix failures without letting the agent weaken your tests.

## The problems it solves

- **AI agents fix one thing and silently break three others.** Standing contracts live in `.contracts/regressions/`. Before an agent edits code, hooks surface the contracts relevant to your prompt. Before the agent stops, the Stop hook checks the contracts covering the files it touched.
- **Agents say "looks good" without running the real check.** Every contract points to an actual test command (`pytest`, `unittest`, `vitest`, `cargo test`, `bash`, Playwright, or any script with an exit code). The test decides pass or fail, never the model.
- **Full test suites are too slow to run on every edit.** Contracts declare their `inputs` and dependencies (`requires`, `uses_evidence_from`). When a schema check passes, Contract Graph runs the clients that depend on it. When the schema fails, it blocks downstream checks so you fix the root cause first instead of digging through 40 cascaded failures.
- **Things break while your editor is closed.** A lightweight background monitor (`watch`, `event`, `tick`, or macOS `service install`) rechecks affected contracts on file changes, webhooks, and timers.
- **Automatic fixes stay out of your working tree and away from your tests.** With `--repair`, the runner copies your workspace into a detached Git worktree, pins your test and fixture files (`verifier_inputs`), lets an agent propose a fix, and rechecks the patch in a second clean worktree. If the agent edits a pinned test to force a pass, the patch is rejected.

## How it works

```mermaid
flowchart LR
    E["File edit, webhook, or timer"] --> A["Check upstream contract (e.g. API schema)"]
    A -->|Pass| B["Check dependents (e.g. client SDKs)"]
    A -->|Fail| C["Block dependents and open isolated worktree"]
    C --> D["Run script, recall fix, or wake Codex / Claude"]
    D --> V["Re-run pinned tests in fresh worktree"]
    V -->|Pass| P["Verified patch ready for review"]
```

A contract is one JSON file in `.contracts/regressions/`. Keep your existing test framework; wrap the check in a small declaration like `.contracts/regressions/schema-compatible.json`:

```json
{
  "claim": "The published schema remains compatible with the client",
  "test": ["python3", "-m", "unittest", "tests.test_schema.SchemaTests.test_compatibility"],
  "inputs": ["api/schema.json", "tests/test_schema.py"],
  "verifier_inputs": ["tests/test_schema.py"],
  "on": ["schema.published"]
}
```

- `claim`: The promise in plain English.
- `test`: The exact command that proves it.
- `inputs`: Files or globs whose edits should recheck this contract (and enable affected-only caching).
- `verifier_inputs`: Test files, fixtures, and configs locked during `--repair` so an agent cannot cheat by altering the test.
- `on`: Optional event topics (webhooks, build hooks, or `contract.tick` timers) that trigger this check.

Have 10 checks that share one test template? Put a single rule in `.contracts/rules/<rule>.json` with a `cases` list instead of duplicating JSON files.

## Real-world use cases

### 1. Keep AI coding sessions honest

Install the plugin in **Codex**, **Claude Code**, or **Antigravity (`agy`)**. When you ask the agent to change checkout code, the prompt hook finds matching standing contracts before it edits. When the agent tries to finish, the Stop hook checks only the contracts it armed or whose declared files it modified. If a touched contract fails, the session stays open until it passes.

### 2. Catch API or SDK drift as soon as a schema changes

Subscribe your schema contract to `schema.published` and declare `"requires": ["schema-compatible"]` on each client contract. When a webhook or build job fires `event schema.published --id delivery-42`, Contract Graph checks the schema first, then fans out to every dependent client. Duplicate webhook retries with the same `--id` reuse the recorded receipt instead of rerunning work.

Try the runnable [Unbrowse SDK repair demo](docs/monitoring.md#try-the-unbrowse-sdk-repair-demo) on a scratch copy of a real revision.

### 3. Auto-fix regressions without touching your working tree

Add `--repair` to `watch` or `event`. Your working checkout stays untouched while the runner prepares a verified patch in a detached Git worktree. Pick the right repair policy per contract:

- **Deterministic command first (`--repair-command`)**: Run a trusted generator or formatter (such as `python3 generate.py`) before spending model tokens.
- **Zero-token recall (`--recall-repair`)**: If the exact same failing snapshot, outcomes, and pinned verifiers match a previously verified fix, replay and re-verify that patch with zero model calls.
- **Agent repair (default)**: Wake Codex (or Claude Code via `CONTRACT_REPAIR_AGENT=claude`) in the isolated worktree, verify the candidate in a second clean worktree against pinned tests, and write a reviewable `candidate.patch`. You decide when to `git apply`.
- **Human gate (`--review-only`)**: Stop automatic repair and flag `review-required` for breaking changes that need a product decision.

### 4. Monitor outside state (CI, open PRs, live APIs) without nagging every session

Subscribe external checks to `"on": ["contract.tick"]` and run `service install` on macOS (or `watch --settle` and `tick --every` under your supervisor on Linux). Because local edits cannot fix an external outage, outside-state contracts never block a coding session's Stop hook. Instead, Contract Graph notifies you once when the failing set changes via `CONTRACT_NOTIFY_COMMAND` or an executable `~/.contracts/notify`.

## Why not just pytest, Jest, or GitHub Actions?

| Need | Plain test runner / CI | Contract Graph |
| --- | --- | --- |
| Keep your existing test suite | Runs `pytest`, `vitest`, `cargo test`, etc. | Wraps any test command with an exit code |
| Stop agents from claiming fake "done" | Runs only if the agent remembers, or after you push | Hooks into Codex, Claude Code, and Antigravity prompts and Stop gates |
| Avoid cascading test noise | Flat test list; one schema bug fails 40 client tests | Walks your dependency graph (`requires`, `uses_evidence_from`) and blocks dependents of failed prerequisites |
| Unattended repair without test tampering | Reports red; you debug manually | Repairs in a detached Git worktree with pinned `verifier_inputs`, then emits a verified patch |

## Quick start

Requirements: Python 3.9 or later and Bash on macOS or Linux. Git enables affected-check caching and isolated repair. Automatic agent repair requires Git plus Codex CLI or Claude Code (`CONTRACT_REPAIR_AGENT=claude`).

```sh
git clone https://github.com/lekt9/contract-graph.git
cd contract-graph
make check
python3 plugins/drive-contract/scripts/contract.py graph
```

Contract Graph verifies itself with `make check`. Its own standing contracts cover session completion, dependency ordering, cache invalidation, prompt matching, and isolated event repair.

To run against another repository, pass `--project /path/to/your-repo` before the subcommand:

```sh
python3 plugins/drive-contract/scripts/contract.py --project /path/to/your-repo check
python3 plugins/drive-contract/scripts/contract.py --project /path/to/your-repo view --open
```

## Command cheat sheet

| Command | What it does |
| --- | --- |
| `check` | Run the full contract graph with fresh tests |
| `check schema-compatible` | Run one contract and its prerequisites |
| `check --affected --plan` | Preview which cached checks would reuse a pass vs. run fresh |
| `check --affected` | Run only contracts affected by workspace edits (for contracts with `"cache": true`) |
| `watch` | Watch declared input files and recheck affected contracts on change (`--repair` to auto-fix) |
| `event schema.published --id delivery-42` | Deliver a named event and deduplicate retries by delivery ID (`--repair` to auto-fix) |
| `service install` | Install macOS `launchd` background watcher and `contract.tick` timer (`service status` to inspect) |
| `match "guest checkout"` | Search existing contracts before adding or superseding a requirement |
| `graph` | Print contracts, dependencies, event subscriptions, and repair policies |
| `view --open` | Open the live local web viewer (**Neuron map**, **Task list**, and **Runs** receipts) |
| `pin-skills look-gate` | Take a bound skill's changed text on purpose, after reading the change |

## Gates that chain: a mechanical skill graph

A contract can also act as one step of a workflow (a micro-harness gate). Four optional declare flags:

| Flag | What it guarantees |
| --- | --- |
| `--skill <name>` | The skill is bound to this gate and pinned by the hash of its `SKILL.md`. The test and any repair get exactly that file (`DRIVE_CONTRACT_SKILLS`). An edited or missing skill fails the gate (`SKILL_CHANGED`, `SKILL_MISSING`) until `pin-skills` takes the change. |
| `--score-threshold 0.5` | The test prints `DRIVE_CONTRACT_SCORE=<number>`. The gate passes only at or past the threshold (`--score-lower-is-better` for the other way). No score is a failure. |
| `--calibration cases.jsonl` | A scored judge counts only once it judges known cases right: each line is `{"id", "case", "expect": "pass"\|"fail"}`, handed to the test as `DRIVE_CONTRACT_CASE`. The set needs a known-bad case, and the judge must agree with `--min-agreement` (default 0.8) of the known-good cases and, separately, of the known-bad ones, so a judge that rejects everything never counts. This is seen-red for a judge: one that passes a known-bad case is a rubber stamp (`JUDGE_UNCALIBRATED`). It reruns whenever the test, the cases, the skills or the verifier files change. |
| `--output out/prompt.txt` | The file's hash goes into the receipt, and dependents get it as `DRIVE_CONTRACT_UPSTREAM`. A dependent refuses a file changed since its producer passed (`UPSTREAM_OUTPUT_CHANGED`). |

```sh
contract.py declare "The shot prompt holds one look" --name look-gate \
  --skill happywan-mv-prompt --score-threshold 0.5 --calibration calib/look.jsonl \
  --output out/prompt.txt --test python3 judge_look.py
```

## Agent plugins and live viewer

Contract Graph runs standalone from the CLI and also ships a ready-made `drive-contract` plugin under `plugins/drive-contract/` for:

- **Codex**: Skills, session/prompt/stop hooks, and an optional native terminal footer showing live progress and blockers.
- **Claude Code**: `/drive-contract:drive` skill plus prompt, tool, and stop hooks.
- **Antigravity CLI (`agy`)**: `.antigravity-plugin/plugin.json` and native SessionStart, PostToolUse, and Stop hooks.

Inside any project, `view --open` launches a read-only local browser UI where you can inspect the dependency graph (**Neuron map**), track active checks (**Task list**), and drill into event receipts and repair patches (**Runs**).

See [Codex and Claude Code setup](docs/integrations.md) for installation instructions, prompt matching setup, and the Codex status line.

## Going deeper

Under the hood, Contract Graph borrows two ideas: **build caches** (reuse deterministic test evidence until declared inputs or upstream evidence change) and **neurons** (an event subscription acts as a receptor that fires only the connected local chain of checks, waking an agent only on failure and costing zero tokens on a pass).

A **contract-native agent** is the next step: an agent loop that uses the graph directly to pick the next task, resume from recorded evidence after interruptions, and finish only when required checks pass. Read [Design and intuition](docs/design.md#a-contract-native-agent) for the full design.

## Documentation

- [Design and intuition](docs/design.md): Why executable guarantees, build-layer caching, and graph propagation fit together.
- [Monitoring and repair](docs/monitoring.md): Runnable local example, webhooks, delivery IDs, repair policies, and the Unbrowse SDK demo.
- [Command and declaration reference](docs/reference.md): JSON schema, rules, superseding contracts, affected-check caching, and session commands.
- [Codex and Claude Code setup](docs/integrations.md): Plugin installation, prompt matching, native Codex footer, and live browser viewer.
