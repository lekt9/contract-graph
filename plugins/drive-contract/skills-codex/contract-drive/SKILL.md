---
name: contract-drive
description: Turn an outcome in any domain into verifiable work. Infer the contract pattern, track dependencies and handoffs, verify results, and monitor recurring guarantees.
---

Resolve the bundled `../../scripts/contract.py` to an absolute path. Run from the project root with the following prefix.

```sh
python3 /absolute/plugin/path/scripts/contract.py --codex --project "/absolute/project"
```

The CLI uses `CODEX_THREAD_ID` for session work. Standing checks, graph viewing, and event commands also run outside an agent session. Reports and evidence live under the project's `.contract-runs/`.

## Choose an entry point

| Request | Workflow |
| --- | --- |
| Finish this task in the current session | `match` for existing guarantees, then `declare` and `arm` for new work or `wrap` / `resolve` for existing evidence. |
| Check or repair in the background | `enqueue`, `daemon`, and `daemon-status`. |
| Follow a set of pull requests | `pr --batch <name> start` and `watch`. Use `--dispatch` to send PR events to the daemon. |
| Build the next app milestone | `improve <topic> --id <delivery-id>`. |
| Recover a deployed customer journey | `observe`, process the queued delivery, then `verify-recovery` and `journey-status`. |

## Two Hunters

Read the standing contracts surfaced on prompt submission before editing. If needed, use `match` to find the guarantees that apply. Before finishing, use `check --affected` to verify the active guarantees and inspect failures.

## Infer the contract from the request

Start with the user's outcome in their own terms. Ask what observable fact would establish it, where that evidence lives, and whether it must hold once or stay true. Look at the available artifacts, sources, policies and existing contracts before choosing the graph. For an unfamiliar task, derive the pattern from these questions. The domain alone never decides the pattern.

1. **Write a claim.** Name the effect, acceptance condition, scope, and version or deadline when it matters. Preserve the user's criteria. If a material decision is missing, establish the parts you can and keep that decision open.
2. **Choose the evidence.** Use a runnable witness for an observable fact, a reproducible comparison for a relative claim, and a real authority's recorded decision for acceptance that depends on judgment. Match each witness to the claim's exact artifact, revision, recipient or time window. If evidence is unavailable, leave the claim pending. An agent's report of completion supplies context, and a check of the real outcome supplies proof.
3. **Shape the work.** Use one contract for one independently verifiable outcome. Add children for distinct required proofs, a prerequisite where one genuinely unlocks another, and an evidence edge where a changed upstream result makes downstream proof stale. Let independent obligations progress separately. Add a request and response pair when another actor owns the answer, or independent review and blocking findings when a claim needs challenge.
4. **Drive or wait.** Start the next authorized action that can change the outcome. Record the real blocker, what can clear it, and the owner if known. A standing guarantee needs a trigger and fresh verification after invalidation. A one-time outcome settles when its evidence is complete.

Compose the smallest useful graph. Read [Pattern guide](references/patterns.md) for choosing and combining structures, including work that depends on people, external evidence, or a judgment call.

## Choose the work

