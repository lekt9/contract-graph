# Zeemart browser example

Use for a rebuild from an original site, verification of a deployed journey, or data parity. The original child checks are `f669f09c` for observation and `27125bd7` for the served surface. Zeemart's concrete sequences are `88ac6d3c` for parity and `72014b1f` for the signed-in sidebar walk.

1. Inventory the user entry point, in-scope routes and interactions, and data scope. Tour the original before a rebuild. Wait for the user-visible state on each screen and capture its behavior, screenshot, and relevant request or response shape. Use this evidence to identify which calls feed which screens.
2. Verify the URL the user would open. For signed-in work, start at the real sign-in page and follow the redirect in the same browser context. Assert the destination and expected visible content. Exercise every inventoried route and action. A rendered 404 can come with HTTP 200. Test an unknown route separately when routing is in scope. Keep failing routes in the inventory while diagnosing them.
3. For numeric claims, compare source, proxy, and visible DOM with the same account, filters, period, and currency. Include a known nonempty case when available. Capture the command exit and inspected output. Use the project's own checks or [compare-parity.py](../../../scripts/compare-parity.py) for normalized snapshots.
4. Fix the first demonstrated failure and re-run its check and the affected journey from the entry point. Record the URL, route inventory, exercised actions, evidence, and any failures or unverified paths.

For public or synthetic inputs, [browser.sh](../../../scripts/browser.sh) runs the pinned Playwright observer and verifier. The old observer stores request and response bodies. With authenticated real data, use an authorized test account and capture redacted evidence through the project runner.

```sh
/path/to/drive-contract/scripts/browser.sh observe --tour original-tour.json --out evidence/observed
/path/to/drive-contract/scripts/browser.sh verify "$TARGET/app/dashboard" "$TARGET/app/orders" --prelude login-tour.json --expect-not '404 — try home' --report evidence/browser.json
```

Use the original's tour for capture and a target-specific login prelude to start verification. List the declared routes explicitly. The old `--walk` discovers links one level deep and supplements that inventory. Use project tests for interactions the old verifier cannot assert.

The parity helper takes three JSON objects in files. Each has `scope` and `values`, with the same explicit scope, metric names, and units. Put numbers measured from the rendered DOM in `rendered.json`. It checks that the proxy preserves the normalized upstream values and the UI matches at the chosen precision.

```sh
/path/to/drive-contract/scripts/compare-parity.py original.json proxy.json rendered.json --places 2
```
