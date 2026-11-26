# Improve and recover with contracts

## Build the next app milestone

Start a repository with a small runnable entry point and one standing contract per behavior you can verify separately. For each contract, supply an executable acceptance test. Begin with a test that fails against the current implementation. Name the Git files a worker can edit with `--repair-path` and subscribe the contract to a milestone topic with `--on`.

For checkout, make `cart-total` subscribe to `app.cart` and make `guest-checkout` subscribe to `app.checkout` and require `cart-total`. Put interface contracts, fixtures, and tests outside the worker's allowed edit paths. Include earlier guarantees as prerequisites when the next feature depends on them.

```sh
contract.py improve app.cart --id cart-v1
contract.py improve app.checkout --id checkout-v1
contract.py --codex wrap "Verify checkout for release" --all-standing
```

Run each improvement from the committed revision for that milestone. The command starts the daemon worker for the selected topic, runs its prerequisite closure, and verifies the resulting patch in a fresh worktree. The last output line is the JSON receipt. A successful change includes a patch path; review, apply and commit the patch before starting the next milestone. A passing milestone may produce no patch when its behavior already exists. Use a new ID for a new attempt or candidate revision. Reusing an ID reads that delivery's existing receipt.

An improvement processes its own delivery. If a long-running daemon already owns the project, the delivery remains queued for it. Inspect the receipt with `daemon-status` and reuse the same ID to read its result. Enable repair on the daemon if you expect it to build a patch. Keep the full standing gate on candidate releases. A future milestone stays independent of earlier work until its checks are selected. A new guarantee or changed target requires an explicit declaration.

## Observe the deployed customer journey

Configure `.contracts/journeys.json` in the project.

```json
{
  "guest-checkout": {
    "contract": "guest-checkout",
    "topic": "checkout.failed",
    "probe": ["python3", "checks/deployed_checkout.py"],
    "confirmations": 2
  }
}
```

The probe should exercise the affected environment and emit one JSON object on stdout. Provide the full Git revision reported by the deployment itself and a status of `PASS`, `FAIL` or `UNKNOWN`. Use `UNKNOWN` with a null revision if the deployment cannot report its revision. The probe and `observe` exit zero for any well-formed observation, including a behavioral failure. A protocol error exits 2. Keep connection details and credentials in your deployment or runtime configuration.

Schedule `observe` from CI or a health-check service. Supply a unique ID for each scheduled observation and reuse that ID on delivery retry. Consecutive failures on the same deployed revision queue one daemon delivery. A passing or unknown observation resets the streak. The incident queue starts at the named active contract and includes its affected dependents and required prerequisites.

```sh
contract.py observe guest-checkout --id probe-01
contract.py observe guest-checkout --id probe-02
contract.py daemon --once --repair
contract.py journey-status guest-checkout
```

Use the ordinary review and release process to apply a verified patch and deploy the expected revision. Then verify recovery against the environment again.

```sh
contract.py verify-recovery guest-checkout --revision "$DEPLOYED_GIT_SHA" --id release-verification-01
```

A passing probe on another revision or a failure on the expected revision leaves the incident open. A passing probe on the expected revision closes it and cancels work still queued for that incident. A running worker can finish its isolated patch. The daemon cannot apply or deploy that patch.

Journey status links repeat incidents and reports observed recovery seconds, daemon processing seconds, repair attempts, and available token totals. Repair workers receive earlier independently verified repairs for the same contract definition. When the saved patch digest still matches and the patch fits the current write scope, the worker receives a bounded excerpt. Compare repeated runs with a matched control before attributing a time or token change to history.

## Connect work across agents

Give a downstream check a `uses_evidence_from` edge when it consumes another worker's check output. Changing the upstream inputs invalidates its cached evidence and refreshes its downstream consumer. A failed downstream check can dispatch its scoped repair worker. A passing check lets the next milestone proceed. Apply and commit accepted patches in the order required by the graph.
