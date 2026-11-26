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
