# Pattern guide

A pattern is a relationship among an outcome, its evidence, and who can produce it. Use this table to recognize that relationship and combine patterns when the request needs more than one. A new domain may reuse the same relationships with very different witnesses.

| Structure in the request | Contract shape | Evidence that can settle it |
| --- | --- | --- |
| Make a specific result true | One outcome with the smallest matching witness | A fresh observation of the result using the relevant interface or artifact |
| Complete several required pieces | A parent with independently verifiable children | Evidence for each required result and the combined outcome where integration matters |
| One result unlocks or changes another | Prerequisite or evidence edge | Proof for the upstream result and a downstream check on that same input |
| Compare, improve, or preserve parity | Paired baseline and candidate checks, with the criterion set before measuring | Matched scope, conditions, units and data, plus the observed difference |
| Explain why something happened | A reproduction and a check that distinguishes the proposed cause from plausible alternatives | Observations that support the cause and a fresh outcome check after repair |
| Ask another person or system for something | Request, response and any separate acceptance or handoff | A response tied to the request ID and version. Use the source receipt for delivery and the recipient's actual decision for acceptance. |
| Challenge an implementation or claim | Independent evidence and named findings that block acceptance | Each material finding is addressed on the current revision and verified by an authorized reviewer or witness |
| Keep something true | Standing check with an invalidation trigger | Fresh evidence after the trigger. Cache deterministic checks only when their relevant inputs are known. |

## Boundaries that shape the graph

- An all-required outcome closes after all its required proofs. An outcome that allows several routes can close on any route the user actually accepts. Keep approval, delivery and observed effect separate when each changes the decision.
- A request can wait on a response while the response worker remains free to act. Carry the request ID, scoped version and expected response through events. Deduplicate retries, and persist the disposition before sending a follow-up. Add another exchange only when the request calls for it.
- Let a reviewer produce a finding independently of the maker. A finding can inhibit acceptance until its clearing condition is met. The maker and reviewer each do their own work without mutual completion dependencies.
- For qualitative work, carry the criteria and the reviewer with the exact artifact. Check machine-readable parts where possible and record the real judgment for the rest. If there is no authorized reviewer or source, keep that obligation open. A deterministic witness may check that a real receipt matches the required scope. A fabricated receipt supplies no evidence.
- Keep consequential actions within the user's authorization. Choosing a pattern or declaring a contract grants no authority over another person, service, payment or release.

## How the same shapes transfer

- **Meeting agreement.** The organizer sends a proposal with a stable identifier. Each required participant has a response obligation tied to the proposed time. Delivery receipts prove invitations arrived. A changed time makes responses to the old proposal historical.
- **Edited article.** Layout checks cover length, links and required sections. An independent reviewer evaluates voice and accuracy against the agreed brief. The parent completes when the reviewed revision and delivered file are the same.
- **Inventory discrepancy.** Preserve the observed discrepancy. Compare mutually exclusive causes using a stock count and transaction records from the same time window. Check the corrected count and monitor the next reconciliation if recurrence matters.
- **Request–response exchange.** A sender declares an expected answer. A receiver returns a linked response with the request ID and version. Verification resolves the original request. If a follow-up is needed, it gets a new ID and an explicit link. The durable receipt carries state between stateless handlers.
