# Monitoring and repair

## Try a file and named event

The following example creates an isolated working directory. Point `runner` to your Contract Graph checkout first.

```sh
runner="$PWD/plugins/drive-contract/scripts/contract.py"
example="$(mktemp -d)"
mkdir -p "$example/.contracts/regressions"

cat > "$example/.contracts/regressions/schema.json" <<'JSON'
{
  "claim": "The schema exposes the id field",
  "test": ["python3", "-c", "import json; assert 'id' in json.load(open('schema.json'))"],
  "inputs": ["schema.json"],
  "on": ["schema.published"]
}
JSON

printf '%s\n' '{"id":"string"}' > "$example/schema.json"
python3 "$runner" --project "$example" event schema.published --id first
```

The command runs `schema` and writes a receipt. Change the file to `{}` and deliver `schema.published` with a new ID to observe a failure. Deliver the same ID again to read the original exit status without repeating the work. To see local file detection, run the watcher and make another edit from a second terminal using the printed project path.

```sh
printf '%s\n' "$example"
python3 "$runner" --project "$example" watch
```

The watcher builds its first snapshot when it starts. It polls once a second by default. It detects changes to file content, permissions, additions and deletions under the declared project-relative inputs. Globs and additional contract definitions are resolved again on each poll. Run a full check separately if you need a starting result for the project. Stop the watcher with Ctrl+C.

## Deliver an event from another process

Declare a topic in `on` or use repeatable `declare --on` flags. A webhook adapter, build job or scheduler can invoke `event <topic> --id <stable-delivery-id>` from the project. Use the originating system's delivery ID so retries are safe. A project can subscribe multiple contracts to the same topic. The event runner traverses downstream dependencies and adds prerequisites to the selection.

Event output includes the receipt path under `.contract-runs/events/`. The receipt records the trigger, affected checks, test results, any attempted agent repair, and the recheck. Exit code 0 means the selected checks passed or the event matched no contracts. Exit code 1 means the checks still have an unresolved result. Exit code 2 reports invalid input, graph, or local state. Use the normal `check` path any time you want to verify independently of an event receipt.

## Enable repair for a real workspace

Append `--repair` to the event command or watcher when you want that process to launch Codex. Use a workspace where you have already configured and can run `codex exec`. The example above works as a check-only temporary directory. A standard Codex repair workspace uses a Git checkout.

The launcher uses Codex's workspace-write sandbox and a noninteractive approval policy. It gives the agent the receipt and a test command, asks it to preserve tests and declarations, and makes one attempt per unresolved failing contract. A passing check clears the incident. After a repair attempt the runner executes a fresh check of the original selection and preserves the recheck in the receipt. If a declaration changed during repair, the receipt flags it for review.

Run the watcher in a terminal or under your existing process supervisor for continuous monitoring. Use a stable project path and capture stdout and stderr if it runs unattended. A single watcher owns each project at a time. Named deliveries and the watcher share an event lock so they cannot start overlapping repairs in that project.

## Run the daemon

Use the daemon when deliveries must survive a process restart or produce an independently verified repair patch. The daemon reads committed definitions and tests from the checkout root. A delivery pins the commit current when it was queued. Subscribe with `"on": ["git.changed"]` to queue each newly observed commit automatically. A webhook producer can use any declared topic and a stable delivery ID.

```sh
python3 "$runner" --project "$project" enqueue schema.published --id delivery-42
python3 "$runner" --project "$project" daemon --repair
python3 "$runner" --project "$project" daemon-status
```

Omit `--repair` for check-only operation. Use `--once` to drain the queue, or run the foreground daemon under a process supervisor. The daemon marks previous commits as historical in `daemon-status`. It does not poll Git remotes. A remote build or webhook should tell it when the checkout has advanced.

The daemon sends each ready check to a worker over stdin and reads its JSON result from stdout. It persists the result before unlocking dependents. A check with `uses_evidence_from` gets the named upstream results as `CONTRACT_EVIDENCE_JSON`, including verdicts and bounded output. A worker holds a lease for its candidate checkout. After an interruption, a new daemon waits for the worker to exit, then continues from the saved receipt. A check interrupted before its result was recorded can run again, so checks should be safe to repeat.

Declare `repair_paths` in a contract or add repeatable `--repair-path` options to grant its repair worker a write scope. Each agent receives the selected contract, its immediate graph neighbors, the failed check output, and a short record of previously verified repairs for the same definition. The daemon rejects edits outside the declared paths and always protects contract definitions. An untracked `codedb.snapshot` is treated as a generated local index and excluded from patches. A tracked snapshot follows the normal scope rule. Runs are serial within a project so repairs can build on each other without editing concurrently.

The daemon repairs in a detached worktree. It applies the resulting patch to another clean worktree and runs the selected graph again before publishing a patch. The source checkout stays available for the owner's work. Inspect the receipt and patch under `.contract-runs/daemon/`. The receipt records the pinned revision, check verdicts, changed paths, and any reported model usage. Review and apply a verified patch using your normal change process.

The existing `event` and `watch` commands remain available for immediate checks and file monitoring. Their receipts and in-place repair behavior stay the same.

## Sponsor a GitHub PR batch

Use an authenticated `gh` CLI. Pick the repository's delivery and post-merge check names. `Workflow/Job` distinguishes jobs with the same name. Repeat either flag to require multiple checks.

```sh
python3 "$runner" --project "$project" pr --batch release start \
  --repo org/repo --base staging --delivery-check 'CI/Test' --merge-check 'Staging/Smoke'
python3 "$runner" --project "$project" pr --batch release watch
python3 "$runner" --project "$project" pr --batch release status
```

`start` freezes the current open PRs targeting the base. Repeat `--number` to choose specific PRs, including PRs that have already merged. The batch settles when each PR is verified on its merge commit, closed without merge, or explicitly handed off. Use `handoff <number> --owner <owner> --reason <reason>` to record that disposition locally. New head or base commits invalidate a handoff. A later `sync` refreshes a settled batch if any PR has reopened or changed.

Each sponsor has delivery and independent-review contracts for the exact PR head. Unresolved review threads and change requests inhibit review. `--approvals` and repeated `--reviewer` arguments configure human approval. The default accepts one owner, member, or collaborator apart from the PR author. Missing, unreadable, or truncated required evidence cannot produce a passing gate. GitHub's own mergeability is also checked for PR readiness. Apply any additional repo policies before merging. The monitor records evidence and leaves GitHub mutations to a separate action.

A merge starts a separate verification contract for the exact resulting SHA, including a squash merge by a human. The receipt retains the earlier delivery and review states. With `--dispatch`, the monitor durably queues `pr.changed`, `pr.review-blocked`, `pr.merged`, and `pr.disposed` transitions for the project daemon. Subscribe standing contracts through `on`. A worker receives the event snapshot in `CONTRACT_EVENT_JSON`, including the PR head and, when present, the exact merge-check SHA. This supports an independent local review worker or a post-merge witness with your own checked-in rules. Start `daemon --repair` only where those declarations authorize scoped patches. The control checkout supplies the contract code and runs separately from the PR revision named in the event.

`status` reads the last observation without contacting GitHub. `sync` exits 1 when the batch still has work, and `watch` polls until it settles. On the live read path, discovery paginates the open PR list, and a PR with more than 100 checks, reviews, or threads waits for evidence rather than receiving a partial green verdict.