- **Import or revise a guarantee.** Use `match "<claim>" [--scope <scope>]` to find related active contracts. It uses local Memory Index with `MEMORY_INDEX_API_KEY`, or a configured `--model <revision> --embed <adapter argv>`. Review matches against their scope and executable tests. Add source references to equivalent guarantees and use repeatable `--match-phrase` flags when users describe the same guarantee in different terms. For an explicitly changed guarantee, record `--supersedes <old-name>` and update affected dependencies and assertions in the same change. Keep the historical definition.
- **Drive an outcome.** Declare a real test with `declare "<claim>" --name <stable-name> --test <runner> <exact-test-args>`. The declaration lives in `.contracts/regressions/`. Commit it with the test. For a multi-test outcome, declare a root with `--action sequence` and attach required children with `--parent <id>` before `--test`. Arm the root. Run `iterate <id>`, inspect the actual result, and mark only when the evidence establishes the claim. Use `mark <id> --proof "<observed evidence and path>"`. If an archived layer gate applies, run its local equivalent before recording a `--scope-note`. Mark the root after its children and report its status.
- **Wrap existing evidence.** Use `wrap "<claim>" --standing <name> --ref <session-id>` when completion depends on existing standing checks or satisfied session contracts. Repeat the selectors as needed, or use `--all-standing` for the active registry. If a witness fails or a reference is unresolved, fix it and run `resolve <wrap-id>` to rerun the checks.
- **Shape the graph.** Use repeatable `--requires` for prerequisites and `--uses-evidence-from` for a prerequisite whose refreshed evidence should invalidate the dependent. In the session graph, `hold <id> --blocked-by <id> --reason "<reason>"` expresses an unmet prerequisite, `--action contract:<id>` references a contract, `corroborate <id> <id>` links supporting claims, and `--inhibits <id>` expresses a conflict. Inspect the wavefront after each mark. Use `status <id>` and `disarm` when the session needs a decision or external resource.
- **Check evidence.** Use `graph` to inspect prerequisites, evidence edges and named triggers. Use `check` to run all standing tests fresh and `check <name>` to run one with its prerequisites. Use `check --affected --plan` to explain the cache decision and `check --affected` to run it. Enable caching only for deterministic checks with `--cache` and repeatable `--input '<file-or-glob>'`. List the source, tests, fixtures and config that affect the result. Put declaration flags before `--test`.
- **Monitor a guarantee.** Add repeatable `--on <topic>` for named events or `--input '<file-or-glob>'` for file changes. Use `event <topic> --id <delivery-id>` or run `watch` to monitor declared inputs. An event checks the matching contracts, their downstream dependents, and the prerequisites needed for that selection. A failing prerequisite blocks its dependents. `--repair` opts into a workspace-scoped Codex repair attempt for each new failure. The runner rechecks after a repair and records the evidence in `.contract-runs/events/`.
- **Queue an isolated repair.** Commit the test and its `--on <topic>` and repeatable `--repair-path <file-or-glob>` declarations. Run `enqueue <topic> --id <delivery-id>` from the project root to pin the current commit, then run `daemon --once --repair` or keep the daemon running. The daemon checks prerequisites first. On failure, a fresh Codex worker can edit the declared paths in a detached worktree. The daemon rechecks the patch in a second clean worktree. Use `daemon-status` to find the receipt and verified patch under `.contract-runs/daemon/`. Review and apply the patch separately. Direct `event --repair` and `watch --repair` can edit the active checkout.
- **Build an app milestone.** Add a runnable acceptance test and the prerequisite guarantees it must preserve. Commit the test, topic, and repair paths. Run `improve <topic> --id <delivery-id>` from the candidate commit. Inspect the result with `daemon-status` if it queues behind an existing daemon. Review, apply, and commit a verified patch before starting a dependent milestone.
- **Verify deployed recovery.** Configure `.contracts/journeys.json` with the standing contract, failure topic, probe command, and confirmation count. The probe reports the deployment's Git revision and `PASS`, `FAIL`, or `UNKNOWN`. Run `observe <journey> --id <observation-id>` on each scheduled probe. Confirmed failures on one revision queue a daemon delivery. After the reviewed repair is deployed, run `verify-recovery <journey> --revision <full-git-sha> --id <observation-id>`. A fresh pass on the expected revision closes the incident. Use `journey-status <journey>` to inspect the history.
- **Sponsor a PR batch.** For a promise to handle a set of PRs, use `pr --batch <name> start --repo <owner/repo> --base <branch> --delivery-check <check> --merge-check <check>`. Repeat `--number` for explicit PRs or omit it to freeze all currently open PRs into the base. Use the repository's actual named checks. Each PR gets delivery, independent review, finding, and post-merge evidence. Use `pr --batch <name> watch` to follow it to settlement or `sync` for a fresh pass. `--dispatch` routes transitions into `daemon` for project contracts subscribed to PR events. Treat readiness as advisory and follow the repository's merge rules. The PR monitor reads GitHub and records local evidence. Posting comments and merging require their own authorized actions.
- **Inspect the live graph.** Invoke `$drive-contract:contract-graph` or run `view --open` for the neuron map and task list. Use `codex -p contracts` when the native footer profile is installed. The Stop hook keeps standing checks in the active session. The event monitor handles changes outside the session.
- **Retire a guarantee.** Use `remove <name>` only when the guarantee is retired. Update its dependents in the same change.

Record a clean baseline and a reproduction when they matter. Verify the repair through the actual test and report what passed, what is blocked, and where the evidence lives. For browser or numeric parity, see the [Zeemart example](../../skills/drive/references/browser-workflow.md).
