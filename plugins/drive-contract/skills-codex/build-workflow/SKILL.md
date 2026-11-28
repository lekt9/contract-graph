---
name: build-workflow
description: Build a workflow and the product interface people use to operate it, then verify the journey in the running application with Contract Drive.
---

# Build a workflow with its product interface

Resolve `../../scripts/contract.py` relative to this skill. Run the driver with `--codex --project <root>`.

1. Write a contract for the primary user journey. Identify the person, their starting state, what they need to do or understand, the observable result, and how they recover from a blocked or interrupted step. For a nested workflow, let each child supply applicable actions and evidence. Compose the parent interface around the person's journey.
2. Find relevant current references using `$recent-design` when it is available. Inspect the actual work and record which choices to adapt, such as hierarchy, density, or transitions. Implement the surface in the product's codebase using its actions, durable state, and permission checks. Prefer TanStack Router and Query for new React web interfaces unless the project already has a routing and data stack. An interactive example may serve a library. A report can expose its sources and filters.
3. Declare a standing test for the primary journey with the driver. Start the actual app and operate it through its normal interface. Check the successful outcome and the important hold or retry. Use controlled external inputs when a test should be repeatable. Preserve the test with the contract and state which inputs were simulated in the evidence.
4. Keep the preview available and link it in the handback. After verifying a local preview, write `.contract-runs/product-preview.json` with its full `url` on `http://127.0.0.1:<port>`. The Contract Graph viewer reads this and offers **Open product**. Remove or update that receipt as the preview moves. Record the screenshot or other witness in the session proof and mark the contract once the journey works.

Use `$drive-contract:run-workflow` when operating an application workflow that is already built.
