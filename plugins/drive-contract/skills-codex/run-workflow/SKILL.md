---
name: run-workflow
description: Run or resume an existing application workflow that uses Drive Contract gates and returns durable run receipts.
---

# Run a workflow

Read the project's skill or README for its workflow entry point, receipt states, and standing contract names. Get the existing run ID and input files from the request or the application's run state. Reuse the same inputs and ID on a retry. The application owns action execution, journaling, and scheduling.

1. Resolve `../../scripts/contract.py` from this skill and inspect the named standing contracts with `python3 <driver> --codex --project <root> graph <name>`. Pass the driver to the app using its documented configuration. Use the project's declared gates for the stage being run.
2. Invoke the application's next step or resume command with the supplied inputs. Read the receipt before advancing. If the app needs a report, approval, or reconciliation of an uncertain provider outcome, keep that run ID and resume when the required input is available.
3. Record the receipt path or durable run reference. Use `check <name>` for a required standing check the app delegates to the operator. If a session contract is tracking the workflow, mark it only after its expected receipt and checks establish the claim. When the application declares an event trigger, use the same delivery ID for retries of that event.
4. For a child run, allocate a stable child ID within the parent's recorded budget and approval limits. Use the app's explicit evidence reference for the next occurrence. A completed round can have an outcome that calls for another experiment.

For the Unbrowse pilot, see the GTM Ads project's `loop-run` command. It takes a round file, then accepts a first-call report and an approval as they become available. Its video promotion check uses `GTM_CONTRACT_DRIVER`. A subsequent round carries the prior round and report IDs in `previous`.

When the user asks to see the harness, run `python3 <driver> --codex --project <root> view --tab runs --open` and share the printed local URL. Runs displays Contract Drive's event deliveries and check receipts. The application's run command provides its own current state and receipts.
