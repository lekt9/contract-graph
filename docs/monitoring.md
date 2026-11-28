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
  "verifier_inputs": [],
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

Event output includes the receipt path under `.contract-runs/events/`. The receipt records the trigger, affected checks, test results, repair method, model dispatches when used, and the recheck. Exit code 0 means the selected checks passed, the event matched no contracts, or a candidate patch passed verification. Exit code 1 means an unresolved result. Exit code 2 reports invalid input, graph, or local state. Use the normal `check` path any time you want to verify independently of an event receipt.

## Enable repair for a real workspace

Append `--repair` to the event command or watcher in a trusted Git checkout with an existing commit. Every check selected for repair must declare its project-local verifier inputs, including executable test scripts, fixtures, and configuration that determine the result. Use repeatable `declare --verifier-input '<file-or-glob>'` or set `verifier_inputs` in the JSON definition. Use `--inline-verifier` or `"verifier_inputs": []` when the entire test is defined in the command itself.

1. The runner snapshots current tracked and non-ignored working files without changing the staging area. It reproduces the initial results from that snapshot and pins the standing definitions and declared verifier files.
2. The runner tries the chosen repair policy in a detached worktree. The job receipt records the base snapshot, candidate path and attempt count.
3. The runner checks a second, freshly created worktree at the exact candidate snapshot. It compares the pinned files before running the original selection. Only an unchanged verifier and a passing recheck produce a patch under `.contract-runs/repairs/<job-id>/candidate.patch`.

Check the receipt's `repair.state` and `recheck` fields. When the state is `verified`, use `git apply --check <patch>` from your checkout to check whether the verified patch still fits your files. Applying it is a separate action. A verified candidate leaves the incident open until a passing check is recorded in the original project.

Use self-contained checks that can run from a fresh checkout. Git-ignored state stays outside the snapshot. The verifier pins declared project files and the contract commands. It uses the machine's test runner, dependencies and environment, and executes project tests with the monitor's permissions. Add all project files that control the verdict to the verifier declaration.

### Repair policies

- **Declared command** runs a trusted generator or other deterministic routine with the monitor's permissions. If it exits unsuccessfully or its patch fails verification, the runner starts Codex from the original snapshot.
- **Recall** looks for an earlier verified patch when every failing contract opted in and the entire snapshot, check outcomes, and pinned verifiers match. The runner verifies the patch again. A miss can start Codex in the workspace-write sandbox. A new verified patch updates the local index at `.contract-runs/verified-repairs.json`.
- **Review only** reports `review-required` when the named check fails. The same rule applies if a candidate makes that check fail. Downstream checks wait for a pass.

The event receipt reports the final `repair.method`, any earlier attempts in `repair.history`, and the dispatch count in `repair.model_calls` when Codex ran. Use the receipt timestamps to compare elapsed time. Read the same fresh verification result for each candidate when comparing approaches.

## Try the Unbrowse SDK repair demo

From the Contract Graph checkout, run:

```sh
python3 plugins/drive-contract/scripts/demo-unbrowse.py --source ~/work/unbrowse-core --revision origin/staging
```

The demo copies the generator, manifest and generated files from the specified Git revision. It injects SDK drift in that scratch project, checks and applies a verified generator patch there, then changes the manifest to exercise the review decision. It also redelivers an event to show deduplication. The scratch project and evidence paths are printed for inspection.

Add `--with-codex` to try the repair memory. The demo asks Codex to fix the drift once, restores the same failure, and verifies that recall repairs it with zero additional model calls.

## Resume an interrupted repair

Stop the monitor with Ctrl+C or SIGTERM. Redeliver the original topic and delivery ID with `--repair` to resume the job. Codex resumes from the saved worktree edits. A deterministic command restarts from the pinned snapshot. If the worker already returned, the runner continues with the saved candidate and verification stage. The job allows up to three worker starts.

```sh
python3 "$runner" --project "$project" event schema.published --id delivery-42 --repair
```

For a watcher-triggered repair, look up the `delivery` in the receipt and use `event files.changed --id <delivery> --repair`. Completed deliveries return their recorded exit status. The monitor launches one job per unresolved incident. A later pass in the original checkout allows a new failure to open a new incident.

Run the watcher in a terminal or under your existing process supervisor. Use a stable project path and capture stdout and stderr if it runs unattended. A single watcher owns each project at a time. Named deliveries and the watcher share an event lock for the duration of checks and repair.
