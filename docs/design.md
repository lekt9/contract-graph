# Design and intuition

## Make the guarantee executable

A team might write “published schemas remain backward compatible” in a ticket. Months later the ticket is closed and a schema change breaks a client. Contract Graph keeps the guarantee in the project as a named test with a durable declaration. Closing an agent task records evidence for that session. Retiring the guarantee means removing its standing definition and updating the contracts that depend on it.

Each event answers which evidence deserves a fresh look. A merge, a file edit, or a provider webhook can all ask the same compatibility question. The test runner decides pass or fail. An agent can diagnose and repair a failure, and a fresh run checks the result. This lets the process run unattended without handing the agent the authority to decide what counts as passing.

## How a signal travels

Say a schema check feeds two clients. A new schema publication points to the schema contract. The runner includes both clients and any of their prerequisites. A pass on the schema allows both clients to run. A failure blocks them and identifies the check worth investigating first. An unrelated contract stays outside this event's selection. If the runner wakes an agent, it checks the same selection again when the agent returns.

There are two ways to draw a prerequisite. `requires` says a prerequisite must pass before the dependent executes. `uses_evidence_from` adds that the dependent consumes the prerequisite's evidence. In affected mode that second edge causes the dependent to rerun when the upstream evidence was refreshed or changed. Event runs deliberately ask for fresh checks across their selected part of the graph.

## Two useful analogies

**Build layers.** A reusable test result resembles a build cache entry. It applies to an explicitly declared set of inputs, command, runtime and upstream evidence. When those inputs change, the runner needs a fresh result. An undeclared workspace change forces a full check because the runner cannot attribute it to one guarantee. Keep time-sensitive checks fresh by leaving caching disabled.

**Neurons.** In biology, a neuron integrates inputs that can make firing more or less likely. Once the neuron fires, its output can affect other cells. This inspires the idea that an event at one part of a network can activate a local chain of work. A subscription plays the role of a receptor and matches a declared signal. Firing means scheduling a test. Edges are explicit prerequisites with discrete results. The check graph is acyclic and the system records why each contract ran. The picture in the viewer is a way to inspect that network. [Summation of synaptic potentials](https://www.ncbi.nlm.nih.gov/books/NBK11104/) · [Hodgkin and Huxley on action potentials](https://www.damtp.cam.ac.uk/user/gold/pdfs/teaching/old_literature/HodgkinHuxley.pdf)

## What stays in charge

The declaration defines the guarantee. The graph defines what can run and what can wait. The test supplies evidence. The agent supplies judgment and a proposed repair. The recheck decides whether the proposed repair is ready for review.

A monitor receipts each named delivery locally. The first failed check in an unresolved incident can wake a repair agent. Further events still run checks, and a recorded pass allows a later failure to open a new incident. The runner saves an isolated repair worktree under the event receipt. A retried delivery resumes there. The runner checks the exact proposed patch in a fresh worktree and compares test definitions, verifier files and fixtures with the pinned base before accepting it. The browser graph and Codex footer display tracked evidence so the person driving the work can see what passed, what failed, and what is waiting.

The session workflow retains the archived May 2026 Contract wavefront from `Unbrowse/contract` at `6f698b7458ecfb12d2808fc6ab77fb2f8a693541`. Contract Graph adds standing tests, affected-check planning, persistent check results and event dispatch around that runtime.

## A contract-native agent

Today the Codex integration uses skills and hooks inside a normal session. The independent monitor can start a Codex session on a failed check, then independently verify the candidate it proposes. The proposed contract-native loop would consult the graph throughout the session.

1. Define an observable outcome and the required checks. Keep reusable guarantees in the project so they can be checked later.
2. Run the ready checks and give the model the failing assertion, relevant prerequisites, and any usable evidence from earlier work. The model investigates and edits the implementation.
3. Recheck after an edit. A passing prerequisite unlocks dependents. After an interruption, reuse still-valid evidence and continue with the checks that remain.
4. Close the task when its required checks pass. A later event can reopen the affected guarantees. Consequential actions such as deployment could also have explicit prerequisite checks.

Pi is one possible host for this design. Its extension hooks and SDK can host the model, tools, and conversation, while Contract Graph supplies the work queue and completion evidence. An initial experiment could compare ordinary Pi with this loop on the same regressions and measure verified fixes, false passes, token cost, and recovery after interruption. The strength of each guarantee still depends on the test that represents it. [Pi](https://pi.dev/)
